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
