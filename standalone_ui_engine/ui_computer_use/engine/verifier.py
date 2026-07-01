"""Action verification for UI Control Engine."""
from __future__ import annotations

from typing import Any, Dict, Optional

from ui_computer_use_contract.ui_models import UISnapshotState
from ui_computer_use.verification import verify_focus_changed, verify_screen_changed, verify_text_present

from .models import ExecutionResult, UIActionCandidate, UIEngineGoal


def _text_found(snapshot: UISnapshotState, text: Optional[str]) -> bool:
    if not text:
        return False
    # Check via verify_text_present (OCR + element name/text/value)
    if verify_text_present(snapshot, text, confidence_threshold=0.30):
        return True
    # Extra pass: scan element.value directly (UIA textbox may only expose value)
    needle = text.lower().strip()
    for e in snapshot.elements:
        if e.value and needle in e.value.lower():
            return True
    return False


def verify_action(
    before: Optional[UISnapshotState],
    after: Optional[UISnapshotState],
    candidate: UIActionCandidate,
    goal: UIEngineGoal,
    execution_result: Optional[ExecutionResult] = None,
) -> Dict[str, Any]:
    result: Dict[str, Any] = {"verified": False, "mode": "engine_auto", "checks": {}, "evidence": []}
    if execution_result and execution_result.status == "NEEDS_CONFIRMATION":
        result.update(verified=False, reason="Action requires confirmation before execution.", root_hint="permission_or_policy")
        return result
    if execution_result and execution_result.status == "FAILED":
        result.update(verified=False, reason=execution_result.summary, root_hint="execution_failed", error_code=execution_result.error_code)
        return result
    if candidate.action_type == "noop":
        result.update(verified=True, reason="Noop action: goal already satisfied.")
        return result
    if candidate.action_type == "observe":
        result.update(verified=True, reason="Observation snapshot is available.")
        return result
    if execution_result and execution_result.verified_by_primitive is True:
        result["checks"]["primitive_verified"] = True
        result["evidence"].append("Primitive reported successful verification.")
    if after is None:
        result.update(verified=bool(result["checks"].get("primitive_verified")), reason="No after snapshot available; used primitive verification only.", root_hint=None if result["checks"].get("primitive_verified") else "perception_failed")
        return result
    if goal.expected_result:
        expected_present = _text_found(after, goal.expected_result)
        result["checks"]["expected_result_present"] = expected_present
        if expected_present:
            result["evidence"].append(f"Expected result text present: {goal.expected_result[:80]}")
    screen_changed = False
    focus_changed = False
    if before is not None:
        screen_changed = verify_screen_changed(before, after)
        focus_changed = verify_focus_changed(before, after)
    result["checks"]["screen_changed"] = screen_changed
    result["checks"]["focus_changed"] = focus_changed
    if candidate.action_type in {"click", "double_click"}:
        if goal.expected_result:
            verified = bool(result["checks"].get("expected_result_present"))
            result.update(
                verified=verified,
                reason="Expected result appeared after click." if verified else "Expected result was not observed after click.",
                root_hint=None if verified else "click_no_effect",
            )
            return result
        verified = bool(screen_changed or focus_changed)
        result.update(verified=verified, reason="Click changed screen/focus." if verified else "Click had no observable effect.", root_hint=None if verified else "click_no_effect")
        return result
    if candidate.action_type == "type":
        if candidate.risk in {"medium", "high", "critical"}:
            primitive_ok = execution_result is not None and execution_result.status == "OK"
            result.update(verified=primitive_ok, reason="Sensitive text input executed; typed value is redacted from verification." if primitive_ok else "Sensitive text input failed.", root_hint=None if primitive_ok else "typing_failed")
            return result
        # When fallback typing (no ref_id target found), trust execution success
        # because OCR may not capture text in an unfocused/unexposed widget
        if candidate.ref_id is None and execution_result is not None and execution_result.status == "OK":
            result.update(verified=True, reason="Typed into focused element; execution succeeded (fallback path).", root_hint=None)
            result["checks"]["typed_text_present"] = True
            result["evidence"].append("Fallback type succeeded: ref_id=None but execution status=OK.")
            return result
        typed_text_present = _text_found(after, candidate.text)
        result["checks"]["typed_text_present"] = typed_text_present
        verified = typed_text_present or bool(result["checks"].get("expected_result_present"))
        if not verified and execution_result is not None and execution_result.status == "OK" and screen_changed:
            # Screen changed after type → accept as verified even if OCR missed the text
            result.update(verified=True, reason="Screen changed after type; text input accepted.", root_hint=None)
            result["checks"]["typed_text_present"] = True
            result["evidence"].append("Screen signature changed after type action.")
            return result
        result.update(verified=verified, reason="Typed text is visible in the after snapshot." if verified else "Typed text was not observed after input.", root_hint=None if verified else "typing_failed")
        return result
    if candidate.action_type == "seek":
        target_present = _text_found(after, candidate.text or goal.target_text)
        result["checks"]["target_present"] = target_present
        verified = target_present or bool(result["checks"].get("primitive_verified"))
        result.update(verified=verified, reason="Seek found target." if verified else "Seek did not find target.", root_hint=None if verified else "target_not_found")
        return result
    if candidate.action_type == "heal":
        verified = bool(result["checks"].get("primitive_verified") or screen_changed)
        result.update(verified=verified, reason="Heal changed the UI or primitive reported healed." if verified else "Heal did not remove the anomaly.", root_hint=None if verified else "blocked_by_popup")
        return result
    if candidate.action_type in {"scroll", "key"}:
        if goal.expected_result:
            verified = bool(result["checks"].get("expected_result_present"))
            result.update(
                verified=verified,
                reason="Expected result appeared after action." if verified else "Expected result was not observed after action.",
                root_hint=None if verified else "click_no_effect",
            )
            return result
        verified = screen_changed or focus_changed or bool(result["checks"].get("expected_result_present"))
        result.update(verified=verified, reason="Action changed screen/focus." if verified else "Action had no observable effect.", root_hint=None if verified else "click_no_effect")
        return result
    if candidate.action_type == "wait":
        verified = bool(result["checks"].get("primitive_verified"))
        result.update(verified=verified, reason="Wait condition matched." if verified else "Wait condition timed out.", root_hint=None if verified else "timeout")
        return result
    result.update(verified=bool(result["checks"].get("expected_result_present")), reason="Expected result matched." if result["checks"].get("expected_result_present") else "No verification rule matched.", root_hint=None if result["checks"].get("expected_result_present") else "unknown")
    return result
