import json

from bridge_core.pipeline import stream_orchestrator


def test_terminal_stream_text_reads_done_event_without_external_harvest(tmp_path, monkeypatch):
    stream_path = tmp_path / "task.ndjson"
    stream_path.write_text(
        "\n".join(
            [
                json.dumps({"kind": "snapshot", "delta": "DS"}),
                json.dumps({"kind": "done", "text": "DS_JSON_MATRIX_OK", "delta": ""}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(stream_orchestrator, "stream_log_path", lambda _task_id: stream_path)

    assert (
        stream_orchestrator._read_terminal_stream_text("task-id")
        == "DS_JSON_MATRIX_OK"
    )


def test_terminal_stream_text_returns_none_without_terminal_done(tmp_path, monkeypatch):
    stream_path = tmp_path / "task.ndjson"
    stream_path.write_text(
        json.dumps({"kind": "snapshot", "delta": "partial"}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(stream_orchestrator, "stream_log_path", lambda _task_id: stream_path)

    assert stream_orchestrator._read_terminal_stream_text("task-id") is None
