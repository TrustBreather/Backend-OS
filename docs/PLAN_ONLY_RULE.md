# Plan-Only Rule for Connector Actions

## Overview

Connector entrypoints (functions called via `connector_action` steps) **MUST** follow the **Plan-Only Rule**: all side-effects must go through kernel primitives via plan steps, not direct system calls.

---

## Rule Statement

**Connector code MUST:**
- ✅ Build plan steps (return `plan: [...]`)
- ✅ Parse output from plan execution results
- ✅ Format evidence for contract validation
- ✅ Return structured `output`, `artifacts`, `evidence`

**Connector code MUST NOT:**
- ❌ Call `os.system()`, `subprocess.run()`, `subprocess.Popen()`
- ❌ Import and use `requests`, `urllib`, `socket` (network libs)
- ❌ Directly open files outside workspace with `open()`, `pathlib.Path.write_text()`
- ❌ Import and use vendor SDKs that make system calls (unless wrapped in plan steps)

**Exception:** Pure computation and data transformation are allowed (e.g., parsing JSON, formatting strings, calculating checksums).

---

## Why This Rule Exists

1. **Policy Enforcement**: Kernel primitives enforce workspace_jail, allow_network, approval gates. Bypassing them breaks security boundaries.

2. **Audit Trail**: All operations should appear in job events/logs. Direct system calls bypass audit.

3. **Consistency**: Evidence contracts assume operations went through kernel primitives. Direct calls make verification impossible.

4. **Testability**: Plan steps can be mocked/validated. Direct calls cannot.

---

## Examples

### ✅ CORRECT: Return Plan Steps

```python
def action(ctx: dict, req: dict) -> dict:
    verb_id = req["verb_id"]
    params = req.get("parameters", {})
    
    if verb_id == "ssh.exec":
        plan = [{
            "type": "run_command",
            "command": f"ssh {params['user']}@{params['host']} '{params['command']}'",
            "timeout_sec": 60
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
```

### ❌ WRONG: Direct System Call

```python
def action(ctx: dict, req: dict) -> dict:
    import subprocess  # ❌ Not allowed
    
    result = subprocess.run(
        ["ssh", f"{params['user']}@{params['host']}", params['command']],
        capture_output=True,
        timeout=60
    )  # ❌ Bypasses kernel policy
    
    return {
        "status": "OK",
        "output": {"exit_code": result.returncode, "stdout": result.stdout}
        # ❌ No plan, no policy enforcement, no audit trail
    }
```

### ❌ WRONG: Direct File Write

```python
def action(ctx: dict, req: dict) -> dict:
    from pathlib import Path
    
    # ❌ Writing directly outside workspace
    Path("/tmp/config.json").write_text(json.dumps(params))
    
    return {"status": "OK"}  # ❌ Bypasses workspace_jail
```

### ✅ CORRECT: File Write via Plan

```python
def action(ctx: dict, req: dict) -> dict:
    plan = [{
        "type": "fs_write",
        "path": "workspace/config.json",  # ✅ Inside workspace
        "content": json.dumps(params),
        "encoding": "utf-8"
    }]
    return {
        "status": "OK",
        "plan": plan,  # ✅ Goes through kernel policy
        "output": {},
        "artifacts": [{"kind": "file", "path": "workspace/config.json"}]
    }
```

### ✅ ALLOWED: Pure Computation

```python
def action(ctx: dict, req: dict) -> dict:
    import json
    import hashlib
    
    # ✅ Pure computation - no side effects
    data = req.get("parameters", {})
    checksum = hashlib.sha256(json.dumps(data).encode()).hexdigest()
    
    return {
        "status": "OK",
        "output": {"checksum": checksum},  # ✅ No plan needed for pure computation
        "plan": [],
        "artifacts": [],
        "evidence": {}
    }
```

---

## Enforcement (Future)

### Option 1: Static Analysis (Recommended)

Add linter rules that detect forbidden imports and calls:

```python
# .pylintrc or pyproject.toml
[connector_imports]
forbidden = [
    "subprocess",
    "os.system",
    "os.spawn",
    "requests",
    "urllib",
    "socket",
    "multiprocessing",
]
```

### Option 2: Runtime Sandbox (Pragmatic)

If `CONNECTOR_PLAN_ONLY=1` environment variable is set:

1. Wrap connector_action in restricted execution context
2. Block forbidden imports at module load time
3. Monitor for suspicious calls (optional, can be slow)

### Option 3: Subprocess Isolation (Strict)

Run connector_action in separate subprocess with:
- Timeout
- Restricted environment (no network access)
- Output validation (only JSON allowed)
- Connector must return plan as JSON, never execute directly

---

## Current Status (v70)

**Enforcement:** ⚠️ **NONE** - Rule is documented but not enforced.

**Risk:** Medium - Malicious or buggy connector code can bypass policy.

**Recommendation:** 
1. ✅ Add static analysis in CI/CD (pylint custom rules)
2. ✅ Document rule clearly (this file)
3. ⚠️ Consider runtime sandbox for production (future work)

---

## Migration Path

For existing connectors that violate this rule:

1. **Identify violations:** Check for `subprocess`, `requests`, `os.system` imports/calls
2. **Refactor:** Move side-effects to plan steps
3. **Test:** Verify behavior unchanged, but now goes through kernel
4. **Update tests:** Ensure conformance tests still pass

---

## References

- PCP v1 Spec: `docs/PCP_V1_CONNECTOR_SPEC.md`
- Entrypoint Interface: `docs/PCP_V1_CONNECTOR_SPEC.md#21-entrypoint-interface`
- Kernel Primitives: `BACKEND_OS_PROTOCOL_SPEC.md`
