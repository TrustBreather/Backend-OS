import json

import pytest

from bridge_core.native_protocol import find_native_tool_block, iter_native_tool_blocks
from bridge_core.native_grammar_profiles import resolve_native_grammar_profile
from bridge_core.native_tool_result_frames import format_tool_result_frame
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.message_normalizer import MessageNormalizer
import bridge_core.pipeline.prompt_builder as prompt_builder


def test_unicode_result_frame_keeps_call_link_and_multiline_shape():
    frame = format_tool_result_frame(
        tool_name="pwsh",
        tool_call_id="call_pwsh_7c31d4",
        status="success",
        exit_code=0,
        payload=["entries: 243\nsum compressed: 30038164"],
    )

    assert frame == (
        "⟶tool_result pwsh\n"
        "id=pwsh_7c31d4\n"
        "exit_code=0\n"
        "result=「\n"
        "entries: 243\n"
        "sum compressed: 30038164\n"
        "」\n"
        "⟵"
    )
    assert "tool_call_id=" not in frame

    profile = resolve_native_grammar_profile("unicode_frame_v1")
    assert find_native_tool_block(frame, profile=profile) is None
    assert list(iter_native_tool_blocks(frame, profile=profile)) == []


def test_unicode_result_frame_keeps_nondefault_metadata():
    frame = format_tool_result_frame(
        tool_name="pwsh",
        tool_call_id="call-error",
        status="error",
        payload=["first", "second"],
    )

    assert "status=error" in frame
    assert "result_type=array" in frame
    assert "status=success" not in frame
    assert "result_type=text" not in frame


def test_unicode_result_frames_keep_duplicate_tool_calls_separate():
    from bridge_core.native_tool_result_frames import format_tool_result_frames

    text = format_tool_result_frames(
        [
            {
                "tool_name": "pwsh",
                "tool_call_id": "call_first",
                "payload": ["first"],
            },
            {
                "tool_name": "pwsh",
                "tool_call_id": "call_second",
                "payload": ["second"],
            },
        ],
        open_marker="⟶tool_result",
        close_marker="⟵",
    )

    assert text.index("id=first") < text.index("id=second")
    assert text.count("⟶tool_result pwsh") == 2
    assert text.count("⟵") == 2


def test_unicode_result_frames_coalesce_consecutive_same_call_id():
    from bridge_core.native_tool_result_frames import format_tool_result_frames

    text = format_tool_result_frames(
        [
            {
                "tool_name": "pwsh",
                "tool_call_id": "call_repeated",
                "payload": ["first"],
            },
            {
                "tool_name": "pwsh",
                "tool_call_id": "call_repeated",
                "payload": ["second"],
            },
        ]
    )

    assert text.count("id=repeated") == 1
    assert text.count("⟶tool_result pwsh") == 1
    assert "result[0]=first" in text
    assert "result[1]=second" in text


def test_path_base_frames_do_not_coalesce_different_result_contexts():
    from bridge_core.native_tool_result_frames import format_tool_result_frames

    text = format_tool_result_frames(
        [
            {
                "tool_name": "pwsh",
                "tool_call_id": "call_paths",
                "path_base": "C:\\workspace\\",
                "payload": "src\\alpha.py",
            },
            {
                "tool_name": "pwsh",
                "tool_call_id": "call_paths",
                "path_base": "D:\\other\\",
                "payload": "src\\beta.py",
            },
        ]
    )

    assert text.count("⟶tool_result pwsh") == 2
    assert "path_base=C:\\workspace\\" in text
    assert "path_base=D:\\other\\" in text


def test_reserved_unicode_cdata_close_falls_back_to_lossless_json_text():
    frame = format_tool_result_frame(
        tool_name="pwsh",
        tool_call_id="call-danger",
        payload=["before\n」\nafter"],
    )

    assert "result_type=text" not in frame
    assert 'result_json="before\\n」\\nafter"' in frame
    assert "result=「" not in frame


def test_message_normalizer_renders_unicode_result_frames_without_merging_calls():
    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "tool",
                "name": "write",
                "tool_call_id": "call_write",
                "content": json.dumps(["written"]),
            },
            {
                "role": "tool",
                "name": "pwsh",
                "tool_call_id": "call_pwsh",
                "content": json.dumps(["line one\nline two"]),
            },
        ],
        bridge_settings={
            "native_grammar_syntax_version": "unicode_frame_v1",
            "use_output_compression": False,
        },
    )

    MessageNormalizer.format_chat_history(ctx)

    assert ctx.last_raw_is_native_tool_result_frame is True
    assert ctx.last_raw.index("⟶tool_result write") < ctx.last_raw.index(
        "⟶tool_result pwsh"
    )
    assert "id=write" in ctx.last_raw
    assert "id=pwsh" in ctx.last_raw
    assert "result=「\nline one\nline two\n」" in ctx.last_raw


def test_result_name_resolves_from_structured_assistant_tool_call_id():
    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "call-grep-1",
                        "type": "function",
                        "function": {"name": "grep", "arguments": "{}"},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call-grep-1",
                "content": json.dumps(["Found 4 matches"]),
            },
        ],
        tools=[
            {
                "type": "function",
                "function": {"name": "grep", "parameters": {"type": "object"}},
            }
        ],
        bridge_settings={"native_grammar_syntax_version": "unicode_frame_v1"},
    )

    MessageNormalizer.format_chat_history(ctx)

    assert "⟶tool_result grep" in ctx.last_raw
    assert "⟶tool_result unknown_tool" not in ctx.last_raw


def test_result_name_resolves_native_calls_by_order_against_schema():
    native_calls = (
        "⟶tool grep\n"
        "pattern=BASE\n"
        "path=C:\\workspace\n"
        "⟵\n"
        "⟶tool edit\n"
        "file_path=C:\\workspace\\goal.md\n"
        "⟵"
    )
    ctx = PipelineContext(
        request=None,
        messages=[
            {"role": "assistant", "content": native_calls},
            {
                "role": "tool",
                "tool_call_id": "call-native-1",
                "content": json.dumps(["grep result"]),
            },
            {
                "role": "tool",
                "tool_call_id": "call-native-2",
                "content": json.dumps(["edit result"]),
            },
        ],
        tools=[
            {"type": "function", "function": {"name": "grep"}},
            {"type": "function", "function": {"name": "edit"}},
        ],
        bridge_settings={"native_grammar_syntax_version": "unicode_frame_v1"},
    )

    MessageNormalizer.format_chat_history(ctx)

    assert ctx.last_raw.index("⟶tool_result grep") < ctx.last_raw.index(
        "⟶tool_result edit"
    )
    assert "⟶tool_result unknown_tool" not in ctx.last_raw


def test_result_name_does_not_accept_undeclared_structured_tool_call():
    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "call-undeclared",
                        "function": {"name": "not_in_schema", "arguments": "{}"},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call-undeclared",
                "content": json.dumps(["untrusted result"]),
            },
        ],
        tools=[
            {
                "type": "function",
                "function": {"name": "grep", "parameters": {"type": "object"}},
            }
        ],
        bridge_settings={"native_grammar_syntax_version": "unicode_frame_v1"},
    )

    MessageNormalizer.format_chat_history(ctx)

    assert "⟶tool_result unknown_tool" in ctx.last_raw


@pytest.mark.parametrize("profile", ["standard", "beta", "unicode_batch_v1"])
def test_non_frame_profiles_keep_json_result_shape(profile):
    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "tool",
                "name": "pwsh",
                "tool_call_id": "call-legacy",
                "content": json.dumps(["ok"]),
            }
        ],
        bridge_settings={"native_grammar_syntax_version": profile},
    )

    MessageNormalizer.format_chat_history(ctx)

    assert json.loads(ctx.last_raw) == {"pwsh": ["ok"]}
    assert ctx.last_raw_is_native_tool_result_frame is False


@pytest.mark.parametrize("profile", ["standard", "beta", "unicode_batch_v1"])
def test_native_non_frame_profiles_use_clean_result_frame_when_enabled(profile):
    path_items = [
        rf"C:\workspace\src\file_{index}.py"
        for index in range(10)
    ]
    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "tool",
                "name": "read_file",
                "tool_call_id": "call-clean-result",
                "content": json.dumps(
                    path_items
                ),
            }
        ],
        bridge_settings={
            "native_grammar_syntax_version": profile,
            "use_native_grammar_protocol": True,
            "use_output_compression": True,
            "aecon_compress_result": True,
        },
    )

    MessageNormalizer.format_chat_history(ctx)

    ascii_result_profile = profile in {"standard", "beta", "unicode_batch_v1"}
    expected_open = ":::tool_result read_file\n" if ascii_result_profile else "⟶tool_result read_file\n"
    standard_beta_cdata = profile in {"standard", "beta"}
    expected_cdata_open = "<![CDATA[" if standard_beta_cdata else "「"
    expected_cdata_close = "]] >".replace(" ", "") if standard_beta_cdata else "」"
    expected_close = ":::" if ascii_result_profile else "⟵"
    assert ctx.last_raw.startswith(expected_open)
    assert "path_base=C:\\workspace\\" in ctx.last_raw
    assert ctx.last_raw.index("path_base=") < ctx.last_raw.index("result=")
    assert f"result={expected_cdata_open}" in ctx.last_raw
    assert expected_cdata_close in ctx.last_raw
    assert ctx.last_raw.endswith(f"\n{expected_close}")
    assert "@@aliases" not in ctx.last_raw
    assert "@@common_prefix" not in ctx.last_raw
    assert ctx.last_raw_is_native_tool_result_frame is True


@pytest.mark.parametrize(
    "profile",
    ["standard", "beta", "unicode_batch_v1", "unicode_frame_v1"],
)
def test_native_result_frame_keeps_object_result_and_moves_compression_metadata_outside(
    profile,
):
    items = [
        {
            "query": f"git --no-pager status --short {index}",
            "result": (
                "The command's output could not be captured through shell integration. "
                "C:\\workspace\\src\\file_"
                f"{index}.py"
            ),
            "success": True,
        }
        for index in range(3)
    ]
    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "tool",
                "name": "run_commands",
                "tool_call_id": "call-explicit-object-result",
                "content": json.dumps(items),
            }
        ],
        bridge_settings={
            "native_grammar_syntax_version": profile,
            "use_native_grammar_protocol": True,
            "use_output_compression": True,
            "aecon_compress_result": True,
            "aecon_compress_error": True,
        },
    )

    MessageNormalizer.format_chat_history(ctx)

    is_standard_beta = profile in {"standard", "beta"}
    ascii_result_profile = profile in {"standard", "beta", "unicode_batch_v1"}
    expected_open = (
        ":::tool_result run_commands\n"
        if ascii_result_profile
        else "⟶tool_result run_commands\n"
    )
    standard_beta_cdata = profile in {"standard", "beta"}
    expected_cdata_open = "<![CDATA[" if standard_beta_cdata else "「"
    expected_cdata_close = "]] >".replace(" ", "") if standard_beta_cdata else "」"
    expected_close = ":::" if ascii_result_profile else "⟵"
    assert ctx.last_raw.startswith(expected_open)
    assert "result_type=json" in ctx.last_raw
    assert f"result_json={expected_cdata_open}" in ctx.last_raw
    assert expected_cdata_close in ctx.last_raw
    assert ctx.last_raw.endswith(f"\n{expected_close}")
    if is_standard_beta:
        assert "@@common_prefix=" in ctx.last_raw
        assert "@@aliases=" in ctx.last_raw
        assert ctx.last_raw.index("@@aliases=") < ctx.last_raw.index("result_json=")
        assert '"query": "@@' in ctx.last_raw.split("result_json=", 1)[1]
        assert '"result": "@@' in ctx.last_raw.split("result_json=", 1)[1]
        assert "「" not in ctx.last_raw
        assert "」" not in ctx.last_raw
    elif profile == "unicode_batch_v1":
        assert '"result": "The command\'s output could not be captured' in ctx.last_raw
        assert "@@aliases" not in ctx.last_raw
        assert "@@common_prefix" not in ctx.last_raw
    else:
        assert '"result": "The command\'s output could not be captured' in ctx.last_raw
        assert "@@aliases" not in ctx.last_raw
        assert "@@common_prefix" not in ctx.last_raw


def test_unicode_result_frame_places_path_base_before_result():
    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "tool",
                "name": "pwsh",
                "tool_call_id": "call_compress",
                "content": json.dumps(
                    [
                        rf"C:\Users\NCO\OneDrive\Desktop\workspace\file_{index}.txt"
                        for index in range(10)
                    ]
                ),
            }
        ],
        bridge_settings={
            "native_grammar_syntax_version": "unicode_frame_v1",
            "use_output_compression": True,
            "aecon_compress_result": True,
            "aecon_compress_error": True,
        },
    )

    MessageNormalizer.format_chat_history(ctx)

    assert "⟶tool_result pwsh" in ctx.last_raw
    assert "id=compress" in ctx.last_raw
    assert "path_base=C:\\Users\\NCO\\OneDrive\\Desktop\\" in ctx.last_raw
    assert "result=「\nworkspace\\file_0.txt" in ctx.last_raw
    assert ctx.last_raw.index("path_base=") < ctx.last_raw.index("result=「")
    assert "@@aliases" not in ctx.last_raw
    assert "@@common_prefix" not in ctx.last_raw
    assert "@@+" not in ctx.last_raw
    assert "+= " not in ctx.last_raw
    assert "@@end" not in ctx.last_raw
    assert find_native_tool_block(
        ctx.last_raw,
        profile=resolve_native_grammar_profile("unicode_frame_v1"),
    ) is None


def test_unicode_result_frame_does_not_add_path_base_to_mixed_text():
    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "tool",
                "name": "pwsh",
                "tool_call_id": "call-mixed",
                "content": json.dumps(
                    [
                        "C:\\workspace\\src\\alpha.py\nnot a path",
                        "C:\\workspace\\src\\beta.py",
                    ]
                ),
            }
        ],
        bridge_settings={
            "native_grammar_syntax_version": "unicode_frame_v1",
            "use_output_compression": True,
            "aecon_compress_result": True,
        },
    )

    MessageNormalizer.format_chat_history(ctx)

    assert "path_base=" not in ctx.last_raw
    assert "C:\\workspace\\src\\alpha.py" in ctx.last_raw
    assert "not a path" in ctx.last_raw


@pytest.mark.asyncio
async def test_prompt_builder_preserves_unicode_result_frame_layout(monkeypatch):
    monkeypatch.setattr(prompt_builder, "initiated_tabs", set())
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    ctx = PipelineContext(
        request=None,
        messages=[{"role": "tool", "name": "pwsh", "content": "result"}],
        model="backend-os-tab-998877",
        tools=[],
        bridge_settings={"inject_line_numbers": True},
    )
    ctx.last_raw = (
        "⟶tool_result pwsh\n"
        "id=pwsh\n"
        "result=「\n"
        "hello\n"
        "」\n"
        "⟵"
    )
    ctx.last_raw_is_native_tool_result_frame = True

    await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert "1: ⟶tool_result" not in ctx.final_prompt
    assert "⟶tool_result pwsh\nid=pwsh" in ctx.final_prompt
