#!/usr/bin/env python3
"""
Safe Mode Smoke Test - Manual verification script
Run as Administrator to test safe mode registry operations
"""
import sys
import pathlib
import io

# Fix Windows console encoding
if sys.platform == 'win32':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')

# Add parent directory to path
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))

from windows_service.safe_mode_support import (
    check_admin, get_boot_mode, is_safe_mode,
    register_service_safe_mode, unregister_service_safe_mode,
    is_service_whitelisted
)

def main():
    """Run smoke tests"""
    print("=" * 70)
    print("Safe Mode Registry Smoke Test")
    print("=" * 70)
    print()
    
    # Check admin
    if not check_admin():
        print("[ERROR] Administrator privileges required")
        print("Please run as Administrator")
        sys.exit(1)
    
    print("[OK] Running as Administrator")
    print()
    
    # Check boot mode
    boot_mode = get_boot_mode()
    print(f"Boot Mode: {boot_mode}")
    print(f"Safe Mode: {is_safe_mode()}")
    print()
    
    service_name = "GPTAgentService"
    mode = "Network"
    
    # Test 1: Verify not whitelisted initially
    print("Test 1: Check initial state")
    whitelisted = is_service_whitelisted(service_name, mode)
    print(f"  Service whitelisted: {whitelisted}")
    if whitelisted:
        print("  [WARN] Service already whitelisted, will unregister first")
        unregister_service_safe_mode(service_name, mode)
    print()
    
    # Test 2: Register
    print("Test 2: Register service")
    result = register_service_safe_mode(service_name, mode)
    if not result:
        print("[ERROR] Registration failed")
        sys.exit(1)
    print()
    
    # Test 3: Verify whitelisted
    print("Test 3: Verify whitelisted")
    whitelisted = is_service_whitelisted(service_name, mode)
    if whitelisted:
        print(f"  [OK] Service '{service_name}' is whitelisted")
    else:
        print(f"  [ERROR] Service '{service_name}' is NOT whitelisted")
        sys.exit(1)
    print()
    
    # Test 4: Unregister
    print("Test 4: Unregister service")
    result = unregister_service_safe_mode(service_name, mode)
    if not result:
        print("[ERROR] Unregistration failed")
        sys.exit(1)
    print()
    
    # Test 5: Verify not whitelisted
    print("Test 5: Verify unregistered")
    whitelisted = is_service_whitelisted(service_name, mode)
    if not whitelisted:
        print(f"  [OK] Service '{service_name}' is NOT whitelisted (expected)")
    else:
        print(f"  [ERROR] Service '{service_name}' is still whitelisted")
        sys.exit(1)
    print()
    
    print("=" * 70)
    print("[OK] All smoke tests passed!")
    print("=" * 70)

if __name__ == "__main__":
    main()

