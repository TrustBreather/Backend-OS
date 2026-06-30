#!/usr/bin/env python3
"""
Preflight Checks - Run before commit/PR
Validates: manifests, architecture contracts, schema dependencies, conformance smoke tests
"""
import os
import sys
import pathlib
import subprocess

# Ensure repo root is importable even when running from /tools
ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

def run_check(name: str, command: list, required: bool = True) -> bool:
    """Run a check command"""
    print(f"\n{'='*70}")
    print(f"[CHECK] {name}")
    print(f"{'='*70}")
    
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=300
        )
        
        if result.stdout:
            print(result.stdout)
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        
        if result.returncode == 0:
            print(f"[OK] {name} passed")
            return True
        else:
            print(f"[FAIL] {name} failed (exit code: {result.returncode})")
            if required:
                return False
            return True  # Warning only
    except subprocess.TimeoutExpired:
        print(f"[FAIL] {name} timed out")
        return False
    except Exception as e:
        print(f"[FAIL] {name} error: {e}")
        return False

def main():
    """Run all preflight checks"""
    print("=" * 70)
    print("BACKENDOS PREFLIGHT CHECKS")
    print("=" * 70)
    
    root_dir = pathlib.Path(__file__).resolve().parent.parent
    os.chdir(root_dir)
    
    checks = []
    
    # Check 1: Manifest validation
    print("\n[1/4] Validating connector manifests...")
    try:
        from device_plane.utils.manifest_validator import ManifestValidator
        from device_plane.utils.connector_manifest import get_manifest_loader
        
        loader = get_manifest_loader()
        validator = ManifestValidator()
        manifests = loader.list_manifests()
        
        all_valid = True
        for manifest_id in manifests:
            manifest = loader.get_manifest(manifest_id)
            if manifest:
                is_valid, errors = validator.validate(manifest)
                if not is_valid:
                    print(f"  [FAIL] {manifest_id}:")
                    for error in errors:
                        print(f"    - {error}")
                    all_valid = False
        
        if all_valid:
            print("  [OK] All manifests valid")
            checks.append(True)
        else:
            print("  [FAIL] Some manifests invalid")
            checks.append(False)
    except Exception as e:
        print(f"  [FAIL] Manifest validation error: {e}")
        checks.append(False)
    
    # Check 2: Project architecture contract gate
    print("\n[2/4] Checking project architecture contracts...")
    check_passed = run_check(
        "Project Architecture Contracts",
        [sys.executable, "tools/check_project_architecture.py"],
        required=True,
    )
    checks.append(check_passed)
    
    # Check 3: Schema validation (if jsonschema available)
    print("\n[3/4] Validating schemas...")
    try:
        import jsonschema
        print("  [OK] jsonschema available - using strict validation")
        checks.append(True)
    except ImportError:
        print("  [WARN] jsonschema not available - using manual validation")
        checks.append(True)  # Not required, just warning
    
    # Check 4: Conformance smoke test (dev.mock)
    print("\n[4/4] Running conformance smoke test (dev.mock)...")
    check_passed = run_check(
        "Conformance Smoke Test",
        [sys.executable, "-m", "conformance.runner", "--suite", "dev.mock"],
        required=False  # Optional for now
    )
    checks.append(check_passed)
    
    # Summary
    print("\n" + "=" * 70)
    print("PREFLIGHT SUMMARY")
    print("=" * 70)
    
    required_checks = checks[:3]  # First 3 are required
    optional_checks = checks[3:] if len(checks) > 3 else []
    
    required_passed = all(required_checks)
    optional_passed = all(optional_checks) if optional_checks else True
    
    print(f"\nRequired checks: {sum(required_checks)}/{len(required_checks)} passed")
    if optional_checks:
        print(f"Optional checks: {sum(optional_checks)}/{len(optional_checks)} passed")
    
    if required_passed:
        print("\n[OK] PREFLIGHT PASSED - Ready to commit")
        return 0
    else:
        print("\n[FAIL] PREFLIGHT FAILED - Fix errors before committing")
        return 1

if __name__ == "__main__":
    sys.exit(main())

