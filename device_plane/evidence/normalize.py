"""
Evidence Normalization - Convert legacy evidence formats to canonical EvidenceBundle
"""
from typing import Dict, Any, List, Optional
from datetime import datetime
import json

def normalize_evidence(
    raw_evidence: Any,
    output: Optional[Dict[str, Any]] = None,
    artifacts: Optional[List[Dict[str, Any]]] = None,
    changed: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Normalize evidence from various legacy formats to canonical EvidenceBundle v1
    
    Args:
        raw_evidence: Evidence in legacy format (dict with artifacts list, or list of {type,value}, etc.)
        output: Optional output dict to include
        artifacts: Optional artifacts list to merge
        changed: Optional changed dict to include
    
    Returns:
        Canonical EvidenceBundle dict with schema "bop.evidence_bundle.v1"
    """
    bundle = {
        "schema": "bop.evidence_bundle.v1",
        "facts": [],
        "checks": [],
        "artifacts": [],
        "output": output or {},
        "changed": changed or {}
    }
    
    # Handle None/empty
    if not raw_evidence:
        return bundle
    
    # Case 1: Already canonical EvidenceBundle
    if isinstance(raw_evidence, dict) and raw_evidence.get("schema") == "bop.evidence_bundle.v1":
        return raw_evidence
    
    # Case 2: Legacy dict with "artifacts" as list
    if isinstance(raw_evidence, dict):
        if "artifacts" in raw_evidence:
            artifacts_list = raw_evidence["artifacts"]
            if isinstance(artifacts_list, list):
                # Convert artifacts to canonical format
                for i, art in enumerate(artifacts_list):
                    if isinstance(art, dict):
                        # Already dict - normalize structure
                        artifact = {
                            "id": art.get("id", f"artifact_{i}"),
                            "kind": art.get("kind") or art.get("type", "file"),
                        }
                        if "path" in art:
                            artifact["path"] = art["path"]
                        if "content" in art:
                            artifact["content"] = art["content"]
                        if "size_bytes" in art:
                            artifact["size_bytes"] = art["size_bytes"]
                        bundle["artifacts"].append(artifact)
                    else:
                        # Simple value - wrap
                        bundle["artifacts"].append({
                            "id": f"artifact_{i}",
                            "kind": "file",
                            "content": str(art)
                        })
        
        # Extract "changed" if present
        if "changed" in raw_evidence and isinstance(raw_evidence["changed"], dict):
            bundle["changed"] = raw_evidence["changed"]
        
        # Extract "output" if present
        if "output" in raw_evidence:
            bundle["output"] = raw_evidence["output"]
        
        # Convert other keys to facts
        for key, value in raw_evidence.items():
            if key not in ["artifacts", "changed", "output", "schema"]:
                bundle["facts"].append({
                    "id": key,
                    "kind": "state",
                    "value": value,
                    "timestamp": datetime.utcnow().isoformat() + "Z"
                })
    
    # Case 3: List of {type, value} pairs (from API response format)
    elif isinstance(raw_evidence, list):
        for item in raw_evidence:
            if isinstance(item, dict):
                item_type = item.get("type") or item.get("kind")
                item_value = item.get("value")
                
                if item_type in ["log", "file", "stdout", "stderr", "screenshot", "snapshot"]:
                    # It's an artifact
                    bundle["artifacts"].append({
                        "id": item.get("id", f"artifact_{len(bundle['artifacts'])}"),
                        "kind": item_type,
                        "value": item_value
                    })
                else:
                    # It's a fact
                    bundle["facts"].append({
                        "id": item.get("id", item_type or f"fact_{len(bundle['facts'])}"),
                        "kind": "state",
                        "value": item_value,
                        "timestamp": datetime.utcnow().isoformat() + "Z"
                    })
    
    # Case 4: Simple value - wrap as fact
    else:
        bundle["facts"].append({
            "id": "result",
            "kind": "state",
            "value": raw_evidence,
            "timestamp": datetime.utcnow().isoformat() + "Z"
        })
    
    # Merge additional artifacts if provided
    if artifacts:
        for art in artifacts:
            if isinstance(art, dict):
                bundle["artifacts"].append({
                    "id": art.get("id", f"artifact_{len(bundle['artifacts'])}"),
                    "kind": art.get("kind", "file"),
                    "path": art.get("path"),
                    "content": art.get("content"),
                    "size_bytes": art.get("size_bytes")
                })
    
    # Merge changed if provided
    if changed:
        bundle["changed"].update(changed)
    
    return bundle

def extract_artifacts_from_plan_result(plan_result) -> List[Dict[str, Any]]:
    """
    Extract artifacts from PlanExecuteResponse
    
    Args:
        plan_result: PlanExecuteResponse object
    
    Returns:
        List of artifact dicts in canonical format
    """
    artifacts = []
    
    if hasattr(plan_result, 'artifacts') and plan_result.artifacts:
        for art in plan_result.artifacts:
            if hasattr(art, 'dict'):
                art_dict = art.dict()
            elif isinstance(art, dict):
                art_dict = art
            else:
                continue
            
            artifacts.append({
                "id": art_dict.get("id", f"artifact_{len(artifacts)}"),
                "kind": art_dict.get("kind") or art_dict.get("type", "file"),
                "path": art_dict.get("path"),
                "content": art_dict.get("content"),
                "size_bytes": art_dict.get("size_bytes")
            })
    
    return artifacts

def extract_output_from_plan_result(plan_result) -> Dict[str, Any]:
    """
    Extract output from PlanExecuteResponse
    
    Args:
        plan_result: PlanExecuteResponse object
    
    Returns:
        Output dict
    """
    output = {}
    
    if hasattr(plan_result, 'steps') and plan_result.steps:
        for step in plan_result.steps:
            step_id = getattr(step, 'id', None) or getattr(step, 'step_id', None)
            if step_id:
                if hasattr(step, 'stdout_raw') and step.stdout_raw:
                    output[f"{step_id}_stdout"] = step.stdout_raw
                if hasattr(step, 'content') and step.content:
                    output[f"{step_id}_content"] = step.content
                if hasattr(step, 'exit_code'):
                    output[f"{step_id}_exit_code"] = step.exit_code
    
    return output

def extract_changed_from_plan_result(plan_result) -> Dict[str, Any]:
    """
    Extract changed info from PlanExecuteResponse
    
    Args:
        plan_result: PlanExecuteResponse object
    
    Returns:
        Changed dict
    """
    changed = {}
    
    if hasattr(plan_result, 'changed') and plan_result.changed:
        if hasattr(plan_result.changed, 'dict'):
            changed = plan_result.changed.dict()
        elif isinstance(plan_result.changed, dict):
            changed = plan_result.changed.copy()
    
    return changed

