"""
Tests for ui_verify — post-action verification modes.
Run with: python -m pytest tests/test_ui_verify.py -v
"""
import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest
from ui_computer_use.models import (
    UIElementCU, UISnapshotState, OCRBlockEx, Rect,
    ActiveWindowCU,
)
from ui_computer_use.snapshot_store import SNAPSHOT_STORE, new_snapshot_id
from ui_computer_use.verification import (
    snapshot_signature,
    verify_screen_changed,
    verify_focus_changed,
    verify_text_present,
    verify_text_absent,
    verify_after_click,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def clear_store():
    SNAPSHOT_STORE.clear()
    yield
    SNAPSHOT_STORE.clear()


def _make_snap(elements=None, ocr_text=None, window_title="My App") -> UISnapshotState:
    ocr_blocks = []
    if ocr_text:
        ocr_blocks = [
            OCRBlockEx(text=ocr_text, conf=0.9, source="tesseract",
                       rect=Rect(x=0, y=0, width=200, height=20)),
        ]
    return UISnapshotState(
        snapshot_id=new_snapshot_id(),
        job_id="j1",
        created_at=time.time(),
        elements=elements or [],
        ocr_blocks=ocr_blocks,
        active_window=ActiveWindowCU(title=window_title),
    )


# ---------------------------------------------------------------------------
# Snapshot signature
# ---------------------------------------------------------------------------

class TestSnapshotSignature:
    def test_empty_snapshots_same_sig(self):
        s1 = _make_snap()
        s2 = _make_snap()
        assert snapshot_signature(s1) == snapshot_signature(s2)

    def test_different_elements_different_sig(self):
        e1 = UIElementCU(ref_id="e1", role="button", name="OK")
        e2 = UIElementCU(ref_id="e2", role="button", name="Cancel")
        s1 = _make_snap([e1])
        s2 = _make_snap([e2])
        assert snapshot_signature(s1) != snapshot_signature(s2)

    def test_same_elements_same_sig(self):
        e = UIElementCU(ref_id="e1", role="button", name="OK",
                        rect=Rect(x=0, y=0, width=80, height=30))
        s1 = _make_snap([e])
        s2 = _make_snap([e.model_copy()])
        assert snapshot_signature(s1) == snapshot_signature(s2)


# ---------------------------------------------------------------------------
# Screen / focus changed
# ---------------------------------------------------------------------------

class TestScreenFocusChanged:
    def test_screen_changed_different_elements(self):
        e1 = UIElementCU(ref_id="e1", role="button", name="Loading")
        e2 = UIElementCU(ref_id="e1", role="button", name="Done")
        before = _make_snap([e1])
        after = _make_snap([e2])
        assert verify_screen_changed(before, after) is True

    def test_screen_unchanged(self):
        e = UIElementCU(ref_id="e1", role="button", name="OK",
                        rect=Rect(x=0, y=0, width=80, height=30))
        before = _make_snap([e])
        after = _make_snap([e.model_copy()])
        assert verify_screen_changed(before, after) is False

    def test_focus_changed(self):
        e1 = UIElementCU(ref_id="e1", role="textbox", name="Name", focused=True)
        e2 = UIElementCU(ref_id="e2", role="textbox", name="Email", focused=True)
        before = _make_snap([e1])
        after = _make_snap([e2])
        assert verify_focus_changed(before, after) is True

    def test_focus_unchanged(self):
        e = UIElementCU(ref_id="e1", role="textbox", name="Name", focused=True)
        before = _make_snap([e])
        after = _make_snap([e.model_copy()])
        assert verify_focus_changed(before, after) is False


# ---------------------------------------------------------------------------
# Text presence
# ---------------------------------------------------------------------------

class TestTextPresence:
    def test_text_present_in_elements(self):
        e = UIElementCU(
            ref_id="e1", role="label", name="Welcome to App",
            text="Welcome to App", confidence=0.9, source=["uia"],
        )
        snap = _make_snap([e])
        matches = verify_text_present(snap, "Welcome", confidence_threshold=0.5)
        assert len(matches) > 0

    def test_text_present_in_ocr_blocks(self):
        snap = _make_snap(ocr_text="Login successful")
        matches = verify_text_present(snap, "successful", confidence_threshold=0.5)
        assert len(matches) > 0

    def test_text_absent(self):
        snap = _make_snap(ocr_text="Home Page")
        assert verify_text_absent(snap, "Error", confidence_threshold=0.5) is True

    def test_text_absent_when_present(self):
        snap = _make_snap(ocr_text="Error occurred")
        assert verify_text_absent(snap, "Error", confidence_threshold=0.5) is False

    def test_case_insensitive_text_search(self):
        e = UIElementCU(ref_id="e1", role="label", name="SUCCESS", confidence=0.9)
        snap = _make_snap([e])
        matches = verify_text_present(snap, "success", confidence_threshold=0.5)
        assert len(matches) > 0


# ---------------------------------------------------------------------------
# Post-click verification
# ---------------------------------------------------------------------------

class TestVerifyAfterClick:
    def test_auto_mode_screen_changed(self):
        e_before = UIElementCU(ref_id="e1", role="button", name="Old State")
        e_after = UIElementCU(ref_id="e1", role="button", name="New State")
        before = _make_snap([e_before])
        after = _make_snap([e_after])
        clicked = UIElementCU(ref_id="e1", role="button", name="Button")

        result = verify_after_click(before, after, clicked, verify_mode="auto")
        assert result["passed"] is True
        assert result["screen_changed"] is True

    def test_auto_mode_no_change(self):
        e = UIElementCU(ref_id="e1", role="button", name="Same",
                        rect=Rect(x=0, y=0, width=80, height=30))
        before = _make_snap([e])
        after = _make_snap([e.model_copy()])
        clicked = e.model_copy()

        result = verify_after_click(before, after, clicked, verify_mode="auto")
        assert result["passed"] is False

    def test_none_mode_always_passes(self):
        e = UIElementCU(ref_id="e1", role="button")
        snap = _make_snap([e])
        result = verify_after_click(snap, snap, e, verify_mode="none")
        assert result["passed"] is True
        assert "skipped" in result["details"].lower()

    def test_screen_changed_mode(self):
        e1 = UIElementCU(ref_id="e1", role="button", name="A")
        e2 = UIElementCU(ref_id="e1", role="button", name="B")
        before = _make_snap([e1])
        after = _make_snap([e2])
        clicked = e1.model_copy()

        result = verify_after_click(before, after, clicked, verify_mode="screen_changed")
        assert result["passed"] is True
