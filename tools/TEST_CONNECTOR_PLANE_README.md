# Connector Plane Test Suite

Test and debug scripts for Connector Plane endpoints and logic.

---

## Test Scripts

### 1. `test_connector_plane.py` - Main Test Suite

Comprehensive test suite for all connector plane endpoints.

**Tests:**
- ✅ Health check
- ✅ Job creation
- ✅ Device scan
- ✅ Device list
- ✅ Manifest loading (internal)
- ✅ Plan step validation (internal)
- ✅ Device capabilities
- ✅ Low-risk verb execution
- ✅ High-risk verb execution (approval flow)

**Usage:**
```bash
# Set token from .env
$token = (Get-Content ".env" | Select-String "GPT_AGENT_TOKEN=").Line -replace "GPT_AGENT_TOKEN=", ""
$env:GPT_AGENT_TOKEN=$token

# Run tests
python tools/test_connector_plane.py
```

**Expected Output:**
```
✅ ALL TESTS PASSED (9/9)
```

---

### 2. `test_connector_plane_debug.py` - Debug Script

Detailed debugging with full request/response logging.

**Features:**
- Step-by-step execution
- Full request/response bodies
- Detailed logging of all operations

**Usage:**
```bash
$env:GPT_AGENT_TOKEN=<token>
python tools/test_connector_plane_debug.py
```

---

## Test Coverage

### Endpoints Tested

| Endpoint | Method | Status | Notes |
|----------|--------|--------|-------|
| `/health` | GET | ✅ | Health check |
| `/v1/jobs` | POST | ✅ | Job creation |
| `/v1/devices/scan` | POST | ✅ | Device discovery |
| `/v1/devices/list` | GET | ✅ | List devices |
| `/v1/devices/{id}/capabilities` | GET | ✅ | Get capabilities |
| `/v1/devices/{id}/exec` | POST | ✅ | Execute verb |
| `/v1/approve` | POST | ✅ | Approve operation |

### Logic Verified

- ✅ Device discovery via connector manifests
- ✅ Capability listing from manifests
- ✅ Verb execution via connector runtime
- ✅ Approval flow for high-risk verbs
- ✅ Plan step validation (fail-fast)
- ✅ Manifest loading and validation

---

## Troubleshooting

### Token Issues

**Error:** `Invalid token`

**Solution:**
1. Check `.env` file exists
2. Verify `GPT_AGENT_TOKEN` is set correctly
3. Ensure token matches server token

```bash
# Check token
Get-Content .env | Select-String "GPT_AGENT_TOKEN"

# Set token for session
$token = (Get-Content ".env" | Select-String "GPT_AGENT_TOKEN=").Line -replace "GPT_AGENT_TOKEN=", ""
$env:GPT_AGENT_TOKEN=$token
```

### Server Not Running

**Error:** `Connection refused` or `ConnectionError`

**Solution:**
1. Start server:
   ```bash
   python app.py
   # or
   python run_server.py
   ```

2. Verify server is listening:
   ```bash
   netstat -ano | findstr ":3210"
   ```

### Import Errors

**Error:** `No module named 'connector_manifest'` or `No module named 'connector_runtime'`

**Solution:**
- Script automatically adds parent directory to `sys.path`
- Ensure you're running from project root
- Check that modules exist in project

---

## Expected Results

### All Tests Should Pass ✅

```
Total: 9/9 tests passed
✅ ALL TESTS PASSED
```

### Sample Output

```
✅ PASS: Health Check
✅ PASS: Create Job
✅ PASS: Device Scan (1 device found)
✅ PASS: Device List (1 device)
✅ PASS: Manifest Loading (dev.mock loaded)
✅ PASS: Plan Step Validation (fail-fast works)
✅ PASS: Device Capabilities (3 verbs)
✅ PASS: Exec Low-Risk (mock.get_status: OK)
✅ PASS: Exec High-Risk (approval flow works)
```

---

## Debug Mode

For detailed debugging, use `test_connector_plane_debug.py`:

```bash
python tools/test_connector_plane_debug.py
```

This will show:
- Full request bodies
- Full response bodies
- Step-by-step execution flow
- Detailed logging of all operations

---

## CI/CD Integration

To run in CI/CD:

```bash
# Set environment variables
export GPT_AGENT_TOKEN=<token>
export BACKEND_URL=http://localhost:3210

# Run tests
python tools/test_connector_plane.py

# Exit code 0 = all passed, 1 = some failed
```

---

## See Also

- `docs/CONNECTOR_PLANE_TEST_RESULTS.md` - Detailed test results
- `docs/PCP_V1_CONNECTOR_SPEC.md` - Connector specification
- `docs/CONFORMANCE_SUITE_V1_SPEC.md` - Conformance testing spec
