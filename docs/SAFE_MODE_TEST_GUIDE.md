# Safe Mode Test Guide - Hướng Dẫn Test Safe Mode

**Date**: 2026-01-08  
**Purpose**: Hướng dẫn chi tiết cách test safe mode với admin rights và safe mode network

---

## 📋 Test Scenarios

### Scenario 1: Test với Admin Rights (Normal Mode)

**Mục đích**: Test registry whitelist operations (cần admin để write registry)

**Requirements**:
- ✅ Run PowerShell/Command Prompt as Administrator
- ✅ Backend đang chạy (normal mode)
- ✅ Không cần boot vào safe mode

**Steps**:

#### 1.1. Verify Admin Rights
```powershell
# Run PowerShell as Administrator
# Check admin status
python -c "from safe_mode_support import check_admin; print('Admin:', check_admin())"
# Expected: Admin: True
```

#### 1.2. Run Safe Mode Smoke Test
```powershell
# Run as Administrator
python tools/safe_mode_smoke.py
```

**Expected Output**:
```
[OK] Running as Administrator
Boot Mode: normal
Safe Mode: False

Test 1: Check initial state
  Service whitelisted: False

Test 2: Register service
[OK] Service 'GPTAgentService' registered for Safe Mode (Network)

Test 3: Verify whitelisted
  [OK] Service 'GPTAgentService' is whitelisted

Test 4: Unregister service
[OK] Service unregistered

Test 5: Verify unregistered
  [OK] Service 'GPTAgentService' is NOT whitelisted (expected)

[OK] All smoke tests passed!
```

#### 1.3. Run Stress Suite với Admin
```powershell
# Run as Administrator
python tools/stress_suite_runner.py conformance/tests/destructive_tests.json --profile ci_strict
```

**Expected**: Tests với `requires.admin: true` → PASS (không SKIP)

---

### Scenario 2: Test trong Safe Mode Network

**Mục đích**: Test service auto-start trong safe mode network

**Requirements**:
- ✅ Service đã được whitelist (cần admin để register)
- ✅ Boot vào Safe Mode with Networking
- ✅ Service tự động start

**Steps**:

#### 2.1. Register Service (Normal Mode, as Admin)

**Bước 1**: Run PowerShell as Administrator

**Bước 2**: Register service
```powershell
python tools/safe_mode_smoke.py
# Hoặc
python -c "from safe_mode_support import register_service_safe_mode; register_service_safe_mode('GPTAgentService', 'Network')"
```

**Bước 3**: Verify whitelisted
```powershell
python -c "from safe_mode_support import is_service_whitelisted; print('Whitelisted:', is_service_whitelisted('GPTAgentService', 'Network'))"
# Expected: Whitelisted: True
```

#### 2.2. Boot vào Safe Mode Network

**Cách 1: Windows Settings**
1. Windows Settings → Update & Security → Recovery
2. Advanced startup → Restart now
3. Troubleshoot → Advanced options → Startup Settings
4. Restart → Chọn **"Safe Mode with Networking"** (F5)

**Cách 2: Command Line (as Admin)**
```powershell
# Reboot vào safe mode network
bcdedit /set {current} safeboot network
shutdown /r /t 0

# Sau khi test xong, boot lại normal mode:
bcdedit /deletevalue {current} safeboot
shutdown /r /t 0
```

#### 2.3. Verify Service Starts (trong Safe Mode Network)

**Trong Safe Mode Network**:

**Bước 1**: Check boot mode
```powershell
python -c "from safe_mode_support import get_boot_mode, is_safe_mode; print('Boot Mode:', get_boot_mode()); print('Safe Mode:', is_safe_mode())"
# Expected: Boot Mode: safe_network, Safe Mode: True
```

**Bước 2**: Check service status
```powershell
Get-Service GPTAgentService
# Expected: Service should be Running
```

**Bước 3**: Check backend health
```powershell
# Backend should be running
curl http://localhost:3210/health
# Expected: {"ok": true}
```

**Bước 4**: Run tests
```powershell
python tools/stress_suite_runner.py conformance/tests/destructive_tests.json --profile ci_strict --phase safe_network
```

**Expected**: Tests với `requires.safe_mode: "safe_network"` → PASS (không SKIP)

#### 2.4. Cleanup (sau khi test xong)

**Boot lại Normal Mode**:
```powershell
# Run as Administrator
bcdedit /deletevalue {current} safeboot
shutdown /r /t 0
```

---

## 🔧 Test Scripts

### Script 1: Test Admin Operations

Tạo file `test_admin_operations.py`:

```python
#!/usr/bin/env python3
"""
Test Admin Operations - Run as Administrator
"""
import sys
import pathlib

# Fix encoding
if sys.platform == "win32":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')

# Add parent directory to path
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))

from safe_mode_support import (
    check_admin, get_boot_mode, is_safe_mode,
    register_service_safe_mode, unregister_service_safe_mode,
    is_service_whitelisted
)

def main():
    print("=" * 70)
    print("Admin Operations Test")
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
    
    # Test registry operations
    print("Test: Register service")
    result = register_service_safe_mode(service_name, mode)
    if not result:
        print("[ERROR] Registration failed")
        sys.exit(1)
    print()
    
    print("Test: Verify whitelisted")
    whitelisted = is_service_whitelisted(service_name, mode)
    if whitelisted:
        print(f"  [OK] Service '{service_name}' is whitelisted")
    else:
        print(f"  [ERROR] Service '{service_name}' is NOT whitelisted")
        sys.exit(1)
    print()
    
    print("Test: Unregister service")
    result = unregister_service_safe_mode(service_name, mode)
    if not result:
        print("[ERROR] Unregistration failed")
        sys.exit(1)
    print()
    
    print("Test: Verify unregistered")
    whitelisted = is_service_whitelisted(service_name, mode)
    if not whitelisted:
        print(f"  [OK] Service '{service_name}' is NOT whitelisted (expected)")
    else:
        print(f"  [ERROR] Service '{service_name}' is still whitelisted")
        sys.exit(1)
    print()
    
    print("=" * 70)
    print("[OK] All admin operations tests passed!")
    print("=" * 70)

if __name__ == "__main__":
    main()
```

### Script 2: Test Safe Mode Network

Tạo file `test_safe_mode_network.py`:

```python
#!/usr/bin/env python3
"""
Test Safe Mode Network - Run trong Safe Mode Network
"""
import sys
import pathlib
import requests
from dotenv import load_dotenv
import os

# Fix encoding
if sys.platform == "win32":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')

# Add parent directory to path
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))

load_dotenv()

from safe_mode_support import get_boot_mode, is_safe_mode, is_service_whitelisted

BASE_URL = os.getenv("GPT_AGENT_URL", "http://localhost:3210")
TOKEN = os.getenv("GPT_AGENT_TOKEN", "dev-token-change-me")
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}

def main():
    print("=" * 70)
    print("Safe Mode Network Test")
    print("=" * 70)
    print()
    
    # Check boot mode
    boot_mode = get_boot_mode()
    safe_mode = is_safe_mode()
    
    print(f"Boot Mode: {boot_mode}")
    print(f"Safe Mode: {safe_mode}")
    print()
    
    if boot_mode != "safe_network":
        print(f"[WARN] Not in safe mode network (current: {boot_mode})")
        print("       For full test, boot into safe mode network first")
        print()
    
    # Check service whitelisted
    service_name = "GPTAgentService"
    whitelisted = is_service_whitelisted(service_name, "Network")
    print(f"Service whitelisted: {whitelisted}")
    if not whitelisted:
        print(f"[WARN] Service '{service_name}' is not whitelisted")
        print("       Register service in normal mode (as admin) first")
        print()
    
    # Check backend health
    print("Test: Backend health check")
    try:
        resp = requests.get(f"{BASE_URL}/health", timeout=5)
        if resp.status_code == 200:
            print(f"  [OK] Backend is running")
        else:
            print(f"  [ERROR] Backend returned HTTP {resp.status_code}")
            sys.exit(1)
    except Exception as e:
        print(f"  [ERROR] Backend not reachable: {e}")
        print("         Service may not be running")
        sys.exit(1)
    print()
    
    # Check system health
    print("Test: System health endpoint")
    try:
        resp = requests.get(f"{BASE_URL}/v1/system/health", headers=HEADERS, timeout=5)
        if resp.status_code == 200:
            health_data = resp.json()
            print(f"  [OK] System health: {health_data.get('status', 'unknown')}")
            print(f"       Safe mode: {health_data.get('safe_mode', False)}")
            print(f"       Network: {health_data.get('network_available', False)}")
        else:
            print(f"  [ERROR] System health returned HTTP {resp.status_code}")
            sys.exit(1)
    except Exception as e:
        print(f"  [ERROR] System health check failed: {e}")
        sys.exit(1)
    print()
    
    print("=" * 70)
    print("[OK] Safe mode network tests passed!")
    print("=" * 70)

if __name__ == "__main__":
    main()
```

---

## 📝 Step-by-Step Test Plan

### Phase 1: Normal Mode với Admin Rights

**Prerequisites**:
- Windows machine
- Python installed
- Backend code available

**Steps**:

1. **Open PowerShell as Administrator**
   - Right-click PowerShell → Run as Administrator

2. **Navigate to project directory**
   ```powershell
   cd "C:\Users\NCO\OneDrive\Desktop\test workflow\branch\protocol v2\protocol"
   ```

3. **Verify admin status**
   ```powershell
   python -c "from safe_mode_support import check_admin; print('Admin:', check_admin())"
   ```

4. **Run safe mode smoke test**
   ```powershell
   python tools/safe_mode_smoke.py
   ```

5. **Run stress suite với admin**
   ```powershell
   python tools/stress_suite_runner.py conformance/tests/destructive_tests.json --profile ci_strict
   ```

**Expected Results**:
- ✅ Safe mode smoke test: All tests PASS
- ✅ Stress suite: Tests với `requires.admin: true` → PASS (không SKIP)

---

### Phase 2: Safe Mode Network

**Prerequisites**:
- Phase 1 completed (service whitelisted)
- Service installed và configured

**Steps**:

1. **Register Service (Normal Mode, as Admin)**
   ```powershell
   # Run PowerShell as Administrator
   python tools/safe_mode_smoke.py
   # Verify: Service whitelisted: True
   ```

2. **Install Service (nếu chưa install)**
   ```powershell
   # Run as Administrator
   python install_service.py
   ```

3. **Boot vào Safe Mode Network**
   - Windows Settings → Recovery → Advanced startup
   - Hoặc: `bcdedit /set {current} safeboot network` + `shutdown /r /t 0`

4. **Verify trong Safe Mode Network**
   ```powershell
   # Check boot mode
   python -c "from safe_mode_support import get_boot_mode, is_safe_mode; print('Boot Mode:', get_boot_mode()); print('Safe Mode:', is_safe_mode())"
   # Expected: Boot Mode: safe_network, Safe Mode: True
   
   # Check service
   Get-Service GPTAgentService
   # Expected: Status: Running
   
   # Check backend
   curl http://localhost:3210/health
   # Expected: {"ok": true}
   ```

5. **Run Tests**
   ```powershell
   python tools/stress_suite_runner.py conformance/tests/destructive_tests.json --profile ci_strict --phase safe_network
   ```

6. **Boot lại Normal Mode**
   ```powershell
   # Run as Administrator (sau khi boot lại normal mode)
   bcdedit /deletevalue {current} safeboot
   ```

**Expected Results**:
- ✅ Boot mode detection: `safe_network`
- ✅ Service auto-starts
- ✅ Backend accessible
- ✅ Tests với `requires.safe_mode: "safe_network"` → PASS

---

## 🔍 Verification Checklist

### Admin Tests (Normal Mode):
- [ ] Run PowerShell as Administrator
- [ ] `check_admin()` returns `True`
- [ ] `register_service_safe_mode()` succeeds
- [ ] `is_service_whitelisted()` returns `True` after registration
- [ ] `unregister_service_safe_mode()` succeeds
- [ ] `is_service_whitelisted()` returns `False` after unregistration
- [ ] Stress suite tests với `requires.admin: true` → PASS (không SKIP)

### Safe Mode Network Tests:
- [ ] Service whitelisted (done in normal mode as admin)
- [ ] Boot vào safe mode network
- [ ] `get_boot_mode()` returns `"safe_network"`
- [ ] `is_safe_mode()` returns `True`
- [ ] Service status: Running
- [ ] Backend health: `{"ok": true}`
- [ ] System health endpoint accessible
- [ ] Tests với `requires.safe_mode: "safe_network"` → PASS (không SKIP)

---

## ⚠️ Important Notes

### 1. Admin Rights Required
- Registry operations (whitelist) cần admin rights
- Run PowerShell/Command Prompt as Administrator
- Verify với `check_admin()` trước khi test

### 2. Safe Mode Network Boot
- **Warning**: Boot vào safe mode sẽ disable nhiều services
- **Backup**: Backup important data trước khi boot
- **Recovery**: Có thể boot lại normal mode bằng `bcdedit /deletevalue {current} safeboot`

### 3. Service Installation
- Service phải được install trước khi whitelist
- Use `install_service.py` để install
- Verify service exists: `Get-Service GPTAgentService`

### 4. Test Isolation
- Test admin operations trong normal mode (không cần safe mode)
- Test safe mode network sau khi đã whitelist service
- Cleanup: Unregister service sau khi test xong (optional)

---

## 🎯 Quick Test Commands

### Test Admin Operations:
```powershell
# Run PowerShell as Administrator
cd "C:\Users\NCO\OneDrive\Desktop\test workflow\branch\protocol v2\protocol"
python tools/safe_mode_smoke.py
```

### Test Safe Mode Network:
```powershell
# Trong Safe Mode Network
cd "C:\Users\NCO\OneDrive\Desktop\test workflow\branch\protocol v2\protocol"
python -c "from safe_mode_support import get_boot_mode, is_safe_mode; print('Boot Mode:', get_boot_mode()); print('Safe Mode:', is_safe_mode())"
python tools/stress_suite_runner.py conformance/tests/destructive_tests.json --profile ci_strict --phase safe_network
```

---

## ✅ Expected Results

### Admin Tests (Normal Mode):
- ✅ All registry operations succeed
- ✅ Service whitelist/unwhitelist works
- ✅ Tests với `requires.admin: true` → PASS

### Safe Mode Network Tests:
- ✅ Boot mode detection: `safe_network`
- ✅ Service auto-starts
- ✅ Backend accessible
- ✅ Tests với `requires.safe_mode: "safe_network"` → PASS

---

**Status**: ✅ **GUIDE COMPLETE** - Detailed instructions for testing safe mode với admin rights và safe mode network

