#!/usr/bin/env python3
"""
Check manifest validation status - identify rejected manifests and errors
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from device_plane.utils.connector_manifest import ConnectorManifestLoader

def main():
    loader = ConnectorManifestLoader(manifests_dir=Path("connectors"))
    manifests = loader._manifests
    
    print(f"\n{'='*60}")
    print("MANIFEST VALIDATION STATUS")
    print(f"{'='*60}\n")
    
    eligible = {k: v for k, v in manifests.items() if not v.get('_rejected', False)}
    rejected = {k: v for k, v in manifests.items() if v.get('_rejected', False)}
    
    print(f"Total manifests loaded: {len(manifests)}")
    print(f"Eligible manifests: {len(eligible)} ✅")
    print(f"Rejected manifests: {len(rejected)} ⚠️")
    
    if eligible:
        print(f"\n✅ Eligible Manifests:")
        for manifest_id in sorted(eligible.keys()):
            manifest = eligible[manifest_id]
            capabilities = manifest.get("capabilities", [])
            print(f"  - {manifest_id}: {len(capabilities)} capabilities")
    
    if rejected:
        print(f"\n⚠️ Rejected Manifests (validation errors):")
        for manifest_id, manifest in sorted(rejected.items()):
            errors = manifest.get("_validation_errors", [])
            print(f"\n  {manifest_id}:")
            for error in errors[:5]:  # Show first 5 errors
                print(f"    - {error}")
            if len(errors) > 5:
                print(f"    ... and {len(errors) - 5} more errors")
    
    print(f"\n{'='*60}")
    if rejected:
        print("⚠️ Some manifests have validation errors (they are rejected but kept for inspection)")
        return 1
    else:
        print("✅ All manifests are valid")
        return 0

if __name__ == "__main__":
    sys.exit(main())
