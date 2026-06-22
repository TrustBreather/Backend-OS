"""Resilience and anomaly healing for UI Computer Use."""
from __future__ import annotations

import logging
import time
from typing import Iterable, Optional, Tuple

from .action_executor import click_at
from .element_resolver import element_click_point, validate_target
from .events import append_ui_event, append_ui_error_event
from .models import UIElementCU, UIHealRequest, UIHealResponse, UISnapshotState
from .perception import build_light_observation
from .snapshot_store import SNAPSHOT_STORE

logger = logging.getLogger(__name__)

ANOMALY_TITLE_KEYWORDS = {
    "popup": "popup",
    "notification": "popup",
    "notice": "popup",
    "ad": "ads",
    "ads": "ads",
    "advertisement": "ads",
    "sponsored": "ads",
    "error": "error_dialog",
    "exception": "error_dialog",
    "failed": "error_dialog",
    "warning": "error_dialog",
}

DIALOG_HINTS = {"dialog", "popup", "tooltip", "modal", "window"}
CLOSE_LABELS = {
    "close", "cancel", "dismiss", "no thanks", "not now", "x", "×", "ok",
    "đóng", "dong", "hủy", "huy", "thoát", "bo qua", "bỏ qua",
}


def _text(value: Optional[str]) -> str:
    return (value or "").strip().lower()


def _element_label(element: UIElementCU) -> str:
    return element.name or element.text or element.value or element.description or ""


def _snapshot_title(snapshot: UISnapshotState) -> str:
    if snapshot.active_window and snapshot.active_window.title:
        return snapshot.active_window.title
    return ""


def classify_anomaly_text(text: str) -> str:
    lowered = text.lower()
    for keyword, anomaly_type in ANOMALY_TITLE_KEYWORDS.items():
        if keyword in lowered:
            return anomaly_type
    return "unknown"


def has_new_active_window(prev: UISnapshotState, cur: UISnapshotState) -> bool:
    prev_title = _snapshot_title(prev).lower()
    cur_title = _snapshot_title(cur).lower()
    if not cur_title:
        return False
    return cur_title != prev_title


def element_dialog_score(element: UIElementCU) -> float:
    score = 0.0
    role = _text(element.role)
    raw_type = _text(str(element.raw.get("type", ""))) if element.raw else ""
    class_name = _text(element.class_name)
    label = _text(_element_label(element))

    if role in {"window", "pane"}:
        score += 1.0
    if any(hint in raw_type for hint in DIALOG_HINTS):
        score += 1.0
    if any(hint in class_name for hint in DIALOG_HINTS):
        score += 1.0
    if classify_anomaly_text(label) != "unknown":
        score += 1.0
    return score


def find_new_dialog_element(prev: UISnapshotState, cur: UISnapshotState) -> Optional[UIElementCU]:
    prev_labels = {_text(_element_label(e)) for e in prev.elements if _element_label(e)}
    scored = []
    for element in cur.elements:
        label = _text(_element_label(element))
        if label and label in prev_labels:
            continue
        score = element_dialog_score(element)
        if score > 0:
            scored.append((score, element))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    return scored[0][1]


def detect_anomaly(prev: UISnapshotState, cur: UISnapshotState) -> Tuple[str, Optional[str]]:
    title = _snapshot_title(cur)
    if has_new_active_window(prev, cur):
        anomaly_type = classify_anomaly_text(title)
        if anomaly_type != "unknown":
            return anomaly_type, f"active_window_changed:{title}"
        # New active window can still be an unknown modal/pop-up.
        return "unknown", f"active_window_changed:{title}"

    dialog = find_new_dialog_element(prev, cur)
    if dialog is not None:
        label = _element_label(dialog)
        anomaly_type = classify_anomaly_text(label)
        return anomaly_type if anomaly_type != "unknown" else "popup", f"new_dialog_element:{dialog.ref_id}:{label}"

    return "none", None


def find_close_candidate(snapshot: UISnapshotState) -> Optional[UIElementCU]:
    candidates = []
    for element in snapshot.elements:
        if element.visible is False or element.enabled is False:
            continue
        label = _text(_element_label(element))
        if not label:
            continue
        exact = label in CLOSE_LABELS
        contains = any(token in label for token in CLOSE_LABELS if len(token) > 1)
        role_ok = element.role in {"button", "menuitem", "link"} or "click" in element.actions
        if role_ok and (exact or contains):
            priority = 0 if label in {"x", "×", "close", "đóng", "cancel", "hủy"} else 1
            candidates.append((priority, len(label), element))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


def run_heal(req: UIHealRequest) -> UIHealResponse:
    current = SNAPSHOT_STORE.get(req.snapshot_id)
    if current is None:
        current = build_light_observation(req.job_id, include_physics=False)
        SNAPSHOT_STORE.put(current)

    previous = SNAPSHOT_STORE.previous_for_job(req.job_id, current.snapshot_id)
    if previous is None:
        return UIHealResponse(
            status="OK",
            job_id=req.job_id,
            summary="No previous snapshot is available; cannot infer anomaly causality.",
            healed=False,
            anomaly_type="none",
            new_snapshot_id=current.snapshot_id,
            suggested_next="Call ui.observe before the next action so heal has a baseline.",
        )

    anomaly_type, reason = detect_anomaly(previous, current)
    if anomaly_type == "none":
        return UIHealResponse(
            status="OK",
            job_id=req.job_id,
            summary="No UI anomaly detected.",
            healed=False,
            anomaly_type="none",
            new_snapshot_id=current.snapshot_id,
            suggested_next="Continue normal UI flow.",
        )

    close_candidate = find_close_candidate(current)
    if close_candidate is None:
        append_ui_event(
            req.job_id,
            "ui_heal_anomaly_no_close_candidate",
            snapshot_id=current.snapshot_id,
            anomaly_type=anomaly_type,
            reason=reason,
        )
        return UIHealResponse(
            status="PARTIAL",
            job_id=req.job_id,
            summary=f"Detected anomaly ({anomaly_type}) but no safe close candidate was found.",
            healed=False,
            anomaly_type=anomaly_type,  # type: ignore[arg-type]
            action_taken=None,
            new_snapshot_id=current.snapshot_id,
            suggested_next="Call ui.observe and close manually if safe.",
        )

    if not req.auto_close:
        return UIHealResponse(
            status="OK",
            job_id=req.job_id,
            summary=f"Detected anomaly ({anomaly_type}); auto_close is false.",
            healed=False,
            anomaly_type=anomaly_type,  # type: ignore[arg-type]
            action_taken=f"would_click:{close_candidate.ref_id}",
            new_snapshot_id=current.snapshot_id,
            suggested_next="Call ui.heal with auto_close=true or click the close candidate manually.",
        )

    last_snapshot = current
    action_taken = None
    for attempt in range(req.max_attempts):
        try:
            validate_target(close_candidate, require_visible=True, require_enabled=True, min_confidence=0.1)
            x, y = element_click_point(close_candidate)
            click_at(x, y, button="left", click_type="single")
            action_taken = f"clicked:{close_candidate.ref_id}:{_element_label(close_candidate)}"
            append_ui_event(
                req.job_id,
                "ui_heal_close_clicked",
                snapshot_id=current.snapshot_id,
                ref_id=close_candidate.ref_id,
                anomaly_type=anomaly_type,
                reason=reason,
                x=x,
                y=y,
                attempt=attempt + 1,
            )
            time.sleep(0.35)
            last_snapshot = build_light_observation(req.job_id, include_physics=False)
            SNAPSHOT_STORE.put(last_snapshot)
            new_type, _ = detect_anomaly(current, last_snapshot)
            if new_type == "none" or _snapshot_title(last_snapshot) != _snapshot_title(current):
                return UIHealResponse(
                    status="OK",
                    job_id=req.job_id,
                    summary=f"Healed anomaly ({anomaly_type}) by closing candidate {close_candidate.ref_id}.",
                    healed=True,
                    anomaly_type=anomaly_type,  # type: ignore[arg-type]
                    action_taken=action_taken,
                    new_snapshot_id=last_snapshot.snapshot_id,
                    suggested_next="Call ui.observe or continue the previous task.",
                )
            close_candidate = find_close_candidate(last_snapshot) or close_candidate
        except Exception as exc:
            append_ui_error_event(req.job_id, "ui_heal_error", str(exc), code="RECOVERY_FAILED")
            logger.debug("[healing] attempt failed: %s", exc)
            break

    return UIHealResponse(
        status="FAILED",
        job_id=req.job_id,
        summary=f"Detected anomaly ({anomaly_type}) but healing did not complete.",
        healed=False,
        anomaly_type=anomaly_type,  # type: ignore[arg-type]
        action_taken=action_taken,
        new_snapshot_id=last_snapshot.snapshot_id,
        error_code="RECOVERY_FAILED",
        suggested_next="Call ui.observe and handle the popup/dialog manually.",
    )
