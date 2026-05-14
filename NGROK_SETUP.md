# Hướng dẫn Setup ngrok

## Cài đặt ngrok

1. **Download ngrok:**
   - Truy cập: https://ngrok.com/download
   - Download bản Windows

2. **Cài đặt:**
   - Extract `ngrok.exe` vào một folder trong PATH
   - Hoặc đặt `ngrok.exe` vào cùng thư mục với `gpt_agent.exe`

3. **Get authtoken:**
   - Đăng ký tài khoản tại: https://dashboard.ngrok.com/signup
   - Lấy authtoken tại: https://dashboard.ngrok.com/get-started/your-authtoken
   - Chạy: `ngrok config add-authtoken YOUR_TOKEN`

## Cách sử dụng

### Cách 1: Auto-update (Khuyến nghị)

**Bước 1:** Start backend
```bash
gpt_agent.exe
```

**Bước 2:** Start ngrok (terminal mới)
```bash
ngrok http 3210
```

**Bước 3:** Auto-update openapi.yaml (terminal mới)
```bash
python auto_update_ngrok.py
```

Hoặc dùng batch file:
```bash
start_all.bat
```

### Cách 2: Manual update

**Bước 1:** Start backend
```bash
gpt_agent.exe
```

**Bước 2:** Start ngrok
```bash
ngrok http 3210
```

**Bước 3:** Copy ngrok URL từ ngrok dashboard (http://127.0.0.1:4040)

**Bước 4:** Update openapi.yaml
- Mở file `openapi.yaml`
- Tìm dòng: `- url: https://your-ngrok-url.ngrok-free.dev`
- Thay bằng ngrok URL của bạn

Hoặc chạy script:
```bash
python update_ngrok_url.py
```

## Kiểm tra

1. **Backend running:**
   - Mở: http://127.0.0.1:3210/docs
   - Phải thấy API documentation

2. **ngrok running:**
   - Mở: http://127.0.0.1:4040
   - Phải thấy ngrok dashboard với public URL

3. **openapi.yaml updated:**
   - Mở file `openapi.yaml`
   - Kiểm tra `servers.url` phải là ngrok URL (không phải placeholder)

## Troubleshooting

### ngrok không start

**Lỗi:** "ngrok is not installed"

**Giải pháp:**
- Đảm bảo `ngrok.exe` trong PATH
- Hoặc đặt `ngrok.exe` cùng thư mục với script

### Backend không chạy

**Lỗi:** "Backend server is not running"

**Giải pháp:**
- Chạy `gpt_agent.exe` trước
- Đợi server start (thấy message "Starting server...")

### openapi.yaml không update

**Lỗi:** "ngrok not detected"

**Giải pháp:**
- Đảm bảo ngrok đang chạy
- Đợi vài giây sau khi start ngrok
- Chạy lại `python auto_update_ngrok.py`

## Lưu ý

- **ngrok free plan:** URL thay đổi mỗi lần restart
- **ngrok paid plan:** Có thể dùng reserved domain (URL ổn định)
- **Auto-update:** Chạy `auto_update_ngrok.py` mỗi khi restart ngrok

