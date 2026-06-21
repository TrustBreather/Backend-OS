"""
UI Computer Use Runtime — Element resolver.

Resolves snapshot_id + ref_id into a concrete UIElementCU, validates it,
and computes the click point.
"""
from __future__ import annotations

from typing import Optional, Tuple

from .errors import UIError
from .models import UIElementCU, UISnapshotState
from .snapshot_store import SNAPSHOT_STORE


def resolve_element(
    snapshot_id: str,
    ref_id: str,
) -> Tuple[UISnapshotState, UIElementCU]:
    """
    Retrieve snapshot and locate element by ref_id.

    Raises
    ------
    UIError("STALE_SNAPSHOT")    if snapshot not found / expired
    UIError("TARGET_NOT_FOUND")  if ref_id not in snapshot
    """
    snap = SNAPSHOT_STORE.get(snapshot_id)
    if snap is None:
        raise UIError(
            "STALE_SNAPSHOT",
            f"Snapshot '{snapshot_id}' not found or expired. Call ui.observe to get a fresh snapshot.",
        )

    for elem in snap.elements:
        if elem.ref_id == ref_id:
            return snap, elem

    raise UIError(
        "TARGET_NOT_FOUND",
        f"Element '{ref_id}' not found in snapshot '{snapshot_id}'. "
        "The element may have disappeared or the snapshot is stale.",
    )


def element_click_point(element: UIElementCU) -> Tuple[int, int]:
    """
    Return the (x, y) screen coordinate to click on an element.

    Raises
    ------
    UIError("TARGET_NOT_FOUND") if element has no geometry.
    """
    if element.center and len(element.center) == 2:
        return int(element.center[0]), int(element.center[1])
    if element.rect:
        cx, cy = element.rect.center
        return cx, cy
    raise UIError(
        "TARGET_NOT_FOUND",
        f"Element '{element.ref_id}' has no rect or center — cannot compute click point.",
    )


def validate_target(
    element: UIElementCU,
    require_visible: bool = True,
    require_enabled: bool = True,
    min_confidence: float = 0.4,
) -> None:
    """
    Validate that *element* is a safe, reachable click/type target.

    Raises
    ------
    UIError if any validation check fails.
    """
    if require_visible and element.visible is False:
        raise UIError(
            "TARGET_NOT_FOUND",
            f"Element '{element.ref_id}' is not visible.",
        )

    if require_enabled and element.enabled is False:
        raise UIError(
            "ACTION_BLOCKED_BY_POLICY",
            f"Element '{element.ref_id}' is disabled.",
        )

    if element.confidence < min_confidence:
        raise UIError(
            "LOW_CONFIDENCE",
            f"Element '{element.ref_id}' confidence {element.confidence:.2f} is below "
            f"threshold {min_confidence:.2f}. Consider calling ui.observe again.",
        )

    if element.rect is None and not element.center:
        raise UIError(
            "TARGET_NOT_FOUND",
            f"Element '{element.ref_id}' has no clickable geometry (no rect or center).",
        )
