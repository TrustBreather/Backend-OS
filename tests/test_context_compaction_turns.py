import threading
import uuid

import pytest

import bridge_core.pipeline.prompt_builder as prompt_builder
import swarm_engine as swarm_engine_module
from bridge_core.context_compactor import (
    AUTO_COMPACTION_PROMPT,
    AUTO_COMPACTION_REMINDER,
    get_client_turn_progress,
    get_latest_client_turn_progress,
    register_client_turn_and_maybe_prompt,
    reset_client_turns,
)
from bridge_core.pipeline.context import PipelineContext
from swarm_engine import SwarmEngine, SwarmTab


def test_turn_threshold_prompts_on_next_round_once_and_resets():
    key = f"test-turn-threshold-{uuid.uuid4().hex}"

    assert register_client_turn_and_maybe_prompt(key, threshold=3) == ""
    assert register_client_turn_and_maybe_prompt(key, threshold=3) == ""
    assert register_client_turn_and_maybe_prompt(key, threshold=3) == ""
    assert register_client_turn_and_maybe_prompt(key, threshold=3) == AUTO_COMPACTION_PROMPT
    assert register_client_turn_and_maybe_prompt(key, threshold=3) == AUTO_COMPACTION_REMINDER

    reset_client_turns(key)
    assert register_client_turn_and_maybe_prompt(key, threshold=3) == ""


def test_turn_progress_snapshot_is_read_only_and_marks_pending_after_threshold():
    key = f"test-turn-progress-{uuid.uuid4().hex}"

    try:
        assert register_client_turn_and_maybe_prompt(key, threshold=3, tab_id=731) == ""
        first = get_client_turn_progress(731, threshold=3)
        assert first["available"] is True
        assert first["turns"] == 1
        assert first["progress"] == pytest.approx(1 / 3)
        assert first["state"] == "tracking"

        # Repeated reads must not advance the authoritative counter.
        assert get_client_turn_progress(731, threshold=3)["turns"] == 1

        assert register_client_turn_and_maybe_prompt(key, threshold=3, tab_id=731) == ""
        assert register_client_turn_and_maybe_prompt(key, threshold=3, tab_id=731) == ""
        at_threshold = get_client_turn_progress(731, threshold=3)
        assert at_threshold["turns"] == 3
        assert at_threshold["progress"] == 1.0
        assert at_threshold["state"] == "tracking"

        assert register_client_turn_and_maybe_prompt(key, threshold=3, tab_id=731) == AUTO_COMPACTION_PROMPT
        pending = get_client_turn_progress(731, threshold=3)
        assert pending["turns"] == 3
        assert pending["progress"] == 1.0
        assert pending["state"] == "pending"

        latest = get_latest_client_turn_progress(threshold=3)
        assert latest["tab_id"] == 731
        assert latest["source"] == "v1_chat_completion"
        assert latest["state"] == "pending"
    finally:
        reset_client_turns(key)


def test_auto_compaction_prompt_requires_exhaustive_checkpoint_language():
    assert "backendos_compact_context" in AUTO_COMPACTION_PROMPT
    assert "exhaustive" in AUTO_COMPACTION_PROMPT
    assert "not short, abstract, or distilled" in AUTO_COMPACTION_PROMPT
    assert "planning cue, not an immediate tool command" in AUTO_COMPACTION_PROMPT
    assert "after a meaningful tool result" in AUTO_COMPACTION_PROMPT
    assert "final plain-text output closes the tool-result loop" in AUTO_COMPACTION_PROMPT
    assert "exhaustive, self-contained" in AUTO_COMPACTION_PROMPT
    assert "user intent/corrections" in AUTO_COMPACTION_PROMPT
    assert "TODOs/tasks/goals" in AUTO_COMPACTION_PROMPT
    assert "TODO/planning tool or list exists" in AUTO_COMPACTION_PROMPT
    assert "avoid duplicates or restarts" in AUTO_COMPACTION_PROMPT
    assert "final plain-text output" in AUTO_COMPACTION_PROMPT
    assert "exact files, paths, symbols" in AUTO_COMPACTION_PROMPT
    assert "errors, retries" in AUTO_COMPACTION_PROMPT
    assert "exact next actions" in AUTO_COMPACTION_PROMPT


@pytest.mark.asyncio
async def test_prompt_builder_injects_handoff_on_next_v1_client_round(monkeypatch):
    tab_id = 77
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        tab_id: SwarmTab(tab_id=tab_id, role="backend-os-browser", last_seen=0.0),
    }
    engine.pending_injections = {tab_id: []}
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {tab_id})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    conversation_id = f"prompt-builder-{uuid.uuid4().hex}"

    def make_context(content):
        ctx = PipelineContext(
            request=None,
            body={"metadata": {"conversation_id": conversation_id}},
            messages=[{"role": "user", "content": content}],
            model=f"backend-os-tab-{tab_id}",
            tools=[],
            bridge_settings={
                "inject_line_numbers": False,
                "native_context_compaction_enabled": True,
                "context_compaction_turn_threshold": 1,
            },
        )
        ctx.last_raw = content
        ctx.tool_result_grammar_reminder_enabled = True
        return ctx

    first = await prompt_builder.PromptBuilder.build_final_payload(
        make_context("first client turn"),
        client=None,
    )
    second = await prompt_builder.PromptBuilder.build_final_payload(
        make_context("second client turn"),
        client=None,
    )

    assert AUTO_COMPACTION_PROMPT not in first.final_prompt
    assert "second client turn" in second.final_prompt
    assert AUTO_COMPACTION_PROMPT in second.final_prompt

    third = await prompt_builder.PromptBuilder.build_final_payload(
        make_context("third client turn"),
        client=None,
    )
    assert "third client turn" in third.final_prompt
    assert AUTO_COMPACTION_REMINDER in third.final_prompt
    assert AUTO_COMPACTION_REMINDER == (
        "[BACKENDOS CONTEXT HANDOFF — STILL PENDING]\n"
        "Choose a suitable point in the current task, now or after a later user message or tool result, "
        "and call `backendos_compact_context` before sending a final plain-text response while any "
        "TODO, task, or goal remains. Here, final plain-text means ending your turn without a tool call "
        "or waiting for a tool result; that would stop the current tool loop before unfinished work is "
        "handed off."
    )


@pytest.mark.asyncio
async def test_handoff_prompt_precedes_tool_grammar_reminder(monkeypatch):
    tab_id = 78
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        tab_id: SwarmTab(tab_id=tab_id, role="backend-os-browser", last_seen=0.0),
    }
    engine.pending_injections = {tab_id: []}
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {tab_id})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    conversation_id = f"ordering-{uuid.uuid4().hex}"

    def make_context(content):
        ctx = PipelineContext(
            request=None,
            body={"metadata": {"conversation_id": conversation_id}},
            messages=[{"role": "user", "content": content}],
            model=f"backend-os-tab-{tab_id}",
            tools=[],
            bridge_settings={
                "inject_line_numbers": False,
                "native_context_compaction_enabled": True,
                "context_compaction_turn_threshold": 1,
                "tool_result_grammar_reminder_enabled": True,
            },
        )
        ctx.last_raw = content
        ctx.tool_result_grammar_reminder_enabled = True
        return ctx

    await prompt_builder.PromptBuilder.build_final_payload(
        make_context("first ordering turn"),
        client=None,
    )
    result = await prompt_builder.PromptBuilder.build_final_payload(
        make_context("second ordering turn"),
        client=None,
    )

    handoff_index = result.final_prompt.index(AUTO_COMPACTION_PROMPT)
    reminder_index = result.final_prompt.index("[Tool grammar reminder]")
    assert handoff_index < reminder_index
