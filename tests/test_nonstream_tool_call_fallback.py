import json
from types import SimpleNamespace
from unittest.mock import patch

from bridge_core.pipeline.stream_orchestrator import _extract_optional_openai_tool_calls
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.stream_orchestrator import StreamOrchestrator


class _Response:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class _StructuredToolSnapshotClient:
    def __init__(self, base_url=None, **_kwargs):
        self.base_url = base_url

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **_kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response(
                {
                    "status": "ok",
                    "result": json.dumps(
                        {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "structured-1",
                                    "type": "function",
                                    "function": {
                                        "name": "zalo_send_message",
                                        "arguments": json.dumps(
                                            {"threadId": "abc", "text": "hello"}
                                        ),
                                    },
                                }
                            ],
                        }
                    ),
                }
            )

        return _Response(
            {
                "events": [
                    {"kind": "snapshot", "text": "done"},
                    {"kind": "done", "text": "done"},
                ],
                "next_offset": 1,
            }
        )

    async def post(self, _path, **_kwargs):
        return _Response({"cleared": True})


def test_optional_fallback_extracts_openai_tool_calls_and_content():
    payload = {
        "content": "before tool",
        "tool_calls": [
            {
                "id": "call-1",
                "type": "function",
                "function": {
                    "name": "zalo_send_message",
                    "arguments": {"threadId": "abc", "text": "hello"},
                },
            }
        ],
    }

    content, calls = _extract_optional_openai_tool_calls(
        json.dumps(payload),
        valid_tool_names={"zalo_send_message"},
    )

    assert content == "before tool"
    assert calls[0]["function"]["name"] == "zalo_send_message"
    assert json.loads(calls[0]["function"]["arguments"]) == {
        "threadId": "abc",
        "text": "hello",
    }


def test_optional_fallback_rejects_undeclared_tool_names():
    payload = {
        "tool_calls": [
            {
                "function": {
                    "name": "undeclared_tool",
                    "arguments": "{}",
                }
            }
        ]
    }

    assert _extract_optional_openai_tool_calls(
        json.dumps(payload),
        valid_tool_names={"zalo_send_message"},
    ) is None


def test_optional_fallback_ignores_plain_text_and_malformed_json():
    assert _extract_optional_openai_tool_calls(
        "plain assistant output",
        valid_tool_names={"zalo_send_message"},
    ) is None
    assert _extract_optional_openai_tool_calls(
        '{"tool_calls":',
        valid_tool_names={"zalo_send_message"},
    ) is None


def test_nonstream_response_exposes_structured_tool_calls_when_opted_in():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=False,
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {"name": "zalo_send_message", "parameters": {}},
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
            "nonstream_tool_call_fallback_enabled": True,
            "qa_daemon_enabled": False,
        },
        request_id="structured-tool-fallback",
        target_tab_id=123,
        job_id="structured-tool-fallback",
    )

    async def no_sleep(_seconds):
        return None

    async def run():
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _StructuredToolSnapshotClient,
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_base_url",
            return_value="http://127.0.0.1:3210",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_app_token",
            return_value="test-token",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
            return_value=ctx.bridge_settings,
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
            no_sleep,
        ):
            return await StreamOrchestrator.generate_sse(ctx)

    import asyncio

    response = asyncio.run(run())
    message = response["choices"][0]["message"]
    assert message["content"] is None
    assert message["tool_calls"][0]["function"]["name"] == "zalo_send_message"
    assert response["choices"][0]["finish_reason"] == "tool_calls"
