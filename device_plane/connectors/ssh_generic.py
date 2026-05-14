"""
SSH Generic Connector - Thin connector entrypoint
Implements action(ctx, req) signature according to PCP v1 spec
"""
import json
from typing import Dict, Any


def action(ctx: dict, req: dict) -> dict:
    """
    Connector entrypoint - thin connector that builds plan steps
    
    Args:
        ctx: Context with job_id, workspace_path, device_id, logger, etc.
        req: Request with verb_id, parameters, approval_token
    
    Returns:
        Result with status, summary, plan, output, artifacts, evidence, suggested_next
    """
    verb_id = req.get("verb_id")
    params = req.get("parameters", {})
    
    if verb_id == "ssh.exec":
        host = params["host"]
        user = params["user"]
        command = params["command"]
        port = params.get("port", 22)
        identity_file = params.get("identity_file")
        timeout = params.get("timeout_seconds", 60)
        
        # Build SSH command
        id_arg = f"-i {identity_file} " if identity_file else ""
        ssh_cmd = f'ssh {id_arg}-p {port} {user}@{host} "{command}"'
        
        # Thin connector: only build plan, don't execute
        plan = [{
            "id": "ssh_exec",
            "kind": "cmd_run",
            "spec": {
                "command": ssh_cmd,
                "timeout_sec": timeout,
                "shell": "bash"  # SSH is typically bash
            }
        }]
        
        return {
            "status": "OK",
            "summary": f"Planned SSH exec to {user}@{host}",
            "plan": plan,
            "output": {},  # Will be filled by runtime mapping
            "artifacts": [],
            "evidence": {},  # Will be filled by runtime mapping (exit_code, stdout, stderr)
            "error_code": None,
            "suggested_next": "continue"
        }
    
    elif verb_id == "ssh.collect_logs":
        host = params["host"]
        user = params["user"]
        remote_path = params["remote_path"]
        port = params.get("port", 22)
        local_path = params.get("local_path", "workspace/artifacts/ssh_logs.tgz")
        
        # Build SCP command
        scp_cmd = f'scp -P {port} {user}@{host}:{remote_path} {local_path}'
        
        plan = [{
            "id": "ssh_collect_logs",
            "kind": "cmd_run",
            "spec": {
                "command": scp_cmd,
                "timeout_sec": 120,
                "shell": "bash"  # SCP is typically bash
            }
        }]
        
        return {
            "status": "OK",
            "summary": f"Planned SSH log collection from {user}@{host}",
            "plan": plan,
            "output": {},
            "artifacts": [{"kind": "file", "path": local_path}],  # Declare expected artifact
            "evidence": {},
            "error_code": None,
            "suggested_next": "continue"
        }
    
    else:
        return {
            "status": "FAILED",
            "summary": f"Unknown verb: {verb_id}",
            "plan": [],
            "output": {},
            "artifacts": [],
            "evidence": {},
            "error_code": "INVALID_INPUT",
            "suggested_next": "ask_user"
        }
