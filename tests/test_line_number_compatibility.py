import threading
import random

import pytest

import bridge_core.utils as bridge_utils
from bridge_core.utils import add_line_numbers, clean_user_message
from bridge_core.settings_manager import _normalize_bridge_settings
from bridge_core.pipeline.context import PipelineContext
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
    numbered = add_line_numbers(content)
    source_lines = content.splitlines(keepends=True)
    numbered_lines = numbered.splitlines(keepends=True)

    assert len(numbered_lines) == len(source_lines), name
    for index, (source_line, numbered_line) in enumerate(
        zip(source_lines, numbered_lines),
        start=1,
    ):
        assert numbered_line == f"{index}: {source_line}", name


def test_line_numbering_keeps_empty_content_empty():
    assert add_line_numbers("") == ""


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
        numbered = add_line_numbers(content)
        source_lines = content.splitlines(keepends=True)
        numbered_lines = numbered.splitlines(keepends=True)
        assert len(numbered_lines) == len(source_lines)
        for index, (source_line, numbered_line) in enumerate(
            zip(source_lines, numbered_lines),
            start=1,
        ):
            assert numbered_line == f"{index}: {source_line}"


def test_telegram_looking_content_is_preserved_before_line_numbering():
    raw = "  [Telegram Alice id:42]\r\n\r\nfirst\r\nsecond\r\n  [message_id: 7]  \r\n"

    cleaned = clean_user_message(raw)

    assert cleaned == "[Telegram Alice id:42]\r\n\r\nfirst\r\nsecond\r\n  [message_id: 7]"
    assert add_line_numbers(cleaned) == (
        "1: [Telegram Alice id:42]\r\n"
        "2: \r\n"
        "3: first\r\n"
        "4: second\r\n"
        "5:   [message_id: 7]"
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
        "1: [Telegram Alice id:42]\n"
        "2: first\n"
        "3: second\n"
        "4:   [message_id: 7]"
    )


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

    assert result.final_prompt == "[Telegram Alice id:42]\nfirst\nsecond\n[message_id: 7]"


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
        "[TURN INPUT]\n1: [Telegram Alice id:42]\n2: first\n3: second"
    )
    assert "[USER IDENTITY]" not in result.final_prompt
    assert "1: [SYSTEM]" not in result.final_prompt
    assert "1: [TOOLS]" not in result.final_prompt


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

    assert result.final_prompt == "PENDING NOTE\n\n1: first\n2: second"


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
    assert result.final_prompt == "PENDING NOTE\n\n1: later request"
    assert swarm_engine_module.swarm_engine.pending_injections[tab_id] == [queued_chat]


async def _async_value(value):
    return value
