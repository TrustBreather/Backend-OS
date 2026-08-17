# Hướng Dẫn Sử Dụng DeepSeek Headless Proxy

DeepSeek Headless Proxy là một phân hệ tích hợp sẵn trong BackendOS, giúp bạn kết nối và tận dụng sức mạnh của DeepSeek một cách hoàn toàn miễn phí, thông qua cơ chế tự động hóa giao diện thông minh.

## 1. Cơ Chế Hoạt Động

1. Khi BackendOS khởi động, phân hệ Headless Proxy sẽ tự động được kích hoạt và chạy ngầm song song với máy chủ chính.
2. Mọi yêu cầu (request) gửi tới mô hình `deepseek_headless` thông qua chuẩn API OpenAI sẽ được hệ thống tiếp nhận.
3. Proxy sẽ tự động hóa các thao tác xử lý để nhận câu trả lời từ DeepSeek và trả về cho bạn với tốc độ cao.
4. Cơ chế xếp hàng thông minh bảo vệ luồng dữ liệu, cho phép bạn gửi nhiều yêu cầu đồng thời một cách an toàn mà không bị lỗi.

## 2. Cách Thiết Lập Cookie (Login)

Hệ thống cần tài khoản DeepSeek của bạn để hoạt động. Thay vì nhập Tài khoản/Mật khẩu (có thể bị chặn bởi cơ chế bảo mật), bạn chỉ cần làm theo các bước sau:

**Các bước đăng nhập trực tiếp bằng cửa sổ ẩn:**
1. Mở thư mục `DeepSeek-Headless` trong thư mục cài đặt của bạn.
2. Click đúp vào file `00_login.bat`.
3. Một cửa sổ trình duyệt an toàn sẽ hiện ra, bạn chỉ cần đăng nhập tài khoản DeepSeek của mình.
4. Sau khi đăng nhập thành công, tắt cửa sổ đó đi. Hệ thống đã tự động lưu lại phiên đăng nhập.

> 💡 **Mẹo:** Hệ thống sẽ tự động mã hóa và bảo mật thông tin đăng nhập này. Bạn chỉ cần làm thao tác này 1 lần hoặc khi phiên đăng nhập bị hết hạn (thường là 30-60 ngày).

## 3. Chế Độ Hiển Thị Trình Duyệt (Headless Mode)

Mặc định, Proxy sẽ bật một trình duyệt Chromium thu nhỏ ở góc màn hình để bạn có thể nhìn thấy nó tự động gõ chữ và nhận kết quả (rất hữu ích để xem hệ thống có bị chặn Captcha hay không). 

- Nếu bạn muốn **ẩn hoàn toàn trình duyệt này đi (chạy ngầm 100%)**, bạn hãy mở file **`.env`** và tìm dòng `HEADLESS=false`, đổi thành:
  ```env
  HEADLESS=true
  ```

## 4. Chế Độ Xử Lý Song Song (True Concurrency)

Mặc định hệ thống Proxy chạy qua cơ chế tuần tự an toàn. Tuy nhiên, nếu bạn có nhu cầu truy vấn với cường độ cao, bạn có thể kích hoạt tính năng Đa luồng (Multi-Tab).

- Khi kích hoạt, hệ thống sẽ mở các luồng xử lý độc lập, giúp nhiều ứng dụng có thể lấy câu trả lời cùng lúc mà không phải chờ đợi lẫn nhau.
- Để kích hoạt, bạn mở file **`.env`** và sửa lại dòng sau thành `true`:
  ```env
  HEADLESS_CONCURRENCY=true
  ```

## 4. Các API Endpoints

Hệ thống hỗ trợ chuẩn giao tiếp giống y hệt OpenAI, do đó bạn có thể dễ dàng cắm nó vào bất kỳ công cụ AI nào (như Cline, Cursor, Chatbox...)

- **Base URL chính (Khuyên dùng):** `http://127.0.0.1:3210/v1`
- **Base URL Proxy (Nâng cao):** `http://127.0.0.1:3215/v1` (Nếu gọi trực tiếp, dùng chung `API Key` với cổng 3210 là `GPT_AGENT_TOKEN` trong `.env`)
- **Health Check Endpoint:** `GET /health` hoặc `GET /` (Proxy)
- **Models Endpoint:** `GET /v1/models`
- **Chat Completions Endpoint:** `POST /v1/chat/completions`

**Cấu hình mẫu cho ứng dụng (Cline / VSCode Extensions):**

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

## 5. Xử Lý Sự Cố (Troubleshooting)

- **Lỗi 502 Bad Gateway:** Điều này có nghĩa là phân hệ chạy ngầm đang khởi động chậm hoặc bị chặn bởi tường lửa. Hãy thử khởi động lại ứng dụng.
- **Lỗi Client 401 Unauthorized:** Hãy chắc chắn API Key (Token) trong ứng dụng Client của bạn khớp với biến `GPT_AGENT_TOKEN` trong file `.env`.
- **Hệ thống phản hồi chậm:** Nếu gọi quá nhiều yêu cầu cùng lúc, hãy đảm bảo bạn đã bật tính năng `HEADLESS_CONCURRENCY` trong cấu hình. Thỉnh thoảng, bạn cũng có thể mở Dashboard và nhấn nút Reset để làm mới kết nối.
