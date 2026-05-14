# Plan Step Format Versioning

## Overview

Plan steps support two formats for backward compatibility during transition. Adapter automatically converts between formats.

---

## Format Versions

### v2 (New PCP v1 Format) ✅ Preferred

Flat structure with `type` field indicating step kind.

```json
{
  "id": "step_1",
  "type": "run_command",
  "command": "ssh user@host 'ls'",
  "timeout_sec": 60,
  "shell": "bash"
}
```

**Supported types:**
- `run_command`
- `fs_write`
- `fs_read`
- `fs_list`
- `term_start`, `term_send`, `term_read`, `term_stop`
- `ui_snapshot`, `ui_click_text`, `ui_type`

### v1 (Legacy Format) ⚠️ Transitional

Nested structure with `kind` and `spec` fields.

```json
{
  "id": "step_1",
  "kind": "cmd_run",
  "spec": {
    "command": "ssh user@host 'ls'",
    "timeout_sec": 60,
    "shell": "bash"
  }
}
```

**Supported kinds:**
- `cmd_run`
- `fs_write`
- `fs_read`
- `fs_list`
- `term_script`
- `ui_script`
- `connector_action`

---

## Version Detection

Adapter automatically detects format:

1. If step has `type` field → v2 format
2. If step has `kind` field → v1 format
3. If step has neither → **ERROR** (invalid format)

---

## Conversion Rules

### v2 → v1 (Adapter)

Adapter converts v2 to v1 for existing runtime:

```python
# v2 input
{"type": "run_command", "command": "ls", "id": "step_1"}

# v2 → v1 conversion
{
  "id": "step_1",
  "kind": "cmd_run",  # _map_step_type_to_kind("run_command")
  "spec": {
    "command": "ls"  # All fields except "type" and "id" go into "spec"
  }
}
```

**Fail-Fast:** Unknown `type` values raise `ValueError` (not defaulted to `cmd_run`).

### v1 → v2 (Future)

Future runtime will accept v1 natively (no conversion needed). v2 will be the preferred format for new connectors.

---

## Validation

### Required Fields

**v2 format:**
- `type` (required): Must be valid step type
- `id` (optional): Step identifier

**v1 format:**
- `kind` (required): Must be valid step kind
- `spec` (required): Dict with step-specific fields
- `id` (optional): Step identifier

### Unknown Types/Kinds

- **v2 unknown type:** Raises `ValueError` with list of supported types (FAIL-FAST)
- **v1 unknown kind:** Runtime will handle (may fail during execution, but detected earlier in adapter)

---

## Migration Guide

### For New Connectors

**Use v2 format** (preferred):

```python
def action(ctx: dict, req: dict) -> dict:
    plan = [{
        "type": "run_command",  # ✅ v2 format
        "command": "echo hello",
        "timeout_sec": 10
    }]
    return {"status": "OK", "plan": plan, ...}
```

### For Existing Connectors

**v1 format still works** (backward compatible):

```python
def legacy_action():
    return {
        "plan": [{
            "kind": "cmd_run",  # ⚠️ v1 format (legacy)
            "spec": {
                "command": "echo hello",
                "timeout_sec": 10
            }
        }]
    }
```

**Migration path:**
1. No immediate action required (v1 still supported)
2. When refactoring, update to v2 format
3. Test to ensure behavior unchanged

---

## Future Plan

### Phase 1 (Current - v70)
- ✅ Adapter converts v2 → v1
- ✅ Runtime accepts v1 (existing format)
- ✅ Validation with fail-fast on unknown types

### Phase 2 (Future)
- Runtime supports both v1 and v2 natively
- Adapter becomes optional (for compatibility only)

### Phase 3 (Future)
- v1 deprecated, v2 only
- Remove adapter conversion layer

---

## Examples

### Example 1: v2 Format (SSH Connector)

```python
plan = [
    {
        "id": "ssh_exec",
        "type": "run_command",
        "command": f"ssh {user}@{host} '{command}'",
        "timeout_sec": 60
    }
]
```

### Example 2: v1 Format (Legacy Connector)

```python
plan = [
    {
        "id": "ssh_exec",
        "kind": "cmd_run",
        "spec": {
            "command": f"ssh {user}@{host} '{command}'",
            "timeout_sec": 60
        }
    }
]
```

### Example 3: Invalid Format (Error)

```python
plan = [
    {
        "id": "bad_step",
        "command": "echo hello"  # ❌ Missing "type" or "kind"
    }
]
# Raises: ValueError("Plan step 0 has neither 'type' (v2) nor 'kind' (v1) field")
```

---

## References

- Adapter code: `connector_runtime/adapter.py`
- Executor: `connector_runtime/executor.py`
- PCP v1 Spec: `docs/PCP_V1_CONNECTOR_SPEC.md`
