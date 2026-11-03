# Báo Cáo Chi Tiết Xử Lý Migration, UX Electron & Backend Adapter

**Tác giả:** Agent Thứ Ba (Độc Lập - Audit, Parity & State Machine Hardening)
**Ngày báo cáo:** 2026-10-31
**Phạm vi:** BackendOS (`backend-os-kernel-integrated`), Electron Provider Host (`external_electron`), Upstream ChatGPT Web (`codex-chatgpt-web`).

> **CURRENT ARCHITECTURE CLOSURE (2026-10-31):** The current routing/lifecycle
> boundary is documented in
> [`HOST_DRIVER_ARCHITECTURE.md`](HOST_DRIVER_ARCHITECTURE.md). The findings
> below remain valid audit evidence for the fixes they describe, but future
> changes must keep host-specific policy in `bridge_core/hosts/**` and keep the
> shared queue/persistence/idempotency data plane in `SwarmEngine` and
> `KernelDispatcher`.
>
> **CURRENT CHATGPT RUNTIME ERRATUM (2026-10-31):** references below to the
> earlier `6.1.13` vendor and its "0 bytes drift" claim are historical. The
> active Electron runtime now consumes the self-contained pristine-source
> `6.1.17` vendor under
> `external_electron/third_party/codex-chatgpt-web/6.1.17/full`, pinned to
> committed `v6.1.17` / `860fa576...`. Current provenance is defined by
> [`CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md`](CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md).

> **CURRENT ORDINARY CHATGPT PROVIDER ERRATUM (2026-11-01):** basic Electron
> ChatGPT now uses the Electron-owned `electron_dom` surface for load/probe,
> model access, prompt injection, Send, cumulative response observation,
> cancel/reset and terminal detection. The vendored runtime is optional for
> explicit `codex_runtime`/Hub behavior and is no longer required by the basic
> provider request path. Connector-name mention metadata is preserved through
> the BackendOS queue boundary. See
> [`ELECTRON_CHATGPT_PROVIDER_INDEPENDENT_RUNTIME.md`](ELECTRON_CHATGPT_PROVIDER_INDEPENDENT_RUNTIME.md).

---

## 1. Tóm Tắt Tình Hình và Các Điểm Đã Xử Lý (Executive Summary)

Theo toàn bộ các hạng mục chỉ thị của người dùng, toàn bộ nguyên nhân gốc rễ đã được điều tra tường minh qua mã nguồn, git diff, CDP trace và stream artifact, được vá triệt để và kiểm chứng bằng test tự động:

| STT | Vấn Đề | Nguyên Nhân Gốc Rễ | Giải Pháp Kỹ Thuật | Trạng Thái Kiểm Chứng |
|-----|--------|---------------------|-------------------|----------------------|
| **1** | **Turn 2 Continuation Thất Bại (`provider_continuation_failed`)** | `task.mission_id` đổi ngẫu nhiên ở mỗi lượt gửi; `codex-chatgpt-surface.js` sinh ra `threadId` mới cho lượt 2 khiến upstream `codex-chatgpt-web` coi là cuộc trò chuyện mới và đi tìm menu chọn model; do ChatGPT đã có tin nhắn nên dropdown bị ẩn dẫn đến `chatGptModelControlUnavailableAdapterError` (502). | Lan truyền `is_new_tab: bool` từ `kernel_dispatcher` qua `swarm_engine` và `_pending_task_response`; `codex-chatgpt-surface.js` lưu `activeThreadByTab` và tái sử dụng `threadId` cũ khi `is_new_tab === false`. | **VERIFIED** (py_compile + 51/51 pytest behavior/routing pass) |
| **2** | **ChatGPT Hub nuốt stream deltas về Client** | Upstream chế độ browser-only trả về cảnh báo `Local tools unavailable`; hàm `stripUpstreamLocalToolsWarning` giữ buffer và nuốt deltas cho đến tận khi turn kết thúc nếu định dạng dòng `Action:` có sai lệch. | Tinh chỉnh `stripUpstreamLocalToolsWarning` hỗ trợ linh hoạt cả `__`, `**`, trích dẫn `>` và tự động cắt bỏ cảnh báo theo đoạn văn bản, không chặn deltas của câu trả lời thật. | **VERIFIED** (Contract test 55/55 pass) |
| **3** | **UX Electron chập giật / tự nhảy sang tab ChatGPT** | Khi turn bắt đầu hoặc trạng thái probe thay đổi, upstream `browser-host.cjs` gọi `reveal(true)` / `showWindow()`, đè view ChatGPT lên cửa sổ chính bất kể người dùng đang đứng ở Control Plane (`control`). | `BrowserHostWithDomCompat` và `CodexBrowserHost` chặn lệnh `reveal()` và `setSurfaceActive()` nếu tab hiện hành không phải là `chatgpt` (`getActiveTab() !== "chatgpt"`). | **VERIFIED** (Contract test 55/55 pass) |
| **4** | **Dashboard UX Mirror & Khóa PRO cho Vision Fallback** | `index.html` của Electron phơi bày toàn bộ options con của Vision Fallback không có nhóm khóa PRO như Extension. | Bọc toàn bộ options con trong `<div id="visionFallbackOptions" class="pro-locked-subgroup">`, bổ sung badge `PRO` với hiệu ứng dải màu vàng (`linear-gradient(45deg, #FFD700, #FFA500)`), vô hiệu hóa tương tác theo đúng giao diện Extension. | **VERIFIED** (CSS/HTML mirror verified) |
| **5** | **Dashboard hỗ trợ Placeholder Connector & Không Hardcode** | `config.js` kiểm tra cứng `parsed.appName !== "Codex Native2"` khiến cấu hình tên connector tùy biến bị ném lỗi; input dashboard thiếu placeholder. | Cho phép bất kỳ `appName` hợp lệ không rỗng trong `config.js`; thêm `placeholder="Codex Native2"` trên input `backendosConnectorDisplayName`; đồng bộ ngay vào bộ nhớ trong IPC `backendos:ui-set-settings`. | **VERIFIED** (Check syntax & contract tests pass) |
| **6** | **Model ChatGPT & Gemini lấy động, không hardcode** | Danh sách model tĩnh trên dashboard không phản ánh đúng các model thực tế mà tài khoản ChatGPT/Gemini đang có. | IPC `backendos:ui-get-models` kích hoạt mở menu chọn model trên DOM qua JavaScript injection, đọc danh sách `[role="menuitemradio"]`, gửi phím Escape đóng menu và trả về danh sách model động chính xác. | **VERIFIED** (IPC handler verified) |
| **7** | **Chia 3 Cụm Provider Tab Ngang Hàng, Nút `+` và Nút `✕` Reset** | Tab các provider trước đây phẳng, click `+` không spawn được do thiếu `loadURL`; tab mặc định không thể đóng/reset khiến bị kẹt ngữ cảnh. | Chia 3 cụm tab tách biệt ngang hàng bằng vạch ngăn `|` (`.tab-cluster-separator`). Nút `+` gọi `loadURL(base.url)`. Nút `✕` trên tab mặc định (`910001`, `910002`, `910003`) thực hiện reset session / reload trang mới; nút `✕` trên tab spawn (`> 910010`) đóng tab và hủy worker. | **VERIFIED** (Renderer & main IPC verified) |
| **8** | **OpenAI/MCP schema adapter cho Client Harness** | Client Harness (Cline, Roo, Cursor, Aider) giao tiếp qua OpenAI `/v1/chat/completions`, không phải MCP Host; cần lớp chuyển đổi schema/tool-loop wire format dùng lại được. | Xây dựng module transport-neutral `bridge_core/mcp_openai_adapter.py` với các hàm chuyển đổi hai chiều `mcp_tool_to_openai_function`, `openai_function_to_mcp_tool`, `openai_tool_call_to_mcp_call`, `mcp_result_to_openai_tool_result`, và lớp `MCPOpenAIAdapter`. Live route, correlation, persistence và provider lifecycle vẫn thuộc các owner hiện hữu; adapter không tạo data-plane mới. | **VERIFIED** cho schema/adapter contract (7/7 tests trong `tests/test_mcp_openai_adapter.py`); **NOT VERIFIED** nếu suy rộng thành live route E2E. |

---

### 1.1. HostDriver closure hiện hành

- Shared core vẫn có một queue/persistence/idempotency owner; không có Electron
  copy của `SwarmEngine` hoặc `KernelDispatcher`.
- `ExtensionHostDriver` giữ manual Client → idle worker → auto-provision,
  Extension SSE provision, durable `RETIRE` và historical route cache.
- `ElectronHostDriver` chỉ nhận `registration_kind=electron`, giữ route cache
  riêng và gọi authenticated loopback lifecycle của Electron host:
  provision, cancel, reset, retire và models.
- New independent work chọn host từ settings; existing tab và mọi lifecycle
  derived từ tab đó dùng persisted owner. Runtime toggle không migrate tab.
- Electron OFF không import Electron driver; Electron lifecycle failure không
  được silent-fallback sang Extension.

Verification snapshot cho closure này (khác với các count lịch sử trong bảng
bên dưới): BackendOS **235 passed**; Electron `npm run check` PASS,
`test:contract` **57/57**, behavior **7/7**; ba controlled cross-repo fixtures
PASS. Authenticated real-account provider E2E vẫn **NOT RUN**.

---

## 2. Chi Tiết Các Thay Đổi Mã Nguồn

### 2.1. BackendOS (`backend-os-kernel-integrated`)
1. **`api/models.py`:**
   - Thêm trường `is_new_tab: Optional[bool] = None` vào `SwarmExternalEnqueueRequest`.
2. **`swarm_engine.py`:**
   - Cập nhật `enqueue_external_task` và `_queue_injection_no_lock` nhận và lưu trữ `is_new_tab`.
3. **`swarm/endpoints.py`:**
   - Cập nhật `swarm_external_enqueue` nhận `req.is_new_tab`.
   - Cập nhật `_pending_task_response` xuất `is_new_tab` về cho client / Electron polling.
4. **`bridge_core/pipeline/kernel_dispatcher.py`:**
   - Bổ sung `"is_new_tab": bool(getattr(ctx, "is_new_tab", False))` vào `enqueue_payload`.
5. **`bridge_core/mcp_openai_adapter.py`:**
   - Triển khai đầy đủ bộ Adapter chuyển đổi schema hai chiều giữa chuẩn MCP Tool Definition (`name`, `description`, `inputSchema`) và chuẩn OpenAI Function Tool (`type="function"`, `parameters`).
   - Cung cấp hàm chuyển đổi tool call từ OpenAI sang MCP payload thực thi.
   - Cung cấp hàm đóng gói kết quả tool role='tool' trả về cho AI Runtime reasoning loop.
   - Cung cấp lớp quản lý `MCPOpenAIAdapter` hỗ trợ cả Console mode và ChatGPT Hub mode.
6. **`tests/test_mcp_openai_adapter.py`:**
   - Bộ 7 test case bao phủ toàn diện: schema conversion, bare function format, tool call conversion, result message formatting, streaming SSE chunks, adapter hub mode, và client turn results parsing.

### 2.2. Electron Host (`external_electron`)
1. **`src/codex-chatgpt-surface.js`:**
   - Thêm `this.activeThreadByTab = new Map()`.
   - Trong `submit(prompt, task)`: Nếu `task.is_new_tab === false` và tab đã có thread ID trong `activeThreadByTab`, tái sử dụng thread ID đó để tiếp tục cuộc trò chuyện hiện tại trên ChatGPT thay vì tạo thread ID ngẫu nhiên.
   - Thêm hàm `resetTabSession(tabId)` để dọn dẹp khi người dùng nhấn reset phiên làm việc.
   - Cải tiến `stripUpstreamLocalToolsWarning` nhận diện đa dạng các định dạng markdown của cảnh báo, không nuốt deltas của phản hồi thật.
2. **`src/config.js`:**
   - Nới lỏng kiểm tra `parsed.appName !== "Codex Native2"`, chấp nhận bất kỳ tên hiển thị connector nào không rỗng do người dùng cấu hình.
3. **`src/codex-browser-host.js`:**
   - Trong lớp `BrowserHostWithDomCompat` kế thừa từ `UpstreamBrowserHost`, ghi đè `reveal()` và `setSurfaceActive()`: kiểm tra nếu tab hiện hành không phải ChatGPT thì không làm view hiển thị đè lên màn hình.
   - Cập nhật `CodexBrowserHost.reveal()` bảo vệ tương tự.
4. **`src/main.js`:**
   - Trong `spawnProviderInstance`: gọi `loadURL(base.url)` khi tạo view mới cho Gemini hoặc DeepSeek để URL được tải thực sự.
   - Trong `ipcMain.handle("backendos:ui-close-tab")`:
     - Nếu là tab mặc định (`chatgpt`, `gemini`, `deepseek`), thực hiện reset/reload phiên làm việc và trả về `{ ok: true, reset: true }`.
     - Nếu là tab spawn (`> 910010`), thực hiện hủy worker, gỡ view khỏi cửa sổ và trả về `{ ok: true, reset: false }`.
   - Trong `ipcMain.handle("backendos:ui-set-settings")`: đồng bộ `config.backendosConnectorDisplayName` vào bộ nhớ ngay khi lưu.
   - Trong `ipcMain.handle("backendos:ui-get-models")`: tự động mở menu dropdown, đọc các `menuitemradio`, dispatch phím Escape đóng menu và trả về danh sách model probed thật.
5. **`src/ui/index.html`:**
   - Bổ sung nút reset `&times;` (`.tab-close-btn.default-tab-reset`) trên 3 tab provider mặc định.
   - Bổ sung `placeholder="Codex Native2"` trên input `#backendosConnectorDisplayName`.
6. **`src/ui/styles.css`:**
   - Cập nhật `.pro-badge` mang dải màu vàng kim (`linear-gradient(45deg, #FFD700, #FFA500)`) đồng bộ 100% với Chrome Extension mirror.
   - Cập nhật vạch phân cụm `.tab-cluster-separator` (`width: 2px; height: 26px; background: #3b5068; margin: 0 8px;`).
   - Thêm style cho `.default-tab-reset`.
7. **`src/ui/renderer.js`:**
   - Cập nhật sự kiện click nút đóng tab: Nếu `res?.reset` là `true` (tab mặc định), giữ lại nút tab trên DOM, không xóa bỏ.

---

## 3. Bằng Chứng Kiểm Chứng (Verification Evidence)

1. **Kiểm tra cú pháp (Syntax Validation):**
   - BackendOS: `python -m py_compile api/models.py swarm_engine.py swarm/endpoints.py bridge_core/pipeline/kernel_dispatcher.py bridge_core/mcp_openai_adapter.py` -> **0 lỗi**.
   - Electron: `npm run check` kiểm tra cú pháp trên toàn bộ 16 tệp mã nguồn -> **0 lỗi**.
2. **Kiểm thử tự động BackendOS (Pytest):**
   - `tests/test_mcp_openai_adapter.py`: **7/7 passed**.
   - `tests/test_behavior_*.py`, `tests/test_manual_client_v1_routing.py`: **51/51 passed**.
   - `tests/test_electron_provider_host_routing.py`: **12/12 passed**.
3. **Kiểm thử tự động Electron Host (Node Test Runner):**
   - `npm run test:contract` (`tests/contract.test.js`): **55/55 passed**.
   - `tests/behavior-contracts.test.js`: **7/7 passed**.
4. **Kiểm tra tính toàn vẹn (Git Integrity):**
   - `git diff --check` trên cả hai repo `backend-os-kernel-integrated` và `external_electron` -> **0 lỗi whitespace / conflict**.
   - Upstream `codex-chatgpt-web` vendored: **0 bytes drift**, tuyệt đối không chỉnh sửa mã nguồn gốc bên thứ ba.
   - Các thay đổi dirty có sẵn của người dùng: được bảo toàn 100%.
