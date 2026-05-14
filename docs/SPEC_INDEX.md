# BackendOS Specification Index

## Connector Specifications

### [PCP V1 Connector Spec](./PCP_V1_CONNECTOR_SPEC.md)
Complete specification for Peripheral Connector Protocol v1, including:
- Manifest schema
- Entrypoint interface (legacy and PCP v1 mode)
- Evidence contract format
- PlanStep schema
- Base runtime mapping
- Risk levels and approval flow
- **Plan-Only Rule (Security Requirement)** ⚠️
- **Plan Format Versioning** 📋

**Use this spec when:**
- Creating a new connector
- Migrating existing connector to PCP v1
- Understanding how connectors integrate with kernel

---

### [Plan-Only Rule](./PLAN_ONLY_RULE.md)
Security requirement: connector entrypoints MUST NOT execute side-effects directly.

**Key rules:**
- ✅ All operations must go through plan steps
- ❌ Forbidden: `subprocess`, `requests`, direct file I/O
- ✅ Allowed: Pure computation, building plans

**Use this doc when:**
- Writing connector entrypoints
- Auditing connector code for security violations
- Understanding why connectors must be "thin"

---

### [Plan Format Versioning](./PLAN_FORMAT_VERSIONING.md)
Guide to plan step format versions (v1 vs v2) and migration path.

**Formats:**
- v2 (preferred): `{"type": "run_command", ...}`
- v1 (legacy): `{"kind": "cmd_run", "spec": {...}}`

**Use this doc when:**
- Converting between plan formats
- Understanding adapter conversion logic
- Migrating connectors to v2 format

---

## Conformance Specifications

### [Conformance Suite v1 Spec](./CONFORMANCE_SUITE_V1_SPEC.md)
Complete specification for conformance testing, including:
- Test categories (Kernel, Connector, Destructive)
- Test format and structure
- Required test coverage
- Assertion logic
- CI/CD integration

**Use this spec when:**
- Writing conformance tests
- Verifying connector compliance
- Setting up CI/CD pipelines

---

## Implementation Guides

### Template Connector
- **Location:** `connectors/template_device/`
- **Includes:**
  - `manifest.yaml` - Example manifest with 3 verbs
  - `template_support.py` - Example entrypoint implementation
  - `README.md` - Step-by-step guide

### Example Requests
- **Location:** `examples/requests.json`
- Complete example API requests for template connector

---

## Patch Files

### [Patches README](../patches/README.md)
All unified diff patches for V69/V70 fixes:
1. UIElement field mismatch
2. device_manager indent issue
3. Destructive test handlers
4. fs_list compile step
5. Manifest loader hardening
6. verb_id pass to connector_action
7. **Fail-open → fail-fast (adapter)** ⚠️ NEW

---

## Quick Start

1. **Creating a new connector:**
   - Read [PCP V1 Connector Spec](./PCP_V1_CONNECTOR_SPEC.md)
   - Read [Plan-Only Rule](./PLAN_ONLY_RULE.md) ⚠️ **IMPORTANT**
   - Copy `connectors/template_device/` → `connectors/<your_connector>/`
   - Implement entrypoint functions (plan-only!)
   - Write conformance tests

2. **Testing your connector:**
   - Read [Conformance Suite v1 Spec](./CONFORMANCE_SUITE_V1_SPEC.md)
   - Ensure all required tests pass
   - Add custom tests for connector-specific behavior

3. **Applying fixes:**
   - See `patches/README.md` for patch index
   - Apply patches using `git apply` or `patch` command

---

## Related Documents

- `BACKENDOS_RULEBOOK.txt` - Design rules and constraints
- `BACKEND_OS_PROTOCOL_SPEC.md` - Overall protocol architecture
- `PCP_V1_IMPLEMENTATION_SUMMARY.md` - Implementation status
- `V69_ANALYSIS_CONFIRMATION.md` - V69 audit results
- `V69_FIXES_SUMMARY.md` - Summary of all V69 fixes
- `V70_ANALYSIS_CONFIRMATION.md` - V70 audit results ⚠️ NEW
