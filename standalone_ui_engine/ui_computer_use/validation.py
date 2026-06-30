"""
UI Computer Use Runtime — Pre-action validation.

Validates that a click/type request is still safe to execute given
the current UI state (active window check, geometry bounds check).
"""
from __future__ import annotations

import logging

from .element_resolver import element_click_point, validate_target
from .errors import UIError
from .models import UIClickElementRequest, UIElementCU, UISnapshotState
from .window_adapter import get_active_window, same_window

logger = logging.getLogger(__name__)


def validate_click_request(
    req: UIClickElementRequest,
    snapshot: UISnapshotState,
    element: UIElementCU,
) -> None:
    """
    Run all pre-click validation checks.

    Raises UIError on any failure.
    """
    # 1. Basic element checks
    validate_target(
        element,
        require_visible=req.require_visible,
        require_enabled=req.require_enabled,
        min_confidence=req.min_confidence,
    )

    # 2. Active window freshness check
    if req.require_active_window and snapshot.active_window is not None:
        current = get_active_window()
        if current is not None and not same_window(snapshot.active_window, current):
            raise UIError(
                "STALE_SNAPSHOT",
                f"Active window changed since snapshot was taken "
                f"(was: '{snapshot.active_window.title}', "
                f"now: '{current.title}'). "
                "Call ui.observe again to refresh.",
            )

    # 3. Geometry bounds check — click point must be inside window rect
    if snapshot.active_window and snapshot.active_window.rect:
        try:
            x, y = element_click_point(element)
            win_rect = snapshot.active_window.rect
            if not win_rect.contains_point(x, y):
                logger.warning(
                    f"[validation] Click point ({x},{y}) is outside active window rect "
                    f"{win_rect.as_list}. Allowing with warning."
                )
                # Non-fatal for edge cases (floating controls, tooltips)
        except UIError:
            pass  # Already caught by validate_target above
