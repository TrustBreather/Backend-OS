import asyncio
import json
import multiprocessing
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import bridge_core.behavior as behavior_module
from bridge_core.behavior.delegation_broker import DelegationBroker
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.kernel_dispatcher import KernelDispatcher
from bridge_core.pipeline.prompt_builder import PromptBuilder
from bridge_core.pipeline.stream_orchestrator import StreamOrchestrator
from mcp_core import mcp_protocol
from openai_bridge import finished_job_ids


def _client_tool(name="lookup"):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": "test client tool",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    }


def _electron_settings(mode="mcp_deferred_result"):
    return {
        "electron_browser_host_enabled": True,
        "electron_provider_mode": "electron",
        "preferred_provider": "chatgpt",
        "chatgpt_hub_enabled": False,
        "chatgpt_client_tool_result_mode": mode,
        "inject_line_numbers": False,
        "use_native_grammar_protocol": False,
        "native_grammar_syntax_version": "standard",
        "qa_daemon_enabled": False,
    }


def _bind_registry(broker, *, job_id="deferred-provider-job", tab_id=910003):
    root = broker.create_root_session(
        root_session_id=f"root-{job_id}",
        owner_type="client_harness",
        hub_tab_id=tab_id,
    )
    registry = broker.bind_client_tool_registry(
        job_id=job_id,
        provider_worker_id=tab_id,
        root_session_id=root.root_session_id,
        tools=[_client_tool()],
    )
    return root, registry


def _hold_broker_persistence_lock(path, ready, release):
    broker = DelegationBroker(path)
    with broker._persistence_lock():
        ready.set()
        if not release.wait(20):
            raise RuntimeError("test worker did not receive lock release")


def test_broker_persistence_lock_serializes_processes(tmp_path):
    state_path = str(tmp_path / "behavior_sessions.json")
    context = multiprocessing.get_context("spawn")
    ready = context.Event()
    release = context.Event()
    worker = context.Process(
        target=_hold_broker_persistence_lock,
        args=(state_path, ready, release),
    )
    worker.start()
    waiter = None
    try:
        assert ready.wait(20)
        broker = DelegationBroker(state_path)
        acquired = threading.Event()

        def wait_for_lock():
            with broker._persistence_lock():
                acquired.set()

        waiter = threading.Thread(target=wait_for_lock)
        waiter.start()
        assert not acquired.wait(0.2)

        release.set()
        assert acquired.wait(5)
        waiter.join(10)
        assert not waiter.is_alive()
    finally:
        release.set()
        if waiter is not None:
            waiter.join(10)
        worker.join(10)
        if worker.is_alive():
            worker.terminate()
            worker.join(10)
    assert worker.exitcode == 0


@pytest.mark.asyncio
async def test_deferred_mcp_action_waits_for_real_result_and_pins_mode(monkeypatch, tmp_path):
    persistence = tmp_path / "behavior_sessions.json"
    tunnel_broker = DelegationBroker(str(persistence))
    backend_broker = DelegationBroker(str(persistence))
    _root, registry = _bind_registry(tunnel_broker)
    settings = _electron_settings()
    appended = []

    monkeypatch.setattr(mcp_protocol, "get_delegation_broker", lambda: tunnel_broker)
    monkeypatch.setattr(
        mcp_protocol,
        "append_stream_log",
        lambda job_id, event: appended.append((job_id, event)) or True,
    )
    monkeypatch.setattr(
        "bridge_core.settings_manager.get_bridge_settings",
        lambda: dict(settings),
    )

    tools_response = await mcp_protocol.handle_mcp_jsonrpc(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_tools", "arguments": {}}},
        profile="client_harness",
    )
    catalog = json.loads(tools_response["result"]["content"][0]["text"])
    action_task = asyncio.create_task(
        mcp_protocol.handle_mcp_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "action",
                    "arguments": {
                        "context": catalog["context"],
                        "tool_id": catalog["tools"][0]["tool_id"],
                        "input": {"query": "alpha"},
                    },
                },
            },
            profile="client_harness",
        )
    )

    for _ in range(50):
        if appended:
            break
        await asyncio.sleep(0)
    assert appended and appended[0][0] == registry.job_id
    call_id = appended[0][1]["call_id"]
    record = backend_broker.get_direct_tool_call(call_id)
    assert record.result_delivery_mode == "mcp_deferred_result"
    assert action_task.done() is False

    # A global toggle after emission must not reroute the in-flight call.
    settings["chatgpt_client_tool_result_mode"] = "browser_continuation"
    backend_broker.set_direct_tool_resume_offset_batch([call_id], 7)
    backend_broker.complete_deferred_direct_tool_calls_batch([
        {"call_id": call_id, "output": "REAL_CLIENT_RESULT", "is_error": False}
    ])

    response = await asyncio.wait_for(action_task, timeout=1.0)
    assert response["result"]["isError"] is False
    assert response["result"]["content"][0]["text"] == "REAL_CLIENT_RESULT"
    completed = tunnel_broker.get_direct_tool_call(call_id)
    assert completed.status == "completed"
    assert completed.result_delivery_mode == "mcp_deferred_result"
    assert completed.resume_stream_offset == 7


@pytest.mark.asyncio
async def test_deferred_mcp_timeout_is_visible_without_browser_fallback(monkeypatch, tmp_path):
    persistence = tmp_path / "behavior_sessions.json"
    broker = DelegationBroker(str(persistence))
    _bind_registry(broker, job_id="deferred-timeout-job")
    appended = []

    monkeypatch.setattr(mcp_protocol, "get_delegation_broker", lambda: broker)
    monkeypatch.setattr(mcp_protocol, "append_stream_log", lambda job_id, event: appended.append(event) or True)
    monkeypatch.setattr("bridge_core.settings_manager.get_bridge_settings", lambda: _electron_settings())
    monkeypatch.setattr(mcp_protocol, "_deferred_client_tool_timeout_seconds", lambda: 0.01)
    monkeypatch.setattr(mcp_protocol, "DEFERRED_CLIENT_TOOL_POLL_SECONDS", 0.001)

    tools_response = await mcp_protocol.handle_mcp_jsonrpc(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_tools", "arguments": {}}},
        profile="client_harness",
    )
    catalog = json.loads(tools_response["result"]["content"][0]["text"])
    response = await mcp_protocol.handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "action",
                "arguments": {
                    "context": catalog["context"],
                    "tool_id": catalog["tools"][0]["tool_id"],
                    "input": {"query": "timeout"},
                },
            },
        },
        profile="client_harness",
    )

    assert response["result"]["isError"] is True
    assert "timed out" in response["result"]["content"][0]["text"].lower()
    record = broker.get_direct_tool_call(appended[0]["call_id"])
    assert record.status == "timed_out"
    assert record.result_delivery_mode == "mcp_deferred_result"


@pytest.mark.asyncio
async def test_deferred_role_tool_attaches_existing_job_and_dispatcher_does_not_enqueue(monkeypatch, tmp_path):
    persistence = tmp_path / "behavior_sessions.json"
    broker = DelegationBroker(str(persistence))
    root, registry = _bind_registry(broker, job_id="provider-job-attach")
    call = broker.register_direct_tool_call(
        call_id="call_attach_001",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name="lookup",
        arguments={"query": "alpha"},
        result_delivery_mode="mcp_deferred_result",
    )
    broker.set_direct_tool_resume_offset_batch([call.call_id], 11)
    monkeypatch.setattr(behavior_module, "get_delegation_broker", lambda: broker)
    monkeypatch.setattr(
        "bridge_core.pipeline.prompt_builder.ensure_manual_client_tab_not_quarantined",
        lambda _tab_id: None,
    )

    ctx = PipelineContext(
        request=SimpleNamespace(url=SimpleNamespace(port=3210, hostname="127.0.0.1")),
        messages=[{"role": "tool", "tool_call_id": call.call_id, "content": "client-result"}],
        model="gpt-4o",
        stream=True,
        tools=[_client_tool()],
        bridge_settings=_electron_settings(),
        request_id="role-tool-http-request",
    )
    ctx = await PromptBuilder.build_final_payload(ctx, SimpleNamespace())

    assert ctx.attach_existing_provider_job is True
    assert ctx.job_id == registry.job_id
    assert ctx.target_tab_id == registry.provider_worker_id
    assert ctx.actual_enqueue_tab_id == registry.provider_worker_id
    assert ctx.stream_resume_offset == 11
    completed = broker.get_direct_tool_call(call.call_id)
    assert completed.status == "completed"
    assert completed.result_output == "client-result"

    class NoEnqueueClient:
        async def post(self, *_args, **_kwargs):
            raise AssertionError("attach path must not enqueue a second browser task")

    same_ctx = await KernelDispatcher.enqueue_job(ctx, NoEnqueueClient())
    assert same_ctx is ctx
    assert same_ctx.job_id == registry.job_id


class _Response:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _DeferredStreamClient:
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        self.base_url = base_url
        self.get_paths = []
        self.post_paths = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **_kwargs):
        self.get_paths.append(path)
        if "/swarm/streams/" not in path:
            return _Response({"status": "assigned"})
        if "offset=0" in path:
            return _Response({
                "events": [
                    {
                        "kind": "tool_call",
                        "call_id": "call_deferred_stream_001",
                        "name": "lookup",
                        "arguments": {"query": "alpha"},
                        "wire_type": "function",
                        "provider": "chatgpt",
                    },
                    {"kind": "done", "text": "should-not-close-provider-job"},
                ],
                "next_offset": 3,
            })
        if "offset=3" in path:
            return _Response({
                "events": [
                    {"kind": "snapshot", "text": "FINAL_PROVIDER_ANSWER"},
                    {"kind": "done", "text": "FINAL_PROVIDER_ANSWER"},
                ],
                "next_offset": 5,
            })
        return _Response({"events": [], "next_offset": 5})

    async def post(self, path, **_kwargs):
        self.post_paths.append(path)
        return _Response({"cleared": True})


async def _collect_sse(response):
    raw_events = []
    messages = []
    async for raw in response.body_iterator:
        text = raw.decode() if isinstance(raw, bytes) else raw
        raw_events.append(text)
        for line in text.splitlines():
            if line.startswith("data: {"):
                messages.append(json.loads(line[6:]))
    return raw_events, messages


@pytest.mark.asyncio
async def test_stream_deferred_boundary_preserves_job_then_attached_request_resumes_from_cursor(monkeypatch, tmp_path):
    persistence = tmp_path / "behavior_sessions.json"
    broker = DelegationBroker(str(persistence))
    root, registry = _bind_registry(broker, job_id="deferred-stream-job")
    broker.register_direct_tool_call(
        call_id="call_deferred_stream_001",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name="lookup",
        arguments={"query": "alpha"},
        result_delivery_mode="mcp_deferred_result",
    )
    monkeypatch.setattr(behavior_module, "get_delegation_broker", lambda: broker)
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _DeferredStreamClient,
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        lambda _port: "http://127.0.0.1:3210",
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        lambda: "test-token",
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        lambda: _electron_settings(),
    )
    _DeferredStreamClient.instances.clear()
    finished_job_ids.discard(registry.job_id)

    first_ctx = PipelineContext(
        request=SimpleNamespace(url=SimpleNamespace(port=3210)),
        stream=True,
        model="gpt-4o",
        tools=[_client_tool()],
        bridge_settings=_electron_settings(),
        request_id="first-http-request",
        target_tab_id=registry.provider_worker_id,
        actual_enqueue_tab_id=registry.provider_worker_id,
        job_id=registry.job_id,
    )
    first_response = await StreamOrchestrator.generate_sse(first_ctx)
    first_raw, first_messages = await _collect_sse(first_response)

    tool_chunks = [
        message
        for message in first_messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert len(tool_chunks) == 1
    assert tool_chunks[0]["choices"][0]["delta"]["tool_calls"][0]["id"] == "call_deferred_stream_001"
    assert first_messages[-1]["choices"][0]["finish_reason"] == "tool_calls"
    assert any("data: [DONE]" in event for event in first_raw)
    pending = broker.get_direct_tool_call("call_deferred_stream_001")
    assert pending.status == "emitted"
    assert pending.resume_stream_offset == 3
    assert registry.job_id not in finished_job_ids
    assert not any(
        path == "/swarm/streams/complete"
        for instance in _DeferredStreamClient.instances
        for path in instance.post_paths
    )

    broker.complete_deferred_direct_tool_calls_batch([
        {"call_id": "call_deferred_stream_001", "output": "tool-result", "is_error": False}
    ])
    attached_ctx = PipelineContext(
        request=SimpleNamespace(url=SimpleNamespace(port=3210)),
        stream=True,
        model="gpt-4o",
        tools=[_client_tool()],
        bridge_settings=_electron_settings(),
        request_id="attached-role-tool-request",
        target_tab_id=registry.provider_worker_id,
        actual_enqueue_tab_id=registry.provider_worker_id,
        job_id=registry.job_id,
        attach_existing_provider_job=True,
        stream_resume_offset=3,
    )
    second_response = await StreamOrchestrator.generate_sse(attached_ctx)
    _second_raw, second_messages = await _collect_sse(second_response)

    assert any(
        "offset=3" in path
        for instance in _DeferredStreamClient.instances
        for path in instance.get_paths
    )
    assert any(
        "FINAL_PROVIDER_ANSWER" in message["choices"][0]["delta"].get("content", "")
        for message in second_messages
    )
    assert second_messages[-1]["choices"][0]["finish_reason"] == "stop"
    assert any(
        path == "/swarm/streams/complete"
        for instance in _DeferredStreamClient.instances
        for path in instance.post_paths
    )
    assert registry.job_id in finished_job_ids
    finished_job_ids.discard(registry.job_id)


def test_parallel_deferred_calls_share_cursor_and_mixed_mode_fails_closed(tmp_path):
    broker = DelegationBroker(str(tmp_path / "behavior_sessions.json"))
    root, registry = _bind_registry(broker, job_id="deferred-parallel-job")
    for call_id in ("call_parallel_a", "call_parallel_b"):
        broker.register_direct_tool_call(
            call_id=call_id,
            job_id=registry.job_id,
            provider_worker_id=registry.provider_worker_id,
            provider="chatgpt",
            root_session_id=root.root_session_id,
            tool_registry_id=registry.registry_id,
            tool_name="lookup",
            arguments={"query": call_id},
            result_delivery_mode="mcp_deferred_result",
        )
    broker.set_direct_tool_resume_offset_batch(["call_parallel_a", "call_parallel_b"], 9)
    route = broker.complete_deferred_direct_tool_calls_batch([
        {"call_id": "call_parallel_a", "output": "A", "is_error": False},
        {"call_id": "call_parallel_b", "output": "B", "is_error": False},
    ])
    assert route["resume_stream_offset"] == 9
    assert broker.get_direct_tool_call("call_parallel_a").result_output == "A"
    assert broker.get_direct_tool_call("call_parallel_b").result_output == "B"

    broker.register_direct_tool_call(
        call_id="call_mixed_deferred",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        tool_name="lookup",
        arguments={"query": "deferred"},
        result_delivery_mode="mcp_deferred_result",
    )
    broker.register_direct_tool_call(
        call_id="call_mixed_browser",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        tool_name="lookup",
        arguments={"query": "browser"},
        result_delivery_mode="browser_continuation",
    )
    with pytest.raises(ValueError, match="does not use deferred MCP result delivery"):
        broker.set_direct_tool_resume_offset_batch(
            ["call_mixed_deferred", "call_mixed_browser"],
            10,
        )
    assert broker.get_direct_tool_call("call_mixed_deferred").resume_stream_offset == 0


def test_deferred_job_progress_changes_only_on_durable_tool_lifecycle_progress(tmp_path):
    broker = DelegationBroker(str(tmp_path / "behavior_sessions.json"))
    root, registry = _bind_registry(broker, job_id="deferred-progress-job")
    call = broker.register_direct_tool_call(
        call_id="call_progress_001",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name="lookup",
        arguments={"query": "must-not-leak"},
        result_delivery_mode="mcp_deferred_result",
    )

    emitted = broker.get_direct_tool_job_progress(registry.job_id)
    assert emitted["mode"] == "mcp_deferred_result"
    assert emitted["pending_count"] == 1
    assert emitted["completed_count"] == 0
    assert "must-not-leak" not in repr(emitted)

    broker.set_direct_tool_resume_offset_batch([call.call_id], 17)
    cursor = broker.get_direct_tool_job_progress(registry.job_id)
    assert cursor["revision"] != emitted["revision"]
    assert cursor["pending_count"] == 1

    broker.complete_deferred_direct_tool_calls_batch([
        {"call_id": call.call_id, "output": "private-result", "is_error": False},
    ])
    completed = broker.get_direct_tool_job_progress(registry.job_id)
    assert completed["revision"] != cursor["revision"]
    assert completed["pending_count"] == 0
    assert completed["completed_count"] == 1
    assert "private-result" not in repr(completed)
    assert broker.get_direct_tool_job_progress("missing-job") is None


def test_finalize_direct_tool_job_cancels_pending_calls_and_deactivates_registry(tmp_path):
    broker = DelegationBroker(str(tmp_path / "behavior_sessions.json"))
    root, registry = _bind_registry(broker, job_id="deferred-finalize-job")
    broker.register_direct_tool_call(
        call_id="call_finalize_pending",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name="lookup",
        arguments={"query": "pending"},
        result_delivery_mode="mcp_deferred_result",
    )

    result = broker.finalize_direct_tool_job(
        registry.job_id,
        reason="provider_job_cancelled",
    )

    assert result == {"cancelled_calls": 1, "deactivated_registries": 1}
    call = broker.get_direct_tool_call("call_finalize_pending")
    assert call.status == "cancelled"
    assert call.result_error == "provider_job_cancelled"
    assert broker.get_client_tool_registry(registry.registry_id).status == "cancelled"
    assert broker.get_client_tool_registry_for_root(root.root_session_id) is None
    assert broker._roots[root.root_session_id].status == "active"

    replacement = broker.bind_client_tool_registry(
        job_id="deferred-finalize-next-job",
        provider_worker_id=registry.provider_worker_id,
        root_session_id=root.root_session_id,
        tools=[_client_tool()],
    )
    assert replacement.status == "active"
    assert replacement.job_id == "deferred-finalize-next-job"


@pytest.mark.asyncio
async def test_fresh_turn_supersedes_abandoned_deferred_job_before_registry_rebind(
    monkeypatch,
    tmp_path,
):
    broker = DelegationBroker(str(tmp_path / "behavior_sessions.json"))
    root, registry = _bind_registry(broker, job_id="abandoned-deferred-job")
    call = broker.register_direct_tool_call(
        call_id="call_abandoned_deferred",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name="lookup",
        arguments={"query": "old"},
        result_delivery_mode="mcp_deferred_result",
    )
    monkeypatch.setattr(behavior_module, "get_delegation_broker", lambda: broker)

    from swarm_engine import swarm_engine as engine

    monkeypatch.setattr(
        engine,
        "tabs",
        {
            registry.provider_worker_id: SimpleNamespace(
                provider="chatgpt",
                registration_kind="electron",
            )
        },
    )

    cancellations = []

    class CancelDriver:
        async def cancel_task(self, *, tab_id, task_id, provider=None):
            cancellations.append((tab_id, task_id, provider))
            return {"status": "ok", "success": True}

    monkeypatch.setattr(
        "bridge_core.hosts.get_host_driver_for_tab",
        lambda _tab_id, settings=None: CancelDriver(),
    )

    class CaptureClient:
        def __init__(self):
            self.payload = None

        async def post(self, _path, **kwargs):
            self.payload = kwargs["json"]
            return _Response({"job_id": "fresh-client-turn"})

    ctx = SimpleNamespace(
        request=SimpleNamespace(url=SimpleNamespace(hostname="fixture", port=3210)),
        route_mode="electron",
        final_prompt="fresh intent",
        request_id="fresh-client-turn",
        actual_enqueue_tab_id=registry.provider_worker_id,
        target_tab_id=registry.provider_worker_id,
        is_hijacked=False,
        is_new_tab=False,
        client_pacing_mode="paced",
        stream=True,
        tools=[_client_tool()],
        bridge_settings=_electron_settings(),
        body={"tool_choice": None, "parallel_tool_calls": None},
        conversation_key="same-conversation",
        qa_gate_claim_id=None,
    )

    result = await KernelDispatcher.enqueue_job(ctx, CaptureClient())

    assert result is ctx
    assert cancellations == [(
        registry.provider_worker_id,
        registry.job_id,
        "chatgpt",
    )]
    old_call = broker.get_direct_tool_call(call.call_id)
    assert old_call.status == "cancelled"
    assert old_call.result_error == "superseded_by_fresh_client_turn"
    assert broker.get_client_tool_registry(registry.registry_id).status == "cancelled"
    replacement = broker.get_client_tool_registry("toolreg-fresh-client-turn")
    assert replacement is not None
    assert replacement.status == "active"
    assert replacement.root_session_id == root.root_session_id


@pytest.mark.asyncio
async def test_fresh_turn_reconciles_reused_tab_id_using_live_provider_owner(
    monkeypatch,
    tmp_path,
):
    broker = DelegationBroker(str(tmp_path / "behavior_sessions.json"))
    root, registry = _bind_registry(
        broker,
        job_id="abandoned-chatgpt-job-on-reused-tab",
        tab_id=910011,
    )
    call = broker.register_direct_tool_call(
        call_id="call_abandoned_chatgpt_on_reused_tab",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name="lookup",
        arguments={"query": "old"},
        result_delivery_mode="mcp_deferred_result",
    )
    monkeypatch.setattr(behavior_module, "get_delegation_broker", lambda: broker)

    from swarm_engine import swarm_engine as engine

    monkeypatch.setattr(
        engine,
        "tabs",
        {
            registry.provider_worker_id: SimpleNamespace(
                provider="gemini",
                registration_kind="electron",
            )
        },
    )

    cancellations = []

    class ReusedTabCancelDriver:
        async def cancel_task(self, *, tab_id, task_id, provider=None):
            cancellations.append((tab_id, task_id, provider))
            if provider != "gemini":
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "provider_tab_mismatch",
                        "message": "Provider does not own the requested worker tab",
                    },
                )
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "task_not_active",
                    "message": "The old ChatGPT task is not active on the reused Gemini tab",
                },
            )

    monkeypatch.setattr(
        "bridge_core.hosts.get_host_driver_for_tab",
        lambda _tab_id, settings=None: ReusedTabCancelDriver(),
    )

    ctx = SimpleNamespace(
        route_mode="electron",
        request_id="fresh-gemini-turn",
        bridge_settings={},
    )

    await KernelDispatcher._supersede_abandoned_deferred_client_tool_job(
        ctx,
        registry.provider_worker_id,
    )

    assert cancellations == [
        (registry.provider_worker_id, registry.job_id, "gemini")
    ]
    finalized_call = broker.get_direct_tool_call(call.call_id)
    assert finalized_call.status == "cancelled"
    assert finalized_call.result_error == "superseded_by_fresh_client_turn"
    assert broker.get_client_tool_registry(registry.registry_id).status == "cancelled"
    assert broker._roots[root.root_session_id].status == "active"


@pytest.mark.asyncio
async def test_fresh_turn_fails_closed_when_deferred_worker_owner_is_missing(
    monkeypatch,
    tmp_path,
):
    broker = DelegationBroker(str(tmp_path / "behavior_sessions.json"))
    root, registry = _bind_registry(
        broker,
        job_id="deferred-job-with-missing-owner",
        tab_id=910011,
    )
    call = broker.register_direct_tool_call(
        call_id="call_deferred_job_with_missing_owner",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name="lookup",
        arguments={"query": "old"},
        result_delivery_mode="mcp_deferred_result",
    )
    monkeypatch.setattr(behavior_module, "get_delegation_broker", lambda: broker)

    from swarm_engine import swarm_engine as engine

    monkeypatch.setattr(engine, "tabs", {})
    cancellations = []

    class NeverCancelDriver:
        async def cancel_task(self, *, tab_id, task_id, provider=None):
            cancellations.append((tab_id, task_id, provider))
            return {"status": "ok", "success": True}

    monkeypatch.setattr(
        "bridge_core.hosts.get_host_driver_for_tab",
        lambda _tab_id, settings=None: NeverCancelDriver(),
    )

    with pytest.raises(HTTPException) as exc_info:
        await KernelDispatcher._supersede_abandoned_deferred_client_tool_job(
            SimpleNamespace(
                route_mode="electron",
                request_id="fresh-turn-without-owner",
                bridge_settings={},
            ),
            registry.provider_worker_id,
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["code"] == "TOOL_CONTINUATION_OWNER_UNAVAILABLE"
    assert cancellations == []
    assert call.status == "emitted"
    assert broker.get_client_tool_registry(registry.registry_id).status == "active"


@pytest.mark.asyncio
async def test_pending_non_deferred_registry_conflict_is_409_not_swarm_connectivity_500(
    monkeypatch,
    tmp_path,
):
    broker = DelegationBroker(str(tmp_path / "behavior_sessions.json"))
    root, registry = _bind_registry(broker, job_id="browser-pending-job")
    broker.register_direct_tool_call(
        call_id="call_browser_pending",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name="lookup",
        arguments={"query": "keep"},
        result_delivery_mode="browser_continuation",
    )
    monkeypatch.setattr(behavior_module, "get_delegation_broker", lambda: broker)

    class NoEnqueueClient:
        async def post(self, *_args, **_kwargs):
            raise AssertionError("registry conflict must fail before enqueue")

    ctx = SimpleNamespace(
        request=SimpleNamespace(url=SimpleNamespace(hostname="fixture", port=3210)),
        route_mode="electron",
        final_prompt="new intent",
        request_id="conflicting-fresh-turn",
        actual_enqueue_tab_id=registry.provider_worker_id,
        target_tab_id=registry.provider_worker_id,
        is_hijacked=False,
        is_new_tab=False,
        client_pacing_mode="paced",
        stream=True,
        tools=[_client_tool()],
        bridge_settings=_electron_settings(),
        body={"tool_choice": None, "parallel_tool_calls": None},
        conversation_key="same-conversation",
        qa_gate_claim_id=None,
    )

    response = await KernelDispatcher.enqueue_job(ctx, NoEnqueueClient())
    payload = json.loads(response.body)

    assert response.status_code == 409
    assert payload["error"]["code"] == "TOOL_CONTINUATION_CONFLICT"
    assert "pending client tool calls" in payload["error"]["message"]
    assert "Failed to connect to internal Swarm Backend" not in payload["error"]["message"]
    assert broker.get_direct_tool_call("call_browser_pending").status == "emitted"
    assert broker.get_client_tool_registry(registry.registry_id).status == "active"


@pytest.mark.asyncio
async def test_fresh_turn_does_not_rebind_when_exact_deferred_provider_cancel_fails(
    monkeypatch,
    tmp_path,
):
    broker = DelegationBroker(str(tmp_path / "behavior_sessions.json"))
    root, registry = _bind_registry(broker, job_id="deferred-cancel-failure-job")
    broker.register_direct_tool_call(
        call_id="call_deferred_cancel_failure",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name="lookup",
        arguments={"query": "still-owned"},
        result_delivery_mode="mcp_deferred_result",
    )
    monkeypatch.setattr(behavior_module, "get_delegation_broker", lambda: broker)

    from swarm_engine import swarm_engine as engine

    monkeypatch.setattr(
        engine,
        "tabs",
        {
            registry.provider_worker_id: SimpleNamespace(
                provider="chatgpt",
                registration_kind="electron",
            )
        },
    )

    class UnavailableCancelDriver:
        async def cancel_task(self, *, tab_id, task_id, provider=None):
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "electron_host_unavailable",
                    "message": "fixture host unavailable",
                },
            )

    monkeypatch.setattr(
        "bridge_core.hosts.get_host_driver_for_tab",
        lambda _tab_id, settings=None: UnavailableCancelDriver(),
    )

    class NoEnqueueClient:
        async def post(self, *_args, **_kwargs):
            raise AssertionError("failed supersede must not enqueue fresh work")

    ctx = SimpleNamespace(
        request=SimpleNamespace(url=SimpleNamespace(hostname="fixture", port=3210)),
        route_mode="electron",
        final_prompt="fresh intent",
        request_id="fresh-turn-after-cancel-failure",
        actual_enqueue_tab_id=registry.provider_worker_id,
        target_tab_id=registry.provider_worker_id,
        is_hijacked=False,
        is_new_tab=False,
        client_pacing_mode="paced",
        stream=True,
        tools=[_client_tool()],
        bridge_settings=_electron_settings(),
        body={"tool_choice": None, "parallel_tool_calls": None},
        conversation_key="same-conversation",
        qa_gate_claim_id=None,
    )

    response = await KernelDispatcher.enqueue_job(ctx, NoEnqueueClient())
    payload = json.loads(response.body)

    assert response.status_code == 503
    assert payload["error"]["code"] == "electron_host_unavailable"
    assert broker.get_direct_tool_call("call_deferred_cancel_failure").status == "emitted"
    assert broker.get_client_tool_registry(registry.registry_id).status == "active"
    assert broker.get_client_tool_registry("toolreg-fresh-turn-after-cancel-failure") is None


@pytest.mark.asyncio
async def test_stream_completion_preserves_browser_continuation_for_next_client_turn(
    monkeypatch,
    tmp_path,
):
    from swarm import endpoints as swarm_endpoints

    broker = DelegationBroker(str(tmp_path / "behavior_sessions.json"))
    root, registry = _bind_registry(
        broker,
        job_id="browser-continuation-stream-job",
    )
    call = broker.register_direct_tool_call(
        call_id="call_browser_after_stream_done",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name="lookup",
        arguments={"query": "browser"},
        result_delivery_mode="browser_continuation",
    )

    async def _allow_auth(_authorization):
        return None

    monkeypatch.setattr(swarm_endpoints, "_require_auth_async", _allow_auth)
    monkeypatch.setattr(
        swarm_endpoints.swarm_engine.swarm_engine,
        "complete_stream_task",
        lambda task_id, tab_id: {
            "status": "ok",
            "task_id": task_id,
            "cleared": True,
        },
    )
    monkeypatch.setattr(behavior_module, "get_delegation_broker", lambda: broker)

    result = await swarm_endpoints.swarm_stream_complete(
        SimpleNamespace(task_id=registry.job_id, tab_id=registry.provider_worker_id),
        authorization="Bearer test",
    )

    assert result["cleared"] is True
    preserved = broker.get_direct_tool_call(call.call_id)
    assert preserved.status == "emitted"
    assert preserved.result_error == ""
    assert broker.get_client_tool_registry(registry.registry_id).status == "cancelled"
    assert broker._roots[root.root_session_id].status == "waiting_tool"

    monkeypatch.setattr(
        "bridge_core.pipeline.prompt_builder.ensure_manual_client_tab_not_quarantined",
        lambda _tab_id: None,
    )
    continuation = PipelineContext(
        request=SimpleNamespace(url=SimpleNamespace(port=3210, hostname="127.0.0.1")),
        messages=[{
            "role": "tool",
            "tool_call_id": call.call_id,
            "content": "browser-result",
        }],
        model="gpt-4o",
        stream=True,
        tools=[_client_tool()],
        bridge_settings=_electron_settings("browser_continuation"),
        request_id="browser-continuation-http-request",
        route_mode="electron",
    )
    continuation = await PromptBuilder.build_final_payload(
        continuation,
        SimpleNamespace(),
    )

    assert continuation.target_tab_id == registry.provider_worker_id
    assert continuation.attach_existing_provider_job is False
    assert broker.get_direct_tool_call(call.call_id).status == "completed"
    assert broker._roots[root.root_session_id].status == "active"


def test_deferred_resume_cursor_retries_transient_windows_replace_and_is_durable(tmp_path, monkeypatch):
    state_path = tmp_path / "behavior_sessions.json"
    broker = DelegationBroker(str(state_path))
    root, registry = _bind_registry(broker, job_id="deferred-durable-cursor-job")
    broker.register_direct_tool_call(
        call_id="call_durable_cursor",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name="lookup",
        arguments={"query": "durable"},
        result_delivery_mode="mcp_deferred_result",
    )

    real_replace = os.replace
    attempts = 0

    def transient_replace(src, dst):
        nonlocal attempts
        if Path(dst) == state_path and attempts == 0:
            attempts += 1
            raise PermissionError(13, "simulated transient Windows replace denial")
        attempts += 1
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", transient_replace)
    monkeypatch.setattr("bridge_core.behavior.delegation_broker.time.sleep", lambda _seconds: None)

    broker.set_direct_tool_resume_offset_batch(["call_durable_cursor"], 37)

    assert attempts >= 2
    fresh = DelegationBroker(str(state_path))
    assert fresh.get_direct_tool_call("call_durable_cursor").resume_stream_offset == 37
    assert not list(tmp_path.glob(".behavior_sessions.json.*.tmp"))


def test_deferred_resume_cursor_does_not_report_success_when_replace_never_commits(tmp_path, monkeypatch):
    state_path = tmp_path / "behavior_sessions.json"
    broker = DelegationBroker(str(state_path))
    root, registry = _bind_registry(broker, job_id="deferred-failed-cursor-job")
    broker.register_direct_tool_call(
        call_id="call_failed_cursor",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name="lookup",
        arguments={"query": "fail"},
        result_delivery_mode="mcp_deferred_result",
    )

    real_replace = os.replace

    def denied_replace(_src, _dst):
        raise PermissionError(13, "simulated persistent Windows replace denial")

    monkeypatch.setattr(os, "replace", denied_replace)
    monkeypatch.setattr("bridge_core.behavior.delegation_broker.time.sleep", lambda _seconds: None)

    with pytest.raises(RuntimeError, match="Failed to persist delegation broker state"):
        broker.set_direct_tool_resume_offset_batch(["call_failed_cursor"], 41)

    monkeypatch.setattr(os, "replace", real_replace)
    fresh = DelegationBroker(str(state_path))
    assert fresh.get_direct_tool_call("call_failed_cursor").resume_stream_offset == 0
    assert not list(tmp_path.glob(".behavior_sessions.json.*.tmp"))


def test_broker_refresh_retries_transient_windows_read_without_quarantining_valid_state(
    tmp_path, monkeypatch
):
    state_path = tmp_path / "behavior_sessions.json"
    writer = DelegationBroker(str(state_path))
    root, registry = _bind_registry(writer, job_id="deferred-transient-read-job")
    writer.register_direct_tool_call(
        call_id="call_transient_read",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name="lookup",
        arguments={"query": "keep-me"},
        result_delivery_mode="mcp_deferred_result",
    )

    reader = DelegationBroker(str(state_path))
    assert reader.get_direct_tool_call("call_transient_read") is not None

    import builtins

    real_open = builtins.open
    attempts = 0

    def transient_open(path, *args, **kwargs):
        nonlocal attempts
        mode = args[0] if args else kwargs.get("mode", "r")
        if Path(path) == state_path and "r" in str(mode) and attempts == 0:
            attempts += 1
            raise PermissionError(13, "simulated transient Windows read denial")
        if Path(path) == state_path and "r" in str(mode):
            attempts += 1
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", transient_open)
    monkeypatch.setattr("bridge_core.behavior.delegation_broker.time.sleep", lambda _seconds: None)

    assert reader.refresh_from_disk() is True
    assert attempts >= 2
    assert state_path.exists()
    assert not list(tmp_path.glob("behavior_sessions.json.corrupted.*"))
    record = reader.get_direct_tool_call("call_transient_read")
    assert record is not None
    assert record.status == "emitted"


def test_stale_api_broker_refreshes_before_rebinding_shared_client_registry(tmp_path):
    state_path = tmp_path / "behavior_sessions.json"
    api_broker = DelegationBroker(str(state_path))
    root, registry = _bind_registry(api_broker, job_id="deferred-shared-registry-job")

    mcp_broker = DelegationBroker(str(state_path))
    mcp_broker.register_direct_tool_call(
        call_id="call_shared_pending",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name="lookup",
        arguments={"query": "pending"},
        result_delivery_mode="mcp_deferred_result",
    )

    # api_broker predates the MCP mutation. Rebinding from that stale snapshot
    # must not supersede the active registry or erase the pending deferred call.
    with pytest.raises(ValueError, match="still has pending client tool calls"):
        api_broker.bind_client_tool_registry(
            job_id="deferred-next-job",
            provider_worker_id=registry.provider_worker_id,
            root_session_id=root.root_session_id,
            tools=[_client_tool()],
        )

    fresh = DelegationBroker(str(state_path))
    pending = fresh.get_direct_tool_call("call_shared_pending")
    assert pending is not None
    assert pending.status == "emitted"
    active = fresh.get_client_tool_registry_for_root(root.root_session_id)
    assert active is not None
    assert active.registry_id == registry.registry_id
