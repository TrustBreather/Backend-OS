---
# Hướng Dẫn Sử Dụng Model Context Protocol (MCP)

Hệ thống cung cấp kết nối MCP (Model Context Protocol) cho phép các IDE AI (như Claude Desktop, Cursor) sử dụng các chức năng (tools) của Backend OS (File System, Run Command, UI Automation) một cách native.

## 1. Cấu hình Endpoint

- **MCP SSE Endpoint:** `http://127.0.0.1:3210/mcp/sse`
- File cấu hình cho Client (`mcp_client_config.json`) đã được tự động sinh ra trong thư mục này với Token an toàn của bạn.

## 2. Cách thiết lập cho Claude Desktop

1. Mở file cấu hình của Claude Desktop (thường ở `%APPDATA%\Claude\claude_desktop_config.json` trên Windows hoặc `~/Library/Application Support/Claude/claude_desktop_config.json` trên Mac).
2. Copy nội dung từ file `mcp_client_config.json` vừa được sinh ra và dán vào file cấu hình của Claude Desktop.
3. Khởi động lại Claude Desktop. 

Khi chat với Claude, hệ thống sẽ tự động cung cấp các tool của Backend OS (như đọc file, chạy lệnh terminal) cho Claude.
