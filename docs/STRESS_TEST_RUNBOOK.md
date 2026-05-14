# Stress Test Runbook - Safe Mode + Peripherals

## Overview

This runbook describes how to run stress test suites for BackendOS, including safe mode and peripheral device testing.

## Test Suites

### 1. Safe Mode Network E2E Suite

**File**: `safe_mode_network_e2e_suite.json`

**Purpose**: Verify kernel survives and operates correctly in Windows Safe Mode (Network).

**Tests**:
- Normal mode: health checks, auth smoke tests
- Normal mode: SafeBoot whitelist register/unregister (requires admin)
- Normal mode: Service restart stability (optional, requires admin)
- Safe Network mode: health + kernel ops (jobs, fs)
- Safe Network mode: ngrok churn + health stability (requires admin)

### 2. Peripheral Soak Suite

**File**: `peripheral_soak_suite.json`

**Purpose**: Verify kernel survives concurrent device operations without crashing.

**Tests**:
- No-hardware: devices scan returns shape without crashing
- No-hardware: devices scan loop (20x) - kernel must survive
- Hardware soak: hotplug loop (MANUAL)
- Printer path: capabilities + exec fix_queue if available
- Chaos: devices/scan + /health parallel - kernel must survive

## Running Tests

### Basic Usage

```bash
# Run safe mode suite (owner profile, quick load)
python tools/stress_suite_runner.py safe_mode_network_e2e_suite.json

# Run peripheral suite
python tools/stress_suite_runner.py peripheral_soak_suite.json

# Save report to specific file
python tools/stress_suite_runner.py safe_mode_network_e2e_suite.json --report my_report.json
```

### Run Profiles

**Owner Profile** (default): Skips tests when requirements are not met (e.g., not admin, wrong boot mode)
- Use for: Local development, manual testing
- Behavior: Missing requirements → SKIP (not fail)

**CI Strict Profile**: Fails tests when requirements are not met
- Use for: CI/CD pipelines, automated testing
- Behavior: Missing requirements → FAIL

```bash
# Owner profile (skip on missing requirements)
python tools/stress_suite_runner.py safe_mode_network_e2e_suite.json --profile owner

# CI strict profile (fail on missing requirements)
python tools/stress_suite_runner.py safe_mode_network_e2e_suite.json --profile ci_strict
```

### Load Profiles

**Quick** (default): Fast tests, shorter timeouts
- Timeout: 30s default
- Retries: 1
- Use for: Quick validation

**Soak**: Longer tests, more iterations
- Timeout: 120s default
- Retries: 2
- Use for: Extended stability testing

**Chaos**: Aggressive stress testing
- Timeout: 300s default
- Retries: 3
- Use for: Maximum stress scenarios

```bash
# Quick profile (default)
python tools/stress_suite_runner.py peripheral_soak_suite.json --load-profile quick

# Soak profile
python tools/stress_suite_runner.py peripheral_soak_suite.json --load-profile soak

# Chaos profile
python tools/stress_suite_runner.py peripheral_soak_suite.json --load-profile chaos
```

### Test Phases

For safe mode suite, you can filter by phase:

```bash
# Run only normal mode tests
python tools/stress_suite_runner.py safe_mode_network_e2e_suite.json --phase normal

# Run only safe network mode tests
python tools/stress_suite_runner.py safe_mode_network_e2e_suite.json --phase safe_network

# Run all tests (default)
python tools/stress_suite_runner.py safe_mode_network_e2e_suite.json --phase all
```

## Requirements

### Admin Requirements

Some tests require administrator privileges:

- SafeBoot whitelist register/unregister
- Service restart stability
- Ngrok churn in safe mode

**Running as Admin (Windows)**:
1. Open PowerShell as Administrator
2. Navigate to project directory
3. Run test suite

**Checking Admin Status**:
```bash
python -c "from safe_mode_support import check_admin; print('Admin:', check_admin())"
```

### Safe Mode Requirements

Some tests require running in Windows Safe Mode (Network):

**Entering Safe Mode (Windows)**:
1. Restart Windows
2. During boot, press F8 (or Shift+F8)
3. Select "Safe Mode with Networking"
4. Log in
5. Start kernel service
6. Run tests

**Checking Boot Mode**:
```bash
python -c "from safe_mode_support import get_boot_mode; print('Boot Mode:', get_boot_mode())"
```

### Manual Tests

Some tests require manual intervention:

- Hardware hotplug loop: Requires physically plugging/unplugging devices

**Running Manual Tests**:
```bash
# Set environment variable to allow manual tests
$env:ALLOW_MANUAL="1"
python tools/stress_suite_runner.py peripheral_soak_suite.json
```

## Report Format

Reports follow canonical schema (`schemas/stress_report.v1.json`):

```json
{
  "timestamp": "2026-01-06 12:00:00",
  "base_url": "http://localhost:3210",
  "runner_meta": {
    "platform": "windows",
    "is_admin": true,
    "boot_mode": "normal",
    "run_profile": "owner"
  },
  "summary": {
    "total": 5,
    "passed": 3,
    "failed": 1,
    "skipped": 1
  },
  "results": [
    {
      "name": "Test name",
      "status": "PASS",  // or "FAIL" or "SKIP"
      "passed": true,    // backward compatibility
      "error": null,     // only if FAIL
      "skip_reason": null, // only if SKIP
      "duration_ms": 1234,
      "metrics": {},
      "evidence": {}
    }
  ]
}
```

### Status Values

- **PASS**: Test passed successfully
- **FAIL**: Test failed (error in `error` field)
- **SKIP**: Test skipped (reason in `skip_reason` field)

## Expected Outcomes

### Safe Mode Suite

**Normal Mode + Non-Admin**:
- Admin-required tests → **SKIP**
- Safe-network-only tests → **SKIP**
- Normal mode tests → **PASS**

**Normal Mode + Admin**:
- All normal mode tests → **PASS**
- Safe-network-only tests → **SKIP** (not in safe mode)

**Safe Mode Network + Admin**:
- All safe network tests → **PASS** (if service/whitelist configured)

### Peripheral Suite

**No Hardware**:
- Hardware-required tests → **SKIP**
- Chaos scan uses mock → **PASS** (with reduced thresholds)

**With Hardware**:
- Soak/chaos tests run → **PASS** (if kernel stable)
- Fail only on real regressions

## Troubleshooting

### Tests Failing Due to Timeout

**Symptom**: "Command timeout" errors

**Solution**:
1. Use `--load-profile soak` or `--load-profile chaos` for longer timeouts
2. Add `timeout_sec` to specific steps in suite JSON
3. Check kernel is responsive: `curl http://localhost:3210/health`

### Tests Skipping When They Should Run

**Symptom**: Tests show SKIP but requirements seem met

**Solution**:
1. Check runner metadata in report: `runner_meta.platform`, `runner_meta.is_admin`, `runner_meta.boot_mode`
2. Verify admin: `python -c "from safe_mode_support import check_admin; print(check_admin())"`
3. Verify boot mode: `python -c "from safe_mode_support import get_boot_mode; print(get_boot_mode())"`

### Chaos Test Failing

**Symptom**: Chaos test fails with low success rate

**Solution**:
1. Increase timeouts: `--scan-timeout 10 --health-timeout 3`
2. Add retries: `--retries 2`
3. Lower threshold: `--threshold 85.0` (if acceptable for environment)
4. Check kernel logs for errors

## Environment Variables

- `GPT_AGENT_URL`: Base URL (default: `http://localhost:3210`)
- `GPT_AGENT_TOKEN`: Auth token (default: `dev-token-change-me`)
- `ALLOW_MANUAL`: Allow manual tests (`1` to enable)

## Schema Validation

Reports can be validated against schema:

```bash
# Using Python
python -c "import json, jsonschema; schema=json.load(open('schemas/stress_report.v1.json')); report=json.load(open('safe_mode_network_e2e_suite_report.json')); jsonschema.validate(report, schema); print('Valid')"
```

## Examples

### Quick Validation (Owner Profile)

```bash
# Quick check - skip missing requirements
python tools/stress_suite_runner.py safe_mode_network_e2e_suite.json --profile owner --load-profile quick
```

### Full CI Run (Strict Profile)

```bash
# CI mode - fail on missing requirements
python tools/stress_suite_runner.py safe_mode_network_e2e_suite.json --profile ci_strict --load-profile soak --report ci_report.json
```

### Chaos Stress Test

```bash
# Maximum stress
python tools/stress_suite_runner.py peripheral_soak_suite.json --load-profile chaos --report chaos_report.json
```

