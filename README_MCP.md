---
# Hướng Dẫn Sử Dụng Model Context Protocol (MCP)

Hệ thống cung cấp kết nối MCP (Model Context Protocol) cho phép các IDE AI (như Claude Desktop, Cursor) sử dụng các chức năng (tools) của Backend OS (File System, Run Command, UI Automation) một cách native.

## 1. Cấu hình Endpoint

- **MCP SSE Endpoint:** `http://127.0.0.1:3210/mcp/sse`
- File cấu hình cho Client (`mcp_client_config.json`) đã được tự động sinh ra trong thư mục này với token local. Không đưa token thực vào tài liệu hoặc commit.

## 1b. Kết nối Gemini bằng OAuth MCP

Gemini không nhận MCP SSE chỉ có header Bearer tùy biến. BackendOS có adapter OAuth MCP tương thích Protected Resource Metadata, Dynamic Client Registration và Authorization Code + PKCE `S256`.

Bật rõ ràng trong `.env` trước khi khởi động backend. Tunnel được sở hữu theo provider, không có selector dùng chung:

```text
ENABLE_MCP_OAUTH=1
CHATGPT_MCP_TUNNEL_PROVIDER=ngrok
GEMINI_MCP_TUNNEL_PROVIDER=tailscale
MCP_OAUTH_NGROK_PUBLIC_BASE_URL=
MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL=
```

`CHATGPT_MCP_TUNNEL_PROVIDER` chỉ nhận `ngrok`, `openai_tunnel`, hoặc `disabled`. `GEMINI_MCP_TUNNEL_PROVIDER` chỉ nhận `tailscale` hoặc `disabled`. `start_all.bat` và `start_tunnel.bat` đọc hai selector độc lập nên ngrok và Tailscale Funnel có thể cùng chạy mà không cần trạng thái tổng hợp `both`.

URL OAuth cũng tách theo owner. Ngrok chỉ cập nhật `MCP_OAUTH_NGROK_PUBLIC_BASE_URL`; Tailscale Funnel chỉ cập nhật `MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL`. Các key cũ `TUNNEL_PROVIDER`, `MCP_OAUTH_TUNNEL_PROVIDER`, `MCP_OAUTH_PUBLIC_BASE_URL`, và `MCP_PUBLIC_BASE_URL` không còn là runtime contract và sẽ bị setup/updater loại bỏ thay vì migrate.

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
