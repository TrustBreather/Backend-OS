import threading
import time
import unittest

from swarm_engine import SwarmEngine, SwarmTab


class StreamCompletionAckTests(unittest.TestCase):
    def setUp(self):
        # Build an isolated engine without loading or writing the real persisted state.
        self.engine = SwarmEngine.__new__(SwarmEngine)
        self.engine.lock = threading.Lock()
        self.engine.tabs = {}
        self.engine.role_map = {}
        self.engine.hub_tab_id = None
        self.engine.pending_injections = {}
        self.engine.pending_tab_retirements = {}
        self.engine.external_callbacks = {}
        self.engine.external_webhook_secrets = {}
        self.engine.external_parent_tabs = {}
        self.engine.external_job_metadata = {}
        self.engine.active_mission = None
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

    def test_completion_cleans_external_metadata_for_non_harvest_stream(self):
        self.engine.tabs[7] = SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=0,
            current_task_payload={"task_id": "req-1", "submit_enabled": False},
        )
        self.engine.external_job_metadata["req-1"] = {"tab_id": 7}
        self.engine.external_callbacks["req-1"] = "http://callback"
        self.engine.external_webhook_secrets["req-1"] = "secret"
        self.engine.external_parent_tabs["req-1"] = 99

        self.engine.complete_stream_task("req-1", tab_id=7)

        self.assertNotIn("req-1", self.engine.external_job_metadata)
        self.assertNotIn("req-1", self.engine.external_callbacks)
        self.assertNotIn("req-1", self.engine.external_webhook_secrets)
        self.assertNotIn("req-1", self.engine.external_parent_tabs)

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

    def test_same_incarnation_reregister_preserves_active_stream_task_until_exact_ack(self):
        self.engine.tabs[7] = SwarmTab(
            tab_id=7,
            role="electron_deepseek",
            last_seen=time.time(),
            current_task_payload={"task_id": "req-active", "submit_enabled": False},
            provider="deepseek",
            registration_kind="electron",
            registration_id="deepseek:incarnation-1",
        )
        self.engine.role_map["electron_deepseek"] = 7
        self.engine.pending_injections[7] = []

        self.assertTrue(
            self.engine.register_tab(
                7,
                "electron_deepseek",
                provider="deepseek",
                registration_kind="electron",
                registration_id="deepseek:incarnation-1",
            )
        )

        self.assertEqual(
            self.engine.tabs[7].current_task_payload,
            {"task_id": "req-active", "submit_enabled": False},
        )
        result = self.engine.complete_stream_task("req-active", tab_id=7)
        self.assertEqual(
            result,
            {"status": "ok", "task_id": "req-active", "cleared": True},
        )
        self.assertIsNone(self.engine.tabs[7].current_task_payload)

    def test_exact_ack_releases_worker_for_fresh_turn_and_stale_ack_cannot_clear_it(self):
        self.engine.tabs[7] = SwarmTab(
            tab_id=7,
            role="electron_deepseek",
            last_seen=time.time(),
            current_task_payload={"task_id": "req-a", "submit_enabled": False},
            provider="deepseek",
            registration_kind="electron",
            registration_id="deepseek:incarnation-1",
        )
        self.engine.role_map["electron_deepseek"] = 7
        self.engine.pending_injections[7] = []

        self.assertTrue(
            self.engine.register_tab(
                7,
                "electron_deepseek",
                provider="deepseek",
                registration_kind="electron",
                registration_id="deepseek:incarnation-1",
            )
        )
        self.assertEqual(self.engine.tabs[7].current_task_payload["task_id"], "req-a")

        exact_ack = self.engine.complete_stream_task("req-a", tab_id=7)
        self.assertTrue(exact_ack["cleared"])
        self.assertIsNone(self.engine.tabs[7].current_task_payload)

        self.engine.pending_injections[7].append(
            {
                "task_id": "req-c",
                "prompt": "fresh user turn",
                "submit_enabled": False,
                "client_pacing_mode": "paced",
            }
        )
        claimed = self.engine.get_pending_tasks(7)
        self.assertEqual(claimed["task_id"], "req-c")
        self.assertEqual(self.engine.tabs[7].current_task_payload["task_id"], "req-c")

        stale_ack = self.engine.complete_stream_task("req-a", tab_id=7)
        self.assertFalse(stale_ack["cleared"])
        self.assertEqual(self.engine.tabs[7].current_task_payload["task_id"], "req-c")

    def test_new_incarnation_does_not_inherit_previous_active_stream_owner(self):
        self.engine.tabs[7] = SwarmTab(
            tab_id=7,
            role="electron_deepseek",
            last_seen=time.time(),
            status="busy",
            current_task_payload={"task_id": "req-old", "submit_enabled": False},
            provider="deepseek",
            registration_kind="electron",
            registration_id="deepseek:incarnation-1",
        )
        self.engine.role_map["electron_deepseek"] = 7
        self.engine.pending_injections[7] = []

        self.assertTrue(
            self.engine.register_tab(
                7,
                "electron_deepseek",
                provider="deepseek",
                registration_kind="electron",
                registration_id="deepseek:incarnation-2",
            )
        )

        self.assertEqual(self.engine.tabs[7].registration_id, "deepseek:incarnation-2")
        self.assertEqual(self.engine.tabs[7].status, "idle")
        self.assertIsNone(self.engine.tabs[7].current_task_payload)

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

    def test_cancel_recovery_cleans_external_metadata(self):
        self.engine.tabs[7] = SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=0,
            current_task_payload={"task_id": "ext-1", "submit_enabled": True},
        )
        self.engine.pending_injections[7] = []
        self.engine.external_job_metadata["ext-1"] = {"tab_id": 7}
        self.engine.external_callbacks["ext-1"] = "http://callback"
        self.engine.external_webhook_secrets["ext-1"] = "secret"
        self.engine.external_parent_tabs["ext-1"] = 99

        self.engine.recover_tab_task(7, action="cancel")

        self.assertNotIn("ext-1", self.engine.external_job_metadata)
        self.assertNotIn("ext-1", self.engine.external_callbacks)
        self.assertNotIn("ext-1", self.engine.external_webhook_secrets)
        self.assertNotIn("ext-1", self.engine.external_parent_tabs)

    def test_unregister_cleans_tab_queue_and_external_job_state(self):
        self.engine.tabs[7] = SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=time.time(),
            current_task_payload={"task_id": "req-current", "submit_enabled": False},
        )
        self.engine.role_map["backend-os-browser"] = 7
        self.engine.pending_injections[7] = [{"task_id": "req-queued"}]
        self.engine.external_callbacks.update({"req-current": "http://callback/current", "req-queued": "http://callback/queued"})
        self.engine.external_webhook_secrets.update({"req-current": "secret-current", "req-queued": "secret-queued"})
        self.engine.external_parent_tabs.update({"req-current": 9, "req-queued": 9})
        self.engine.external_job_metadata.update({"req-current": {}, "req-queued": {}})

        self.assertTrue(self.engine.unregister_tab(7))
        self.assertNotIn(7, self.engine.tabs)
        self.assertNotIn(7, self.engine.pending_injections)
        self.assertNotIn("backend-os-browser", self.engine.role_map)
        self.assertNotIn("req-current", self.engine.external_callbacks)
        self.assertNotIn("req-queued", self.engine.external_callbacks)
        self.assertNotIn("req-current", self.engine.external_job_metadata)
        self.assertNotIn("req-queued", self.engine.external_job_metadata)

    def test_stale_unregister_cannot_remove_recycled_tab_registration(self):
        self.engine.tabs[7] = SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=time.time(),
            registration_id="new-incarnation",
        )
        self.engine.role_map["backend-os-browser"] = 7

        self.assertFalse(self.engine.unregister_tab(7, registration_id="old-incarnation"))
        self.assertIn(7, self.engine.tabs)
        self.assertEqual(self.engine.tabs[7].registration_id, "new-incarnation")

        self.assertTrue(self.engine.unregister_tab(7, registration_id="new-incarnation"))
        self.assertNotIn(7, self.engine.tabs)

    def test_list_workers_garbage_collects_stale_tabs(self):
        self.engine.tabs[7] = SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=time.time() - 601,
            current_task_payload={"task_id": "req-stale", "submit_enabled": False},
        )
        self.engine.role_map["backend-os-browser"] = 7
        self.engine.pending_injections[7] = []

        self.assertEqual(self.engine.list_workers(), [])
        self.assertNotIn(7, self.engine.tabs)
        self.assertEqual(self.saved, 1)

    def test_heartbeat_refreshes_busy_tab_without_consuming_queue(self):
        self.engine.tabs[7] = SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=time.time() - 60,
            status="busy",
        )
        self.engine.pending_injections[7] = [{"task_id": "queued"}]

        result = self.engine.heartbeat_tab(7)

        self.assertTrue(result["registered"])
        self.assertEqual(result["tab_id"], 7)
        self.assertEqual(self.engine.pending_injections[7][0]["task_id"], "queued")
        self.assertGreater(self.engine.tabs[7].last_seen, time.time() - 5)

    def test_heartbeat_unknown_tab_is_non_throwing(self):
        self.assertEqual(
            self.engine.heartbeat_tab(404),
            {"registered": False, "error": "NOT_REGISTERED"},
        )


if __name__ == "__main__":
    unittest.main()
