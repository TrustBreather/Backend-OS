import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.stream_orchestrator import StreamOrchestrator


class _Response:
    status_code = 200
    text = ""

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class _SnapshotClient:
    def __init__(self, base_url=None, **_kwargs):
        self.poll_count = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **_kwargs):
        if "/swarm/streams/" not in path:
            return _Response({"status": "ok"})

        self.poll_count += 1
        if self.poll_count == 1:
            return _Response({
                "events": [{"kind": "snapshot", "text": _STREAM_TEXT_CUT_1}],
                "next_offset": 1,
            })
        if self.poll_count == 2:
            return _Response({
                "events": [{"kind": "snapshot", "text": _STREAM_TEXT_CUT_2}],
                "next_offset": 2,
            })
        return _Response({
            "events": [
                {"kind": "snapshot", "text": _STREAM_TEXT},
                {"kind": "done", "text": _STREAM_TEXT},
            ],
            "next_offset": 4,
        })

    async def post(self, _path, **_kwargs):
        return _Response({"cleared": True})


_STREAM_TEXT = (
    ":::tool run_commands\n"
    "@@ commands =\n"
    "• Get-ChildItem -Force | Select-Object Mode,Length,Name | Format-Table -AutoSize\n"
    "• git --no-pager status --short --branch\n"
    ":::\n"
    ":::tool search_codebase\n"
    "@@ queries =\n"
    "• package.json\n"
    "• README\n"
    "• \\\"scripts\\\"\\s*:\n"
    ":::\n"
    ":::tool read_files\n"
    "@@+ files.path = C:\\workspace\\MirrorTab\\\n"
    "• README.md\n"
    "• package.json\n"
    ":::\n"
)

_FIRST_BLOCK_END = _STREAM_TEXT.index(":::tool search_codebase")
_STREAM_TEXT_CUT_1 = _STREAM_TEXT[:_FIRST_BLOCK_END + 60]
_STREAM_TEXT_CUT_2 = _STREAM_TEXT[:_FIRST_BLOCK_END + 70]


@pytest.mark.asyncio
async def test_native_stream_parses_all_blocks_after_partial_snapshots():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={"use_native_grammar_protocol": True},
        request_id="req-test-native-stream",
        target_tab_id=123,
        job_id="req-test-native-stream",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _SnapshotClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value={"use_native_grammar_protocol": True, "qa_daemon_enabled": False},
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            for event_line in line.splitlines():
                if event_line.startswith("data: {"):
                    messages.append(json.loads(event_line[6:]))

    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert [
        message["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
        for message in tool_messages
    ] == ["run_commands", "search_codebase", "read_files"]
    assert all(message["choices"][0]["finish_reason"] is None for message in tool_messages)

    arguments = {
        message["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]:
        json.loads(message["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"])
        for message in tool_messages
    }
    assert arguments["run_commands"]["commands"][0].startswith("Get-ChildItem")
    assert arguments["read_files"]["files"] == [
        {"path": "C:\\workspace\\MirrorTab\\README.md"},
        {"path": "C:\\workspace\\MirrorTab\\package.json"},
    ]

    terminal = messages[-1]["choices"][0]
    assert terminal["delta"] == {}
    assert terminal["finish_reason"] == "tool_calls"

    content_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("content", "").strip()
    ]
    assert not content_messages
