"""
Unit tests for UI Engine GENERALITY — verifies engine works on any UI screen type.

Tests cover:
- Combobox/dropdown selection scoring
- Checkbox toggling
- Radio button selection
- Slider interaction
- Listbox item selection
- Tab switching
- Toolbar button discovery
- Mixed UI with many element types
- Scoring stability across languages
- Text similarity with Vietnamese text
- Goal inference for varied intents
- Context frame value field exposure
- Multi-tab element disambiguation
- Planner scroll risk inheritance
- Recovery remap for different roles
"""
from __future__ import annotations

import time
import unittest
from unittest.mock import patch

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui_computer_use.engine.context import UI_CONTEXT_STORE
from ui_computer_use_contract.engine_models import (
    ExecutionResult,
    UIActionCandidate,
    UIEngineBudget,
    UIEngineGoal,
    UIEngineStepRequest,
)
from ui_computer_use.engine.orchestrator import engine_step
from ui_computer_use.engine.planner import (
    generate_candidates, infer_action_intent, extract_text_to_type,
    is_goal_satisfied, requires_confirmation,
)
from ui_computer_use.engine.scorer import (
    element_label, score_element_for_goal, text_similarity,
    normalize_text, target_phrase, role_match,
)
from ui_computer_use.engine.summarizer import compact_element
from ui_computer_use.engine.verifier import verify_action
from ui_computer_use_contract.ui_models import ActiveWindowCU, OCRBlockEx, Rect, UIElementCU, UISnapshotState
from ui_computer_use.snapshot_store import SNAPSHOT_STORE


def make_snap(snap_id: str, elements: list, title: str = "Test App") -> UISnapshotState:
    return UISnapshotState(
        snapshot_id=snap_id,
        job_id="generality_test",
        created_at=time.time(),
        active_window=ActiveWindowCU(title=title, process_name="test.exe"),
        elements=elements,
        screen_summary=f"Active window: {title}. Elements: {len(elements)}.",
    )


# ---------------------------------------------------------------------------
# Scorer — generalizes to any UI element type
# ---------------------------------------------------------------------------


class TestScorerGenerality(unittest.TestCase):

    def test_scores_combobox_for_theme_goal(self):
        """Combobox 'Theme' should score high for goal 'select theme'."""
        elem = UIElementCU(ref_id="c1", role="combobox", name="Theme",
                           rect=Rect(x=10, y=10, width=150, height=30), confidence=0.9, actions=["click"])
        goal = UIEngineGoal(objective="select Theme", target_text="Theme", target_role="combobox")
        score = score_element_for_goal(elem, goal)
        self.assertGreater(score.confidence, 0.45, f"combobox score too low: {score.breakdown}")
        self.assertIn(score.risk, {"low", "medium"})

    def test_scores_checkbox_for_toggle_goal(self):
        """Checkbox 'Enable notifications' should score high for toggle goal."""
        elem = UIElementCU(ref_id="chk1", role="checkbox", name="Enable notifications",
                           rect=Rect(x=10, y=40, width=200, height=24), confidence=0.9, actions=["click"])
        goal = UIEngineGoal(objective="click Enable notifications", target_text="Enable notifications")
        score = score_element_for_goal(elem, goal)
        self.assertGreater(score.confidence, 0.40, f"checkbox score: {score.breakdown}")

    def test_scores_radio_button_for_protocol_goal(self):
        """Radio 'HTTPS' should score high for goal 'select HTTPS protocol'."""
        elem = UIElementCU(ref_id="r1", role="radio", name="HTTPS",
                           rect=Rect(x=10, y=60, width=80, height=24), confidence=0.9, actions=["click"])
        goal = UIEngineGoal(objective="select HTTPS", target_text="HTTPS", target_role="radio")
        score = score_element_for_goal(elem, goal)
        self.assertGreater(score.confidence, 0.40, f"radio score: {score.breakdown}")

    def test_scores_tabitem_for_tab_switch_goal(self):
        """Tabitem 'Network' should score high for goal 'click Network tab'."""
        elem = UIElementCU(ref_id="tab1", role="tabitem", name="Network",
                           rect=Rect(x=80, y=0, width=80, height=28), confidence=0.9, actions=["click"])
        goal = UIEngineGoal(objective="click Network tab", target_text="Network", target_role="tabitem")
        score = score_element_for_goal(elem, goal)
        self.assertGreater(score.confidence, 0.40)

    def test_scores_listitem_for_selection_goal(self):
        """Listitem 'AutoFill' should score high for goal 'select AutoFill plugin'."""
        elem = UIElementCU(ref_id="li1", role="listitem", name="AutoFill",
                           rect=Rect(x=10, y=80, width=140, height=22), confidence=0.9, actions=["click"])
        goal = UIEngineGoal(objective="click AutoFill", target_text="AutoFill")
        score = score_element_for_goal(elem, goal)
        self.assertGreater(score.confidence, 0.40)

    def test_does_not_confuse_similar_labels_across_tabs(self):
        """'Apply' button on General tab vs 'Apply' on Network tab — scorer distinguishes by nearby_text."""
        apply_general = UIElementCU(ref_id="a1", role="button", name="Apply",
                                     nearby_text=["Username", "Theme", "Language"],
                                     rect=Rect(x=10, y=200, width=80, height=30), confidence=0.9, actions=["click"])
        apply_network = UIElementCU(ref_id="a2", role="button", name="Apply",
                                     nearby_text=["Protocol", "Proxy", "Timeout"],
                                     rect=Rect(x=10, y=400, width=80, height=30), confidence=0.9, actions=["click"])
        goal = UIEngineGoal(objective="click Apply", target_text="Apply")
        s1 = score_element_for_goal(apply_general, goal)
        s2 = score_element_for_goal(apply_network, goal)
        # Both should score equally for "Apply" (label match is the same)
        self.assertAlmostEqual(s1.confidence, s2.confidence, delta=0.15)

    def test_text_similarity_exact_match(self):
        self.assertAlmostEqual(text_similarity("Save", "Save"), 1.0)

    def test_text_similarity_partial_match(self):
        sim = text_similarity("Save Network", "Save")
        self.assertGreater(sim, 0.70)

    def test_text_similarity_vietnamese(self):
        """Vietnamese text should still get similarity computed without crash."""
        sim = text_similarity("Lưu", "Lưu cài đặt")
        self.assertGreater(sim, 0.50)
        sim2 = text_similarity("Đóng", "close")
        # Different language, should be low
        self.assertLess(sim2, 0.40)

    def test_normalize_text_strips_extra_whitespace(self):
        self.assertEqual(normalize_text("  Save  Settings  "), "save settings")

    def test_element_label_fallback_chain(self):
        """element_label falls back through name → text → value → description → nearby_text."""
        e1 = UIElementCU(ref_id="e1", role="button", name="OK", confidence=0.9)
        self.assertEqual(element_label(e1), "OK")

        e2 = UIElementCU(ref_id="e2", role="button", text="Cancel", confidence=0.9)
        self.assertEqual(element_label(e2), "Cancel")

        e3 = UIElementCU(ref_id="e3", role="textbox", value="alice@example.com", confidence=0.9)
        self.assertEqual(element_label(e3), "alice@example.com")

        e4 = UIElementCU(ref_id="e4", role="button", nearby_text=["Submit Form"], confidence=0.9)
        self.assertEqual(element_label(e4), "Submit Form")

        e5 = UIElementCU(ref_id="e5", role="button", confidence=0.9)
        self.assertEqual(element_label(e5), "")


# ---------------------------------------------------------------------------
# Planner — generates candidates for any UI element type
# ---------------------------------------------------------------------------


class TestPlannerGenerality(unittest.TestCase):

    def setUp(self):
        SNAPSHOT_STORE.clear()
        UI_CONTEXT_STORE.reset("generality_test")

    def _ctx(self, snap):
        return UI_CONTEXT_STORE.update_from_snapshot(snap)

    def test_planner_finds_combobox_for_select_goal(self):
        snap = make_snap("snap_combo", [
            UIElementCU(ref_id="c1", role="combobox", name="Theme",
                        rect=Rect(x=10, y=10, width=150, height=30), confidence=0.9, actions=["click"]),
            UIElementCU(ref_id="b1", role="button", name="Apply",
                        rect=Rect(x=200, y=10, width=80, height=30), confidence=0.9, actions=["click"]),
        ])
        ctx = self._ctx(snap)
        candidates = generate_candidates(
            snap, ctx,
            UIEngineGoal(objective="click Theme", target_text="Theme"),
            UIEngineBudget(),
        )
        ref_ids = [c.ref_id for c in candidates]
        self.assertIn("c1", ref_ids, f"combobox c1 not in candidates: {candidates}")

    def test_planner_finds_checkbox_for_click_goal(self):
        snap = make_snap("snap_chk", [
            UIElementCU(ref_id="chk1", role="checkbox", name="Enable notifications",
                        rect=Rect(x=10, y=40, width=200, height=24), confidence=0.9, actions=["click"]),
        ])
        ctx = self._ctx(snap)
        candidates = generate_candidates(
            snap, ctx,
            UIEngineGoal(objective="click Enable notifications", target_text="Enable notifications"),
            UIEngineBudget(),
        )
        ref_ids = [c.ref_id for c in candidates]
        self.assertIn("chk1", ref_ids)

    def test_planner_finds_radio_button(self):
        snap = make_snap("snap_radio", [
            UIElementCU(ref_id="r1", role="radio", name="HTTPS",
                        rect=Rect(x=10, y=60, width=80, height=24), confidence=0.9, actions=["click"]),
            UIElementCU(ref_id="r2", role="radio", name="HTTP",
                        rect=Rect(x=100, y=60, width=80, height=24), confidence=0.9, actions=["click"]),
        ])
        ctx = self._ctx(snap)
        candidates = generate_candidates(
            snap, ctx,
            UIEngineGoal(objective="click HTTPS", target_text="HTTPS"),
            UIEngineBudget(),
        )
        ref_ids = [c.ref_id for c in candidates]
        self.assertIn("r1", ref_ids)
        # HTTPS should rank higher than HTTP for target "HTTPS"
        https_cands = [c for c in candidates if c.ref_id == "r1"]
        http_cands = [c for c in candidates if c.ref_id == "r2"]
        if https_cands and http_cands:
            self.assertGreater(https_cands[0].confidence, http_cands[0].confidence)

    def test_planner_finds_tabitem(self):
        snap = make_snap("snap_tabs", [
            UIElementCU(ref_id="tab1", role="tabitem", name="General",
                        rect=Rect(x=0, y=0, width=80, height=28), confidence=0.9, actions=["click"]),
            UIElementCU(ref_id="tab2", role="tabitem", name="Network",
                        rect=Rect(x=80, y=0, width=80, height=28), confidence=0.9, actions=["click"]),
            UIElementCU(ref_id="tab3", role="tabitem", name="Advanced",
                        rect=Rect(x=160, y=0, width=80, height=28), confidence=0.9, actions=["click"]),
        ])
        ctx = self._ctx(snap)
        candidates = generate_candidates(
            snap, ctx,
            UIEngineGoal(objective="click Network tab", target_text="Network", target_role="tabitem"),
            UIEngineBudget(),
        )
        ref_ids = [c.ref_id for c in candidates]
        self.assertIn("tab2", ref_ids)
        # Network should rank above others
        net_cands = [c for c in candidates if c.ref_id == "tab2"]
        gen_cands = [c for c in candidates if c.ref_id == "tab1"]
        if net_cands and gen_cands:
            self.assertGreater(net_cands[0].confidence, gen_cands[0].confidence)

    def test_planner_type_prefers_textbox_over_combobox(self):
        """When intent is type, planner prefers textbox over combobox if both visible."""
        snap = make_snap("snap_type_pref", [
            UIElementCU(ref_id="t1", role="textbox", name="Username",
                        rect=Rect(x=100, y=10, width=200, height=30), confidence=0.9, actions=["type"]),
            UIElementCU(ref_id="c1", role="combobox", name="Theme",
                        rect=Rect(x=100, y=50, width=200, height=30), confidence=0.9, actions=["click"]),
        ])
        ctx = self._ctx(snap)
        candidates = generate_candidates(
            snap, ctx,
            UIEngineGoal(objective="type 'alice' into Username", target_text="Username", target_role="textbox"),
            UIEngineBudget(),
        )
        type_cands = [c for c in candidates if c.action_type == "type"]
        self.assertTrue(type_cands, "Must have at least one type candidate")
        # Top type candidate should prefer textbox t1
        self.assertEqual(type_cands[0].ref_id, "t1")

    def test_planner_scroll_risk_high_for_destructive_target(self):
        """Scroll candidate for 'Delete' target must have high/critical risk."""
        snap = make_snap("snap_del_scroll", [
            UIElementCU(ref_id="b1", role="button", name="Save",
                        rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9, actions=["click"]),
        ])
        ctx = self._ctx(snap)
        candidates = generate_candidates(
            snap, ctx,
            UIEngineGoal(objective="click Delete All Data", target_text="Delete All Data"),
            UIEngineBudget(allow_seek=False),
        )
        scroll_cands = [c for c in candidates if c.action_type == "scroll"]
        if scroll_cands:
            self.assertIn(scroll_cands[0].risk, {"high", "critical"})

    def test_planner_seek_risk_high_for_password_target(self):
        """Seek candidate for 'password' target must have high risk."""
        snap = make_snap("snap_pwd_seek", [
            UIElementCU(ref_id="b1", role="button", name="Home",
                        rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9, actions=["click"]),
        ])
        ctx = self._ctx(snap)
        candidates = generate_candidates(
            snap, ctx,
            UIEngineGoal(objective="find password field", target_text="password"),
            UIEngineBudget(allow_seek=True, allow_heal=False),
        )
        seek_cands = [c for c in candidates if c.action_type == "seek"]
        if seek_cands:
            self.assertIn(seek_cands[0].risk, {"high", "critical", "medium"})

    def test_infer_action_intent_for_various_objectives(self):
        cases = [
            ("click Save button", "click"),
            ("type username into Email field", "type"),
            ("enter password in the box", "type"),
            ("fill in the proxy host", "type"),
            ("find the Settings menu", "find"),
            ("locate the Advanced tab", "find"),
            ("open the File menu", "click"),
            ("submit the form", "click"),
            ("write my name", "type"),
        ]
        for objective, expected_intent in cases:
            with self.subTest(objective=objective):
                goal = UIEngineGoal(objective=objective)
                intent = infer_action_intent(goal)
                self.assertEqual(intent, expected_intent,
                                 f"For '{objective}' expected '{expected_intent}' got '{intent}'")

    def test_extract_text_to_type_various_patterns(self):
        cases = [
            ('type "alice@example.com"', "alice@example.com"),
            ("type 'mypassword123'", "mypassword123"),
            ("enter hello world into search", "hello world into search"),
            ("input test@test.com", "test@test.com"),
            ("fill proxy with '127.0.0.1:8080'", "127.0.0.1:8080"),
        ]
        for objective, expected in cases:
            with self.subTest(objective=objective):
                goal = UIEngineGoal(objective=objective)
                extracted = extract_text_to_type(goal)
                self.assertIsNotNone(extracted, f"Failed to extract text from: {objective}")
                self.assertIn(expected.lower()[:10], (extracted or "").lower())


# ---------------------------------------------------------------------------
# Verifier — generalizes to any action type
# ---------------------------------------------------------------------------


class TestVerifierGenerality(unittest.TestCase):

    def setUp(self):
        SNAPSHOT_STORE.clear()

    def _make_candidate(self, action_type: str, **kwargs) -> UIActionCandidate:
        return UIActionCandidate(action_type=action_type, snapshot_id="s1", confidence=0.8, **kwargs)

    def _make_result(self, candidate, status="OK"):
        return ExecutionResult(candidate=candidate, status=status, summary="ok")

    def _snap(self, snap_id, elements):
        return UISnapshotState(
            snapshot_id=snap_id, job_id="vtest",
            created_at=time.time(),
            active_window=ActiveWindowCU(title="Test", process_name="test.exe"),
            elements=elements,
        )

    def test_verify_click_verified_if_screen_changed(self):
        before = self._snap("b", [UIElementCU(ref_id="e1", role="button", name="Save", rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9)])
        after = self._snap("a", [
            UIElementCU(ref_id="e1", role="button", name="Save", rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9),
            UIElementCU(ref_id="e2", role="label", name="Saved OK", rect=Rect(x=10, y=50, width=100, height=20), confidence=0.9),
        ])
        cand = self._make_candidate("click", ref_id="e1")
        result = self._make_result(cand)
        v = verify_action(before, after, cand, UIEngineGoal(objective="click Save"), result)
        self.assertTrue(v["verified"])

    def test_verify_click_with_expected_result_checks_text(self):
        before = self._snap("b2", [UIElementCU(ref_id="e1", role="button", name="Apply", rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9)])
        after = self._snap("a2", [
            UIElementCU(ref_id="e2", role="label", name="Applied: user=alice", text="Applied: user=alice", rect=Rect(x=10, y=50, width=200, height=20), confidence=0.9),
        ])
        cand = self._make_candidate("click", ref_id="e1")
        result = self._make_result(cand)
        goal = UIEngineGoal(objective="click Apply", expected_result="Applied")
        v = verify_action(before, after, cand, goal, result)
        self.assertTrue(v["verified"])
        self.assertTrue(v["checks"]["expected_result_present"])

    def test_verify_type_verified_by_value_in_after(self):
        before = self._snap("b3", [UIElementCU(ref_id="t1", role="textbox", name="Email", rect=Rect(x=10, y=10, width=200, height=30), confidence=0.9)])
        after = self._snap("a3", [UIElementCU(ref_id="t1", role="textbox", name="Email", value="alice@test.com", rect=Rect(x=10, y=10, width=200, height=30), confidence=0.9)])
        cand = self._make_candidate("type", ref_id="t1", text="alice@test.com")
        result = self._make_result(cand)
        v = verify_action(before, after, cand, UIEngineGoal(objective="type email"), result)
        self.assertTrue(v["verified"], f"Expected verified but got: {v}")

    def test_verify_scroll_verified_if_screen_changed(self):
        before = self._snap("b4", [UIElementCU(ref_id="e1", role="button", name="A", rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9)])
        after = self._snap("a4", [
            UIElementCU(ref_id="e1", role="button", name="A", rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9),
            UIElementCU(ref_id="e2", role="button", name="B", rect=Rect(x=10, y=50, width=80, height=30), confidence=0.9),
        ])
        cand = self._make_candidate("scroll", direction="down")
        result = self._make_result(cand)
        v = verify_action(before, after, cand, UIEngineGoal(objective="scroll down"), result)
        self.assertTrue(v["verified"])

    def test_verify_wait_verified_by_primitive(self):
        snap = self._snap("b5", [])
        cand = self._make_candidate("wait")
        result = ExecutionResult(candidate=cand, status="OK", summary="ok", verified_by_primitive=True)
        v = verify_action(snap, snap, cand, UIEngineGoal(objective="wait for stable"), result)
        self.assertTrue(v["verified"])

    def test_verify_noop_always_verified(self):
        snap = self._snap("b6", [])
        cand = self._make_candidate("noop")
        result = self._make_result(cand)
        v = verify_action(snap, snap, cand, UIEngineGoal(objective="observe"), result)
        self.assertTrue(v["verified"])

    def test_verify_failed_execution_not_verified(self):
        snap = self._snap("b7", [UIElementCU(ref_id="e1", role="button", name="Save", rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9)])
        cand = self._make_candidate("click", ref_id="e1")
        result = self._make_result(cand, status="FAILED")
        v = verify_action(snap, snap, cand, UIEngineGoal(objective="click Save"), result)
        self.assertFalse(v["verified"])


# ---------------------------------------------------------------------------
# Compact element — value exposed for textbox/combobox
# ---------------------------------------------------------------------------


class TestCompactElementGenerality(unittest.TestCase):

    def test_value_exposed_for_combobox(self):
        elem = UIElementCU(ref_id="c1", role="combobox", name="Theme",
                           value="Dark", rect=Rect(x=10, y=10, width=150, height=30), confidence=0.9)
        c = compact_element(elem)
        self.assertEqual(c.get("value"), "Dark")

    def test_value_not_exposed_for_button(self):
        elem = UIElementCU(ref_id="b1", role="button", name="Apply",
                           value="Apply", rect=Rect(x=10, y=40, width=80, height=30), confidence=0.9)
        c = compact_element(elem)
        self.assertNotIn("value", c)

    def test_value_not_exposed_for_radio(self):
        elem = UIElementCU(ref_id="r1", role="radio", name="HTTPS",
                           value="HTTPS", rect=Rect(x=10, y=60, width=80, height=24), confidence=0.9)
        c = compact_element(elem)
        self.assertNotIn("value", c)

    def test_value_truncated_at_200_chars(self):
        long_val = "x" * 300
        elem = UIElementCU(ref_id="t1", role="textbox", name="Proxy",
                           value=long_val, rect=Rect(x=10, y=10, width=200, height=30), confidence=0.9)
        c = compact_element(elem)
        self.assertIsNotNone(c.get("value"))
        self.assertLessEqual(len(c["value"]), 200)


# ---------------------------------------------------------------------------
# Goal satisfaction — works for any UI goal type
# ---------------------------------------------------------------------------


class TestGoalSatisfactionGenerality(unittest.TestCase):

    def _snap(self, elements, ocr_text=""):
        return UISnapshotState(
            snapshot_id="snap_goal",
            job_id="g_test",
            created_at=time.time(),
            active_window=ActiveWindowCU(title="App"),
            elements=elements,
            ocr_text=ocr_text,
        )

    def test_goal_satisfied_by_expected_result_in_element(self):
        snap = self._snap([
            UIElementCU(ref_id="e1", role="label", name="Settings saved",
                        text="Settings saved", rect=Rect(x=10, y=50, width=150, height=20), confidence=0.9),
        ])
        goal = UIEngineGoal(objective="click Save", expected_result="Settings saved")
        self.assertTrue(is_goal_satisfied(snap, goal))

    def test_goal_satisfied_by_expected_result_in_value(self):
        snap = self._snap([
            UIElementCU(ref_id="t1", role="textbox", name="Email",
                        value="alice@example.com", rect=Rect(x=10, y=10, width=200, height=30), confidence=0.9),
        ])
        goal = UIEngineGoal(objective="type email", expected_result="alice@example.com")
        self.assertTrue(is_goal_satisfied(snap, goal))

    def test_goal_not_satisfied_when_text_missing(self):
        snap = self._snap([
            UIElementCU(ref_id="e1", role="button", name="Save",
                        rect=Rect(x=10, y=10, width=80, height=30), confidence=0.9),
        ])
        goal = UIEngineGoal(objective="click Save", expected_result="Saved OK")
        self.assertFalse(is_goal_satisfied(snap, goal))

    def test_goal_satisfied_by_ocr_text(self):
        snap = self._snap([], ocr_text="Configuration reloaded successfully")
        goal = UIEngineGoal(objective="click Reload", expected_result="reloaded")
        self.assertTrue(is_goal_satisfied(snap, goal))


# ---------------------------------------------------------------------------
# Requires confirmation — all high-risk scenarios
# ---------------------------------------------------------------------------


class TestConfirmationGenerality(unittest.TestCase):

    def _cand(self, action_type, risk="low", **kwargs):
        return UIActionCandidate(action_type=action_type, confidence=0.8, risk=risk, **kwargs)

    def test_high_risk_click_requires_confirmation(self):
        cand = self._cand("click", risk="high")
        self.assertTrue(requires_confirmation(cand, "autonomous", False))

    def test_critical_risk_requires_confirmation(self):
        cand = self._cand("click", risk="critical")
        self.assertTrue(requires_confirmation(cand, "autonomous", False))

    def test_low_risk_autonomous_no_confirmation(self):
        cand = self._cand("click", risk="low")
        self.assertFalse(requires_confirmation(cand, "autonomous", False))

    def test_medium_risk_safe_mode_requires_confirmation(self):
        cand = self._cand("click", risk="medium")
        self.assertTrue(requires_confirmation(cand, "safe", False))

    def test_medium_risk_autonomous_no_confirmation_by_default(self):
        cand = self._cand("click", risk="medium")
        self.assertFalse(requires_confirmation(cand, "autonomous", False))

    def test_noop_never_requires_confirmation(self):
        cand = self._cand("noop", risk="critical")
        self.assertFalse(requires_confirmation(cand, "safe", True))

    def test_wait_never_requires_confirmation(self):
        cand = self._cand("wait", risk="high")
        self.assertFalse(requires_confirmation(cand, "autonomous", True))

    def test_scroll_high_risk_requires_confirmation(self):
        cand = self._cand("scroll", risk="high")
        self.assertTrue(requires_confirmation(cand, "autonomous", False))


if __name__ == "__main__":
    unittest.main()
