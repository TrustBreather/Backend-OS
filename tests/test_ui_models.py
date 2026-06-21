"""
Tests for UI Computer Use — Model correctness.
Run with: python -m pytest tests/test_ui_models.py -v
"""
import sys
import os

# Allow running from repo root
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest
from ui_computer_use.models import (
    Rect,
    UIElementCU,
    UISnapshotState,
    UIObserveRequest,
    UIClickElementRequest,
    UITypeTextRequest,
    UIWaitConditionRequest,
    UIVerifyRequest,
)
from ui_computer_use.confidence import compute_element_confidence, compute_ocr_element_confidence
from ui_computer_use.snapshot_store import SnapshotStore, new_snapshot_id
from ui_computer_use.element_model import iou


# ---------------------------------------------------------------------------
# Rect
# ---------------------------------------------------------------------------

class TestRect:
    def test_center(self):
        r = Rect(x=100, y=200, width=80, height=40)
        assert r.center == (140, 220)

    def test_center_odd_dimensions(self):
        r = Rect(x=0, y=0, width=101, height=51)
        assert r.center == (50, 25)

    def test_as_list(self):
        r = Rect(x=10, y=20, width=30, height=40)
        assert r.as_list == [10, 20, 30, 40]

    def test_from_list(self):
        r = Rect.from_list([10, 20, 30, 40])
        assert r.x == 10 and r.y == 20 and r.width == 30 and r.height == 40

    def test_contains_point(self):
        r = Rect(x=0, y=0, width=100, height=100)
        assert r.contains_point(50, 50)
        assert r.contains_point(0, 0)
        assert r.contains_point(100, 100)
        assert not r.contains_point(101, 50)

    def test_overlaps(self):
        r1 = Rect(x=0, y=0, width=100, height=100)
        r2 = Rect(x=50, y=50, width=100, height=100)
        r3 = Rect(x=200, y=200, width=50, height=50)
        assert r1.overlaps(r2)
        assert not r1.overlaps(r3)


# ---------------------------------------------------------------------------
# UIElementCU
# ---------------------------------------------------------------------------

class TestUIElementCU:
    def test_get_center_from_rect(self):
        e = UIElementCU(
            ref_id="e1",
            role="button",
            name="OK",
            rect=Rect(x=100, y=200, width=80, height=40),
            source=["uia"],
        )
        cx, cy = e.get_center()
        assert cx == 140
        assert cy == 220

    def test_get_center_from_center_list(self):
        e = UIElementCU(ref_id="e2", role="label", center=[300, 400])
        assert e.get_center() == (300, 400)

    def test_display_label(self):
        e = UIElementCU(ref_id="e3", role="button", name="Submit")
        assert e.display_label() == "Submit"

    def test_display_label_fallback(self):
        e = UIElementCU(ref_id="e4", role="button")
        assert e.display_label() == "e4"

    def test_confidence_range(self):
        # Pydantic v2 enforces le=1.0 — values above should raise ValidationError
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            UIElementCU(ref_id="e5", role="button", confidence=1.5)
        # Valid range should work fine
        e = UIElementCU(ref_id="e5", role="button", confidence=0.95)
        assert e.confidence == 0.95



# ---------------------------------------------------------------------------
# IoU
# ---------------------------------------------------------------------------

class TestIoU:
    def test_identical_rects(self):
        r = Rect(x=0, y=0, width=100, height=100)
        assert iou(r, r) == pytest.approx(1.0)

    def test_no_overlap(self):
        r1 = Rect(x=0, y=0, width=50, height=50)
        r2 = Rect(x=100, y=100, width=50, height=50)
        assert iou(r1, r2) == pytest.approx(0.0)

    def test_partial_overlap(self):
        r1 = Rect(x=0, y=0, width=100, height=100)
        r2 = Rect(x=50, y=0, width=100, height=100)
        # intersection = 50x100 = 5000, union = 100x100 + 100x100 - 5000 = 15000
        assert iou(r1, r2) == pytest.approx(5000 / 15000, rel=1e-3)


# ---------------------------------------------------------------------------
# Confidence scoring
# ---------------------------------------------------------------------------

class TestConfidenceScoring:
    def test_uia_element_with_rect_and_name(self):
        e = UIElementCU(
            ref_id="e1",
            role="button",
            name="OK",
            rect=Rect(x=0, y=0, width=80, height=30),
            enabled=True,
            visible=True,
            source=["uia"],
        )
        conf = compute_element_confidence(e)
        # 0.55 (uia) + 0.10 (rect) + 0.10 (name) + 0.05 (enabled) = 0.80
        assert conf == pytest.approx(0.80, abs=0.01)

    def test_ocr_only_element(self):
        e = UIElementCU(
            ref_id="e2",
            role="label",
            text="Hello",
            source=["ocr"],
        )
        conf = compute_element_confidence(e)
        # 0.20 (ocr) + 0.10 (text) - 0.20 (no rect) = 0.10
        assert conf == pytest.approx(0.10, abs=0.01)

    def test_invisible_penalty(self):
        e = UIElementCU(
            ref_id="e3",
            role="button",
            source=["uia"],
            visible=False,
        )
        conf = compute_element_confidence(e)
        # 0.55 - 0.30 - 0.20 (no rect) = 0.05
        assert conf == pytest.approx(0.05, abs=0.01)

    def test_ocr_confidence_formula(self):
        conf = compute_ocr_element_confidence(1.0)
        assert conf == pytest.approx(min(0.75, 0.35 + 0.40), abs=0.01)

        conf2 = compute_ocr_element_confidence(0.0)
        assert conf2 == pytest.approx(0.35, abs=0.01)


# ---------------------------------------------------------------------------
# SnapshotStore
# ---------------------------------------------------------------------------

class TestSnapshotStore:
    def _make_snap(self, job_id: str = "j1") -> UISnapshotState:
        import time
        return UISnapshotState(
            snapshot_id=new_snapshot_id(),
            job_id=job_id,
            created_at=time.time(),
        )

    def test_put_and_get(self):
        store = SnapshotStore(max_items=10, ttl_sec=60)
        snap = self._make_snap()
        store.put(snap)
        retrieved = store.get(snap.snapshot_id)
        assert retrieved is not None
        assert retrieved.snapshot_id == snap.snapshot_id

    def test_missing_returns_none(self):
        store = SnapshotStore()
        assert store.get("nonexistent_id") is None

    def test_max_items_eviction(self):
        store = SnapshotStore(max_items=3, ttl_sec=60)
        snaps = [self._make_snap() for _ in range(5)]
        for s in snaps:
            store.put(s)
        assert store.size() == 3
        # Oldest should be evicted
        assert store.get(snaps[0].snapshot_id) is None
        assert store.get(snaps[4].snapshot_id) is not None

    def test_ttl_eviction(self):
        import time
        store = SnapshotStore(max_items=10, ttl_sec=1)
        snap = self._make_snap()
        snap.created_at = time.time() - 5  # already expired
        store.put(snap)
        store._gc_locked()
        assert store.get(snap.snapshot_id) is None

    def test_clear(self):
        store = SnapshotStore()
        for _ in range(3):
            store.put(self._make_snap())
        store.clear()
        assert store.size() == 0


# ---------------------------------------------------------------------------
# Snapshot signature (change detection)
# ---------------------------------------------------------------------------

class TestSnapshotSignature:
    def _snap_with_elements(self, elements: list) -> UISnapshotState:
        import time
        return UISnapshotState(
            snapshot_id=new_snapshot_id(),
            job_id="j1",
            created_at=time.time(),
            elements=elements,
        )

    def test_same_elements_same_signature(self):
        e1 = UIElementCU(
            ref_id="e1", role="button", name="OK",
            rect=Rect(x=0, y=0, width=80, height=30),
        )
        s1 = self._snap_with_elements([e1])
        s2 = self._snap_with_elements([e1.model_copy()])
        assert s1.signature() == s2.signature()

    def test_different_elements_different_signature(self):
        e1 = UIElementCU(ref_id="e1", role="button", name="OK")
        e2 = UIElementCU(ref_id="e2", role="button", name="Cancel")
        s1 = self._snap_with_elements([e1])
        s2 = self._snap_with_elements([e2])
        assert s1.signature() != s2.signature()


# ---------------------------------------------------------------------------
# Request model defaults
# ---------------------------------------------------------------------------

class TestRequestModels:
    def test_observe_request_defaults(self):
        req = UIObserveRequest(job_id="test")
        assert req.mode == "active_window"
        assert req.include_ocr is True
        assert req.include_ui_tree is True
        assert req.max_elements == 120

    def test_click_request_defaults(self):
        req = UIClickElementRequest(job_id="j", snapshot_id="s1", ref_id="e1")
        assert req.button == "left"
        assert req.click_type == "single"
        assert req.dry_run is False
        assert req.verify is True

    def test_type_request_defaults(self):
        req = UITypeTextRequest(job_id="j", text="hello")
        assert req.strategy == "clipboard_paste"
        assert req.is_sensitive is False

    def test_wait_condition_defaults(self):
        req = UIWaitConditionRequest(job_id="j", condition="text_appears")
        assert req.timeout_ms == 10000
        assert req.backoff is True
