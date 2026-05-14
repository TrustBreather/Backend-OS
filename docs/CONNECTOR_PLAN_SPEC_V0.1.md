# Connector Plan Spec v0.1 (Kernel Plan Primitives Only)

**Version:** v0.1  
**Date:** 2025-01-09  
**Status:** Canonical Specification

---

## 0) Mục tiêu

* Connector plane **không tự chạy side-effect**.
* Connector **chỉ trả về `plan[]`** gồm các step thuộc **4 primitive**:
  1. `run_command`
  2. `fs_write`
  3. `fs_read`
  4. `fs_list`
* Kernel thực thi `plan` qua `/v1/plan/execute`, áp policy/approval/jail/network gate.

---

## 1) Plan Envelope (request/response)

### 1.1 Connector Exec Request (device/verb)

```json
{
  "job_id": "job_xxx",
  "device_id": "device:123",
  "verb_id": "xxx.yyy",
  "parameters": { "k": "v" },
  "approval_token": null
}
```

### 1.2 Connector Exec Response (canonical)

```json
{
  "status": "OK|FAILED|NEED_APPROVAL",
  "summary": "string",
  "plan_format": "pcp.plan.v0.1",
  "plan": [ /* steps */ ],
  "output": { /* structured */ },
  "artifacts": [ /* optional */ ],
  "evidence": { /* optional */ },
  "suggested_next": "continue|ask_user|retry|approve_required"
}
```

**Rules:**

* `status=NEED_APPROVAL` → `plan` phải rỗng (hoặc không có), và `summary` phải chỉ ra yêu cầu approval.
* Nếu `status=OK` thì `plan` có thể rỗng (read-only verb) nhưng khuyến nghị có step để tạo evidence (vd `fs_read`/`run_command`).

---

## 2) PlanStep Schema (4 primitives)

### 2.1 Common fields

Mọi step đều có:

```json
{
  "id": "string (unique in plan)",
  "type": "run_command|fs_write|fs_read|fs_list"
}
```

> Note: `when` conditional logic sẽ được thêm trong v0.2. v0.1 chỉ support sequential execution.

---

### 2.2 `run_command`

```json
{
  "id": "step_1",
  "type": "run_command",
  "command": "string",
  "cwd": "workspace/",
  "timeout_seconds": 60,
  "shell": "powershell|cmd|bash|sh"
}
```

**Rules:**

* `command` là raw string (shell-specific). Runtime có thể wrap theo OS.
* `cwd` nếu có phải nằm trong workspace nếu bật workspace_jail.
* Timeout bắt buộc có default (60s).
* `shell` optional, runtime sẽ detect OS default nếu không chỉ định.

---

### 2.3 `fs_write`

```json
{
  "id": "step_2",
  "type": "fs_write",
  "path": "workspace/artifacts/out.txt",
  "content": "string|base64",
  "encoding": "utf-8",
  "overwrite": true
}
```

**Rules:**

* `path` phải nằm trong workspace khi jail bật.
* `overwrite=true` (default) sẽ ghi đè file nếu tồn tại.
* `encoding` default là "utf-8-sig" (Windows-friendly).

---

### 2.4 `fs_read`

```json
{
  "id": "step_3",
  "type": "fs_read",
  "path": "workspace/artifacts/out.txt",
  "max_bytes": 50000
}
```

**Rules:**

* `path` phải nằm trong workspace khi jail bật.
* `max_bytes` default 50000, để tránh đọc file quá lớn.

---

### 2.5 `fs_list`

```json
{
  "id": "step_4",
  "type": "fs_list",
  "path": "workspace/",
  "pattern": "*",
  "recursive": false,
  "directories_only": false,
  "max_entries": 2000
}
```

**Rules:**

* `path` phải nằm trong workspace khi jail bật.
* `pattern` hỗ trợ glob patterns (default: "*").
* `max_entries` default 2000, để tránh list quá nhiều files.

---

## 3) Parameter Substitution (templating) — v0.1

Connector được phép dùng template trong step fields:

### 3.1 Syntax hỗ trợ

* `${param}` (preferred)
* `{{param}}` (alternative)

### 3.2 Quy tắc thay thế

* Chỉ thay thế trong các field string: `command`, `cwd`, `path`, `content` (nếu là string), v.v.
* Nếu param không tồn tại → **FAILED** (fail-fast), không để rỗng âm thầm.

### 3.3 Ví dụ

```json
{
  "id": "cmd",
  "type": "run_command",
  "command": "ping -n 1 ${host}",
  "timeout_seconds": 10
}
```

---

## 4) Evidence Contract (PCP Evidence v0.1)

### 4.1 Evidence envelope (tối thiểu)

Sau khi kernel chạy plan, runtime chuẩn hoá:

```json
{
  "output": {
    "steps": [
      {
        "id": "cmd",
        "type": "run_command",
        "exit_code": 0,
        "stdout": "...",
        "stderr": "..."
      }
    ]
  },
  "evidence": {
    "exit_code": 0
  },
  "artifacts": [
    { "kind": "file", "path": "workspace/artifacts/out.txt" }
  ]
}
```

### 4.2 Evidence contract schema (manifest/capability)

```json
{
  "schema": "pcp.evidence_contract.v0.1",
  "requirements": [
    { 
      "id": "exit_code", 
      "kind": "output_field",
      "required": true,
      "severity": "error",
      "match": {
        "pointer": "/output/steps[0]/exit_code"
      }
    }
  ],
  "checks": [
    { 
      "id": "exit_zero", 
      "op": "equals", 
      "target": {
        "source": "output",
        "pointer": "/steps[0]/exit_code"
      },
      "expected": 0,
      "severity": "error" 
    }
  ]
}
```

### 4.3 Operations (v0.1)

* `exists` - Check field exists
* `equals` - Exact value match
* `regex` - Pattern match
* `gt` / `lt` - Numeric comparison
* `contains` - String contains
* `in_range` - Numeric range check

**Fail-fast**: check target missing → FAIL (trừ severity=warn).

---

## 5) "Plan-only Rule" (non-negotiable)

Connector implementation/entrypoint:

* ✅ **Được:** build plan, validate params, format output/evidence, parse logs.
* ❌ **Không được:** chạy subprocess, gọi network, write file ngoài workspace trực tiếp.

Nếu cần `term_*`/`ui_*`:

* **Không nằm trong plan v0.1**
* LLM gọi trực tiếp kernel endpoints `/v1/term/*` `/v1/ui/*` (ngoài plan) hoặc chờ v0.2.

---

## 6) Validation & Failure rules

### 6.1 Unknown step type

* Nếu `type` không thuộc 4 primitives → **FAILED** + error rõ ràng.
* **KHÔNG được skip step** - fail-fast toàn bộ plan.

### 6.2 Partial execution không được phép

* Nếu plan có 5 step mà compile được 4 step → **FAILED** (không "skip step").
* Tất cả steps phải valid trước khi execute.

### 6.3 Deterministic logging

Runtime phải log:

* step id
* primitive type
* started/ended timestamp
* exit_code
* artifact paths created

---

## 7) Versioning

* `plan_format: "pcp.plan.v0.1"` là bắt buộc trong connector response (hoặc default).
* v0.2 mới thêm:
  * `term_*`/`ui_*` trong plan (nếu kernel hỗ trợ)
  * `when` expression nâng cao
  * structured command (shell/env/working_dir)
  * parallel execution hints

---

## 8) Quick Reference (1 câu)

**Connector v0.1 = chỉ trả plan gồm 4 primitive (run_command/fs_write/fs_read/fs_list), mọi side-effect phải qua kernel plan/execute để policy/approval áp đồng nhất; unknown step type phải fail-fast, không skip.**

---

## 9) Examples

### Example 1: Simple command execution

```json
{
  "status": "OK",
  "summary": "Execute ping command",
  "plan_format": "pcp.plan.v0.1",
  "plan": [
    {
      "id": "ping",
      "type": "run_command",
      "command": "ping -n 1 ${host}",
      "timeout_seconds": 10
    }
  ],
  "output": {},
  "artifacts": [],
  "evidence": {},
  "suggested_next": "continue"
}
```

### Example 2: Write config file

```json
{
  "status": "OK",
  "summary": "Write configuration file",
  "plan_format": "pcp.plan.v0.1",
  "plan": [
    {
      "id": "write_config",
      "type": "fs_write",
      "path": "workspace/config.json",
      "content": "${config_json}",
      "encoding": "utf-8",
      "overwrite": true
    },
    {
      "id": "verify_config",
      "type": "fs_read",
      "path": "workspace/config.json",
      "max_bytes": 50000
    }
  ],
  "output": {},
  "artifacts": [],
  "evidence": {},
  "suggested_next": "continue"
}
```

### Example 3: NEED_APPROVAL (no plan)

```json
{
  "status": "NEED_APPROVAL",
  "summary": "Firmware update requires approval. Use approval_token to proceed.",
  "plan_format": "pcp.plan.v0.1",
  "plan": [],
  "output": {},
  "artifacts": [],
  "evidence": {},
  "suggested_next": "approve_required"
}
```

---

## 10) Implementation Checklist

Khi implement connector mới theo v0.1, đảm bảo:

- [ ] Entrypoint chỉ return `plan[]`, không tự execute
- [ ] Plan steps chỉ dùng 4 primitive types
- [ ] Unknown step type → raise ValueError (fail-fast)
- [ ] Parameter substitution dùng `${param}` syntax
- [ ] Evidence contract khai báo cho verbs có side-effect
- [ ] Response có đầy đủ: status, summary, plan, output, artifacts, evidence, suggested_next

---

**End of Spec v0.1**
