import copy
import json
from unittest.mock import patch

import pytest

from bridge_core.aecon import (
    _factor_consecutive_paths_in_text,
    apply_aecon_compression,
    prepare_unicode_frame_payload,
)
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.message_normalizer import MessageNormalizer


WORKSPACE = r"C:\Users\NCO\OneDrive\Desktop\workspace"


def _path_result_items():
    return [
        {"result": rf"{WORKSPACE}\file_{i}.txt"}
        for i in range(50)
    ]


def _path_result_text(count=10):
    return "\n".join(rf"{WORKSPACE}\file_{i}.txt" for i in range(count))


def _repeated_error():
    return "\n".join(["ERROR: access denied"] * 5)


@pytest.mark.parametrize(
    ("syntax_version", "item_prefix", "requires_scope_end"),
    [
        ("standard", "+ ", False),
        ("beta", "+= ", True),
    ],
)
def test_path_factoring_uses_the_active_native_array_syntax(
    syntax_version, item_prefix, requires_scope_end
):
    compressed = _factor_consecutive_paths_in_text(
        f"{WORKSPACE}\\alpha.txt\n{WORKSPACE}\\beta.txt",
        syntax_version=syntax_version,
    )

    assert "@@+ path =" in compressed
    assert f"{item_prefix}alpha.txt" in compressed
    assert f"{item_prefix}beta.txt" in compressed
    assert compressed.endswith("@@end") is requires_scope_end


@pytest.mark.parametrize("syntax_version", ["unicode_batch_v1", "unicode_frame_v1"])
def test_unicode_profiles_do_not_inherit_beta_aecon_factorization(syntax_version):
    raw = f"{WORKSPACE}\\alpha.txt\n{WORKSPACE}\\beta.txt"

    compressed = _factor_consecutive_paths_in_text(
        raw,
        syntax_version=syntax_version,
    )

    assert compressed == raw
    assert "@@+" not in compressed
    assert "+= " not in compressed
    assert "@@end" not in compressed


def test_unicode_frame_path_base_keeps_one_directory_context_level():
    items = [
        rf"{WORKSPACE}\src\alpha.py",
        rf"{WORKSPACE}\src\beta.py",
        rf"{WORKSPACE}\tests\test_alpha.py",
    ]

    payload, path_base = prepare_unicode_frame_payload(
        "pwsh",
        items,
        syntax_version="unicode_frame_v1",
    )

    assert path_base == WORKSPACE + "\\"
    assert payload == "src\\alpha.py\nsrc\\beta.py\ntests\\test_alpha.py"
    assert "alpha.py\nbeta.py" not in payload


def test_unicode_frame_path_base_skips_mixed_text_payload():
    items = [
        rf"{WORKSPACE}\src\alpha.py" + "\nnot a path",
        rf"{WORKSPACE}\src\beta.py",
    ]

    payload, path_base = prepare_unicode_frame_payload(
        "pwsh",
        items,
        syntax_version="unicode_frame_v1",
    )

    assert path_base is None
    assert payload == items


@pytest.mark.parametrize(
    ("compress_result", "compress_error"),
    [(True, True), (True, False), (False, True), (False, False)],
)
def test_result_and_error_toggles_are_independent(compress_result, compress_error):
    original = {
        "run_command": [
            {
                "result": _path_result_text(),
                "error": _repeated_error(),
            },
            {
                "result": rf"{WORKSPACE}\gamma.txt",
                "error": "ERROR: access denied",
            },
        ]
    }
    before = copy.deepcopy(original)

    compressed = apply_aecon_compression(
        original,
        compress_result=compress_result,
        compress_error=compress_error,
    )
    compressed_tool = compressed["run_command"]
    items = compressed_tool["items"] if isinstance(compressed_tool, dict) else compressed_tool

    assert original == before, "AECON must not mutate its input payload"

    result_text = "\n".join(item["result"] for item in items)
    error_text = "\n".join(item["error"] for item in items)

    if compress_result:
        assert "@@" in result_text
    else:
        assert [item["result"] for item in items] == [item["result"] for item in before["run_command"]]

    if compress_error:
        assert "Repeated" in error_text or "@@" in error_text
    else:
        assert [item["error"] for item in items] == [item["error"] for item in before["run_command"]]


def test_master_toggle_bypasses_aecon_in_message_normalizer():
    content = json.dumps(
        {
            "result": _path_result_text(),
            "error": _repeated_error(),
        }
    )
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "tool", "name": "run_command", "content": content}],
        bridge_settings={
            "use_output_compression": False,
            "aecon_compress_result": True,
            "aecon_compress_error": True,
        },
    )

    MessageNormalizer.format_chat_history(ctx)

    payload = json.loads(ctx.last_raw)
    item = payload["run_command"][0]
    assert "@@common_prefix" not in ctx.last_raw
    assert "@@aliases" not in ctx.last_raw
    assert "Repeated" not in ctx.last_raw
    assert WORKSPACE in item["result"]


def test_master_toggle_enables_independent_suboptions_in_message_normalizer():
    content = json.dumps(
        {
            "result": _path_result_text(),
            "error": _repeated_error(),
        }
    )
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "tool", "name": "run_command", "content": content}],
        bridge_settings={
            "use_output_compression": True,
            "aecon_compress_result": True,
            "aecon_compress_error": False,
        },
    )

    MessageNormalizer.format_chat_history(ctx)

    payload = json.loads(ctx.last_raw)
    assert "@@common_prefix" in ctx.last_raw or "@@aliases" in ctx.last_raw
    assert payload["run_command"]["items"][0]["error"] == _repeated_error()


@pytest.mark.parametrize(
    "syntax_version", ["standard", "beta", "unicode_batch_v1", "unicode_frame_v1"]
)
def test_message_normalizer_forwards_the_selected_grammar_profile(syntax_version):
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "tool", "name": "run_command", "content": '{"result":"ok"}'}],
        bridge_settings={
            "use_output_compression": True,
            "native_grammar_syntax_version": syntax_version,
        },
    )

    if syntax_version == "unicode_frame_v1":
        with patch(
            "bridge_core.aecon.prepare_unicode_frame_payload",
            return_value=(["ok"], None),
        ) as prepare:
            MessageNormalizer.format_chat_history(ctx)
        assert prepare.call_args.kwargs["syntax_version"] == syntax_version
    else:
        with patch(
            "bridge_core.aecon.apply_aecon_compression",
            return_value={"run_command": []},
        ) as compress:
            MessageNormalizer.format_chat_history(ctx)
        assert compress.call_args.kwargs["syntax_version"] == syntax_version


@pytest.mark.parametrize(
    ("master", "compress_result", "compress_error"),
    [
        (master, compress_result, compress_error)
        for master in (False, True)
        for compress_result in (False, True)
        for compress_error in (False, True)
    ],
)
def test_normalizer_covers_full_toggle_matrix(master, compress_result, compress_error):
    raw_result = _path_result_text()
    raw_error = _repeated_error()
    content = json.dumps({"result": raw_result, "error": raw_error})
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "tool", "name": "run_command", "content": content}],
        bridge_settings={
            "use_output_compression": master,
            "aecon_compress_result": compress_result,
            "aecon_compress_error": compress_error,
        },
    )

    MessageNormalizer.format_chat_history(ctx)

    payload = json.loads(ctx.last_raw)
    tool_payload = payload["run_command"]
    item = tool_payload["items"][0] if isinstance(tool_payload, dict) else tool_payload[0]

    if master and compress_result:
        assert "@@" in item["result"]
    else:
        assert item["result"] == raw_result

    if master and compress_error:
        assert "Repeated" in item["error"] or "@@" in item["error"]
    else:
        assert item["error"] == raw_error


def test_file_tool_preserves_file_content_but_keeps_shape():
    original = {
        "read_file": [
            {"result": rf"{WORKSPACE}\alpha.txt\n{WORKSPACE}\beta.txt"},
            {"result": rf"{WORKSPACE}\gamma.txt"},
        ]
    }

    compressed = apply_aecon_compression(original, compress_result=True, compress_error=True)

    assert isinstance(compressed["read_file"], list)
    assert [item["result"] for item in compressed["read_file"]] == [
        item["result"] for item in original["read_file"]
    ]


def test_file_tool_compresses_path_metadata_without_touching_content():
    original = {
        "read_file": [
            {
                "path": rf"{WORKSPACE}\src\file_{index}.py",
                "result": f"content-{index}",
            }
            for index in range(10)
        ]
    }

    compressed = apply_aecon_compression(original, compress_result=True, compress_error=True)

    assert "@@common_prefix" in compressed["read_file"]
    assert all(
        item["path"].startswith("@@")
        for item in compressed["read_file"]["items"]
    )
    assert [item["result"] for item in compressed["read_file"]["items"]] == [
        item["result"] for item in original["read_file"]
    ]


def test_result_toggle_disables_path_metadata_compression():
    original = {
        "run_command": [
            {"path": rf"{WORKSPACE}\alpha.txt", "result": "raw-a"},
            {"path": rf"{WORKSPACE}\beta.txt", "result": "raw-b"},
        ]
    }

    compressed = apply_aecon_compression(
        original,
        compress_result=False,
        compress_error=True,
    )

    assert compressed == original


@pytest.mark.parametrize("compress_result", [False, True])
def test_string_list_payload_follows_result_toggle(compress_result):
    original = {
        "run_command": [
            rf"{WORKSPACE}\file_{i}.txt"
            for i in range(10)
        ]
    }

    compressed = apply_aecon_compression(
        original,
        compress_result=compress_result,
        compress_error=True,
    )

    if compress_result:
        assert isinstance(compressed["run_command"], dict)
        assert compressed["run_command"]["path_base"] == (
            WORKSPACE.rsplit("\\", 1)[0] + "\\"
        )
        assert all("\\" in item for item in compressed["run_command"]["items"])
        assert all(not item.startswith("@@") for item in compressed["run_command"]["items"])
    else:
        assert compressed == original


def test_wrapped_payload_preserves_wrapper_and_compresses_items():
    original = {
        "run_command": {
            "items": _path_result_items(),
            "metadata": {"source": "test"},
        }
    }

    compressed = apply_aecon_compression(original)

    assert set(compressed["run_command"]) == {"items", "metadata", "@@common_prefix", "@@aliases"}
    assert compressed["run_command"]["metadata"] == {"source": "test"}
    assert all(item["result"].startswith("@@") for item in compressed["run_command"]["items"])


def test_small_compression_candidate_is_accepted_only_when_smaller():
    original = {
        "run_command": [
            rf"{WORKSPACE}\alpha.txt",
            rf"{WORKSPACE}\beta.txt",
        ]
    }

    compressed = apply_aecon_compression(original)

    assert compressed != original
    assert compressed["run_command"]["path_base"] == (
        WORKSPACE.rsplit("\\", 1)[0] + "\\"
    )
    assert compressed["run_command"]["items"] == [
        r"workspace\alpha.txt",
        r"workspace\beta.txt",
    ]
    assert len(json.dumps(compressed, separators=(",", ":"))) <= len(
        json.dumps(original, separators=(",", ":"))
    )


@pytest.mark.parametrize(
    "syntax_version",
    ["standard", "beta", "unicode_batch_v1", "unicode_frame_v1"],
)
def test_path_base_codec_is_available_for_every_registered_profile(syntax_version):
    original = {
        "run_command": [
            rf"{WORKSPACE}\src\alpha_{index}.py"
            for index in range(10)
        ]
    }

    compressed = apply_aecon_compression(
        original,
        syntax_version=syntax_version,
    )

    assert compressed["run_command"]["path_base"] == WORKSPACE + "\\"
    assert compressed["run_command"]["items"][0] == r"src\alpha_0.py"
    assert all("@@" not in item for item in compressed["run_command"]["items"])


@pytest.mark.parametrize(
    "syntax_version",
    ["standard", "beta", "unicode_batch_v1", "unicode_frame_v1"],
)
@pytest.mark.parametrize("use_output_compression", [False, True])
@pytest.mark.parametrize("compress_result", [False, True])
@pytest.mark.parametrize("compress_error", [False, True])
def test_path_base_combination_matrix(
    syntax_version,
    use_output_compression,
    compress_result,
    compress_error,
):
    items = [
        rf"{WORKSPACE}\src\alpha.py",
        rf"{WORKSPACE}\src\beta.py",
        rf"{WORKSPACE}\tests\test_alpha.py",
    ]
    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "tool",
                "name": "pwsh",
                "tool_call_id": "call-matrix",
                "content": json.dumps(items),
            }
        ],
        bridge_settings={
            "native_grammar_syntax_version": syntax_version,
            "use_output_compression": use_output_compression,
            "aecon_compress_result": compress_result,
            "aecon_compress_error": compress_error,
        },
    )

    MessageNormalizer.format_chat_history(ctx)
    should_compress = use_output_compression and compress_result

    if syntax_version == "unicode_frame_v1":
        if should_compress:
            assert "path_base=" in ctx.last_raw
            assert "path_base=" in ctx.last_raw.split("result=「", 1)[0]
            assert "result=「\nsrc\\alpha.py\nsrc\\beta.py\ntests\\test_alpha.py\n」" in ctx.last_raw
            assert "@@" not in ctx.last_raw
        else:
            assert "path_base=" not in ctx.last_raw
            assert items[0] in ctx.last_raw
            assert items[1] in ctx.last_raw
        return

    payload = json.loads(ctx.last_raw)
    if should_compress:
        assert payload["pwsh"]["path_base"] == WORKSPACE + "\\"
        assert payload["pwsh"]["items"] == [
            "src\\alpha.py",
            "src\\beta.py",
            "tests\\test_alpha.py",
        ]
        assert "@@" not in ctx.last_raw
    else:
        assert payload == {"pwsh": items}


@pytest.mark.parametrize(
    "syntax_version",
    ["standard", "beta", "unicode_batch_v1", "unicode_frame_v1"],
)
def test_path_base_combination_matrix_compresses_file_paths_and_skips_mixed_text(
    syntax_version,
):
    file_items = [
        rf"{WORKSPACE}\src\alpha.py",
        rf"{WORKSPACE}\src\beta.py",
    ]
    mixed_items = [
        rf"{WORKSPACE}\src\alpha.py" + "\nnot a path",
        rf"{WORKSPACE}\src\beta.py",
    ]

    def normalize(tool_name, items):
        ctx = PipelineContext(
            request=None,
            messages=[
                {
                    "role": "tool",
                    "name": tool_name,
                    "tool_call_id": f"call-{tool_name}",
                    "content": json.dumps(items),
                }
            ],
            bridge_settings={
                "native_grammar_syntax_version": syntax_version,
                "use_output_compression": True,
                "aecon_compress_result": True,
                "aecon_compress_error": True,
            },
        )
        MessageNormalizer.format_chat_history(ctx)
        return ctx

    file_ctx = normalize("read_file", file_items)
    if syntax_version == "unicode_frame_v1":
        assert "path_base=" in file_ctx.last_raw
        assert "result=「\nsrc\\alpha.py\nsrc\\beta.py\n」" in file_ctx.last_raw
    else:
        file_payload = json.loads(file_ctx.last_raw)
        assert file_payload["read_file"]["path_base"] == WORKSPACE + "\\"
        assert file_payload["read_file"]["items"] == [
            "src\\alpha.py",
            "src\\beta.py",
        ]

    mixed_ctx = normalize("pwsh", mixed_items)
    assert "path_base=" not in mixed_ctx.last_raw
    assert "@@+" not in mixed_ctx.last_raw
    assert "@@end" not in mixed_ctx.last_raw
    assert "not a path" in mixed_ctx.last_raw


def test_alias_collisions_extend_aliases_without_overwriting_prefixes():
    first = "P0000000000000000154"
    second = "P0000000000000000531"
    original = {
        "run_command": [
            {"message": first + chr(65 + i) + "x" * 80}
            for i in range(20)
        ]
    }
    original["run_command"].extend(
        {"message": second + chr(65 + i) + "y" * 80}
        for i in range(20)
    )

    compressed = apply_aecon_compression(original)
    run_command = compressed["run_command"]
    aliases = run_command["@@aliases"]

    assert len(set(aliases.values())) == len(aliases)
    for before, after in zip(original["run_command"], run_command["items"]):
        prefix = before["message"][:20]
        matching_alias = next(
            key for key, value in aliases.items() if value == prefix
        )
        assert after["message"].startswith("@@" + matching_alias)
        suffix_start = 2 + len(matching_alias)
        assert after["message"][suffix_start:] == before["message"][20:]


@pytest.mark.parametrize(
    "payload",
    [
        {"run_command": "scalar"},
        {"run_command": []},
        {"run_command": [{"result": "one line"}]},
    ],
)
def test_non_batch_or_short_payloads_are_safe_noops(payload):
    before = copy.deepcopy(payload)

    result = apply_aecon_compression(payload)

    assert result == before


def test_bridge_settings_defaults_include_aecon_contract(tmp_path, monkeypatch):
    from bridge_core import settings_manager

    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    settings = settings_manager.get_bridge_settings()

    assert settings["use_output_compression"] is True
    assert settings["aecon_compress_result"] is True
    assert settings["aecon_compress_error"] is True


@pytest.mark.parametrize(
    ("incoming", "expected"),
    [
        (
            {"use_output_compression": True, "aecon_compress_result": False, "aecon_compress_error": False},
            (True, False, False),
        ),
        (
            {"use_output_compression": 1, "aecon_compress_result": 0, "aecon_compress_error": "false"},
            (False, True, True),
        ),
    ],
)
def test_bridge_settings_normalize_aecon_booleans(tmp_path, monkeypatch, incoming, expected):
    from bridge_core import settings_manager

    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    saved = settings_manager.save_bridge_settings(incoming)

    assert (saved["use_output_compression"], saved["aecon_compress_result"], saved["aecon_compress_error"]) == expected
