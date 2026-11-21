import json
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import openai_bridge
import bridge_core.pipeline.prompt_builder as prompt_builder
import bridge_core.pipeline.stream_orchestrator as stream_orchestrator
import swarm_engine as swarm_engine_module
from api.models import SwarmStreamAppendRequest
from bridge_core import settings_manager
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.stream_orchestrator import StreamOrchestrator
from bridge_core.response_wait_policy import (
    DEFAULT_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS,
    MAX_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS,
    get_provider_response_wait_capabilities,
    normalize_provider_response_wait_timeout_ms,
)
from jobs import manager
from swarm import endpoints
from swarm_engine import SwarmEngine, SwarmTab


class _Response:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class _IdleAfterSnapshotClient:
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        self.calls = []
        self.polls = 0
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **kwargs):
        self.calls.append(("GET", path, kwargs))
        if "/swarm/jobs/status" in path:
            return _Response({"status": "assigned_stuck"})
        self.polls += 1
        if self.polls == 1:
            return _Response(
                {
                    "events": [{"kind": "snapshot", "text": "partial provider output"}],
                    "next_offset": 1,
                    "summary": "Read 1 event",
                }
            )
        return _Response({"events": [], "next_offset": 1, "summary": "No new data"})

    async def post(self, path, **kwargs):
        self.calls.append(("POST", path, kwargs))
        return _Response({"cleared": True})


class _RetryThenReplacementClient(_IdleAfterSnapshotClient):
    async def get(self, path, **kwargs):
        self.calls.append(("GET", path, kwargs))
        if "/swarm/jobs/status" in path:
            return _Response({"status": "assigned_stuck"})
        self.polls += 1
        if self.polls == 1:
            return _Response(
                {
                    "events": [{"kind": "snapshot", "text": "first"}],
                    "next_offset": 1,
                }
            )
        if self.polls == 2:
            return _Response(
                {
                    "events": [
                        {
                            "kind": "retrying",
                            "text": "[Provider continuing]",
                            "attempt": 1,
                            "retry_window_ms": 300000,
                            "retry_mode": "bounded",
                        }
                    ],
                    "next_offset": 2,
                }
            )
        if self.polls == 3:
            return _Response(
                {
                    "events": [{"kind": "snapshot", "text": "first replacement"}],
                    "next_offset": 3,
                }
            )
        return _Response(
            {
                "events": [{"kind": "done", "text": "first replacement"}],
                "next_offset": 4,
            }
        )


class _Clock:
    def __init__(self, step=20.0):
        self.value = 0.0
        self.step = step

    def __call__(self):
        self.value += self.step
        return self.value


async def _no_sleep(_seconds):
    return None


def _context(*, stream, job_id, wait_ms):
    return PipelineContext(
        request=SimpleNamespace(url=SimpleNamespace(port=3210)),
        stream=stream,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": False,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
        request_id=f"request-{job_id}",
        target_tab_id=123,
        job_id=job_id,
        provider_response_wait_timeout_ms=wait_ms,
    )


def _prompt_builder_engine(tab_id):
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        tab_id: SwarmTab(tab_id=tab_id, role="backend-os-browser", last_seen=0.0),
    }
    engine.pending_injections = {tab_id: []}
    return engine


def _stream_patches(client_type, clock, timeout_fences):
    return (
        patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            client_type,
        ),
        patch(
            "bridge_core.pipeline.stream_orchestrator.get_base_url",
            return_value="http://127.0.0.1:3210",
        ),
        patch(
            "bridge_core.pipeline.stream_orchestrator.get_app_token",
            return_value="test-token",
        ),
        patch(
            "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
            return_value={
                "use_native_grammar_protocol": False,
                "native_grammar_syntax_version": "beta",
                "qa_daemon_enabled": False,
            },
        ),
        patch("bridge_core.pipeline.stream_orchestrator.asyncio.sleep", _no_sleep),
        patch("bridge_core.pipeline.stream_orchestrator.time.monotonic", clock),
        patch(
            "bridge_core.pipeline.stream_orchestrator._append_timeout_fence",
            side_effect=lambda job_id, reason: timeout_fences.append((job_id, reason)) or True,
        ),
    )


def test_response_wait_policy_has_finite_default_presets_and_hard_max():
    capabilities = get_provider_response_wait_capabilities()

    assert DEFAULT_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS == MAX_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS
    assert capabilities["default_timeout_ms"] == MAX_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS
    assert capabilities["presets_ms"] == [120000, 300000, 600000, 900000]
    assert capabilities["max_timeout_ms"] == MAX_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS
    assert normalize_provider_response_wait_timeout_ms("bad") == MAX_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS
    assert normalize_provider_response_wait_timeout_ms(1) == 15000
    assert normalize_provider_response_wait_timeout_ms(9_999_999) == (
        MAX_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS
    )


def test_deepseek_keeps_legacy_no_progress_while_gemini_uses_generic_wait(monkeypatch):
    ctx = _context(stream=True, job_id="provider-scope", wait_ms=600000)

    monkeypatch.setattr(stream_orchestrator, "_provider_for_tab", lambda _tab_id: "deepseek")
    assert stream_orchestrator._response_wait_timeout_seconds(ctx, 17) == 120.0

    monkeypatch.setattr(stream_orchestrator, "_provider_for_tab", lambda _tab_id: "gemini")
    assert stream_orchestrator._response_wait_timeout_seconds(ctx, 17) == 600.0


def test_bridge_settings_persists_a_clamped_provider_response_wait(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    settings = settings_manager.save_bridge_settings(
        {"provider_response_wait_timeout_ms": 9_999_999}
    )

    assert settings["provider_response_wait_timeout_ms"] == (
        MAX_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS
    )
    assert settings_manager.save_bridge_settings(
        {"provider_response_wait_timeout_ms": "bad"}
    )["provider_response_wait_timeout_ms"] == DEFAULT_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS


@pytest.mark.asyncio
async def test_prompt_builder_snapshots_response_wait_policy_for_the_client_stream(monkeypatch):
    tab_id = 77
    engine = _prompt_builder_engine(tab_id)

    async def resolve_target(*_args, **_kwargs):
        return tab_id

    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "get_target_tab_id", resolve_target)
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {tab_id})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "wait for Gemini"}],
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "inject_line_numbers": False,
            "provider_response_wait_timeout_ms": 600000,
        },
    )
    ctx.last_raw = "wait for Gemini"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.provider_response_wait_timeout_ms == 600000


@pytest.mark.asyncio
async def test_settings_endpoint_exposes_response_wait_capabilities(monkeypatch):
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {"provider_response_wait_timeout_ms": 600000},
    )

    payload = await openai_bridge.api_get_bridge_settings(SimpleNamespace())

    assert payload["provider_response_wait_timeout_ms"] == 600000
    assert payload["provider_response_wait_capabilities"] == (
        get_provider_response_wait_capabilities()
    )


@pytest.mark.asyncio
async def test_settings_post_clamps_response_wait_and_returns_capabilities(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    async def request_json():
        return {"provider_response_wait_timeout_ms": 9_999_999}

    payload = await openai_bridge.api_set_bridge_settings(
        SimpleNamespace(json=request_json)
    )

    assert payload["provider_response_wait_timeout_ms"] == (
        MAX_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS
    )
    assert payload["provider_response_wait_capabilities"] == (
        get_provider_response_wait_capabilities()
    )


@pytest.mark.asyncio
async def test_stream_uses_context_wait_window_and_fences_before_cleanup():
    timeout_fences = []
    clock = _Clock()
    patches = _stream_patches(_IdleAfterSnapshotClient, clock, timeout_fences)
    ctx = _context(stream=True, job_id="response-wait-stream", wait_ms=15000)

    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
        response = await StreamOrchestrator.generate_sse(ctx)
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            messages.extend(line.splitlines())

    client = _IdleAfterSnapshotClient.instances[-1]
    assert timeout_fences == [
        ("response-wait-stream", "Stream made no progress before the worker became available")
    ]
    assert [path for method, path, _ in client.calls if method == "POST"] == [
        "/swarm/streams/complete"
    ]
    assert any("Stream made no progress" in line for line in messages)
    assert [line for line in messages if line][-1] == "data: [DONE]"


@pytest.mark.asyncio
async def test_nonstream_uses_the_same_context_wait_window():
    timeout_fences = []
    clock = _Clock()
    patches = _stream_patches(_IdleAfterSnapshotClient, clock, timeout_fences)
    ctx = _context(stream=False, job_id="response-wait-nonstream", wait_ms=15000)

    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
        response = await StreamOrchestrator.generate_sse(ctx)

    assert response.status_code == 500
    body = json.loads(response.body)
    assert "Stream made no progress" in body["error"]["message"]
    assert timeout_fences == [
        ("response-wait-nonstream", "Stream made no progress before the worker became available")
    ]


@pytest.mark.asyncio
async def test_deepseek_retry_lease_remains_separate_from_generic_wait_window():
    timeout_fences = []
    clock = _Clock()
    patches = _stream_patches(_RetryThenReplacementClient, clock, timeout_fences)
    ctx = _context(stream=True, job_id="deepseek-retry-separate", wait_ms=15000)

    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
        response = await StreamOrchestrator.generate_sse(ctx)
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            messages.extend(line.splitlines())

    content = "".join(
        json.loads(line[6:])["choices"][0]["delta"].get("content", "")
        for line in messages
        if line.startswith("data: {")
    )
    assert "replacement" in content
    assert timeout_fences == []
    assert [line for line in messages if line][-1] == "data: [DONE]"


def test_timeout_fence_rejects_late_task_snapshot(tmp_path, monkeypatch):
    stream_id = "timed-out-task"
    stream_path = tmp_path / f"{stream_id}.ndjson"
    monkeypatch.setattr(manager, "stream_log_path", lambda _stream_id: stream_path)
    manager._stream_last_text.pop(stream_id, None)

    try:
        assert manager.append_stream_log(
            stream_id,
            {"kind": "timeout", "text": "", "timeout_reason": "provider idle"},
        )
        assert not manager.append_stream_log(
            stream_id,
            {"kind": "snapshot", "text": "late provider output"},
        )
        events = [
            json.loads(line)
            for line in stream_path.read_text(encoding="utf-8").splitlines()
            if line
        ]
        assert [event["kind"] for event in events] == ["timeout"]
    finally:
        manager._stream_last_text.pop(stream_id, None)


@pytest.mark.asyncio
async def test_stream_append_does_not_mirror_late_provider_event_after_task_timeout(monkeypatch):
    calls = []

    def append(stream_id, _entry):
        calls.append(stream_id)
        return stream_id != "task-timeout"

    monkeypatch.setattr(endpoints, "append_stream_log", append)
    request = SwarmStreamAppendRequest(
        stream_id="gemini-provider-stream",
        task_id="task-timeout",
        tab_id=17,
        kind="snapshot",
        text="late provider output",
    )

    result = await endpoints.swarm_stream_append(request)

    assert result == {
        "status": "ignored",
        "reason": "task_stream_terminal_or_duplicate",
    }
    assert calls == ["task-timeout"]
