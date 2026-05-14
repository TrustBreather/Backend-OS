# Backend-OS Protocol (BOP) Specification

**Version:** Kernel API v0.2.x  
**Date:** 2025-01-02  
**Status:** Draft - Based on current implementation analysis

---

## 0. Tên chuẩn & Mục tiêu

**Tên chuẩn:** `Backend-OS Protocol (BOP)`  
**Phiên bản lõi:** `Kernel API v0.2.x` (theo dump 34)  
**Mục tiêu thiết kế:**

1. **LLM-agnostic**: "não" có thể là GPT hay bất kỳ model nào; máy chỉ cần chạy "kernel" nhẹ
2. **Primitives-first**: tất cả năng lực quy về primitives (fs/command/term/ui/events/artifacts)
3. **Evidence-driven**: chỉ kết luận "xong" khi có verify bằng fs_read/fs_list/exit_code/snapshot
4. **Extensible**: connectors ngoại vi chỉ là lớp plugin dùng primitives, không làm bẩn lõi

---

## 1. Kiến trúc (chuẩn hoá theo lớp)

### 1.1. Lớp A — "Brain" (Controller)

* Có thể là ChatGPT Actions/Tools, extension, CLI client, hoặc server khác
* Nói chuyện với `Kernel API` qua HTTPS
* Logic bắt buộc: **DISCOVER → ACT → VERIFY** loop

### 1.2. Lớp B — "Kernel" (Local Agent Service)

Chạy trên máy người dùng, cung cấp:

* Job/workspace isolation ✅
* fs primitives ✅
* command primitives ✅
* interactive terminal primitives ✅
* UI perception & UI automation ✅
* artifacts & events stream ✅
* policy (jail/network/gating) + approval ✅

**Status:** ✅ Đã implement đầy đủ trong codebase hiện tại

### 1.3. Lớp C — "Connectors" (Ngoại vi)

* Printer/Phone/TV/ECU/chip… = plugin/driver
* Connector KHÔNG có quyền "tuỳ tiện"; nó phải:
  * Discover device → Diagnose → Propose plan → Execute via kernel → Verify
* Chuẩn hoá bằng "Connector Manifest" + "Device Action Schema"

**Status:** ❌ Chưa có - Cần implement

### 1.4. Lớp D — "Recovery/Safe-Mode Agent" (tuỳ chọn)

* Một biến thể của Kernel chạy dạng **Windows Service** để sống qua reboot
* Có thể đăng ký chạy trong **Safe Mode (Network)**
* Mục tiêu: self-heal khi OS "hấp hối"

**Status:** ❌ Chưa có - Cần implement

---

## 2. Bảo mật & Ranh giới tin cậy (MUST)

### 2.1. Auth

* Kernel API dùng `Authorization: Bearer <token>`
* Token lấy từ env `GPT_AGENT_TOKEN` (default dev) và phải so khớp tuyệt đối

**MUST:**
* Production bắt buộc token entropy cao
* Không log full token (dump đã preview 20 chars)

**Status:** ✅ Implemented

### 2.2. Policy theo Job

`Policy` hiện có 3 trục:

* `workspace_jail` (default false)
* `allow_network` (default true)
* `require_approval_patterns` (default [])

**MUST:**
* Kernel phải enforce jail (anti path escape). Dump đã có `ensure_workspace_jail()` resolve+relative_to ✅
* Nếu `allow_network=false`, kernel phải chặn command có pattern mạng (curl/wget/Invoke-WebRequest/ssh/ftp…) ✅
* Nếu `require_approval_patterns` match, kernel trả `NEED_APPROVAL` thay vì chạy ✅

**Status:** ✅ Implemented

---

## 3. Trạng thái, Error Model, và "suggested_next" (MUST chuẩn)

### 3.1. Status enum (chuẩn lõi)

```python
Status = "OK" | "DONE" | "FAILED" | "RETRYABLE_ERROR" | "NEED_APPROVAL" | "NEED_INPUT"
```

**Status:** ✅ Implemented trong `app.py` line 107

### 3.2. suggested_next (để brain điều phối)

```python
suggested_next = "continue" | "retry" | "change_command" | "ask_user" | "approve_required" | "use_terminal"
```

**Status:** ✅ Implemented trong `openapi.yaml` và `app.py`

### 3.3. detected_interactive (anti "kẹt wizard")

* command runner phải set `detected_interactive` dựa trên keyword + output patterns (y/n, press any key, password…)
* Khi interactive, brain SHOULD chuyển qua `/v1/term/*`

**Status:** ✅ Implemented trong `app.py` (detected_interactive field)

---

## 4. Job Model & Filesystem Layout (chuẩn hoá để "ai cũng host được")

### 4.1. Create Job

**Endpoint:** `POST /v1/jobs`

**Request:**
```json
{
  "goal": "string",
  "workspace_root": "string",
  "policy": {
    "workspace_jail": false,
    "allow_network": true,
    "require_approval_patterns": []
  }
}
```

**Response:**
```json
{
  "job_id": "string",
  "status": "OK|DONE|...",
  "workspace_path": "string"
}
```

**Status:** ✅ Implemented

### 4.2. Job Status & Polling

* `GET /v1/jobs/{job_id}`: metadata/status
* `GET /v1/jobs/{job_id}/latest`: phục vụ polling

**Status:** ✅ Implemented

### 4.3. Job Deletion

* `DELETE /v1/jobs/{job_id}`: xoá job + artifacts/logs

**Status:** ✅ Implemented

---

## 5. Event Stream (NDJSON) — "xương sống quan sát được" (MUST)

**Endpoint:** `GET /v1/jobs/{job_id}/events?offset=&max_bytes=&max_events=`

**Yêu cầu chuẩn:**
* Events lưu `events.ndjson`, đọc theo byte offset ổn định
* Chỉ trả **dòng JSON hoàn chỉnh**; nếu cắt trúng dòng thì `truncated=true` để client tăng `max_bytes`

**Response shape:**
```json
{
  "job_id": "string",
  "status": "string",
  "events": [ { "type": "string", "...": "any" } ],
  "next_offset": 12345,
  "truncated": false,
  "summary": "string"
}
```

**Status:** ✅ Implemented (events.ndjson với offset-based reading)

---

## 6. Artifacts (log/screenshot/outputs) — "bằng chứng & debug" (MUST)

### 6.1. Artifact References trong Response

Mọi API có thể trả `artifacts: [ {id, kind, mime?} ]`

**Status:** ✅ Implemented

### 6.2. Artifact Meta & Download

* `GET /v1/artifacts/{job_id}/{artifact_id}/meta`
* `GET /v1/artifacts/{job_id}/{artifact_id}/download`

**Status:** ✅ Implemented

---

## 7. FS Primitives (MUST đủ để "sửa mọi thứ")

**Endpoints:**
* `POST /v1/fs/read` (truncated)
* `POST /v1/fs/write` (atomic write support)
* `POST /v1/fs/apply_patch` (unified diff)
* `POST /v1/fs/list`

**Quy tắc bắt buộc (Controller side):**
* Sau `fs_write/patch` phải verify bằng `fs_read` hoặc command validate

**Status:** ✅ Implemented

---

## 8. Command Primitives (MUST)

**Endpoint:** `POST /v1/commands/run`

**Request:**
```json
{
  "job_id": "string",
  "shell": "powershell",
  "cwd": "string",
  "command": "string",
  "timeout_sec": 60,
  "capture": { "stdout_max_chars": 8000, "stderr_max_chars": 8000 },
  "max_retries": 0,
  "retry_backoff_ms": 500,
  "approval_token": null
}
```

**Response:**
* `exit_code`, `stdout_raw`, `stderr_raw`, `error_code`, `attempt/max_attempts`, `retry_after_ms`, `suggested_next`, `detected_interactive`

**Status:** ✅ Implemented

---

## 9. Interactive Terminal Primitives (MUST cho wizard/password prompt)

**Endpoints:**
* `POST /v1/term/start`
* `POST /v1/term/send`
* `POST /v1/term/read`
* `POST /v1/term/stop`

**Controller contract:**
* Khi command có khả năng hỏi input: dùng term/start rồi loop term/read 300–800ms và term/send trả lời
* Server SHOULD hỗ trợ `expect_regex + auto_reply` để chống prompt split

**Status:** ✅ Implemented (PTY/ConPTY support)

---

## 10. UI Perception & UI Automation (MUST để "sửa lỗi app/driver bằng GUI")

**Endpoints:**
* `POST /v1/ui/snapshot` (OCR + UI tree optional)
* `POST /v1/ui/find_text`
* `POST /v1/ui/click` (coords/control)
* `POST /v1/ui/click_text` (snapshot+OCR+click best match)
* `POST /v1/ui/wait_text` (polling)
* `POST /v1/ui/type`
* `POST /v1/ui/key`

**Controller contract:**
* UI loop: snapshot → quyết định → click_text/click/type/key → snapshot verify
* Nếu gặp UAC/secure desktop: báo user can thiệp thủ công bước đó rồi tiếp tục

**Status:** ✅ Implemented

---

## 11. Approval Gating (MUST để chuẩn hoá "quyền lực có kiểm soát")

### 11.1. Khi nào NEED_APPROVAL?

* `detect_risky(command, patterns)` match → kernel trả `NEED_APPROVAL` + gợi ý gọi `/v1/approve` và kèm token

### 11.2. Approve Endpoint

**Endpoint:** `POST /v1/approve`

**Semantics:**
* Token kỳ vọng dạng: `appr_{jobIdPrefix}_{digestPrefix}`
* Nếu `approved=true`, kernel lưu approval theo digest vào file và phát event `approval_granted`
* Nếu `approved=false`, phát `approval_denied`

**Status:** ✅ Implemented

---

## 12. "Controller Protocol" — Đặc tả hành vi của AI client (MUST)

Đây là phần cực quan trọng để "chuẩn hoá toàn cầu": ai viết brain cũng phải tuân theo để backend không thành "random remote shell".

### 12.1. Vòng đời chuẩn

1. **STATE**: chưa có job_id → create job
2. **DISCOVER**: fs_list, fs_read trước khi sửa
3. **ACT**: chọn primitive đúng (fs_write/patch, commands/run, plan/execute, term/ui)
4. **VERIFY**: bắt buộc verify

**Status:** ✅ Documented trong `GPT_INSTRUCTIONS.txt`

### 12.2. Error Handling chuẩn

* TIMEOUT/RETRYABLE: tăng timeout/chia nhỏ bước
* FILE_LOCKED: tạo `.bak` / `.new` hoặc yêu cầu user đóng app
* NEED_APPROVAL: gọi approve rồi rerun

**Status:** ✅ Documented trong `GPT_INSTRUCTIONS.txt`

---

## 13. Plan Execution (batch) (MUST cho "1 lệnh → tự chạy tới xong")

**Endpoint:** `POST /v1/plan/execute`

**Chuẩn đề xuất:**
* `PlanStep` SHOULD có:
  * `kind`: `fs_write|fs_patch|cmd_run|term_script|ui_script`
  * `idempotency_key`
  * `depends_on`
  * `on_fail`: `stop|continue|rollback`
* `PlanExecuteResponse` MUST trả:
  * `steps[]` với `status/summary/artifacts/changed`
  * `overall_status`

**Status:** ✅ Implemented (có plan/execute với multi-step)

---

## 14. Roadmap: Safe Mode vs Ngoại vi

### 14.1. Thứ tự nên làm để "chuẩn hoá toàn cầu"

**(1) Recovery/Safe-Mode kernel trước**, vì:
* Nó làm backend thành "hệ điều hành thứ 2": máy tự cứu mình khi OS lỗi/boot loop/driver hỏng
* Nó tạo niềm tin & nhu cầu phổ quát: ai cũng cần "tự chữa máy"

**(2) Connector framework sau**, vì:
* Ngoại vi "gần như tất cả" là mục tiêu lớn nhưng phân mảnh theo vendor/protocol
* Nếu lõi chưa "bất tử", connector càng nhiều càng dễ thành nợ kỹ thuật

### 14.2. Nhưng "ngoại vi" vẫn phải thiết kế ngay từ bây giờ

Không phải implement hết, mà là **đóng khung chuẩn plugin** để sau này ai cũng viết connector được

---

## 15. SPEC mở rộng: Peripheral Connector Protocol (PCP)

> Phần này là đặc tả mới (chưa có endpoint trong dump 34), nhưng bám sát primitives hiện có để implement rất thẳng.

### 15.1. Khái niệm

* **Device** = một thực thể có:
  * `transport`: usb | bluetooth | network | serial | adb | hid | proprietary
  * `identity`: vendor/product/serial/mac/uuid
  * `capabilities`: actions có thể làm

### 15.2. Connector Manifest (YAML)

```yaml
id: printer.ipp
version: 1.0.0
transports: [network]
discover:
  method: mdns
  service: _ipp._tcp
diagnose:
  - action: get_printer_attributes
  - action: read_error_state
fix_playbooks:
  - id: clear_stuck_queue
    steps:
      - cmd_run: "powershell ..."
      - ui_script: { ... }
verify:
  - action: print_test_page
security:
  requires_approval: true
```

### 15.3. Device Action Schema (JSON)

Mọi action phải map về primitives:
* Nếu action cần tool: `commands/run`
* Nếu action cần tương tác: `term/*`
* Nếu action cần GUI: `ui/*`
* Nếu action cần file: `fs/*`

### 15.4. Endpoint gợi ý (để chuẩn hoá)

* `POST /v1/devices/scan` → trả danh sách device
* `GET /v1/devices/{device_id}` → info/capabilities
* `POST /v1/devices/{device_id}/diagnose` → trả report + artifacts
* `POST /v1/devices/{device_id}/fix` → chạy playbook (internally uses /v1/plan/execute)
* `GET /v1/devices/{device_id}/events` → stream tiến trình

**Status:** ❌ Chưa implement - Cần thêm vào roadmap

---

## 16. SPEC mở rộng: Windows Service + Safe Mode (Recovery Kernel)

### 16.1. Mục tiêu

* Kernel chạy nền, tự start, tự mở tunnel (ngrok/khác), để "não" kết nối vào xử lý
* Chế độ Safe Mode (Network) để cứu khi GUI/driver lỗi

### 16.2. Tách 2 binary/role

* `kernel.exe` (core API)
* `watchdog.exe` (service supervisor)
  * đảm bảo kernel sống
  * rotate token
  * quản lý tunnel
  * lưu "last known good" config

### 16.3. Recovery Modes

* **Normal Mode**: full features (UI, term, command, fs)
* **Safe Mode + Network**: ưu tiên command/fs/term; UI có thể hạn chế
* **Offline**: cho phép chạy fix script cục bộ, lưu events để sync sau

### 16.4. MUST security cho service

* Không bind public trực tiếp; chỉ bind localhost + reverse tunnel
* Rate limit + IP allowlist (nếu tunnel hỗ trợ)
* Token rotation + revoke

**Status:** ❌ Chưa implement - Cần thêm vào roadmap

---

## 17. "Chuẩn hoá toàn cầu" — 6 nguyên tắc để ai cũng dùng được

1. **Spec-first**: Kernel API + Controller Protocol + Connector Protocol tách riêng
2. **Stable primitives**: fs/command/term/ui/events/artifacts là bất biến; tất cả thứ khác là plugin
3. **Policy per job**: mọi quyền lực phải đi qua policy+jail+approval
4. **Observability bắt buộc**: NDJSON events + artifact logs/screenshot
5. **Evidence-driven outputs**: client phải verify
6. **Conformance tests**: mỗi connector phải có test suite: discover/diagnose/fix/verify

---

## 18. Kết luận "đi đúng hướng chưa?" (trung thực, bám dump 34)

**✅ Đúng hướng.** Vì dump 34 đã có gần đủ "kernel primitives" + policy/approval + events/artifacts + UI/term, đúng kiểu nền tảng để chuẩn hoá thành backend OS:

* Job + policy model rõ ràng (workspace_jail/allow_network/approval_patterns) ✅
* Approval flow đã có token hoá theo digest, có event audit ✅
* NDJSON events tail theo offset để polling ổn định ✅
* Interactive + GUI perception đã được đóng gói endpoint-level ✅

**Điểm còn thiếu để thành "chuẩn toàn cầu":**

1. ❌ Chuẩn hoá Connector framework (mục 15) để ngoại vi không thành "ad-hoc scripts"
2. ❌ Recovery/Safe-mode service (mục 16) để backend thật sự "bất tử"
3. ❌ Conformance tests & versioning rules (semver + deprecation policy)

---

## 19. Next Steps

1. **Review và approve** spec này
2. **Implement Phase 1**: Windows Service + Safe Mode
3. **Design Phase 2**: Connector Framework + Device Protocol
4. **Create conformance tests** cho kernel API
5. **Document Controller Protocol** chi tiết hơn

---

## 20. SPEC Mở Rộng: Model Context Protocol (MCP) SSE Transport Server

Nhằm tương thích hoàn toàn với hệ sinh thái AI Agents toàn cầu (Claude Desktop, Cursor, v.v.), Backend-OS tích hợp giao thức chuẩn **Model Context Protocol (MCP)** qua transport **Server-Sent Events (SSE)**.

### 20.1. Kiến Trúc Transport

* **SSE Stream Connection**: Hỗ trợ kết nối một chiều đẩy events từ server đến client qua `GET /mcp/sse`.
* **JSON-RPC Ingestion**: Hỗ trợ gửi tin nhắn điều khiển theo tiêu chuẩn JSON-RPC 2.0 qua `POST /mcp/messages?session_id=<session_id>`.

### 20.2. Bảo Mật & Ranh Giới

* **Middleware Gating**: Toàn bộ các endpoints thuộc nhóm `/mcp/*` được kiểm soát chặt chẽ bởi middleware `auth_dep` hiện hữu, xác thực tuyệt đối qua `GPT_AGENT_TOKEN`.
* **Smart Default Session**: Các agent khi tương tác mà không truyền định danh `job_id` sẽ tự động được gán vào phiên làm việc liên tục mang tên `mcp_default_session`. Điều này đảm bảo mọi hành vi đọc/ghi/thực thi đều được ghi nhận (audit-trail) và tuân thủ tuyệt đối các phân vùng bảo mật (workspace jail).

### 20.3. Danh Sách Tools Chuẩn Hoá (MCP Tools)

Kernel tự động phơi bày (expose) toàn bộ 10 primitives cốt lõi thành các định nghĩa MCP tools có đầy đủ Pydantic schema:
1. `command_execution`: Chạy lệnh shell an toàn, kiểm soát rủi ro.
2. `fs_list`: Duyệt thư mục và metadata an toàn.
3. `fs_read`: Đọc nội dung file với giới hạn max bytes.
4. `fs_write`: Ghi/chuyển đổi file tự động tạo thư mục cha.
5. `term_start` / `term_send` / `term_read`: Tương tác với terminal liên tục (PTY) hỗ trợ REPL.
6. `ui_snapshot`: Chụp ảnh màn hình đính kèm toạ độ OCR blocks và cây Accessibility UI Controls.
7. `ui_click` / `ui_type`: Tự động hoá thao tác chuột và phím vật lý.

### 20.4. Triển Khai & Kiểm Thử

* **Cấu hình Port**: Server hỗ trợ ánh xạ trên các cổng 5 chữ số (ví dụ: `32100`, `43210`) và cấu hình đường hầm qua `ngrok`.
* **Kiểm Thử Tự Động**: Tích hợp kịch bản xác thực đầu cuối `verify_mcp_sse.py` chứng minh khả năng handshake, tools list và live sandboxed execution.

---

**Status:** ✅ Spec và MCP Server đã được tích hợp & kiểm chứng thành công.

