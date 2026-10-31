import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from bridge_core import context_compactor
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline import stream_orchestrator
from bridge_core.pipeline.stream_orchestrator import StreamOrchestrator


EDIT_TOOL = {
    "type": "function",
    "function": {
        "name": "edit",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string"},
                "old_string": {"type": "string"},
                "new_string": {"type": "string"},
            },
            "required": ["file_path", "old_string", "new_string"],
            "additionalProperties": False,
        },
    },
}


def test_compaction_bootstrap_references_snapshot_file_without_inlining_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(context_compactor, "_snapshot_dir", lambda: tmp_path)
    summary = "Intent: preserve this exact checkpoint.\nNext: read the file before acting."

    snapshot = context_compactor.save_context_snapshot(
        tab_id=41,
        summary=summary,
        reason="test_rotation",
    )
    bootstrap = context_compactor.build_compaction_bootstrap(snapshot, previous_tab_id=41)

    assert snapshot.path.is_absolute()
    assert snapshot.path.exists()
    assert snapshot.path.suffix == ".md"
    assert snapshot.path.read_text(encoding="utf-8") == summary + "\n"
    metadata_path = tmp_path / f"{snapshot.context_id}.json"
    assert metadata_path.exists()
    assert json.loads(metadata_path.read_text(encoding="utf-8"))["summary"] == summary
    assert len(snapshot.path.read_text(encoding="utf-8").splitlines()) == len(summary.splitlines())
    assert "\\n" not in snapshot.path.read_text(encoding="utf-8")
    assert bootstrap == (
        "[BACKENDOS CONTEXT ROTATION — CONTINUE SESSION]\n"
        "Read the snapshot first.\n"
        f"snapshot_path={snapshot.path.resolve()}\n"
        "[BACKENDOS CONTEXT ROTATION — END]\n"
    )
    assert summary not in bootstrap


class _RotationResponse:
    status_code = 200
    text = ""

    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload

    def raise_for_status(self):
        return None


class _RotationClient:
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        self.base_url = base_url
        self.enqueued = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **_kwargs):
        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id.startswith("grammar-feedback-"):
            text = (
                "⟶tool edit\n"
                "file_path=C:\\fixture.ps1\n"
                "old_string=old\n"
                "new_string=new\n"
                "⟵"
            )
        elif job_id.startswith("compact-"):
            text = (
                "I'll start by reading the context snapshot.\n\n"
                "⟶tool read\n"
                "file_path=C:\\fixture\\context.md\n"
                "⟵"
            )
        else:
            text = (
                "⟶tool backendos_compact_context\n"
                "summary=preserve this checkpoint\n"
                "reason=automatic_turn_threshold\n"
                "⟵"
            )
        return _RotationResponse(
            {
                "events": [
                    {"kind": "snapshot", "text": text},
                    {"kind": "done", "text": text},
                ],
                "next_offset": 1,
            }
        )

    async def post(self, path, **kwargs):
        payload = kwargs.get("json") or {}
        if path == "/swarm/external/enqueue":
            self.enqueued.append(payload)
        return _RotationResponse({"status": "ok", "cleared": True})


@pytest.mark.asyncio
async def test_context_rotation_bootstrap_reaches_replacement_parser(tmp_path, monkeypatch):
    """A compact turn must hand off context before the replacement is parsed."""

    _RotationClient.instances.clear()
    monkeypatch.setattr(context_compactor, "_snapshot_dir", lambda: tmp_path)

    async def no_sleep(_seconds):
        return None

    async def provision(_client, **_kwargs):
        return 456

    settings = {
        "use_native_grammar_protocol": True,
        "native_grammar_syntax_version": "unicode_frame_v1",
        "native_context_compaction_enabled": True,
        "qa_daemon_enabled": False,
    }
    ctx = PipelineContext(
        request=SimpleNamespace(url=SimpleNamespace(port=3210)),
        stream=True,
        model="backend-os-browser",
        tools=[EDIT_TOOL],
        bridge_settings=settings,
        request_id="context-rotation-boundary",
        target_tab_id=123,
        actual_enqueue_tab_id=123,
        job_id="context-rotation-boundary",
    )

    with patch.object(stream_orchestrator.httpx, "AsyncClient", _RotationClient), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value=settings,
    ), patch(
        "bridge_core.hosts.extension_driver._provision_via_extension_sse",
        new=provision,
    ), patch(
        "openai_bridge.activate_tab_rotation",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.build_initial_system_prompt",
        return_value="",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.build_tool_guidance",
        return_value="",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        new=no_sleep,
    ), patch.object(stream_orchestrator, "initiated_tabs", set()), patch.object(
        stream_orchestrator, "tab_tool_signatures", {}
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            for event_line in line.splitlines():
                if event_line.startswith("data: {"):
                    messages.append(json.loads(event_line[6:]))

    client = _RotationClient.instances[-1]
    bootstrap_tasks = [
        task
        for task in client.enqueued
        if task.get("client_job_id", "").startswith("compact-")
    ]
    assert len(bootstrap_tasks) == 1
    assert "retire_tab_id" not in bootstrap_tasks[0]
    bootstrap = bootstrap_tasks[0]["text"]
    assert "Read the snapshot first." in bootstrap
    assert "snapshot_path=" in bootstrap

    feedback_tasks = [
        task
        for task in client.enqueued
        if task.get("client_job_id", "").startswith("grammar-feedback-")
    ]
    assert len(feedback_tasks) == 1
    assert feedback_tasks[0]["tab_id"] == 456

    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert tool_messages
    assert [
        message["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
        for message in tool_messages
    ] == ["edit"]
    content_messages = [
        message["choices"][0]["delta"].get("content", "")
        for message in messages
    ]
    assert "⟶tool read" not in "".join(content_messages)
