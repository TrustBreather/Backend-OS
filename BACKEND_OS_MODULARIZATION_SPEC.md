# 📐 Module hóa Backend-OS Kernel – Technical Specification

Dựa trên phân tích codebase `backend-os-kernel`, tôi đề xuất tái cấu trúc thành các module độc lập, rõ ràng, dễ bảo trì và mở rộng. Spec này dành cho AI (hoặc developer) thực hiện việc chia tách.

## 1. Nguyên tắc chính

- **Mỗi module có một trách nhiệm duy nhất** (single responsibility).
- **Tránh import vòng tròn** – dùng dependency injection hoặc interface.
- **Giữ nguyên API contract** (các endpoint không thay đổi).
- **Tất cả các hàm hiện tại trong app.py phải được chuyển vào module phù hợp**.
- **Không thay đổi logic nghiệp vụ**, chỉ tổ chức lại code.

---

## 2. Cấu trúc thư mục mới (đề xuất)

```
backend-os-kernel/
├── main.py                  # entry point, khởi tạo FastAPI app, middlewares, routers
├── api/
│   ├── __init__.py
│   ├── deps.py              # dependency injection (auth_dep, v.v.)
│   ├── routers/
│   │   ├── jobs.py
│   │   ├── commands.py
│   │   ├── filesystem.py
│   │   ├── terminal.py
│   │   ├── ui.py
│   │   ├── plan.py
│   │   ├── approve.py
│   │   ├── artifacts.py
│   │   ├── swarm.py
│   │   ├── devices.py
│   │   ├── verbs_playbooks.py
│   │   ├── system.py
│   │   ├── config.py
│   │   └── mcp.py
│   └── models.py            # tất cả Pydantic models (dùng chung)
├── core/
│   ├── __init__.py
│   ├── config.py            # biến môi trường, BASE_DIR, token, ...
│   ├── security.py          # auth_verifier, anti_debugging, license check
│   ├── exceptions.py        # custom exception + error mapping
│   ├── logging.py           # logger setup (file, rotation, security logger)
│   └── middleware.py        # SmartPayloadMiddleware, CORS, log requests
├── jobs/
│   ├── __init__.py
│   ├── manager.py           # tạo job, load meta, job_dir, events.ndjson
│   ├── context.py           # update_job_context (JOB_CONTEXT.md)
│   ├── approvals.py         # approval cache, file-based approvals
│   └── artifacts.py         # save_artifact, list_artifacts, prune
├── execution/
│   ├── __init__.py
│   ├── command_runner.py    # run_command logic (gọi subprocess, retry, approval gate)
│   ├── plan_executor.py     # execute_plan (chạy nhiều step)
│   └── shell_utils.py       # helpers: resolve_job_path, validate_path_security, detect_risky, map_error_code
├── terminal/
│   ├── __init__.py
│   ├── session_manager.py   # quản lý term sessions (start, send, read, stop, GC)
│   ├── pty_utils.py         # _spawn_winpty_if_available, _start_pipe_drainers
│   └── term_models.py       # các model liên quan (nếu tách khỏi models chung)
├── ui_automation/
│   ├── __init__.py
│   ├── screenshot.py        # chụp màn hình, OCR, UI tree
│   ├── ocr.py               # _ocr_image_blocks, _ocr_blocks_to_text
│   ├── uia.py               # _get_ui_tree_windows, _get_active_window_info
│   ├── input_sim.py         # _click_at, _type_text, _send_key, _focus_window_by_title
│   └── endpoints.py         # ui_snapshot, find_text, click_text, click, type, key, wait_text
├── swarm/
│   ├── __init__.py
│   ├── engine.py            # SwarmEngine (hiện có trong swarm_engine.py)
│   ├── provision.py         # SSE provisioning, internal_provision_tab, callbacks
│   ├── streams.py           # stream_log_path, append_stream_log, stream_read endpoint
│   ├── external.py          # external enqueue, harvest, webhook notification
│   └── bridge.py            # (nếu cần) kết nối với openai_bridge
├── device_plane/            # đã có cấu trúc, giữ nguyên
│   ├── device_manager.py
│   ├── connector_manifest.py
│   ├── connector_runtime/
│   └── ...
├── connectors/              # đã có, giữ nguyên
├── utils/
│   ├── path_utils.py        # resolve_job_path, resolve_job_cwd, validate_path_security
│   ├── encoding_utils.py    # infer_encoding_from_path, normalize_unicode
│   └── validation.py        # validate_windows_reserved, check_network_allowed
├── conformance/             # giữ nguyên
├── tools/                   # giữ nguyên
└── tests/                   # (nên có, nhưng chưa có trong dump)
```

---

## 3. Chi tiết từng module

### 3.1 `core/config.py`
- Chứa các biến toàn cục: `BASE_DIR`, `JOBS_DIR`, `OVERFLOW_DIR`, `SWARM_STREAMS_DIR`, `LOCAL_TOKEN`.
- Hàm `get_base_dir()`, `load_env_file()`.
- `DEFAULT_TOKEN`, logic sinh token và lưu vào .env.

### 3.2 `core/security.py`
- Tất cả liên quan đến license: `verify_license_file`, `check_license`, `generate_hdid`, `get_trusted_time`.
- Anti-debugging: `is_debugger_present`, `check_blacklisted_processes`, `start_security_monitor`.
- Auth dependency: `auth_dep`, `verify_session`.

### 3.3 `api/deps.py`
- Dependency injection dùng chung: `auth_dep`, có thể thêm `get_current_job` nếu cần.

### 3.4 `api/models.py`
- Gom tất cả Pydantic models từ app.py: `CreateJobRequest`, `RunCommandRequest`, `PlanExecuteRequest`, `TermStartRequest`, `UISnapshotResponse`, v.v. (khoảng 50 models).
- Không có logic, chỉ định nghĩa.

### 3.5 `jobs/manager.py`
- `job_dir(job_id)`, `artifacts_dir(job_id)`, `events_path(job_id)`.
- `load_job_meta(job_id)`, `save_job_meta(job_id, meta)`.
- `append_event(job_id, event)` (ghi ndjson + cập nhật job.json).
- `create_job(goal, workspace_root, policy)`.
- `delete_job(job_id)`.

### 3.6 `jobs/context.py`
- `update_job_context(job_id)` – đọc events, tạo JOB_CONTEXT.md trong workspace.
- `_infer_job_status`, `_build_context_markdown`.

### 3.7 `jobs/approvals.py`
- `_command_digest`, `_approvals_file`, `_pending_approvals_file`.
- `_upsert_pending_approval`, `_pop_pending_approval`, `_peek_pending_approval`.
- Approval cache in-memory (dictionary + TTL).

### 3.8 `execution/command_runner.py`
- Hàm `run_command(req, request)` – toàn bộ logic xử lý command (subprocess, admin elevation, retry, truncation, artifact saving).
- Các helper nhỏ: `_build_cmdline`, `_handle_elevation`, `_capture_output`, `_map_exit_code`.

### 3.9 `execution/plan_executor.py`
- Hàm `execute_plan(req, request)` – chạy tuần tự các step, gọi `run_command`, `fs_write`, `fs_read`, `fs_list`.
- Xử lý fail_fast, collect artifacts, changed info.

### 3.10 `execution/shell_utils.py`
- `resolve_job_path(job_id, target_path)`, `resolve_job_cwd`, `validate_path_security`.
- `detect_risky(command, patterns)`, `check_network_allowed(job_id, command)`.
- `validate_windows_reserved(name)`.
- `summarize_output`, `map_error_code`.

### 3.11 `terminal/session_manager.py`
- `_term_sessions`, `_term_lock`, `_term_session_metadata`.
- `_get_term_session(session_id)`, `_term_session_gc`, `_start_term_gc_loop`.
- `term_start`, `term_send`, `term_read`, `term_stop` (các hàm xử lý endpoint, nhưng gọi vào session manager).

### 3.12 `ui_automation/` – như mô tả ở trên, mỗi file nhỏ.

### 3.13 `swarm/engine.py`
- Giữ nguyên `swarm_engine.py` nhưng có thể tách nhẹ: `SwarmEngine`, `SwarmTab`, `SwarmMission`, `SwarmTask`.
- Các phương thức: `register_tab`, `unregister_tab`, `dispatch_mission`, `submit_result`, `get_pending_tasks`, `list_workers`.

### 3.14 `swarm/provision.py`
- `provisioning_queues`, `pending_registrations`.
- Endpoint `/v1/swarm/sse/events`, `/v1/swarm/tabs/provision`, `/v1/swarm/tabs/provision_callback`.
- Hàm `_internal_provision_tab`.

### 3.15 `swarm/streams.py`
- `stream_log_path`, `append_stream_log`, `_stream_locks`.
- Endpoint `/v1/swarm/streams/append`, `/v1/swarm/streams/{stream_id}`.

### 3.16 `swarm/external.py`
- `external_results`, `external_callbacks`, `external_webhook_secrets`.
- Endpoint `/v1/swarm/external/enqueue`, `/v1/swarm/external/harvest`, `/v1/swarm/external/result`.
- `notify_external_webhook`.

### 3.17 `api/routers/*.py`
Mỗi router chứa các endpoint liên quan, sử dụng dependency `Depends(auth_dep)`. Ví dụ:

- `jobs.py`: `POST /v1/jobs`, `GET /v1/jobs/{job_id}`, `GET /v1/jobs/{job_id}/latest`, `GET /v1/jobs/{job_id}/events`, `DELETE /v1/jobs/{job_id}`.
- `commands.py`: `POST /v1/commands/run`.
- `filesystem.py`: `POST /v1/fs/list`, `/fs/read`, `/fs/write`, `/fs/apply_patch`.
- `terminal.py`: `POST /v1/term/start`, `/term/send`, `/term/read`, `/term/stop`.
- `ui.py`: tất cả endpoint `/v1/ui/*`.
- `plan.py`: `POST /v1/plan/execute`.
- `approve.py`: `POST /v1/approve`.
- `artifacts.py`: `GET /v1/artifacts/{job_id}/{artifact_id}/meta`, `/download`, `GET /v1/jobs/{job_id}/artifacts`.
- `swarm.py`: tất cả endpoint `/v1/swarm/*` (trừ streams đã tách).
- `devices.py`: `POST /v1/devices/scan`, `GET /v1/devices/list`, `GET /v1/devices/{device_id}`, `POST /v1/devices/{device_id}/connect`, `POST /v1/devices/{device_id}/exec`, v.v.
- `verbs_playbooks.py`: `GET /v1/verbs/list`, `/v1/verbs/{verb_id}`, `POST /v1/verbs/{verb_id}/execute`, `GET /v1/playbooks/list`, `/v1/playbooks/{playbook_id}`.
- `system.py`: `GET /v1/system/capabilities`, `/v1/system/health`, `/v1/system/diagnose`, `/v1/system/recover`.
- `config.py`: `POST /v1/config/restore`.
- `mcp.py`: giữ nguyên `mcp_sse_router.py` nhưng đặt trong routers.

### 3.18 `main.py`
- Import `FastAPI`, add middlewares (CORS, SmartPayloadMiddleware, log_requests).
- Include tất cả routers.
- Thêm exception handlers (HTTPException, RequestValidationError, generic Exception).
- Startup events: `verify_integrity`, `start_periodic_license_check`, `start_security_monitor`.
- Chạy uvicorn.

---

## 4. Các bước thực hiện (cho AI)

1. **Phân tích phụ thuộc** – xác định hàm nào gọi hàm nào, tránh import vòng tròn.
2. **Tạo cấu trúc thư mục** như trên.
3. **Di chuyển code** từ app.py vào các module tương ứng, giữ nguyên tên hàm.
4. **Sửa imports** – dùng relative imports hoặc absolute (từ `backend_os_kernel.xxx`).
5. **Tạo `__init__.py`** cho mỗi package, export các public interface.
6. **Cập nhật `main.py`** để khởi tạo app và routers.
7. **Kiểm tra** bằng cách chạy `python main.py` và test các endpoint quan trọng.
8. **Xóa app.py cũ** sau khi hoàn tất.

---

## 5. Lưu ý đặc biệt

- **Không thay đổi tên endpoint hay response model** – đảm bảo tương thích ngược.
- **Các biến toàn cục** (như `_term_sessions`, `_approval_cache`, `_event_locks`) vẫn là module‑level, nhưng nên đặt trong module quản lý tương ứng (ví dụ `terminal/session_manager.py` giữ `_term_sessions`).
- **Vòng tròn import** giữa `execution/command_runner` và `api/routers/commands` – giải quyết bằng cách đưa logic vào command_runner, router chỉ gọi.
- **Device plane** đã có cấu trúc riêng, không cần thay đổi, chỉ cần import đúng đường dẫn.

Sau khi module hóa, code sẽ rõ ràng, dễ debug, và dễ dàng cho AI hoặc developer khác làm việc.
