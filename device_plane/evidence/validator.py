"""
Evidence Validator - Validate EvidenceBundle against evidence_contract (PCP v1)
Supports both legacy format (with safe string parsing) and canonical format (JSON checks, NO eval)
"""
from typing import Dict, Any, List, Optional, Union
from device_plane.utils.verb_registry import VerbDefinition, EvidenceContract

class EvidenceValidationResult:
    """Result of evidence validation"""
    def __init__(self, valid: bool, errors: List[str], warnings: List[str] = None):
        self.valid = valid
        self.errors = errors
        self.warnings = warnings or []

class EvidenceValidator:
    """Validate EvidenceBundle against verb's evidence_contract"""
    
    def validate(self, verb_def: VerbDefinition, evidence_bundle: Dict[str, Any]) -> EvidenceValidationResult:
        """
        Validate EvidenceBundle against verb's evidence contract
        
        Supports both:
        - Legacy format: required_artifacts, verify_checks (string expressions), expected_outputs
        - Canonical format: schema, requirements, checks (JSON-based, NO eval)
        
        Args:
            verb_def: Verb definition with evidence_contract
            evidence_bundle: Canonical EvidenceBundle dict (schema: bop.evidence_bundle.v1)
        
        Returns:
            EvidenceValidationResult
        """
        errors = []
        warnings = []
        
        # Normalize evidence to bundle if needed
        if evidence_bundle.get("schema") != "bop.evidence_bundle.v1":
            from device_plane.evidence.normalize import normalize_evidence
            evidence_bundle = normalize_evidence(evidence_bundle)
        
        contract = verb_def.evidence_contract
        
        # Check if contract is canonical (PCP v1)
        contract_dict = contract.dict() if hasattr(contract, 'dict') else contract
        if isinstance(contract_dict, dict) and contract_dict.get("schema") == "pcp.evidence_contract.v1":
            # Use canonical validator (NO eval, JSON-based checks)
            from device_plane.evidence.contract_validator import EvidenceContractValidator
            validator = EvidenceContractValidator()
            result = validator.validate(contract_dict, evidence_bundle)
            return EvidenceValidationResult(
                valid=result.valid,
                errors=result.errors,
                warnings=result.warnings
            )
        
        # Legacy format - use safe string parsing (backward compatibility)
        
        # Handle legacy EvidenceContract format (required_artifacts, verify_checks, expected_outputs)
        if hasattr(contract, 'required_artifacts') and contract.required_artifacts:
            # Legacy format - validate artifacts
            artifacts_by_kind = {}
            for art in evidence_bundle.get("artifacts", []):
                kind = art.get("kind", "file")
                if kind not in artifacts_by_kind:
                    artifacts_by_kind[kind] = []
                artifacts_by_kind[kind].append(art)
            
            for required_kind in contract.required_artifacts:
                if required_kind not in artifacts_by_kind:
                    errors.append(f"Missing required artifact kind: {required_kind}")
        
        # Handle PCP v1 evidence_contract format (array of required items)
        # Check if contract has required array (new format)
        if hasattr(contract, 'required') and isinstance(contract.required, list):
            # PCP v1 format: required is array of {id, kind, ...}
            facts_by_id = {f["id"]: f for f in evidence_bundle.get("facts", [])}
            checks_by_id = {c["id"]: c for c in evidence_bundle.get("checks", [])}
            artifacts_by_id = {a["id"]: a for a in evidence_bundle.get("artifacts", [])}
            
            for req_item in contract.required:
                if isinstance(req_item, dict):
                    req_id = req_item.get("id")
                    req_kind = req_item.get("kind")
                    
                    # Check in facts
                    if req_kind in ["state", "log", "metric", "file", "assert"]:
                        if req_id not in facts_by_id:
                            errors.append(f"Missing required fact: {req_id} (kind: {req_kind})")
                        else:
                            fact = facts_by_id[req_id]
                            if req_kind and fact.get("kind") != req_kind:
                                warnings.append(f"Fact {req_id} kind mismatch: expected {req_kind}, got {fact.get('kind')}")
                    
                    # Check in checks
                    elif req_kind == "check":
                        if req_id not in checks_by_id:
                            errors.append(f"Missing required check: {req_id}")
                        else:
                            check = checks_by_id[req_id]
                            if not check.get("ok", False):
                                errors.append(f"Required check {req_id} failed: {check.get('details', '')}")
                    
                    # Check in artifacts
                    elif req_kind in ["log", "file", "stdout", "stderr", "screenshot", "snapshot"]:
                        if req_id not in artifacts_by_id:
                            errors.append(f"Missing required artifact: {req_id} (kind: {req_kind})")
                elif isinstance(req_item, str):
                    # Simple string - check as fact id
                    facts = evidence_bundle.get("facts", [])
                    if not any(f.get("id") == req_item for f in facts):
                        errors.append(f"Missing required fact/check/artifact: {req_item}")
        
        # Validate verify_checks (legacy format) - safe evaluation
        if hasattr(contract, 'verify_checks') and contract.verify_checks:
            for check_expr in contract.verify_checks:
                try:
                    result = self._evaluate_check_safe(check_expr, evidence_bundle)
                    if not result:
                        errors.append(f"Verification check failed: {check_expr}")
                except Exception as e:
                    warnings.append(f"Could not evaluate check '{check_expr}': {e}")
        
        # Check expected outputs (legacy format)
        if hasattr(contract, 'expected_outputs') and contract.expected_outputs:
            output = evidence_bundle.get("output", {})
            for key, expected_value in contract.expected_outputs.items():
                actual_value = output.get(key)
                if actual_value != expected_value:
                    errors.append(f"Expected output.{key}={expected_value}, got {actual_value}")
        
        return EvidenceValidationResult(
            valid=len(errors) == 0,
            errors=errors,
            warnings=warnings
        )
    
    def _evaluate_check_safe(self, check_expr: str, evidence_bundle: Dict[str, Any]) -> bool:
        """
        Safe evaluation of check expression (NO eval())
        
        Supports:
        - Simple comparisons: "field == value", "field != value"
        - Boolean ops: "field1 == value1 and field2 == value2"
        - Existence: "field exists", "field not exists"
        - Regex match: "field matches 'pattern'"
        """
        import re
        
        # Normalize expression
        expr = check_expr.strip()
        
        # Handle "exists" / "not exists"
        exists_match = re.match(r'^(\w+(?:\.\w+)*)\s+(?:not\s+)?exists$', expr, re.IGNORECASE)
        if exists_match:
            field_path = exists_match.group(1)
            value = self._get_nested_value(evidence_bundle, field_path)
            is_not = "not" in expr.lower()
            exists = value is not None
            return not exists if is_not else exists
        
        # Handle "matches" regex
        matches_pattern = r"^(\w+(?:\.\w+)*)\s+matches\s+['\"](.+?)['\"]$"
        match = re.match(matches_pattern, expr, re.IGNORECASE)
        if match:
            field_path = match.group(1)
            pattern = match.group(2)
            value = self._get_nested_value(evidence_bundle, field_path)
            if value is None:
                return False
            return bool(re.match(pattern, str(value)))
        
        # Handle comparisons: "field == value", "field != value", "field > value", etc.
        # Support: ==, !=, <, >, <=, >=
        comp_pattern = r'^(\w+(?:\.\w+)*)\s*(==|!=|<|>|<=|>=)\s*(.+)$'
        match = re.match(comp_pattern, expr)
        if match:
            field_path = match.group(1)
            op = match.group(2)
            expected_str = match.group(3).strip()
            
            # Parse expected value (remove quotes, handle booleans, numbers)
            expected = self._parse_value(expected_str)
            actual = self._get_nested_value(evidence_bundle, field_path)
            
            if actual is None:
                return False
            
            # Compare
            try:
                if op == "==":
                    return actual == expected
                elif op == "!=":
                    return actual != expected
                elif op == "<":
                    return actual < expected
                elif op == ">":
                    return actual > expected
                elif op == "<=":
                    return actual <= expected
                elif op == ">=":
                    return actual >= expected
            except (TypeError, ValueError):
                return False
        
        # Handle boolean ops: "expr1 and expr2", "expr1 or expr2"
        if " and " in expr.lower():
            parts = re.split(r'\s+and\s+', expr, flags=re.IGNORECASE)
            return all(self._evaluate_check_safe(p.strip(), evidence_bundle) for p in parts)
        
        if " or " in expr.lower():
            parts = re.split(r'\s+or\s+', expr, flags=re.IGNORECASE)
            return any(self._evaluate_check_safe(p.strip(), evidence_bundle) for p in parts)
        
        # Fallback: try simple field existence
        if re.match(r'^\w+(?:\.\w+)*$', expr):
            value = self._get_nested_value(evidence_bundle, expr)
            return value is not None and bool(value)
        
        # Unknown expression - warn and return False
        return False
    
    def _get_nested_value(self, obj: Dict[str, Any], path: str) -> Any:
        """Get nested value from dict using dot notation (e.g., 'output.field')"""
        parts = path.split('.')
        current = obj
        for part in parts:
            if isinstance(current, dict):
                current = current.get(part)
            elif hasattr(current, part):
                current = getattr(current, part)
            else:
                return None
            if current is None:
                return None
        return current
    
    def _parse_value(self, value_str: str) -> Any:
        """Parse value string to Python type"""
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

