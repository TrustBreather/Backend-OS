"""
UI Computer Use Runtime — Wait conditions.

Implements polling loop for ui.wait_condition with backoff and
multiple condition evaluators.
"""
from __future__ import annotations

import logging
import time
from typing import List, Tuple

from .errors import UIError
from .models import (
    UIElementCU,
    UISnapshotState,
    UIWaitConditionRequest,
    UIWaitConditionResponse,
)
from .perception import build_light_observation
from .physics import FractionalStabilityMonitor, compute_topology_profile
from .snapshot_store import SNAPSHOT_STORE
from .verification import verify_text_absent, verify_text_present

logger = logging.getLogger(__name__)

TEXT_CONDITIONS = {"text_appears", "text_disappears"}
ELEMENT_CONDITIONS = {"element_appears", "element_disappears"}
SCREEN_HASH_CONDITIONS = {"ui_stable", "screen_changed"}
WINDOW_ONLY_CONDITIONS = {"window_active", "window_closed"}
FOCUS_CONDITIONS = {"focus_changed"}


# ---------------------------------------------------------------------------
# Condition evaluators
# ---------------------------------------------------------------------------


def _evaluate_condition(
    req: UIWaitConditionRequest,
    snap: UISnapshotState,
    prev_snap: UISnapshotState | None,
) -> Tuple[bool, List[UIElementCU]]:
    """
    Evaluate the wait condition against the current snapshot.

    Returns (matched: bool, matches: list of relevant elements)
    """
    condition = req.condition

    # text_appears
    if condition == "text_appears":
        if not req.text:
            raise UIError("INVALID_INPUT", "text_appears condition requires 'text' field.")
        # Use a lower bound threshold so recently-typed short text is not missed
        threshold = min(req.confidence_threshold, 0.50)
        matches = verify_text_present(snap, req.text, threshold)
        return len(matches) > 0, matches

    # text_disappears
    if condition == "text_disappears":
        if not req.text:
            raise UIError("INVALID_INPUT", "text_disappears condition requires 'text' field.")
        absent = verify_text_absent(snap, req.text, req.confidence_threshold)
        return absent, []

    # element_appears: search by text/name/value in elements
    if condition == "element_appears":
        if req.text:
            matches = [
                e for e in snap.elements
                if req.text.lower() in (e.name or "").lower()
                or req.text.lower() in (e.text or "").lower()
                or req.text.lower() in (e.value or "").lower()
            ]
            return len(matches) > 0, matches
        raise UIError("INVALID_INPUT", "element_appears requires 'text' to match element name/text/value.")

    # element_disappears
    if condition == "element_disappears":
        if req.text:
            matches = [
                e for e in snap.elements
                if req.text.lower() in (e.name or "").lower()
                or req.text.lower() in (e.text or "").lower()
                or req.text.lower() in (e.value or "").lower()
            ]
            return len(matches) == 0, []
        raise UIError("INVALID_INPUT", "element_disappears requires 'text' to match element name/text/value.")

    # window_active
    if condition == "window_active":
        if not req.window_title:
            raise UIError("INVALID_INPUT", "window_active condition requires 'window_title'.")
        matched = (
            snap.active_window is not None
            and snap.active_window.title is not None
            and req.window_title.lower() in snap.active_window.title.lower()
        )
        return matched, []

    # window_closed
    if condition == "window_closed":
        if not req.window_title:
            raise UIError("INVALID_INPUT", "window_closed condition requires 'window_title'.")
        matched = (
            snap.active_window is None
            or snap.active_window.title is None
            or req.window_title.lower() not in snap.active_window.title.lower()
        )
        return matched, []

    # ui_stable: take two quick observations and compare
    if condition == "ui_stable":
        if prev_snap is not None:
            from .verification import verify_screen_changed
            changed = verify_screen_changed(prev_snap, snap)
            return not changed, []
        return False, []  # Need at least two observations

    # screen_changed
    if condition == "screen_changed":
        if prev_snap is not None:
            from .verification import verify_screen_changed
            changed = verify_screen_changed(prev_snap, snap)
            return changed, []
        return False, []

    # focus_changed
    if condition == "focus_changed":
        if prev_snap is not None:
            from .verification import verify_focus_changed
            changed = verify_focus_changed(prev_snap, snap)
            return changed, []
        return False, []

    raise UIError("INVALID_INPUT", f"Unknown condition: '{condition}'.")


# ---------------------------------------------------------------------------
# Main wait loop
# ---------------------------------------------------------------------------


def wait_condition(req: UIWaitConditionRequest) -> UIWaitConditionResponse:
    """
    Poll UI state until condition is met or timeout expires.
    """
    start = time.time()
    attempts = 0
    interval = req.poll_interval_ms / 1000.0
    prev_snap: UISnapshotState | None = None
    physical_monitor = FractionalStabilityMonitor(alpha=0.9, window_size=5, threshold=0.01)
    needs_ocr = req.condition in TEXT_CONDITIONS
    light_only = req.condition in (SCREEN_HASH_CONDITIONS | WINDOW_ONLY_CONDITIONS)
    needs_ui_tree = not light_only or req.condition in FOCUS_CONDITIONS
    needs_geometry = req.condition in (TEXT_CONDITIONS | ELEMENT_CONDITIONS | {"ui_physical_stable"})

    while True:
        attempts += 1

        try:
            snap = build_light_observation(
                job_id=req.job_id,
                mode=req.mode,
                ocr_lang=req.ocr_lang,
                max_elements=100,
                max_ocr_blocks=120 if needs_ocr else 1,
                include_physics=(req.condition == "ui_physical_stable"),
                include_ocr=needs_ocr,
                include_ui_tree=needs_ui_tree,
                include_geometry=needs_geometry,
                ocr_backend=req.ocr_backend,
            )
            SNAPSHOT_STORE.put(snap)

            if req.condition == "ui_physical_stable":
                topology = snap.topology or compute_topology_profile(snap.elements)
                snap.topology = topology
                physical_monitor.push(topology)
                snap.fractional_derivative = physical_monitor.derivative
                snap.stability_confidence = physical_monitor.stability_confidence()
                SNAPSHOT_STORE.put(snap)

                if physical_monitor.is_stable():
                    elapsed_ms = int((time.time() - start) * 1000)
                    return UIWaitConditionResponse(
                        status="OK",
                        job_id=req.job_id,
                        summary=(
                            f"Condition 'ui_physical_stable' matched after {elapsed_ms}ms "
                            f"({attempts} attempts, confidence={snap.stability_confidence:.2f})."
                        ),
                        matched=True,
                        condition=req.condition,
                        elapsed_ms=elapsed_ms,
                        attempts=attempts,
                        snapshot_id=snap.snapshot_id,
                        matches=[],
                        suggested_next="Use returned snapshot_id for the next UI action.",
                    )
                prev_snap = snap
            else:
                matched, matches = _evaluate_condition(req, snap, prev_snap)
                prev_snap = snap
                if matched:
                    elapsed_ms = int((time.time() - start) * 1000)
                    return UIWaitConditionResponse(
                        status="OK",
                        job_id=req.job_id,
                        summary=f"Condition '{req.condition}' matched after {elapsed_ms}ms ({attempts} attempts).",
                        matched=True,
                        condition=req.condition,
                        elapsed_ms=elapsed_ms,
                        attempts=attempts,
                        snapshot_id=snap.snapshot_id,
                        matches=matches,
                        suggested_next="Use ui.observe or ui.click_element with returned snapshot_id.",
                    )

        except UIError as e:
            # INVALID_INPUT is fatal
            if e.code == "INVALID_INPUT":
                raise
            # Other errors → log and continue polling
            logger.debug(f"[wait_conditions] poll error (attempt {attempts}): {e}")

        except Exception as exc:
            logger.debug(f"[wait_conditions] unexpected poll error: {exc}")

        elapsed_ms = int((time.time() - start) * 1000)
        if elapsed_ms >= req.timeout_ms:
            return UIWaitConditionResponse(
                status="TIMEOUT",
                job_id=req.job_id,
                summary=(
                    f"Condition '{req.condition}' not met within {req.timeout_ms}ms "
                    f"({attempts} attempts)."
                ),
                matched=False,
                condition=req.condition,
                elapsed_ms=elapsed_ms,
                attempts=attempts,
                snapshot_id=None,
                matches=[],
                error_code="ACTION_TIMEOUT",
                suggested_next="call_ui_recover_or_retry",
            )

        time.sleep(interval)
        if req.backoff:
            interval = min(interval * 1.25, 2.0)
