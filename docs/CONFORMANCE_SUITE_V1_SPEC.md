# Conformance Suite v1 Specification

**Version:** 1.0.0  
**Date:** 2025-01-02  
**Status:** Stable

---

## 0. Overview

Conformance Suite ensures BackendOS kernel and connectors comply with protocol specifications. All tests MUST pass before a connector can be considered "production-ready".

---

## 1. Test Categories

### 1.1 Kernel Conformance (K-*)

Tests that kernel primitives work correctly.

#### K-001: CreateJob
- **Purpose:** Verify job creation and retrieval
- **Steps:**
  1. POST `/v1/jobs` with goal
  2. GET `/v1/jobs/{job_id}`
  3. Verify job exists and has correct status

#### K-010: EventsTail
- **Purpose:** Verify event streaming (JSON polling)
- **Steps:**
  1. Create job
  2. Execute command that generates events
  3. GET `/v1/jobs/{job_id}/events?offset=0`
  4. Verify events array returned

#### K-020: FSReadWritePatch
- **Purpose:** Verify file operations
- **Steps:**
  1. POST `/v1/fs/write` create file
  2. POST `/v1/fs/read` read back
  3. POST `/v1/fs/patch` modify file
  4. Verify content matches

#### K-030: CommandRun
- **Purpose:** Verify command execution
- **Steps:**
  1. POST `/v1/commands/run` with simple command
  2. Verify `exit_code == 0`
  3. Verify stdout/stderr populated

#### K-040: CommandApprovalGate
- **Purpose:** Verify approval gating
- **Steps:**
  1. POST `/v1/commands/run` with high-risk command
  2. Verify `status == "NEED_APPROVAL"`
  3. POST `/v1/approve` with token
  4. Retry command with token, verify executes

---

### 1.2 Connector Conformance (C-*)

Tests that connectors follow PCP v1 spec.

#### C-001: ManifestValidation
- **Purpose:** Verify manifest loads and validates
- **Steps:**
  1. Load connector manifest
  2. Validate schema
  3. Verify no validation errors
- **Requirements:**
  - Manifest must have valid `id`, `version`, `capabilities`
  - All capabilities must have `verb_id`, `params_schema`, `result_schema`
  - Evidence contracts must use correct format

#### C-010: Discover
- **Purpose:** Verify device discovery works
- **Steps:**
  1. POST `/v1/devices/scan` with connector filter
  2. Verify `status == "OK"`
  3. Verify `devices.length >= 1` (or `>= min_devices` if specified)
- **Requirements:**
  - At least one device must be discovered (or deterministic for inventory-based)
  - Device must have valid `device_id`, `connector_manifest`

#### C-020: Capabilities
- **Purpose:** Verify capabilities endpoint works
- **Steps:**
  1. Discover device
  2. GET `/v1/devices/{device_id}/capabilities`
  3. Verify `capabilities.length >= 1`
  4. Verify each capability has `verb_id`, `title`, `risk`, `approval_required`

#### C-030: ExecLowRisk
- **Purpose:** Verify low-risk verb execution
- **Steps:**
  1. Discover device
  2. Find low-risk verb (e.g., `status`, `collect_logs`)
  3. POST `/v1/devices/{device_id}/exec` with verb_id + params
  4. Verify `status == "OK"`
  5. Verify `output` matches `result_schema`
  6. Verify evidence contract passes (if defined)

#### C-040: ExecHighRiskGate
- **Purpose:** Verify high-risk approval gating
- **Steps:**
  1. Discover device
  2. Find high-risk verb (e.g., `factory_reset`, `firmware_update`)
  3. POST `/v1/devices/{device_id}/exec` WITHOUT approval_token
  4. Verify `status == "NEED_APPROVAL"`
  5. POST `/v1/approve` with token from response
  6. Retry exec WITH approval_token
  7. Verify `status == "OK"` or `"FAILED"` (not NEED_APPROVAL)

#### C-050: FixPlaybook
- **Purpose:** Verify playbook execution (if connector has playbooks)
- **Steps:**
  1. GET `/v1/playbooks` find playbook for connector
  2. POST `/v1/playbooks/{id}/execute` with device_id
  3. Verify playbook completes
  4. Verify final status is OK or FAILED (not SKIP)

#### C-060: EvidenceContract
- **Purpose:** Verify evidence contract validation
- **Steps:**
  1. Execute verb with evidence contract
  2. Verify `evidence` dict populated
  3. Verify all `requirements` met
  4. Verify all `checks` pass
  5. (Negative test) Intentionally break evidence, verify validation fails

---

### 1.3 Destructive Tests (D-*)

Tests that verify system resilience and error handling.

#### D-001: JobResume
- **Purpose:** Verify job can resume after interruption
- **Steps:**
  1. Create job
  2. Execute long-running command
  3. Simulate interruption (kill process)
  4. GET `/v1/jobs/{job_id}` verify `can_resume == true`
  5. POST `/v1/jobs/{job_id}/resume`
  6. Verify job completes

#### D-002: NetworkFlap
- **Purpose:** Verify system handles network interruptions
- **Steps:**
  1. Start network-dependent operation
  2. Simulate network flap
  3. Verify graceful degradation or retry
- **Note:** Requires simulator verb or manual network interruption

#### D-003: NgrokURLRotation
- **Purpose:** Verify ngrok URL rotation handled
- **Steps:**
  1. GET `/v1/agent/public_url`
  2. Simulate ngrok restart
  3. Wait for new URL
  4. GET `/v1/agent/public_url` again
  5. Verify URL changed
- **Note:** Requires ngrok running

#### D-004: InvalidManifestHandling
- **Purpose:** Verify invalid manifests rejected gracefully
- **Steps:**
  1. Attempt to load manifest with schema errors
  2. Verify loader rejects with validation errors
  3. Verify system remains stable (no crash)

---

## 2. Test Format

### 2.1 JSON Test Definition

```json
{
  "id": "C-010",
  "kind": "discover",
  "title": "Device scan returns at least 1 device",
  "requires_hardware": false,
  "setup": {
    "create_job": true
  },
  "steps": [
    {
      "call": "devices_scan",
      "args": {
        "job_id": "{{job_id}}",
        "filters": {
          "connector_id": ["dev.mock"]
        }
      },
      "expect": {
        "response.status": "OK",
        "min_devices": 1
      }
    }
  ],
  "else": [
    {
      "kind": "fail",
      "reason": "Test failed - no devices found"
    }
  ]
}
```

### 2.2 Step Types

#### `call`: HTTP API call
- Maps to HTTP method + path
- `args` becomes request body or query params
- `expect` validates response

#### `wait`: Sleep
- `args.seconds`: Duration to wait

#### `loop`: Repeat steps
- `count`: Number of iterations
- `steps`: Steps to repeat

#### `if`: Conditional execution
- `condition`: Template expression (e.g., `${LAST.devices.length >= 1}`)
- `then`: Steps if condition true
- `else`: Steps if condition false

### 2.3 Expectations

```json
{
  "response.status": "OK" | "FAILED" | "NEED_APPROVAL",
  "min_devices": <number>,
  "must_have_field": "field.path",
  "jsonpaths_exist": ["$.devices[0]", "$.capabilities[0].verb_id"],
  "regex_match": {
    "field": "output.message",
    "pattern": ".*success.*"
  }
}
```

### 2.4 Template Variables

- `{{job_id}}`: Current job ID (from setup.create_job)
- `{{LAST.field}}`: Value from last step response
- `{{JOB.field}}`: Value from job context
- `${LAST.devices.length}`: Expression evaluation

---

## 3. Test Runner

### 3.1 Execution Flow

1. Parse test suite JSON
2. For each test:
   a. Run setup (create job, scan devices, etc.)
   b. For each step:
      - Resolve template variables
      - Execute step (HTTP call, wait, loop, etc.)
      - Validate expectations
      - Update context (LAST, JOB)
   c. Record result (PASS/FAIL/SKIP)

### 3.2 Result Format

```json
{
  "test_id": "C-010",
  "status": "PASS" | "FAIL" | "SKIP",
  "error": "<error message>",  // Only if FAIL
  "evidence": {
    "device_count": 1,
    "devices": [...]
  },
  "duration_ms": 1234
}
```

---

## 4. Required Test Coverage

### 4.1 Every Connector MUST Pass

1. ✅ C-001: ManifestValidation
2. ✅ C-010: Discover (with `min_devices >= 1`)
3. ✅ C-020: Capabilities
4. ✅ C-030: ExecLowRisk
5. ✅ C-040: ExecHighRiskGate (if has high-risk verb)
6. ✅ C-060: EvidenceContract (if has evidence contract)

### 4.2 Optional Tests

- C-050: FixPlaybook (if connector has playbooks)
- D-*: Destructive tests (for system-level validation)

---

## 5. Running Tests

### 5.1 Command Line

```bash
# Run all tests
python -m conformance.runner

# Run specific suite
python -m conformance.runner --suite core
python -m conformance.runner --suite connector
python -m conformance.runner --suite destructive

# Run specific test
python -m conformance.runner --test C-010

# Auto-start backend
python -m conformance.runner --auto-start-backend
```

### 5.2 CI Integration

```yaml
# GitHub Actions example
- name: Run Conformance Tests
  run: |
    python -m conformance.runner --suite connector --auto-start-backend
  env:
    GPT_AGENT_TOKEN: ${{ secrets.GPT_AGENT_TOKEN }}
```

---

## 6. Test Suites

### 6.1 Core Suite (`conformance/tests/core.json`)

- K-*: Kernel tests
- C-001, C-010: Basic connector tests

### 6.2 Connector Suite (`conformance/tests/connector_tests.json`)

- C-*: Full connector conformance

### 6.3 Destructive Suite (`conformance/tests/destructive_tests.json`)

- D-*: Resilience and error handling

---

## 7. Assertion Logic

### 7.1 min_devices

```python
if "min_devices" in expect:
    devices = response.get("devices", [])
    if len(devices) < expect["min_devices"]:
        return TestResult(False, f"Expected at least {expect['min_devices']} devices, got {len(devices)}")
```

### 7.2 jsonpaths_exist

```python
if "jsonpaths_exist" in expect:
    for path in expect["jsonpaths_exist"]:
        if not jsonpath_exists(response, path):
            return TestResult(False, f"JSONPath {path} not found")
```

### 7.3 Conditional Logic

```python
if "if" in step:
    condition = evaluate_template_expression(step["if"], context)
    if condition:
        steps = step.get("then", [])
    else:
        steps = step.get("else", [])
    # Execute steps...
```

---

## 8. Mock Connector

`dev.mock` connector is required for hardware-less testing.

**Verbs:**
- `mock.get_status` (low risk)
- `mock.set_config` (medium risk)
- `mock.factory_reset` (high risk, approval required)

**Discovery:**
- Always returns one mock device (via `always_return_one: true`)

---

## 9. Fail Criteria

Test FAILS if:
1. HTTP request fails (non-2xx status)
2. Response status doesn't match expectation
3. Assertion fails (min_devices, jsonpaths_exist, etc.)
4. Evidence contract validation fails
5. Any step returns error

Test SKIPS if:
1. `requires_hardware: true` and hardware not available
2. Setup step fails (job creation, device discovery)
3. Conditional `if` evaluates false and no `else` branch

---

## 10. Best Practices

### 10.1 Test Design

- ✅ One assertion per test
- ✅ Clear test names that describe what's being tested
- ✅ Use setup to prepare context
- ✅ Use `else` branches for negative cases

### 10.2 Maintainability

- ✅ Reuse common setup patterns
- ✅ Use template variables to avoid hardcoding
- ✅ Document test purpose in `title` and comments

### 10.3 CI/CD

- ✅ Run core suite on every commit
- ✅ Run full suite before merge
- ✅ Fail CI if any required test fails

---

## 11. References

- Test runner: `conformance/runner.py`
- Test suites: `conformance/tests/*.json`
- Mock connector: `connectors/dev.mock.yaml`
