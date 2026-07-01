import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui_computer_use.engine.context import UI_CONTEXT_STORE, compute_stable_id
from ui_computer_use.engine.context import build_engine_context_response
from ui_computer_use.engine.diagnostics import diagnose_engine
from ui_computer_use_contract.engine_models import (
    ExecutionResult,
    UIActionCandidate,
    UIEngineBudget,
    UIEngineContextRequest,
    UIEngineDebugTraceRequest,
    UIEngineDiagnoseRequest,
    UIEngineGoal,
    UIEngineStepRequest,
)
from ui_computer_use.engine.orchestrator import engine_step
from ui_computer_use.engine.planner import generate_candidates, is_ambiguous
from ui_computer_use.engine.trace import get_debug_trace_response
from ui_computer_use.engine.verifier import verify_action
from ui_computer_use.element_model import merge_elements
from ui_computer_use_contract.ui_models import ActiveWindowCU, OCRBlockEx, Rect, UIElementCU, UISnapshotState
from ui_computer_use.snapshot_store import SNAPSHOT_STORE


def make_snapshot(snapshot_id="snap_engine_1", elements=None):
    return UISnapshotState(
        snapshot_id=snapshot_id,
        job_id="engine_test_job",
        created_at=time.time(),
        active_window=ActiveWindowCU(title="Test Window", process_name="test.exe"),
        elements=elements or [],
        screen_summary="Test Window",
    )


class TestUIEngine(unittest.TestCase):
    def setUp(self):
        SNAPSHOT_STORE.clear()
        UI_CONTEXT_STORE.reset("engine_test_job")

    def test_stable_id_ignores_ref_id(self):
        first = UIElementCU(ref_id="e1", role="button", name="Save", rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9)
        second = UIElementCU(ref_id="e9", role="button", name="Save", rect=Rect(x=12, y=11, width=80, height=30), confidence=0.9)
        self.assertEqual(compute_stable_id(first), compute_stable_id(second))

    def test_context_memory_across_snapshots(self):
        first = make_snapshot("snap_ctx_1", [UIElementCU(ref_id="e1", role="button", name="Save", rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9)])
        second = make_snapshot("snap_ctx_2", [UIElementCU(ref_id="e5", role="button", name="Save", rect=Rect(x=11, y=10, width=80, height=30), confidence=0.9)])
        UI_CONTEXT_STORE.update_from_snapshot(first)
        ctx = UI_CONTEXT_STORE.update_from_snapshot(second)
        self.assertEqual(len(ctx.element_memory), 1)
        identity = next(iter(ctx.element_memory.values()))
        self.assertEqual(identity.seen_count, 2)
        self.assertEqual(identity.last_ref_id, "e5")

    def test_planner_flags_ambiguous_buttons(self):
        snap = make_snapshot(
            "snap_amb",
            [
                UIElementCU(ref_id="e1", role="button", name="OK", rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9, actions=["click"]),
                UIElementCU(ref_id="e2", role="button", name="OK", rect=Rect(x=110, y=10, width=80, height=30), confidence=0.9, actions=["click"]),
            ],
        )
        ctx = UI_CONTEXT_STORE.update_from_snapshot(snap)
        candidates = generate_candidates(snap, ctx, UIEngineGoal(objective="click OK", target_text="OK"), budget=UIEngineStepRequest(job_id="engine_test_job", goal=UIEngineGoal(objective="click OK")).budget)
        self.assertTrue(is_ambiguous(candidates))

    def test_planner_does_not_click_weak_text_match_titlebar_button(self):
        snap = make_snapshot(
            "snap_titlebar",
            [
                UIElementCU(ref_id="e1", role="button", name="Minimize", rect=Rect(x=500, y=0, width=40, height=30), confidence=0.9, actions=["click"]),
                UIElementCU(ref_id="e2", role="button", name="Maximize", rect=Rect(x=540, y=0, width=40, height=30), confidence=0.9, actions=["click"]),
                UIElementCU(ref_id="e3", role="button", name="Close", rect=Rect(x=580, y=0, width=40, height=30), confidence=0.9, actions=["click"]),
            ],
        )
        ctx = UI_CONTEXT_STORE.update_from_snapshot(snap)
        candidates = generate_candidates(snap, ctx, UIEngineGoal(objective="click Save", target_text="Save"), UIEngineBudget())
        self.assertFalse(any(candidate.ref_id == "e3" for candidate in candidates))
        self.assertTrue(any(candidate.action_type == "seek" for candidate in candidates))

    def test_click_expected_result_is_required_when_provided(self):
        before = make_snapshot(
            "snap_before_close",
            [UIElementCU(ref_id="e1", role="button", name="Close", rect=Rect(x=580, y=0, width=40, height=30), confidence=0.9, actions=["click"])],
        )
        after = make_snapshot(
            "snap_after_close",
            [UIElementCU(ref_id="e2", role="button", name="Other App", rect=Rect(x=10, y=10, width=100, height=30), confidence=0.9, actions=["click"])],
        )
        candidate = UIActionCandidate(action_type="click", ref_id="e1", snapshot_id=before.snapshot_id, confidence=0.8)
        result = ExecutionResult(candidate=candidate, status="OK", summary="mock click ok")
        verification = verify_action(before, after, candidate, UIEngineGoal(objective="click Save", target_text="Save", expected_result="Saved OK"), result)
        self.assertFalse(verification["verified"])
        self.assertEqual(verification["checks"]["expected_result_present"], False)

    def test_ocr_merge_labels_child_button_not_parent_window(self):
        elements = [
            UIElementCU(ref_id="", role="window", name="Target", text="Target", rect=Rect(x=100, y=100, width=500, height=400), confidence=0.8),
            UIElementCU(ref_id="", role="button", rect=Rect(x=150, y=220, width=120, height=60), confidence=0.7, actions=["click"]),
        ]
        blocks = [OCRBlockEx(text="SAVE", conf=0.95, rect=Rect(x=60, y=130, width=44, height=18))]
        merged = merge_elements(elements, blocks, origin=(100, 100), interactive_only=True, min_confidence=0.05)
        labels = {element.text for element in merged if element.role == "button"}
        self.assertIn("SAVE", labels)

    def test_diagnostic_step_uses_existing_snapshot_without_acting(self):
        snap = make_snapshot("snap_diag", [UIElementCU(ref_id="e1", role="button", name="Save", rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9, actions=["click"])])
        SNAPSHOT_STORE.put(snap)
        resp = engine_step(UIEngineStepRequest(job_id="engine_test_job", snapshot_id="snap_diag", goal=UIEngineGoal(objective="click Save", target_text="Save"), mode="diagnostic"))
        self.assertEqual(resp.status, "OK")
        self.assertTrue(resp.needs_llm_decision)
        self.assertIsNone(resp.action_taken)
        self.assertGreaterEqual(len(resp.candidates), 1)

    def test_high_risk_action_requires_confirmation(self):
        snap = make_snapshot("snap_risk", [UIElementCU(ref_id="e1", role="button", name="Delete", rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9, actions=["click"], risk_hint="high")])
        SNAPSHOT_STORE.put(snap)
        resp = engine_step(UIEngineStepRequest(job_id="engine_test_job", snapshot_id="snap_risk", goal=UIEngineGoal(objective="click Delete", target_text="Delete")))
        self.assertEqual(resp.status, "NEEDS_CONFIRMATION")
        self.assertEqual(resp.error_code, "CONFIRMATION_REQUIRED")

    def test_autonomous_click_verifies_expected_result_without_real_click(self):
        before = make_snapshot(
            "snap_click_before",
            [UIElementCU(ref_id="e1", role="button", name="Save", rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9, actions=["click"])],
        )
        after = make_snapshot(
            "snap_click_after",
            [UIElementCU(ref_id="e2", role="label", name="Saved", text="Saved", rect=Rect(x=10, y=50, width=80, height=20), confidence=0.9)],
        )
        SNAPSHOT_STORE.put(before)

        def fake_execute(job_id, candidate, goal, budget):
            return ExecutionResult(candidate=candidate, status="OK", summary="mock click ok", before_snapshot_id=before.snapshot_id)

        def fake_observe(req, tier=None):
            SNAPSHOT_STORE.put(after)
            return after

        with patch("ui_computer_use.engine.orchestrator.execute_candidate", side_effect=fake_execute), patch("ui_computer_use.engine.orchestrator._observe_snapshot", side_effect=fake_observe):
            resp = engine_step(
                UIEngineStepRequest(
                    job_id="engine_test_job",
                    snapshot_id=before.snapshot_id,
                    goal=UIEngineGoal(objective="click Save", target_text="Save", expected_result="Saved"),
                    budget=UIEngineBudget(allow_heal=False, allow_seek=False, allow_retries=False),
                )
            )

        self.assertEqual(resp.status, "OK")
        self.assertTrue(resp.done)
        self.assertEqual(resp.action_taken.action_type, "click")
        self.assertEqual(resp.after_snapshot_id, "snap_click_after")

    def test_type_prefers_focused_textbox_without_real_typing(self):
        before = make_snapshot(
            "snap_type_before",
            [
                UIElementCU(ref_id="t1", role="textbox", name="Email", rect=Rect(x=10, y=10, width=180, height=30), confidence=0.9, focused=True, actions=["type"]),
                UIElementCU(ref_id="b1", role="button", name="Continue", rect=Rect(x=10, y=50, width=100, height=30), confidence=0.9, actions=["click"]),
            ],
        )
        after = make_snapshot(
            "snap_type_after",
            [UIElementCU(ref_id="t2", role="textbox", name="Email", value="alice@example.com", rect=Rect(x=10, y=10, width=180, height=30), confidence=0.9, focused=True, actions=["type"])],
        )
        SNAPSHOT_STORE.put(before)

        def fake_execute(job_id, candidate, goal, budget):
            return ExecutionResult(candidate=candidate, status="OK", summary="mock type ok", before_snapshot_id=before.snapshot_id)

        def fake_observe(req, tier=None):
            SNAPSHOT_STORE.put(after)
            return after

        with patch("ui_computer_use.engine.orchestrator.execute_candidate", side_effect=fake_execute), patch("ui_computer_use.engine.orchestrator._observe_snapshot", side_effect=fake_observe):
            resp = engine_step(
                UIEngineStepRequest(
                    job_id="engine_test_job",
                    snapshot_id=before.snapshot_id,
                    goal=UIEngineGoal(objective='type "alice@example.com"', expected_result="alice@example.com"),
                    budget=UIEngineBudget(allow_heal=False, allow_seek=False, allow_retries=False),
                )
            )

        self.assertEqual(resp.status, "OK")
        self.assertEqual(resp.action_taken.action_type, "type")
        self.assertEqual(resp.action_taken.ref_id, "t1")

    def test_seek_candidate_when_target_missing(self):
        snap = make_snapshot(
            "snap_seek",
            [UIElementCU(ref_id="e1", role="button", name="File", rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9, actions=["click"])],
        )
        ctx = UI_CONTEXT_STORE.update_from_snapshot(snap)
        candidates = generate_candidates(snap, ctx, UIEngineGoal(objective="open Settings", target_text="Settings"), UIEngineBudget())
        self.assertTrue(any(candidate.action_type == "seek" for candidate in candidates))

    def test_context_response_is_compact(self):
        elements = [
            UIElementCU(ref_id=f"e{i}", role="button", name=f"Button {i}", rect=Rect(x=i, y=i, width=80, height=30), confidence=0.8, actions=["click"])
            for i in range(60)
        ]
        snap = make_snapshot("snap_context", elements)
        SNAPSHOT_STORE.put(snap)
        resp = build_engine_context_response(UIEngineContextRequest(job_id="engine_test_job", snapshot_id=snap.snapshot_id, max_elements=10))
        self.assertEqual(resp.status, "OK")
        self.assertLessEqual(len(resp.context_frame.compact_elements), 10)
        self.assertIn("elements", resp.memory)

    def test_debug_trace_and_diagnose_target_not_found(self):
        snap = make_snapshot("snap_empty", [])
        SNAPSHOT_STORE.put(snap)
        resp = engine_step(
            UIEngineStepRequest(
                job_id="engine_test_job",
                snapshot_id=snap.snapshot_id,
                goal=UIEngineGoal(objective="click Save", target_text="Save"),
                budget=UIEngineBudget(allow_seek=False, allow_heal=False, allow_retries=False),
            )
        )
        self.assertEqual(resp.status, "FAILED")
        trace_resp = get_debug_trace_response(UIEngineDebugTraceRequest(job_id="engine_test_job", trace_id=resp.trace_id))
        self.assertEqual(trace_resp.status, "OK")
        diag = diagnose_engine(UIEngineDiagnoseRequest(job_id="engine_test_job", trace_id=resp.trace_id))
        self.assertEqual(diag.root_cause, "target_not_found")

    def test_mcp_tool_discovery_includes_engine_tools(self):
        from mcp_sse_router import get_mcp_tools_list

        names = {tool["name"] for tool in get_mcp_tools_list()}
        self.assertIn("ui.engine.step", names)
        self.assertIn("ui.engine.run", names)
        self.assertIn("ui.engine.diagnose", names)


    def test_high_risk_scroll_candidate_blocks_without_match(self):
        """When goal targets a destructive element not visible on screen, the scroll
        candidate should inherit high/critical risk so engine requires confirmation."""
        snap = make_snapshot(
            "snap_delete_not_visible",
            [
                UIElementCU(ref_id="e1", role="button", name="Save", rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9, actions=["click"]),
            ],
        )
        SNAPSHOT_STORE.put(snap)
        ctx = UI_CONTEXT_STORE.update_from_snapshot(snap)
        candidates = generate_candidates(
            snap,
            ctx,
            UIEngineGoal(objective="click Delete Account", target_text="Delete Account"),
            UIEngineBudget(allow_seek=False, allow_heal=False, allow_retries=False),
        )
        # Scroll should be the only candidate (Save doesn't match Delete Account)
        scroll_candidates = [c for c in candidates if c.action_type == "scroll"]
        self.assertTrue(scroll_candidates, "Expected a scroll candidate for off-screen target")
        # Scroll candidate must carry high risk so requires_confirmation fires
        self.assertIn(scroll_candidates[0].risk, {"high", "critical"})

    def test_compact_element_includes_value_for_textbox(self):
        """compact_element should expose 'value' field for textboxes so LLM can read typed content."""
        from ui_computer_use.engine.summarizer import compact_element
        elem = UIElementCU(
            ref_id="t1", role="textbox", name="Email",
            value="alice@example.com",
            rect=Rect(x=10, y=10, width=180, height=30),
            confidence=0.9, actions=["type"]
        )
        compact = compact_element(elem)
        self.assertEqual(compact.get("value"), "alice@example.com")

        # Non-textbox should NOT expose value
        btn = UIElementCU(ref_id="b1", role="button", name="Save", value="Save", rect=Rect(x=10, y=50, width=80, height=30), confidence=0.9, actions=["click"])
        compact_btn = compact_element(btn)
        self.assertNotIn("value", compact_btn)


if __name__ == "__main__":
    unittest.main()
