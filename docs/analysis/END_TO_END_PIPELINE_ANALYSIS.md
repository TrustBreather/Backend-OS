# End-to-End Pipeline Analysis
## Mô Phỏng Kịch Bản User Chat với GPT Action → Backend OS

**Date:** 2026-01-10  
**Scenario:** User chat tự nhiên trên GPT Action gọi lệnh qua Backend OS

---

## 🎯 KỊCH BẢN MÔ PHỎNG

### Scenario: User muốn kiểm tra status của một device

**User Message:**
```
"Kiểm tra status của thiết bị mock device"
```

---

## 📊 PIPELINE FLOW (End-to-End)

### Phase 1: GPT Action Receives Request

```
┌─────────────────────────────────────────────────────────────┐
│ GPT Action (ChatGPT/Claude)                                 │
│                                                             │
│ 1. User sends message: "Kiểm tra status của thiết bị..."    │
│ 2. GPT analyzes intent: "device status check"              │
│ 3. GPT finds available function:                            │
│    - /v1/devices/scan (discover devices)                    │
│    - /v1/devices/{device_id}/capabilities (get capabilities)│
│    - /v1/devices/{device_id}/exec (execute verb)           │
│ 4. GPT decides:                                             │
│    Step 1: Scan devices to find "mock device"              │
│    Step 2: Get capabilities (look for status verb)         │
│    Step 3: Execute status verb                             │
└─────────────────────────────────────────────────────────────┘
                          ↓
                  HTTP Request
```

---

### Phase 2: Authentication & Routing

```
┌─────────────────────────────────────────────────────────────┐
│ Backend OS - FastAPI Server (app.py)                        │
│                                                             │
│ POST /v1/devices/scan                                       │
│ Headers:                                                    │
│   Authorization: Bearer {GPT_AGENT_TOKEN}                   │
│   Content-Type: application/json                            │
│                                                             │
│ 1. FastAPI receives request                                 │
│ 2. auth_dep() validates token:                              │
│    - Extract token from Authorization header                │
│    - Compare with LOCAL_TOKEN                               │
│    - If mismatch → HTTPException(401)                       │
│    - If match → Continue                                    │
│ 3. Route to endpoint: exec_device_scan()                    │
└─────────────────────────────────────────────────────────────┘
                          ↓
```

---

### Phase 3: Device Discovery (Connector Plane)

```
┌─────────────────────────────────────────────────────────────┐
│ Connector Plane - Device Discovery                          │
│                                                             │
│ @app.post("/v1/devices/scan")                               │
│ def exec_device_scan(req: DeviceScanRequest):               │
│                                                             │
│ 1. Load job metadata                                        │
│    - load_job_meta(req.job_id)                             │
│    - Verify job exists                                      │
│                                                             │
│ 2. Get DeviceManager                                        │
│    - from device_manager import get_device_manager          │
│    - manager = get_device_manager()                         │
│                                                             │
│ 3. Emit event: device_scan_started                          │
│    append_event(req.job_id, {                               │
│      "type": "device_scan_started",                         │
│      "filters": req.filters,                                │
│      "timeout_sec": req.timeout_sec                         │
│    })                                                       │
│                                                             │
│ 4. Scan devices                                             │
│    devices = manager.scan_devices(                          │
│      job_id=req.job_id,                                     │
│      filters=req.filters,                                   │
│      timeout_sec=req.timeout_sec                            │
│    )                                                        │
│                                                             │
│    Discovery flow:                                          │
│    ├─ Load all connector manifests                          │
│    ├─ For each manifest:                                    │
│    │   ├─ Get discovery.methods[]                           │
│    │   ├─ Orchestrate discovery:                            │
│    │   │   ├─ method.type == "custom"                       │
│    │   │   │   └─→ Run custom discovery entrypoint          │
│    │   │   ├─ method.type == "usb"                          │
│    │   │   │   └─→ pyusb.find(find_all=True)                │
│    │   │   ├─ method.type == "serial"                       │
│    │   │   │   └─→ pyserial.list_ports()                    │
│    │   │   ├─ method.type == "mdns"                         │
│    │   │   │   └─→ zeroconf.ServiceBrowser()                │
│    │   │   ├─ method.type == "bluetooth"                    │
│    │   │   │   └─→ pybluez.discover_devices()               │
│    │   │   ├─ method.type == "adb"                          │
│    │   │   │   └─→ subprocess.run("adb devices")            │
│    │   │   └─ method.type == "cli"                          │
│    │   │       └─→ Execute CLI command                      │
│    │   └─ Match devices against manifest.targets            │
│    └─ Return DeviceInfo[]                                   │
│                                                             │
│ 5. Emit events: device_found (for each device)              │
│    for device in devices:                                   │
│      append_event(req.job_id, {                             │
│        "type": "device_found",                              │
│        "device_id": device.device_id,                       │
│        "connector_id": device.connector_manifest            │
│      })                                                     │
│                                                             │
│ 6. Emit event: device_scan_completed                        │
│    append_event(req.job_id, {                               │
│      "type": "device_scan_completed",                       │
│      "count": len(devices)                                  │
│    })                                                       │
│                                                             │
│ 7. Return DeviceScanResponse                                │
│    {                                                        │
│      "status": "OK",                                        │
│      "devices": [                                           │
│        {                                                    │
│          "device_id": "dev.mock:001",                       │
│          "device_class": "generic",                         │
│          "transport": "network",                            │
│          "connector": {"id": "dev.mock", ...},             │
│          ...                                                │
│        }                                                    │
│      ]                                                      │
│    }                                                        │
└─────────────────────────────────────────────────────────────┘
                          ↓
                  HTTP Response
```

**Response to GPT:**
```json
{
  "status": "OK",
  "devices": [
    {
      "device_id": "dev.mock:001",
      "display_name": "Mock Device Connector",
      "device_class": "generic",
      "transport": "network"
    }
  ]
}
```

---

### Phase 4: GPT Action - Get Capabilities

```
┌─────────────────────────────────────────────────────────────┐
│ GPT Action                                                  │
│                                                             │
│ 1. GPT receives device list                                │
│ 2. GPT identifies: "dev.mock:001" matches "mock device"    │
│ 3. GPT decides: Get capabilities to find status verb       │
│ 4. GPT calls: GET /v1/devices/dev.mock:001/capabilities    │
└─────────────────────────────────────────────────────────────┘
                          ↓
```

```
┌─────────────────────────────────────────────────────────────┐
│ Backend OS - Get Capabilities                               │
│                                                             │
│ @app.get("/v1/devices/{device_id}/capabilities")            │
│ def get_device_capabilities(device_id: str, job_id: str):   │
│                                                             │
│ 1. Load job metadata                                        │
│ 2. Get DeviceManager                                        │
│ 3. Get device: device = manager.get_device(device_id)      │
│ 4. Load connector manifest                                  │
│    - manifest = manifest_loader.get_manifest(connector_id) │
│ 5. Get capabilities from manifest                           │
│    - capabilities = manifest.get("capabilities", [])        │
│ 6. Format capabilities                                      │
│    - Map to API format (verb_id, title, params_schema, ...)│
│ 7. Return DeviceCapabilitiesResponse                        │
│    {                                                        │
│      "status": "OK",                                        │
│      "capabilities": [                                      │
│        {                                                    │
│          "verb_id": "mock.get_status",                      │
│          "title": "Get mock device status",                 │
│          "params_schema": {...},                            │
│          "risk": "low",                                     │
│          "approval_required": false                         │
│        }                                                    │
│      ]                                                      │
│    }                                                        │
└─────────────────────────────────────────────────────────────┘
                          ↓
                  HTTP Response
```

**Response to GPT:**
```json
{
  "status": "OK",
  "capabilities": [
    {
      "verb_id": "mock.get_status",
      "title": "Get mock device status",
      "risk": "low"
    }
  ]
}
```

---

### Phase 5: GPT Action - Execute Verb

```
┌─────────────────────────────────────────────────────────────┐
│ GPT Action                                                  │
│                                                             │
│ 1. GPT receives capabilities                               │
│ 2. GPT identifies: "mock.get_status" matches user request  │
│ 3. GPT calls: POST /v1/devices/dev.mock:001/exec           │
│    {                                                        │
│      "job_id": "j_xxx",                                     │
│      "verb_id": "mock.get_status",                          │
│      "params": {}                                           │
│    }                                                        │
└─────────────────────────────────────────────────────────────┘
                          ↓
```

---

### Phase 6: Connector Plane - Execute Capability

```
┌─────────────────────────────────────────────────────────────┐
│ Connector Plane - Execute Verb                              │
│                                                             │
│ @app.post("/v1/devices/{device_id}/exec")                   │
│ def exec_device_verb(device_id: str, req: DeviceExecRequest):│
│                                                             │
│ 1. Load job metadata                                        │
│    - load_job_meta(req.job_id)                             │
│                                                             │
│ 2. Get DeviceManager                                        │
│    - device = manager.get_device(device_id)                │
│    - connector_id = device.connector_manifest               │
│                                                             │
│ 3. Emit event: device_exec_started                          │
│    append_event(req.job_id, {                               │
│      "type": "device_exec_started",                         │
│      "device_id": device_id,                                │
│      "verb_id": req.verb_id                                 │
│    })                                                       │
│                                                             │
│ 4. Execute via ConnectorRuntime                             │
│    from connector_runtime.executor import execute_capability│
│                                                             │
│    output, evidence_bundle = execute_capability(            │
│      connector_id=connector_id,                             │
│      verb_id=req.verb_id,                                   │
│      job_id=req.job_id,                                     │
│      params=req.params,                                     │
│      device_ctx={"device_id": device_id}                    │
│    )                                                        │
│                                                             │
│    ConnectorRuntime flow:                                   │
│    ├─ Load connector manifest                               │
│    ├─ Find capability by verb_id                            │
│    ├─ Get implementation.steps[]                            │
│    ├─ Compile steps → PlanStep[]                            │
│    └─ Execute plan via KERNEL                               │
│                                                             │
│ 5. Convert result to VerbExecutionResult                    │
│    result = VerbExecutionResult(                            │
│      verb_id=req.verb_id,                                   │
│      status="OK",                                           │
│      output=output,                                         │
│      evidence=evidence_bundle                               │
│    )                                                        │
│                                                             │
│ 6. Normalize evidence                                       │
│    normalized_bundle = normalize_evidence(evidence_bundle)  │
│    evidence_list = convert_to_api_format(normalized_bundle)│
│                                                             │
│ 7. Emit event: device_exec_completed                        │
│    append_event(req.job_id, {                               │
│      "type": "device_exec_completed",                       │
│      "device_id": device_id,                                │
│      "verb_id": req.verb_id,                                │
│      "status": result.status                                │
│    })                                                       │
│                                                             │
│ 8. Return DeviceExecResponse                                │
│    {                                                        │
│      "status": "OK",                                        │
│      "device_id": device_id,                                │
│      "verb_id": req.verb_id,                                │
│      "result": output,                                      │
│      "evidence": evidence_list,                             │
│      "summary": "Verb executed"                             │
│    }                                                        │
└─────────────────────────────────────────────────────────────┘
                          ↓
```

---

### Phase 7: Kernel Plane - Plan Execution

```
┌─────────────────────────────────────────────────────────────┐
│ Kernel Plane - Plan Execution                               │
│                                                             │
│ connector_runtime/executor.py:                              │
│   flush_plan(plan_batch)                                    │
│     plan_request = PlanExecuteRequest(...)                  │
│     plan_result = execute_plan(plan_request)  ← KERNEL     │
│                                                             │
│ app.py: execute_plan()                                      │
│                                                             │
│ 1. Load job metadata                                        │
│    - policy = meta["policy"]                                │
│    - workspace_path = meta["workspace_path"]                │
│                                                             │
│ 2. Emit event: plan_started                                 │
│    append_event(req.job_id, {                               │
│      "type": "plan_started",                                │
│      "step_count": len(req.plan)                            │
│    })                                                       │
│                                                             │
│ 3. Loop through steps:                                      │
│    for step in req.plan:                                    │
│                                                             │
│      a. Resolve workspace path                              │
│         step_cwd = resolve_job_path(req.job_id, step.cwd)  │
│                                                             │
│      b. Enforce workspace jail                              │
│         ensure_workspace_jail(req.job_id, step_cwd)         │
│         - Verify path is within workspace                   │
│         - Reject path traversal (..)                        │
│         - Reject absolute paths outside workspace           │
│                                                             │
│      c. Emit event: plan_step_start                         │
│         append_event(req.job_id, {                          │
│           "type": "plan_step_start",                        │
│           "step_id": step.id,                               │
│           "step_type": step.type                            │
│         })                                                  │
│                                                             │
│      d. Execute step based on type:                         │
│                                                             │
│         if step.type == "run_command":                      │
│           ┌─────────────────────────────────────────────┐   │
│           │ Kernel Primitive: run_command()              │   │
│           │                                             │   │
│           │ 1. Check network policy                     │   │
│           │    check_network_allowed(job_id, command)   │   │
│           │    - If allow_network=False → reject        │   │
│           │                                             │   │
│           │ 2. Check approval (if risky command)        │   │
│           │    if detect_risky(command, patterns):      │   │
│           │      return NEED_APPROVAL                    │   │
│           │                                             │   │
│           │ 3. Emit event: command_start                 │   │
│           │    append_event(job_id, {                    │   │
│           │      "type": "command_start",                │   │
│           │      "cmd": command,                         │   │
│           │      "cwd": cwd                             │   │
│           │    })                                        │   │
│           │                                             │   │
│           │ 4. Execute command                           │   │
│           │    result = subprocess.run(                  │   │
│           │      shell_cmd,                              │   │
│           │      cwd=cwd,  ← workspace jail enforced    │   │
│           │      timeout=timeout_sec,                    │   │
│           │      capture_output=True                     │   │
│           │    )                                         │   │
│           │                                             │   │
│           │ 5. Emit event: command_end                   │   │
│           │    append_event(job_id, {                    │   │
│           │      "type": "command_end",                  │   │
│           │      "exit_code": result.returncode          │   │
│           │    })                                        │   │
│           │                                             │   │
│           │ 6. Return RunCommandResponse                 │   │
│           │    {                                         │   │
│           │      "status": "OK",                         │   │
│           │      "exit_code": 0,                         │   │
│           │      "stdout_raw": "..."                     │   │
│           │    }                                         │   │
│           └─────────────────────────────────────────────┘   │
│                                                             │
│         elif step.type == "fs_write":                       │
│           ┌─────────────────────────────────────────────┐   │
│           │ Kernel Primitive: fs_write()                 │   │
│           │                                             │   │
│           │ 1. Resolve path                              │   │
│           │    path = resolve_job_path(job_id, req.path)│   │
│           │                                             │   │
│           │ 2. Enforce workspace jail                    │   │
│           │    ensure_workspace_jail(job_id, path)       │   │
│           │                                             │   │
│           │ 3. Write file                                │   │
│           │    path.write_text(content, encoding=...)    │   │
│           │                                             │   │
│           │ 4. Return FsWriteResponse                    │   │
│           └─────────────────────────────────────────────┘   │
│                                                             │
│         elif step.type == "fs_read":                        │
│           ┌─────────────────────────────────────────────┐   │
│           │ Kernel Primitive: fs_read()                  │   │
│           │                                             │   │
│           │ 1. Resolve path                              │   │
│           │ 2. Enforce workspace jail                    │   │
│           │ 3. Read file                                 │   │
│           │ 4. Return FsReadResponse                     │   │
│           └─────────────────────────────────────────────┘   │
│                                                             │
│      e. Emit event: plan_step_end                           │
│         append_event(req.job_id, {                          │
│           "type": "plan_step_end",                          │
│           "step_id": step.id,                               │
│           "status": "DONE"                                  │
│         })                                                  │
│                                                             │
│ 4. Emit event: plan_completed                               │
│    append_event(req.job_id, {                               │
│      "type": "plan_completed",                              │
│      "total_steps": len(req.plan),                          │
│      "successful_steps": count                              │
│    })                                                       │
│                                                             │
│ 5. Return PlanExecuteResponse                               │
│    {                                                        │
│      "status": "OK",                                        │
│      "steps": [                                             │
│        {                                                    │
│          "id": "step_0",                                    │
│          "status": "OK",                                    │
│          "stdout_raw": "{\"status\":\"ok\",...}",          │
│          "exit_code": 0                                     │
│        }                                                    │
│      ]                                                      │
│    }                                                        │
└─────────────────────────────────────────────────────────────┘
                          ↓
              Return to ConnectorRuntime
                          ↓
              Return to exec_device_verb()
                          ↓
                  HTTP Response
```

---

### Phase 8: GPT Action Receives Result

```
┌─────────────────────────────────────────────────────────────┐
│ GPT Action                                                  │
│                                                             │
│ 1. GPT receives DeviceExecResponse:                        │
│    {                                                        │
│      "status": "OK",                                        │
│      "device_id": "dev.mock:001",                           │
│      "verb_id": "mock.get_status",                          │
│      "result": {                                            │
│        "step_0_stdout": "{\"status\":\"ok\",\"uptime_sec\":3600}\n",│
│        "step_0_exit_code": 0                                │
│      },                                                     │
│      "summary": "Verb executed"                             │
│    }                                                        │
│                                                             │
│ 2. GPT parses result                                       │
│    - Extract JSON from step_0_stdout                       │
│    - Parse: {"status": "ok", "uptime_sec": 3600}          │
│                                                             │
│ 3. GPT formulates response to user                         │
│    "Thiết bị mock device đang hoạt động bình thường.       │
│     Status: ok, Uptime: 3600 giây."                        │
└─────────────────────────────────────────────────────────────┘
                          ↓
                  User sees response
```

---

## 🔐 SECURITY & POLICY ENFORCEMENT

### 1. Authentication
- ✅ Token validation at every endpoint (`auth_dep()`)
- ✅ Token loaded from `.env` file
- ✅ Bearer token format enforced

### 2. Workspace Jail
- ✅ `ensure_workspace_jail()` called at:
  - `fs_write()` - Before file write
  - `fs_read()` - Before file read
  - `fs_list()` - Before directory list
  - `execute_plan()` - Before each step
  - `term_start()` - Before terminal spawn
- ✅ Rejects path traversal (`..`)
- ✅ Rejects absolute paths outside workspace
- ✅ Validates resolved paths

### 3. Network Policy
- ✅ `check_network_allowed()` called at:
  - `run_command()` - Before command execution
  - Checks `allow_network` policy
  - Blocks network commands if policy disabled

### 4. Approval Gating
- ✅ `detect_risky()` checks risky patterns
- ✅ Returns `NEED_APPROVAL` for risky commands
- ✅ Approval token required for execution
- ✅ Approval persisted to prevent replay

---

## ✅ VERIFICATION CHECKLIST

### Pipeline Flow ✅
- ✅ GPT Action → Backend OS (HTTP + Auth)
- ✅ Backend OS → Connector Plane (Device Discovery)
- ✅ Connector Plane → Kernel Plane (Plan Execution)
- ✅ Kernel Plane → Actual Execution (subprocess, file I/O)
- ✅ Results flow back: Execution → Kernel → Connector → Backend → GPT

### Architecture Compliance ✅
- ✅ **"Thin Connector Pattern"** - Connectors define capabilities, don't execute directly
- ✅ **"Kernel Primitives are the Only Muscle"** - All execution via kernel primitives
- ✅ **Policy Enforcement** - All policies enforced in kernel layer

### Security ✅
- ✅ Authentication at every endpoint
- ✅ Workspace jail enforced before file operations
- ✅ Network policy enforced before network commands
- ✅ Approval gating for risky operations

---

## 🎯 KẾT LUẬN

**Pipeline hoạt động đúng như thiết kế:**

1. ✅ **GPT Action** gọi Backend OS qua HTTP với authentication
2. ✅ **Backend OS** route requests đến đúng plane (Connector/Kernel)
3. ✅ **Connector Plane** orchestrate device discovery và capability execution
4. ✅ **Kernel Plane** execute actual operations với policy enforcement
5. ✅ **Results** flow back qua tất cả layers

**Architecture đúng:**
- Connector Plane = Thin layer (define capabilities)
- Kernel Plane = Execution layer (actual operations)
- Policies enforced at kernel layer (security boundary)

---

**File này mô phỏng end-to-end pipeline từ user chat đến actual execution.**
