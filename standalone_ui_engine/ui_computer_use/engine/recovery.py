"""Recovery ladder for failed UI engine actions."""
from __future__ import annotations

from typing import Any, Dict, Optional

from ui_computer_use_contract.ui_models import UISnapshotState
from ui_computer_use.snapshot_store import SNAPSHOT_STORE

from .budgets import make_observe_request
from .context import UI_CONTEXT_STORE, UIJobContext
from .executor import execute_candidate
from .models import ExecutionResult, UIActionCandidate, UIEngineStepRequest
from .scorer import element_label, is_actionable, score_element_for_goal, text_similarity
from .verifier import verify_action


def _observe(job_id: str, req: UIEngineStepRequest, tier: str = "standard") -> UISnapshotState:
    from ui_computer_use.perception import build_observation

    snapshot = build_observation(make_observe_request(job_id, tier, req.goal, req.budget))  # type: ignore[arg-type]
    SNAPSHOT_STORE.put(snapshot)
    UI_CONTEXT_STORE.update_from_snapshot(snapshot)
    return snapshot


def _label_for_original(candidate: UIActionCandidate, before: Optional[UISnapshotState]) -> Optional[str]:
    if candidate.text:
        return candidate.text
    if before and candidate.ref_id:
        element = next((item for item in before.elements if item.ref_id == candidate.ref_id), None)
        if element:
            return element_label(element)
    return None


def _remap_candidate(original: UIActionCandidate, before: Optional[UISnapshotState], fresh: UISnapshotState, req: UIEngineStepRequest) -> Optional[UIActionCandidate]:
    if original.action_type not in {"click", "double_click", "type"}:
        return None
    label = _label_for_original(original, before) or req.goal.target_text
    best = None
    best_score = 0.0
    for element in fresh.elements:
        if not is_actionable(element):
            continue
        if original.action_type == "type" and element.role not in {"textbox", "combobox"} and "type" not in element.actions:
            continue
        score = score_element_for_goal(element, req.goal).confidence
        if label:
            score = max(score, text_similarity(label, element_label(element)))
        if score > best_score:
            best_score = score
            best = element
    # For type actions allow a lower threshold (role match alone contributes ~0.18+)
    min_threshold = 0.25 if original.action_type == "type" else 0.45
    if best is None or best_score < min_threshold:
        return None
    return original.model_copy(update={"snapshot_id": fresh.snapshot_id, "ref_id": best.ref_id, "confidence": max(original.confidence, min(1.0, best_score)), "reason": f"Recovered stable target by remapping {original.ref_id} to {best.ref_id}."})


def recover_after_failure(
    req: UIEngineStepRequest,
    context: UIJobContext,
    result: ExecutionResult,
    verification: Dict[str, Any],
    before_snapshot: Optional[UISnapshotState],
    after_snapshot: Optional[UISnapshotState],
) -> Dict[str, Any]:
    recovery: Dict[str, Any] = {"attempted": False, "recovered": False, "attempts": [], "final_snapshot_id": after_snapshot.snapshot_id if after_snapshot else None, "verification": verification}
    original = result.candidate
    if req.budget.allow_heal:
        snapshot_id = result.after_snapshot_id or (after_snapshot.snapshot_id if after_snapshot else None) or context.latest_snapshot_id or original.snapshot_id
        if snapshot_id:
            recovery["attempted"] = True
            heal_candidate = UIActionCandidate(action_type="heal", snapshot_id=snapshot_id, reason="Recovery: try healing possible blocking popup/dialog.", confidence=0.70, expected_effect="blocked_popup_removed")
            heal_result = execute_candidate(req.job_id, heal_candidate, req.goal, req.budget)
            recovery["attempts"].append({"action": "heal", "status": heal_result.status, "summary": heal_result.summary, "after_snapshot_id": heal_result.after_snapshot_id})
            if heal_result.after_snapshot_id:
                recovery["final_snapshot_id"] = heal_result.after_snapshot_id
                after_snapshot = SNAPSHOT_STORE.get(heal_result.after_snapshot_id) or after_snapshot
    if req.budget.allow_retries and original.action_type in {"click", "double_click", "type"}:
        recovery["attempted"] = True
        fresh = after_snapshot or _observe(req.job_id, req, "standard")
        remapped = _remap_candidate(original, before_snapshot, fresh, req)
        if remapped is not None:
            retry_result = execute_candidate(req.job_id, remapped, req.goal, req.budget)
            retry_after = SNAPSHOT_STORE.get(retry_result.after_snapshot_id) if retry_result.after_snapshot_id else None
            if retry_after is None:
                retry_after = _observe(req.job_id, req, "light")
                retry_result.after_snapshot_id = retry_after.snapshot_id
            retry_verification = verify_action(fresh, retry_after, remapped, req.goal, retry_result)
            recovery["attempts"].append({"action": "retry_remapped", "status": retry_result.status, "summary": retry_result.summary, "candidate": remapped.model_dump(), "verification": retry_verification})
            recovery["final_snapshot_id"] = retry_after.snapshot_id
            recovery["verification"] = retry_verification
            recovery["execution"] = retry_result.model_dump()
            recovery["candidate"] = remapped.model_dump()
            if retry_verification.get("verified"):
                recovery["recovered"] = True
                return recovery
        else:
            recovery["attempts"].append({"action": "retry_remapped", "status": "SKIPPED", "summary": "No stable equivalent target found after reobserve."})
    if req.budget.allow_seek and original.action_type in {"click", "double_click"}:
        target = req.goal.target_text or original.text
        if target:
            recovery["attempted"] = True
            seek_candidate = UIActionCandidate(action_type="seek", text=target, reason="Recovery: seek target after failed action.", confidence=0.55, expected_effect="target_found")
            seek_result = execute_candidate(req.job_id, seek_candidate, req.goal, req.budget)
            recovery["attempts"].append({"action": "seek", "status": seek_result.status, "summary": seek_result.summary, "after_snapshot_id": seek_result.after_snapshot_id})
            if seek_result.status == "OK" and seek_result.after_snapshot_id:
                fresh = SNAPSHOT_STORE.get(seek_result.after_snapshot_id)
                target_ref_id = seek_result.raw_response.get("target_ref_id")
                if fresh is not None and target_ref_id:
                    click_candidate = original.model_copy(update={"snapshot_id": fresh.snapshot_id, "ref_id": target_ref_id, "reason": "Recovery: click target found by seek.", "confidence": max(original.confidence, 0.70)})
                    retry_result = execute_candidate(req.job_id, click_candidate, req.goal, req.budget)
                    retry_after = _observe(req.job_id, req, "light")
                    retry_result.after_snapshot_id = retry_after.snapshot_id
                    retry_verification = verify_action(fresh, retry_after, click_candidate, req.goal, retry_result)
                    recovery["attempts"].append({"action": "click_after_seek", "status": retry_result.status, "summary": retry_result.summary, "candidate": click_candidate.model_dump(), "verification": retry_verification})
                    recovery["final_snapshot_id"] = retry_after.snapshot_id
                    recovery["verification"] = retry_verification
                    recovery["execution"] = retry_result.model_dump()
                    recovery["candidate"] = click_candidate.model_dump()
                    if retry_verification.get("verified"):
                        recovery["recovered"] = True
                        return recovery
    return recovery
