import copy
import json

import pytest

from bridge_core.aecon import _is_file_tool, apply_aecon_compression
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.message_normalizer import MessageNormalizer


PROFILES = ("standard", "beta", "unicode_batch_v1", "unicode_frame_v1")
FILE_TOOLS = ("read_file", "view_file", "read_resource", "cat")
RESULT_TOOLS = ("run_command", "fs_list")
ALL_TOOLS = FILE_TOOLS + RESULT_TOOLS

WINDOWS_ROOT = (
    r"C:\Users\NCO\OneDrive\Desktop\New folder (22)"
    r"\backend-os-kernel-integrated\.gpt-agent\swarm"
)
POSIX_ROOT = "/workspace/backend-os-kernel-integrated/.gpt-agent/swarm"
STREAM_NAMES = (
    "req-775b2e5e.ndjson",
    "deepseek_e043f7b3-6185-4e9e-8af5-362f20e381fa_1792975219885.ndjson",
    "deepseek_e043f7b3-6185-4e9e-8af5-362f20e381fa_1792975193434.ndjson",
    "req-8c95c614.ndjson",
    "deepseek_e043f7b3-6185-4e9e-8af5-362f20e381fa_1792975181914.ndjson",
    "req-292750f2.ndjson",
    "deepseek_e043f7b3-6185-4e9e-8af5-362f20e381fa_1792975167811.ndjson",
    "req-c753e436.ndjson",
)


def _path_set(flavor):
    if flavor == "windows":
        base = WINDOWS_ROOT + "\\"
        return (
            [base + "streams\\" + name for name in STREAM_NAMES],
            base,
            ["streams\\" + name for name in STREAM_NAMES],
        )
    base = POSIX_ROOT + "/"
    return (
        [base + "streams/" + name for name in STREAM_NAMES],
        base,
        ["streams/" + name for name in STREAM_NAMES],
    )


WINDOWS_PATHS, WINDOWS_BASE, WINDOWS_RELATIVE = _path_set("windows")
POSIX_PATHS, POSIX_BASE, POSIX_RELATIVE = _path_set("posix")


PATH_MATRIX_CASES = []
for profile in PROFILES:
    for tool_name in ALL_TOOLS:
        for flavor, paths, base, relative in (
            ("windows", WINDOWS_PATHS, WINDOWS_BASE, WINDOWS_RELATIVE),
            ("posix", POSIX_PATHS, POSIX_BASE, POSIX_RELATIVE),
        ):
            for compress_error in (False, True):
                PATH_MATRIX_CASES.append(
                    pytest.param(
                        profile,
                        tool_name,
                        paths,
                        base,
                        relative,
                        compress_error,
                        id=f"{profile}-{tool_name}-{flavor}-error{int(compress_error)}",
                    )
                )


NOOP_SHAPES = {
    "single_path": [WINDOWS_ROOT + r"\streams\only.ndjson"],
    "mixed_text": [
        WINDOWS_ROOT + r"\streams\a.ndjson" + "\nnot a path",
        WINDOWS_ROOT + r"\streams\b.ndjson",
    ],
    "relative_paths": ["streams/a.ndjson", "streams/b.ndjson"],
    "empty": [],
    "non_string": [1, None, {"path": "value"}],
    "scalar": "not-a-list",
}

NOOP_MATRIX_CASES = []
for profile in PROFILES:
    for index, (shape_name, shape) in enumerate(NOOP_SHAPES.items()):
        tool_name = ALL_TOOLS[index % len(ALL_TOOLS)]
        NOOP_MATRIX_CASES.append(
            pytest.param(
                profile,
                tool_name,
                {tool_name: shape},
                id=f"{profile}-{tool_name}-{shape_name}",
            )
        )


CONTENT_MATRIX_CASES = []
for profile in PROFILES:
    for tool_name in FILE_TOOLS:
        payload = {
            tool_name: [
                {
                    "result": (
                        WINDOWS_ROOT
                        + r"\src\alpha.py\n"
                        + WINDOWS_ROOT
                        + r"\src\beta.py\n"
                        + "def keep_source_exactly():\n    return True"
                    )
                },
                {"result": "plain file content with no path marker"},
            ]
        }
        CONTENT_MATRIX_CASES.append(
            pytest.param(profile, payload, id=f"{profile}-{tool_name}-content")
        )


METADATA_MATRIX_CASES = []
for profile in PROFILES:
    for tool_name in FILE_TOOLS:
        payload = {
            tool_name: [
                {
                    "path": WINDOWS_ROOT + f"\\src\\file_{index}.py",
                    "result": f"source content {index}: {WINDOWS_ROOT}\\opaque.py",
                }
                for index in range(8)
            ]
        }
        METADATA_MATRIX_CASES.append(
            pytest.param(profile, tool_name, payload, id=f"{profile}-{tool_name}-metadata")
        )


TOGGLE_MATRIX_CASES = []
for profile in PROFILES:
    for tool_name in ALL_TOOLS:
        TOGGLE_MATRIX_CASES.append(
            pytest.param(
                profile,
                tool_name,
                {tool_name: WINDOWS_PATHS},
                id=f"{profile}-{tool_name}-result-off",
            )
        )


FIELD_VARIANT_MATRIX_CASES = []
for profile in PROFILES:
    for field_name in ("path", "AbsolutePath", "absolute_path", "absolutePath", "filename", "result"):
        payload = {
            "run_command": [
                {field_name: WINDOWS_ROOT + f"\\src\\file_{index}.py"}
                for index in range(8)
            ]
        }
        FIELD_VARIANT_MATRIX_CASES.append(
            pytest.param(
                profile,
                field_name,
                payload,
                id=f"{profile}-{field_name}-result-off",
            )
        )


NORMALIZER_MATRIX_CASES = []
for profile in PROFILES:
    for tool_name in ALL_TOOLS:
        NORMALIZER_MATRIX_CASES.append(
            pytest.param(profile, tool_name, id=f"{profile}-{tool_name}-normalizer")
        )


NORMALIZER_OFF_MATRIX_CASES = []
for profile in PROFILES:
    for tool_name in ALL_TOOLS:
        NORMALIZER_OFF_MATRIX_CASES.append(
            pytest.param(profile, tool_name, id=f"{profile}-{tool_name}-master-off")
        )


def _normalize_tool_result(profile, tool_name, items, *, use_output_compression=True):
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
            "native_grammar_syntax_version": profile,
            "use_output_compression": use_output_compression,
            "aecon_compress_result": True,
            "aecon_compress_error": True,
        },
    )
    MessageNormalizer.format_chat_history(ctx)
    return ctx


@pytest.mark.parametrize(
    "profile,tool_name,items,expected_base,expected_items,compress_error",
    PATH_MATRIX_CASES,
)
def test_path_codec_matrix_compresses_every_tool_and_path_flavor(
    profile, tool_name, items, expected_base, expected_items, compress_error
):
    original = {tool_name: copy.deepcopy(items)}
    before = copy.deepcopy(original)

    compressed = apply_aecon_compression(
        original,
        compress_result=True,
        compress_error=compress_error,
        syntax_version=profile,
    )

    assert original == before
    assert compressed[tool_name]["path_base"] == expected_base
    assert compressed[tool_name]["items"] == expected_items
    assert all(path not in json.dumps(compressed, ensure_ascii=False) for path in items)


@pytest.mark.parametrize("profile,tool_name,payload", NOOP_MATRIX_CASES)
def test_shape_matrix_keeps_non_path_payloads_unchanged(profile, tool_name, payload):
    before = copy.deepcopy(payload)

    compressed = apply_aecon_compression(
        payload,
        compress_result=True,
        compress_error=True,
        syntax_version=profile,
    )

    assert payload == before
    assert compressed == before


@pytest.mark.parametrize("profile,payload", CONTENT_MATRIX_CASES)
def test_file_content_matrix_preserves_opaque_content(profile, payload):
    before = copy.deepcopy(payload)

    compressed = apply_aecon_compression(
        payload,
        compress_result=True,
        compress_error=True,
        syntax_version=profile,
    )

    assert payload == before
    assert compressed == before


@pytest.mark.parametrize("profile,tool_name,payload", METADATA_MATRIX_CASES)
def test_file_metadata_matrix_compresses_paths_without_touching_results(
    profile, tool_name, payload
):
    before_results = [item["result"] for item in payload[tool_name]]

    compressed = apply_aecon_compression(
        payload,
        compress_result=True,
        compress_error=True,
        syntax_version=profile,
    )

    output = compressed[tool_name]
    assert isinstance(output, dict)
    assert "items" in output
    assert [item["result"] for item in output["items"]] == before_results
    assert any(
        item["path"] != original["path"]
        for item, original in zip(output["items"], payload[tool_name])
    )


@pytest.mark.parametrize("profile,tool_name,payload", TOGGLE_MATRIX_CASES)
def test_result_toggle_matrix_disables_path_compression(profile, tool_name, payload):
    before = copy.deepcopy(payload)

    compressed = apply_aecon_compression(
        payload,
        compress_result=False,
        compress_error=True,
        syntax_version=profile,
    )

    assert payload == before
    assert compressed == before


@pytest.mark.parametrize("profile,field_name,payload", FIELD_VARIANT_MATRIX_CASES)
def test_result_toggle_matrix_preserves_all_path_field_spellings(
    profile, field_name, payload
):
    before = copy.deepcopy(payload)

    compressed = apply_aecon_compression(
        payload,
        compress_result=False,
        compress_error=True,
        syntax_version=profile,
    )

    assert payload == before
    assert compressed == before


def test_file_tool_classifier_uses_exact_or_namespaced_names():
    assert _is_file_tool("read_file")
    assert _is_file_tool("fs.read_file")
    assert _is_file_tool("cat")
    assert not _is_file_tool("catalog")
    assert not _is_file_tool("concatenate")


@pytest.mark.parametrize("profile,tool_name", NORMALIZER_MATRIX_CASES)
def test_normalizer_matrix_reaches_consumer_frame_or_json(profile, tool_name):
    ctx = _normalize_tool_result(profile, tool_name, WINDOWS_PATHS)

    assert WINDOWS_PATHS[0] not in ctx.last_raw
    if profile == "unicode_frame_v1":
        assert "path_base=" + WINDOWS_BASE in ctx.last_raw
        assert "result=「\n" in ctx.last_raw
        assert "streams\\req-775b2e5e.ndjson" in ctx.last_raw
    else:
        payload = json.loads(ctx.last_raw)
        assert payload[tool_name]["path_base"] == WINDOWS_BASE
        assert payload[tool_name]["items"] == WINDOWS_RELATIVE


@pytest.mark.parametrize("profile,tool_name", NORMALIZER_OFF_MATRIX_CASES)
def test_normalizer_matrix_master_toggle_preserves_absolute_paths(profile, tool_name):
    ctx = _normalize_tool_result(
        profile,
        tool_name,
        WINDOWS_PATHS,
        use_output_compression=False,
    )

    assert "path_base=" not in ctx.last_raw
    if profile == "unicode_frame_v1":
        assert WINDOWS_PATHS[0] in ctx.last_raw
    else:
        payload = json.loads(ctx.last_raw)
        assert payload[tool_name] == WINDOWS_PATHS
