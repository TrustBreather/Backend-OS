# Connector Plane Test Execution Guide

## Quick Start

### Run Basic Test Suite
```bash
# Set token from .env
$token = (Get-Content ".env" | Select-String "GPT_AGENT_TOKEN=").Line -replace "GPT_AGENT_TOKEN=", ""
$env:GPT_AGENT_TOKEN=$token

# Run tests
python tools/test_connector_plane.py
```

### Run with Detailed Logging
```bash
$env:GPT_AGENT_TOKEN=<token>
python tools/test_connector_plane.py
# Output includes detailed request/response information
```

### Run Debug Mode
```bash
$env:GPT_AGENT_TOKEN=<token>
python tools/test_connector_plane_debug.py
# Shows full request/response bodies
```

### Check Manifest Validation
```bash
python tools/check_manifest_validation.py
# Shows eligible vs rejected manifests
```

---

## Test Scripts

### 1. `test_connector_plane.py` - Main Suite
- 9 comprehensive tests
- Quick execution
- Summary output
- Detailed request/response logging

### 2. `check_manifest_validation.py` - Validation Checker
- Lists all manifests
- Shows eligible vs rejected
- Lists validation errors

### 3. `analyze_logs.py` - Log Analyzer
- Analyzes test logs for errors
- Shows warnings and exceptions
- Useful for debugging

---

## Expected Results

### All Tests Should Pass ✅
```
Total: 9/9 tests passed
✅ ALL TESTS PASSED
```

### Manifest Validation Should Show
```
Total manifests loaded: 7
Eligible manifests: 7 ✅
Rejected manifests: 0 ⚠️
✅ All manifests are valid
```

---

## Troubleshooting

### Token Issues
**Error:** `Invalid token` or `403 Forbidden`

**Solution:**
```bash
# Check token in .env
Get-Content .env | Select-String "GPT_AGENT_TOKEN"

# Set token for session
$token = (Get-Content ".env" | Select-String "GPT_AGENT_TOKEN=").Line -replace "GPT_AGENT_TOKEN=", ""
$env:GPT_AGENT_TOKEN=$token
```

### Server Not Running
**Error:** `Connection refused` or `ConnectionError`

**Solution:**
```bash
# Check if server is running
netstat -ano | findstr ":3210"

# Start server if not running
python app.py
# or
python run_server.py
```

### Manifest Validation Errors
**Error:** `Invalid manifest` warnings

**Solution:**
```bash
# Check validation status
python tools/check_manifest_validation.py

# Fix errors shown in output
# Common fixes:
# - Add missing `id` field
# - Change `risk_level` → `risk`
# - Change `type: inventory` → `type: custom`
# - Fix evidence_contract format
```

---

## Output

### Test Output
- Test results printed to console
- Request/response details included
- Summary at the end

### Analyzing Results
```bash
# Run tests and save output
python tools/test_connector_plane.py > test_output.txt

# Analyze if needed
python tools/analyze_logs.py
```

---

## CI/CD Integration

### GitHub Actions Example
```yaml
- name: Run Connector Plane Tests
  run: |
    export GPT_AGENT_TOKEN=${{ secrets.GPT_AGENT_TOKEN }}
    python tools/test_connector_plane.py
  env:
    BACKEND_URL: http://localhost:3210
```

### Exit Codes
- `0` - All tests passed
- `1` - Some tests failed

---

## See Also

- `docs/CONNECTOR_PLANE_TEST_RESULTS.md` - Detailed test results
- `docs/PCP_V1_CONNECTOR_SPEC.md` - Connector specification
- `tools/TEST_CONNECTOR_PLANE_README.md` - Test documentation