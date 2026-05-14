# ⚙️ BACKEND-OS KERNEL – TECHNICAL SPECIFICATION FOR AI AGENTS

## 1. Tổng quan hệ thống
- **Backend-OS Kernel** là một **remote brain + local agent** cho phép một LLM (GPT, Gemini, DeepSeek) điều khiển máy tính host thông qua các API REST (ChatGPT Actions).
- Kiến trúc chia làm **3 mặt phẳng**:
  1. **Kernel Plane** (`app.py`) – cung cấp API thô (command, fs, term, ui).
  2. **Device / Connector Plane** – quản lý thiết bị (printer, phone, USB, serial, BLE, ADB, …) qua **connector manifests**.
  3. **Swarm Plane** – điều phối nhiều tab AI (hub & workers) thông qua Chrome extension.

---

## 2. Authentication & Security

### 2.1 Token
- File `.env` chứa `GPT_AGENT_TOKEN` (random 64 ký tự, sinh ra khi server chạy lần đầu).
- Mọi request đến API (trừ `/health`, `/auth/local_token`) phải có header:
  ```
  Authorization: Bearer <token>
  ```

### 2.2 License & Anti‑debugging
- File `license.json` (Ed25519 signature) bắt buộc.
- `anti_debugging.py` kiểm tra debugger, blacklisted processes (x64dbg, wireshark, …). Nếu phát hiện → `os._exit(1)`.
- `auth_verifier.verify_session()` được gọi trong mọi endpoint quan trọng.

### 2.3 Workspace Jail (mặc định tắt)
- Nếu `policy.workspace_jail = true` → tất cả paths (cwd, fs_read, fs_write, …) **phải nằm trong** `workspace_path` của job.
- Nếu vi phạm → HTTP 400 với `error_code: "INVALID_PATH"`.

---

## 3. Job Model

Mỗi lần tạo job (`POST /v1/jobs`):
```json
{
  "goal": "string",
  "workspace_root": "/path/to/base",
  "policy": {
    "workspace_jail": false,
    "allow_network": true,
    "require_approval_patterns": ["rm", "format", "..."]
  }
}
```
Kết quả trả về `job_id`, `workspace_path` (thư mục riêng: `<workspace_root>/<job_id>`).

**Policy rules:**
- `allow_network: false` → chặn curl, wget, ping, ssh, pip install, …
- `require_approval_patterns` → nếu command khớp, trả về `NEED_APPROVAL` kèm `approval_token`.

---

## 4. Core API Endpoints (Kernel Plane)

### 4.1 Command execution
```
POST /v1/commands/run
```
Request body (RunCommandRequest):
- `job_id`, `shell` (cmd / powershell / bash / zsh / python)
- `cwd` (relative → workspace, absolute → allow_external_cwd)
- `command`
- `timeout_sec` (≤300)
- `requires_admin`, `show_console`

Response:
- `status`: OK / FAILED / RETRYABLE_ERROR / NEED_APPROVAL
- `stdout_raw`, `stderr_raw` (truncated)
- `suggested_next`: `continue` / `retry` / `change_command` / `ask_user` / `approve_required` / `use_terminal`

**Đặc biệt:**
- Nếu `detected_interactive == true` → `suggested_next = "use_terminal"` (gợi ý dùng term/* endpoints).
- Retry logic: tự động retry với backoff nếu `max_retries > 0` và lỗi là `TIMEOUT`.

### 4.2 File system
- `POST /v1/fs/list` – liệt kê file, hỗ trợ `pattern`, `recursive`, `directories_only`. Nếu trunc → tạo public ticket.
- `POST /v1/fs/read` – đọc file, max_bytes ≤ 100MB, tự detect encoding (utf-8, utf-16, cp1258).
- `POST /v1/fs/write` – ghi file (atomic mặc định).
- `POST /v1/fs/apply_patch` – áp dụng unified diff.

### 4.3 Interactive Terminal
- `POST /v1/term/start` – tạo session (PTY hoặc pipe). Trả về `session_id`.
- `POST /v1/term/send` – gửi input (`input_data` hoặc `auto_reply`), hỗ trợ server‑side `expect_regex`.
- `POST /v1/term/read` – đọc output, trả về `stdout_offset`, `stderr_offset`, `is_complete`.
- `POST /v1/term/stop` – kill session.

Tất cả terminal session **tự động bị kill** sau 15 phút idle (hoặc `timeout_sec` trong request).

### 4.4 UI Automation (Windows)
- `POST /v1/ui/snapshot` – chụp màn hình + OCR + UI tree.
- `POST /v1/ui/find_text` – tìm text trong ảnh (case‑sensitive/insensitive).
- `POST /v1/ui/click_text` – tìm text bằng OCR rồi click.
- `POST /v1/ui/click` – click tọa độ hoặc `control_id`.
- `POST /v1/ui/type` / `ui/key` – gõ phím.

Yêu cầu cài đặt: `Pillow`, `pytesseract`, `pyautogui`, `pywinauto`.

### 4.5 Plan Execution (composite)
```
POST /v1/plan/execute
```
`plan` là mảng các step với `type`: `run_command`, `fs_write`, `fs_read`, `fs_list`.  
Chạy tuần tự, nếu `fail_fast = true` thì dừng ngay khi lỗi.

Kết quả trả về `PlanExecuteResponse` gồm:
- `status` (DONE / FAILED / RETRYABLE_ERROR / NEED_APPROVAL)
- `steps` (mỗi step có `status`, `error_code`, `suggested_next`)
- `changed` (files_created, modified, deleted)

---

## 5. Approval Flow

- Khi command chạm pattern nguy hiểm → server trả `status = "NEED_APPROVAL"` và `approval_token`.
- Client gọi `POST /v1/approve` với `job_id`, `approval_token`, `approved = true/false`.
- Sau khi approve, gửi lại command cũ với `approval_token` (hoặc dùng cùng token trong step plan).

**Cache approval:** token tồn tại 1 giờ (strict mode) hoặc vô thời hạn (full power).

---

## 6. Swarm Plane (multi‑agent orchestration)

### 6.1 Các khái niệm
- **Hub** – GPT có Action set (dispatch endpoint) – điều phối công việc.
- **Worker** – GPT có Action set (worker endpoint) – nhận task và trả kết quả.
- **Provisioning** – server tự động mở tab AI mới thông qua Chrome extension (SSE).

### 6.2 Luồng chính
1. **Provision worker:**
   ```
   POST /v1/swarm/tabs/provision
   { "role": "agent-xyz", "enable_stream_sync": true, ... }
   ```
   → server gửi sự kiện PROVISION qua SSE → extension mở tab, register worker.

2. **Dispatch mission:**
   ```
   POST /v1/swarm/dispatch
   ```
   Với `assignments` map (tab_id → instruction).  
   Hỗ trợ `depends_on`, `template` (có placeholder `{{TAB_<id>}}`), `inject_policy` (append/replace).

3. **Worker poll task:**
   ```
   GET /v1/swarm/pending_tasks?tab_id=xxx
   ```
   Trả về `prompt`, `mission_id`, `task_id`.

4. **Worker gửi kết quả:**
   ```
   POST /v1/swarm/harvest (hoặc /external/harvest)
   ```
   → engine tự động unblock các task phụ thuộc, và gửi kết quả về Hub khi hoàn thành tất cả.

5. **Stream sync (real‑time):**
   Worker gửi `POST /v1/swarm/streams/append` với `kind="snapshot"/"delta"/"done"` → backend ghi vào file `.ndjson`.  
   Client (OpenClaw) đọc stream qua `GET /v1/swarm/streams/{stream_id}`.

### 6.3 Flow control
- `mode = "overwrite"` (mặc định) – thay thế mission hiện tại.
- `mode = "strict"` – từ chối nếu busy.
- `mode = "queue"` – xếp hàng đợi (tối đa `max_queue`).

---

## 7. Device & Connector Plane

### 7.1 Manifest (PCP v1)
- Định dạng YAML, nằm trong thư mục `connectors/`.
- Phải có `id`, `targets[]`, `discovery.methods[]`, `capabilities[]`.
- Mỗi capability có `verb_id` (namespace.verb), `implementation.plan_steps` (chỉ hỗ trợ: `cmd_run`, `fs_write`, `fs_read`, `fs_list`, `connector_action`).
- **Thin‑connector policy:** connector chỉ trả về `plan` – kernel thực thi.

### 7.2 Discovery & Execution
- Kernel gọi `discover` (nếu có) hoặc dùng `discovery.methods` (usb, serial, mdns, bluetooth, adb, cli, inventory, upnp).
- Kết quả scan trả về danh sách device (mỗi device có `device_id`, `device_class`, `transport`).
- Gọi verb:
  ```
  POST /v1/devices/{device_id}/exec
  { "job_id": "...", "verb_id": "printer.diagnose", "params": {...} }
  ```
- Nếu capability yêu cầu `approval_required = true` → trả về `status = "NEED_APPROVAL"` kèm `approval_token`.

### 7.3 Evidence Contract (PCP v1)
Mỗi verb có thể khai báo `evidence_contract`:
```json
{
  "schema": "pcp.evidence_contract.v1",
  "requirements": [{"id": "spooler_log", "kind": "artifact"}],
  "checks": [{"op": "equals", "left": {"ref": {"source": "output", "pointer": "/queue_length"}}, "right": {"value": 0}}]
}
```
**Cấm eval()** – chỉ dùng JSON pointers và các toán tử chuẩn (equals, regex, exists, gt, lt, …).

---

## 8. OpenAI Bridge (OpenClaw compatibility)

File `openai_bridge.py` (và `server.js` cũ) biến Backend‑OS thành một **OpenAI‑compatible endpoint**:
- `/v1/models` – liệt kê các worker (dạng `backend-os-tab-<tab_id>`)
- `/v1/chat/completions` – nhận `messages`, `stream`, `tools`.  
  Nội dung sẽ được chuyển thành `SWARM` job.

**Điểm quan trọng:**
- Tự động đánh số dòng (line numbering) để GPT dễ debug.
- Có cơ chế **JSON repair** (sửa các nested quote bị lỗi).
- **Prompt shield** – loại bỏ các instruction bị echo lại từ hệ thống.

---

## 9. Logging & Observability

- File `.ndjson` cho mỗi job (theo dõi từng event: command_start/end, fs_write, approval, …).
- `JOB_CONTEXT.md` được tạo trong workspace, chứa tóm tắt các bước đã chạy (hữu ích cho GPT context).
- Log file `backendos.log` và `security.log` (xoay vòng).

---

## 10. Failure Modes & Strict Rules (Fail‑closed)

- **Mọi manifest không hợp lệ (schema sai, step kind không được hỗ trợ) đều bị reject** – không fallback.
- **Connector không được phép chạy term_* / ui_* trong plan** – nếu phát hiện, validator từ chối ngay.
- **Nếu connector yêu cầu `requires_network = false` mà step có chứa network operation → lỗi ngay**.
- **Mọi template placeholder `${...}` không được resolve → lỗi trước khi thực thi**.
- **Nếu không tìm thấy connector entrypoint hoặc path nằm ngoài thư mục connectors → báo lỗi rõ ràng**.

---

## 11. Hướng dẫn AI mở rộng

Nếu bạn muốn AI **thêm một connector mới**:
1. Tạo file YAML trong `connectors/` theo schema PCP v1.
2. Viết entrypoint `.py` export hàm `discover(config)` và `action(ctx, req)`.
3. Đảm bảo `action` chỉ trả về `plan` (không thực thi trực tiếp).
4. Test với conformance runner: `python -m conformance.runner --suite <connector_id>`.

Nếu muốn **thêm một kernel endpoint**:
- Mọi endpoint mới phải có `dependencies=[Depends(auth_dep)]`.
- Phải trả về model có `status`, `summary`, `error_code`, `suggested_next`, `artifacts`, `changed`.
- Cập nhật openapi.yaml, chạy `tools/generate_kernel_snapshot.py`.

Nếu muốn **sửa lỗi logic trong swarm**:
- Tập trung vào `swarm_engine.py` (state machine, dependency resolution, queue).
- Luôn giữ `lock` khi truy cập `active_mission`, `pending_injections`.
- Đảm bảo khi task bị cancel (recover action=cancel) thì gửi `kind="done"` vào stream để giải phóng bridge.

---

## 12. Tóm tắt các hằng số quan trọng (dùng trong AI code)

| Hằng số | Giá trị | Ý nghĩa |
|---------|--------|----------|
| `MAX_EVENT_FIELD_LENGTH` | 4096 | Truncation trong event log |
| `TERM_SESSION_IDLE_SEC` | 900 | TTL terminal session |
| `MAX_ARTIFACT_FILES` | 300 | Số artifact tối đa mỗi job |
| `JOB_CONTEXT_PREVIEW_CHARS` | 2000 | Dung lượng preview stdout/stderr trong JOB_CONTEXT.md |
| `MAX_STREAM_SIZE_MB` | 50 | Giới hạn file stream (khi vượt quá → rotate) |
| `APPROVAL_TTL_SEC` (strict mode) | 3600 | Thời gian sống của approval token |
| `MAX_TERM_BUFFER_BYTES` | 2MB | Buffer cho terminal session |

---

Bạn có thể đưa toàn bộ spec này cho AI, hoặc chọn một phần (ví dụ: “chỉ phần Swarm” hoặc “chỉ phần Connector”). AI sẽ hiểu đúng kiến trúc và không vi phạm các quy tắc fail‑closed.
