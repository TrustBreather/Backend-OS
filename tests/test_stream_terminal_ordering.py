import json

from jobs import manager


def _read_events(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_late_snapshot_after_done_is_ignored_without_replaying_native_block(
    tmp_path, monkeypatch
):
    """A delayed provider snapshot must not concatenate onto a terminal block."""

    stream_id = "late-snapshot-after-done"
    stream_path = tmp_path / f"{stream_id}.ndjson"
    monkeypatch.setattr(manager, "stream_log_path", lambda _stream_id: stream_path)
    manager._stream_last_text.pop(stream_id, None)

    response = (
        ":::tool pwsh\n"
        "command=Get-ChildItem -Force\n"
        "description=List root entries\n"
        ":::"
    )

    try:
        assert manager.append_stream_log(
            stream_id, {"kind": "snapshot", "text": response}
        )
        assert manager.append_stream_log(stream_id, {"kind": "done", "text": response})

        # This mirrors an in-flight DeepSeek partial that reaches BackendOS
        # after the terminal completion request.
        assert not manager.append_stream_log(
            stream_id, {"kind": "snapshot", "text": response}
        )

        events = _read_events(stream_path)
        assert [event["kind"] for event in events] == ["snapshot", "done"]
        assert events[-1]["text"] == response
    finally:
        manager._stream_last_text.pop(stream_id, None)


def test_non_monotonic_snapshot_is_persisted_as_full_text_for_bridge_reset(
    tmp_path, monkeypatch
):
    """A provider rewrite is a snapshot replacement, never a concatenated delta."""

    stream_id = "revised-snapshot"
    stream_path = tmp_path / f"{stream_id}.ndjson"
    monkeypatch.setattr(manager, "stream_log_path", lambda _stream_id: stream_path)
    manager._stream_last_text.pop(stream_id, None)

    try:
        assert manager.append_stream_log(
            stream_id, {"kind": "snapshot", "text": "first draft"}
        )
        assert manager.append_stream_log(
            stream_id, {"kind": "snapshot", "text": "revised draft"}
        )

        events = _read_events(stream_path)
        assert events[-1]["kind"] == "snapshot"
        assert events[-1]["text"] == "revised draft"
        assert events[-1]["delta"] == "revised draft"
    finally:
        manager._stream_last_text.pop(stream_id, None)


def test_active_snapshot_stream_does_not_rescan_terminal_tail(
    tmp_path, monkeypatch
):
    """Hot snapshot streams use in-memory progress instead of disk tail scans."""

    stream_id = "hot-snapshot-stream"
    stream_path = tmp_path / f"{stream_id}.ndjson"
    monkeypatch.setattr(manager, "stream_log_path", lambda _stream_id: stream_path)
    manager._stream_last_text.pop(stream_id, None)
    tail_scans = []
    original_last_stream_kind = manager._last_stream_kind

    def counted_last_stream_kind(path):
        tail_scans.append(path)
        return original_last_stream_kind(path)

    monkeypatch.setattr(manager, "_last_stream_kind", counted_last_stream_kind)
    try:
        assert manager.append_stream_log(stream_id, {"kind": "snapshot", "text": "a"})
        assert manager.append_stream_log(stream_id, {"kind": "snapshot", "text": "ab"})
        assert manager.append_stream_log(stream_id, {"kind": "snapshot", "text": "abc"})
        assert len(tail_scans) == 1
    finally:
        manager._stream_last_text.pop(stream_id, None)


def test_retry_marker_does_not_replace_task_snapshot_baseline(tmp_path, monkeypatch):
    """A Continue marker must not make the next provider snapshot look new."""
    stream_id = "continuation-task-baseline"
    stream_path = tmp_path / f"{stream_id}.ndjson"
    monkeypatch.setattr(manager, "stream_log_path", lambda _stream_id: stream_path)
    manager._stream_last_text.pop(stream_id, None)

    try:
        assert manager.append_stream_log(
            stream_id,
            {"kind": "snapshot", "text": ":::tool pwsh\ncommand=Get-ChildItem"},
        )
        assert manager.append_stream_log(
            stream_id,
            {"kind": "retrying", "text": "[Provider continuing]"},
        )
        assert manager.append_stream_log(
            stream_id,
            {"kind": "snapshot", "text": ":::tool pwsh\ncommand=Get-ChildItem\ndescription=List"},
        )

        events = _read_events(stream_path)
        assert [event["kind"] for event in events] == [
            "snapshot",
            "retrying",
            "snapshot",
        ]
        assert events[1]["delta"] == "[Provider continuing]"
        assert events[2]["text"] == ""
        assert events[2]["delta"] == "\ndescription=List"
    finally:
        manager._stream_last_text.pop(stream_id, None)


def test_structured_tool_call_preserves_text_baseline_and_terminal_fence(tmp_path, monkeypatch):
    """Structured tool events are durable metadata, not cumulative provider text."""
    stream_id = "structured-tool-baseline"
    stream_path = tmp_path / f"{stream_id}.ndjson"
    monkeypatch.setattr(manager, "stream_log_path", lambda _stream_id: stream_path)
    manager._stream_last_text.pop(stream_id, None)

    try:
        assert manager.append_stream_log(
            stream_id,
            {"kind": "snapshot", "text": "prefix"},
        )
        assert manager.append_stream_log(
            stream_id,
            {
                "kind": "tool_call",
                "call_id": "call_structured_001",
                "name": "lookup",
                "arguments": {"query": "alpha"},
                "wire_type": "function",
            },
        )
        assert manager._stream_last_text[stream_id] == "prefix"
        assert manager.append_stream_log(
            stream_id,
            {"kind": "snapshot", "text": "prefix suffix"},
        )
        assert manager.append_stream_log(
            stream_id,
            {"kind": "done", "text": "prefix suffix"},
        )
        assert not manager.append_stream_log(
            stream_id,
            {
                "kind": "tool_call",
                "call_id": "call_late",
                "name": "lookup",
                "arguments": {"query": "late"},
            },
        )

        events = _read_events(stream_path)
        assert [event["kind"] for event in events] == [
            "snapshot",
            "tool_call",
            "snapshot",
            "done",
        ]
        assert events[1]["text"] == ""
        assert events[1]["delta"] == ""
        assert events[2]["text"] == ""
        assert events[2]["delta"] == " suffix"
    finally:
        manager._stream_last_text.pop(stream_id, None)


def test_terminal_guard_detects_a_done_event_larger_than_tail_scan_chunk(
    tmp_path, monkeypatch
):
    """Terminal detection must remain durable for large final model responses."""

    stream_id = "large-terminal-event"
    stream_path = tmp_path / f"{stream_id}.ndjson"
    monkeypatch.setattr(manager, "stream_log_path", lambda _stream_id: stream_path)
    manager._stream_last_text.pop(stream_id, None)

    try:
        assert manager.append_stream_log(
            stream_id, {"kind": "done", "text": "x" * (16 * 1024)}
        )
        assert not manager.append_stream_log(
            stream_id, {"kind": "snapshot", "text": "late"}
        )

        assert [event["kind"] for event in _read_events(stream_path)] == ["done"]
    finally:
        manager._stream_last_text.pop(stream_id, None)
