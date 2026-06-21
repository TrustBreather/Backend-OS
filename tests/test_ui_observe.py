"""
Tests for ui_observe endpoint — mocked screenshot + OCR + UIA.
Run with: python -m pytest tests/test_ui_observe.py -v
"""
import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest
from unittest.mock import patch, MagicMock
from ui_computer_use.models import UIObserveRequest, UIElementCU, OCRBlockEx, Rect, ActiveWindowCU
from ui_computer_use.snapshot_store import SnapshotStore, SNAPSHOT_STORE


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

FAKE_IMG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100  # fake PNG bytes


@pytest.fixture(autouse=True)
def clear_store():
    """Clear global snapshot store before each test."""
    SNAPSHOT_STORE.clear()
    yield
    SNAPSHOT_STORE.clear()


def _make_observe_req(**kwargs) -> UIObserveRequest:
    defaults = dict(
        job_id="test_job",
        mode="desktop",
        include_ocr=True,
        include_ui_tree=True,
        interactive_only=False,
        summarize=True,
    )
    defaults.update(kwargs)
    return UIObserveRequest(**defaults)


# ---------------------------------------------------------------------------
# Tests with mocked screenshot + OCR + UIA
# ---------------------------------------------------------------------------

class TestBuildObservation:
    """Unit-test perception pipeline with mocked subsystems."""

    def _mock_screenshot(self, *args, **kwargs):
        return FAKE_IMG, (0, 0), {"title": "Test Window", "pid": 999}

    def _mock_ocr_blocks(self, *args, **kwargs):
        return [
            {"text": "OK", "conf": 90, "rect": [100, 200, 60, 30]},
            {"text": "Cancel", "conf": 85, "rect": [200, 200, 80, 30]},
        ]

    def _mock_uia_elements(self, *args, **kwargs):
        from api.models import UIElement as LegacyUIElement
        ok_btn = MagicMock()
        ok_btn.type = "Button"
        ok_btn.text = "OK"
        ok_btn.rect = [100, 200, 60, 30]
        ok_btn.control_id = "btn_ok"
        ok_btn.enabled = True
        return [ok_btn]

    def _mock_active_window(self):
        return ActiveWindowCU(
            title="Test Window", process_name="test.exe", pid=999,
            rect=Rect(x=0, y=0, width=1920, height=1080),
        )

    @patch("ui_automation.screenshot.capture_screenshot")
    @patch("ui_automation.ocr._ocr_image_blocks")
    @patch("ui_automation.uia._get_ui_tree_windows")
    @patch("ui_computer_use.window_adapter.get_active_window")
    def test_observe_returns_snapshot(self, mock_win, mock_uia, mock_ocr, mock_ss):
        mock_ss.return_value = (FAKE_IMG, (0, 0), None)
        mock_ocr.return_value = self._mock_ocr_blocks()
        mock_uia.return_value = []
        mock_win.return_value = self._mock_active_window()

        from ui_computer_use.perception import build_observation

        req = _make_observe_req(include_ui_tree=False, interactive_only=False)
        snap = build_observation(req)

        assert snap.snapshot_id.startswith("snap_")
        assert snap.job_id == "test_job"
        assert len(snap.ocr_blocks) >= 2
        assert snap.active_window is not None

    @patch("ui_automation.screenshot.capture_screenshot")
    @patch("ui_automation.ocr._ocr_image_blocks")
    @patch("ui_automation.uia._get_ui_tree_windows")
    @patch("ui_computer_use.window_adapter.get_active_window")
    def test_observe_snapshot_stored(self, mock_win, mock_uia, mock_ocr, mock_ss):
        mock_ss.return_value = (FAKE_IMG, (0, 0), None)
        mock_ocr.return_value = self._mock_ocr_blocks()
        mock_uia.return_value = []
        mock_win.return_value = self._mock_active_window()

        from ui_computer_use.perception import build_observation

        req = _make_observe_req(include_ui_tree=False, interactive_only=False)
        snap = build_observation(req)
        SNAPSHOT_STORE.put(snap)

        retrieved = SNAPSHOT_STORE.get(snap.snapshot_id)
        assert retrieved is not None
        assert retrieved.snapshot_id == snap.snapshot_id

    @patch("ui_automation.screenshot.capture_screenshot")
    @patch("ui_automation.ocr._ocr_image_blocks")
    @patch("ui_automation.uia._get_ui_tree_windows")
    @patch("ui_computer_use.window_adapter.get_active_window")
    def test_observe_ref_ids_assigned(self, mock_win, mock_uia, mock_ocr, mock_ss):
        mock_ss.return_value = (FAKE_IMG, (0, 0), None)
        mock_ocr.return_value = self._mock_ocr_blocks()
        mock_uia.return_value = []
        mock_win.return_value = self._mock_active_window()

        from ui_computer_use.perception import build_observation

        req = _make_observe_req(include_ui_tree=False, interactive_only=False)
        snap = build_observation(req)

        for e in snap.elements:
            assert e.ref_id.startswith("e")
            assert e.ref_id[1:].isdigit()

    @patch("ui_automation.screenshot.capture_screenshot")
    @patch("ui_computer_use.window_adapter.get_active_window")
    def test_observe_empty_screen_returns_snapshot(self, mock_win, mock_ss):
        """Empty screen (no OCR, no UIA) still returns a valid snapshot."""
        mock_ss.return_value = (FAKE_IMG, (0, 0), None)
        mock_win.return_value = None

        from ui_computer_use.perception import build_observation

        req = _make_observe_req(include_ui_tree=False, include_ocr=False, interactive_only=False)
        snap = build_observation(req)
        assert snap is not None
        assert snap.elements == []

    def test_observe_request_mode_mapping(self):
        """active_window mode should work without error in request init."""
        req = UIObserveRequest(job_id="j", mode="active_window")
        assert req.mode == "active_window"


# ---------------------------------------------------------------------------
# Screen summary
# ---------------------------------------------------------------------------

class TestScreenSummary:
    def test_summary_with_elements(self):
        from ui_computer_use.perception import build_screen_summary

        window = ActiveWindowCU(title="My App", process_name="myapp.exe")
        elements = [
            UIElementCU(ref_id="e1", role="button", name="OK"),
            UIElementCU(ref_id="e2", role="button", name="Cancel"),
            UIElementCU(ref_id="e3", role="textbox", name="Name"),
        ]
        summary = build_screen_summary(window, elements)
        assert "My App" in summary
        assert "OK" in summary
        assert "Cancel" in summary

    def test_summary_empty(self):
        from ui_computer_use.perception import build_screen_summary

        summary = build_screen_summary(None, [])
        assert "unknown window" in summary.lower() or "unknown" in summary
