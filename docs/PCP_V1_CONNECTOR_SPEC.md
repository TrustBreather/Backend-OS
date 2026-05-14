# Peripheral Connector Protocol v1 (PCP v1) - Specification

**Version:** 1.0.0  
**Date:** 2025-01-02  
**Status:** Stable

---

## 0. Overview

PCP v1 defines a standardized way to connect, discover, and interact with peripheral devices (printers, routers, IoT devices, embedded systems, etc.) in the BackendOS ecosystem.

### Core Principles

1. **Thin Connector Pattern**: Connectors map verbs to kernel primitives (`PlanStep`s), not direct system calls
2. **LLM Orchestration**: LLM (via GPT Actions) decides which verb to call and when
3. **Evidence-Driven**: Every verb execution must provide verifiable evidence
4. **Policy Gate**: All side-effects go through kernel primitives for policy/approval/jail enforcement

---

## 1. Manifest Schema

### 1.1 Manifest Structure

```yaml
id: <connector_id>                    # e.g., "ssh.generic", "printer.ipp"
version: v0.1
name: <display_name>
description: <description>
author: <author>
license: <license>

targets:
  - device_class: <class>             # "printer", "router", "esp32", "other"
    transports: [<transport_list>]    # ["ssh", "http", "serial", "usb", ...]

requirements:
  os: [<os_list>]                     # ["windows", "linux", "macos"]
  permissions:
    requires_admin: <bool>
    requires_network: <bool>

runtime:
  mode: inprocess                     # "inprocess" or "subprocess"
  entrypoint: <module_or_path>        # Python module name or .py file path

discovery:
  methods:
    - type: <method_type>             # "custom", "inventory", "serial_enumerate", "cli"
      config: <config_dict>

capabilities:
  - verb_id: <verb_id>                # e.g., "ssh.exec", "printer.print_test_page"
    title: <title>
    description: <description>
    risk: <risk_level>                # "low", "medium", "high"
    approval_required: <bool>
    params_schema: <JSONSchema>
    result_schema: <JSONSchema>
    evidence_contract: <EvidenceContract>
    implementation:
      steps:
        - id: <step_id>
          kind: <step_kind>           # "cmd_run", "fs_write", "fs_read", "fs_list", "connector_action"
          spec: <step_spec>
```

### 1.2 Discovery Methods

#### `custom`
- Calls `discover()` function from connector runtime entrypoint
- Used for connectors with custom discovery logic

```yaml
discovery:
  methods:
    - type: custom
      config:
        always_return_one: true       # Optional: always return one mock device
        device_id: "template:local"   # Optional: device ID to return
        display_name: "Template Device"  # Optional: display name
```

#### `inventory`
- Uses static inventory list (from config or external source)
- For devices that don't support auto-discovery

```yaml
discovery:
  methods:
    - type: inventory
      config:
        inventory_path: "workspace/inventory/devices.json"  # Optional
```

#### `serial_enumerate`
- Enumerates serial ports (COM ports on Windows, /dev/tty* on Linux)
- Used for serial-based devices

```yaml
discovery:
  methods:
    - type: serial_enumerate
      config:
        baud_rates: [115200, 9600]    # Optional: test with these baud rates
```

#### `cli`
- Executes CLI command to discover devices (e.g., `adb devices`, `snmpwalk`)
- Used when device discovery requires external tool

```yaml
discovery:
  methods:
    - type: cli
      config:
        command: "adb devices"
        parse_output: true            # Optional: parse command output
```

### 1.3 Step Kinds

#### `cmd_run`
Execute shell command via kernel primitive `run_command`.

```yaml
- id: execute_ssh
  kind: cmd_run
  spec:
    shell: "bash"                     # Optional: "bash", "powershell", "cmd"
    command: "ssh ${user}@${host} '${command}'"
    timeout_sec: 60
    cwd: "workspace"                  # Optional: working directory
```

#### `fs_write`
Write file via kernel primitive `fs_write`.

```yaml
- id: write_config
  kind: fs_write
  spec:
    path: "workspace/config/${device_id}.json"
    content: '{"setting": "${value}"}'
    encoding: "utf-8"                 # Optional: default "utf-8-sig"
```

#### `fs_read`
Read file via kernel primitive `fs_read`.

```yaml
- id: read_log
  kind: fs_read
  spec:
    path: "workspace/logs/${device_id}.log"
    max_bytes: 50000                  # Optional: default 50000
```

#### `fs_list`
List directory via kernel primitive `fs_list`.

```yaml
- id: list_files
  kind: fs_list
  spec:
    path: "workspace/artifacts"
    pattern: "*.log"                  # Optional: default "*"
    recursive: true                   # Optional: default false
    directories_only: false           # Optional: default false
    max_entries: 2000                 # Optional: default 2000
```

#### `connector_action`
Call Python function from connector runtime entrypoint.

```yaml
- id: get_status
  kind: connector_action
  spec:
    action: get_status                # Function name in entrypoint module
    args: {}                          # Arguments to pass to function
```

**Legacy mode (v68):** Function signature: `function(**args) -> dict`

**PCP v1 mode:** Function signature: `action(ctx: dict, req: dict) -> dict`

---

## 2. Entrypoint Interface

### 2.1 Legacy Mode (v68)

Functions are called by name with keyword arguments.

```python
def get_status() -> Dict[str, Any]:
    """Return device status"""
    return {
        "status": "online",
        "uptime": 3600
    }

def exec_command(command: str, timeout: int = 30) -> Dict[str, Any]:
    """Execute command and return result"""
    return {
        "output": "command output",
        "exit_code": 0
    }
```

### 2.2 PCP v1 Mode (New)

Single `action` function receives context and request.

```python
def action(ctx: dict, req: dict) -> dict:
    """
    PCP v1 entrypoint
    
    Args:
        ctx: Context dict with keys:
            - job_id: str
            - workspace_path: str
            - device_id: Optional[str]
            - now_iso: str (ISO timestamp)
        req: Request dict with keys:
            - verb_id: str
            - parameters: dict
            - approval_token: Optional[str]
    
    Returns:
        dict with keys:
            - status: "OK" | "FAILED" | "NEED_APPROVAL"
            - summary: str
            - plan: List[Dict]  # Optional: PlanStep dicts
            - output: Dict       # Optional: structured output
            - artifacts: List[Dict]  # Optional: artifact refs
            - evidence: Dict     # Optional: evidence fields
            - suggested_next: str  # Optional: "continue" | "ask_user" | "retry" | ...
    """
    verb_id = req["verb_id"]
    params = req.get("parameters", {})
    
    if verb_id == "ssh.exec":
        # Build plan steps
        plan = [{
            "id": "ssh_exec",
            "kind": "cmd_run",
            "spec": {
                "command": f"ssh {params['user']}@{params['host']} '{params['command']}'",
                "timeout_sec": params.get("timeout_seconds", 60)
            }
        }]
        
        return {
            "status": "OK",
            "summary": "Planned SSH execution",
            "plan": plan,
            "output": {},
            "artifacts": [],
            "evidence": {},
            "suggested_next": "continue"
        }
    
    return {
        "status": "FAILED",
        "summary": f"Unknown verb: {verb_id}",
        "plan": [],
        "output": {},
        "artifacts": [],
        "evidence": {},
        "suggested_next": "ask_user"
    }
```

---

## 3. Evidence Contract (PCP v1)

### 3.1 Schema

```yaml
evidence_contract:
  schema: pcp.evidence_contract.v1
  requirements:
    - id: <requirement_id>
      kind: <kind>                    # "output_field", "artifact", "log"
      required: <bool>
      severity: <severity>            # "error", "warn"
      match:
        pointer: <JSONPointer>        # For output_field
        artifact_kind: <kind>         # For artifact
        path_pattern: <glob>          # For artifact
  checks:
    - id: <check_id>
      op: <operator>                  # "equals", "exists", "in_range", "regex"
      severity: <severity>            # "error", "warn"
      target:
        source: <source>              # "output", "artifacts", "evidence"
        pointer: <JSONPointer>
      expected: <value>               # For "equals"
      value: <value>                  # Alias for "expected"
      min: <number>                   # For "in_range"
      max: <number>                   # For "in_range"
      pattern: <regex>                # For "regex"
```

### 3.2 Operators

- `equals`: Target value must equal expected value
- `exists`: Target field must exist (not None)
- `in_range`: Target value must be within [min, max]
- `regex`: Target value must match regex pattern

### 3.3 Example

```yaml
evidence_contract:
  schema: pcp.evidence_contract.v1
  requirements:
    - id: exit_code_output
      kind: output_field
      required: true
      severity: error
      match:
        pointer: /exit_code
    - id: log_artifact
      kind: artifact
      required: true
      severity: error
      match:
        artifact_kind: file
        path_pattern: "workspace/artifacts/*.log"
  checks:
    - id: exit_code_zero
      op: equals
      severity: error
      target:
        source: output
        pointer: /exit_code
      expected: 0
    - id: log_file_exists
      op: exists
      severity: warn
      target:
        source: artifacts
        pointer: /log_file
```

---

## 4. PlanStep Schema

### 4.1 Structure

```python
class PlanStep:
    id: str
    type: Literal["run_command", "fs_write", "fs_read", "fs_list"]
    shell: Optional[Shell] = None          # For run_command
    cwd: Optional[str] = None              # For run_command
    command: Optional[str] = None          # For run_command
    path: Optional[str] = None             # For fs_*
    content: Optional[str] = None          # For fs_write
    encoding: Optional[str] = "utf-8-sig"  # For fs_write
    max_bytes: Optional[int] = 50000       # For fs_read
    pattern: Optional[str] = "*"           # For fs_list
    recursive: Optional[bool] = False      # For fs_list
    directories_only: Optional[bool] = False  # For fs_list
    max_entries: Optional[int] = 2000      # For fs_list
    approval_token: Optional[str] = None   # For run_command (if approval required)
```

### 4.2 Execution Flow

1. Connector returns `plan: [PlanStep dict, ...]`
2. Executor compiles each dict to `PlanStep` object
3. Kernel `execute_plan()` executes all steps
4. Results are mapped back to `output` and `evidence` (via base runtime mapping)
5. Evidence contract is validated

---

## 5. Base Runtime Mapping

After `execute_plan()` completes, runtime automatically maps results to structured output/evidence.

### 5.1 Mapping Rules

```python
def map_plan_to_output_evidence(connector_result, plan_execute_response):
    output = {"steps": []}
    evidence = {}
    artifacts = list(connector_result.get("artifacts", []))
    
    for step_res in plan_execute_response["results"]:
        output["steps"].append(step_res)
        
        if step_res["type"] == "run_command":
            evidence["exit_code"] = step_res.get("exit_code", None)
            # Parse HTTP status marker if present
            stdout = (step_res.get("stdout") or "")
            if "__HTTP_STATUS__:" in stdout:
                try:
                    evidence["http_status"] = int(
                        stdout.split("__HTTP_STATUS__:")[-1].splitlines()[0].strip()
                    )
                except Exception:
                    pass
        
        elif step_res["type"] == "fs_list":
            output["entries"] = step_res.get("entries", [])
            output["returned_count"] = step_res.get("returned_count", 0)
        
        # Collect artifacts from step results
        for a in step_res.get("artifacts", []):
            artifacts.append(a)
    
    # Status decision
    if any(r.get("status") in ("FAILED", "ERROR") 
           for r in plan_execute_response["results"]):
        status = "FAILED"
    else:
        status = connector_result.get("status", "OK")
    
    return status, output, evidence, artifacts
```

---

## 6. Canonical Response Format

Every verb execution returns:

```json
{
  "status": "OK" | "FAILED" | "NEED_APPROVAL" | "SKIP",
  "summary": "human readable summary",
  "plan": [...],              // Optional: audit trail of executed steps
  "output": {...},            // Structured output (from mapping or connector)
  "artifacts": [...],         // List of artifact references
  "evidence": {...},          // Evidence fields for contract validation
  "suggested_next": "continue" | "ask_user" | "retry" | "approve_required" | "done"
}
```

---

## 7. Risk Levels & Approval

### 7.1 Risk Levels

- **low**: Read-only operations, no side effects
- **medium**: Writes config, restarts service, changes state (reversible)
- **high**: Factory reset, firmware update, destructive operations (irreversible)

### 7.2 Approval Flow

1. LLM calls `/v1/devices/{id}/exec` with verb_id + params
2. Backend checks `approval_required` flag or `risk == "high"`
3. If required and no token → return `NEED_APPROVAL` with `approval_token`
4. LLM calls `/v1/approve` with token
5. LLM retries exec with same token in request body

---

## 8. Conformance Requirements

Every connector MUST:

1. ✅ Have valid manifest (loads without errors)
2. ✅ Discovery returns >= 1 device (or deterministic for inventory-based)
3. ✅ Capabilities endpoint lists >= 1 verb
4. ✅ At least one low-risk verb executes successfully
5. ✅ Evidence contract validates for executed verbs
6. ✅ High-risk verbs return NEED_APPROVAL without token

---

## 9. Example: SSH Connector

### 9.1 Manifest

See `connectors/ssh.generic.yaml` for full example.

### 9.2 Entrypoint

See `connectors/ssh_generic.py` for full example.

---

## 10. Plan-Only Rule (Security Requirement)

**CRITICAL:** Connector entrypoints **MUST NOT** execute side-effects directly. All operations must go through plan steps.

**Forbidden:**
- ❌ `subprocess.run()`, `os.system()`, `subprocess.Popen()`
- ❌ `requests.get()`, `urllib.request`, `socket` (direct network calls)
- ❌ Direct file I/O outside workspace (`open()`, `pathlib.Path.write_text()`)

**Allowed:**
- ✅ Pure computation (parsing JSON, formatting strings, calculating checksums)
- ✅ Building plan steps
- ✅ Parsing output from plan execution

**Why:** Kernel primitives enforce policy (workspace_jail, allow_network, approval gates). Bypassing them breaks security boundaries.

**Enforcement:** Currently documented only. Future: static analysis or runtime sandbox.

See `docs/PLAN_ONLY_RULE.md` for detailed examples and enforcement strategies.

---

## 11. Plan Format Versioning

Plan steps support two formats for backward compatibility:

- **v2 (preferred):** `{"type": "run_command", "command": "...", ...}`
- **v1 (legacy):** `{"kind": "cmd_run", "spec": {"command": "...", ...}}`

Adapter automatically converts v2 → v1. Unknown `type` values raise `ValueError` (FAIL-FAST).

See `docs/PLAN_FORMAT_VERSIONING.md` for details.

---

## 10. Migration from v0.0 to v0.1

Use `ManifestMigrator.migrate_v0_to_v1()` to convert legacy manifests.

Changes:
- `verb` → `verb_id`
- `parameters` → `params_schema`
- `evidence_contract` list format → dict format with `schema`, `requirements`, `checks`
- `requirements` restructured
- `implementation.steps` format standardized

---

## 11. References

- Template connector: `connectors/template_device/`
- Example requests: `examples/requests.json`
- Base runtime mapping: `connector_runtime/mapping.py`
- Executor: `connector_runtime/executor.py`
