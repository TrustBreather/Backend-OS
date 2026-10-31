# Kiến Trúc Backend Adapter cho Client Harness và MCP (BackendOS Bridge Architecture)

> **CURRENT IMPLEMENTATION PRECEDENCE (2026-10-31):** Provider-host routing
> and physical lifecycle follow
> [`HOST_DRIVER_ARCHITECTURE.md`](HOST_DRIVER_ARCHITECTURE.md). The shared
> Backend Adapter/data plane remains single-source; Extension and Electron are
> separate HostDriver lanes. If an older statement in this document implies
> that `PromptBuilder` or `openai_bridge.py` directly owns host policy, the
> HostDriver architecture takes precedence.

> **ChatGPT runtime provenance:** Electron consumes the self-contained vendored
> `6.1.17` tree under
> `external_electron/third_party/codex-chatgpt-web/6.1.17/full`, pinned to
> `v6.1.17` / `860fa576eb47d9e20d7d8289235bfea94392d2fd`. Normal runtime and
> development no longer depend on a separate upstream checkout. See
> [`CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md`](CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md).

> **Implementation status:** `bridge_core/mcp_openai_adapter.py` is a reusable,
> transport-neutral schema/tool-loop adapter. It does **not** own the live
> `/v1/chat/completions` route or provider lifecycle. The live route remains in
> `openai_bridge.py` and the pipeline; correlation/persistence remain in the
> existing behavior broker/data plane; physical provider ownership remains in
> HostDriver. Adapter unit/contract tests therefore prove wire conversion only,
> not end-to-end route integration.

## 1. Bối Cảnh và Vấn Đề Cốt Lõi (Context & Problem Statement)

### 1.1. Thực Trạng Giao Tiếp của Client Harness (Cline, Roo, Cursor, Aider)
- Các Client Harness hoạt động dựa trên chuẩn giao tiếp **OpenAI Chat Completions API** (`POST /v1/chat/completions`).
- Client Harness **không phải là MCP Host**: Chúng không kết nối trực tiếp với MCP Server qua stdio hoặc SSE, mà sở hữu vòng lặp thực thi tool (Client-Owned Tool Loop) dựa trên `tool_calls` và `role: "tool"`.
- Định dạng yêu cầu của Client:
  1. Gửi request có `messages` và mảng khai báo `tools` chuẩn OpenAI functions (`{"type": "function", "function": { "name": "...", "parameters": ... }}`).
  2. Lắng nghe stream response (SSE chunks).
  3. Khi phát hiện tool call (`delta.tool_calls`), nhận tín hiệu kết thúc turn `finish_reason: "tool_calls"`.
  4. Thực thi tool ngay trên môi trường local của Client Harness (đọc/ghi file, chạy terminal, v.v.).
  5. Gửi tiếp request nối tiếp (continuation) với message `role: "tool"`, `tool_call_id: "..."`, `content: "..."`.

### 1.2. Mâu Thuẫn Khi Tích Hợp ChatGPT Web / Third-Party Full Runtime
- Trong repo bên thứ ba (`codex-chatgpt-web`), cơ chế MCP ban đầu được thiết kế theo hướng **ChatGPT Web nội bộ**:
  - ChatGPT Web giao tiếp với cloud connector hoặc daemon nội bộ thông qua tunnel/actions riêng.
  - Các sự kiện thực thi tool (tool execution) bị nuốt và xử lý ngầm bên trong runtime của ChatGPT Web, **không trả quyền kiểm soát về cho Client Harness**.
  - Nếu áp đặt cứng mode "full" với MCP nội bộ của `codex-chatgpt-web`, vòng lặp thực thi tool của Client Harness sẽ bị gãy hoàn toàn vì Client không bao giờ nhận được `tool_calls` chuẩn OpenAI và `finish_reason: "tool_calls"`.

---

## 2. Thiết Kế Kiến Trúc Backend Adapter (Decoupled Backend Adapter Pattern)

Để giải quyết triệt để vấn đề trên, kiến trúc phân tầng được chuẩn hóa như sau:

```
+-------------------------------------------------------------------------+
|                  Client Harness (Cline / Roo / Cursor)                  |
|                     (Sở hữu Tool Execution Loop)                        |
+------------------------------------+------------------------------------+
                                     |
                          OpenAI Chat Completions
                       (/v1/chat/completions, SSE)
                                     v
+------------------------------------+------------------------------------+
|                       BACKENDOS BACKEND ADAPTER                         |
|                                                                         |
|  [1. OpenAI API Gateway]                                                |
|     - Tiếp nhận messages, tools, stream=True/False                      |
|                                                                         |
|  [2. AI Runtime Manager & Provider Router]                              |
|     - Điều phối tới provider được chọn (ChatGPT, Gemini, DeepSeek)      |
|     - Quản lý session, lease worker, routing mode                       |
|                                                                         |
|  [3. Tool Registry & Schema Converter]                                  |
|     - Quản lý công cụ BackendOS MCP & Client tools                       |
|     - Chuyển đổi định dạng MCP Tool Definition <-> OpenAI Functions    |
|                                                                         |
|  [4. Execution Loop Controller & Delegation Broker]                      |
|     - Bắt các tín hiệu gọi tool từ AI Runtime                           |
|     - Đóng gói vào ToolCallEnvelope (gán call_id toàn cục độc nhất)     |
|     - Phát SSE delta.tool_calls + finish_reason: "tool_calls"           |
|                                                                         |
|  [5. Continuation & Correlation Engine]                                 |
|     - Tiếp nhận message role: "tool" từ Client Harness                  |
|     - Đối soát call_id qua DelegationBroker                             |
|     - Chuyển ToolResultEnvelope tiếp tục luồng reasoning               |
+------------------------------------+------------------------------------+
                                     |
             +-----------------------+-----------------------+
             |                                               |
             v                                               v
+------------+-------------+                   +-------------+------------+
|   ChatGPT Hub Behavior   |                   |  Managed Provider Host   |
|   (Reasoning Brain)      |                   |     (Gemini / DeepSeek)  |
|                          |                   |                          |
|  - Chạy mô hình suy luận |                   |  - Worker surfaces       |
|  - Ủy quyền tool qua MCP |                   |  - Native Grammar DSL    |
|    (launch_as_worker /   |                   |  - AECON Compression     |
|     close_worker)        |                   |                          |
+--------------------------+                   +--------------------------+
```

### 2.1. Provider Host boundary hiện hành

Backend Adapter không chọn browser transport bằng vendor branches rải trong
pipeline. Sau phần policy dùng chung, physical routing/lifecycle đi qua
`BaseProviderHostDriver`:

- `ExtensionHostDriver` giữ baseline Console/Extension: manual Client, idle
  worker, auto-provision, Extension SSE provisioning, durable `RETIRE` và cache
  lịch sử `openai_bridge.cached_tab_id`.
- `ElectronHostDriver` chỉ sở hữu worker `registration_kind=electron`, cache
  riêng theo provider và lifecycle API loopback đã xác thực của Electron host.
- `SwarmEngine`/`KernelDispatcher` vẫn sở hữu queue, persistence, idempotency và
  enqueue metadata chung; không có Electron data-plane thứ hai.
- Request mới chưa có owner dùng settings hiện hành. Tab đã tồn tại dùng
  `registration_kind` đã persist; đổi feature flag không được migrate tab đang
  chạy sang host khác.

---

## 3. Sáu Trách Nhiệm Cốt Lõi Của Backend Adapter

### 1. Tiếp nhận request từ Client Harness theo chuẩn OpenAI
- Endpoint: `POST /v1/chat/completions`.
- Không phụ thuộc vào MCP client phía Client Harness; BackendOS hoạt động như một OpenAI-compatible API Server hoàn chỉnh.

### 2. Quản lý AI Runtime, Tool Registry và MCP Connector
- Tách biệt hoàn toàn `codex-chatgpt-web` thành một module runtime có thể bật tắt (`codex_chatgpt_runtime_mode: "browser-only" | "full"`).
- BackendOS đóng vai trò là Host kiểm soát:
  - Khi ChatGPT Web chạy làm reasoning brain (`chatgpt_hub_enabled: true`), BackendOS chỉ cấp cho ChatGPT Web hai MCP tools điều phối: `launch_as_worker` và `close_worker`.
  - Mọi công cụ chuyên biệt khác (filesystem, command, v.v.) thuộc quyền quản lý của Client Harness hoặc BackendOS Tool Registry.

### 3. Chuyển đổi MCP Tool Definitions thành OpenAI Function Tools
- Tool Registry chuyển đổi hai chiều:
  $$\text{MCP Tool Definition} \longleftrightarrow \text{OpenAI Function Schema}$$
- Đảm bảo `name`, `description`, `parameters` (JSON Schema) tương thích 100% với định dạng mà Cline / Cursor mong đợi.

### 4. Bàn giao quyền thực thi tool cho Client Harness
- **Nguyên tắc cốt lõi:** Backend Adapter không tự tiện thực thi các tool của client trong sandbox nội bộ của web browser nếu không có chỉ định.
- Khi AI Runtime phát sinh yêu cầu gọi tool:
  - Backend Adapter chặn (intercept) sự kiện.
  - Tạo `ToolCallEnvelope` và lưu vết vào `DelegationBroker`.
  - Stream delta về cho Client Harness:
    ```json
    {
      "choices": [{
        "delta": {
          "tool_calls": [{
            "id": "call_12345678",
            "type": "function",
            "function": { "name": "execute_command", "arguments": "{\"command\": \"ls\"}" }
          }]
        },
        "finish_reason": "tool_calls"
      }]
    }
    ```

### 5. Client Harness thực thi tool độc lập
- Client Harness nhận `finish_reason: "tool_calls"`, thực thi công cụ trong môi trường thật của người dùng.
- Gửi kết quả trở lại BackendOS qua request tiếp theo:
  ```json
  {
    "role": "tool",
    "tool_call_id": "call_12345678",
    "content": "file1.txt\nfile2.txt"
  }
  ```

### 6. Tiếp nhận Tool Result và tiếp tục Reasoning Loop
- `PromptBuilder` và `DelegationBroker` tiếp nhận message `role: "tool"`.
- Xác thực caller identity, đối soát `tool_call_id` với worker lease hiện hành.
- Bơm kết quả vào AI Runtime (hoặc worker tab tương ứng) để AI tiếp tục reasoning cho tới khi hoàn tất (`finish_reason: "stop"`).

---

## 4. Tách Biệt Vendor Cứng (Decoupling `codex-chatgpt-web`)

1. **Chế độ Mặc Định (`browser-only`):**
   - Electron chỉ sử dụng `codex-chatgpt-web` như một giao diện browser điều khiển ChatGPT Web (`/v1/responses` text/stream).
   - Không kích hoạt MCP daemon nội bộ của vendor.
   - Toàn bộ Tool Loop thuộc về Backend Adapter và Client Harness.

2. **Chế độ Tùy Chọn (`full`):**
   - Được bảo vệ bởi cờ cấu hình tường minh (`BACKENDOS_CODEX_CHATGPT_RUNTIME_MODE=full`) và file cấu hình tunnel hợp lệ.
   - Đảm bảo không làm ảnh hưởng đến luồng chuẩn của Client Harness khi người dùng không có nhu cầu dùng tunnel nội bộ.

3. **Mở Rộng Trong Tương Lai Cho Codex Native App & External Gateways:**
   - Khi ứng dụng Codex Native Gateway hoặc bất kỳ ứng dụng nào khác ra đời, chúng chỉ cần kết nối tới Backend Adapter qua chuẩn OpenAI hoặc MCP SSE.
   - Backend Adapter sẽ là lớp trung gian duy nhất phiên dịch giữa client và các nhà cung cấp bên ngoài (ChatGPT Web, Gemini Web, DeepSeek Web).

---

## 5. Kết Luận
Kiến trúc Backend Adapter giúp hệ thống giữ vững nguyên tắc:
$$\text{Correctness} > \text{Evidence} > \text{MinimalBlastRadius}$$
- Target invariant: không đặt BackendOS-specific policy vào upstream/vendor.
  The active `6.1.17` vendor is pristine relative to the committed upstream
  source scope; historical `6.1.13` launcher patches were not propagated.
  BackendOS-specific continuation, focus, warning normalization and host
  lifecycle policy stay in BackendOS/Electron wrapper code outside `third_party`.
- Trao quyền kiểm soát thực thi tool hoàn toàn cho Client Harness.
- Cho phép ChatGPT Web trở thành Reasoning Brain phối hợp nhịp nhàng với các Worker như Gemini và DeepSeek.
