"""Root-cause diagnostics for UI Control Engine failures."""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from ui_computer_use.snapshot_store import SNAPSHOT_STORE

from .context import UI_CONTEXT_STORE
from .models import DiagnosisRootCause, UIActionTrace, UIEngineDiagnoseRequest, UIEngineDiagnoseResponse
from .trace import UI_TRACE_STORE

ERROR_TO_ROOT: Dict[str, DiagnosisRootCause] = {
    "TARGET_NOT_FOUND": "target_not_found",
    "AMBIGUOUS_TARGET": "ambiguous_target",
    "STALE_SNAPSHOT": "stale_snapshot",
    "WINDOW_NOT_ACTIVE": "window_changed",
    "ACTION_BLOCKED_BY_POLICY": "permission_or_policy",
    "CONFIRMATION_REQUIRED": "permission_or_policy",
    "OCR_UNAVAILABLE": "perception_failed",
    "UI_TREE_UNAVAILABLE": "perception_failed",
    "ACTION_TIMEOUT": "timeout",
    "VERIFY_FAILED": "click_no_effect",
    "RECOVERY_FAILED": "blocked_by_popup",
    "INTERNAL_ERROR": "unknown",
}


def _from_symptom(symptom: Optional[str]) -> Optional[DiagnosisRootCause]:
    if not symptom:
        return None
    lowered = symptom.lower()
    if "stale" in lowered:
        return "stale_snapshot"
    if "popup" in lowered or "blocked" in lowered or "modal" in lowered:
        return "blocked_by_popup"
    if "not found" in lowered or "missing" in lowered:
        return "target_not_found"
    if "ambiguous" in lowered:
        return "ambiguous_target"
    if "timeout" in lowered:
        return "timeout"
    return None


def diagnose_trace_record(trace: Optional[UIActionTrace]) -> Tuple[DiagnosisRootCause, List[str], List[str], Optional[str]]:
    evidence: List[str] = []
    fixes: List[str] = []
    safe_next_tool: Optional[str] = None
    if trace is None:
        return "unknown", ["No trace was found for the requested job/trace_id."], ["Run ui.engine.step, then call ui.engine.debug_trace or ui.engine.diagnose."], "ui.engine.step"
    evidence.append(f"trace_id={trace.trace_id}")
    evidence.append(f"execution_status={trace.execution_status}")
    root: DiagnosisRootCause = ERROR_TO_ROOT.get(trace.error_code or "", "unknown")
    if trace.error_code:
        evidence.append(f"error_code={trace.error_code}")
    if trace.execution_status == "NEEDS_CONFIRMATION":
        root = "permission_or_policy"
    if trace.chosen_action:
        evidence.append(f"chosen_action={trace.chosen_action.action_type}")
        if trace.chosen_action.ref_id:
            evidence.append(f"ref_id={trace.chosen_action.ref_id}")
        if trace.chosen_action.risk in {"high", "critical"}:
            root = "permission_or_policy"
    verification = trace.verification or {}
    if verification.get("verified") is False:
        root_hint = verification.get("root_hint")
        if root_hint in ERROR_TO_ROOT.values():
            root = root_hint  # type: ignore[assignment]
        elif trace.chosen_action and trace.chosen_action.action_type in {"click", "double_click"}:
            root = "click_no_effect"
        elif trace.chosen_action and trace.chosen_action.action_type == "type":
            root = "typing_failed"
        evidence.append(f"verification={verification.get('reason', 'failed')}")
    if trace.recovery:
        evidence.append(f"recovery_attempted={trace.recovery.get('attempted')}")
        evidence.append(f"recovery_recovered={trace.recovery.get('recovered')}")
        if trace.recovery.get("attempted") and not trace.recovery.get("recovered") and root == "unknown":
            root = "blocked_by_popup"
    if root == "stale_snapshot":
        fixes.extend(["Call ui.engine.step without snapshot_id so it reobserves.", "Avoid reusing old ref_id values across snapshots."])
        safe_next_tool = "ui.engine.step"
    elif root == "target_not_found":
        fixes.extend(["Reobserve at heavy tier or use a more specific target_text.", "Use ui.engine.context to inspect compact candidates."])
        safe_next_tool = "ui.engine.context"
    elif root == "ambiguous_target":
        fixes.extend(["Ask the LLM/user to choose between candidate ref_ids.", "Add target_role, nearby label, or expected_result."])
        safe_next_tool = "ui.engine.context"
    elif root == "click_no_effect":
        fixes.extend(["Reobserve and retry a remapped stable element.", "If a popup is visible, run ui.engine.step with heal enabled."])
        safe_next_tool = "ui.engine.step"
    elif root == "typing_failed":
        fixes.extend(["Focus a textbox candidate first.", "Use target_role='textbox' and provide expected_result for verification."])
        safe_next_tool = "ui.engine.step"
    elif root == "blocked_by_popup":
        fixes.extend(["Run ui.engine.step or ui.heal to close the blocking popup if safe.", "Ask for manual confirmation if no safe close candidate exists."])
        safe_next_tool = "ui.engine.step"
    elif root == "permission_or_policy":
        fixes.extend(["Do not auto-execute this action.", "Request user confirmation before proceeding."])
        safe_next_tool = "ui.policy.check"
    elif root == "perception_failed":
        fixes.extend(["Retry observe with OCR/UIA enabled.", "If one perception backend failed, use the other backend as fallback."])
        safe_next_tool = "ui.observe"
    elif root == "timeout":
        fixes.extend(["Increase timeout_ms or wait for ui_stable before acting.", "Call ui.engine.step again after the UI finishes loading."])
        safe_next_tool = "ui.engine.step"
    else:
        fixes.append("Call ui.engine.debug_trace for full decision and verification details.")
        safe_next_tool = "ui.engine.debug_trace"
    return root, evidence, fixes, safe_next_tool


def diagnose_engine(req: UIEngineDiagnoseRequest) -> UIEngineDiagnoseResponse:
    trace = UI_TRACE_STORE.get(req.trace_id) if req.trace_id else UI_TRACE_STORE.latest_for_job(req.job_id)
    root, evidence, fixes, safe_next_tool = diagnose_trace_record(trace)
    symptom_root = _from_symptom(req.symptom)
    if symptom_root is not None and root == "unknown":
        root = symptom_root
        evidence.append(f"symptom={req.symptom}")
    snapshot_id = req.snapshot_id or (trace.after_snapshot_id if trace else None)
    if snapshot_id:
        snapshot = SNAPSHOT_STORE.get(snapshot_id)
        if snapshot is None:
            root = "stale_snapshot"
            evidence.append(f"snapshot_missing_or_expired={snapshot_id}")
            fixes.append("Refresh with ui.engine.step or ui.observe.")
        elif not snapshot.elements and not snapshot.ocr_text:
            root = "perception_failed"
            evidence.append("Snapshot has no UI elements and no OCR text.")
        else:
            evidence.append(f"snapshot_id={snapshot.snapshot_id}")
            evidence.append(f"snapshot_elements={len(snapshot.elements)}")
    context = UI_CONTEXT_STORE.get(req.job_id)
    if context is not None:
        evidence.append(f"consecutive_failures={context.consecutive_failures}")
    return UIEngineDiagnoseResponse(
        status="OK",
        job_id=req.job_id,
        summary=f"Diagnosis root cause: {root}.",
        root_cause=root,
        evidence=evidence,
        recommended_fix=list(dict.fromkeys(fixes)),
        safe_next_tool=safe_next_tool,
        suggested_next=safe_next_tool,
    )
