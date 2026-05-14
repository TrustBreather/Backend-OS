# Phân Tích Kiến Trúc Hệ Thống - 6 Nguyên Tắc "Xương Sống"

**Date:** 2025-01-09  
**Version:** v71  
**Status:** ✅ **ĐÚNG HƯỚNG** với 1 điểm cần chỉnh

---

## Tổng Quan

Hệ thống BackendOS đang đi **đúng hướng** với kiến trúc "xương sống = kernel primitives + policy gate, connector plane = lớp chuẩn hoá". Tuy nhiên có **1 điểm cần chỉnh** và **1-2 điểm cần siết enforcement**.

---

## Checklist 6 Nguyên Tắc

### ✅ 1. Kernel Primitives là "Cơ Bắp Duy Nhất"

**Status:** ✅ **PASS** (Đúng hướng)

**Evidence:**
- ✅ Connector `ssh_generic.py` chỉ build plan steps, không tự execute:
  ```python
  plan = [{
      "type": "run_command",
      "command": ssh_cmd,
      "timeout_seconds": timeout
  }]
  ```
- ✅ Runtime executor (`connector_runtime/executor.py`) compile plan → gọi `execute_plan()` trong kernel
- ✅ Tất cả side-effects đi qua kernel primitives: `run_command`, `fs_*`, `term_*`, `ui_*`

**⚠️ Exception cần kiểm tra:**
- `connectors/host.windows.safe_mode/safe_mode_support.py` có `import subprocess` - cần verify không bypass kernel

**Recommendation:**
- ✅ Kiểm tra `safe_mode_support.py` chỉ dùng subprocess trong context của `connector_action` step (được kernel execute)
- ✅ Đảm bảo không có connector nào tự gọi `subprocess.run()`, `os.system()`, `socket`, `requests` trực tiếp

---

### ✅ 2. Policy/Approval là "Cửa Chặn Duy Nhất"

**Status:** ✅ **PASS** (Đúng hướng)

**Evidence:**
- ✅ Policy enforcement ở kernel level (`app.py`):
  ```python
  ensure_workspace_jail(req.job_id, resolved_cwd)
  check_network_allowed(req.job_id, req.command)
  detect_risky(req.command, policy.get("require_approval_patterns", []))
  ```
- ✅ Connector chỉ khai báo `risk_level`/`approval_required` trong manifest:
  ```yaml
  risk: "high"
  approval_required: true
  ```
- ✅ Kernel kiểm tra và enforce approval gate trước khi execute

**Recommendation:**
- ✅ Đảm bảo không có connector nào tự implement security bypass
- ✅ Verify approval flow hoạt động cho cả kernel primitives và connector verbs

---

### ✅ 3. Connector Plane chỉ là "Đường Tắt", không phải "Não"

**Status:** ✅ **PASS** (Đúng hướng)

**Evidence:**
- ✅ Connector chỉ build plan steps, không quyết định workflow:
  ```python
  # connector chỉ compile verb → plan
  plan = [{"type": "run_command", ...}]
  return {"status": "OK", "plan": plan, ...}
  ```
- ✅ LLM/Client là người điều phối:
  - Gọi `/v1/devices/scan`
  - Gọi `/v1/devices/{id}/capabilities`
  - Gọi `/v1/devices/{id}/exec`
- ✅ Runtime chỉ kiểm tra verb_id tồn tại → compile xuống plan → kernel execute

**Recommendation:**
- ✅ Đảm bảo connector không có logic điều phối workflow
- ✅ Verify manifest không có field "workflow" hoặc "orchestration"

---

### ✅ 4. Manifest là Contract, không phải Logic

**Status:** ✅ **PASS** (Đúng hướng)

**Evidence:**
- ✅ Manifest schema (`schemas/connector-manifest.v1.json`) chỉ định nghĩa:
  - `verb_id`, `params_schema`, `result_schema`
  - `evidence_contract`
  - `risk`/`approval_required` metadata
- ✅ Thực thi nằm ở:
  - Kernel primitives (`app.py`)
  - Connector runtime compile plan (`connector_runtime/executor.py`)
  - LLM controller quyết định bước

**⚠️ Cần chỉnh:**
- ❌ `CONNECTOR_DEFINITION_OF_DONE.txt` Rule #1 mô tả manifest theo kiểu cũ:
  ```
  - Có `id`, `version`, `device_class`, `transports`
  ```
- ✅ Schema canonical dùng `targets[]` + `name`:
  ```json
  "required": ["id", "version", "name", "targets", "discovery", "capabilities"]
  ```

**Recommendation:**
- ⚠️ **FIX REQUIRED:** Update `CONNECTOR_DEFINITION_OF_DONE.txt` Rule #1 để khớp schema canonical

---

### ✅ 5. Fail-Fast thay vì Fail-Open

**Status:** ✅ **PASS** (Đã fix - fail-fast)

**Evidence:**
- ✅ `connector_runtime/adapter.py` _map_step_type_to_kind() raise ValueError cho unknown type:
  ```python
  if step_type not in mapping:
      raise ValueError(
          f"Unknown plan step type: '{step_type}'. "
          f"Supported types: {', '.join(sorted(mapping.keys()))}."
      )
  ```
- ✅ Plan step validation fail-fast:
  ```python
  if not isinstance(step, dict):
      raise ValueError(f"Plan step {i} must be a dictionary")
  if "type" not in step and "kind" not in step:
      raise ValueError("Plan step has neither 'type' nor 'kind' field")
  ```
- ✅ Manifest validation strict (fail-closed):
  - `manifest_validator.py` validate schema
  - `connector_manifest.py` filter `_rejected` manifests

**Recommendation:**
- ✅ Đảm bảo không có default fallback sang `cmd_run` khi unknown type
- ✅ Verify tất cả validation đều fail-fast, không fail-open

---

### ✅ 6. Chuẩn Hoá Response + Evidence để LLM tự chạy tiếp

**Status:** ✅ **PASS** (Đúng hướng)

**Evidence:**
- ✅ `RunCommandResponse` có đầy đủ fields:
  ```python
  status: Status
  summary: str
  stdout_raw: str
  stderr_raw: str
  error_code: Optional[str]
  artifacts: List[ArtifactRef]
  suggested_next: Literal["continue", "retry", "ask_user", ...]
  detected_interactive: bool
  ```
- ✅ Connector result format chuẩn:
  ```python
  {
      "status": "OK",
      "summary": "...",
      "output": {...},
      "artifacts": [...],
      "evidence": {...},
      "suggested_next": "continue"
  }
  ```
- ✅ Evidence contract chuẩn hoá:
  - Schema: `pcp.evidence_contract.v1`
  - Requirements: `List[Requirement]`
  - Checks: `List[CheckExpr]` (JSON-based, NO eval)

**Recommendation:**
- ✅ Đảm bảo tất cả responses có đầy đủ fields
- ✅ Verify LLM có thể parse và quyết định next action từ response

---

## Tổng Kết Checklist

| Nguyên Tắc | Status | Notes |
|-----------|--------|-------|
| 1. Kernel Primitives duy nhất | ✅ PASS | Connector chỉ build plan, không execute |
| 2. Policy/Approval duy nhất | ✅ PASS | Policy ở kernel, connector chỉ khai báo |
| 3. Connector = đường tắt | ✅ PASS | Không có logic điều phối |
| 4. Manifest = contract | ⚠️ NEEDS FIX | Rule #1 mô tả kiểu cũ |
| 5. Fail-fast | ✅ PASS | Đã fix fail-open → fail-fast |
| 6. Chuẩn hoá response | ✅ PASS | Format đầy đủ cho LLM |

**Overall:** ✅ **5/6 PASS**, ⚠️ **1/6 NEEDS FIX**

---

## Điểm Cần Chỉnh

### 1. ❌ CONNECTOR_DEFINITION_OF_DONE.txt Rule #1

**Issue:** Mô tả manifest theo kiểu cũ (top-level `device_class`/`transports`)

**Current:**
```
- Có `id`, `version`, `device_class`, `transports`
```

**Should be:**
```
- Canonical (PCP v1): phải có tối thiểu:
  - id, version, name
  - targets[] (mỗi target có device_class + transports[])
  - discovery (methods[])
  - capabilities[]
- Back-compat: nếu còn top-level device_class/transports thì chỉ chấp nhận như legacy
```

**Fix:** Update Rule #1 trong `CONNECTOR_DEFINITION_OF_DONE.txt`

---

## Điểm Cần Siết Enforcement

### 1. ⚠️ CI/Pre-merge Gate

**Status:** Có rulebook + conformance runner, nhưng chưa chắc đã wired vào CI

**Current:**
- ✅ `tools/check_rulebook.py` - rulebook checker
- ✅ `tools/conformance_runner.py` - conformance suite
- ❓ Chưa rõ có wired vào CI pipeline chưa

**Recommendation:**
- ✅ Tạo CI workflow (GitHub Actions) để enforce:
  1. Rulebook validation
  2. Conformance suite
  3. Manifest schema validation

---

## Kết Luận

### ✅ Đúng Hướng

Hệ thống đang đi **đúng hướng** với:
- ✅ Kernel primitives là lõi duy nhất
- ✅ Policy/approval ở kernel level
- ✅ Connector chỉ compile plan, không execute
- ✅ Manifest là contract, không phải logic
- ✅ Fail-fast đã được implement
- ✅ Response format chuẩn hoá cho LLM

### ⚠️ Cần Chỉnh

1. **Update CONNECTOR_DEFINITION_OF_DONE.txt Rule #1** để khớp schema canonical (`targets[]` thay vì top-level `device_class`)

### 💡 Cần Siết

1. **CI/Pre-merge Gate** - Đảm bảo conformance/rulebook là merge gate thật (wired vào CI)

---

## Next Steps

1. ✅ Fix Rule #1 trong `CONNECTOR_DEFINITION_OF_DONE.txt`
2. ✅ Verify không có connector nào bypass kernel (check `safe_mode_support.py`)
3. ✅ Tạo CI workflow để enforce conformance/rulebook
4. ✅ Document "Plan-Only Rule" để dev không tự execute trong connector

---

## Chốt Lại

**Đúng hướng xương sống** = ✅ Kernel primitives + policy gate là lõi duy nhất; connector plane chỉ compile verbs → plan steps và chuẩn hoá evidence để LLM điều phối nhanh, không bypass primitives.

Hệ thống v71 đã đạt **5/6 nguyên tắc**, cần fix **1 điểm nhỏ** (Rule #1 description) và siết **CI enforcement**.
