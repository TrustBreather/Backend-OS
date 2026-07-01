from __future__ import annotations

import hashlib
from typing import Any, Dict, Iterable, List, Optional

from ui_computer_use_contract.ui_models import Rect, UIElementCU


_ROLE_MAP = {
    "button": "button",
    "link": "link",
    "textbox": "textbox",
    "checkbox": "checkbox",
    "radio": "radio",
    "combobox": "combobox",
    "slider": "slider",
    "canvas_region": "canvas_region",
    "scroll_region": "scroll_region",
    "panel": "panel",
    "dialog": "dialog",
    "alert": "text",
    "status": "text",
    "text": "text",
    "menuitem": "menuitem",
    "tab": "tab",
    "tabitem": "tabitem",
}


def convert_dom_to_ui_elements(raw_elements: Iterable[Dict[str, Any]]) -> List[UIElementCU]:
    """Convert CDP-collected DOM controls into UIElementCU objects."""

    elements: List[UIElementCU] = []
    seen = set()
    for raw in raw_elements:
        rect = _rect_from_raw(raw.get("rect"))
        if not rect or rect.width <= 1 or rect.height <= 1:
            continue
        role = _ROLE_MAP.get(str(raw.get("role") or "unknown"), "unknown")
        label = _label(raw)
        key = (
            role,
            label,
            rect.x,
            rect.y,
            rect.width,
            rect.height,
            raw.get("frame_id"),
        )
        if key in seen:
            continue
        seen.add(key)

        actions = _actions(raw, role)
        cx, cy = rect.center
        element = UIElementCU(
            role=role,  # type: ignore[arg-type]
            name=label or None,
            text=str(raw.get("text") or label or "") or None,
            value=str(raw.get("value") or "") or None,
            description=_description(raw),
            rect=rect,
            center=[cx, cy],
            enabled=not bool(raw.get("disabled")),
            visible=bool(raw.get("viewport_visible", True)),
            checked=raw.get("checked") if isinstance(raw.get("checked"), bool) else None,
            selected=raw.get("selected") if isinstance(raw.get("selected"), bool) else None,
            confidence=0.92,
            source=["dom", "cdp"],
            automation_id=str(raw.get("id") or "") or None,
            class_name=str(raw.get("tag") or "") or None,
            actions=actions,
            raw={
                "browser_dom": raw,
                "stable_id": _stable_id(raw, role, label, rect),
            },
            stable_id=_stable_id(raw, role, label, rect),
            attention_score=0.75,
        )
        elements.append(element)
    return elements


def _rect_from_raw(value: Any) -> Optional[Rect]:
    if not isinstance(value, dict):
        return None
    try:
        return Rect(
            x=int(value.get("x", 0)),
            y=int(value.get("y", 0)),
            width=max(1, int(value.get("width", 0))),
            height=max(1, int(value.get("height", 0))),
        )
    except Exception:
        return None


def _label(raw: Dict[str, Any]) -> str:
    for key in ("label", "text", "id", "name", "tag"):
        value = raw.get(key)
        if value:
            text = " ".join(str(value).split())
            if text:
                return text[:160]
    return ""


def _actions(raw: Dict[str, Any], role: str) -> List[str]:
    actions = [str(action) for action in (raw.get("actions") or [])]
    disabled = bool(raw.get("disabled"))
    if not disabled and role in {"button", "link", "checkbox", "radio", "combobox", "slider", "canvas_region", "panel"} and "click" not in actions:
        actions.append("click")
    if not disabled and role in {"textbox", "combobox"} and "type" not in actions:
        actions.append("type")
    if not disabled and role == "textbox" and "type" not in actions:
        actions.append("type")
    if role == "slider" and "drag" not in actions:
        actions.append("drag")
    if role == "scroll_region" and "scroll" not in actions:
        actions.append("scroll")
    if role == "canvas_region":
        for action in ("drag", "draw"):
            if action not in actions:
                actions.append(action)
    return [action for action in actions if action in {
        "click",
        "double_click",
        "right_click",
        "type",
        "focus",
        "select",
        "toggle",
        "scroll",
        "drag",
        "draw",
        "expand",
        "collapse",
    }]


def _description(raw: Dict[str, Any]) -> Optional[str]:
    parts = []
    if raw.get("tag"):
        parts.append(f"tag={raw['tag']}")
    if raw.get("type"):
        parts.append(f"type={raw['type']}")
    if raw.get("frame_id"):
        parts.append(f"frame={raw['frame_id']}")
    return "; ".join(parts) or None


def _stable_id(raw: Dict[str, Any], role: str, label: str, rect: Rect) -> str:
    payload = "|".join(
        [
            str(role),
            str(label),
            str(raw.get("id") or ""),
            str(raw.get("name") or ""),
            str(raw.get("frame_id") or ""),
            str(rect.x // 8),
            str(rect.y // 8),
            str(rect.width // 8),
            str(rect.height // 8),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
