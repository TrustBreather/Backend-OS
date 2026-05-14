# User Workflow Test Report

**Date:** 2025-01-09  
**Test Script:** `tools/test_user_workflow.py`  
**Purpose:** Mô phỏng luồng user chat tự nhiên → GPT Action → BackendOS → thực thi

---

## Test Scenarios

### Scenario 1: User muốn scan devices
**User:** "Hãy scan và liệt kê tất cả devices có sẵn"

**GPT Action Flow:**
1. Create job
2. Device scan
3. Device list
4. Device capabilities (if devices found)

### Scenario 2: User muốn check device status
**User:** "Kiểm tra trạng thái của mock device"

**GPT Action Flow:**
1. Create job
2. Device scan
3. Device capabilities
4. Device exec (get_status)

### Scenario 3: User muốn list files
**User:** "Liệt kê các file trong workspace"

**GPT Action Flow:**
1. Create job
2. FS list

### Scenario 4: User muốn chạy lệnh
**User:** "Chạy lệnh echo 'Hello World'"

**GPT Action Flow:**
1. Create job
2. Run command

### Scenario 5: User muốn thực thi plan
**User:** "Thực thi một plan với 2 bước"

**GPT Action Flow:**
1. Create job
2. Plan execute

### Scenario 6: User muốn làm nhiều việc
**User:** "Scan devices, sau đó chạy lệnh kiểm tra"

**GPT Action Flow:**
1. Create job
2. Device scan
3. Run command

---

## Workflow Mô Phỏng

### Luồng Thực Tế

```
User Chat (Natural Language)
    ↓
GPT Action (LLM)
    ↓
Parse Intent → Decide Actions
    ↓
BackendOS API Calls
    ├─ POST /v1/jobs (create job)
    ├─ POST /v1/devices/scan (if device-related)
    ├─ GET /v1/devices/{id}/capabilities (if device-related)
    ├─ POST /v1/devices/{id}/exec (if device action)
    ├─ POST /v1/fs/list (if file-related)
    ├─ POST /v1/commands/run (if command)
    └─ POST /v1/plan/execute (if plan)
    ↓
BackendOS Execution
    ↓
Response to GPT Action
    ↓
GPT Action → User Response
```

### Example Flow

**User:** "Scan devices và kiểm tra status của mock device"

**GPT Action Steps:**
1. `POST /v1/jobs` → `job_id: j_abc123`
2. `POST /v1/devices/scan` → Found: `dev.mock:001`
3. `GET /v1/devices/dev.mock:001/capabilities` → Verbs: `mock.get_status`, `mock.set_config`
4. `POST /v1/devices/dev.mock:001/exec` with `verb_id: mock.get_status` → Status: OK
5. GPT formats response: "Found mock device, status is OK"

---

## Test Results

See latest test run in:
- `logs/user_workflow_test_*.log`
- `logs/user_workflow_results_*.json`

---

## Ngrok Integration

If `NGROK_URL` is set, the test can verify:
- External access to BackendOS
- GPT Action can reach BackendOS via ngrok
- End-to-end workflow through public URL

---

## Usage

```bash
# Set token
$token = (Get-Content ".env" | Select-String "GPT_AGENT_TOKEN=").Line -replace "GPT_AGENT_TOKEN=", ""
$env:GPT_AGENT_TOKEN=$token

# Optional: Set ngrok URL
$env:NGROK_URL="https://your-ngrok-url.ngrok.io"

# Run test
python tools/test_user_workflow.py
```

---

## Expected Behavior

Each scenario should:
1. ✅ Create job successfully
2. ✅ Execute appropriate API calls
3. ✅ Return proper responses
4. ✅ Complete workflow without errors

---

## Notes

- This test simulates GPT Action behavior, not actual GPT integration
- Real GPT Action would parse natural language and decide actions dynamically
- This test uses keyword matching to simulate intent detection
- For production, GPT would use more sophisticated NLP to understand user intent
