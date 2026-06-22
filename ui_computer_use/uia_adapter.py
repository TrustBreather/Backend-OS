"""
UI Computer Use Runtime — UIA adapter.

Wraps ui_automation.uia._get_ui_tree_windows() and normalises raw
pywinauto element dicts into UIElementCU instances.
"""
from __future__ import annotations

import logging
from typing import Dict, List, Optional

from .errors import UIError
from .models import ElementAction, Rect, UIElementCU, UIRole

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Control-type → UIRole mapping
# ---------------------------------------------------------------------------
CONTROL_TYPE_TO_ROLE: Dict[str, UIRole] = {
    "Button": "button",
    "Edit": "textbox",
    "CheckBox": "checkbox",
    "RadioButton": "radio",
    "ComboBox": "combobox",
    "List": "list",
    "ListItem": "listitem",
    "ListBox": "list",
    "Menu": "menu",
    "MenuItem": "menuitem",
    "MenuBar": "menu",
    "Tab": "tab",
    "TabControl": "tab",
    "TabItem": "tabitem",
    "Hyperlink": "link",
    "Text": "label",
    "Image": "image",
    "DataGrid": "table",
    "DataItem": "row",
    "Header": "row",
    "HeaderItem": "cell",
    "Pane": "pane",
    "ToolBar": "toolbar",
    "Slider": "slider",
    "ScrollBar": "scrollbar",
    "Document": "document",
    "Window": "window",
    "TitleBar": "pane",
    "StatusBar": "pane",
    "Group": "pane",
    "Tree": "list",
    "TreeItem": "listitem",
    "Custom": "unknown",
    "Unknown": "unknown",
}

# Roles that are natively interactive
_INTERACTIVE_ROLES: set[str] = {
    "button",
    "textbox",
    "checkbox",
    "radio",
    "combobox",
    "menuitem",
    "tabitem",
    "link",
    "slider",
    "scrollbar",
    "listitem",
    "cell",
}

# Default actions by role
_ROLE_ACTIONS: Dict[str, List[ElementAction]] = {
    "button":    ["click", "double_click", "right_click", "focus"],
    "textbox":   ["click", "type", "clear", "focus"],
    "checkbox":  ["click", "toggle", "focus"],
    "radio":     ["click", "select", "focus"],
    "combobox":  ["click", "expand", "collapse", "type", "focus"],
    "listitem":  ["click", "double_click", "select", "focus"],
    "menuitem":  ["click", "focus"],
    "tabitem":   ["click", "select", "focus"],
    "link":      ["click", "focus"],
    "slider":    ["click", "scroll", "focus"],
    "scrollbar": ["scroll"],
    "cell":      ["click", "double_click", "select", "type"],
    "document":  ["click", "type", "clear", "focus"],
}


def _map_type_to_role(control_type_name: str) -> UIRole:
    for key, role in CONTROL_TYPE_TO_ROLE.items():
        if key.lower() == control_type_name.lower():
            return role
    return "unknown"


def _parse_rect(rect_raw) -> Optional[Rect]:
    """Accept [x, y, w, h] list or None."""
    if not rect_raw:
        return None
    try:
        lst = list(rect_raw)
        if len(lst) != 4:
            return None
        w, h = int(lst[2]), int(lst[3])
        if w <= 0 or h <= 0:
            return None
        return Rect(x=int(lst[0]), y=int(lst[1]), width=w, height=h)
    except (TypeError, ValueError):
        return None


def _get_actions_for_role(role: UIRole, enabled: Optional[bool]) -> List[ElementAction]:
    if enabled is False:
        return []
    return list(_ROLE_ACTIONS.get(role, []))


def get_uia_elements(max_elements: int = 200) -> List[UIElementCU]:
    """
    Fetch Windows UIA tree from the active window and return normalised
    UIElementCU instances.

    Raises
    ------
    UIError("UI_TREE_UNAVAILABLE") if pywinauto is missing or fails.
    """
    try:
        from ui_automation.uia import _get_ui_tree_windows  # type: ignore
    except ImportError as exc:
        raise UIError("UI_TREE_UNAVAILABLE", f"pywinauto not available: {exc}") from exc

    try:
        raw_elements = _get_ui_tree_windows(max_elements=max_elements)
    except Exception as exc:
        logger.warning(f"[uia_adapter] UIA tree walk failed: {exc}")
        raise UIError("UI_TREE_UNAVAILABLE", f"UIA walk error: {exc}") from exc

    result: List[UIElementCU] = []
    for raw in raw_elements:
        # raw is api/models.UIElement: {type, text, rect, control_id, enabled}
        type_name = str(getattr(raw, "type", "") or "")
        role = _map_type_to_role(type_name)
        text = str(getattr(raw, "text", "") or "").strip() or None
        rect_list = getattr(raw, "rect", None)
        rect = _parse_rect(rect_list) if rect_list else None
        control_id = getattr(raw, "control_id", None)
        enabled_val = getattr(raw, "enabled", None)

        # Skip elements with no useful data
        if not text and rect is None and not control_id:
            continue

        actions = _get_actions_for_role(role, enabled_val)

        center_coords: Optional[List[int]] = None
        if rect:
            cx, cy = rect.center
            center_coords = [cx, cy]

        elem = UIElementCU(
            role=role,
            name=text,
            text=text,
            rect=rect,
            center=center_coords,
            enabled=bool(enabled_val) if enabled_val is not None else None,
            visible=True,  # pywinauto only returns visible elements by default
            focused=False,
            control_id=str(control_id) if control_id else None,
            source=["uia"],
            actions=actions,
            raw={"type": type_name, "control_id": str(control_id) if control_id else None},
        )
        result.append(elem)

    return result
