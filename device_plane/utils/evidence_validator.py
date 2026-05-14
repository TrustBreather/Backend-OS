"""
Evidence Validator - Validate evidence against contracts

⚠️ DEPRECATED: This file uses eval() which is NOT portable and NOT secure.
Use evidence.validator.EvidenceValidator instead (canonical validator).

This file is kept for backward compatibility only and will be removed in a future version.
"""
import warnings
from typing import Dict, Any, List, Optional
from verb_registry import VerbDefinition, EvidenceContract

warnings.warn(
    "evidence_validator.py is deprecated. It uses eval() which is not portable. "
    "Use evidence.validator.EvidenceValidator instead (canonical validator with JSON checks).",
    DeprecationWarning,
    stacklevel=2
)

class EvidenceValidationResult:
    """Result of evidence validation"""
    def __init__(self, valid: bool, errors: List[str], warnings: List[str] = None):
        self.valid = valid
        self.errors = errors
        self.warnings = warnings or []

class EvidenceValidator:
    """Validate evidence against verb contracts"""
    
    def validate(self, verb_def: VerbDefinition, evidence: Dict[str, Any]) -> EvidenceValidationResult:
        """Validate evidence against verb's evidence contract"""
        errors = []
        warnings = []
        
        contract = verb_def.evidence_contract
        
        # Check required artifacts
        artifacts = evidence.get("artifacts", {})
        for artifact_type in contract.required_artifacts:
            if artifact_type not in artifacts:
                errors.append(f"Missing required artifact: {artifact_type}")
        
        # Check verify expressions
        for check_expr in contract.verify_checks:
            try:
                result = self._evaluate_check(check_expr, evidence)
                if not result:
                    errors.append(f"Verification check failed: {check_expr}")
            except Exception as e:
                warnings.append(f"Could not evaluate check '{check_expr}': {e}")
        
        # Check expected outputs
        output = evidence.get("output", {})
        for key, expected_value in contract.expected_outputs.items():
            actual_value = output.get(key)
            if actual_value != expected_value:
                errors.append(f"Expected {key}={expected_value}, got {actual_value}")
        
        return EvidenceValidationResult(
            valid=len(errors) == 0,
            errors=errors,
            warnings=warnings
        )
    
    def _evaluate_check(self, check_expr: str, evidence: Dict[str, Any]) -> bool:
        """Evaluate a verification check expression"""
        try:
            import re
            
            # Replace references like "output.field" with actual values
            pattern = r'(\w+)\.(\w+)'
            matches = re.findall(pattern, check_expr)
            
            eval_context = {}
            for obj_name, field_name in matches:
                if obj_name in evidence:
                    obj = evidence[obj_name]
                    if isinstance(obj, dict) and field_name in obj:
                        eval_context[f"{obj_name}_{field_name}"] = obj[field_name]
            
            # Replace in expression
            eval_expr = check_expr
            for obj_name, field_name in matches:
                eval_expr = eval_expr.replace(
                    f"{obj_name}.{field_name}",
                    f"{obj_name}_{field_name}"
                )
            
            # Normalize
            eval_expr = eval_expr.replace("==", "==").replace("!=", "!=")
            eval_expr = eval_expr.replace("true", "True").replace("false", "False")
            
            # Safe evaluation
            result = eval(eval_expr, {"__builtins__": {}}, eval_context)
            return bool(result)
        except Exception:
            return False

