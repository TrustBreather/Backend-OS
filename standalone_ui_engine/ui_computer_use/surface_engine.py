"""
Continuous surface helpers.

LLMs address canvas/surface interactions as relative points inside a ref_id
instead of raw absolute screen coordinates.
"""
from __future__ import annotations

from typing import Tuple

from .element_resolver import resolve_element
from .errors import UIError
from .models import UIElementCU, UISnapshotState


SURFACE_ROLES = {
    "canvas_region",
    "surface_region",
    "geometry_region",
    "panel",
    "pane",
    "document",
    "image",
    "window",
    "scroll_region",
}


def resolve_surface_point(
    snapshot_id: str,
    ref_id: str,
    rx: float,
    ry: float,
) -> Tuple[UISnapshotState, UIElementCU, int, int]:
    snap, element = resolve_element(snapshot_id, ref_id)
    x, y = element_relative_point(element, rx, ry)
    return snap, element, x, y


def element_relative_point(element: UIElementCU, rx: float, ry: float) -> Tuple[int, int]:
    if rx < 0.0 or rx > 1.0 or ry < 0.0 or ry > 1.0:
        raise UIError("INVALID_INPUT", "Relative coordinates rx/ry must be within [0, 1].")
    if not element.rect:
        raise UIError(
            "TARGET_NOT_FOUND",
            f"Element '{element.ref_id}' has no rect; cannot resolve relative surface point.",
        )
    x = int(round(element.rect.x + element.rect.width * rx))
    y = int(round(element.rect.y + element.rect.height * ry))
    x = max(element.rect.x, min(element.rect.x + element.rect.width, x))
    y = max(element.rect.y, min(element.rect.y + element.rect.height, y))
    return x, y


def is_surface_like(element: UIElementCU) -> bool:
    return element.role in SURFACE_ROLES or bool(element.rect)
