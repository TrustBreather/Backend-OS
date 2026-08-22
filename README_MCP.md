---
# Hướng Dẫn Sử Dụng Model Context Protocol (MCP)

Hệ thống cung cấp kết nối MCP (Model Context Protocol) cho phép các IDE AI (như Claude Desktop, Cursor) sử dụng các chức năng (tools) của Backend OS (File System, Run Command, UI Automation) một cách native.

## 1. Cấu hình Endpoint

- **MCP SSE Endpoint:** `http://127.0.0.1:3210/mcp/sse`
- File cấu hình cho Client (`mcp_client_config.json`) đã được tự động sinh ra trong thư mục này với Token an toàn của bạn. (Token của bạn là: `VlJgR8-O8Cu5IxMi9wecd3wu3F7RJcGo6kBrnWoxRi8i1AjUAs5Ykmf-i54bcINA`)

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
   `Authorization: Bearer VlJgR8-O8Cu5IxMi9wecd3wu3F7RJcGo6kBrnWoxRi8i1AjUAs5Ykmf-i54bcINA`
   (Hiện tại Cursor chưa hỗ trợ truyền custom header trực tiếp trong giao diện UI chuẩn của MCP cho SSE. Nếu gặp khó khăn, hãy cân nhắc sử dụng Claude Desktop hoặc đợi bản cập nhật của Cursor hỗ trợ `env` chuẩn cho SSE).

## 4. Xử Lý Sự Cố (Troubleshooting)

- **Lỗi không kết nối được (Connection Refused):** Hãy chắc chắn bạn đã khởi động BackendOS (chạy `start_backend.bat` hoặc ứng dụng gốc) và cổng `3210` đang mở.
- **Lỗi 401 Unauthorized:** Hãy đảm bảo bạn đã copy đúng Token từ `mcp_client_config.json`.
- **Tool bị Timeout:** BackendOS đang bận xử lý hoặc tác vụ bạn chạy qua Run Command quá nặng. Hãy chờ tác vụ hoàn thành hoặc khởi động lại Backend.
