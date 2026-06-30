"""Autonomous navigation seeker for UI Computer Use."""
from __future__ import annotations

import logging
import math
import random
import time
from dataclasses import dataclass
from typing import List, Optional, Sequence

from .action_executor import click_at
from .element_resolver import element_click_point, validate_target
from .events import append_ui_event, append_ui_error_event
from .models import UIElementCU, UISeekRequest, UISeekResponse, UISnapshotState
from .perception import build_light_observation
from .physics import compute_boundary_entropy, normalized_text_similarity
from .snapshot_store import SNAPSHOT_STORE
from .window_adapter import focus_window, get_active_window

logger = logging.getLogger(__name__)

NAV_ROLES = {"menu", "menuitem", "combobox", "tab", "tabitem", "button", "listitem", "link"}
BLOCKED_RISK = {"high", "critical"}
SEEK_RESPONSE_BUDGET_SECONDS = 18.0
SEEK_MIN_OBSERVE_SECONDS = 2.0
SEEK_INITIAL_OCR_BLOCKS = 60


@dataclass
class SeekCandidate:
    element: UIElementCU
    entropy_score: float
    text_similarity: float
    score: float


def _label(element: UIElementCU) -> str:
    return element.name or element.text or element.value or element.description or ""


def _contains_target(element: UIElementCU, target_text: str) -> bool:
    target = target_text.strip().lower()
    if not target:
        return False
    haystack = " ".join(
        part for part in [element.name, element.text, element.value, element.description]
        if part
    ).lower()
    return target in haystack


def find_target(snapshot: UISnapshotState, target_text: str) -> Optional[UIElementCU]:
    for element in snapshot.elements:
        if _contains_target(element, target_text):
            return element
    return None


def is_safe_navigation_candidate(element: UIElementCU, visited: set[str]) -> bool:
    if not element.ref_id or element.ref_id in visited:
        return False
    if element.visible is False or element.enabled is False:
        return False
    if element.is_sensitive or element.is_destructive:
        return False
    if element.risk_hint in BLOCKED_RISK:
        return False
    if element.role not in NAV_ROLES and not ({"click", "expand", "select"} & set(element.actions)):
        return False
    if element.get_center() is None and element.rect is None:
        return False
    return True


def build_candidates(snapshot: UISnapshotState, target_text: str, visited: set[str]) -> List[SeekCandidate]:
    candidates: List[SeekCandidate] = []
    for element in snapshot.elements:
        if not is_safe_navigation_candidate(element, visited):
            continue
        entropy_score = compute_boundary_entropy(snapshot, element.ref_id)
        text_similarity = normalized_text_similarity(_label(element), target_text)
        action_bonus = 0.25 if "expand" in element.actions else 0.0
        role_bonus = 0.25 if element.role in {"menu", "combobox", "tab", "tabitem"} else 0.0
        score = entropy_score + action_bonus + role_bonus + (0.1 * text_similarity)
        candidates.append(SeekCandidate(element, entropy_score, text_similarity, score))
    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates


def choose_candidate(candidates: Sequence[SeekCandidate], mode: str, temperature: float) -> Optional[SeekCandidate]:
    if not candidates:
        return None
    if mode == "greedy":
        return candidates[0]

    temp = max(0.1, min(2.0, float(temperature)))
    max_score = max(c.score for c in candidates)
    weights = [math.exp((c.score - max_score) / temp) for c in candidates]
    total = sum(weights)
    if total <= 0.0:
        return candidates[0]
    pick = random.random() * total
    cumulative = 0.0
    for candidate, weight in zip(candidates, weights):
        cumulative += weight
        if cumulative >= pick:
            return candidate
    return candidates[-1]


def _not_found_response(
    req: UISeekRequest,
    target_text: str,
    path_taken: List[str],
    final_snapshot_id: Optional[str],
    summary: Optional[str] = None,
) -> UISeekResponse:
    return UISeekResponse(
        status="FAILED",
        job_id=req.job_id,
        summary=summary or f"Target text '{target_text}' was not found after {len(path_taken)} action(s).",
        path_taken=path_taken,
        final_snapshot_id=final_snapshot_id if req.require_final_snapshot else None,
        target_found=False,
        actions_performed=len(path_taken),
        target_ref_id=None,
        error_code="TARGET_NOT_FOUND",
        suggested_next="Call ui.observe, increase max_actions, or use a more specific target_text.",
    )


def run_seek(req: UISeekRequest) -> UISeekResponse:
    target_text = req.target_text.strip()
    if not target_text:
        return UISeekResponse(
            status="FAILED",
            job_id=req.job_id,
            summary="target_text is empty.",
            error_code="INVALID_INPUT",
            suggested_next="Provide a non-empty target_text.",
        )

    path_taken: List[str] = []
    visited: set[str] = set()
    final_snapshot_id: Optional[str] = None
    target_ref_id: Optional[str] = None
    response_budget = min(SEEK_RESPONSE_BUDGET_SECONDS, max(4.0, 3.0 + req.max_actions * 4.0))
    deadline = time.monotonic() + response_budget

    # Record the initial active window so we can re-focus after navigation clicks
    _initial_window = get_active_window()
    _initial_title: Optional[str] = _initial_window.title if _initial_window else None

    def _refocus_if_needed() -> None:
        """If the active window changed after a navigation click, re-focus the original."""
        if not _initial_title:
            return
        current = get_active_window()
        if current and current.title and _initial_title in current.title:
            return  # Still on the right window
        try:
            focus_window(window_title=_initial_title)
            time.sleep(0.25)
        except Exception:
            pass

    for step in range(req.max_actions + 1):
        remaining = deadline - time.monotonic()
        if remaining < SEEK_MIN_OBSERVE_SECONDS:
            break

        # Re-focus before observing to ensure we're on the right window
        _refocus_if_needed()
        include_ocr = step == 0 and remaining >= 3.0
        snap = build_light_observation(
            job_id=req.job_id,
            mode="active_window",
            max_elements=120,
            max_ocr_blocks=SEEK_INITIAL_OCR_BLOCKS if include_ocr else 1,
            include_physics=False,
            include_ocr=include_ocr,
            include_geometry=False,
            include_browser_dom=False,
            min_confidence=0.10,
        )
        SNAPSHOT_STORE.put(snap)
        final_snapshot_id = snap.snapshot_id

        target = find_target(snap, target_text)
        if target is not None:
            target_ref_id = target.ref_id
            append_ui_event(
                req.job_id,
                "ui_seek_found",
                target_text=target_text,
                target_ref_id=target_ref_id,
                final_snapshot_id=final_snapshot_id,
                actions_performed=len(path_taken),
                path_taken=path_taken,
            )
            return UISeekResponse(
                status="OK",
                job_id=req.job_id,
                summary=f"Target text '{target_text}' found after {len(path_taken)} action(s).",
                path_taken=path_taken,
                final_snapshot_id=final_snapshot_id if req.require_final_snapshot else None,
                target_found=True,
                actions_performed=len(path_taken),
                target_ref_id=target_ref_id,
                suggested_next="Use target_ref_id with ui.click_element if an action is needed.",
            )

        if step >= req.max_actions:
            break
        if deadline - time.monotonic() < 1.0:
            break

        candidates = build_candidates(snap, target_text, visited)
        chosen = choose_candidate(candidates, req.mode, req.temperature)
        if chosen is None:
            break

        element = chosen.element
        try:
            validate_target(element, require_visible=True, require_enabled=True, min_confidence=0.1)
            x, y = element_click_point(element)
            click_at(x, y, button="left", click_type="single")
            visited.add(element.ref_id)
            path_taken.append(element.ref_id)
            append_ui_event(
                req.job_id,
                "ui_seek_step",
                snapshot_id=snap.snapshot_id,
                ref_id=element.ref_id,
                role=element.role,
                label=_label(element),
                entropy_score=chosen.entropy_score,
                text_similarity=chosen.text_similarity,
                score=chosen.score,
                x=x,
                y=y,
            )
            time.sleep(0.35)
            # Restore focus to original window after navigation click
            _refocus_if_needed()
        except Exception as exc:
            visited.add(element.ref_id)
            append_ui_error_event(req.job_id, "ui_seek_step_error", str(exc), code="ACTION_TIMEOUT")
            logger.debug("[seeker] failed candidate %s: %s", element.ref_id, exc)
            continue

    append_ui_event(
        req.job_id,
        "ui_seek_failed",
        target_text=target_text,
        final_snapshot_id=final_snapshot_id,
        actions_performed=len(path_taken),
        path_taken=path_taken,
    )
    return _not_found_response(req, target_text, path_taken, final_snapshot_id)
