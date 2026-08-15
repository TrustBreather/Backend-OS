# Hướng Dẫn Sử Dụng DeepSeek Headless Proxy

DeepSeek Headless Proxy là một module chạy ngầm (Node.js) giúp kết nối thẳng vào Web UI của DeepSeek, nhằm vượt qua các giới hạn API của DeepSeek và cho phép tận dụng model xịn nhất hoàn toàn miễn phí.

## 1. Cơ Chế Hoạt Động

1. Khi bạn khởi chạy `launcher.py`, backend OS sẽ tự động spawn một tiến trình Node.js chạy ngầm ở cổng `3215`.
2. Ứng dụng Node.js này sử dụng Playwright/Puppeteer (trình duyệt ẩn) để mở trang chat của DeepSeek (`chat.deepseek.com`).
3. Mọi request chat được Python gửi qua cổng `3215` (chuẩn OpenAI) sẽ được chuyển thành các thao tác gõ bàn phím và submit ẩn trên giao diện Web. 
4. Cơ chế **Mutex Queue** sẽ bảo vệ luồng dữ liệu, cho phép bạn gửi nhiều request đồng thời, Proxy sẽ tự động xếp hàng và xử lý từng request một một cách an toàn mà không bị lỗi.

## 2. Cách Thiết Lập Cookie (Login)

Vì chạy ẩn nên Proxy cần tài khoản của bạn để hoạt động. Thay vì nhập User/Pass (dễ bị chặn bởi Cloudflare), hệ thống yêu cầu nạp Cookie.

**Các bước thực hiện:**
1. Cài đặt tiện ích mở rộng [Cookie-Editor](https://cookie-editor.com/) trên trình duyệt Chrome/Edge của bạn.
2. Đăng nhập vào trang [chat.deepseek.com](https://chat.deepseek.com).
3. Mở tiện ích Cookie-Editor, bấm vào nút **Export** (trích xuất) dưới định dạng JSON.
4. Mở **Swarm Dashboard** của tiện ích Backend OS trên Chrome.
5. Kéo xuống phần **DeepSeek Headless Proxy Configuration**.
6. Dán toàn bộ mã JSON cookie vào ô văn bản và nhấn **Upload to Proxy**.

> 💡 **Mẹo:** Backend OS sẽ tự động mã hóa và ghi đè cookie này vào Proxy chạy ngầm, bạn chỉ cần làm thao tác này 1 lần hoặc khi cookie bị hết hạn (thường là 30-60 ngày).

## 3. Các API Endpoints

Hệ thống hỗ trợ chuẩn giao tiếp giống y hệt OpenAI, do đó bạn có thể cắm nó vào bất kỳ công cụ nào (như Cline, Cursor, Chatbox...) 

- **Base URL:** `http://127.0.0.1:3210/v1`
- **Chat Completions Endpoint:** `POST /v1/chat/completions`
- **Models Endpoint:** `GET /v1/models`

**Cấu hình cho Cline / VSCode Extensions:**
- **Provider:** `OpenAI Compatible`
- **API Base:** `http://127.0.0.1:3210/v1`
- **API Key:** `sk-local` (hoặc để trống, hệ thống không bắt buộc)
- **Model:** `deepseek_headless`

## 4. Xử Lý Sự Cố (Troubleshooting)

- **Lỗi 502 Bad Gateway:** Điều này có nghĩa là tiến trình Node.js không chạy. Hãy kiểm tra xem bạn đã cài đặt thư viện Node.js bằng lệnh `npm install` trong thư mục `DeepSeek Headless2API` hay chưa.
- **Lỗi Client 401 Unauthorized:** Hãy chắc chắn API Key trong Client của bạn (Cline/Cursor) không bị sai, mặc định Backend sử dụng token `sk-local` cho Proxy ẩn. Bạn có thể bỏ trống nếu gọi trực tiếp.
- **Tiến trình bị treo:** Thỉnh thoảng trình duyệt ẩn tốn nhiều RAM. Bạn có thể mở Swarm Dashboard -> tắt và bật lại kết nối, hoặc đóng Terminal rồi chạy lại `launcher.py`.
