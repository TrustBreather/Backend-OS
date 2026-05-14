#!/usr/bin/env python3
"""
Kernel Contract Checker - Validate OpenAPI against committed snapshot
Enforces 2-plane contract: Kernel plane MUST remain stable
"""
import json
import sys
import pathlib
from typing import Dict, List, Any, Optional
import yaml

def extract_kernel_endpoints(openapi_path: pathlib.Path) -> List[Dict[str, Any]]:
    """
    Extract kernel endpoints from OpenAPI spec
    Kernel = all paths EXCEPT /v1/devices/*
    """
    with open(openapi_path, 'r', encoding='utf-8') as f:
        spec = yaml.safe_load(f)
    
    endpoints = []
    paths = spec.get('paths', {})
    
    for path, methods in paths.items():
        # Skip device plane
        if path.startswith('/v1/devices'):
            continue
        
        for method, operation in methods.items():
            if method.lower() not in ['get', 'post', 'put', 'delete', 'patch']:
                continue
            
            endpoint = {
                "method": method.upper(),
                "path": path,
                "operationId": operation.get('operationId', ''),
                "summary": operation.get('summary', ''),
                "x_openai_isConsequential": operation.get('x-openai-isConsequential', False),
                "request_schema_ref": None,
                "response_schema_refs": {},
                "parameters": []
            }
            
            # Extract request body schema
            if 'requestBody' in operation:
                content = operation['requestBody'].get('content', {})
                if 'application/json' in content:
                    schema_ref = content['application/json'].get('schema', {}).get('$ref', '')
                    if schema_ref:
                        endpoint["request_schema_ref"] = schema_ref
            
            # Extract response schemas
            responses = operation.get('responses', {})
            for status_code, response in responses.items():
                if 'content' in response and 'application/json' in response['content']:
                    schema_ref = response['content']['application/json'].get('schema', {}).get('$ref', '')
                    if schema_ref:
                        endpoint["response_schema_refs"][status_code] = schema_ref
            
            # Extract parameters
            for param in operation.get('parameters', []):
                endpoint["parameters"].append({
                    "name": param.get('name', ''),
                    "in": param.get('in', ''),
                    "required": param.get('required', False),
                    "schema": param.get('schema', {})
                })
            
            endpoints.append(endpoint)
    
    return sorted(endpoints, key=lambda x: (x['path'], x['method']))


def load_snapshot(snapshot_path: pathlib.Path) -> Dict[str, Any]:
    """Load committed snapshot"""
    with open(snapshot_path, 'r', encoding='utf-8') as f:
        return json.load(f)


def compare_endpoints(current: List[Dict], snapshot: List[Dict]) -> tuple[List[str], List[str]]:
    """
    Compare current endpoints with snapshot
    Returns: (errors, warnings)
    """
    errors = []
    warnings = []
    
    # Build lookup by (method, path)
    snapshot_map = {(e['method'], e['path']): e for e in snapshot}
    current_map = {(e['method'], e['path']): e for e in current}
    
    # Check for removed endpoints (BREAKING)
    for key, endpoint in snapshot_map.items():
        if key not in current_map:
            errors.append(f"BREAKING: Endpoint removed: {endpoint['method']} {endpoint['path']}")
    
    # Check for changed endpoints
    for key, current_endpoint in current_map.items():
        if key not in snapshot_map:
            # New endpoint - OK (minor change)
            warnings.append(f"NEW: Endpoint added: {current_endpoint['method']} {current_endpoint['path']}")
            continue
        
        snapshot_endpoint = snapshot_map[key]
        
        # Check operationId (BREAKING if changed)
        if current_endpoint.get('operationId') != snapshot_endpoint.get('operationId'):
            errors.append(
                f"BREAKING: operationId changed for {key[0]} {key[1]}: "
                f"{snapshot_endpoint.get('operationId')} -> {current_endpoint.get('operationId')}"
            )
        
        # Check request schema (BREAKING if changed)
        if current_endpoint.get('request_schema_ref') != snapshot_endpoint.get('request_schema_ref'):
            old_ref = snapshot_endpoint.get('request_schema_ref')
            new_ref = current_endpoint.get('request_schema_ref')
            if old_ref and new_ref and old_ref != new_ref:
                errors.append(
                    f"BREAKING: Request schema changed for {key[0]} {key[1]}: "
                    f"{old_ref} -> {new_ref}"
                )
        
        # Check response schemas (BREAKING if 200/201 removed or changed)
        snapshot_responses = snapshot_endpoint.get('response_schema_refs', {})
        current_responses = current_endpoint.get('response_schema_refs', {})
        
        for status in ['200', '201']:
            if status in snapshot_responses and status not in current_responses:
                errors.append(
                    f"BREAKING: Response {status} removed for {key[0]} {key[1]}"
                )
            elif status in snapshot_responses and status in current_responses:
                if snapshot_responses[status] != current_responses[status]:
                    errors.append(
                        f"BREAKING: Response {status} schema changed for {key[0]} {key[1]}: "
                        f"{snapshot_responses[status]} -> {current_responses[status]}"
                    )
        
        # Check parameters (warn if required params added/changed)
        snapshot_params = {p['name']: p for p in snapshot_endpoint.get('parameters', [])}
        current_params = {p['name']: p for p in current_endpoint.get('parameters', [])}
        
        for param_name, snapshot_param in snapshot_params.items():
            if param_name not in current_params:
                if snapshot_param.get('required', False):
                    errors.append(
                        f"BREAKING: Required parameter '{param_name}' removed from {key[0]} {key[1]}"
                    )
                else:
                    warnings.append(
                        f"Optional parameter '{param_name}' removed from {key[0]} {key[1]}"
                    )
            else:
                current_param = current_params[param_name]
                # Check if required status changed
                if snapshot_param.get('required', False) != current_param.get('required', False):
                    if current_param.get('required', False):
                        errors.append(
                            f"BREAKING: Parameter '{param_name}' became required in {key[0]} {key[1]}"
                        )
                    else:
                        warnings.append(
                            f"Parameter '{param_name}' became optional in {key[0]} {key[1]}"
                        )
    
    return errors, warnings


def validate_snapshot_schema(snapshot_path: pathlib.Path, schema_path: pathlib.Path) -> bool:
    """Validate snapshot against schema"""
    try:
        import jsonschema
    except ImportError:
        print("WARNING: jsonschema not installed, skipping schema validation")
        return True
    
    with open(snapshot_path, 'r', encoding='utf-8') as f:
        snapshot = json.load(f)
    
    with open(schema_path, 'r', encoding='utf-8') as f:
        schema = json.load(f)
    
    try:
        jsonschema.validate(snapshot, schema)
        return True
    except jsonschema.ValidationError as e:
        print(f"ERROR: Snapshot schema validation failed:")
        print(f"  {e.message}")
        print(f"  Path: {'.'.join(str(p) for p in e.path)}")
        return False


def main():
    """Main checker"""
    root_dir = pathlib.Path(__file__).parent.parent
    openapi_path = root_dir / "openapi.yaml"
    snapshot_path = root_dir / "kernel_contract_snapshot.v0.1.json"
    schema_path = root_dir / "kernel_contract_snapshot.schema.json"
    
    if not openapi_path.exists():
        print(f"ERROR: {openapi_path} not found")
        sys.exit(1)
    
    if not snapshot_path.exists():
        print(f"ERROR: {snapshot_path} not found")
        print("Run: python tools/generate_kernel_snapshot.py to create snapshot")
        sys.exit(1)
    
    print("=" * 70)
    print("Kernel Contract Checker")
    print("=" * 70)
    print()
    
    # Validate snapshot schema first
    if schema_path.exists():
        print(f"Validating snapshot schema...")
        if not validate_snapshot_schema(snapshot_path, schema_path):
            sys.exit(1)
        print("  [OK] Snapshot schema valid")
    else:
        print("WARNING: Schema file not found, skipping schema validation")
    print()
    
    # Extract current endpoints
    print(f"Extracting kernel endpoints from {openapi_path}...")
    current_endpoints = extract_kernel_endpoints(openapi_path)
    print(f"  Found {len(current_endpoints)} kernel endpoints")
    
    # Load snapshot
    print(f"Loading snapshot from {snapshot_path}...")
    snapshot = load_snapshot(snapshot_path)
    snapshot_endpoints = snapshot.get('endpoints', [])
    print(f"  Snapshot has {len(snapshot_endpoints)} endpoints")
    
    # Compare
    print("\nComparing...")
    errors, warnings = compare_endpoints(current_endpoints, snapshot_endpoints)
    
    # Report
    if warnings:
        print(f"\n[WARNINGS] {len(warnings)} warning(s):")
        for warning in warnings:
            print(f"  - {warning}")
    
    if errors:
        print(f"\n[ERRORS] {len(errors)} breaking change(s):")
        for error in errors:
            print(f"  - {error}")
        print("\n[FAIL] Kernel contract has breaking changes!")
        print("If this is intentional, bump Kernel Contract Version (KCV) MAJOR")
        print("and update kernel_contract_snapshot.v0.1.json")
        sys.exit(1)
    
    print("\n[OK] Kernel contract is stable (no breaking changes)")
    if warnings:
        print(f"  ({len(warnings)} additive change(s) detected - OK for minor version)")
    sys.exit(0)


if __name__ == "__main__":
    main()

