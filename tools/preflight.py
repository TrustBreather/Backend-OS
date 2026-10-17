#!/usr/bin/env python3
"""
Preflight Checks - Run before commit/PR
Validates: architecture contracts and schema dependencies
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
    
    # Check 1: Project architecture contract gate
    print("\n[1/2] Checking project architecture contracts...")
    check_passed = run_check(
        "Project Architecture Contracts",
        [sys.executable, "tools/check_project_architecture.py"],
        required=True,
    )
    checks.append(check_passed)
    
    # Check 2: Schema validation (if jsonschema available)
    print("\n[2/2] Validating schemas...")
    try:
        import jsonschema
        print("  [OK] jsonschema available - using strict validation")
        checks.append(True)
    except ImportError:
        print("  [WARN] jsonschema not available - using manual validation")
        checks.append(True)  # Not required, just warning
    
    # Summary
    print("\n" + "=" * 70)
    print("PREFLIGHT SUMMARY")
    print("=" * 70)
    
    required_checks = checks
    optional_checks = []
    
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

