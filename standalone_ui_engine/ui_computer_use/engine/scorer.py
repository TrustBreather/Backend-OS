"""Deterministic ranking heuristics for UI Control Engine."""
from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Dict, Iterable, Optional, Set

from ui_computer_use_contract.ui_models import UIElementCU

from .models import UIActionRisk, UIEngineGoal

INTERACTIVE_ROLES: Set[str] = {"button", "checkbox", "radio", "combobox", "listitem", "menuitem", "tabitem", "link", "textbox", "slider", "scrollbar"}
KNOWN_ROLES: Set[str] = {
    "window", "button", "textbox", "checkbox", "radio", "combobox", "list", "listitem",
    "menu", "menuitem", "tab", "tabitem", "link", "label", "image", "icon", "table",
    "cell", "row", "column", "slider", "scrollbar", "document", "pane", "toolbar", "unknown",
}
TEXT_INPUT_ROLES: Set[str] = {"textbox", "combobox"}
CLICK_INTENTS = {"click", "open", "press", "select", "choose", "save", "ok", "confirm", "submit"}
TYPE_INTENTS = {"type", "enter", "input", "fill", "write", "set"}
FIND_INTENTS = {"find", "show", "locate", "look", "see"}
OBSERVE_INTENTS = {"observe", "inspect", "describe", "summarize"}
HIGH_RISK_TERMS = {"delete", "remove", "erase", "format", "send", "submit", "purchase", "buy", "pay", "transfer", "install", "uninstall", "reset", "wipe", "confirm", "accept", "password", "token", "api key", "secret"}
CRITICAL_RISK_TERMS = {"format", "wipe", "transfer", "purchase", "pay", "password", "token", "api key"}


@dataclass
class ElementScore:
    confidence: float
    risk: UIActionRisk
    reason: str
    breakdown: Dict[str, float]


def normalize_text(value: Optional[str]) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().lower())


def tokenize(value: str) -> Set[str]:
    return {token for token in re.split(r"[^a-z0-9_@.+-]+", normalize_text(value)) if token}


def element_label(element: UIElementCU) -> str:
    direct = element.name or element.text or element.value or element.description
    if direct:
        return direct
    if element.nearby_text:
        return " ".join(text for text in element.nearby_text if text)
    return ""


def _strip_goal_verbs(text: str) -> str:
    text = normalize_text(text)
    return re.sub(r"^(please\s+)?(click|open|press|select|choose|find|show|locate|observe|inspect|describe|summarize|type|enter|input|fill|write|set)\s+", "", text).strip()


def target_phrase(goal: UIEngineGoal) -> str:
    if goal.target_text:
        return normalize_text(goal.target_text)
    quoted = re.findall(r"['\"]([^'\"]+)['\"]", goal.objective)
    if quoted:
        return normalize_text(quoted[0])
    return _strip_goal_verbs(goal.objective)


def text_similarity(left: str, right: str) -> float:
    left_n = normalize_text(left)
    right_n = normalize_text(right)
    if not left_n and not right_n:
        return 1.0
    if not left_n or not right_n:
        return 0.0
    if left_n == right_n:
        return 1.0
    if left_n in right_n or right_n in left_n:
        return 0.92
    left_tokens = tokenize(left_n)
    right_tokens = tokenize(right_n)
    token_score = 0.0
    if left_tokens and right_tokens:
        token_score = len(left_tokens & right_tokens) / float(max(len(left_tokens), len(right_tokens)))
    return max(token_score, SequenceMatcher(None, left_n, right_n).ratio() * 0.85)


def infer_goal_role(goal: UIEngineGoal) -> Optional[str]:
    if goal.target_role:
        return normalize_text(goal.target_role)
    tokens = tokenize(goal.objective)
    if tokens & TYPE_INTENTS:
        return "textbox"
    if "dropdown" in tokens or "combo" in tokens:
        return "combobox"
    if tokens & CLICK_INTENTS:
        return "button"
    return None


def role_match(element: UIElementCU, goal: UIEngineGoal) -> float:
    expected = infer_goal_role(goal)
    if not expected:
        return 0.0
    role = normalize_text(str(element.role))
    if role == expected:
        return 1.0
    if expected == "button" and role in {"menuitem", "tabitem", "link", "listitem"}:
        return 0.65
    if expected == "textbox" and role in TEXT_INPUT_ROLES:
        return 0.9
    return 0.0


def is_actionable(element: UIElementCU) -> bool:
    if not element.ref_id or element.visible is False or element.enabled is False:
        return False
    if element.get_center() is None and element.rect is None:
        return False
    return bool(element.actions) or str(element.role) in INTERACTIVE_ROLES


def geometry_quality(element: UIElementCU) -> float:
    if not element.rect:
        return 0.35 if element.center else 0.0
    width = max(0, element.rect.width)
    height = max(0, element.rect.height)
    if width <= 0 or height <= 0:
        return 0.0
    area = width * height
    if area < 9:
        return 0.2
    if width > 3000 or height > 2000:
        return 0.35
    return 1.0


def actionability_score(element: UIElementCU) -> float:
    score = 0.0
    if element.visible is not False:
        score += 0.35
    if element.enabled is not False:
        score += 0.35
    if element.actions or str(element.role) in INTERACTIVE_ROLES:
        score += 0.30
    return min(1.0, score)


def risk_for_element(element: UIElementCU, goal: UIEngineGoal) -> UIActionRisk:
    label = normalize_text(f"{element_label(element)} {goal.objective}")
    if element.risk_hint == "critical" or any(term in label for term in CRITICAL_RISK_TERMS):
        return "critical"
    if element.risk_hint == "high" or element.is_destructive or any(term in label for term in HIGH_RISK_TERMS):
        return "high"
    if element.risk_hint == "medium" or element.is_sensitive:
        return "medium"
    return "low"


def risk_penalty(risk: UIActionRisk) -> float:
    return {"low": 0.0, "medium": 0.12, "high": 0.45, "critical": 0.75}[risk]


def source_confidence(element: UIElementCU) -> float:
    score = float(element.confidence or 0.0)
    if "uia" in element.source or "dom" in element.source or "cdp" in element.source:
        score = max(score, 0.72)
    if "ocr" in element.source and not ({"uia", "dom", "cdp"} & set(element.source)):
        score = max(score, 0.50)
    return min(1.0, max(0.0, score))


def score_element_for_goal(element: UIElementCU, goal: UIEngineGoal) -> ElementScore:
    text_score = text_similarity(target_phrase(goal), element_label(element))
    role_score = role_match(element, goal)
    action_score = actionability_score(element)
    geometry_score = geometry_quality(element)
    confidence_score = source_confidence(element)
    focus_score = 1.0 if element.focused else 0.0
    risk = risk_for_element(element, goal)
    penalty = risk_penalty(risk)
    score = 0.42 * text_score + 0.18 * role_score + 0.16 * action_score + 0.10 * geometry_score + 0.10 * confidence_score + 0.04 * focus_score - penalty
    confidence = max(0.0, min(1.0, score))
    reason_parts = []
    if text_score >= 0.75:
        reason_parts.append("strong text match")
    elif text_score >= 0.35:
        reason_parts.append("partial text match")
    if role_score >= 0.65:
        reason_parts.append("role matches goal")
    if focus_score:
        reason_parts.append("focused")
    if risk != "low":
        reason_parts.append(f"{risk} risk")
    return ElementScore(
        confidence=confidence,
        risk=risk,
        reason=", ".join(reason_parts) or "ranked by deterministic UI heuristics",
        breakdown={
            "text_similarity": round(text_score, 4),
            "role_match": round(role_score, 4),
            "actionability": round(action_score, 4),
            "geometry": round(geometry_score, 4),
            "source_confidence": round(confidence_score, 4),
            "focus": round(focus_score, 4),
            "risk_penalty": round(penalty, 4),
            "total": round(confidence, 4),
        },
    )


def score_label_against_goal(label: str, role: str, goal: UIEngineGoal) -> float:
    safe_role = role if role in KNOWN_ROLES else "unknown"
    pseudo = UIElementCU(ref_id="candidate", role=safe_role, name=label, confidence=0.8, visible=True, enabled=True, center=[0, 0], actions=["click"])  # type: ignore[arg-type]
    return score_element_for_goal(pseudo, goal).confidence


def has_intent(goal: UIEngineGoal, intents: Iterable[str]) -> bool:
    return bool(tokenize(goal.objective) & set(intents))
