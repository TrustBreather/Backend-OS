# Quick Start Guide - GPT Agent Executable

## Cho Người Dùng

### Bước 1: Nhận Files

Bạn cần 2 files:
1. **gpt_agent.exe** - File chạy chính
2. **license.json** - File license (từ support, generate từ license generator tool)

### Bước 2: Đặt Files

Đặt cả 2 files vào cùng một thư mục, ví dụ:
```
C:\GPTAgent\
├── gpt_agent.exe
└── license.json
```

**Note:** License file phải là `license.json` format.

### Bước 3: Chạy

Double-click `gpt_agent.exe` hoặc chạy từ command line:
```bash
gpt_agent.exe
```

### Bước 4: Lần Đầu Chạy

Lần đầu chạy, chương trình sẽ:
1. ✅ Verify license
2. ✅ Tạo các file cần thiết:
   - `.env` - Configuration
   - `openapi.yaml` - OpenAPI spec
   - `GPT_INSTRUCTIONS.txt` - Instructions
   - `ngrok_config.txt` - ngrok config
   
   **Note:** Public key is embedded in the executable, no separate file needed.
3. ✅ Start server tại http://127.0.0.1:3210

### Bước 5: Start ngrok (Nếu cần expose ra internet)

**Sau khi server đã start**, start ngrok riêng:

**Option 1:** Double-click `start_ngrok.bat` (Khuyến nghị)
- Tự động start ngrok
- Tự động update `openapi.yaml` với ngrok URL

**Option 2:** Command line
```bash
ngrok http 3210
python auto_update_ngrok.py
```

**Option 3:** Start cả 2 cùng lúc
```bash
start_all.bat
```

### Bước 6: Sử dụng

Server sẽ chạy tại: `http://127.0.0.1:3210`

- **API Docs:** http://127.0.0.1:3210/docs
- **Health Check:** http://127.0.0.1:3210/health
- **ngrok Dashboard:** http://127.0.0.1:4040 (khi ngrok đang chạy)

## Configure ChatGPT Actions

1. Mở ChatGPT Actions settings
2. Upload file `openapi.yaml`
3. Set authentication token (lấy từ file `.env`)

## Troubleshooting

### "License file not found"
- Đảm bảo `license.json` ở cùng thư mục với `gpt_agent.exe`

### "Invalid license signature"
- License file không hợp lệ
- Contact support để lấy license mới

### "Port 3210 already in use"
- Port đã bị chiếm bởi ứng dụng khác
- Đổi port trong file `.env`: `PORT=3211`

### Server không start
- Kiểm tra file `.env` có tồn tại
- Check firewall settings
- Review error messages trong console

## Files Generated

Sau lần đầu chạy, các file sau sẽ được tạo:

- **.env** - Chứa API token (KEEP SECRET!)
- **openapi.yaml** - OpenAPI specification
- **GPT_INSTRUCTIONS.txt** - Instructions cho GPT
- **ngrok_config.txt** - ngrok config template
- **SETUP_README.md** - Setup instructions

## Support

Nếu gặp vấn đề:
1. Check error messages trong console
2. Review `SETUP_README.md`
3. Contact support với:
   - Error message
   - Machine ID (nếu có)
   - License file location

