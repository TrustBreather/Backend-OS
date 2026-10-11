import threading
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest


@pytest.mark.asyncio
async def test_qa_resume_routes_verdict_to_main_stream_task():
    from bridge_core.qa_resume import (
        bind_qa_job,
        clear_qa_resume_state,
        register_qa_resume,
    )
    from bridge_core.watchdog import _queue_qa_resume_injection

    class Engine:
        def __init__(self):
            self.lock = threading.RLock()
            self.pending_injections = {7: []}
            self.saved = 0

        def _queue_injection_no_lock(self, **kwargs):
            self.pending_injections.setdefault(kwargs["tab_id"], []).append(kwargs)

        def save_state(self):
            self.saved += 1

    engine = Engine()
    try:
        future = register_qa_resume("main-stream-1")
        bind_qa_job("qa_tab_7_resume", "main-stream-1")

        assert _queue_qa_resume_injection(
            engine,
            7,
            "qa_tab_7_resume",
            "[SYSTEM: Checkpoint QA Passed. Auto-continue with your next tasks.]",
        ) is True

        continuation_id = await future
        queued = engine.pending_injections[7][0]
        assert continuation_id == queued["task_id"]
        assert queued["submit_enabled"] is False
        assert queued["mission_id"] == "qa:qa_tab_7_resume"
    finally:
        clear_qa_resume_state()


@pytest.mark.asyncio
async def test_checkpoint_keeps_client_stream_open_until_qa_continuation(monkeypatch):
    from bridge_core.pipeline.context import PipelineContext
    from bridge_core.pipeline.stream_orchestrator import StreamOrchestrator
    from bridge_core.qa_resume import clear_qa_resume_state

    class Response:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

        def raise_for_status(self):
            return None

    class Client:
        def __init__(self, **_kwargs):
            self.posts = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, path, **_kwargs):
            stream_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
            if stream_id == "main-stream":
                text = "before\n:::checkpoint\nreview this\n:::"
            else:
                text = "QA continuation reached the client."
            return Response(
                {
                    "events": [
                        {"kind": "snapshot", "text": text},
                        {"kind": "done", "text": text},
                    ],
                    "next_offset": 1,
                }
            )

        async def post(self, path, **kwargs):
            self.posts.append((path, kwargs))
            return Response({"cleared": True})

    loop = __import__("asyncio").get_running_loop()
    resume_future = loop.create_future()

    def register(_job_id):
        return resume_future

    async def dispatch(*_args, **_kwargs):
        resume_future.set_result("qa-resume-1")

    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": True,
        },
        request_id="qa-client-resume-test",
        target_tab_id=7001,
        job_id="main-stream",
    )

    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient", Client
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
        lambda: ctx.bridge_settings,
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.register_qa_resume", register
    )
    monkeypatch.setattr(
        "bridge_core.watchdog._dispatch_qa_task", dispatch
    )
    clear_qa_resume_state()
    try:
        response = await StreamOrchestrator.generate_sse(ctx)
        raw = []
        async for item in response.body_iterator:
            raw.append(item.decode() if isinstance(item, bytes) else item)
    finally:
        clear_qa_resume_state()

    payload_text = "".join(raw)
    assert "before" in payload_text
    assert "QA continuation reached the client." in payload_text
    assert payload_text.count("data: [DONE]") == 1
