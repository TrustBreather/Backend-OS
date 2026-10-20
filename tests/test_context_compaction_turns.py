import threading
import uuid

import pytest

import bridge_core.pipeline.prompt_builder as prompt_builder
import swarm_engine as swarm_engine_module
from bridge_core.context_compactor import (
    AUTO_COMPACTION_PROMPT,
    AUTO_COMPACTION_REMINDER,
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


def test_auto_compaction_prompt_requires_exhaustive_checkpoint_language():
    assert "backendos_compact_context" in AUTO_COMPACTION_PROMPT
    assert "exhaustive" in AUTO_COMPACTION_PROMPT
    assert "not a short summary" in AUTO_COMPACTION_PROMPT
    assert "gentle planning signal" in AUTO_COMPACTION_PROMPT
    assert "not an immediate command" in AUTO_COMPACTION_PROMPT
    assert "If compacting is not useful yet" in AUTO_COMPACTION_PROMPT
    assert "every todo, task, or goal is complete" in AUTO_COMPACTION_PROMPT
    assert "next session can resume and finish" in AUTO_COMPACTION_PROMPT
    assert "should not prepare another compaction" in AUTO_COMPACTION_PROMPT
    assert "plain-text final response" in AUTO_COMPACTION_PROMPT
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
    assert "[BACKENDOS CONTEXT HANDOFF — NOTE]" in AUTO_COMPACTION_REMINDER
    assert "Continue normally if not" in AUTO_COMPACTION_REMINDER
    assert "meaningful work remains" in AUTO_COMPACTION_REMINDER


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
