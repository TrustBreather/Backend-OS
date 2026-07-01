"""Observation budget tiers and cache helpers for UI Control Engine."""
from __future__ import annotations

import time
from typing import Optional

from ui_computer_use_contract.ui_models import UIObserveRequest, UISnapshotState

from .models import ObservationTier, UIEngineBudget, UIEngineGoal


def make_observe_request(
    job_id: str,
    tier: ObservationTier,
    goal: Optional[UIEngineGoal] = None,
    budget: Optional[UIEngineBudget] = None,
) -> UIObserveRequest:
    budget = budget or UIEngineBudget()
    include_ocr = budget.allow_ocr
    include_ui_tree = budget.allow_ui_tree
    include_dom = budget.allow_dom
    if tier == "micro":
        return UIObserveRequest(
            job_id=job_id,
            include_ocr=False,
            include_ui_tree=False,
            include_screenshot_artifact=False,
            include_annotated_artifact=False,
            include_browser_dom=False,
            include_physics=False,
            summarize=False,
            interactive_only=True,
            max_elements=20,
            max_ocr_blocks=50,
        )
    if tier == "light":
        return UIObserveRequest(
            job_id=job_id,
            include_ocr=False,
            include_ui_tree=include_ui_tree,
            include_screenshot_artifact=False,
            include_annotated_artifact=False,
            include_browser_dom=False,
            include_physics=True,
            summarize=True,
            interactive_only=True,
            max_elements=120,
            max_ocr_blocks=120,
            min_confidence=0.10,
        )
    if tier == "standard":
        return UIObserveRequest(
            job_id=job_id,
            include_ocr=include_ocr,
            include_ui_tree=include_ui_tree,
            include_screenshot_artifact=False,
            include_annotated_artifact=False,
            include_browser_dom=include_dom,
            include_physics=True,
            summarize=True,
            interactive_only=True,
            max_elements=180,
            max_ocr_blocks=500,
            min_confidence=0.12,
        )
    return UIObserveRequest(
        job_id=job_id,
        include_ocr=include_ocr,
        include_ui_tree=include_ui_tree,
        include_screenshot_artifact=True,
        include_annotated_artifact=True,
        include_browser_dom=include_dom,
        include_physics=True,
        summarize=True,
        include_raw=False,
        interactive_only=False,
        max_elements=500,
        max_ocr_blocks=1000,
        min_confidence=0.05,
    )


def snapshot_age_ms(snapshot: UISnapshotState) -> float:
    return max(0.0, (time.time() - snapshot.created_at) * 1000.0)


def should_reuse_snapshot(
    snapshot: Optional[UISnapshotState],
    action_performed: bool = False,
    max_age_ms: int = 500,
) -> bool:
    if snapshot is None or action_performed:
        return False
    return snapshot_age_ms(snapshot) <= max_age_ms


def choose_initial_observe_tier(goal: Optional[UIEngineGoal], budget: UIEngineBudget) -> ObservationTier:
    if not budget.allow_ocr and not budget.allow_ui_tree:
        return "micro"
    if goal is None:
        return "light"
    objective = goal.objective.lower()
    if goal.target_text or goal.expected_result:
        return "standard"
    if any(word in objective for word in ("read", "find", "text", "ocr", "visible")):
        return "standard"
    return "light"


def next_observe_tier(current: ObservationTier) -> ObservationTier:
    if current == "micro":
        return "light"
    if current == "light":
        return "standard"
    return "heavy"
