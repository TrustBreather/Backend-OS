"""Deterministic planner for UI Control Engine."""
from __future__ import annotations

import re
from typing import List, Sequence

from ui_computer_use_contract.ui_models import UIElementCU, UISnapshotState

from .context import UIJobContext
from .models import UIActionCandidate, UIEngineBudget, UIEngineGoal, UIEngineMode
from .scorer import (
    CLICK_INTENTS,
    FIND_INTENTS,
    OBSERVE_INTENTS,
    TEXT_INPUT_ROLES,
    TYPE_INTENTS,
    element_label,
    is_actionable,
    normalize_text,
    score_element_for_goal,
    target_phrase,
    text_similarity,
)

HEAL_HINTS = {"popup", "modal", "dialog", "error", "warning", "notification", "advertisement", "ads", "sponsored"}
SENSITIVE_HINTS = {"password", "secret", "token", "api key", "credential"}
GENERIC_CLICK_TARGETS = {"", "button", "the button", "this", "that", "it", "here", "there"}


def _snapshot_haystack(snapshot: UISnapshotState) -> str:
    labels = [element_label(element) for element in snapshot.elements]
    # Also include element.value separately so typed text in textboxes can be found
    values = [element.value for element in snapshot.elements if element.value and element.value.strip()]
    parts = [snapshot.ocr_text or "", snapshot.screen_summary or "", "\n".join(labels), "\n".join(values)]
    return "\n".join(part for part in parts if part).lower()


def infer_action_intent(goal: UIEngineGoal) -> str:
    tokens = {token for token in re.split(r"[^a-z0-9_@.+-]+", normalize_text(goal.objective)) if token}
    if tokens & OBSERVE_INTENTS and not (tokens & (CLICK_INTENTS | TYPE_INTENTS) or goal.target_text or goal.expected_result):
        return "observe"
    if tokens & TYPE_INTENTS:
        return "type"
    if tokens & CLICK_INTENTS:
        return "click"
    if tokens & FIND_INTENTS:
        return "find"
    if "wait" in tokens:
        return "wait"
    return "click"


def extract_text_to_type(goal: UIEngineGoal) -> str | None:
    if goal.expected_result and infer_action_intent(goal) == "type":
        return goal.expected_result
    objective = goal.objective.strip()
    for pattern in [
        r"(?:type|enter|input|write)\s+['\"]([^'\"]+)['\"]",
        r"(?:type|enter|input|write)\s+(.+)$",
        r"(?:fill|set)\s+.+?\s+(?:with|to)\s+['\"]?(.+?)['\"]?$",
    ]:
        match = re.search(pattern, objective, flags=re.IGNORECASE)
        if match:
            value = match.group(1).strip()
            return value or None
    return None


def is_goal_satisfied(snapshot: UISnapshotState, goal: UIEngineGoal) -> bool:
    if goal.expected_result:
        return normalize_text(goal.expected_result) in _snapshot_haystack(snapshot)
    if infer_action_intent(goal) not in {"find", "wait"}:
        return False
    text = goal.target_text or target_phrase(goal)
    return bool(text and normalize_text(text) in _snapshot_haystack(snapshot))


def should_heal(snapshot: UISnapshotState) -> bool:
    title = (snapshot.active_window.title if snapshot.active_window and snapshot.active_window.title else "").lower()
    if any(hint in title for hint in HEAL_HINTS):
        return True
    for element in snapshot.elements[:80]:
        label = normalize_text(element_label(element))
        raw_type = normalize_text(str(element.raw.get("type", ""))) if element.raw else ""
        if element.role in {"window", "pane"} and any(hint in f"{label} {raw_type}" for hint in HEAL_HINTS):
            return True
    return False


def is_ui_stable_enough(snapshot: UISnapshotState) -> bool:
    if snapshot.fractional_derivative is None and snapshot.stability_confidence <= 0.0:
        return True
    return snapshot.stability_confidence >= 0.35


def _type_candidate_for_element(element: UIElementCU, snapshot: UISnapshotState, goal: UIEngineGoal, text: str) -> UIActionCandidate:
    score = score_element_for_goal(element, goal)
    risk = "medium" if any(hint in normalize_text(text) for hint in SENSITIVE_HINTS) else score.risk
    return UIActionCandidate(
        action_type="type",
        ref_id=element.ref_id,
        snapshot_id=snapshot.snapshot_id,
        text=text,
        reason=score.reason or "type into matched text input",
        confidence=min(1.0, max(score.confidence, 0.55 if element.focused else 0.35)),
        risk=risk,  # type: ignore[arg-type]
        expected_effect="value_changed_or_text_present",
        score_breakdown=score.breakdown,
    )


def _build_click_candidate(element: UIElementCU, snapshot: UISnapshotState, goal: UIEngineGoal) -> UIActionCandidate | None:
    if not is_actionable(element):
        return None
    score = score_element_for_goal(element, goal)
    target = target_phrase(goal)
    text_score = score.breakdown.get("text_similarity", 0.0)
    if target not in GENERIC_CLICK_TARGETS and text_score < 0.45:
        return None
    if score.confidence < 0.22 and not (score.risk in {"high", "critical"} and score.breakdown.get("text_similarity", 0.0) >= 0.75):
        return None
    confidence = max(score.confidence, 0.25) if score.risk in {"high", "critical"} else score.confidence
    return UIActionCandidate(
        action_type="click",
        ref_id=element.ref_id,
        snapshot_id=snapshot.snapshot_id,
        reason=score.reason,
        confidence=confidence,
        risk=score.risk,
        expected_effect="screen_changed_or_focus_changed",
        score_breakdown=score.breakdown,
    )


def should_seek(snapshot: UISnapshotState, goal: UIEngineGoal, candidates: Sequence[UIActionCandidate]) -> bool:
    target = target_phrase(goal)
    if not target:
        return False
    if candidates:
        top = candidates[0]
        top_text_score = top.score_breakdown.get("text_similarity", 0.0)
        if top.confidence >= 0.65 and top_text_score >= 0.35:
            return False
        if top.confidence >= 0.58 and top_text_score >= 0.55:
            return False
    return normalize_text(target) not in _snapshot_haystack(snapshot) or not candidates


def generate_candidates(snapshot: UISnapshotState, context: UIJobContext, goal: UIEngineGoal, budget: UIEngineBudget) -> List[UIActionCandidate]:
    candidates: List[UIActionCandidate] = []
    intent = infer_action_intent(goal)
    if is_goal_satisfied(snapshot, goal):
        return [UIActionCandidate(action_type="noop", snapshot_id=snapshot.snapshot_id, reason="Goal is already satisfied in current snapshot.", confidence=1.0)]
    if intent == "observe":
        return [UIActionCandidate(action_type="observe", snapshot_id=snapshot.snapshot_id, reason="Goal requests an observation of the current UI state.", confidence=1.0)]
    if should_heal(snapshot) and budget.allow_heal:
        candidates.append(UIActionCandidate(action_type="heal", snapshot_id=snapshot.snapshot_id, reason="Possible blocking popup/dialog detected.", confidence=0.82, expected_effect="blocked_popup_removed"))
    if not is_ui_stable_enough(snapshot):
        candidates.append(UIActionCandidate(action_type="wait", snapshot_id=snapshot.snapshot_id, reason="UI physical stability is low; wait before acting.", confidence=0.70, expected_effect="ui_physical_stable"))
    if intent == "type":
        text = extract_text_to_type(goal)
        if text:
            type_candidate_count = 0
            text_inputs = [element for element in snapshot.elements if element.role in TEXT_INPUT_ROLES or "type" in element.actions]
            focused = [element for element in text_inputs if element.focused]
            # Build pool: focused first, then all other textboxes sorted by score
            scored_inputs = []
            for element in text_inputs:
                if is_actionable(element):
                    scored_inputs.append((score_element_for_goal(element, goal).confidence, element))
            scored_inputs.sort(key=lambda x: x[0], reverse=True)

            # Accept element as type target if:
            # (a) it is focused, OR
            # (b) its score >= 0.25 (role match alone gives ~0.18, text_score or nearby_text pushes it over), OR
            # (c) goal explicitly requested target_role=textbox and there is only one textbox candidate
            explicit_textbox_goal = goal.target_role and normalize_text(goal.target_role) in TEXT_INPUT_ROLES
            single_textbox = len(text_inputs) == 1

            seen_refs: set = set()
            # Always include focused textboxes
            for element in focused:
                if element.ref_id not in seen_refs:
                    candidates.append(_type_candidate_for_element(element, snapshot, goal, text))
                    seen_refs.add(element.ref_id)
                    type_candidate_count += 1
            # Include scored textboxes that meet the threshold
            for score_val, element in scored_inputs:
                if element.ref_id in seen_refs:
                    continue
                if score_val >= 0.25 or (explicit_textbox_goal and single_textbox):
                    candidates.append(_type_candidate_for_element(element, snapshot, goal, text))
                    seen_refs.add(element.ref_id)
                    type_candidate_count += 1
            if type_candidate_count == 0:
                candidates.append(UIActionCandidate(action_type="type", snapshot_id=snapshot.snapshot_id, text=text, reason="No textbox candidate found; type into current focus if safe.", confidence=0.32, risk="medium" if any(h in normalize_text(text) for h in SENSITIVE_HINTS) else "low", expected_effect="text_present_or_input_changed"))
    if intent != "type":
        for element in snapshot.elements:
            candidate = _build_click_candidate(element, snapshot, goal)
            if candidate is not None:
                candidates.append(candidate)
    if budget.allow_seek and should_seek(snapshot, goal, candidates):
        top_text_score = candidates[0].score_breakdown.get("text_similarity", 0.0) if candidates else 0.0
        seek_confidence = 0.68 if top_text_score < 0.35 else 0.55
        # Inherit risk from goal target so high-risk seeks require confirmation
        seek_target = normalize_text(goal.target_text or target_phrase(goal))
        seek_risk: str = "high" if any(t in seek_target for t in SENSITIVE_HINTS | {"delete", "remove", "erase", "format", "wipe", "reset"}) else "low"
        candidates.append(UIActionCandidate(action_type="seek", snapshot_id=snapshot.snapshot_id, text=goal.target_text or target_phrase(goal), reason="Target is not visible with high confidence; autonomous seek may find it.", confidence=seek_confidence, risk=seek_risk, expected_effect="target_found"))  # type: ignore[arg-type]
    if snapshot.elements and intent in {"find", "click"} and not any(c.action_type == "seek" for c in candidates):
        target = goal.target_text or target_phrase(goal)
        target_visible = bool(target and normalize_text(target) in _snapshot_haystack(snapshot))
        if target and not target_visible and all(text_similarity(target, element_label(e)) < 0.50 for e in snapshot.elements[:80]):
            # Inherit high risk if target phrase is destructive — requires confirmation before scroll
            scroll_target_norm = normalize_text(target)
            from .scorer import HIGH_RISK_TERMS, CRITICAL_RISK_TERMS
            if any(t in scroll_target_norm for t in CRITICAL_RISK_TERMS):
                scroll_risk = "critical"
            elif any(t in scroll_target_norm for t in HIGH_RISK_TERMS):
                scroll_risk = "high"
            else:
                scroll_risk = "low"
            candidates.append(UIActionCandidate(action_type="scroll", snapshot_id=snapshot.snapshot_id, direction="down", reason="Target may be below the visible area.", confidence=0.30, risk=scroll_risk, expected_effect="screen_changed"))  # type: ignore[arg-type]
    candidates.sort(key=lambda candidate: candidate.confidence, reverse=True)
    return candidates[:20]


def apply_policy_and_sort(candidates: List[UIActionCandidate], mode: UIEngineMode, goal: UIEngineGoal) -> List[UIActionCandidate]:
    if mode == "safe":
        candidates = [candidate for candidate in candidates if candidate.risk == "low" or candidate.action_type in {"noop", "observe", "wait"}] or candidates
    if goal.risk_tolerance == "low":
        candidates.sort(key=lambda candidate: ({"low": 0, "medium": -1, "high": -2, "critical": -3}[candidate.risk], candidate.confidence), reverse=True)
    else:
        candidates.sort(key=lambda candidate: candidate.confidence, reverse=True)
    return candidates


def is_ambiguous(candidates: Sequence[UIActionCandidate]) -> bool:
    actionable = [candidate for candidate in candidates if candidate.action_type in {"click", "type"}]
    if len(actionable) < 2:
        return False
    first, second = actionable[0], actionable[1]
    return first.action_type == second.action_type and first.ref_id != second.ref_id and abs(first.confidence - second.confidence) <= 0.08


def requires_confirmation(candidate: UIActionCandidate, mode: UIEngineMode, medium_requires_confirmation: bool) -> bool:
    if candidate.action_type in {"noop", "observe", "wait"}:
        return False
    if candidate.risk in {"high", "critical"}:
        return True
    return candidate.risk == "medium" and (medium_requires_confirmation or mode == "safe")
