"""
Connector Entrypoint Adapter - Bridge between new signature (ctx, req) and existing runtime

Plan Format Versions:
- New format (PCP v1): {"type": "run_command", "command": "...", ...}
- Legacy format: {"kind": "cmd_run", "spec": {"command": "...", ...}}

Adapter converts new format (type) → legacy format (kind/spec) for backward compatibility.
Future runtime versions will support new format natively, eliminating the need for conversion.
"""
from typing import Dict, Any, Optional, List
import logging
import datetime


def adapt_entrypoint_to_runtime(
    entrypoint_func,
    ctx: Dict[str, Any],
    req: Dict[str, Any],
    manifest: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Adapt connector entrypoint with new signature (ctx, req) to work with existing runtime
    
    Args:
        entrypoint_func: Function with signature action(ctx, req) -> dict
        ctx: Context dictionary
        req: Request dictionary
        manifest: Manifest dictionary (for backward compatibility)
    
    Returns:
        Result dictionary compatible with existing runtime
    """
    # Ensure ctx has required fields
    if "now_iso" not in ctx:
        ctx["now_iso"] = datetime.datetime.utcnow().isoformat()
    
    if "logger" not in ctx:
        ctx["logger"] = logging.getLogger(f"connector.{manifest.get('id', 'unknown')}")
    
    # Call entrypoint with new signature
    try:
        result = entrypoint_func(ctx, req)
    except Exception as e:
        ctx.get("logger", logging.getLogger("connector")).error(f"Entrypoint error: {e}", exc_info=True)
        return {
            "status": "FAILED",
            "summary": f"Entrypoint execution failed: {e}",
            "error_code": "CONNECTOR_ENTRYPOINT_ERROR",
            "plan": [],
            "output": {},
            "artifacts": [],
            "evidence": {},
            "suggested_next": "ask_user",
            "requires_network": False,
        }
    
    # Defensive: connector must return a dict
    if not isinstance(result, dict):
        return {
            "status": "FAILED",
            "summary": f"Entrypoint returned non-dict: {type(result)}",
            "error_code": "INVALID_CONNECTOR_RESPONSE",
            "plan": [],
            "output": {},
            "artifacts": [],
            "evidence": {},
            "suggested_next": "ask_user",
            "requires_network": False,
        }
    
    # Ensure result has all required fields
    if "plan" not in result:
        result["plan"] = []
    
    if "output" not in result:
        result["output"] = {}
    
    if "artifacts" not in result:
        result["artifacts"] = []
    
    if "evidence" not in result:
        result["evidence"] = {}
    
    # P0: enforce stable response contract even on success (plan-only connectors)
    if "status" not in result:
        result["status"] = "OK"
    if "summary" not in result:
        verb_id = req.get("verb_id", "unknown")
        result["summary"] = f"Plan generated (connector={manifest.get('id','unknown')}, verb_id={verb_id})"
    if "error_code" not in result:
        result["error_code"] = None
    if "requires_network" not in result:
        result["requires_network"] = False
    
    if "suggested_next" not in result:
        result["suggested_next"] = "continue"
    
    # Convert plan steps to format expected by existing runtime
    # Plan format versions:
    # - v2 (new): {"type": "run_command", "command": "...", ...}
    # - v1 (legacy): {"kind": "cmd_run", "spec": {"command": "...", ...}}
    # This is transitional - future runtime will support v2 natively
    if result.get("plan"):
        converted_plan = []
        for i, step in enumerate(result["plan"]):
            if not isinstance(step, dict):
                raise ValueError(f"Plan step {i} must be a dictionary, got {type(step)}")
            
            if "type" in step:
                # New format (type) - convert to legacy format (kind/spec) for backward compatibility
                step_type = step.get("type")
                if not step_type:
                    raise ValueError(f"Plan step {i} has 'type' key but value is empty")
                
                try:
                    kind = _map_step_type_to_kind(step_type)  # FAIL-FAST on unknown type
                    converted_step = {
                        "id": step.get("id", f"step_{i}"),
                        "kind": kind,
                        "spec": {k: v for k, v in step.items() if k not in ("type", "id")}
                    }
                    converted_plan.append(converted_step)
                except ValueError as e:
                    # Re-raise with context
                    raise ValueError(f"Invalid plan step {i} (connector_id={manifest.get('id', 'unknown')}): {e}")
            elif "kind" in step:
                # Legacy format (kind/spec) - already compatible, but validate structure
                if "spec" not in step:
                    raise ValueError(
                        f"Plan step {i} uses v1 format (has 'kind') but missing 'spec' field. "
                        f"v1 format requires: {{'kind': ..., 'spec': {{...}}}}"
                    )
                converted_plan.append(step)
            else:
                raise ValueError(
                    f"Plan step {i} has neither 'type' (new format) nor 'kind' (legacy format) field. "
                    f"Valid formats: new={{'type': '...', ...}} or legacy={{'kind': '...', 'spec': {{...}}}}"
                )
        result["plan"] = converted_plan
    
    return result


def _map_step_type_to_kind(step_type: str) -> str:
    """
    Map new step type to existing kind.
    
    FAIL-FAST: Unknown step types raise ValueError (not default to cmd_run)
    This prevents silent failures when connector returns invalid step type.
    """
    mapping = {
        "run_command": "cmd_run",
        "fs_write": "fs_write",
        "fs_read": "fs_read",
        "fs_list": "fs_list",
    }
    if step_type not in mapping:
        # Special handling for term_*/ui_* to provide clearer error message
        if step_type.startswith("term_") or step_type.startswith("ui_"):
            raise ValueError(
                f"Plan step '{step_type}' is not supported inside /v1/plan/execute yet. "
                "Kernel plan currently supports only: run_command, fs_write, fs_read, fs_list. "
                "Use direct kernel endpoints for term/ui (LLM-controlled) or redesign into cmd/fs steps."
            )
        raise ValueError(
            f"Unknown plan step type: '{step_type}'. "
            f"Supported types: {', '.join(sorted(mapping.keys()))}. "
            f"This indicates a connector bug or invalid plan format."
        )
    return mapping[step_type]
