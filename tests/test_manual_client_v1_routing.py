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
from api.models import SwarmExternalEnqueueRequest
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.kernel_dispatcher import KernelDispatcher
from bridge_core.pipeline.prompt_builder import PromptBuilder
from swarm_engine import SwarmEngine, SwarmTab


def _isolated_engine():
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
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
