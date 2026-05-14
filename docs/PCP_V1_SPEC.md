# BackendOS Peripheral Connector Protocol v1 (PCP v1) Specification

**Version:** 1.0.0  
**Date:** 2025-01-XX  
**Status:** Normative Specification

---

## 0) Mục tiêu & Phạm vi

### Mục tiêu

1. **LLM là caller**: GPT Action gọi API theo OpenAPI, gửi request body (job_id, verb_id, parameters…).
2. **Connector không tự chạy**: không daemon, không hotplug auto-trigger, không polling nội bộ. Chỉ chạy khi bị gọi.
3. **Connector "thin"**: không nhúng "não" quyết định; chỉ mapping verb → plan steps + chuẩn hoá output/evidence.
4. **Execution thống nhất qua kernel primitives**: connector chỉ tạo `PlanStep[]` và gọi `execute_plan()`.
5. **Response chuẩn hoá**: mọi verb trả cấu trúc thống nhất để LLM quyết định bước tiếp.

### Không làm (Non-goals)

* Không tự động "cắm thiết bị vào là tự làm".
* Không bắt buộc phải viết SDK vendor; ưu tiên wrapper CLI/tool qua primitives.
* Không biến manifest thành security boundary (security nằm ở token scopes/policy/approval).

---

## 1) Định nghĩa Thuật ngữ

* **Device**: một thực thể được nhận diện (router, printer, esp32, android phone…).
* **Connector**: plugin cung cấp discovery + verbs cho một class device.
* **Manifest**: file JSON/YAML mô tả capabilities (verbs), schemas, risk/approval, evidence contract, discovery.
* **Verb**: hành động chuẩn hoá (`ssh.exec`, `serial.flash_firmware`, `printer.queue.clear`…).
* **Kernel primitives**: các endpoint/hành động cơ bản: run_command, fs_read/write, term_start/send/read, ui_*, screenshot, plan_execute.
* **PlanStep**: một bước primitive trong một plan.
* **Evidence**: dữ liệu có cấu trúc để verify "đã làm đúng".

---

## 2) Luồng Vận Hành Chuẩn (LLM Orchestrated)

LLM luôn đi theo pipeline chuẩn (nhưng được phép fallback core):

1. `POST /v1/devices/scan`
2. `GET /v1/devices/list` (hoặc scan response đã có)
3. `GET /v1/devices/{device_id}/capabilities`
4. `POST /v1/devices/{device_id}/exec` với body:
   * `job_id`
   * `verb_id`
   * `parameters`
   * `approval_token` (nếu cần)
5. Nhận response chuẩn hoá → LLM quyết định `next_step`:
   * `continue` / `retry` / `ask_user` / `approve_required` / `done`
6. Nếu verb thiếu hoặc connector không cover → fallback core:
   * `POST /v1/commands/run`, `POST /v1/plan/execute`, `term/*`, `fs/*`, `ui/*`

---

## 3) Connector Manifest Schema (Normative)

Xem `schemas/connector-manifest.v1.json` cho schema đầy đủ.

**Key fields:**
- `schema_version`: `"pcp.connector_manifest.v1"` (optional, backward compatible với hiện tại)
- `connector_id`: Unique identifier (e.g., `ssh.generic`)
- `display_name`: Human-readable name
- `discovery`: Discovery methods
- `capabilities`: Array of verb definitions
- `implementation`: Entrypoint specification
- `security`: Security constraints

---

## 4) Connector EntryPoint Interface (Python) (Normative)

### 4.1. Signature

```python
def action(ctx: dict, req: dict) -> dict:
    """
    Connector entrypoint - thin connector that builds plan steps
    
    Args:
        ctx: Context dictionary with:
            - job_id: str
            - workspace_path: str
            - device_id: str (optional)
            - now_iso: str (optional)
            - logger: logging.Logger (optional)
            - policy_hint: dict (optional)
        
        req: Request dictionary with:
            - verb_id: str
            - parameters: dict
            - approval_token: str (optional)
    
    Returns:
        dict with:
            - status: "OK" | "FAILED" | "NEED_APPROVAL"
            - summary: str
            - plan: List[PlanStep dict]
            - output: dict (can be empty, filled by runtime mapping)
            - artifacts: List[dict] (can be empty or declare expected artifacts)
            - evidence: dict (can be empty, filled by runtime mapping)
            - suggested_next: "continue" | "retry" | "ask_user" | "approve_required" | "done"
    """
```

### 4.2. PlanStep Types

- `run_command`: `{"type": "run_command", "command": "string", "cwd": "string?", "timeout_seconds": 60}`
- `fs_write`: `{"type": "fs_write", "path": "string", "content": "string|base64", "mode": "text|binary"}`
- `fs_read`: `{"type": "fs_read", "path": "string"}`
- `fs_list`: `{"type": "fs_list", "path": "string"}`
- `term_start`: `{"type": "term_start", "command": "string", "cwd": "string?", "force_pty": true}`
- `term_send`: `{"type": "term_send", "session_id_ref": "term0", "data": "string"}`
- `term_read`: `{"type": "term_read", "session_id_ref": "term0", "timeout_seconds": 5}`
- `term_stop`: `{"type": "term_stop", "session_id_ref": "term0"}`
- `ui_snapshot`: `{"type": "ui_snapshot"}`
- `ui_click_text`: `{"type": "ui_click_text", "text": "string"}`
- `ui_type`: `{"type": "ui_type", "text": "string"}`

---

## 5) Evidence Contract v1 (Normative)

Xem `schemas/evidence-contract.v1.json` cho schema đầy đủ.

**Key rules:**
- Evidence MUST là JSON structured
- Checks MUST dùng JSON-based checks (NO eval)
- Contract SHOULD mô tả: required artifacts, required outputs, constraints

---

## 6) Approval/Risk Rules (Normative)

* Nếu capability `risk_level=high` hoặc `requires_approval=true`:
  * Lần gọi exec đầu tiên (không có approval_token) MUST trả `NEED_APPROVAL`
  * `summary` MUST nêu yêu cầu approval
  * `suggested_next="approve_required"`
* Khi có `approval_token` hợp lệ → execute plan bình thường.

---

## 7) Token Scopes (Recommended)

* **LLM token**: chỉ được gọi `devices/*`, `verbs/*`, `plan/execute` (tuỳ), hạn chế `commands/run`.
* **Admin token**: full primitives.

---

## 8) Conformance Tests (MUST)

Mỗi connector MUST có test tối thiểu:

1. **Manifest loads** - validate schema_version, connector_id, capabilities list non-empty
2. **Discovery works** - `devices/scan` trả về >= 1 device
3. **Capabilities** - `capabilities` của device chứa ít nhất 1 verb
4. **Exec success** - gọi 1 verb low-risk → status OK → output schema match → evidence pass
5. **Approval flow** - gọi 1 verb high-risk → NEED_APPROVAL → approve → gọi lại → OK
6. **Evidence negative** - cố tình tạo tình huống fail check → evidence fail → status FAILED

---

## 9) Base Runtime Mapping

Runtime tự động map plan execution results → output/evidence:

1. `run_command` → `evidence.exit_code`, `output.stdout`, `output.stderr`, parse HTTP status markers
2. `fs_write/fs_read` → `output.fs[path]`
3. `term_*` → `output.terminal.sessions[...]`
4. Artifacts → union của connector-declared + plan step artifacts + workspace/artifacts glob

Xem `connector_runtime/mapping.py` cho implementation.
