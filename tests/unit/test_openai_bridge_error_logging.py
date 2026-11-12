import pytest
from fastapi import HTTPException, Request
from starlette.datastructures import Headers

import openai_bridge


@pytest.mark.asyncio
async def test_chat_completions_logs_http_exception(monkeypatch):
    logged = []
    monkeypatch.setattr(openai_bridge, "log_to_file", lambda msg: logged.append(msg))

    class DummyGateway:
        @staticmethod
        async def authenticate_and_parse(_request):
            raise HTTPException(status_code=503, detail="No bridge worker available")

    monkeypatch.setattr("bridge_core.pipeline.GatewayPipeline", DummyGateway)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v1/chat/completions",
        "headers": [(b"content-length", b"10")],
    }
    request = Request(scope)

    with pytest.raises(HTTPException) as exc_info:
        await openai_bridge.chat_completions(request)

    assert exc_info.value.status_code == 503
    assert any("[Bridge] Chat request rejected: HTTP 503" in msg for msg in logged)
    assert any("No bridge worker available" in msg for msg in logged)


@pytest.mark.asyncio
async def test_chat_completions_logs_unhandled_exception(monkeypatch):
    logged = []
    monkeypatch.setattr(openai_bridge, "log_to_file", lambda msg: logged.append(msg))

    class DummyGateway:
        @staticmethod
        async def authenticate_and_parse(_request):
            raise RuntimeError("Unexpected boom")

    monkeypatch.setattr("bridge_core.pipeline.GatewayPipeline", DummyGateway)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v1/chat/completions",
        "headers": [(b"content-length", b"10")],
    }
    request = Request(scope)

    with pytest.raises(RuntimeError):
        await openai_bridge.chat_completions(request)

    assert any("[Bridge] Chat request failed unhandled: RuntimeError: Unexpected boom" in msg for msg in logged)
