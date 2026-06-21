"""
Tests for ui_wait_condition — polling loop logic, condition evaluators.
Run with: python -m pytest tests/test_ui_wait_condition.py -v
"""
import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest
from unittest.mock import patch, MagicMock
from ui_computer_use.models import (
    UIElementCU, UISnapshotState, OCRBlockEx, Rect,
    UIWaitConditionRequest, ActiveWindowCU,
)
from ui_computer_use.snapshot_store import SNAPSHOT_STORE, new_snapshot_id
from ui_computer_use.wait_conditions import _evaluate_condition


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def clear_store():
    SNAPSHOT_STORE.clear()
    yield
    SNAPSHOT_STORE.clear()


def _make_snap_with_text(text: str, window_title: str = "My App") -> UISnapshotState:
    return UISnapshotState(
        snapshot_id=new_snapshot_id(),
        job_id="j1",
        created_at=time.time(),
        ocr_blocks=[
            OCRBlockEx(text=text, conf=0.9, source="tesseract",
                       rect=Rect(x=0, y=0, width=100, height=20)),
        ],
        elements=[
            UIElementCU(ref_id="e1", role="label", text=text, name=text,
                        confidence=0.9, source=["ocr"]),
        ],
        active_window=ActiveWindowCU(title=window_title),
    )


def _make_req(**kwargs) -> UIWaitConditionRequest:
    defaults = dict(job_id="j1", condition="text_appears", timeout_ms=1000, poll_interval_ms=100)
    defaults.update(kwargs)
    return UIWaitConditionRequest(**defaults)


# ---------------------------------------------------------------------------
# Condition evaluators
# ---------------------------------------------------------------------------

class TestEvaluateCondition:
    def test_text_appears_found(self):
        snap = _make_snap_with_text("Success")
        req = _make_req(condition="text_appears", text="Success")
        matched, matches = _evaluate_condition(req, snap, None)
        assert matched is True
        assert len(matches) > 0

    def test_text_appears_not_found(self):
        snap = _make_snap_with_text("Loading...")
        req = _make_req(condition="text_appears", text="Done")
        matched, matches = _evaluate_condition(req, snap, None)
        assert matched is False

    def test_text_disappears(self):
        snap = _make_snap_with_text("Done")
        req = _make_req(condition="text_disappears", text="Loading")
        # "Loading" is not in snap, so it's disappeared
        matched, _ = _evaluate_condition(req, snap, None)
        assert matched is True

    def test_text_disappears_still_present(self):
        snap = _make_snap_with_text("Loading...")
        req = _make_req(condition="text_disappears", text="Loading")
        matched, _ = _evaluate_condition(req, snap, None)
        assert matched is False

    def test_element_appears(self):
        snap = _make_snap_with_text("OK")
        req = _make_req(condition="element_appears", text="OK")
        matched, matches = _evaluate_condition(req, snap, None)
        assert matched is True

    def test_element_disappears(self):
        snap = _make_snap_with_text("OK")
        req = _make_req(condition="element_disappears", text="Cancel")
        # Cancel not present → disappeared
        matched, _ = _evaluate_condition(req, snap, None)
        assert matched is True

    def test_window_active_matches(self):
        snap = _make_snap_with_text("content", window_title="Notepad — Untitled")
        req = _make_req(condition="window_active", window_title="Notepad")
        matched, _ = _evaluate_condition(req, snap, None)
        assert matched is True

    def test_window_active_no_match(self):
        snap = _make_snap_with_text("content", window_title="Chrome")
        req = _make_req(condition="window_active", window_title="Notepad")
        matched, _ = _evaluate_condition(req, snap, None)
        assert matched is False

    def test_screen_changed_with_diff_snap(self):
        import time
        snap1 = _make_snap_with_text("state A")
        snap2 = _make_snap_with_text("state B")
        req = _make_req(condition="screen_changed")
        matched, _ = _evaluate_condition(req, snap2, snap1)
        assert matched is True

    def test_ui_stable(self):
        snap1 = _make_snap_with_text("stable state")
        # Same text → same signature
        snap2 = _make_snap_with_text("stable state")
        req = _make_req(condition="ui_stable")
        matched, _ = _evaluate_condition(req, snap2, snap1)
        assert matched is True

    def test_invalid_condition_raises(self):
        from ui_computer_use.errors import UIError
        snap = _make_snap_with_text("X")
        req = UIWaitConditionRequest(
            job_id="j1",
            condition="text_appears",  # valid default
            timeout_ms=1000,
        )
        # Force invalid condition
        req.condition = "nonexistent_condition"  # type: ignore
        with pytest.raises(UIError) as exc_info:
            _evaluate_condition(req, snap, None)
        assert exc_info.value.code == "INVALID_INPUT"

    def test_text_appears_requires_text_field(self):
        from ui_computer_use.errors import UIError
        snap = _make_snap_with_text("X")
        req = _make_req(condition="text_appears", text=None)
        with pytest.raises(UIError) as exc_info:
            _evaluate_condition(req, snap, None)
        assert exc_info.value.code == "INVALID_INPUT"


# ---------------------------------------------------------------------------
# Wait loop integration (fast-path: condition already met)
# ---------------------------------------------------------------------------

class TestWaitConditionLoop:
    @patch("ui_computer_use.wait_conditions.build_light_observation")
    def test_condition_met_immediately(self, mock_obs):
        snap = _make_snap_with_text("Done")
        mock_obs.return_value = snap

        from ui_computer_use.wait_conditions import wait_condition
        req = _make_req(condition="text_appears", text="Done", timeout_ms=2000)
        resp = wait_condition(req)

        assert resp.status == "OK"
        assert resp.matched is True
        assert resp.attempts >= 1

    @patch("ui_computer_use.wait_conditions.build_light_observation")
    def test_timeout_when_never_met(self, mock_obs):
        snap = _make_snap_with_text("Loading")
        mock_obs.return_value = snap

        from ui_computer_use.wait_conditions import wait_condition
        req = _make_req(condition="text_appears", text="Done", timeout_ms=300, poll_interval_ms=100)
        resp = wait_condition(req)

        assert resp.status == "TIMEOUT"
        assert resp.matched is False
        assert resp.error_code == "ACTION_TIMEOUT"
