"""
Template Device Connector Support - Legacy-mode connector_action functions
Demonstrates v68 pattern: functions return output directly or return plan (PCP v1 style)

This file is loaded by connector_runtime.executor via manifest.runtime.entrypoint,
and connector_action steps call functions by name (legacy mode).

Design goals:
- Keep "intelligence" out of here: this is a thin adapter.
- Prefer returning a PLAN (cmd_run/fs_* steps) so kernel policy/audit/approval applies uniformly.
- If you must do platform-specific stuff, keep it tiny and return structured output/evidence.

Functions below are referenced by manifest steps:
- get_status()
- collect_logs(log_path=..., duration_seconds=...)
- apply_fix(fix_type=..., force=...)
"""
from __future__ import annotations
import time
import os
from typing import Dict, Any


def get_status() -> Dict[str, Any]:
    """
    Legacy-mode: Return output directly (no plan, pure computation)
    For read-only status checks, this is acceptable.
    """
    return {
        "status": "OK",
        "output": {
            "status": "online",
            "uptime_seconds": 3600,
            "version": "1.0.0"
        },
        "error_code": None,
        "suggested_next": "continue"
    }


def collect_logs(log_path: str = "artifacts/template_logs.txt", duration_seconds: int = 5) -> Dict[str, Any]:
    """
    PCP v1 style: Return plan with fs_write step (thin connector pattern)
    
    This follows the "thin connector" policy:
    - Connector builds plan steps
    - Kernel executes plan (enforces workspace_jail, audit trail, policy gates)
    """
    # Pure computation: generate log content
    lines = []
    for i in range(max(1, int(duration_seconds))):
        lines.append(f"[{i}] template log line")
    
    content = "\n".join(lines) + "\n"
    
    # Return plan with fs_write step
    plan = [{
        "id": "collect_logs_write",
        "kind": "fs_write",
        "spec": {
            "path": log_path,  # Relative to job workspace
            "content": content,
            "encoding": "utf-8"  # Explicit encoding (override default "utf-8-sig")
        }
    }]
    
    return {
        "plan": plan,
        "output": {
            "log_file": log_path,  # Relative path
            "lines_collected": len(lines)
        },
        "artifacts": [{"kind": "file", "path": log_path}],
        "evidence": {},
        "suggested_next": "continue"
    }


def apply_fix(fix_type: str = "restart", force: bool = False) -> Dict[str, Any]:
    """
    PCP v1 style: Return plan steps for kernel to execute
    
    This demonstrates "thin connector" pattern:
    - Connector decides what to do (build plan)
    - Kernel executes plan (enforces policy/approval/jail)
    
    Note: current v68 executor compiles cmd_run/fs_write/fs_read/fs_list.
    """
    plan = []
    artifact_path = "workspace/artifacts/template_fix.log"
    
    if fix_type == "restart":
        plan.append({
            "id": "restart_echo",
            "kind": "cmd_run",
            "spec": {
                "shell": "powershell" if os.name == "nt" else "bash",
                "command": "echo 'Restarting device...' && (timeout /t 2 /nobreak >nul 2>&1 || sleep 2)",
                "timeout_sec": 5
            }
        })
    elif fix_type == "reset":
        plan.append({
            "id": "reset_echo",
            "kind": "cmd_run",
            "spec": {
                "shell": "powershell" if os.name == "nt" else "bash",
                "command": "echo 'Resetting device configuration...'",
                "timeout_sec": 3
            }
        })
        plan.append({
            "id": "write_reset_config",
            "kind": "fs_write",
            "spec": {
                "path": "workspace/artifacts/reset_config.json",
                "content": f'{{"reset": true, "timestamp": {time.time()}, "fix_type": "{fix_type}"}}',
                "encoding": "utf-8"
            }
        })
        artifact_path = "workspace/artifacts/reset_config.json"
    elif fix_type == "update":
        plan.append({
            "id": "update_echo",
            "kind": "cmd_run",
            "spec": {
                "shell": "powershell" if os.name == "nt" else "bash",
                "command": "echo 'Updating device firmware...'",
                "timeout_sec": 10
            }
        })
        artifact_path = "workspace/artifacts/firmware_update.log"
    
    # PCP v1 style: return plan, output, artifacts, evidence
    return {
        "plan": plan,
        "artifacts": [{"kind": "file", "path": artifact_path}] if artifact_path else [],
        "output": {
            "applied": True,  # Will be verified by evidence contract after plan execution
            "fix_type": fix_type
        },
        "evidence": {},
        "suggested_next": "continue"
    }
