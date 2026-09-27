import json
import threading

import pytest
from fastapi import BackgroundTasks

from swarm_engine import SwarmEngine, SwarmTab
from api.models import SwarmExternalEnqueueRequest, SwarmExternalHarvestRequest
import swarm.endpoints as swarm_endpoints


def _isolated_engine():
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        7: SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=0,
            current_task_payload={"task_id": "sub-good"},
        )
    }
    engine.external_results = {}
    engine.external_callbacks = {}
    engine.external_webhook_secrets = {}
    engine.external_parent_tabs = {}
    engine.external_job_metadata = {
        "sub-good": {"tab_id": 7, "one_shot": False},
    }
    engine.qa_handoffs = []
    engine.hub_tab_id = None
    engine.active_mission = None
    engine.save_state = lambda: None
    return engine


def test_external_harvest_rejects_unknown_job_id():
    engine = _isolated_engine()

    assert engine.submit_external_result(7, "stale", "sub-unknown") is False
    assert engine.external_results == {}


def test_external_harvest_rejects_stale_job_for_current_tab():
    engine = _isolated_engine()
    engine.external_job_metadata["sub-old"] = {"tab_id": 7, "one_shot": False}

    assert engine.submit_external_result(7, "stale", "sub-old") is False
    assert engine.external_results == {}


@pytest.mark.asyncio
async def test_external_harvest_rejection_is_non_2xx(monkeypatch):
    engine = _isolated_engine()
    monkeypatch.setattr(swarm_endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints, "auth_dep", lambda *_args, **_kwargs: True)

    response = await swarm_endpoints.swarm_external_harvest(
        SwarmExternalHarvestRequest(tab_id=7, content="stale", job_id="sub-unknown"),
        BackgroundTasks(),
        authorization="Bearer test",
    )

    assert response.status_code == 409
    assert json.loads(response.body)["error"] == "HARVEST_REJECTED"


@pytest.mark.asyncio
@pytest.mark.parametrize("one_shot", [False, True])
async def test_external_enqueue_mutations_run_under_engine_lock(monkeypatch, one_shot):
    class ProbeLock:
        def __init__(self):
            self.held = False

        def __enter__(self):
            self.held = True
            return self

        def __exit__(self, *_args):
            self.held = False

    class ProbeEngine:
        def __init__(self):
            self.lock = ProbeLock()
            self.tabs = {7: object()}
            self.pending_injections = {}
            self.external_callbacks = {}
            self.external_webhook_secrets = {}
            self.external_parent_tabs = {}
            self.external_job_metadata = {}
            self.save_calls = 0

        def _queue_injection_no_lock(self, **_kwargs):
            assert self.lock.held

        def save_state(self):
            assert not self.lock.held
            self.save_calls += 1
            assert self.external_job_metadata

    engine = ProbeEngine()
    monkeypatch.setattr(swarm_endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints, "auth_dep", lambda *_args, **_kwargs: True)

    response = await swarm_endpoints.swarm_external_enqueue(
        SwarmExternalEnqueueRequest(tab_id=7, text="work", one_shot=one_shot),
        authorization="Bearer test",
    )

    assert response["status"] == "ok"
    assert engine.save_calls == 1
