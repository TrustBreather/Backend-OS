#!/usr/bin/env python3
"""
Generate Kernel Contract Snapshot from OpenAPI spec
Run this when kernel API is stable to create/update snapshot
"""
import json
import pathlib
import sys
import yaml
from datetime import datetime

# Add parent directory to path
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))

from tools.check_kernel_contract import extract_kernel_endpoints

def main():
    """Generate snapshot"""
    root_dir = pathlib.Path(__file__).parent.parent
    openapi_path = root_dir / "openapi.yaml"
    snapshot_path = root_dir / "kernel_contract_snapshot.v0.1.json"
    
    if not openapi_path.exists():
        print(f"ERROR: {openapi_path} not found")
        return
    
    # Load OpenAPI spec
    with open(openapi_path, 'r', encoding='utf-8') as f:
        spec = yaml.safe_load(f)
    
    info = spec.get('info', {})
    
    # Extract endpoints
    endpoints = extract_kernel_endpoints(openapi_path)
    
    # Create snapshot
    snapshot = {
        "snapshot_format": "backendos.kernel_contract_snapshot.v0.1",
        "generated_from": "openapi.yaml",
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "kernel_api_title": info.get('title', ''),
        "kernel_api_version": info.get('version', ''),
        "endpoints": endpoints
    }
    
    # Write snapshot
    with open(snapshot_path, 'w', encoding='utf-8') as f:
        json.dump(snapshot, f, indent=2, ensure_ascii=False)
    
    print(f"Generated kernel contract snapshot: {snapshot_path}")
    print(f"  Kernel API: {info.get('title')} {info.get('version')}")
    print(f"  Endpoints: {len(endpoints)}")
    print()
    print("Next steps:")
    print("  1. Review the snapshot")
    print("  2. Commit to git")
    print("  3. CI will enforce this snapshot going forward")

if __name__ == "__main__":
    main()

