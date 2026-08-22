---
# Hướng Dẫn Sử Dụng BackendOS Native Tools & API

Hệ thống hỗ trợ chuẩn giao tiếp API giống y hệt OpenAI, do đó bạn có thể dễ dàng cắm nó vào bất kỳ công cụ AI nào (như Cline, Cursor, Chatbox...) để tận dụng các công cụ mạnh mẽ của BackendOS (File System, Run Command, UI Automation, v.v.).

## 1. Các API Endpoints

- **Base URL chính (Khuyên dùng):** `http://127.0.0.1:3210/v1`
- **Base URL Proxy (Nâng cao):** `http://127.0.0.1:3215/v1` (Nếu gọi trực tiếp, dùng chung `API Key` với cổng 3210 là `GPT_AGENT_TOKEN` trong `.env`)
- **Health Check Endpoint:** `GET /health` hoặc `GET /` (Proxy)
- **Models Endpoint:** `GET /v1/models`
- **Chat Completions Endpoint:** `POST /v1/chat/completions`

## 2. Cấu hình mẫu cho ứng dụng (Cline / VSCode Extensions):

*Tùy chọn 1: Gọi qua Bridge điều khiển Browser (Khuyên dùng - Port 3210)*
- **Provider:** `OpenAI Compatible`
- **API Base:** `http://127.0.0.1:3210/v1`
- **API Key:** Sử dụng Token bảo mật `GPT_AGENT_TOKEN` từ file `.env` của bạn.
- **Model:** `backend-os-browser`

*Tùy chọn 2: Gọi ngầm trực tiếp qua Headless Proxy (Nâng cao - Port 3215)*
- **Provider:** `OpenAI Compatible`
- **API Base:** `http://127.0.0.1:3215/v1`
- **API Key:** Sử dụng Token bảo mật `GPT_AGENT_TOKEN` từ file `.env` của bạn.
- **Model:** `deepseek_headless`

## 3. Xử Lý Sự Cố Client

- **Lỗi Client 401 Unauthorized:** Hãy chắc chắn API Key (Token) trong ứng dụng Client của bạn khớp với biến `GPT_AGENT_TOKEN` trong file `.env`.
