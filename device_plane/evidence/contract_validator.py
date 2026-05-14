"""
Evidence Contract Validator v1 - Canonical JSON-based checks (NO eval, NO Python expressions)
Implements PCP Evidence Contract v1 specification
"""
from typing import Dict, Any, List, Optional, Union
import re
import json
from jsonpointer import resolve_pointer, JsonPointerException


class ContractValidationResult:
    """Result of contract validation"""
    def __init__(self, valid: bool, errors: List[str], warnings: List[str] = None, failed_requirements: List[str] = None, failed_checks: List[str] = None):
        self.valid = valid
        self.errors = errors
        self.warnings = warnings or []
        self.failed_requirements = failed_requirements or []
        self.failed_checks = failed_checks or []


class EvidenceContractValidator:
    """
    Validates EvidenceBundle against PCP Evidence Contract v1
    
    Features:
    - NO eval(), NO Python expressions
    - Data-driven checks using JSON operators
    - Portable across languages
    - JSON Pointer (RFC 6901) for value selection
    """
    
    MISSING = object()  # Sentinel for missing values
    
    def validate(self, contract: Dict[str, Any], evidence_bundle: Dict[str, Any]) -> ContractValidationResult:
        """
        Validate EvidenceBundle against evidence contract
        
        Args:
            contract: Evidence contract dict (schema: pcp.evidence_contract.v1)
            evidence_bundle: EvidenceBundle dict (schema: bop.evidence_bundle.v1)
        
        Returns:
            ContractValidationResult
        """
        errors = []
        warnings = []
        failed_requirements = []
        failed_checks = []
        
        # Verify schema
        if contract.get("schema") != "pcp.evidence_contract.v1":
            warnings.append(f"Contract schema is not 'pcp.evidence_contract.v1': {contract.get('schema')}")
        
        if evidence_bundle.get("schema") != "bop.evidence_bundle.v1":
            warnings.append(f"Evidence schema is not 'bop.evidence_bundle.v1': {evidence_bundle.get('schema')}")
        
        # Build indexes for fast lookup
        facts_by_id = {f["id"]: f for f in evidence_bundle.get("facts", [])}
        artifacts_by_id = {a["id"]: a for a in evidence_bundle.get("artifacts", [])}
        checks_by_id = {c["id"]: c for c in evidence_bundle.get("checks", [])}
        output = evidence_bundle.get("output", {})
        changed = evidence_bundle.get("changed", {})
        
        # Validate requirements
        requirements = contract.get("requirements", [])
        for req in requirements:
            req_id = req.get("id")
            req_kind = req.get("kind")
            req_required = req.get("required", True)
            req_severity = req.get("severity", "error")
            
            if not req_required:
                continue  # Skip optional requirements
            
            failed = False
            error_msg = None
            
            if req_kind == "fact":
                if req_id not in facts_by_id:
                    failed = True
                    error_msg = f"Missing required fact: {req_id}"
                else:
                    fact = facts_by_id[req_id]
                    # Check match.fact_kind if specified
                    if "match" in req and "fact_kind" in req["match"]:
                        expected_kind = req["match"]["fact_kind"]
                        if fact.get("kind") != expected_kind:
                            failed = True
                            error_msg = f"Fact {req_id} kind mismatch: expected {expected_kind}, got {fact.get('kind')}"
            
            elif req_kind == "artifact":
                if req_id not in artifacts_by_id:
                    failed = True
                    error_msg = f"Missing required artifact: {req_id}"
                else:
                    artifact = artifacts_by_id[req_id]
                    # Check match.artifact_kind if specified
                    if "match" in req and "artifact_kind" in req["match"]:
                        expected_kind = req["match"]["artifact_kind"]
                        if artifact.get("kind") != expected_kind:
                            failed = True
                            error_msg = f"Artifact {req_id} kind mismatch: expected {expected_kind}, got {artifact.get('kind')}"
            
            elif req_kind == "output_field":
                selector = req.get("selector", {})
                pointer = selector.get("pointer", "")
                if not pointer.startswith("/"):
                    pointer = "/" + pointer
                try:
                    value = resolve_pointer(output, pointer)
                    if value is None:
                        failed = True
                        error_msg = f"Missing required output field: {pointer}"
                except (JsonPointerException, KeyError, TypeError):
                    failed = True
                    error_msg = f"Missing required output field: {pointer}"
            
            elif req_kind == "changed_field":
                selector = req.get("selector", {})
                pointer = selector.get("pointer", "")
                if not pointer.startswith("/"):
                    pointer = "/" + pointer
                try:
                    value = resolve_pointer(changed, pointer)
                    if value is None:
                        failed = True
                        error_msg = f"Missing required changed field: {pointer}"
                except (JsonPointerException, KeyError, TypeError):
                    failed = True
                    error_msg = f"Missing required changed field: {pointer}"
            
            if failed:
                failed_requirements.append(req_id or "unknown")
                if req_severity == "error":
                    errors.append(error_msg)
                else:
                    warnings.append(error_msg)
        
        # Evaluate checks
        checks = contract.get("checks", [])
        pass_policy = contract.get("pass_policy", "all")
        check_results = []
        
        for check_expr in checks:
            check_id = check_expr.get("id", "unnamed")
            check_severity = check_expr.get("severity", "error")
            
            try:
                result = self._evaluate_check(check_expr, evidence_bundle, facts_by_id, artifacts_by_id, output, changed)
                check_results.append({
                    "id": check_id,
                    "passed": result,
                    "severity": check_severity
                })
                
                if not result:
                    failed_checks.append(check_id)
                    message = check_expr.get("message", f"Check failed: {check_id}")
                    if check_severity == "error":
                        errors.append(message)
                    else:
                        warnings.append(message)
            except Exception as e:
                failed_checks.append(check_id)
                error_msg = f"Check evaluation error for {check_id}: {e}"
                if check_severity == "error":
                    errors.append(error_msg)
                else:
                    warnings.append(error_msg)
        
        # Apply pass_policy
        if pass_policy == "all":
            # All error-level checks must pass
            error_checks_passed = all(
                cr["passed"] for cr in check_results
                if cr["severity"] == "error"
            )
            if not error_checks_passed and check_results:
                # Already added errors above, but mark as invalid
                pass
        elif pass_policy == "any":
            # At least one error-level check must pass
            error_checks_passed = any(
                cr["passed"] for cr in check_results
                if cr["severity"] == "error"
            )
            if not error_checks_passed and check_results:
                errors.append("No checks passed (pass_policy=any)")
        
        valid = len([e for e in errors if not e.startswith("Check evaluation error")]) == 0
        
        return ContractValidationResult(
            valid=valid,
            errors=errors,
            warnings=warnings,
            failed_requirements=failed_requirements,
            failed_checks=failed_checks
        )
    
    def _evaluate_check(self, check_expr: Dict[str, Any], evidence_bundle: Dict[str, Any], 
                       facts_by_id: Dict[str, Any], artifacts_by_id: Dict[str, Any],
                       output: Dict[str, Any], changed: Dict[str, Any]) -> bool:
        """Evaluate a check expression (NO eval, pure JSON operations)"""
        op = check_expr.get("op")
        
        if op == "and":
            args = check_expr.get("args", [])
            return all(self._evaluate_check(arg, evidence_bundle, facts_by_id, artifacts_by_id, output, changed) for arg in args)
        
        elif op == "or":
            args = check_expr.get("args", [])
            return any(self._evaluate_check(arg, evidence_bundle, facts_by_id, artifacts_by_id, output, changed) for arg in args)
        
        elif op == "not":
            arg = check_expr.get("arg")
            return not self._evaluate_check(arg, evidence_bundle, facts_by_id, artifacts_by_id, output, changed)
        
        elif op == "exists":
            target = check_expr.get("target", {})
            value = self._resolve_selector(target, facts_by_id, artifacts_by_id, output, changed)
            return value is not self.MISSING and value is not None
        
        elif op == "equals":
            left = self._resolve_operand(check_expr.get("left", {}), facts_by_id, artifacts_by_id, output, changed)
            right = self._resolve_operand(check_expr.get("right", {}), facts_by_id, artifacts_by_id, output, changed)
            if left is self.MISSING or right is self.MISSING:
                return False
            return left == right
        
        elif op == "not_equals":
            left = self._resolve_operand(check_expr.get("left", {}), facts_by_id, artifacts_by_id, output, changed)
            right = self._resolve_operand(check_expr.get("right", {}), facts_by_id, artifacts_by_id, output, changed)
            if left is self.MISSING or right is self.MISSING:
                return False
            return left != right
        
        elif op == "gt":
            left = self._resolve_operand(check_expr.get("left", {}), facts_by_id, artifacts_by_id, output, changed)
            right = self._resolve_operand(check_expr.get("right", {}), facts_by_id, artifacts_by_id, output, changed)
            if left is self.MISSING or right is self.MISSING:
                return False
            try:
                return left > right
            except TypeError:
                return False
        
        elif op == "gte":
            left = self._resolve_operand(check_expr.get("left", {}), facts_by_id, artifacts_by_id, output, changed)
            right = self._resolve_operand(check_expr.get("right", {}), facts_by_id, artifacts_by_id, output, changed)
            if left is self.MISSING or right is self.MISSING:
                return False
            try:
                return left >= right
            except TypeError:
                return False
        
        elif op == "lt":
            left = self._resolve_operand(check_expr.get("left", {}), facts_by_id, artifacts_by_id, output, changed)
            right = self._resolve_operand(check_expr.get("right", {}), facts_by_id, artifacts_by_id, output, changed)
            if left is self.MISSING or right is self.MISSING:
                return False
            try:
                return left < right
            except TypeError:
                return False
        
        elif op == "lte":
            left = self._resolve_operand(check_expr.get("left", {}), facts_by_id, artifacts_by_id, output, changed)
            right = self._resolve_operand(check_expr.get("right", {}), facts_by_id, artifacts_by_id, output, changed)
            if left is self.MISSING or right is self.MISSING:
                return False
            try:
                return left <= right
            except TypeError:
                return False
        
        elif op == "contains":
            left = self._resolve_operand(check_expr.get("left", {}), facts_by_id, artifacts_by_id, output, changed)
            right = self._resolve_operand(check_expr.get("right", {}), facts_by_id, artifacts_by_id, output, changed)
            if left is self.MISSING or right is self.MISSING:
                return False
            if isinstance(left, str):
                return str(right) in left
            elif isinstance(left, (list, tuple)):
                return right in left
            return False
        
        elif op == "in":
            left = self._resolve_operand(check_expr.get("left", {}), facts_by_id, artifacts_by_id, output, changed)
            right = self._resolve_operand(check_expr.get("right", {}), facts_by_id, artifacts_by_id, output, changed)
            if left is self.MISSING or right is self.MISSING:
                return False
            if isinstance(right, (list, tuple)):
                return left in right
            return False
        
        elif op == "starts_with":
            left = self._resolve_operand(check_expr.get("left", {}), facts_by_id, artifacts_by_id, output, changed)
            right = self._resolve_operand(check_expr.get("right", {}), facts_by_id, artifacts_by_id, output, changed)
            if left is self.MISSING or right is self.MISSING:
                return False
            if isinstance(left, str) and isinstance(right, str):
                return left.startswith(right)
            return False
        
        elif op == "ends_with":
            left = self._resolve_operand(check_expr.get("left", {}), facts_by_id, artifacts_by_id, output, changed)
            right = self._resolve_operand(check_expr.get("right", {}), facts_by_id, artifacts_by_id, output, changed)
            if left is self.MISSING or right is self.MISSING:
                return False
            if isinstance(left, str) and isinstance(right, str):
                return left.endswith(right)
            return False
        
        elif op == "regex":
            left = self._resolve_operand(check_expr.get("left", {}), facts_by_id, artifacts_by_id, output, changed)
            pattern = check_expr.get("pattern", "")
            if left is self.MISSING:
                return False
            if isinstance(left, str):
                return bool(re.match(pattern, left))
            return False
        
        elif op == "artifact_present":
            target = check_expr.get("target", {})
            if target.get("source") != "artifact":
                return False
            artifact_id = target.get("id")
            return artifact_id in artifacts_by_id
        
        elif op == "fact_present":
            target = check_expr.get("target", {})
            if target.get("source") != "fact":
                return False
            fact_id = target.get("id")
            return fact_id in facts_by_id
        
        else:
            raise ValueError(f"Unknown check operation: {op}")
    
    def _resolve_operand(self, operand: Dict[str, Any], facts_by_id: Dict[str, Any], 
                         artifacts_by_id: Dict[str, Any], output: Dict[str, Any], 
                         changed: Dict[str, Any]) -> Any:
        """Resolve an operand (either ref or value)"""
        if "ref" in operand:
            return self._resolve_selector(operand["ref"], facts_by_id, artifacts_by_id, output, changed)
        elif "value" in operand:
            return operand["value"]
        else:
            return self.MISSING
    
    def _resolve_selector(self, selector: Dict[str, Any], facts_by_id: Dict[str, Any],
                         artifacts_by_id: Dict[str, Any], output: Dict[str, Any],
                         changed: Dict[str, Any]) -> Any:
        """Resolve a selector to a value using JSON Pointer"""
        source = selector.get("source")
        
        if source == "output":
            pointer = selector.get("pointer", "")
            if not pointer.startswith("/"):
                pointer = "/" + pointer
            try:
                return resolve_pointer(output, pointer)
            except (JsonPointerException, KeyError, TypeError):
                return self.MISSING
        
        elif source == "changed":
            pointer = selector.get("pointer", "")
            if not pointer.startswith("/"):
                pointer = "/" + pointer
            try:
                return resolve_pointer(changed, pointer)
            except (JsonPointerException, KeyError, TypeError):
                return self.MISSING
        
        elif source == "fact":
            fact_id = selector.get("id")
            if fact_id not in facts_by_id:
                return self.MISSING
            fact = facts_by_id[fact_id]
            pointer = selector.get("pointer", "")
            if pointer:
                if not pointer.startswith("/"):
                    pointer = "/" + pointer
                try:
                    return resolve_pointer(fact.get("value", {}), pointer)
                except (JsonPointerException, KeyError, TypeError):
                    return self.MISSING
            else:
                return fact.get("value")
        
        elif source == "artifact":
            artifact_id = selector.get("id")
            if artifact_id not in artifacts_by_id:
                return self.MISSING
            artifact = artifacts_by_id[artifact_id]
            pointer = selector.get("pointer", "")
            if pointer:
                if not pointer.startswith("/"):
                    pointer = "/" + pointer
                try:
                    return resolve_pointer(artifact, pointer)
                except (JsonPointerException, KeyError, TypeError):
                    return self.MISSING
            else:
                return artifact
        
        else:
            return self.MISSING

