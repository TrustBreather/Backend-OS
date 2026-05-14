"""
Playbook Condition Evaluator - Safe evaluation of playbook conditions (NO eval)
Replaces eval() usage in playbook_executor.py
"""
from typing import Dict, Any, Optional
import re


def evaluate_condition(condition: str, step_outputs: Dict[str, Any]) -> bool:
    """
    Evaluate a playbook condition expression safely (NO eval)
    
    Supports:
    - Simple comparisons: "step.field == value", "step.field != value"
    - Boolean ops: "step1.field1 == value1 and step2.field2 == value2"
    - Existence: "step.field exists"
    
    Args:
        condition: Condition expression string
        step_outputs: Dict mapping step_id -> step output dict
    
    Returns:
        True if condition passes, False otherwise
    """
    if not condition or not condition.strip():
        return True  # Empty condition = pass
    
    condition = condition.strip()
    
    # Handle boolean ops
    if " and " in condition.lower():
        parts = re.split(r'\s+and\s+', condition, flags=re.IGNORECASE)
        return all(evaluate_condition(p.strip(), step_outputs) for p in parts)
    
    if " or " in condition.lower():
        parts = re.split(r'\s+or\s+', condition, flags=re.IGNORECASE)
        return any(evaluate_condition(p.strip(), step_outputs) for p in parts)
    
    # Handle "exists" / "not exists"
    exists_match = re.match(r'^(\w+(?:\.\w+)*)\s+(?:not\s+)?exists$', condition, re.IGNORECASE)
    if exists_match:
        field_path = exists_match.group(1)
        value = _get_nested_value_from_steps(field_path, step_outputs)
        is_not = "not" in condition.lower()
        exists = value is not None
        return not exists if is_not else exists
    
    # Handle comparisons: "step.field == value", "step.field != value", etc.
    comp_pattern = r'^(\w+(?:\.\w+)*)\s*(==|!=|<|>|<=|>=)\s*(.+)$'
    match = re.match(comp_pattern, condition)
    if match:
        field_path = match.group(1)
        op = match.group(2)
        expected_str = match.group(3).strip()
        
        actual = _get_nested_value_from_steps(field_path, step_outputs)
        expected = _parse_value(expected_str)
        
        if actual is None:
            return False
        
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
    
    # Fallback: simple field existence check
    if re.match(r'^\w+(?:\.\w+)*$', condition):
        value = _get_nested_value_from_steps(condition, step_outputs)
        return value is not None and bool(value)
    
    # Unknown condition - default to False (skip step)
    return False


def _get_nested_value_from_steps(path: str, step_outputs: Dict[str, Any]) -> Any:
    """
    Get nested value from step outputs using dot notation
    e.g., "diagnose.queue_stuck" -> step_outputs["diagnose"]["queue_stuck"]
    """
    parts = path.split('.', 1)  # Split into step_id and field_path
    if len(parts) < 2:
        return None
    
    step_id = parts[0]
    field_path = parts[1]
    
    if step_id not in step_outputs:
        return None
    
    step_output = step_outputs[step_id]
    if not isinstance(step_output, dict):
        return None
    
    # Navigate nested path
    current = step_output
    for part in field_path.split('.'):
        if isinstance(current, dict):
            current = current.get(part)
        elif hasattr(current, part):
            current = getattr(current, part)
        else:
            return None
        if current is None:
            return None
    
    return current


def _parse_value(value_str: str) -> Any:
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

