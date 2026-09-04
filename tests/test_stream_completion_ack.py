import threading
import unittest

from swarm_engine import SwarmEngine, SwarmTab


class StreamCompletionAckTests(unittest.TestCase):
    def setUp(self):
        # Build an isolated engine without loading or writing the real persisted state.
        self.engine = SwarmEngine.__new__(SwarmEngine)
        self.engine.lock = threading.Lock()
        self.engine.tabs = {}
        self.saved = 0

        def save_state():
            self.saved += 1

        self.engine.save_state = save_state

    def test_clears_only_matching_non_harvest_stream_task(self):
        self.engine.tabs[7] = SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=0,
            current_task_payload={"task_id": "req-1", "submit_enabled": False},
        )

        result = self.engine.complete_stream_task("req-1", tab_id=7)

        self.assertEqual(result, {"status": "ok", "task_id": "req-1", "cleared": True})
        self.assertIsNone(self.engine.tabs[7].current_task_payload)
        self.assertEqual(self.saved, 1)

    def test_late_event_cannot_clear_newer_task(self):
        self.engine.tabs[7] = SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=0,
            current_task_payload={"task_id": "req-new", "submit_enabled": False},
        )

        result = self.engine.complete_stream_task("req-old", tab_id=7)

        self.assertEqual(result, {"status": "ok", "task_id": "req-old", "cleared": False})
        self.assertEqual(self.engine.tabs[7].current_task_payload["task_id"], "req-new")
        self.assertEqual(self.saved, 0)

    def test_harvest_task_remains_tracked(self):
        self.engine.tabs[7] = SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=0,
            current_task_payload={"task_id": "ext-1", "submit_enabled": True},
        )

        result = self.engine.complete_stream_task("ext-1", tab_id=7)

        self.assertFalse(result["cleared"])
        self.assertIn("requires explicit harvest", result["message"])
        self.assertIsNotNone(self.engine.tabs[7].current_task_payload)
        self.assertEqual(self.saved, 0)


if __name__ == "__main__":
    unittest.main()
