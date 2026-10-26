import asyncio
import json

import pytest
from starlette.requests import Request

from core.config import LOCAL_TOKEN
from swarm.endpoints import (
    _provider_bootstrap_for_provision,
    _internal_provision_tab,
    pending_registrations,
    provisioning_queues,
    sse_events,
)


async def _never_receive():
    """Keep the synthetic SSE request connected for one queue read."""
    await asyncio.Event().wait()


def _sse_request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "http",
            "path": "/v1/swarm/sse/events",
            "query_string": f"token={LOCAL_TOKEN}".encode(),
            "headers": [],
            "server": ("127.0.0.1", 3210),
            "client": ("127.0.0.1", 50000),
        },
        receive=_never_receive,
    )


def test_gemini_provision_bootstrap_is_backend_setting_and_provider_scoped(monkeypatch):
    monkeypatch.setattr(
        "swarm.endpoints.get_bridge_settings",
        lambda: {"gemini_initial_chat_draft_enabled": True},
    )

    assert _provider_bootstrap_for_provision("gemini") == {
        "version": 1,
        "action": "initial_chat_draft",
    }
    assert _provider_bootstrap_for_provision("deepseek") is None
    assert _provider_bootstrap_for_provision(None) is None

    monkeypatch.setattr(
        "swarm.endpoints.get_bridge_settings",
        lambda: {"gemini_initial_chat_draft_enabled": "true"},
    )
    assert _provider_bootstrap_for_provision("gemini") is None


@pytest.mark.asyncio
async def test_internal_gemini_provision_carries_bootstrap_snapshot_to_sse_queue(monkeypatch):
    from swarm import endpoints

    monkeypatch.setattr(
        endpoints,
        "get_bridge_settings",
        lambda: {"gemini_initial_chat_draft_enabled": True},
    )
    queue_key = "test-gemini-bootstrap"
    queue = asyncio.Queue()
    endpoints.provisioning_queues[queue_key] = queue

    try:
        provision_task = asyncio.create_task(
            _internal_provision_tab(
                role="backend-os-browser",
                enable_stream_sync=True,
                provider="gemini",
            )
        )
        message = await asyncio.wait_for(queue.get(), timeout=1.0)

        assert message["provider"] == "gemini"
        assert message["provider_bootstrap"] == {
            "version": 1,
            "action": "initial_chat_draft",
        }

        pending_registrations[message["provision_id"]].set_result(812)
        assert await provision_task == 812
    finally:
        endpoints.provisioning_queues.pop(queue_key, None)


@pytest.mark.asyncio
async def test_sse_preserves_and_replays_retire_control_events(monkeypatch):
    from swarm import endpoints

    retirement = {"old_tab_id": 99, "replacement_tab_id": 100}
    monkeypatch.setattr(
        endpoints.swarm_engine.swarm_engine,
        "get_pending_tab_retirements",
        lambda: [retirement],
    )
    request = _sse_request()
    response = await sse_events(request)
    events = response.body_iterator

    try:
        init = await anext(events)
        assert init["event"] == "INIT"

        replayed_retire = await anext(events)
        assert replayed_retire["event"] == "RETIRE"
        assert json.loads(replayed_retire["data"]) == retirement

        queue = provisioning_queues[id(request)]
        await queue.put(
            {
                "event": "RETIRE",
                "data": json.dumps({"old_tab_id": 101, "replacement_tab_id": 202}),
            }
        )
        retire = await anext(events)

        assert retire["event"] == "RETIRE"
        assert json.loads(retire["data"]) == {
            "old_tab_id": 101,
            "replacement_tab_id": 202,
        }

        await queue.put({"provision_id": "provision-1", "role": "backend-os-browser"})
        provision = await anext(events)
        assert provision["event"] == "PROVISION"
        assert json.loads(provision["data"])["provision_id"] == "provision-1"
    finally:
        await events.aclose()
        provisioning_queues.pop(id(request), None)
