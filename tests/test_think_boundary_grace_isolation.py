import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.stream_orchestrator import (
    StreamOrchestrator,
    _mask_closed_think_blocks,
)


class _Response:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _ThinkBoundaryIsolationClient:
    payload_by_job = {}

    def __init__(self, *args, **kwargs):
        self.enqueued = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            job_id = path.split("task_id=", 1)[1].split("&", 1)[0]
            return _Response({"status": "ok", "result": self.payload_by_job.get(job_id, "")})
        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        text = self.payload_by_job.get(job_id, "")
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text, "delta": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 2,
        })

    async def post(self, path, json=None, **kwargs):
        if path == "/swarm/external/enqueue":
            self.enqueued.append(json or {})
        return _Response({"status": "ok", "cleared": True})


_PWSH_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "pwsh",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    }
]

_SETTINGS = {
    "use_native_grammar_protocol": True,
    "native_grammar_syntax_version": "unicode_frame_v1",
    "qa_daemon_enabled": False,
}


def test_mask_closed_think_blocks_preserves_offsets_and_hides_reasoning_tool_syntax():
    raw = (
        "<think>\n"
        "Maybe run this:⟶tool pwsh\n"
        "command=Write-Output nope\n"
        "⟵\n"
        "</think>\n\n"
        "⟶tool pwsh\n"
        "command=Write-Output real\n"
        "⟵"
    )
    masked = _mask_closed_think_blocks(raw)
    assert len(masked) == len(raw)
    real_start = raw.index("⟶tool pwsh\ncommand=Write-Output real")
    assert masked[real_start:] == raw[real_start:]
    assert "Write-Output nope" not in masked


@pytest.mark.asyncio
async def test_closed_think_block_attached_opener_never_triggers_grace_or_tool_call():
    raw = (
        "<think>\n"
        "Maybe run this:⟶tool pwsh\n"
        "command=Write-Output nope\n"
        "⟵\n"
        "</think>\n\n"
        "All verified."
    )
    _ThinkBoundaryIsolationClient.payload_by_job = {
        "think-attached-stream": raw,
        "think-attached-nonstream": raw,
    }
    registrations = []

    def register_emitted_tool(*_args, **kwargs):
        registrations.append(kwargs)
        return "call_unexpected"

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _ThinkBoundaryIsolationClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value=_SETTINGS,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.log_to_file",
        lambda *_args, **_kwargs: None,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator._register_emitted_client_tool",
        side_effect=register_emitted_tool,
    ):
        stream_ctx = PipelineContext(
            request=SimpleNamespace(url=SimpleNamespace(port=3210)),
            stream=True,
            model="backend-os-browser",
            tools=_PWSH_TOOLS,
            bridge_settings=_SETTINGS,
            request_id="think-attached-stream",
            target_tab_id=123,
            route_mode="electron",
            job_id="think-attached-stream",
        )
        stream_response = await StreamOrchestrator.generate_sse(stream_ctx)
        stream_chunks = []
        async for raw_chunk in stream_response.body_iterator:
            line = raw_chunk.decode() if isinstance(raw_chunk, bytes) else raw_chunk
            for part in line.splitlines():
                if part.startswith("data: {"):
                    stream_chunks.append(json.loads(part[6:]))

        nonstream_ctx = PipelineContext(
            request=SimpleNamespace(url=SimpleNamespace(port=3210)),
            stream=False,
            model="backend-os-browser",
            tools=_PWSH_TOOLS,
            bridge_settings=_SETTINGS,
            request_id="think-attached-nonstream",
            target_tab_id=123,
            route_mode="electron",
            job_id="think-attached-nonstream",
        )
        nonstream_response = await StreamOrchestrator.generate_sse(nonstream_ctx)

    stream_tools = [
        chunk
        for chunk in stream_chunks
        if chunk["choices"][0]["delta"].get("tool_calls")
    ]
    stream_content = "".join(
        chunk["choices"][0]["delta"].get("content") or ""
        for chunk in stream_chunks
    )
    assert stream_tools == []
    assert "All verified." in stream_content
    assert "Write-Output nope" not in stream_content
    assert nonstream_response["choices"][0]["message"].get("tool_calls") is None
    assert registrations == []


@pytest.mark.asyncio
async def test_opener_after_closed_think_block_is_strict_without_grace_reminder():
    raw_tight = (
        "<think>\n"
        "Inspect workspace.\n"
        "</think>⟶tool pwsh\n"
        "command=Write-Output ok\n"
        "⟵"
    )
    raw_spaced = (
        "<think>\n"
        "Inspect workspace.\n"
        "</think>\n\n"
        "⟶tool pwsh\n"
        "command=Write-Output spaced\n"
        "⟵"
    )
    _ThinkBoundaryIsolationClient.payload_by_job = {
        "think-tight-stream": raw_tight,
        "think-tight-nonstream": raw_tight,
        "think-spaced-stream": raw_spaced,
    }
    registrations = []

    def register_emitted_tool(*_args, **kwargs):
        registrations.append(kwargs)
        return f"call_strict_{len(registrations)}"

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _ThinkBoundaryIsolationClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value=_SETTINGS,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.log_to_file",
        lambda *_args, **_kwargs: None,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator._register_emitted_client_tool",
        side_effect=register_emitted_tool,
    ):
        for job_id, expected_cmd in [
            ("think-tight-stream", "Write-Output ok"),
            ("think-spaced-stream", "Write-Output spaced"),
        ]:
            stream_ctx = PipelineContext(
                request=SimpleNamespace(url=SimpleNamespace(port=3210)),
                stream=True,
                model="backend-os-browser",
                tools=_PWSH_TOOLS,
                bridge_settings=_SETTINGS,
                request_id=job_id,
                target_tab_id=123,
                route_mode="electron",
                job_id=job_id,
            )
            stream_response = await StreamOrchestrator.generate_sse(stream_ctx)
            stream_tool_calls = []
            async for raw_chunk in stream_response.body_iterator:
                line = raw_chunk.decode() if isinstance(raw_chunk, bytes) else raw_chunk
                for part in line.splitlines():
                    if part.startswith("data: {"):
                        delta = json.loads(part[6:])["choices"][0]["delta"]
                        if delta.get("tool_calls"):
                            stream_tool_calls.extend(delta["tool_calls"])
            assert len(stream_tool_calls) == 1
            assert stream_tool_calls[0]["function"]["name"] == "pwsh"
            assert json.loads(stream_tool_calls[0]["function"]["arguments"]) == {
                "command": expected_cmd
            }

        nonstream_ctx = PipelineContext(
            request=SimpleNamespace(url=SimpleNamespace(port=3210)),
            stream=False,
            model="backend-os-browser",
            tools=_PWSH_TOOLS,
            bridge_settings=_SETTINGS,
            request_id="think-tight-nonstream",
            target_tab_id=123,
            route_mode="electron",
            job_id="think-tight-nonstream",
        )
        nonstream_response = await StreamOrchestrator.generate_sse(nonstream_ctx)

    assert len(nonstream_response["choices"][0]["message"]["tool_calls"]) == 1
    assert registrations == [
        {"direct_tab_id": 123, "standalone_boundary_grace": False},
        {"direct_tab_id": 123, "standalone_boundary_grace": False},
        {"direct_tab_id": 123, "standalone_boundary_grace": False},
    ]
