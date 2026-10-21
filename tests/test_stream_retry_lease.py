import pytest

from api.models import SwarmStreamAppendRequest
from bridge_core.pipeline.stream_orchestrator import _set_retry_window_deadline
from jobs import manager
from swarm import endpoints


def test_retry_window_is_bounded_and_not_extended_by_duplicate_markers():
    first = _set_retry_window_deadline(None, 100.0, 100000)
    assert first == 200.0
    assert _set_retry_window_deadline(first, 130.0, 100000) == first
    assert _set_retry_window_deadline(None, 200.0, 300000) == 300.0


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


def test_stream_contract_accepts_safe_continuation_failure_metadata():
    request = SwarmStreamAppendRequest(
        stream_id="deepseek-provider-stream",
        task_id="chat-task-1",
        kind="continuation_failed",
        text="",
        continuation_action_id="deepseek-continue-1-1",
        continuation_reason="http_status",
        continuation_status=503,
    )

    assert request.kind == "continuation_failed"
    assert request.continuation_reason == "http_status"
    assert request.continuation_status == 503


def test_continuation_failure_is_terminal_and_rejects_late_provider_snapshot(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(manager, "SWARM_STREAMS_DIR", tmp_path)
    manager._stream_last_text.clear()

    assert manager.append_stream_log(
        "continuation-terminal",
        {"kind": "snapshot", "text": "<think>incomplete"},
    )
    assert manager.append_stream_log(
        "continuation-terminal",
        {
            "kind": "continuation_failed",
            "text": "",
            "continuation_reason": "http_status",
        },
    )
    assert manager.append_stream_log(
        "continuation-terminal",
        {"kind": "snapshot", "text": "late provider response"},
    ) is False

    rows = [
        line for line in (
            tmp_path / "continuation-terminal.ndjson"
        ).read_text(encoding="utf-8").splitlines()
        if line
    ]
    assert len(rows) == 2
    assert '"kind": "continuation_failed"' in rows[-1]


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


@pytest.mark.asyncio
async def test_continuation_failure_event_is_mirrored_to_provider_and_task_streams(monkeypatch):
    calls = []

    def record(stream_id, event):
        calls.append((stream_id, event))

    monkeypatch.setattr(endpoints, "append_stream_log", record)
    request = SwarmStreamAppendRequest(
        stream_id="provider-stream",
        tab_id=17,
        task_id="chat-task-1",
        kind="continuation_failed",
        text="",
        continuation_action_id="deepseek-continue-1-1",
        continuation_reason="http_status",
        continuation_status=503,
    )

    result = await endpoints.swarm_stream_append(request)

    assert result == {"status": "ok"}
    assert [stream_id for stream_id, _event in calls] == [
        "provider-stream",
        "chat-task-1",
    ]
    assert calls[0][1]["kind"] == "continuation_failed"
    assert calls[0][1]["continuation_action_id"] == "deepseek-continue-1-1"
    assert calls[0][1]["continuation_reason"] == "http_status"
    assert calls[0][1]["continuation_status"] == 503
