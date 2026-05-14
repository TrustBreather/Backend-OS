"""
Base Runtime Mapping - Auto-map plan execution results to output/evidence
This allows connectors to be "thin" - they only need to build plan steps,
and runtime automatically maps results to structured output/evidence.
"""
from typing import Dict, Any, List, Optional
import re
import json
import pathlib


def map_plan_to_output_evidence(
    connector_result: Dict[str, Any],
    plan_execute_response: Dict[str, Any]
) -> tuple[str, Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
    """
    Map plan execution results to standardized output/evidence
    
    Args:
        connector_result: Result from connector entrypoint (may have partial output/artifacts)
        plan_execute_response: Result from execute_plan()
    
    Returns:
        Tuple of (status, output, evidence, artifacts)
    """
    output: Dict[str, Any] = {"steps": []}
    evidence: Dict[str, Any] = {}
    artifacts: List[Dict[str, Any]] = list(connector_result.get("artifacts", []))
    
    # Process each step result
    step_results = plan_execute_response.get("results", []) or plan_execute_response.get("steps", [])
    
    for i, step_res in enumerate(step_results):
        step_output = {
            "step_id": step_res.get("id", f"step_{i}"),
            "type": step_res.get("type", "unknown"),
            "status": step_res.get("status", "OK"),
        }
        
        # Map based on step type
        step_type = step_res.get("type", "")
        
        if step_type == "run_command":
            # Extract exit_code, stdout, stderr
            exit_code = step_res.get("exit_code", step_res.get("status_code"))
            stdout = step_res.get("stdout", "") or ""
            stderr = step_res.get("stderr", "") or ""
            
            step_output["exit_code"] = exit_code
            step_output["stdout"] = stdout[:5000] if len(stdout) > 5000 else stdout  # Truncate long output
            step_output["stderr"] = stderr[:5000] if len(stderr) > 5000 else stderr
            
            # Set evidence.exit_code
            if exit_code is not None:
                evidence["exit_code"] = exit_code
                # First non-zero exit code becomes the main evidence
                if "exit_code" not in evidence or evidence.get("exit_code") == 0:
                    evidence["exit_code"] = exit_code
            
            # Parse HTTP status marker (from curl -w "__HTTP_STATUS__:200")
            if "__HTTP_STATUS__:" in stdout:
                try:
                    match = re.search(r"__HTTP_STATUS__:(\d+)", stdout)
                    if match:
                        http_status = int(match.group(1))
                        evidence["http_status"] = http_status
                        output["http_status"] = http_status
                except (ValueError, AttributeError):
                    pass
            
            # Parse JSON response if stdout looks like JSON
            if stdout.strip().startswith("{") or stdout.strip().startswith("["):
                try:
                    parsed_json = json.loads(stdout)
                    step_output["json"] = parsed_json
                    output["response_body"] = parsed_json
                except (json.JSONDecodeError, ValueError):
                    pass
        
        elif step_type in ("fs_write", "fs_read", "fs_list"):
            # File system operations
            path = step_res.get("path", "")
            if "fs" not in output:
                output["fs"] = {}
            
            if step_type == "fs_write":
                output["fs"][path] = {
                    "written": True,
                    "size": step_res.get("bytes_written", 0)
                }
            elif step_type == "fs_read":
                content = step_res.get("content", "")
                output["fs"][path] = {
                    "content": content[:10000] if len(content) > 10000 else content,  # Truncate
                    "size": len(content)
                }
            elif step_type == "fs_list":
                entries = step_res.get("entries", [])
                output["fs"][path] = {
                    "entries": entries,
                    "count": len(entries)
                }
        
        elif step_type.startswith("term_"):
            # Terminal operations
            if "terminal" not in output:
                output["terminal"] = {}
            
            session_id = step_res.get("session_id", step_res.get("session_id_ref", "default"))
            if session_id not in output["terminal"]:
                output["terminal"][session_id] = {}
            
            if step_type == "term_read":
                captured = step_res.get("captured_text", "")
                output["terminal"][session_id]["output"] = captured
        
        elif step_type.startswith("ui_"):
            # UI automation
            if "ui" not in output:
                output["ui"] = {}
            
            if step_type == "ui_snapshot":
                snapshot_path = step_res.get("snapshot_path", "")
                if snapshot_path:
                    output["ui"]["snapshot"] = snapshot_path
                    artifacts.append({"kind": "screenshot", "path": snapshot_path})
        
        # Collect artifacts from step
        step_artifacts = step_res.get("artifacts", [])
        for art in step_artifacts:
            if art not in artifacts:
                artifacts.append(art)
        
        output["steps"].append(step_output)
    
    # Determine overall status
    if any(r.get("status") in ("FAILED", "ERROR") for r in step_results):
        status = "FAILED"
    elif any(r.get("exit_code", 0) != 0 for r in step_results if r.get("type") == "run_command"):
        status = "FAILED"
    else:
        status = connector_result.get("status", "OK")
    
    # Merge connector-declared output/evidence (connector may have pre-filled some fields)
    if "output" in connector_result and isinstance(connector_result["output"], dict):
        output.update(connector_result["output"])
    
    if "evidence" in connector_result and isinstance(connector_result["evidence"], dict):
        evidence.update(connector_result["evidence"])
    
    return status, output, evidence, artifacts


def extract_artifacts_from_workspace(workspace_path: str, patterns: List[str]) -> List[Dict[str, Any]]:
    """
    Extract artifacts from workspace matching patterns
    
    Args:
        workspace_path: Workspace root path
        patterns: List of glob patterns (e.g., ["workspace/artifacts/*.txt"])
    
    Returns:
        List of artifact dictionaries
    """
    artifacts: List[Dict[str, Any]] = []
    workspace = pathlib.Path(workspace_path)
    
    if not workspace.exists():
        return artifacts
    
    for pattern in patterns:
        # Remove "workspace/" prefix if present
        if pattern.startswith("workspace/"):
            pattern = pattern[len("workspace/"):]
        
        for file_path in workspace.glob(pattern):
            if file_path.is_file():
                artifacts.append({
                    "kind": "file",
                    "path": str(file_path),
                    "size": file_path.stat().st_size
                })
    
    return artifacts
