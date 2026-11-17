"""Cross-layer regression coverage for the popup-owned primary V1 Client."""

import threading
import time
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import openai_bridge
import swarm_engine as swarm_engine_module
import swarm.endpoints as swarm_endpoints
import bridge_core.pipeline.prompt_builder as prompt_builder
import bridge_core.pipeline.stream_orchestrator as stream_orchestrator
from api.models import SwarmExternalEnqueueRequest
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.kernel_dispatcher import KernelDispatcher
from bridge_core.pipeline.prompt_builder import PromptBuilder
from swarm_engine import SwarmEngine, SwarmTab


def _isolated_engine():
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine._pending_task_condition = threading.Condition(engine.lock)
    engine.tabs = {
        22: SwarmTab(
            tab_id=22,
            role=openai_bridge.BRIDGE_WORKER_ROLE,
            last_seen=time.time(),
            current_task_payload={
                "task_id": "req-active",
                "submit_enabled": False,
            },
            registration_kind="client",
            stream_external_enabled=True,
            provider="gemini",
        )
    }
    engine.pending_injections = {22: []}
    engine.pending_tab_retirements = {}
    engine.external_results = {}
    engine.external_callbacks = {}
    engine.external_webhook_secrets = {}
    engine.external_parent_tabs = {}
    engine.external_job_metadata = {
        "req-active": {"tab_id": 22, "one_shot": False},
    }
    engine.active_mission = None
    engine.hub_tab_id = None
    engine.save_state = lambda: None
    return engine


class _Response:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class _LoopbackClient:
    def __init__(self, engine):
        self.engine = engine
        self.enqueues = []

    async def get(self, path, headers=None):
        assert path == "/swarm/workers"
        return _Response(payload={"workers": [asdict(tab) for tab in self.engine.tabs.values()]})

    async def post(self, path, json=None, headers=None, timeout=None):
        assert path == "/swarm/external/enqueue"
        self.enqueues.append(dict(json))
        response = await swarm_endpoints.swarm_external_enqueue(
            SwarmExternalEnqueueRequest(**json),
            authorization="Bearer test-token",
        )
        return _Response(payload=response)


def _context(text):
    ctx = PipelineContext(
        request=SimpleNamespace(url=SimpleNamespace(port=3210)),
        body={},
        messages=[{"role": "user", "content": text}],
        stream=False,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "inject_line_numbers": False,
            "image_analysis_policy_enabled": True,
            "native_context_compaction_enabled": False,
            "tool_result_grammar_reminder_enabled": False,
        },
    )
    ctx.last_raw = text
    return ctx


async def _async_value(value):
    return value


@pytest.mark.asyncio
async def test_busy_manual_client_serializes_v1_tasks_without_provision(monkeypatch):
    """A second and third V1 turn retain one manual Client FIFO route."""

    engine = _isolated_engine()
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints, "auth_dep", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "test-token")
    monkeypatch.setattr(
        "bridge_core.pipeline.kernel_dispatcher.get_app_token",
        lambda: "test-token",
    )
    monkeypatch.setattr("bridge_core.pipeline.kernel_dispatcher.log_to_file", lambda *_args: None)
    monkeypatch.setattr(prompt_builder, "register_client_turn_and_maybe_prompt", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(prompt_builder, "claim_for_request", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {22})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "tab_client_override_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})
    openai_bridge.cached_tab_id = None

    try:
        client = _LoopbackClient(engine)

        second = await PromptBuilder.build_final_payload(_context("second turn"), client)
        assert second.target_tab_id == 22
        assert second.actual_enqueue_tab_id == 22
        second = await KernelDispatcher.enqueue_job(second, client)

        # The active turn is still running and the second V1 request is now
        # queued. Building a third prompt must not consume the second task.
        third = await PromptBuilder.build_final_payload(_context("third turn"), client)
        assert "second turn" not in third.final_prompt
        third = await KernelDispatcher.enqueue_job(third, client)

        queued_ids = [task["task_id"] for task in engine.pending_injections[22]]
        assert queued_ids == [second.request_id, third.request_id]
        assert all(payload["tab_id"] == 22 for payload in client.enqueues)

        # The normal stream-completion fence clears only the task that owns
        # it. The Extension's FIFO claim can then pick up the next request.
        assert engine.complete_stream_task("req-active", 22)["cleared"] is True
        claimed_second = engine.get_pending_tasks(22)
        assert claimed_second["task_id"] == second.request_id
        assert engine.complete_stream_task(second.request_id, 22)["cleared"] is True
        claimed_third = engine.get_pending_tasks(22)
        assert claimed_third["task_id"] == third.request_id
    finally:
        openai_bridge.cached_tab_id = None


@pytest.mark.asyncio
async def test_explicit_tab_model_cannot_bypass_manual_timeout_quarantine(monkeypatch):
    engine = _isolated_engine()
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    openai_bridge.quarantine_tab_routing_state(22)

    try:
        ctx = _context("do not route to the timed-out Client")
        ctx.model = "backend-os-tab-22"

        with pytest.raises(HTTPException) as exc_info:
            await PromptBuilder.build_final_payload(ctx, client=None)

        assert exc_info.value.status_code == 503
        assert exc_info.value.detail["code"] == "MANUAL_CLIENT_QUARANTINED"
        assert exc_info.value.detail["tab_id"] == 22
    finally:
        openai_bridge.clear_tab_routing_state(22)


def test_restore_active_hijacks_ignores_direct_client_feedback_edge(monkeypatch):
    """A direct Client feedback parent is not a Hub→Worker handoff."""
    engine = _isolated_engine()
    engine.tabs[22].current_task_payload = None
    engine.external_parent_tabs = {"grammar-feedback-stale": 22}
    engine.external_job_metadata = {
        "grammar-feedback-stale": {"tab_id": 22, "one_shot": False},
    }
    recovered_sessions = {}

    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(openai_bridge, "hijacked_sessions", recovered_sessions)

    assert openai_bridge._restore_active_hijacks_from_engine() is None
    assert recovered_sessions == {}
    # The feedback ownership remains available to its normal recovery path.
    assert engine.external_parent_tabs["grammar-feedback-stale"] == 22
    assert engine.external_job_metadata["grammar-feedback-stale"]["tab_id"] == 22


def test_restore_active_hijacks_keeps_distinct_hub_worker_pair(monkeypatch):
    engine = _isolated_engine()
    engine.tabs[22].current_task_payload = None
    engine.tabs[99] = SwarmTab(
        tab_id=99,
        role="backend-os-browser",
        last_seen=time.time(),
    )
    engine.external_parent_tabs = {"sub-live": 22}
    engine.external_job_metadata = {
        "sub-live": {"tab_id": 99, "one_shot": False},
    }
    recovered_sessions = {}

    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(openai_bridge, "hijacked_sessions", recovered_sessions)

    assert openai_bridge._restore_active_hijacks_from_engine() == 22
    assert recovered_sessions == {22: (99, "sub-live")}


def test_worker_handoff_recovery_ignores_direct_client_feedback_edge(monkeypatch):
    engine = _isolated_engine()
    engine.tabs[22].current_task_payload = None
    engine.external_parent_tabs = {"grammar-feedback-stale": 22}
    engine.external_job_metadata = {
        "grammar-feedback-stale": {"tab_id": 22, "one_shot": False},
    }
    recovered_sessions = {}

    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(stream_orchestrator, "hijacked_sessions", recovered_sessions)

    assert stream_orchestrator._resolve_active_worker_handoff(22) is None
    assert recovered_sessions == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "include_system_prompt", "expect_contract"),
    [
        ("gemini", True, True),
        ("deepseek", True, True),
        ("gemini", False, False),
        ("deepseek", False, False),
    ],
)
async def test_stale_self_hijack_never_overrides_client_prompt_policy(
    monkeypatch,
    provider,
    include_system_prompt,
    expect_contract,
):
    """Disconnect/re-register must not turn a Client feedback edge into a hijack."""
    engine = _isolated_engine()
    tab = engine.tabs[22]
    tab.current_task_payload = None
    tab.provider = provider
    tab.include_system_prompt = include_system_prompt
    engine.external_parent_tabs = {"grammar-feedback-stale": 22}
    engine.external_job_metadata = {
        "grammar-feedback-stale": {"tab_id": 22, "one_shot": False},
    }
    stale_sessions = {22: (22, "grammar-feedback-stale")}

    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(
        prompt_builder,
        "get_target_tab_id",
        lambda *_args, **_kwargs: _async_value(22),
    )
    monkeypatch.setattr(prompt_builder, "initiated_tabs", set())
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "tab_client_override_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", stale_sessions)
    monkeypatch.setattr(
        prompt_builder,
        "register_client_turn_and_maybe_prompt",
        lambda *_args, **_kwargs: "",
    )
    monkeypatch.setattr(prompt_builder, "claim_for_request", lambda *_args, **_kwargs: None)

    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "inspect"}],
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "read_files",
                    "description": "Read a file.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ],
        bridge_settings={
            "inject_line_numbers": False,
            "backend_system_prompt_enabled": False,
            "gemini_prompt_profile_enabled": True,
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "native_context_compaction_enabled": False,
            "tool_result_grammar_reminder_enabled": False,
        },
    )
    ctx.system_msg = "Client system instruction"
    ctx.last_raw = "inspect"

    result = await PromptBuilder.build_final_payload(ctx, client=None)

    assert result.is_hijacked is False
    assert stale_sessions == {}
    if expect_contract:
        assert "[USER-DEFINED PERSONA & BEHAVIOR]" in result.final_prompt
        assert "[AVAILABLE TOOLS]" in result.final_prompt
        assert "[TURN INPUT]\ninspect" in result.final_prompt
    else:
        assert result.final_prompt == "inspect"
