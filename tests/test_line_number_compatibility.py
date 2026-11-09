import json
import threading
import random

import pytest

import bridge_core.utils as bridge_utils
from bridge_core.utils import (
    add_line_numbers_to_content,
    clean_user_message,
)
from bridge_core.settings_manager import _normalize_bridge_settings
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.message_normalizer import MessageNormalizer
import bridge_core.pipeline.prompt_builder as prompt_builder
import swarm_engine as swarm_engine_module
from swarm_engine import SwarmEngine, SwarmTab


def _minimal_engine(tab_id=77, pending=None):
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        tab_id: SwarmTab(tab_id=tab_id, role="backend-os-browser", last_seen=0.0),
    }
    engine.pending_injections = {tab_id: list(pending or [])}
    return engine


def _patch_prompt_builder(monkeypatch, *, initiated=True, pending=None):
    tab_id = 77
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", _minimal_engine(pending=pending))
    monkeypatch.setattr(prompt_builder, "get_target_tab_id", lambda *_args, **_kwargs: _async_value(tab_id))
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {tab_id} if initiated else set())
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})
    return tab_id


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("single", "alpha"),
        ("lf", "alpha\nbeta\ngamma"),
        ("crlf", "alpha\r\nbeta\r\ngamma"),
        ("blank-middle", "alpha\n\nbeta"),
        ("leading-blank", "\nalpha"),
        ("trailing-newline", "alpha\n"),
        ("two-trailing-newlines", "alpha\n\n"),
        ("unicode-native-looking-content", "＠ files\n＋ path = src/app.py\n－"),
    ],
)
def test_line_numbers_preserve_actual_content_lines(name, content):
    numbered = add_line_numbers_to_content(content)
    source_lines = content.splitlines(keepends=True)
    numbered_lines = numbered.splitlines(keepends=True)

    assert len(numbered_lines) == len(source_lines), name
    for index, (source_line, numbered_line) in enumerate(
        zip(source_lines, numbered_lines),
        start=1,
    ):
        expected = source_line
        assert numbered_line == expected, name


def test_line_numbering_keeps_empty_content_empty():
    assert add_line_numbers_to_content("") == ""


def test_result_line_numbering_uses_actual_newlines_in_decoded_text_values():
    payload = {
        "metadata": "keep unchanged",
        "arbitrary_text": "alpha\nbeta\n",
        "nested": [{"another_text": "gamma\ndelta"}],
    }

    numbered = add_line_numbers_to_content(payload)

    assert numbered == {
        "metadata": "keep unchanged",
        "arbitrary_text": "alpha\nbeta\n",
        "nested": [{"another_text": "gamma\ndelta"}],
    }


def test_result_line_numbering_preserves_explicit_fs_read_markers():
    value = {"arbitrary_text": "   7 | alpha\n   8 | beta"}

    assert add_line_numbers_to_content(value) == value


def test_line_numbering_keeps_literal_newline_tokens_and_numbers_after_them():
    content = r"alpha\nbeta\ngamma"

    assert add_line_numbers_to_content(content) == r"alpha\n1beta\n2gamma"


@pytest.mark.parametrize(
    ("case_name", "content", "expected"),
    [
        ("single-line", "alpha", "alpha"),
        ("lf", "alpha\nbeta\ngamma", "alpha\nbeta\ngamma"),
        ("crlf", "alpha\r\nbeta\r\ngamma", "alpha\r\nbeta\r\ngamma"),
        ("literal-lf-token", r"alpha\nbeta\ngamma", r"alpha\n1beta\n2gamma"),
        ("literal-trailing-lf-token", r"alpha\n", r"alpha\n"),
        ("blank-line", "alpha\n\nbeta", "alpha\n\nbeta"),
        ("trailing-newline", "alpha\n", "alpha\n"),
    ],
)
@pytest.mark.asyncio
async def test_prompt_payload_line_number_matrix_reflects_original_content(
    monkeypatch,
    case_name,
    content,
    expected,
):
    tab_id = _patch_prompt_builder(monkeypatch)
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "ignored by last_raw"}],
        model=f"backend-os-tab-{tab_id}",
        tools=[],
        bridge_settings={"inject_line_numbers": True},
    )
    ctx.last_raw = content

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.final_prompt == expected, case_name


def test_line_number_compatibility_defaults_off_but_preserves_explicit_value():
    assert _normalize_bridge_settings({})["inject_line_numbers"] is False
    assert _normalize_bridge_settings({"inject_line_numbers": False})["inject_line_numbers"] is False
    assert _normalize_bridge_settings({"inject_line_numbers": True})["inject_line_numbers"] is True


def test_retired_telegram_sender_parser_is_removed():
    assert not hasattr(bridge_utils, "extract_sender_info")


def test_line_numbering_deterministic_chaos_matrix():
    rng = random.Random(20261020)
    newline_choices = ["\n", "\r\n", "\r"]
    fragments = [
        "",
        "plain text",
        "  indented code()  ",
        "1: source-looking text",
        "＠ files",
        "＋ path = src/app.py",
        "emoji 🔧 and C:\\workspace\\main.py",
        "<![CDATA[ literal marker ]]>",
    ]

    cases = []
    for _ in range(256):
        line_count = rng.randrange(1, 9)
        newline = rng.choice(newline_choices)
        lines = [rng.choice(fragments) for _ in range(line_count)]
        content = newline.join(lines)
        if rng.randrange(3) == 0:
            content += newline
        cases.append(content)

    for content in cases:
        numbered = add_line_numbers_to_content(content)
        source_lines = content.splitlines(keepends=True)
        numbered_lines = numbered.splitlines(keepends=True)
        assert len(numbered_lines) == len(source_lines)
        for index, (source_line, numbered_line) in enumerate(
            zip(source_lines, numbered_lines),
            start=1,
        ):
            expected = source_line
            assert numbered_line == expected


def test_telegram_looking_content_is_preserved_before_line_numbering():
    raw = "  [Telegram Alice id:42]\r\n\r\nfirst\r\nsecond\r\n  [message_id: 7]  \r\n"

    cleaned = clean_user_message(raw)

    assert cleaned == raw
    assert add_line_numbers_to_content(cleaned) == (
        "  [Telegram Alice id:42]\r\n"
        "\r\n"
        "first\r\n"
        "second\r\n"
        "  [message_id: 7]  \r\n"
    )


@pytest.mark.asyncio
async def test_prompt_builder_numbers_telegram_looking_content_as_normal_content(monkeypatch):
    tab_id = _patch_prompt_builder(monkeypatch)
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "ignored by last_raw"}],
        model=f"backend-os-tab-{tab_id}",
        tools=[],
        bridge_settings={"inject_line_numbers": True},
    )
    ctx.last_raw = (
        "  [Telegram Alice id:42]\n"
        "first\n"
        "second\n"
        "  [message_id: 7]  \n"
    )

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.final_prompt == (
        "  [Telegram Alice id:42]\n"
        "first\n"
        "second\n"
        "  [message_id: 7]  \n"
    )


@pytest.mark.asyncio
async def test_prompt_builder_preserves_literal_newline_tokens(monkeypatch):
    tab_id = _patch_prompt_builder(monkeypatch)
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "ignored by last_raw"}],
        model=f"backend-os-tab-{tab_id}",
        tools=[],
        bridge_settings={"inject_line_numbers": True},
    )
    ctx.last_raw = r"alpha\nbeta\ngamma"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.final_prompt == r"alpha\n1beta\n2gamma"


@pytest.mark.asyncio
async def test_prompt_builder_numbers_lines_inside_normalized_tool_result(monkeypatch):
    normalizer_ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "tool",
                "name": "read_file",
                "tool_call_id": "call-read-file",
                "content": json.dumps([{"result": "alpha\nbeta"}]),
            }
        ],
        bridge_settings={"inject_line_numbers": True},
    )
    MessageNormalizer.format_chat_history(normalizer_ctx)

    assert normalizer_ctx.last_raw_is_tool_result is True
    assert json.loads(normalizer_ctx.last_raw) == {
        "read_file": [{"result": "alpha\n1beta"}]
    }

    tab_id = _patch_prompt_builder(monkeypatch)
    prompt_ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "ignored by normalized result"}],
        model=f"backend-os-tab-{tab_id}",
        tools=[],
        bridge_settings={"inject_line_numbers": True},
        last_raw=normalizer_ctx.last_raw,
        last_raw_is_tool_result=normalizer_ctx.last_raw_is_tool_result,
    )

    result = await prompt_builder.PromptBuilder.build_final_payload(prompt_ctx, client=None)

    assert json.loads(result.final_prompt) == {
        "read_file": [{"result": "alpha\n1beta"}]
    }
    assert not result.final_prompt.startswith("1: {")


def test_message_normalizer_numbers_multiline_native_payload():
    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "tool",
                "name": "read_files",
                "tool_call_id": "call-read-files",
                "content": json.dumps(
                    [{"query": "status.txt", "result": "alpha\nbeta", "success": True}]
                ),
            }
        ],
        bridge_settings={
            "inject_line_numbers": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "use_native_grammar_protocol": True,
        },
    )

    MessageNormalizer.format_chat_history(ctx)

    result_json = ctx.last_raw.split("result_json=「\n", 1)[1].split("\n」", 1)[0]
    assert json.loads(result_json)[0]["result"] == "alpha\n1beta"
    assert "⟶tool_result read_files" in ctx.last_raw
    assert "⟵" in ctx.last_raw


def test_message_normalizer_preserves_literal_newline_token_in_serialized_payload():
    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "tool",
                "name": "probe",
                "tool_call_id": "call-probe-literal",
                "content": json.dumps([{"value": r"alpha\nbeta"}]),
            }
        ],
        bridge_settings={"inject_line_numbers": True},
    )

    MessageNormalizer.format_chat_history(ctx)

    payload = json.loads(ctx.last_raw)
    assert payload["probe"][0]["value"] == r"alpha\n1beta"
    assert r"\n1beta" in ctx.last_raw


def test_message_normalizer_leaves_result_values_unchanged_when_toggle_is_off():
    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "tool",
                "name": "read_files",
                "tool_call_id": "call-read-files-off",
                "content": json.dumps([{"arbitrary_text": "alpha\nbeta"}]),
            }
        ],
        bridge_settings={"inject_line_numbers": False},
    )

    MessageNormalizer.format_chat_history(ctx)

    assert json.loads(ctx.last_raw) == {
        "read_files": [{"arbitrary_text": "alpha\nbeta"}]
    }


@pytest.mark.asyncio
async def test_prompt_builder_line_number_toggle_off_keeps_cleaned_multiline_content(monkeypatch):
    tab_id = _patch_prompt_builder(monkeypatch)
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "ignored by last_raw"}],
        model=f"backend-os-tab-{tab_id}",
        tools=[],
        bridge_settings={"inject_line_numbers": False},
    )
    ctx.last_raw = (
        "[Telegram Alice id:42]\n"
        "first\n"
        "second\n"
        "[message_id: 7]  "
    )

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.final_prompt == "[Telegram Alice id:42]\nfirst\nsecond\n[message_id: 7]  "


@pytest.mark.asyncio
async def test_prompt_builder_keeps_line_numbers_relative_when_wrappers_are_present(monkeypatch):
    tab_id = _patch_prompt_builder(monkeypatch, initiated=False)
    monkeypatch.setattr(
        prompt_builder,
        "build_initial_system_prompt",
        lambda *_args, **_kwargs: "[SYSTEM]\nwrapper line",
    )
    monkeypatch.setattr(
        prompt_builder,
        "build_tool_guidance",
        lambda _tools, **_kwargs: "[TOOLS]",
    )

    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "ignored by last_raw"}],
        model=f"backend-os-tab-{tab_id}",
        tools=[{"type": "function", "function": {"name": "read_file"}}],
        bridge_settings={"inject_line_numbers": True},
    )
    ctx.last_raw = "[Telegram Alice id:42]\nfirst\nsecond"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.final_prompt.endswith(
        "[TURN INPUT]\n[Telegram Alice id:42]\nfirst\nsecond"
    )
    assert "[USER IDENTITY]" not in result.final_prompt
    assert "1[SYSTEM]" not in result.final_prompt
    assert "1[TOOLS]" not in result.final_prompt


@pytest.mark.asyncio
async def test_prompt_builder_prepends_pending_note_without_relabeling_turn_lines(monkeypatch):
    tab_id = _patch_prompt_builder(
        monkeypatch,
        pending=[{"prompt": "PENDING NOTE"}],
    )
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "ignored by last_raw"}],
        model=f"backend-os-tab-{tab_id}",
        tools=[],
        bridge_settings={"inject_line_numbers": True},
    )
    ctx.last_raw = "first\nsecond"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.final_prompt == "PENDING NOTE\n\nfirst\nsecond"


@pytest.mark.asyncio
async def test_prompt_builder_keeps_task_bound_chat_queue_entries(monkeypatch):
    queued_chat = {
        "prompt": "earlier V1 request",
        "mission_id": "ext:abc123",
        "task_id": "req-earlier",
        "submit_enabled": False,
    }
    tab_id = _patch_prompt_builder(
        monkeypatch,
        pending=[
            {"prompt": "PENDING NOTE"},
            queued_chat,
        ],
    )
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "ignored by last_raw"}],
        model=f"backend-os-tab-{tab_id}",
        tools=[],
        bridge_settings={"inject_line_numbers": True},
    )
    ctx.last_raw = "later request"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    # Operational notes still join the next V1 prompt, while an earlier
    # task-bound chat job keeps its own FIFO position and response identity.
    assert result.final_prompt == "PENDING NOTE\n\nlater request"
    assert swarm_engine_module.swarm_engine.pending_injections[tab_id] == [queued_chat]


async def _async_value(value):
    return value
