# User Workflow - GPT Agent

## Workflow Tự Động (Khuyến nghị)

### Chỉ cần 1 bước:

**Double-click `gpt_agent.exe`**

Tool sẽ tự động:
1. ✅ Verify license
2. ✅ Generate setup files (`.env`, `openapi.yaml`, etc.)
3. ✅ **Tự động start ngrok** (nếu đã cài)
4. ✅ **Tự động update `openapi.yaml`** với ngrok URL
5. ✅ Start server

**Kết quả:**
- Server chạy tại: http://127.0.0.1:3210
- ngrok tunnel active (nếu đã cài ngrok)
- `openapi.yaml` đã được update với ngrok URL
- Sẵn sàng upload vào ChatGPT Actions

## Workflow Manual (Nếu cần)

### Nếu ngrok chưa cài hoặc muốn start riêng:

**Bước 1:** Chạy `gpt_agent.exe`
- Verify license
- Generate setup files
- Start server

**Bước 2:** Start ngrok (nếu chưa tự động start)

**Option A:** Double-click `start_ngrok.bat`
- Tự động start ngrok
- Tự động update `openapi.yaml`

**Option B:** Command line
```bash
ngrok http 3210
python auto_update_ngrok.py
```

## Files Distribution

### Files cần có:

```
dist/
├── gpt_agent.exe          # Main executable (chạy cái này)
├── license.json           # License file (user cung cấp)
├── get_hdid.exe           # Tool để lấy HDID (optional)
├── start_ngrok.bat        # Start ngrok riêng (optional)
└── start_all.bat          # Start tất cả (optional)
```

### Files được generate tự động:

Sau khi chạy `gpt_agent.exe` lần đầu:
```
├── .env                   # Configuration
├── openapi.yaml           # OpenAPI spec (auto-updated với ngrok URL)
├── GPT_INSTRUCTIONS.txt   # Instructions
├── ngrok_config.txt       # ngrok config template
└── SETUP_README.md        # Setup guide
```

## FAQ

### Q: Có cần chạy `start_ngrok.bat` không?

**A:** Không cần. `gpt_agent.exe` tự động start ngrok rồi.

`start_ngrok.bat` chỉ dùng khi:
- Bạn đã chạy server rồi, chỉ muốn start ngrok thêm
- Bạn muốn start ngrok riêng (không qua launcher)

### Q: Ngrok có tự động start không?

**A:** Có, nếu:
- ngrok đã được cài (trong PATH hoặc cùng thư mục)
- Backend server đang chạy

### Q: openapi.yaml có tự động update không?

**A:** Có, tự động update khi:
- ngrok được start (tự động hoặc manual)
- Chạy `auto_update_ngrok.py` hoặc `start_ngrok.bat`

### Q: Làm sao biết ngrok đã start?

**A:** 
- Check ngrok dashboard: http://127.0.0.1:4040
- Check message trong console: "✓ ngrok started"
- Check `openapi.yaml`: URL phải là ngrok URL (không phải placeholder)

## Troubleshooting

### ngrok không tự động start

**Nguyên nhân:**
- ngrok chưa cài
- ngrok không trong PATH

**Giải pháp:**
- Cài ngrok từ https://ngrok.com/download
- Đặt `ngrok.exe` trong PATH hoặc cùng thư mục với `gpt_agent.exe`
- Chạy lại `gpt_agent.exe`

### openapi.yaml không update

**Nguyên nhân:**
- ngrok chưa start
- ngrok cần thời gian initialize

**Giải pháp:**
- Đợi vài giây sau khi ngrok start
- Chạy manual: `python auto_update_ngrok.py`
- Hoặc double-click `start_ngrok.bat`

---

**Tóm lại:** Chỉ cần chạy `gpt_agent.exe` một lần, tất cả sẽ tự động!

