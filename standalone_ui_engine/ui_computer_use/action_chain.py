"""
Atomic action chain executor.

Chains are preflighted before the first input event so high-risk UI state is
blocked before partial execution.
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional, Tuple

from .action_executor import click_at, mouse_down, mouse_up, move_mouse, send_hotkey, send_key
from .errors import UIError
from .models import UIActionChainRequest, UIActionChainResponse, UIActionChainStep, UIElementCU
from .safety import check_element_policy
from .snapshot_store import SNAPSHOT_STORE
from .surface_engine import element_relative_point
from .validation import validate_window_target


def run_action_chain(req: UIActionChainRequest) -> UIActionChainResponse:
    snap = SNAPSHOT_STORE.get(req.snapshot_id)
    if snap is None:
        return UIActionChainResponse(
            status="FAILED",
            job_id=req.job_id,
            snapshot_id=req.snapshot_id,
            summary=f"Snapshot '{req.snapshot_id}' not found or expired. Call ui.observe.",
            error_code="STALE_SNAPSHOT",
            suggested_next="call_ui_observe",
            steps_total=len(req.steps),
        )

    preflight = _preflight(req, snap)
    if preflight is not None:
        return preflight

    trace: List[Dict] = []
    current_xy: Optional[Tuple[int, int]] = None
    started_at = time.time()

    if req.dry_run:
        for idx, step in enumerate(req.steps, start=1):
            xy = _resolve_step_point(step, snap, current_xy)
            if xy:
                current_xy = xy
            trace.append(_trace_step(idx, step, "DRY_RUN", xy, None))
        return UIActionChainResponse(
            status="OK",
            job_id=req.job_id,
            snapshot_id=req.snapshot_id,
            dry_run=True,
            executed=False,
            steps_total=len(req.steps),
            steps_executed=0,
            trace=trace,
            summary=f"Dry run: resolved {len(req.steps)} action_chain steps.",
            suggested_next="Call again with dry_run=false to execute.",
        )

    for idx, step in enumerate(req.steps, start=1):
        elapsed_ms = int((time.time() - started_at) * 1000)
        if elapsed_ms > req.timeout_ms:
            return UIActionChainResponse(
                status="TIMEOUT",
                job_id=req.job_id,
                snapshot_id=req.snapshot_id,
                executed=False,
                steps_total=len(req.steps),
                steps_executed=idx - 1,
                trace=trace,
                summary=f"action_chain timed out after {elapsed_ms}ms.",
                error_code="ACTION_TIMEOUT",
                suggested_next="call_ui_observe_and_decide_next_step",
            )

        try:
            xy = _resolve_step_point(step, snap, current_xy)
            ok = _execute_step(step, xy, req)
            if xy:
                current_xy = xy
            trace.append(_trace_step(idx, step, "OK" if ok else "FAILED", xy, None))
            if not ok:
                return UIActionChainResponse(
                    status="FAILED",
                    job_id=req.job_id,
                    snapshot_id=req.snapshot_id,
                    executed=False,
                    steps_total=len(req.steps),
                    steps_executed=idx - 1,
                    trace=trace,
                    summary=f"action_chain failed at step {idx} ({step.op}).",
                    error_code="INTERNAL_ERROR",
                    suggested_next="call_ui_observe_and_decide_next_step",
                )
        except UIError as exc:
            trace.append(_trace_step(idx, step, "FAILED", None, exc.summary))
            return UIActionChainResponse(
                status="FAILED",
                job_id=req.job_id,
                snapshot_id=req.snapshot_id,
                executed=False,
                steps_total=len(req.steps),
                steps_executed=idx - 1,
                trace=trace,
                summary=exc.summary,
                error_code=exc.code,
                suggested_next=exc.suggested_next,
            )

    return UIActionChainResponse(
        status="OK",
        job_id=req.job_id,
        snapshot_id=req.snapshot_id,
        executed=True,
        steps_total=len(req.steps),
        steps_executed=len(req.steps),
        trace=trace,
        summary=f"Executed action_chain with {len(req.steps)} steps.",
        suggested_next="Call ui.observe or ui.verify if more state is needed.",
    )


def _preflight(req: UIActionChainRequest, snap) -> Optional[UIActionChainResponse]:
    try:
        validate_window_target(req, snap)
    except UIError as exc:
        return UIActionChainResponse(
            status="FAILED",
            job_id=req.job_id,
            snapshot_id=req.snapshot_id,
            executed=False,
            steps_total=len(req.steps),
            summary=exc.summary,
            error_code=exc.code,
            suggested_next=exc.suggested_next,
        )

    first_high_risk: Optional[UIElementCU] = None
    warnings: List[str] = []
    for step in req.steps:
        if step.ref_id:
            element = _find_element(snap, step.ref_id)
            policy = check_element_policy(
                element,
                action="action_chain",
                process_name=snap.active_window.process_name if snap.active_window else None,
                window_title=snap.active_window.title if snap.active_window else None,
                confirmation_token=None,
                snapshot_id=req.snapshot_id,
            )
            if not policy.allowed and policy.error_code == "CONFIRMATION_REQUIRED":
                first_high_risk = first_high_risk or element
                warnings.extend(policy.warnings)
            elif not policy.allowed:
                return UIActionChainResponse(
                    status="FAILED",
                    job_id=req.job_id,
                    snapshot_id=req.snapshot_id,
                    executed=False,
                    steps_total=len(req.steps),
                    summary=policy.summary,
                    error_code=policy.error_code,
                    suggested_next=policy.suggested_next,
                    warnings=policy.warnings,
                )

    if first_high_risk and not req.confirmation_token:
        label = first_high_risk.display_label()
        return UIActionChainResponse(
            status="NEEDS_CONFIRMATION",
            job_id=req.job_id,
            snapshot_id=req.snapshot_id,
            executed=False,
            steps_total=len(req.steps),
            summary=f"action_chain touches high-risk element '{label}' and requires confirmation.",
            error_code="CONFIRMATION_REQUIRED",
            suggested_next="call_policy_check",
            warnings=warnings or [f"Element risk_hint={first_high_risk.risk_hint}"],
        )

    if first_high_risk and req.confirmation_token:
        policy = check_element_policy(
            first_high_risk,
            action="action_chain",
            process_name=snap.active_window.process_name if snap.active_window else None,
            window_title=snap.active_window.title if snap.active_window else None,
            confirmation_token=req.confirmation_token,
            snapshot_id=req.snapshot_id,
        )
        if not policy.allowed:
            return UIActionChainResponse(
                status="FAILED",
                job_id=req.job_id,
                snapshot_id=req.snapshot_id,
                executed=False,
                steps_total=len(req.steps),
                summary=policy.summary,
                error_code=policy.error_code,
                suggested_next=policy.suggested_next,
                warnings=policy.warnings,
            )
    return None


def _find_element(snap, ref_id: str) -> UIElementCU:
    for element in snap.elements:
        if element.ref_id == ref_id:
            return element
    raise UIError("TARGET_NOT_FOUND", f"Element '{ref_id}' not found in snapshot '{snap.snapshot_id}'.")


def _resolve_step_point(
    step: UIActionChainStep,
    snap,
    fallback_xy: Optional[Tuple[int, int]],
) -> Optional[Tuple[int, int]]:
    if step.ref_id:
        element = _find_element(snap, step.ref_id)
        rx = 0.5 if step.rx is None else step.rx
        ry = 0.5 if step.ry is None else step.ry
        return element_relative_point(element, rx, ry)
    if step.op in {"move_to", "mouse_down", "mouse_up", "click", "double_click", "right_click"}:
        if fallback_xy is None:
            raise UIError("INVALID_INPUT", f"Step '{step.op}' needs ref_id or a previous pointer position.")
        return fallback_xy
    return None


def _step_move_duration_ms(step: UIActionChainStep, req: UIActionChainRequest) -> int:
    if step.move_duration_ms is not None:
        return step.move_duration_ms
    if step.duration_ms:
        return step.duration_ms
    return req.default_move_duration_ms


def _step_settle_ms(step: UIActionChainStep, req: UIActionChainRequest) -> int:
    return step.settle_ms if step.settle_ms is not None else req.settle_ms


def _execute_step(
    step: UIActionChainStep,
    xy: Optional[Tuple[int, int]],
    req: UIActionChainRequest,
) -> bool:
    if step.op == "wait":
        time.sleep((step.wait_ms or step.duration_ms) / 1000.0)
        return True
    if step.op == "key":
        if not step.key:
            raise UIError("INVALID_INPUT", "key step requires 'key'.")
        return send_key(step.key)
    if step.op == "hotkey":
        keys = step.keys or ([step.key] if step.key else [])
        if not keys:
            raise UIError("INVALID_INPUT", "hotkey step requires 'keys'.")
        return send_hotkey(*keys)
    if xy is None:
        raise UIError("INVALID_INPUT", f"Step '{step.op}' requires a resolved pointer position.")

    x, y = xy
    move_duration_ms = _step_move_duration_ms(step, req)
    settle_ms = _step_settle_ms(step, req)
    if step.op == "move_to":
        move_mouse(x, y, duration_ms=move_duration_ms, motion_profile=req.motion_profile)
        if settle_ms:
            time.sleep(settle_ms / 1000.0)
        return True
    if step.op == "mouse_down":
        return mouse_down(
            x,
            y,
            button=step.button,
            move_duration_ms=move_duration_ms,
            settle_ms=settle_ms,
            motion_profile=req.motion_profile,
        )
    if step.op == "mouse_up":
        return mouse_up(
            x,
            y,
            button=step.button,
            move_duration_ms=move_duration_ms,
            settle_ms=settle_ms,
            motion_profile=req.motion_profile,
        )
    if step.op == "click":
        return click_at(
            x,
            y,
            button=step.button,
            click_type="single",
            move_duration_ms=move_duration_ms,
            settle_ms=settle_ms,
            motion_profile=req.motion_profile,
        )
    if step.op == "double_click":
        return click_at(
            x,
            y,
            button=step.button,
            click_type="double",
            move_duration_ms=move_duration_ms,
            settle_ms=settle_ms,
            motion_profile=req.motion_profile,
        )
    if step.op == "right_click":
        return click_at(
            x,
            y,
            button="right",
            click_type="single",
            move_duration_ms=move_duration_ms,
            settle_ms=settle_ms,
            motion_profile=req.motion_profile,
        )
    raise UIError("INVALID_INPUT", f"Unsupported action_chain op '{step.op}'.")


def _trace_step(index: int, step: UIActionChainStep, status: str, xy, error: Optional[str]) -> Dict:
    return {
        "index": index,
        "op": step.op,
        "ref_id": step.ref_id,
        "rx": step.rx,
        "ry": step.ry,
        "x": xy[0] if xy else None,
        "y": xy[1] if xy else None,
        "duration_ms": step.duration_ms,
        "move_duration_ms": step.move_duration_ms,
        "settle_ms": step.settle_ms,
        "status": status,
        "error": error,
    }
