"""
Foveated U-DOM helpers.

The attention layer compresses UI context without changing the core contract:
actions still use snapshot_id + ref_id, and the backend keeps the geometry.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from .element_model import iou
from .models import ActiveWindowCU, Rect, UIElementCU, UISnapshotState


DETAIL_ELEMENT_LIMITS = {
    "overview": 60,
    "summary": 60,
    "normal": 180,
    "detailed": 300,
    "full": 500,
    "debug": 500,
}

_HIGH_VALUE_ROLES = {
    "window",
    "dialog",
    "popup",
    "panel",
    "pane",
    "document",
    "canvas_region",
    "surface_region",
    "scroll_region",
    "loading_region",
    "dynamic_region",
}


def compute_attention_score(element: UIElementCU) -> float:
    score = 0.15
    if element.focused:
        score += 0.35
    if element.actions:
        score += 0.20
    if element.name or element.text or element.value:
        score += 0.12
    if element.role in _HIGH_VALUE_ROLES:
        score += 0.12
    if element.role in {"button", "textbox", "combobox", "checkbox", "radio", "slider", "tabitem"}:
        score += 0.18
    if element.is_dynamic or element.role in {"loading_region", "dynamic_region"}:
        score += 0.10
    score += min(0.20, max(0.0, element.confidence) * 0.20)
    if element.risk_hint in {"high", "critical"}:
        score += 0.05
    return round(min(1.0, score), 3)


def build_attention_tree(
    elements: List[UIElementCU],
    active_window: Optional[ActiveWindowCU] = None,
    focus_ref_id: Optional[str] = None,
) -> Dict[str, Any]:
    role_counts = Counter(e.role for e in elements)
    top = sorted(elements, key=lambda e: e.attention_score, reverse=True)[:20]
    return {
        "version": "foveated_udom_v1",
        "focus_ref_id": focus_ref_id,
        "active_window": {
            "title": active_window.title,
            "process_name": active_window.process_name,
        } if active_window else None,
        "role_counts": dict(role_counts),
        "top_refs": [
            {
                "ref_id": e.ref_id,
                "stable_id": e.stable_id,
                "role": e.role,
                "label": e.display_label(),
                "attention_score": e.attention_score,
            }
            for e in top
        ],
    }


def apply_foveated_view(
    elements: List[UIElementCU],
    *,
    focus_ref_id: Optional[str],
    detail_level: str,
    max_elements: int,
    token_budget: Optional[int] = None,
    previous_snapshot: Optional[UISnapshotState] = None,
    active_window: Optional[ActiveWindowCU] = None,
) -> Tuple[List[UIElementCU], Optional[str], Dict[str, Any], Dict[str, Any], List[str]]:
    """Rank/filter elements for the requested attention scope."""
    warnings: List[str] = []
    for element in elements:
        element.attention_score = compute_attention_score(element)
        element.detail_level = detail_level  # type: ignore[assignment]
        element.raw.setdefault("attention", {})["score"] = element.attention_score

    focus = _resolve_focus_element(elements, focus_ref_id, previous_snapshot)
    resolved_focus_ref_id = focus.ref_id if focus else None
    if focus_ref_id and not focus:
        warnings.append(f"focus_ref_id '{focus_ref_id}' not found; returned unfocused {detail_level} view.")

    hard_limit = DETAIL_ELEMENT_LIMITS.get(detail_level, DETAIL_ELEMENT_LIMITS["normal"])
    if token_budget:
        hard_limit = min(hard_limit, max(10, token_budget // 80))
    limit = max(1, min(max_elements, hard_limit))

    ranked = sorted(elements, key=lambda e: (_score_for_sort(e), -(e.rect.y if e.rect else 999999)), reverse=True)

    if detail_level in {"full", "debug"}:
        selected = ranked[:limit]
    elif focus and focus.rect:
        selected = _select_inside_focus(elements, focus.rect, focus.ref_id)
        selected = sorted(selected, key=_spatial_sort_key)
        if len(selected) < min(8, limit):
            extras = [e for e in ranked if e.ref_id not in {s.ref_id for s in selected}]
            selected.extend(extras[: max(0, min(8, limit) - len(selected))])
        selected = selected[:limit]
    elif detail_level in {"overview", "summary"}:
        overview = [
            e for e in ranked
            if e.role in _HIGH_VALUE_ROLES or e.focused or e.attention_score >= 0.60
        ]
        if len(overview) < min(12, len(elements)):
            seen = {e.ref_id for e in overview}
            overview.extend(e for e in ranked if e.ref_id not in seen)
        selected = sorted(overview[:limit], key=_spatial_sort_key)
    else:
        selected = sorted(ranked[:limit], key=_spatial_sort_key)

    selected_refs = {e.ref_id for e in selected}
    for element in elements:
        element.raw.setdefault("attention", {})["selected"] = element.ref_id in selected_refs

    tree = build_attention_tree(selected, active_window, resolved_focus_ref_id)
    metrics = {
        "foveated_detail_level": detail_level,
        "foveated_focus_ref_id": resolved_focus_ref_id,
        "foveated_elements_before": len(elements),
        "foveated_elements_after": len(selected),
        "foveated_reduction_ratio": round(1.0 - (len(selected) / len(elements)), 3) if elements else 0.0,
        "foveated_limit": limit,
    }
    return selected, resolved_focus_ref_id, tree, metrics, warnings


def _score_for_sort(element: UIElementCU) -> float:
    return element.attention_score + (element.confidence * 0.05)


def _spatial_sort_key(element: UIElementCU):
    if element.rect:
        return (element.rect.y, element.rect.x, element.role, element.display_label())
    if element.center:
        return (element.center[1], element.center[0], element.role, element.display_label())
    return (999999, 999999, element.role, element.display_label())


def _select_inside_focus(elements: List[UIElementCU], focus_rect: Rect, focus_ref_id: str) -> List[UIElementCU]:
    selected: List[UIElementCU] = []
    for element in elements:
        if element.ref_id == focus_ref_id:
            selected.append(element)
            continue
        if element.rect and (iou(element.rect, focus_rect) > 0.05 or _rect_center_inside(element.rect, focus_rect)):
            selected.append(element)
    return selected


def _rect_center_inside(rect: Rect, container: Rect) -> bool:
    cx, cy = rect.center
    return container.contains_point(cx, cy)


def _resolve_focus_element(
    elements: List[UIElementCU],
    focus_ref_id: Optional[str],
    previous_snapshot: Optional[UISnapshotState],
) -> Optional[UIElementCU]:
    if not focus_ref_id:
        return None
    current = next((e for e in elements if e.ref_id == focus_ref_id), None)
    if current:
        return current
    if not previous_snapshot:
        return None
    previous = next((e for e in previous_snapshot.elements if e.ref_id == focus_ref_id), None)
    if not previous:
        return None
    if previous.stable_id:
        stable_match = next((e for e in elements if e.stable_id == previous.stable_id), None)
        if stable_match:
            return stable_match
    previous_label = previous.display_label().lower()
    candidates = [
        e for e in elements
        if e.role == previous.role and e.display_label().lower() == previous_label
    ]
    if not candidates:
        return None
    if previous.rect:
        candidates.sort(key=lambda e: _rect_distance(e.rect, previous.rect) if e.rect else 10**9)
    return candidates[0]


def _rect_distance(a: Optional[Rect], b: Rect) -> int:
    if not a:
        return 10**9
    ax, ay = a.center
    bx, by = b.center
    return abs(ax - bx) + abs(ay - by)
