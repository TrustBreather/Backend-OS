import threading

from swarm_engine import SwarmEngine, SwarmTab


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
