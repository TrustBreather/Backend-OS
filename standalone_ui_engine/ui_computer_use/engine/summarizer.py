"""Compact UI context summarization for LLM-facing engine responses."""
from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from ui_computer_use_contract.ui_models import UIElementCU, UISnapshotState

from .models import UIEngineContextFrame, UIEngineGoal
from .scorer import element_label, is_actionable, score_element_for_goal


def _element_center(element: UIElementCU) -> Optional[List[int]]:
    if element.center and len(element.center) == 2:
        return [int(element.center[0]), int(element.center[1])]
    if element.rect:
        cx, cy = element.rect.center
        return [cx, cy]
    return None


def compact_element(element: UIElementCU) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "ref_id": element.ref_id,
        "role": element.role,
        "label": element_label(element),
        "focused": element.focused,
        "enabled": element.enabled,
        "visible": element.visible,
        "confidence": round(float(element.confidence or 0.0), 2),
        "risk": element.risk_hint,
        "actions": list(element.actions or [])[:4],
        "center": _element_center(element),
        "nearby_text": list(element.nearby_text or [])[:3],
    }
    # Include current value for textbox/combobox so LLM knows what is typed
    if element.value and element.role in ("textbox", "combobox", "edit"):
        result["value"] = element.value[:200]
    return result


def _rank_elements(elements: List[UIElementCU], goal: Optional[UIEngineGoal]) -> List[Tuple[float, UIElementCU]]:
    ranked: List[Tuple[float, UIElementCU]] = []
    for index, element in enumerate(elements):
        if goal:
            score = score_element_for_goal(element, goal).confidence
        else:
            score = 0.0
            if is_actionable(element):
                score += 0.45
            if element.focused:
                score += 0.30
            if element_label(element):
                score += 0.15
            score += min(float(element.confidence or 0.0), 1.0) * 0.10
        ranked.append((score - (index * 0.0001), element))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return ranked


def build_context_frame(
    job_id: str,
    snapshot: UISnapshotState,
    goal: Optional[UIEngineGoal],
    max_elements: int = 30,
) -> UIEngineContextFrame:
    ranked = _rank_elements(snapshot.elements, goal)
    selected = [element for _, element in ranked[:max_elements]]
    focused = next((element for element in snapshot.elements if element.focused), None)
    metrics = dict(snapshot.metrics or {})
    metrics.update(
        {
            "element_count": len(snapshot.elements),
            "ocr_block_count": len(snapshot.ocr_blocks),
            "context_element_count": len(selected),
            "snapshot_age_ms": round((time.time() - snapshot.created_at) * 1000.0, 1),
        }
    )
    if snapshot.topology:
        metrics["topology_signature"] = snapshot.topology.signature
    return UIEngineContextFrame(
        frame_id=f"ctx_{uuid.uuid4().hex[:12]}",
        job_id=job_id,
        created_at=time.time(),
        snapshot_id=snapshot.snapshot_id,
        active_window_title=snapshot.active_window.title if snapshot.active_window else None,
        active_process_name=snapshot.active_window.process_name if snapshot.active_window else None,
        screen_summary=snapshot.screen_summary or "",
        compact_elements=[compact_element(element) for element in selected],
        focused_ref_id=focused.ref_id if focused else None,
        candidate_refs=[element.ref_id for element in selected if element.ref_id][:max_elements],
        warnings=list(snapshot.warnings or []),
        metrics=metrics,
    )
