import pytest

from bridge_core.pipeline import stream_orchestrator


class FakeStreamClient:
    def __init__(self):
        self.calls = []

    async def post(self, path, **kwargs):
        self.calls.append((path, kwargs))
        return type("Response", (), {"status_code": 200})()


@pytest.mark.asyncio
async def test_timeout_cleanup_acknowledges_normal_stream_task(monkeypatch):
    monkeypatch.setattr(stream_orchestrator, "get_app_token", lambda: "token")
    stream_orchestrator.hijacked_sessions.clear()
    client = FakeStreamClient()

    await stream_orchestrator.cleanup_timed_out_stream_task(client, "req-1", 7)

    assert [path for path, _ in client.calls] == ["/swarm/streams/complete"]
    assert client.calls[0][1]["json"] == {"task_id": "req-1", "tab_id": 7}


@pytest.mark.asyncio
async def test_timeout_cleanup_cancels_matching_delegated_worker(monkeypatch):
    monkeypatch.setattr(stream_orchestrator, "get_app_token", lambda: "token")
    stream_orchestrator.hijacked_sessions.clear()
    stream_orchestrator.hijacked_sessions[7] = (99, "sub-1")
    client = FakeStreamClient()

    try:
        await stream_orchestrator.cleanup_timed_out_stream_task(client, "sub-1", 7)

        assert [path for path, _ in client.calls] == [
            "/swarm/streams/complete",
            "/swarm/tabs/99/recover",
        ]
        assert client.calls[0][1]["json"] == {"task_id": "sub-1", "tab_id": 99}
        assert client.calls[1][1]["params"] == {"action": "cancel"}
        assert 7 not in stream_orchestrator.hijacked_sessions
    finally:
        stream_orchestrator.hijacked_sessions.pop(7, None)
