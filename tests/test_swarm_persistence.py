import json
import threading

from swarm_engine import SwarmEngine, SwarmTab


def _isolated_engine(tmp_path):
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {}
    engine.role_map = {}
    engine.hub_tab_id = None
    engine.active_mission = None
    engine.pending_injections = {}
    engine.mission_queue = []
    engine.external_results = {}
    engine.external_callbacks = {}
    engine.external_webhook_secrets = {}
    engine.external_parent_tabs = {}
    engine.external_job_metadata = {}
    engine.pending_tab_retirements = {}
    engine.persistence_path = tmp_path / "swarm_state.json"
    engine._state_writer_condition = threading.Condition()
    engine._pending_state = None
    engine._state_writer_stop = False
    engine._state_writer_started = True
    engine._state_writer_thread = threading.Thread(
        target=engine._state_writer_loop,
        daemon=True,
    )
    engine._state_writer_thread.start()
    return engine


def test_state_writer_persists_latest_snapshot_atomically(tmp_path):
    engine = _isolated_engine(tmp_path)
    try:
        engine.tabs[7] = SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=1.0,
        )
        engine.save_state()

        engine.tabs.pop(7)
        engine.save_state()
    finally:
        engine.stop_state_writer()

    saved = json.loads(engine.persistence_path.read_text(encoding="utf-8"))
    assert saved["tabs"] == {}
    assert list(tmp_path.glob("*.tmp")) == []


def test_manual_queue_injection_persists_once_after_enqueue():
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.pending_injections = {}
    save_calls = []
    engine.save_state = lambda: save_calls.append(True)

    engine.queue_injection(7, "manual prompt")

    assert len(save_calls) == 1
    assert engine.pending_injections[7][0]["prompt"] == "manual prompt"


def test_explicit_prompt_policy_survives_role_only_reregistration(tmp_path):
    engine = _isolated_engine(tmp_path)
    try:
        engine.register_tab(
            7,
            "backend-os-browser",
            include_system_prompt=False,
        )
        assert engine.tabs[7].include_system_prompt is False

        # A compatibility re-registration that omits the optional field must
        # preserve the explicit Client policy instead of reverting it.
        engine.register_tab(7, "backend-os-browser")
        assert engine.tabs[7].include_system_prompt is False

        # Switching the same tab to another role must not leak the Client-only
        # policy into Hub/Worker registration.
        engine.register_tab(7, "hub")
        assert engine.tabs[7].include_system_prompt is None
    finally:
        engine.stop_state_writer()


def test_persisted_tab_snapshot_keeps_prompt_policy(tmp_path):
    engine = _isolated_engine(tmp_path)
    engine.tabs[7] = SwarmTab(
        tab_id=7,
        role="backend-os-browser",
        last_seen=1.0,
        include_system_prompt=False,
        registration_kind="client",
    )
    engine.save_state()
    engine.stop_state_writer()

    saved = json.loads(engine.persistence_path.read_text(encoding="utf-8"))
    assert saved["tabs"]["7"]["include_system_prompt"] is False
    assert saved["tabs"]["7"]["registration_kind"] == "client"


def test_startup_clears_orphaned_inflight_and_pending_tasks(tmp_path):
    # Prepare a persisted state file with orphaned in-flight and pending streaming tasks
    state_file = tmp_path / "swarm_state.json"
    state_file.write_text(json.dumps({
        "tabs": {
            "910001": {
                "tab_id": 910001,
                "role": "electron_gemini",
                "last_seen": 2000000000.0,
                "status": "idle",
                "current_task_payload": {"task_id": "req-stale-inflight", "prompt": "old prompt"},
                "registration_kind": "electron",
                "registration_id": "inst-1",
            }
        },
        "pending_injections": {
            "910001": [
                {"task_id": "req-stale-pending", "submit_enabled": False},
                {"task_id": "mission-keep", "submit_enabled": True},
            ]
        }
    }), encoding="utf-8")

    # Instantiate SwarmEngine using standard __init__ with the persistence path
    import unittest.mock
    with unittest.mock.patch.object(SwarmEngine, "_cleanup_stale_tabs_no_lock", return_value=[]):
        engine = SwarmEngine(persistence_path=str(state_file))
        try:
            assert engine.tabs[910001].current_task_payload is None
            assert [t["task_id"] for t in engine.pending_injections[910001]] == ["mission-keep"]
        finally:
            engine.stop_state_writer()
