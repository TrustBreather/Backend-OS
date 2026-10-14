import pytest
import threading

from bridge_core.pipeline import stream_orchestrator
from swarm_engine import SwarmTab, SwarmEngine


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


@pytest.mark.asyncio
async def test_stalled_stream_quarantines_primary_worker(monkeypatch):
    quarantined = []
    monkeypatch.setattr(stream_orchestrator, "get_app_token", lambda: "token")
    monkeypatch.setattr(
        stream_orchestrator,
        "quarantine_tab_routing_state",
        lambda tab_id: quarantined.append(tab_id),
    )
    stream_orchestrator.hijacked_sessions.clear()
    client = FakeStreamClient()

    await stream_orchestrator.cleanup_timed_out_stream_task(
        client,
        "req-stalled",
        7,
        quarantine_tab=True,
    )

    assert quarantined == [7]
    assert [path for path, _ in client.calls] == ["/swarm/streams/complete"]


@pytest.mark.asyncio
async def test_stalled_delegated_stream_quarantines_worker_not_hub(monkeypatch):
    quarantined = []
    monkeypatch.setattr(stream_orchestrator, "get_app_token", lambda: "token")
    monkeypatch.setattr(
        stream_orchestrator,
        "quarantine_tab_routing_state",
        lambda tab_id: quarantined.append(tab_id),
    )
    stream_orchestrator.hijacked_sessions.clear()
    stream_orchestrator.hijacked_sessions[7] = (99, "sub-stalled")
    client = FakeStreamClient()

    try:
        await stream_orchestrator.cleanup_timed_out_stream_task(
            client,
            "sub-stalled",
            7,
            quarantine_tab=True,
        )

        assert quarantined == [99]
        assert [path for path, _ in client.calls] == [
            "/swarm/streams/complete",
            "/swarm/tabs/99/recover",
        ]
        assert 7 not in stream_orchestrator.hijacked_sessions
    finally:
        stream_orchestrator.hijacked_sessions.pop(7, None)


def test_complete_stream_task_releases_orphaned_metadata_for_exact_tab():
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        7: SwarmTab(tab_id=7, role="backend-os-browser", last_seen=0),
    }
    engine.external_job_metadata = {
        "req-orphan": {"tab_id": 7, "one_shot": False},
    }
    engine.external_callbacks = {}
    engine.external_webhook_secrets = {}
    engine.external_parent_tabs = {}
    engine.save_state = lambda: None

    result = engine.complete_stream_task("req-orphan", tab_id=7)

    assert result == {
        "status": "ok",
        "task_id": "req-orphan",
        "cleared": True,
        "orphaned": True,
    }
    assert "req-orphan" not in engine.external_job_metadata
