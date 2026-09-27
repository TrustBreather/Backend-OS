import json

from jobs import manager


def test_event_log_default_field_limit_is_64k(monkeypatch, tmp_path):
    events_file = tmp_path / "events.ndjson"
    monkeypatch.delenv("MAX_EVENT_FIELD_LENGTH", raising=False)
    monkeypatch.setattr(manager, "events_path", lambda _job_id: events_file)

    value = "x" * 60_000
    manager.append_event("job-limit", {"type": "custom", "payload": value})

    event = json.loads(events_file.read_text(encoding="utf-8"))
    assert event["payload"] == value


def test_event_log_keeps_marker_for_values_over_limit(monkeypatch, tmp_path):
    events_file = tmp_path / "events.ndjson"
    monkeypatch.delenv("MAX_EVENT_FIELD_LENGTH", raising=False)
    monkeypatch.setattr(manager, "events_path", lambda _job_id: events_file)

    value = "x" * 70_000
    manager.append_event("job-limit", {"type": "custom", "payload": value})

    event = json.loads(events_file.read_text(encoding="utf-8"))
    assert event["payload"].startswith("x" * manager.DEFAULT_EVENT_FIELD_LENGTH)
    assert "[truncated 4464 chars]" in event["payload"]
