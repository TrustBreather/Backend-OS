"""
Evidence Contract Migrator - Convert legacy contracts to canonical PCP v1 format
Migrates from Python expressions to JSON-based checks (NO eval)
"""
from typing import Dict, Any, List, Optional
import re
import json


def migrate_contract(legacy_contract: Dict[str, Any]) -> Dict[str, Any]:
    """
    Migrate legacy evidence contract to canonical PCP v1 format
    
    Legacy format:
    {
        "required_artifacts": ["spooler_log", "before_after_screenshot"],
        "verify_checks": ["output.queue.length == 0", "facts.spooler_status.status == 'Running'"],
        "expected_outputs": { "queue.length": 0 }
    }
    
    Canonical format:
    {
        "schema": "pcp.evidence_contract.v1",
        "requirements": [...],
        "checks": [...],
        "pass_policy": "all"
    }
    
    Args:
        legacy_contract: Legacy contract dict
    
    Returns:
        Canonical contract dict
    """
    canonical = {
        "schema": "pcp.evidence_contract.v1",
        "requirements": [],
        "checks": [],
        "pass_policy": "all",
        "notes": "Migrated from legacy format"
    }
    
    warnings = []
    
    # Migrate required_artifacts -> requirements
    required_artifacts = legacy_contract.get("required_artifacts", [])
    for artifact_id in required_artifacts:
        # Infer artifact_kind from naming convention
        artifact_kind = _infer_artifact_kind(artifact_id)
        
        req = {
            "id": artifact_id,
            "kind": "artifact",
            "required": True,
            "severity": "error"
        }
        
        if artifact_kind:
            req["match"] = {"artifact_kind": artifact_kind}
        
        canonical["requirements"].append(req)
    
    # Migrate expected_outputs -> checks (equals checks)
    expected_outputs = legacy_contract.get("expected_outputs", {})
    for key, expected_value in expected_outputs.items():
        # Convert key to JSON Pointer
        pointer = "/" + key.replace(".", "/")
        
        check = {
            "id": f"expected_output_{key.replace('.', '_')}",
            "op": "equals",
            "left": {
                "ref": {
                    "source": "output",
                    "pointer": pointer
                }
            },
            "right": {
                "value": expected_value
            },
            "severity": "error",
            "message": f"Expected output.{key} to be {expected_value}"
        }
        
        canonical["checks"].append(check)
    
    # Migrate verify_checks -> checks (best-effort parse)
    verify_checks = legacy_contract.get("verify_checks", [])
    for check_expr in verify_checks:
        try:
            parsed_checks = _parse_verify_check(check_expr)
            if parsed_checks:
                canonical["checks"].extend(parsed_checks)
            else:
                warnings.append(f"Could not migrate verify_check: {check_expr}")
                # Add as warning check
                canonical["checks"].append({
                    "id": f"unmigratable_check_{len(canonical['checks'])}",
                    "op": "exists",
                    "target": {
                        "source": "output",
                        "pointer": "/unmigratable"
                    },
                    "severity": "warn",
                    "message": f"Legacy check not migrated: {check_expr}"
                })
        except Exception as e:
            warnings.append(f"Error migrating verify_check '{check_expr}': {e}")
    
    if warnings:
        canonical["notes"] = f"Migrated from legacy format. Warnings: {', '.join(warnings)}"
    
    return canonical


def _infer_artifact_kind(artifact_id: str) -> Optional[str]:
    """Infer artifact kind from naming convention"""
    artifact_id_lower = artifact_id.lower()
    
    if "log" in artifact_id_lower:
        return "log"
    elif "screenshot" in artifact_id_lower or "snapshot" in artifact_id_lower:
        return "screenshot"
    elif "stdout" in artifact_id_lower:
        return "stdout"
    elif "stderr" in artifact_id_lower:
        return "stderr"
    elif "file" in artifact_id_lower:
        return "file"
    else:
        return None  # Unknown - will not set match.artifact_kind


def _parse_verify_check(check_expr: str) -> List[Dict[str, Any]]:
    """
    Parse legacy verify_check string expression to canonical check(s)
    
    Supports patterns:
    1. output.<path> == <literal>
    2. facts.<fact_id>.<path> == <literal>
    3. output.<path> =~ <regex>
    4. output.<path> != <literal>
    5. output.<path> > <number>
    6. output.<path> < <number>
    
    Returns:
        List of check dicts (canonical format)
    """
    checks = []
    expr = check_expr.strip()
    
    # Pattern 1: output.<path> == <literal>
    # e.g., "output.queue.length == 0"
    pattern1 = r'^output\.([\w.]+)\s*==\s*(.+)$'
    match1 = re.match(pattern1, expr)
    if match1:
        path = match1.group(1)
        value_str = match1.group(2).strip()
        pointer = "/" + path.replace(".", "/")
        value = _parse_literal(value_str)
        
        checks.append({
            "id": f"output_{path.replace('.', '_')}_eq",
            "op": "equals",
            "left": {"ref": {"source": "output", "pointer": pointer}},
            "right": {"value": value},
            "severity": "error",
            "message": f"Expected output.{path} == {value_str}"
        })
        return checks
    
    # Pattern 2: facts.<fact_id>.<path> == <literal>
    # e.g., "facts.spooler_status.status == 'Running'"
    pattern2 = r'^facts\.(\w+)\.([\w.]+)\s*==\s*(.+)$'
    match2 = re.match(pattern2, expr)
    if match2:
        fact_id = match2.group(1)
        path = match2.group(2)
        value_str = match2.group(3).strip()
        pointer = "/" + path.replace(".", "/")
        value = _parse_literal(value_str)
        
        checks.append({
            "id": f"fact_{fact_id}_{path.replace('.', '_')}_eq",
            "op": "equals",
            "left": {"ref": {"source": "fact", "id": fact_id, "pointer": pointer}},
            "right": {"value": value},
            "severity": "error",
            "message": f"Expected facts.{fact_id}.{path} == {value_str}"
        })
        return checks
    
    # Pattern 3: output.<path> =~ <regex>
    # e.g., "output.version =~ '^v\\d+\\.\\d+'"
    pattern3 = r'^output\.([\w.]+)\s*=~\s*["\'](.+?)["\']$'
    match3 = re.match(pattern3, expr)
    if match3:
        path = match3.group(1)
        pattern = match3.group(2)
        pointer = "/" + path.replace(".", "/")
        
        checks.append({
            "id": f"output_{path.replace('.', '_')}_regex",
            "op": "regex",
            "left": {"ref": {"source": "output", "pointer": pointer}},
            "pattern": pattern,
            "severity": "error",
            "message": f"Expected output.{path} to match pattern {pattern}"
        })
        return checks
    
    # Pattern 4: output.<path> != <literal>
    pattern4 = r'^output\.([\w.]+)\s*!=\s*(.+)$'
    match4 = re.match(pattern4, expr)
    if match4:
        path = match4.group(1)
        value_str = match4.group(2).strip()
        pointer = "/" + path.replace(".", "/")
        value = _parse_literal(value_str)
        
        checks.append({
            "id": f"output_{path.replace('.', '_')}_ne",
            "op": "not_equals",
            "left": {"ref": {"source": "output", "pointer": pointer}},
            "right": {"value": value},
            "severity": "error",
            "message": f"Expected output.{path} != {value_str}"
        })
        return checks
    
    # Pattern 5: output.<path> > <number>
    pattern5 = r'^output\.([\w.]+)\s*>\s*(.+)$'
    match5 = re.match(pattern5, expr)
    if match5:
        path = match5.group(1)
        value_str = match5.group(2).strip()
        pointer = "/" + path.replace(".", "/")
        value = _parse_literal(value_str)
        
        checks.append({
            "id": f"output_{path.replace('.', '_')}_gt",
            "op": "gt",
            "left": {"ref": {"source": "output", "pointer": pointer}},
            "right": {"value": value},
            "severity": "error",
            "message": f"Expected output.{path} > {value_str}"
        })
        return checks
    
    # Pattern 6: output.<path> < <number>
    pattern6 = r'^output\.([\w.]+)\s*<\s*(.+)$'
    match6 = re.match(pattern6, expr)
    if match6:
        path = match6.group(1)
        value_str = match6.group(2).strip()
        pointer = "/" + path.replace(".", "/")
        value = _parse_literal(value_str)
        
        checks.append({
            "id": f"output_{path.replace('.', '_')}_lt",
            "op": "lt",
            "left": {"ref": {"source": "output", "pointer": pointer}},
            "right": {"value": value},
            "severity": "error",
            "message": f"Expected output.{path} < {value_str}"
        })
        return checks
    
    # Pattern 7: Simple field existence
    # e.g., "output.queue.exists" or "facts.spooler_status"
    if expr.endswith(".exists") or "." in expr:
        if expr.startswith("output."):
            path = expr.replace("output.", "").replace(".exists", "")
            pointer = "/" + path.replace(".", "/")
            checks.append({
                "id": f"output_{path.replace('.', '_')}_exists",
                "op": "exists",
                "target": {"source": "output", "pointer": pointer},
                "severity": "error",
                "message": f"Expected output.{path} to exist"
            })
            return checks
        elif expr.startswith("facts."):
            parts = expr.replace("facts.", "").replace(".exists", "").split(".")
            fact_id = parts[0]
            checks.append({
                "id": f"fact_{fact_id}_exists",
                "op": "fact_present",
                "target": {"source": "fact", "id": fact_id},
                "severity": "error",
                "message": f"Expected fact {fact_id} to exist"
            })
            return checks
    
    # Could not parse - return empty list (caller will add warning)
    return []


def _parse_literal(value_str: str) -> Any:
    """Parse literal value from string (remove quotes, handle booleans, numbers)"""
    value_str = value_str.strip()
    
    # Remove quotes
    if (value_str.startswith('"') and value_str.endswith('"')) or \
       (value_str.startswith("'") and value_str.endswith("'")):
        return value_str[1:-1]
    
    # Boolean
    if value_str.lower() == "true":
        return True
    if value_str.lower() == "false":
        return False
    
    # Number
    try:
        if '.' in value_str:
            return float(value_str)
        return int(value_str)
    except ValueError:
        pass
    
    # String
    return value_str


def migrate_verb_contract(verb_def_dict: Dict[str, Any]) -> Dict[str, Any]:
    """
    Migrate a verb definition's evidence_contract to canonical format
    
    Args:
        verb_def_dict: Verb definition dict (from JSON)
    
    Returns:
        Updated verb definition dict with canonical contract
    """
    if "evidence_contract" not in verb_def_dict:
        return verb_def_dict
    
    legacy_contract = verb_def_dict["evidence_contract"]
    
    # Check if already canonical
    if isinstance(legacy_contract, dict) and legacy_contract.get("schema") == "pcp.evidence_contract.v1":
        return verb_def_dict  # Already canonical
    
    # Check if has legacy fields
    has_legacy = any(key in legacy_contract for key in ["required_artifacts", "verify_checks", "expected_outputs"])
    
    if has_legacy:
        # Migrate
        canonical_contract = migrate_contract(legacy_contract)
        verb_def_dict["evidence_contract"] = canonical_contract
    
    return verb_def_dict

