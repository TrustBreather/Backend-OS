import pytest

from api.models import SwarmStreamAppendRequest
from bridge_core.pipeline.stream_orchestrator import _set_retry_window_deadline
from swarm import endpoints


def test_retry_window_is_bounded_and_not_extended_by_duplicate_markers():
    first = _set_retry_window_deadline(None, 100.0, 70000)
    assert first == 170.0
    assert _set_retry_window_deadline(first, 130.0, 70000) == first
    assert _set_retry_window_deadline(None, 200.0, 300000) == 270.0


def test_retrying_stream_contract_accepts_bounded_retry_metadata():
    request = SwarmStreamAppendRequest(
        stream_id="deepseek-provider-stream",
        tab_id=17,
        task_id="chat-task-1",
        mission_id=None,
        kind="retrying",
        text="[Provider retrying]",
        attempt=1,
        retry_after_ms=15000,
        retry_window_ms=60000,
    )

    assert request.kind == "retrying"
    assert request.attempt == 1
    assert request.retry_after_ms == 15000
    assert request.retry_window_ms == 60000


def test_stream_contract_preserves_think_only_fallback_metadata():
    request = SwarmStreamAppendRequest(
        stream_id="deepseek-provider-stream",
        task_id="chat-task-1",
        kind="done",
        text="⟶tool pwsh\ncommand=Get-ChildItem\n⟵",
        is_fallback=True,
    )

    assert request.is_fallback is True


@pytest.mark.asyncio
async def test_retrying_event_is_written_as_non_terminal_stream_event(monkeypatch):
    calls = []

    def record(stream_id, event):
        calls.append((stream_id, event))

    monkeypatch.setattr(endpoints, "append_stream_log", record)

    request = SwarmStreamAppendRequest(
        stream_id="provider-stream",
        tab_id=17,
        task_id="chat-task-1",
        kind="retrying",
        text="[Provider retrying]",
        attempt=1,
        retry_after_ms=15000,
        retry_window_ms=60000,
    )

    result = await endpoints.swarm_stream_append(request)

    assert result == {"status": "ok"}
    assert [stream_id for stream_id, _event in calls] == [
        "provider-stream",
        "chat-task-1",
    ]
    event = calls[0][1]
    assert event["kind"] == "retrying"
    assert event["task_id"] == "chat-task-1"
    assert event["attempt"] == 1
    assert event["retry_after_ms"] == 15000
    assert event["retry_window_ms"] == 60000
    assert event["ts"] is not None
