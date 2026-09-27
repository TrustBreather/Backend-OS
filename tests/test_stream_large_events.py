import json

import pytest

import swarm.endpoints as swarm_endpoints


@pytest.mark.asyncio
async def test_stream_reader_accepts_terminal_event_larger_than_old_256k_limit(
    tmp_path, monkeypatch
):
    stream_path = tmp_path / "large-event.ndjson"
    raw = (json.dumps({"kind": "done", "text": "x" * 300_000}) + "\n").encode()
    stream_path.write_bytes(raw)
    monkeypatch.setattr(swarm_endpoints, "stream_log_path", lambda _stream_id: stream_path)

    result = await swarm_endpoints.swarm_stream_read("large-event")

    assert result["truncated"] is False
    assert result["next_offset"] == len(raw)
    assert len(result["events"]) == 1
    assert len(result["events"][0]["text"]) == 300_000
