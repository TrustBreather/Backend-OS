"""
UI Computer Use Runtime — Post-action verification.

Verifies that a click/type had the expected effect by comparing
UI snapshots before and after the action.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from .models import UIElementCU, UISnapshotState

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Snapshot comparison helpers
# ---------------------------------------------------------------------------


def snapshot_signature(snapshot: UISnapshotState) -> str:
    """Already implemented on UISnapshotState.signature(); proxy here for convenience."""
    return snapshot.signature()


def verify_screen_changed(before: UISnapshotState, after: UISnapshotState) -> bool:
    """Return True if the screen state changed between two snapshots."""
    before_hash = (before.metrics or {}).get("screenshot_sha256")
    after_hash = (after.metrics or {}).get("screenshot_sha256")
    if before_hash and after_hash:
        return before_hash != after_hash
    return snapshot_signature(before) != snapshot_signature(after)


def _focused_element(snapshot: UISnapshotState) -> Optional[UIElementCU]:
    return next((e for e in snapshot.elements if e.focused), None)


def verify_focus_changed(before: UISnapshotState, after: UISnapshotState) -> bool:
    """Return True if the focused element changed between snapshots."""
    before_focus = _focused_element(before)
    after_focus = _focused_element(after)
    if before_focus is None and after_focus is None:
        return False
    if before_focus is None or after_focus is None:
        return True
    # Compare by role + label, since ref_ids differ across snapshots
    return (before_focus.role, before_focus.name or before_focus.text) != (
        after_focus.role,
        after_focus.name or after_focus.text,
    )


def _normalize_text(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def verify_text_present(
    snapshot: UISnapshotState,
    text: str,
    confidence_threshold: float = 0.75,
) -> List[UIElementCU]:
    """
    Search for *text* in snapshot elements and OCR blocks.
    Returns list of matching UIElementCU pseudo-elements.
    """
    needle = _normalize_text(text)
    if not needle:
        return []

    candidates: List[UIElementCU] = []

    # Search elements
    for e in snapshot.elements:
        haystack = _normalize_text(
            " ".join(filter(None, [e.name, e.text, e.value, *getattr(e, "nearby_text", [])]))
        )
        if needle in haystack and e.confidence >= confidence_threshold:
            candidates.append(e)

    # Search OCR blocks (create pseudo-elements)
    from .models import OCRBlockEx, Rect

    for b in snapshot.ocr_blocks:
        if b.conf < confidence_threshold:
            continue
        if needle in _normalize_text(b.text):
            pseudo = UIElementCU(
                ref_id="ocr_match",
                role="label",
                text=b.text,
                name=b.text,
                rect=b.rect,
                confidence=b.conf,
                source=["ocr"],
            )
            if b.rect:
                cx, cy = b.rect.center
                pseudo.center = [cx, cy]
            candidates.append(pseudo)

    return candidates


def verify_text_absent(
    snapshot: UISnapshotState,
    text: str,
    confidence_threshold: float = 0.75,
) -> bool:
    """Return True if *text* is NOT found in the snapshot."""
    return len(verify_text_present(snapshot, text, confidence_threshold)) == 0


# ---------------------------------------------------------------------------
# Post-click verification
# ---------------------------------------------------------------------------


def verify_after_click(
    before: UISnapshotState,
    after: UISnapshotState,
    clicked_element: UIElementCU,
    verify_mode: str = "auto",
) -> Dict[str, Any]:
    """
    Compare before/after snapshots to determine if the click had an effect.

    Returns a dict suitable for UIClickElementResponse.verification.
    """
    result: Dict[str, Any] = {
        "mode": verify_mode,
        "passed": False,
        "screen_changed": False,
        "focus_changed": False,
        "details": "",
    }

    screen_changed = verify_screen_changed(before, after)
    focus_changed = verify_focus_changed(before, after)

    result["screen_changed"] = screen_changed
    result["focus_changed"] = focus_changed

    if verify_mode == "none":
        result["passed"] = True
        result["details"] = "Verification skipped (mode=none)."
        return result

    if verify_mode == "screen_changed":
        result["passed"] = screen_changed
        result["details"] = "Screen changed." if screen_changed else "Screen did NOT change."
        return result

    if verify_mode == "focus_changed":
        result["passed"] = focus_changed
        result["details"] = "Focus changed." if focus_changed else "Focus did NOT change."
        return result

    # auto mode: accept if either screen changed OR focus changed
    passed = screen_changed or focus_changed

    # Special case: if clicked element is a textbox, focus change is expected
    if clicked_element.role in ("textbox", "combobox"):
        passed = focus_changed or screen_changed

    result["passed"] = passed
    result["details"] = (
        f"screen_changed={screen_changed}, focus_changed={focus_changed}"
    )

    if not passed:
        result["details"] += ". Possible reasons: wrong target, element not reactive, or action blocked."

    return result
