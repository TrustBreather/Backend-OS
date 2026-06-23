"""Main orchestration loop for UI Control Engine 0.3."""
from __future__ import annotations

import time
import uuid
from typing import Optional

from ui_computer_use.models import UISnapshotState
from ui_computer_use.snapshot_store import SNAPSHOT_STORE

from .budgets import choose_initial_observe_tier, make_observe_request, should_reuse_snapshot
from .context import UI_CONTEXT_STORE
from .executor import execute_candidate
from .models import ExecutionResult, UIActionCandidate, UIEngineRunRequest, UIEngineRunResponse, UIEngineStepRequest, UIEngineStepResponse
from .planner import apply_policy_and_sort, generate_candidates, is_ambiguous, is_goal_satisfied, requires_confirmation
from .recovery import recover_after_failure
from .summarizer import build_context_frame
from .trace import UI_TRACE_STORE
from .verifier import verify_action


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _observe_snapshot(req: UIEngineStepRequest, tier: Optional[str] = None) -> UISnapshotState:
    from ui_computer_use.perception import build_observation

    observe_tier = tier or choose_initial_observe_tier(req.goal, req.budget)
    snapshot = build_observation(make_observe_request(req.job_id, observe_tier, req.goal, req.budget))  # type: ignore[arg-type]
    SNAPSHOT_STORE.put(snapshot)
    return snapshot


def _resolve_or_observe_snapshot(req: UIEngineStepRequest) -> UISnapshotState:
    if req.snapshot_id:
        snapshot = SNAPSHOT_STORE.get(req.snapshot_id)
        if snapshot is not None:
            return snapshot
    context = UI_CONTEXT_STORE.get_or_create(req.job_id)
    if req.use_existing_context and context.latest_snapshot_id:
        latest = SNAPSHOT_STORE.get(context.latest_snapshot_id)
        if should_reuse_snapshot(latest):
            return latest  # type: ignore[return-value]
    latest_for_job = SNAPSHOT_STORE.latest_for_job(req.job_id)
    if req.use_existing_context and should_reuse_snapshot(latest_for_job):
        return latest_for_job  # type: ignore[return-value]
    return _observe_snapshot(req)


def _resolve_after_snapshot(req: UIEngineStepRequest, result: ExecutionResult, before: UISnapshotState) -> UISnapshotState:
    if result.after_snapshot_id:
        snapshot = SNAPSHOT_STORE.get(result.after_snapshot_id)
        if snapshot is not None:
            return snapshot
    if result.candidate.action_type in {"noop", "observe"}:
        return before
    if req.goal.expected_result or result.candidate.action_type == "type":
        return _observe_snapshot(req, tier="standard")
    return _observe_snapshot(req, tier="light")


def _compact_candidates(candidates: list[UIActionCandidate]) -> list[UIActionCandidate]:
    return candidates[:8]


def _finish_trace(trace_id: str, *, status: str, summary: str, error_code: Optional[str] = None) -> None:
    trace_status = {"AMBIGUOUS": "PARTIAL", "TIMEOUT": "FAILED"}.get(status, status)
    UI_TRACE_STORE.update_trace(trace_id, execution_status=trace_status, error_code=error_code, summary=summary, end=True)  # type: ignore[arg-type]


def _is_observe_only_goal(req: UIEngineStepRequest) -> bool:
    if req.goal.target_text or req.goal.expected_result:
        return False
    objective = req.goal.objective.lower()
    return any(
        hint in objective
        for hint in (
            "observe",
            "inspect",
            "describe",
            "screen state",
            "window state",
            "active window state",
            "what is visible",
        )
    )


def engine_step(req: UIEngineStepRequest) -> UIEngineStepResponse:
    step_id = _new_id("step")
    trace = UI_TRACE_STORE.start_trace(req)
    UI_CONTEXT_STORE.remember_trace(req.job_id, trace.trace_id)
    started_at = time.time()
    try:
        context = UI_CONTEXT_STORE.get_or_create(req.job_id)
        snapshot = _resolve_or_observe_snapshot(req)
        context = UI_CONTEXT_STORE.update_from_snapshot(snapshot)
        UI_TRACE_STORE.update_trace(trace.trace_id, before_snapshot_id=snapshot.snapshot_id)
        context_frame = build_context_frame(req.job_id, snapshot, req.goal)
        if _is_observe_only_goal(req):
            observe = UIActionCandidate(action_type="observe", snapshot_id=snapshot.snapshot_id, reason="Goal only requested observation of current UI state.", confidence=1.0)
            UI_TRACE_STORE.update_trace(trace.trace_id, candidates=[observe], chosen_action=observe, verification={"verified": True, "reason": "Observation completed."}, after_snapshot_id=snapshot.snapshot_id, raw_metrics={"engine_ms": round((time.time() - started_at) * 1000.0, 1)})
            _finish_trace(trace.trace_id, status="OK", summary="Observed active UI state.")
            UI_CONTEXT_STORE.record_result(req.job_id, req.goal, observe, True)
            return UIEngineStepResponse(status="OK", job_id=req.job_id, summary="Observed active UI state.", step_id=step_id, goal=req.goal, action_taken=observe, candidates=[observe], before_snapshot_id=snapshot.snapshot_id, after_snapshot_id=snapshot.snapshot_id, context_frame=context_frame if req.return_context else None, trace_id=trace.trace_id, done=True, suggested_next="continue", suggested_next_action="none")
        if is_goal_satisfied(snapshot, req.goal):
            noop = UIActionCandidate(action_type="noop", snapshot_id=snapshot.snapshot_id, reason="Goal is already satisfied in current snapshot.", confidence=1.0)
            UI_TRACE_STORE.update_trace(trace.trace_id, candidates=[noop], chosen_action=noop, verification={"verified": True, "reason": "Goal already satisfied."}, after_snapshot_id=snapshot.snapshot_id, raw_metrics={"engine_ms": round((time.time() - started_at) * 1000.0, 1)})
            _finish_trace(trace.trace_id, status="OK", summary="Goal already satisfied.")
            UI_CONTEXT_STORE.record_result(req.job_id, req.goal, noop, True)
            return UIEngineStepResponse(status="OK", job_id=req.job_id, summary="Goal already satisfied.", step_id=step_id, goal=req.goal, action_taken=noop, candidates=[noop], before_snapshot_id=snapshot.snapshot_id, after_snapshot_id=snapshot.snapshot_id, context_frame=context_frame if req.return_context else None, trace_id=trace.trace_id, done=True, suggested_next="continue", suggested_next_action="none")
        candidates = apply_policy_and_sort(generate_candidates(snapshot, context, req.goal, req.budget), req.mode, req.goal)
        UI_TRACE_STORE.update_trace(trace.trace_id, candidates=candidates)
        if not candidates:
            verification = {"verified": False, "reason": "Planner found no candidate.", "root_hint": "target_not_found"}
            UI_TRACE_STORE.update_trace(trace.trace_id, verification=verification, raw_metrics={"engine_ms": round((time.time() - started_at) * 1000.0, 1)})
            _finish_trace(trace.trace_id, status="FAILED", summary="No UI action candidate found.", error_code="TARGET_NOT_FOUND")
            UI_CONTEXT_STORE.record_result(req.job_id, req.goal, None, False, "no_candidate")
            return UIEngineStepResponse(status="FAILED", job_id=req.job_id, summary="No UI action candidate found.", error_code="TARGET_NOT_FOUND", suggested_next="Call ui.engine.context, refine target_text, or allow seek.", step_id=step_id, goal=req.goal, candidates=[], before_snapshot_id=snapshot.snapshot_id, context_frame=context_frame if req.return_context else None, trace_id=trace.trace_id, done=False, needs_llm_decision=True, suggested_next_action="refine_goal_or_reobserve")
        if req.mode == "diagnostic" or req.budget.max_actions <= 0:
            summary = "Diagnostic mode: planned candidates without executing."
            _finish_trace(trace.trace_id, status="OK", summary=summary)
            return UIEngineStepResponse(status="OK", job_id=req.job_id, summary=summary, step_id=step_id, goal=req.goal, candidates=_compact_candidates(candidates), before_snapshot_id=snapshot.snapshot_id, context_frame=context_frame if req.return_context else None, trace_id=trace.trace_id, done=False, needs_llm_decision=True, suggested_next_action="choose_candidate_or_run_autonomous")
        if is_ambiguous(candidates) and req.mode in {"assistive", "safe"}:
            summary = "Ambiguous target: multiple candidates have similar scores."
            _finish_trace(trace.trace_id, status="AMBIGUOUS", summary=summary, error_code="AMBIGUOUS_TARGET")
            return UIEngineStepResponse(status="AMBIGUOUS", job_id=req.job_id, summary=summary, error_code="AMBIGUOUS_TARGET", suggested_next="Ask LLM/user to choose a candidate or refine target_text.", step_id=step_id, goal=req.goal, candidates=_compact_candidates(candidates), before_snapshot_id=snapshot.snapshot_id, context_frame=context_frame if req.return_context else None, trace_id=trace.trace_id, done=False, needs_llm_decision=True, suggested_next_action="choose_candidate")
        chosen = candidates[0]
        UI_TRACE_STORE.update_trace(trace.trace_id, chosen_action=chosen)
        if req.mode == "assistive":
            summary = "Assistive mode: suggested the best action without executing."
            _finish_trace(trace.trace_id, status="OK", summary=summary)
            return UIEngineStepResponse(status="OK", job_id=req.job_id, summary=summary, step_id=step_id, goal=req.goal, candidates=_compact_candidates(candidates), before_snapshot_id=snapshot.snapshot_id, context_frame=context_frame if req.return_context else None, trace_id=trace.trace_id, done=False, needs_llm_decision=True, suggested_next_action=f"{chosen.action_type}:{chosen.ref_id or chosen.text or ''}".strip(":"))
        if requires_confirmation(chosen, req.mode, req.require_confirmation_for_medium_risk):
            summary = f"Action requires confirmation because risk={chosen.risk}."
            UI_TRACE_STORE.update_trace(trace.trace_id, verification={"verified": False, "reason": summary, "root_hint": "permission_or_policy"})
            _finish_trace(trace.trace_id, status="NEEDS_CONFIRMATION", summary=summary, error_code="CONFIRMATION_REQUIRED")
            UI_CONTEXT_STORE.record_result(req.job_id, req.goal, chosen, False, "confirmation_required")
            return UIEngineStepResponse(status="NEEDS_CONFIRMATION", job_id=req.job_id, summary=summary, error_code="CONFIRMATION_REQUIRED", suggested_next="Ask for confirmation before using low-level policy token flow.", step_id=step_id, goal=req.goal, candidates=_compact_candidates(candidates), before_snapshot_id=snapshot.snapshot_id, context_frame=context_frame if req.return_context else None, trace_id=trace.trace_id, done=False, needs_llm_decision=True, suggested_next_action="request_confirmation")
        result = execute_candidate(req.job_id, chosen, req.goal, req.budget)
        after_snapshot = _resolve_after_snapshot(req, result, snapshot)
        context = UI_CONTEXT_STORE.update_from_snapshot(after_snapshot)
        verification = verify_action(snapshot, after_snapshot, chosen, req.goal, result)
        recovery = {}
        final_action = chosen
        if not verification.get("verified") and result.status != "NEEDS_CONFIRMATION" and (req.budget.allow_heal or req.budget.allow_retries or req.budget.allow_seek):
            recovery = recover_after_failure(req, context, result, verification, snapshot, after_snapshot)
            if recovery.get("final_snapshot_id"):
                recovered_snapshot = SNAPSHOT_STORE.get(recovery["final_snapshot_id"])
                if recovered_snapshot is not None:
                    after_snapshot = recovered_snapshot
                    UI_CONTEXT_STORE.update_from_snapshot(after_snapshot)
            if recovery.get("verification"):
                verification = recovery["verification"]
            if recovery.get("candidate"):
                final_action = UIActionCandidate(**recovery["candidate"])
        done = bool(verification.get("verified")) or is_goal_satisfied(after_snapshot, req.goal)
        status = "OK" if done else ("NEEDS_CONFIRMATION" if result.status == "NEEDS_CONFIRMATION" else "PARTIAL")
        error_code = None if done else (result.error_code or "VERIFY_FAILED")
        if result.status == "FAILED" and not recovery.get("recovered"):
            status = "FAILED"
            error_code = result.error_code or "INTERNAL_ERROR"
        summary = (f"{result.summary} Verification: {verification.get('reason', 'unknown')}." + (" Recovery succeeded." if recovery.get("recovered") else "")).strip()
        UI_TRACE_STORE.update_trace(trace.trace_id, after_snapshot_id=after_snapshot.snapshot_id, verification=verification, recovery=recovery, raw_metrics={"engine_ms": round((time.time() - started_at) * 1000.0, 1)})
        _finish_trace(trace.trace_id, status=status, summary=summary, error_code=error_code)
        UI_CONTEXT_STORE.record_result(req.job_id, req.goal, final_action, done, None if done else str(error_code))
        return UIEngineStepResponse(status=status, job_id=req.job_id, summary=summary, error_code=error_code, suggested_next="continue" if done else "Call ui.engine.diagnose or retry with refined target_text.", step_id=step_id, goal=req.goal, action_taken=final_action if result.status != "NEEDS_CONFIRMATION" else None, candidates=_compact_candidates(candidates), before_snapshot_id=snapshot.snapshot_id, after_snapshot_id=after_snapshot.snapshot_id, context_frame=context_frame if req.return_context else None, trace_id=trace.trace_id, done=done, needs_llm_decision=status in {"NEEDS_CONFIRMATION", "FAILED", "PARTIAL"}, suggested_next_action="none" if done else "diagnose_or_retry")  # type: ignore[arg-type]
    except Exception as exc:
        summary = f"ui.engine.step failed: {exc}"
        UI_TRACE_STORE.update_trace(trace.trace_id, verification={"verified": False, "reason": summary, "root_hint": "unknown"}, raw_metrics={"engine_ms": round((time.time() - started_at) * 1000.0, 1)})
        _finish_trace(trace.trace_id, status="FAILED", summary=summary, error_code="INTERNAL_ERROR")
        UI_CONTEXT_STORE.record_result(req.job_id, req.goal, None, False, "internal_error")
        return UIEngineStepResponse(status="FAILED", job_id=req.job_id, summary=summary, error_code="INTERNAL_ERROR", suggested_next="Call ui.engine.diagnose or ui.observe.", step_id=step_id, goal=req.goal, trace_id=trace.trace_id, done=False, needs_llm_decision=True, suggested_next_action="diagnose")


def engine_run(req: UIEngineRunRequest) -> UIEngineRunResponse:
    run_id = _new_id("run")
    deadline = time.time() + (req.budget.timeout_ms / 1000.0)
    steps_performed = 0
    actions_performed = 0
    trace_ids: list[str] = []
    action_path: list[UIActionCandidate] = []
    final_snapshot_id: Optional[str] = None
    final_context = None
    last_status = "FAILED"
    last_summary = "No steps performed."
    consecutive_no_progress = 0
    for _ in range(req.budget.max_steps):
        if time.time() >= deadline:
            last_status = "TIMEOUT"
            last_summary = "Engine run budget timed out."
            break
        if actions_performed >= req.budget.max_actions:
            last_status = "PARTIAL"
            last_summary = "Engine run action budget exhausted."
            break
        step = engine_step(UIEngineStepRequest(job_id=req.job_id, goal=req.goal, mode=req.mode, budget=req.budget, use_existing_context=True, require_confirmation_for_medium_risk=True, return_context=False, return_trace=req.return_trace))
        steps_performed += 1
        last_status = step.status
        last_summary = step.summary
        if step.trace_id:
            trace_ids.append(step.trace_id)
            UI_TRACE_STORE.remember_run_trace(run_id, step.trace_id)
        if step.action_taken:
            action_path.append(step.action_taken)
            if step.action_taken.action_type not in {"noop", "observe", "wait"}:
                actions_performed += 1
        if step.after_snapshot_id:
            final_snapshot_id = step.after_snapshot_id
        if step.done:
            latest = SNAPSHOT_STORE.get(final_snapshot_id) if final_snapshot_id else SNAPSHOT_STORE.latest_for_job(req.job_id)
            if latest is not None:
                final_context = build_context_frame(req.job_id, latest, req.goal)
            return UIEngineRunResponse(status="OK", job_id=req.job_id, summary=f"Engine run completed in {steps_performed} step(s).", run_id=run_id, goal=req.goal, done=True, steps_performed=steps_performed, actions_performed=actions_performed, final_snapshot_id=final_snapshot_id, final_context=final_context, trace_ids=trace_ids, action_path=action_path, suggested_next="continue")
        if step.status == "NEEDS_CONFIRMATION":
            break
        if step.status in {"FAILED", "PARTIAL", "AMBIGUOUS"}:
            consecutive_no_progress += 1
        else:
            consecutive_no_progress = 0
        if req.stop_when == "no_progress" and consecutive_no_progress >= 2:
            break
        if consecutive_no_progress >= 3:
            break
    latest = SNAPSHOT_STORE.get(final_snapshot_id) if final_snapshot_id else SNAPSHOT_STORE.latest_for_job(req.job_id)
    if latest is not None:
        final_context = build_context_frame(req.job_id, latest, req.goal)
    status = "TIMEOUT" if last_status == "TIMEOUT" else ("NEEDS_CONFIRMATION" if last_status == "NEEDS_CONFIRMATION" else "PARTIAL")
    summary = f"Engine run stopped with no progress: {last_summary}" if status == "PARTIAL" and consecutive_no_progress else last_summary
    return UIEngineRunResponse(status=status, job_id=req.job_id, summary=summary, error_code="ACTION_TIMEOUT" if status == "TIMEOUT" else None, suggested_next="Call ui.engine.diagnose or refine the goal." if status != "NEEDS_CONFIRMATION" else "Request confirmation.", run_id=run_id, goal=req.goal, done=False, steps_performed=steps_performed, actions_performed=actions_performed, final_snapshot_id=final_snapshot_id, final_context=final_context, trace_ids=trace_ids, action_path=action_path)  # type: ignore[arg-type]
