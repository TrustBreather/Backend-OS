---
# Hướng Dẫn Sử Dụng Model Context Protocol (MCP)

Hệ thống cung cấp kết nối MCP (Model Context Protocol) cho phép các IDE AI (như Claude Desktop, Cursor) sử dụng các chức năng (tools) của Backend OS (File System, Run Command, UI Automation) một cách native.

## 1. Cấu hình Endpoint

- **MCP SSE Endpoint:** `http://127.0.0.1:3210/mcp/sse`
- File cấu hình cho Client (`mcp_client_config.json`) đã được tự động sinh ra trong thư mục này với token local. Không đưa token thực vào tài liệu hoặc commit.

## 1b. Kết nối Gemini bằng OAuth MCP

Gemini không nhận MCP SSE chỉ có header Bearer tùy biến. BackendOS có adapter OAuth MCP tương thích Protected Resource Metadata, Dynamic Client Registration và Authorization Code + PKCE `S256`.

Bật rõ ràng trong `.env` trước khi khởi động backend qua public HTTPS/ngrok:

```text
ENABLE_MCP_OAUTH=1
TUNNEL_PROVIDER=tailscale
```

`TUNNEL_PROVIDER` là selector duy nhất cho tunnel (`ngrok`, `tailscale`, hoặc `both` cho chế độ nâng cao). `start_all.bat` và `start_tunnel.bat` tự lấy/cập nhật HTTPS URL; không cần sửa URL thủ công mỗi lần tunnel cấp hostname mới. `MCP_OAUTH_PUBLIC_BASE_URL` là giá trị runtime do launcher cập nhật, không phải selector thứ hai. `start_all.bat` cập nhật tunnel/config trước khi khởi động backend.

Khi `TUNNEL_PROVIDER=both`, ngrok vẫn được giữ cho các client legacy/OpenAPI và Tailscale Funnel được dùng làm origin OAuth của Gemini. Với cài đặt cũ còn `MCP_OAUTH_TUNNEL_PROVIDER`, BackendOS chỉ đọc biến đó như fallback khi chưa có `TUNNEL_PROVIDER`; cấu hình mới không cần biến legacy này.

Để một máy BackendOS cá nhân tự cấp consent trong lúc trải nghiệm, có thể bật thêm `MCP_OAUTH_AUTO_APPROVE=1`. Nếu không bật, Gemini sẽ mở trang `Approve MCP access` để người dùng xác nhận. Không nên bật auto-approve cho server dùng chung hoặc tunnel công khai không được kiểm soát.

Trong Gemini, nhập URL MCP công khai kết thúc bằng `/mcp/sse`. Gemini sẽ tự đọc:

- `/.well-known/oauth-protected-resource/mcp/sse`
- `/.well-known/oauth-authorization-server`
- `/auth/register`, `/auth/authorize`, `/auth/token`

Bearer token cũ trong `mcp_client_config.json` vẫn được chấp nhận cho client legacy; token OAuth mới chỉ có scope MCP.

## 2. Cách thiết lập cho Claude Desktop

1. Mở file cấu hình của Claude Desktop.
   - **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`
   - **MacOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
2. Copy toàn bộ nội dung từ file `mcp_client_config.json` vừa được sinh ra (nằm cùng thư mục với file này) và dán hoặc gộp (merge) vào file cấu hình của Claude Desktop.
3. Khởi động lại ứng dụng Claude Desktop hoàn toàn. (Tắt ở system tray và mở lại)
4. Khi chat với Claude, hệ thống sẽ tự động cung cấp biểu tượng cái búa (Tools), bên trong chứa các tool của Backend OS như đọc file, chạy lệnh terminal.

## 3. Cách thiết lập cho Cursor IDE

1. Mở Cursor IDE.
2. Truy cập vào **Settings** (biểu tượng bánh răng) -> **Features** -> **MCP**.
3. Chọn **Add New MCP Server**.
4. Cấu hình như sau:
   - **Type:** `sse`
   - **Name:** `backend_os` (hoặc tên bất kỳ)
   - **URL:** `http://127.0.0.1:3210/mcp/sse`
5. Trong phần **Environment Variables** (hoặc cấu hình header tuỳ thuộc vào phiên bản Cursor), bạn cần đảm bảo truyền header HTTP:
   `Authorization: Bearer <GPT_AGENT_TOKEN from the local .env>`
   (Hiện tại Cursor chưa hỗ trợ truyền custom header trực tiếp trong giao diện UI chuẩn của MCP cho SSE. Nếu gặp khó khăn, hãy cân nhắc sử dụng Claude Desktop hoặc đợi bản cập nhật của Cursor hỗ trợ `env` chuẩn cho SSE).

## 4. Xử Lý Sự Cố (Troubleshooting)

- **Lỗi không kết nối được (Connection Refused):** Hãy chắc chắn bạn đã khởi động BackendOS (chạy `start_backend.bat` hoặc ứng dụng gốc) và cổng `3210` đang mở.
- **Lỗi 401 Unauthorized:** Hãy đảm bảo bạn đã copy đúng Token từ `mcp_client_config.json`.
- **Tool bị Timeout:** BackendOS đang bận xử lý hoặc tác vụ bạn chạy qua Run Command quá nặng. Hãy chờ tác vụ hoàn thành hoặc khởi động lại Backend.
