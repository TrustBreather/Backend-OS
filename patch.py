import pathlib

text = pathlib.Path('setup_files.py').read_text(encoding='utf-8')
start = text.find('def create_readme(')
end = text.find('def create_auto_update_ngrok_script(')

new_func = """def create_readme(setup_dir: pathlib.Path, token: str) -> bool:
    '''Create README with setup instructions'''
    try:
        readme_content = f'''---
# Hướng Dẫn Cài Đặt & Sử Dụng BackendOS (Local API)
# Setup & Usage Guide for BackendOS (Local API)

**[VI] BackendOS** hiện tại được đóng gói như một Local Server (Máy chủ cục bộ) đóng vai trò tương tự như một API LLM Backend dành cho các ứng dụng 3rd-party. Bạn có thể gọi vào hệ thống của chúng tôi hệt như cách gọi OpenAI API!
**[EN] BackendOS** is packaged as a Local Server acting as an LLM API Backend for 3rd-party applications. You can call our system just like the OpenAI API!

---

## 1. Các file cấu hình quan trọng / Important Configuration Files

Sau khi xác thực license thành công, chương trình sẽ tự động tạo / After successful license verification, the program will automatically generate:

1. **`.env`** – File cấu hình chứa API token và port / Configuration file containing API token and port.
2. **`ngrok_config.txt`** – Mẫu cấu hình ngrok / ngrok configuration template.
3. **`client_config.json`** - Cấu hình mẫu cho ứng dụng 3rd-party (như OpenClaw) để trỏ vào BackendOS / Sample configuration for 3rd-party apps (like OpenClaw) to point to BackendOS.
4. **`start_ngrok.bat` / `start_all.bat`** - Script tự động khởi chạy và phơi bày API ra public network / Scripts to auto-start and expose the API to the public network.

---

## 2. Hướng dẫn khởi động Server / Server Startup Guide

### Bước 1 / Step 1 — Bật BackendOS Server / Start BackendOS Server

Chạy file **`gpt_agent.exe`** / Run **`gpt_agent.exe`** (Nếu bạn đang đọc file này, server của bạn đã khởi tạo thư mục này thành công / If you're reading this, the server has successfully initialized this directory).

* Server mặc định lắng nghe tại / Default server listening at: **http://127.0.0.1:3210**
* Bạn có thể đổi `PORT` hoặc `HOST` trong file **`.env`** / You can change `PORT` or `HOST` in the **`.env`** file.

---

### Bước 2 / Step 2 — Tích hợp API / API Integration (Cho 3rd-Party App)

Bất kỳ ứng dụng thứ ba nào (như framework AI, Frontend App, CLI tools...) đều có thể kết nối vào BackendOS thông qua HTTP REST API tiêu chuẩn (tương thích OpenAI) / Any 3rd-party application can connect to BackendOS via standard HTTP REST API (OpenAI compatible).

**Ví dụ gọi API / API call example (/v1/chat/completions):**
```bash
curl -X POST http://127.0.0.1:3210/v1/chat/completions \\\\
  -H "Content-Type: application/json" \\\\
  -H "Authorization: Bearer <YOUR_TOKEN_FROM_.ENV_FILE>" \\\\
  -d '{{"model": "backend-os-browser", "messages": [{{"role": "user", "content": "Hello!"}}]}}'
```

---

## 3. Expose API ra Internet (Tùy chọn) / Expose API to Internet (Optional)

Nếu ứng dụng 3rd-party của bạn không chạy cùng trên máy tính này (ví dụ: Chatbot chạy trên Cloud), bạn có thể dùng **ngrok** để expose API / If your 3rd-party app is not running on this machine (e.g., Cloud Chatbot), you can use **ngrok** to expose the API:

1. Double-click file **`start_all.bat`**.
2. Hệ thống sẽ bật cả BackendOS Server và Ngrok Tunnel / The system will start both BackendOS Server and Ngrok Tunnel.
3. Sử dụng URL ngrok cung cấp làm `base_url` cho ứng dụng 3rd-party của bạn / Use the provided ngrok URL as the `base_url` for your 3rd-party application.

---

## 4. API Token (Rất Quan Trọng / Very Important)

Token bảo mật của bạn nằm trong file / Your security token is located in the **`.env`** file:
* Biến / Variable: `GPT_AGENT_TOKEN`

⚠️ **Quy tắc an toàn / Safety Rules:**
* **TUYỆT ĐỐI** không chia sẻ token này ra ngoài / **ABSOLUTELY DO NOT** share this token.
* Bất cứ ai có Token và URL của bạn đều có thể gọi API BackendOS và tiêu tốn tài nguyên hệ thống / Anyone with your Token and URL can call the BackendOS API and consume system resources.
* Nếu nghi ngờ token bị lộ, bạn chỉ cần vào file `.env`, đổi giá trị `GPT_AGENT_TOKEN` thành chuỗi bất kỳ khác, sau đó khởi động lại `gpt_agent.exe` / If you suspect the token is compromised, simply change the `GPT_AGENT_TOKEN` value in `.env` to any random string, then restart `gpt_agent.exe`.

---

## 5. Tài liệu & kiểm tra nhanh / Documentation & Quick Checks

* **Health check:** [http://127.0.0.1:3210/health](http://127.0.0.1:3210/health)
* **ngrok dashboard:** [http://127.0.0.1:4040](http://127.0.0.1:4040) *(khi ngrok đang chạy / when ngrok is running)*
'''
        dest_path = setup_dir / "SETUP_README.md"
        dest_path.write_text(readme_content, encoding='utf-8')
        print(f"[OK] Created SETUP_README.md")
        return True
    except Exception as e:
        print(f"[FAIL] Error creating README: {e}")
        return False

"""

text = text[:start] + new_func + text[end:]
pathlib.Path('setup_files.py').write_text(text, encoding='utf-8')
print('Updated SETUP_README in setup_files.py')
