"""Primitive-backed executor for UI Control Engine actions."""
from __future__ import annotations

import time
from typing import Any, Dict, Optional

from ui_computer_use.action_executor import clear_field, click_at, scroll_at, send_key, type_via_clipboard, type_via_keystrokes
from ui_computer_use.element_resolver import element_click_point, resolve_element, validate_target
from ui_computer_use.errors import UIError
from ui_computer_use.healing import run_heal
from ui_computer_use_contract.ui_models import UIClickElementRequest, UIHealRequest, UISeekRequest, UIWaitConditionRequest
from ui_computer_use.safety import check_element_policy
from ui_computer_use.seeker import run_seek
from ui_computer_use.snapshot_store import SNAPSHOT_STORE
from ui_computer_use.validation import validate_click_request
from ui_computer_use.wait_conditions import wait_condition

from .models import ExecutionResult, UIActionCandidate, UIEngineBudget, UIEngineGoal


def _result(
    candidate: UIActionCandidate,
    status: str,
    summary: str,
    *,
    error_code: Optional[str] = None,
    raw_response: Optional[Dict[str, Any]] = None,
    before_snapshot_id: Optional[str] = None,
    after_snapshot_id: Optional[str] = None,
    x: Optional[int] = None,
    y: Optional[int] = None,
    verified_by_primitive: Optional[bool] = None,
) -> ExecutionResult:
    return ExecutionResult(
        candidate=candidate,
        status=status,  # type: ignore[arg-type]
        summary=summary,
        error_code=error_code,
        raw_response=raw_response or {},
        before_snapshot_id=before_snapshot_id,
        after_snapshot_id=after_snapshot_id,
        x=x,
        y=y,
        verified_by_primitive=verified_by_primitive,
    )


def _safe_wait_after(budget: UIEngineBudget) -> float:
    return min(max(budget.action_budget_ms / 1000.0, 0.05), 0.75)


def execute_candidate(job_id: str, candidate: UIActionCandidate, goal: UIEngineGoal, budget: UIEngineBudget) -> ExecutionResult:
    try:
        if candidate.action_type == "noop":
            return _result(candidate, "OK", "No action needed; goal is already satisfied.")
        if candidate.action_type == "observe":
            return _result(candidate, "OK", "Observation requested by planner.")
        if candidate.action_type in {"click", "double_click"}:
            if not candidate.snapshot_id or not candidate.ref_id:
                return _result(candidate, "FAILED", "Click candidate is missing snapshot_id or ref_id.", error_code="INVALID_INPUT")
            snap, element = resolve_element(candidate.snapshot_id, candidate.ref_id)
            policy = check_element_policy(
                element,
                action="double_click" if candidate.action_type == "double_click" else "click",
                process_name=snap.active_window.process_name if snap.active_window else None,
                confirmation_token=None,
                snapshot_id=candidate.snapshot_id,
            )
            if not policy.allowed:
                return _result(candidate, "NEEDS_CONFIRMATION" if policy.needs_confirmation else "FAILED", policy.summary, error_code=policy.error_code, raw_response={"warnings": policy.warnings, "suggested_next": policy.suggested_next}, before_snapshot_id=snap.snapshot_id)
            validate_click_request(
                UIClickElementRequest(
                    job_id=job_id,
                    snapshot_id=candidate.snapshot_id,
                    ref_id=candidate.ref_id,
                    click_type="double" if candidate.action_type == "double_click" else "single",
                    verify=False,
                    require_active_window=True,
                    min_confidence=0.25,
                ),
                snap,
                element,
            )
            x, y = element_click_point(element)
            ok = click_at(x, y, click_type="double" if candidate.action_type == "double_click" else "single")
            time.sleep(_safe_wait_after(budget))
            return _result(candidate, "OK" if ok else "FAILED", f"Clicked {candidate.ref_id} at ({x},{y})." if ok else f"Click failed for {candidate.ref_id}.", error_code=None if ok else "ACTION_TIMEOUT", before_snapshot_id=snap.snapshot_id, x=x, y=y)
        if candidate.action_type == "type":
            if not candidate.text:
                return _result(candidate, "FAILED", "Type candidate is missing text.", error_code="INVALID_INPUT")
            before_snapshot_id = candidate.snapshot_id
            if candidate.snapshot_id and candidate.ref_id:
                snap, element = resolve_element(candidate.snapshot_id, candidate.ref_id)
                before_snapshot_id = snap.snapshot_id
                validate_target(element, require_visible=True, require_enabled=True, min_confidence=0.20)
                if element.role not in ("textbox", "combobox") and "type" not in element.actions:
                    return _result(candidate, "FAILED", f"Element {candidate.ref_id} does not support typing.", error_code="INVALID_INPUT", before_snapshot_id=snap.snapshot_id)
                x, y = element_click_point(element)
                click_at(x, y)
                time.sleep(0.12)
            if any("clear" in constraint.lower() for constraint in goal.constraints):
                clear_field()
                time.sleep(0.05)
            sensitive = candidate.risk in {"medium", "high", "critical"} and any(token in (goal.objective + " " + (candidate.text or "")).lower() for token in ("password", "secret", "token", "api key"))
            ok = type_via_clipboard(candidate.text, sensitive=sensitive, restore_previous=not sensitive)
            if not ok:
                ok = type_via_keystrokes(candidate.text, delay_ms=20)
            time.sleep(_safe_wait_after(budget))
            summary = f"Typed {len(candidate.text)} chars" + (f" into {candidate.ref_id}" if candidate.ref_id else "") + "." if ok else "Text input failed."
            return _result(candidate, "OK" if ok else "FAILED", summary, error_code=None if ok else "INTERNAL_ERROR", raw_response={"chars_count": len(candidate.text), "sensitive": sensitive}, before_snapshot_id=before_snapshot_id)
        if candidate.action_type == "key":
            if not candidate.key:
                return _result(candidate, "FAILED", "Key candidate is missing key.", error_code="INVALID_INPUT")
            ok = send_key(candidate.key)
            time.sleep(_safe_wait_after(budget))
            return _result(candidate, "OK" if ok else "FAILED", f"Sent key {candidate.key}.", error_code=None if ok else "ACTION_TIMEOUT")
        if candidate.action_type == "scroll":
            x = y = None
            if candidate.snapshot_id and candidate.ref_id:
                try:
                    _, element = resolve_element(candidate.snapshot_id, candidate.ref_id)
                    x, y = element_click_point(element)
                except UIError:
                    pass
            ok = scroll_at(x, y, direction=candidate.direction or "down", amount=5)
            time.sleep(_safe_wait_after(budget))
            return _result(candidate, "OK" if ok else "FAILED", f"Scrolled {candidate.direction or 'down'}.", error_code=None if ok else "ACTION_TIMEOUT", x=x, y=y)
        if candidate.action_type == "wait":
            condition = "ui_physical_stable" if candidate.expected_effect == "ui_physical_stable" else "ui_stable"
            resp = wait_condition(UIWaitConditionRequest(job_id=job_id, condition=condition, timeout_ms=min(max(budget.action_budget_ms, 500), 10000), poll_interval_ms=250, mode="active_window", backoff=True))  # type: ignore[arg-type]
            return _result(candidate, "OK" if resp.matched else "FAILED", resp.summary, error_code=resp.error_code, raw_response=resp.model_dump(), after_snapshot_id=resp.snapshot_id, verified_by_primitive=resp.matched)
        if candidate.action_type == "seek":
            resp = run_seek(UISeekRequest(job_id=job_id, target_text=candidate.text or goal.target_text or goal.objective, max_actions=min(max(budget.max_actions, 1), 10), mode="entropy", require_final_snapshot=True))
            return _result(candidate, "OK" if resp.target_found else "FAILED", resp.summary, error_code=resp.error_code, raw_response=resp.model_dump(), after_snapshot_id=resp.final_snapshot_id, verified_by_primitive=resp.target_found)
        if candidate.action_type == "heal":
            snapshot_id = candidate.snapshot_id
            if not snapshot_id:
                latest = SNAPSHOT_STORE.latest_for_job(job_id)
                snapshot_id = latest.snapshot_id if latest else ""
            if not snapshot_id:
                return _result(candidate, "FAILED", "Heal candidate has no snapshot.", error_code="STALE_SNAPSHOT")
            resp = run_heal(UIHealRequest(job_id=job_id, snapshot_id=snapshot_id, max_attempts=3, auto_close=True))
            return _result(candidate, "OK" if resp.status in {"OK", "PARTIAL"} else "FAILED", resp.summary, error_code=resp.error_code, raw_response=resp.model_dump(), before_snapshot_id=snapshot_id, after_snapshot_id=resp.new_snapshot_id, verified_by_primitive=resp.healed)
        return _result(candidate, "FAILED", f"Unsupported action: {candidate.action_type}", error_code="INVALID_INPUT")
    except UIError as exc:
        return _result(candidate, "FAILED", exc.summary, error_code=exc.code)
    except Exception as exc:
        return _result(candidate, "FAILED", f"Action execution failed: {exc}", error_code="INTERNAL_ERROR")
