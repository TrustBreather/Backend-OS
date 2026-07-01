from __future__ import annotations

import unittest
from unittest.mock import patch

try:
    from PIL import Image
except ImportError:  # pragma: no cover - optional runtime dependency.
    Image = None

from ui_computer_use.errors import UIError
from ui_computer_use_contract.ui_models import UIObserveRequest
from ui_computer_use.public import build_observation
from ui_automation.screenshot import capture_screenshot


@unittest.skipIf(Image is None, "Pillow is required for screenshot encoding tests")
class TestScreenshotContract(unittest.TestCase):
    def test_window_capture_falls_back_to_desktop_when_window_bbox_is_invalid(self):
        desktop = Image.new("RGB", (80, 60), "white")

        with (
            patch(
                "ui_automation.screenshot._get_active_window_info",
                return_value={"rect": [500, 500, 20, 20], "title": "Offscreen"},
            ),
            patch("PIL.ImageGrab.grab", return_value=desktop),
        ):
            img_data, origin, active_window = capture_screenshot(mode="window")

        self.assertIsInstance(img_data, bytes)
        self.assertGreater(len(img_data or b""), 0)
        self.assertEqual(origin, (0, 0))
        self.assertEqual(active_window["title"], "Offscreen")

    def test_build_observation_rejects_invalid_region_before_capture(self):
        req = UIObserveRequest(
            job_id="screenshot-invalid-region",
            mode="region",
            x=0,
            y=0,
            width=0,
            height=20,
        )

        with self.assertRaises(UIError) as raised:
            build_observation(req)

        self.assertEqual(raised.exception.code, "INVALID_INPUT")
        self.assertEqual(raised.exception.suggested_next, "change_command")

    def test_build_observation_uses_stable_error_for_unavailable_screenshot(self):
        req = UIObserveRequest(
            job_id="screenshot-unavailable",
            mode="desktop",
            include_ocr=False,
            include_ui_tree=False,
            include_geometry=False,
            include_screenshot_artifact=False,
            summarize=False,
        )

        with patch("ui_automation.screenshot.capture_screenshot", return_value=(None, (0, 0), None)):
            with self.assertRaises(UIError) as raised:
                build_observation(req)

        self.assertEqual(raised.exception.code, "SCREENSHOT_UNAVAILABLE")
        self.assertEqual(
            raised.exception.suggested_next,
            "retry_with_mode_desktop_or_check_display_session",
        )

    def test_ui_observe_preserves_screenshot_error_contract(self):
        from api.routers import ui as ui_router

        req = UIObserveRequest(job_id="screenshot-router", mode="desktop")
        err = UIError("SCREENSHOT_UNAVAILABLE", "Screenshot capture returned no image data.")

        with (
            patch.object(ui_router, "build_observation", side_effect=err),
            patch.object(ui_router, "append_ui_error_event") as append_error,
            patch.object(ui_router.ReplayLogger, "log_step"),
        ):
            resp = ui_router.ui_observe(req)

        self.assertEqual(resp.status, "FAILED")
        self.assertEqual(resp.error_code, "SCREENSHOT_UNAVAILABLE")
        self.assertEqual(
            resp.suggested_next,
            "retry_with_mode_desktop_or_check_display_session",
        )
        append_error.assert_called_once()


if __name__ == "__main__":
    unittest.main()
