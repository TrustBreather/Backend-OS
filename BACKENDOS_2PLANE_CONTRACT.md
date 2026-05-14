# BackendOS 2-Plane Contract

**Version:** v0.1  
**Status:** PROPOSED (intended to be enforced by CI)  
**Audience:** maintainers + connector authors + tool/runtime authors  
**Date:** 2026-01-06

---

## 0. Goal (triết lý "BackendOS" không drift)

BackendOS phải đạt đồng thời 2 mục tiêu tưởng như mâu thuẫn:

1. **"Chuẩn toàn cầu"** (ai cũng có thể viết connector, chạy conformance, plug đủ loại thiết bị lạ)
2. **Không làm yếu "full power"** của **owner single user** (đặc biệt flow ChatGPT Actions điều khiển PC)

=> **Cách chốt hạ:** tách 2 mặt phẳng (planes) với contract khác nhau:

- **Kernel Plane** = host OS primitives (não + tay ở PC)
- **Connector/Device Plane** = mở rộng (ngoại vi, thiết bị lạ), chuẩn hóa capability/evidence/conformance

**Chuẩn hóa là chuẩn hóa cách mô tả và cách kiểm chứng** (capability + evidence + conformance),  
**KHÔNG phải chuẩn hóa theo kiểu "bắt owner luôn bị sandbox/confirm".**

---

## 1. Definitions

### 1.1 Planes

#### A) Kernel Plane (MUST exist, MUST be stable)

Kernel Plane là "instruction set" tối thiểu để điều khiển máy host:
- job/workspace state machine
- run command
- filesystem ops
- screenshot / UI automation / terminal
- approval gate (khi cần) + tool-result formatting
- composite plan execution

**Kernel endpoints** (from OpenAPI v0.3.0-devices):
- `/health`
- `/v1/jobs/*` (create, get, delete, events, latest)
- `/v1/commands/run`
- `/v1/fs/*` (list, read, write, apply_patch)
- `/v1/plan/execute`
- `/v1/screenshot/capture`
- `/v1/approve`
- `/v1/format_tool_result`
- `/v1/artifacts/*` (meta, download)
- `/v1/term/*` (start, send, read, stop)
- `/v1/ui/*` (snapshot, find_text, click, click_text, type, key, wait_text, active_window)
- `/v1/system/capabilities`

> **NOTE:** Trong contract này, "Kernel plane" là **bắt buộc tồn tại**.  
> Device plane **KHÔNG được phép "thay thế bắt buộc"** kernel plane cho owner.

#### B) Connector / Device Plane (SHOULD exist, MAY evolve)

Device plane là lớp để nói chuyện với "ngoại vi/thiết bị lạ" theo chuẩn:
- discovery/scan
- describe capabilities (manifest/capabilities)
- lock/unlock (exclusive access)
- diagnose/exec/fix (device workflows)

**Device endpoints** (from OpenAPI v0.3.0-devices):
- `/v1/devices/scan`
- `/v1/devices/{device_id}` (get info)
- `/v1/devices/{device_id}/capabilities`
- `/v1/devices/{device_id}/lock`
- `/v1/devices/{device_id}/unlock`
- `/v1/devices/{device_id}/diagnose`
- `/v1/devices/{device_id}/exec`
- `/v1/devices/{device_id}/fix`

---

### 1.2 Operation Modes

BackendOS **MUST** expose 2 mode rõ ràng (config-level), để không ai vô tình "cắt full power" của owner:

#### Mode 1: `owner_single_user_mode` (DEFAULT)

- Owner có quyền gọi trực tiếp Kernel endpoints.
- Approval gate là "policy-driven" (pattern / high-risk) chứ không bắt buộc cho mọi thao tác.
- Connectors/devices là **optional extension**.

**Default Policy:**
```json
{
  "workspace_jail": false,
  "allow_network": true,
  "require_approval_patterns": []
}
```

#### Mode 2: `shared_connector_mode` (STRICT)

- Dành cho môi trường multi-user / share machine / share connectors.
- Enforce strong rules:
  - `workspace_jail: true`
  - `require_approval_patterns: ["*"]` (hoặc pattern cụ thể)
  - device ops bắt buộc đi qua connector/device plane
  - conformance required

> **In short:**
> - **Owner mode:** Kernel plane = full power path.
> - **Shared mode:** Kernel plane vẫn tồn tại, nhưng policies/gates nghiêm hơn + device ops qua connector.

---

## 2. Normative rules (MUST/SHOULD)

### 2.1 Kernel Plane rules (NO DRIFT)

1. **MUST:** Kernel endpoints remain available & backwards compatible across minor versions.
2. **MUST NOT:** Remove, rename, or change semantics of kernel endpoints without a Kernel MAJOR bump.
3. **MUST:** Any PR that changes Kernel request/response required fields, status meanings, or default behavior MUST be treated as breaking change.
4. **MUST NOT:** Kernel plane require device/connector plane for basic host control.

### 2.2 Connector / Device Plane rules

1. **SHOULD:** Device/connector plane be capability-driven: behavior must be inferred from declared capabilities + evidence rules.
2. **SHOULD:** Device plane support unknown devices by:
   - scan → identify minimal descriptors
   - capabilities → list supported verbs/ops
   - diagnose → produce evidence
   - exec/fix → perform action with evidence attached
3. **MUST:** Device plane be testable by a conformance runner (manifest/capabilities/evidence).

### 2.3 "Chuẩn hóa" nghĩa là gì (để không drift)

- **Chuẩn hóa** = schema + evidence contract + conformance suite.
- **Chuẩn hóa ≠** bắt buộc sandbox/confirm cho owner.
- **"Full power" không phải bug. Nó là mode.**

---

## 3. Versioning model (Kernel Contract Version)

Define 2 version numbers:

### 3.1 Kernel API SemVer (from OpenAPI `info.version`)

Example: `0.3.0-devices`

### 3.2 Kernel Contract Version (KCV)

KCV is what CI enforces by snapshot.
- **KCV MAJOR:** breaking changes in kernel endpoints semantics or wire format
- **KCV MINOR:** additive / backwards compatible changes only

**Rule:**
- Add new endpoint => OK (minor)
- Add new optional field => OK (minor)
- Change required field / meaning / remove field / rename endpoint => breaking => bump KCV major

---

## 4. Kernel Plane "Contract Snapshot" (CI-enforced)

CI **MUST** validate:
- OpenAPI current kernel surface matches committed snapshot
- Only allowed diffs (additive) are permitted unless MAJOR bump

**Implementation detail:**
- Commit file: `kernel_contract_snapshot.v0.1.json`
- CI step:
  1) Parse `openapi.yaml`
  2) Extract kernel endpoints (all paths EXCEPT `/v1/devices/*`)
  3) Generate snapshot JSON
  4) Compare to committed snapshot
  5) Fail if breaking diff

**Breaking diff examples (MUST fail):**
- removing an endpoint
- changing HTTP method or path
- changing operationId
- removing a response schema for 200/201
- adding new REQUIRED parameter or changing parameter location
- changing request schema ref (unless additive & compatible AND explicitly allowed)

**Allowed diffs (SHOULD pass):**
- new endpoint added
- new optional response status added
- new schema components added (not referenced by existing kernel endpoints)
- docstring/summary changes

---

## 5. Kernel vs Connector responsibilities (anti "driver zoo")

### Kernel plane = orchestrator primitives
- commands/run, fs ops, screenshot/ui/term, jobs, artifacts, approval
- stable semantics & minimal dependencies

### Connector plane = adapters
- drivers are internal to connector
- **MUST NOT** leak as public contract for kernel
- **MUST** pass conformance runner

---

## 6. Security baseline (minimal)

- **MUST:** Kernel API require bearer token auth (single-user token in owner mode; rotated/managed in shared mode).
- **In shared mode:**
  - **SHOULD** restrict listen address
  - **SHOULD** implement allowlist (IPs or mTLS) if exposed publicly
  - **MUST** enforce approval patterns

---

## 7. "Safe mode with network" note (scope)

This contract does not prescribe Windows Safe Mode mechanics, but requires that Kernel plane design stays minimal enough to run as a service whenever the OS permits network + service execution.

---

## Appendix A: Kernel Endpoint Set (as of v0.3.0-devices)

**Kernel plane includes:**
- `/health`
- `/v1/jobs/*` (create, get, delete, events, latest)
- `/v1/commands/run`
- `/v1/fs/*` (list, read, write, apply_patch)
- `/v1/plan/execute`
- `/v1/screenshot/capture`
- `/v1/approve`
- `/v1/format_tool_result`
- `/v1/artifacts/*` (meta, download)
- `/v1/term/*` (start, send, read, stop)
- `/v1/ui/*` (snapshot, find_text, click, click_text, type, key, wait_text, active_window)
- `/v1/system/capabilities`

**Device/connector plane includes:**
- `/v1/devices/*`

(Exact extraction must be enforced by snapshot generator in CI.)

---

## Appendix B: Default Policy (Owner Mode)

```json
{
  "workspace_jail": false,
  "allow_network": true,
  "require_approval_patterns": []
}
```

This is the **default** policy for `owner_single_user_mode`.  
It provides **full power** to the owner without restrictions.

---

## Appendix C: Enforcement

### CI Integration

1. **Kernel Contract Snapshot Check:**
   - Run `tools/check_kernel_contract.py` before merge
   - Fail if breaking changes detected (unless KCV major bump)

2. **Rulebook Check:**
   - Run `check_rulebook.py` to ensure no kernel plane violations
   - Ensure device plane doesn't replace kernel primitives

3. **Conformance Tests:**
   - Device/connector plane MUST have conformance tests
   - Kernel plane stability tests (regression)

### PR Checklist

- [ ] Kernel endpoints unchanged (or documented breaking change with KCV major bump)
- [ ] Default policy remains full power for owner mode
- [ ] Device plane doesn't require kernel plane removal
- [ ] Conformance tests pass (if device/connector changes)

---

**This contract ensures BackendOS achieves "global standardization" without weakening "full power" of owner mode.**

