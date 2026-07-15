"""
Generate setup files after successful authentication
"""
import os
import sys
import json
import pathlib
import secrets
import string
import shutil
from typing import Optional

def generate_token(length: int = 64) -> str:
    """Generate secure random token"""
    alphabet = string.ascii_letters + string.digits + "-_"
    return ''.join(secrets.choice(alphabet) for _ in range(length))

def get_setup_dir() -> pathlib.Path:
    """Get directory for setup files (same directory as exe or script)"""
    if getattr(sys, 'frozen', False):
        # Running as exe - use exe directory
        base_dir = pathlib.Path(sys.executable).parent.resolve()
    else:
        # Running as script - use script directory
        base_dir = pathlib.Path(__file__).parent.resolve()
    return base_dir

def read_template_file(filename: str) -> Optional[str]:
    """Read template file from source"""
    if getattr(sys, 'frozen', False):
        # Running as exe - try to read from bundled data
        try:
            # PyInstaller creates a temp folder and stores path in _MEIPASS
            base_dir = pathlib.Path(sys._MEIPASS)
            template_path = base_dir / filename
            if template_path.exists():
                return template_path.read_text(encoding='utf-8')
        except Exception:
            pass
        
        # Fallback: try exe directory
        base_dir = pathlib.Path(sys.executable).parent
    else:
        # Running as script
        base_dir = pathlib.Path(__file__).parent
    
    template_path = base_dir / filename
    if template_path.exists():
        return template_path.read_text(encoding='utf-8')
    return None

def create_env_file(setup_dir: pathlib.Path, token: str) -> bool:
    """Create .env file with token"""
    try:
        env_path = setup_dir / ".env"
        if env_path.exists():
            print(f"[INFO] .env file already exists, skipping creation to preserve config.")
            return True
            
        env_content = f"""# GPT Agent Configuration
# Generated automatically after license verification

# API Token (keep this secret!)
GPT_AGENT_TOKEN={token}

# Server Configuration
HOST=127.0.0.1
PORT=3210
RELOAD=false
"""
        env_path.write_text(env_content, encoding='utf-8')
        print(f"[OK] Created .env file: {env_path}")
        return True
    except Exception as e:
        print(f"[FAIL] Error creating .env file: {e}")
        return False



def create_instructions_file(setup_dir: pathlib.Path, token: str = "") -> bool:
    """Create instruction files and other setup manifests"""
    # Create instruction files and manifests
    files_to_create = [
        "instruction_for_swarm.txt",
        "instruction_for_worker.txt",
        "openapi_dispatch_endpoint_only.yaml",
        "openapi_worker_only1.yaml",
        "openclaw.json",
        "SWARM_AI_GUIDANCE.md"
    ]
    
    all_ok = True
    for filename in files_to_create:
        try:
            content = read_template_file(filename)
            if content:
                if filename == "openclaw.json" and token:
                    # Replace YOUR_TOKEN with the actual generated token
                    content = content.replace("YOUR_TOKEN", token)
                
                dest_path = setup_dir / filename
                if not dest_path.exists():
                    dest_path.write_text(content, encoding='utf-8')
                    print(f"[OK] Created {filename}")
                else:
                    print(f"[INFO] {filename} already exists, skipping creation.")
            else:
                # If template missing, maybe create empty or skip
                print(f"[WARN] Template for {filename} not found.")
                # We do not fail the setup if just a template is missing
        except Exception as e:
            print(f"[FAIL] Error creating {filename}: {e}")
            all_ok = False
    return all_ok

# Note: public_key.pem is not needed - public key is embedded in exe

def create_ngrok_config(setup_dir: pathlib.Path) -> bool:
    """Create ngrok configuration template"""
    try:
        ngrok_config = """# ngrok Configuration
  # Place this file in your ngrok config directory (usually %USERPROFILE%\\AppData\\Local\\ngrok\\ngrok.yml)
# Or use ngrok command line: ngrok config add-authtoken YOUR_TOKEN

# Example ngrok.yml:
# authtoken: YOUR_NGROK_AUTHTOKEN
# tunnels:
#   gpt-agent:
#     proto: http
#     addr: 3210
#     inspect: false
"""
        
        ngrok_path = setup_dir / "ngrok_config.txt"
        ngrok_path.write_text(ngrok_config, encoding='utf-8')
        print(f"[OK] Created ngrok_config.txt: {ngrok_path}")
        return True
    except Exception as e:
        print(f"[FAIL] Error creating ngrok_config.txt: {e}")
        return False

def create_readme(setup_dir: pathlib.Path, token: str) -> bool:
    """Create README with setup instructions"""
    try:
        readme_content = f"""
---

# Hướng Dẫn Cài Đặt & Sử Dụng GPT Agent

## 1) Các file được tạo sau khi xác thực license

Sau khi xác thực license thành công, chương trình sẽ tự động tạo:

1. **`.env`** – File cấu hình chứa API token và các biến môi trường
2. **`openapi*.yaml`** – OpenAPI spec dùng cho **ChatGPT Actions** *(URL sẽ tự cập nhật khi ngrok chạy)*
3. **`instruction*.txt`** – Instructions dùng cho GPT Controller/Hub
4. **`ngrok_config.txt`** – Mẫu cấu hình ngrok

---

## 2) Các file batch (giúp khởi động nhanh)

Nếu trong cùng thư mục với `gpt_agent.exe` có các file sau:

* **`start_ngrok.bat`** – Chạy ngrok và tự cập nhật URL vào `openapi*.yaml`
* **`start_all.bat`** – Chạy cả server và ngrok cùng lúc (mỗi cái ở một cửa sổ riêng)

---

## 3) Hướng dẫn sử dụng

### Bước 1 — Khởi động server

Chạy `gpt_agent.exe` *(nếu bạn đang đọc file này thì thường server đã chạy sẵn)*.

* Server mặc định chạy tại: **[http://127.0.0.1:3210](http://127.0.0.1:3210)**
* Có thể đổi port trong file **`.env`**

---

### Bước 2 — Chạy ngrok (khi cần expose ra Internet)

#### Cách 1: Dùng batch file (khuyến nghị)

* Double-click **`start_ngrok.bat`**
* Script sẽ tự:

  * Mở tunnel ngrok
  * Cập nhật URL mới vào:

    * `openapi_dispatch_endpoint_only.yaml`
    * `openapi_worker_only1.yaml`

#### Cách 2: Chạy server + ngrok cùng lúc

* Double-click **`start_all.bat`**
* Mở 2 cửa sổ riêng cho server và ngrok, đồng thời auto update YAML

#### Cách 3: Chạy thủ công

```bash
# Terminal 1
ngrok http 3210

# Terminal 2
python auto_update_ngrok.py
```

#### Cài ngrok (nếu chưa có)

1. Tải tại: [https://ngrok.com/download](https://ngrok.com/download)
2. Lấy authtoken tại: [https://dashboard.ngrok.com/get-started/your-authtoken](https://dashboard.ngrok.com/get-started/your-authtoken)
3. Làm theo hướng dẫn trên dashboard ngrok để cấu hình authtoken

---

### Bước 3 — Cấu hình ChatGPT Actions

1. Mở phần **Actions** trong trang cấu hình GPT
2. Upload **một trong hai** file:

   * `openapi_dispatch_endpoint_only.yaml` *(dành cho Hub/Dispatch)*
   * `openapi_worker_only1.yaml` *(dành cho Worker)*
3. Nhập token xác thực lấy từ file `.env` (biến `GPT_AGENT_TOKEN`)

⚠️ **TUYỆT ĐỐI không chia sẻ `GPT_AGENT_TOKEN` cho bất kỳ ai.**

---

## 4) Tự động cập nhật URL ngrok

OpenAPI YAML sẽ tự cập nhật URL khi bạn dùng một trong các cách sau:

* `start_ngrok.bat`
* `start_all.bat`
* `auto_update_ngrok.py` *(theo dõi và cập nhật URL tự động)*

---

## 5) API Token (rất quan trọng)

Token nằm trong file `.env`:

* Biến: `GPT_AGENT_TOKEN`

⚠️ Quy tắc an toàn:

* Không chia sẻ token
* Không commit `.env` lên git
* Nếu token bị lộ → đổi token ngay trong `.env`

Bạn có thể đổi token thành chuỗi bất kỳ, miễn là đủ khó đoán.

---

## 6) Tài liệu & kiểm tra nhanh

* **Health check:** [http://127.0.0.1:3210/health](http://127.0.0.1:3210/health)
* **ngrok dashboard:** [http://127.0.0.1:4040](http://127.0.0.1:4040) *(khi ngrok đang chạy)*

---

## 7) Xử lý sự cố thường gặp

### Server không khởi động

* Port **3210** có bị chiếm không?
* Xem log trong console
* Kiểm tra file `.env` có tồn tại và đúng định dạng

### ngrok không hoạt động

* Đã cài ngrok chưa?
* Đã cấu hình authtoken chưa?
* Mở ngrok dashboard: [http://127.0.0.1:4040](http://127.0.0.1:4040) để kiểm tra tunnel

### OpenAPI YAML không được cập nhật URL

* Chạy thủ công: `python auto_update_ngrok.py`
* Hoặc lấy URL trong ngrok dashboard và cập nhật thủ công trong file YAML

---

## 8) Hỗ trợ

Khi cần hỗ trợ, vui lòng chuẩn bị:

* Thông báo lỗi (log/console)
* Machine ID (nếu có)
* Vị trí file license

---

---

# Hướng Dẫn Tạo ChatGPT Action (GPT Agent Controller)

Sau khi server + ngrok chạy ổn, bạn tạo **Custom GPT** và cấu hình **Actions** để ChatGPT gọi API.

---

## Bước 4 — Tạo Custom GPT và điền thông tin

### 4.1 Tạo Custom GPT

1. Mở ChatGPT
2. Vào **Explore GPTs** (chatgpt.com/gpts)
3. Chọn **Create**
4. Chuyển sang tab **Configure**

### 4.2 Thông tin cơ bản (gợi ý)

* **Name:** `GPT Agent Controller`
* **Description:** `GPT dùng để điều khiển GPT Agent server qua API.`

### 4.3 Dán Instructions (System Prompt)

1. Mở file `instruction_for_swarm.txt` *(dành cho Hub điều phối worker)*
2. Copy toàn bộ nội dung
3. Paste vào ô **Instructions** trong tab Configure

---

## Bước 5 — Cấu hình Actions (quan trọng)

### 5.1 Mở phần Actions

Trong **Configure**, kéo xuống:
**Actions → Add actions**

### 5.2 Dán/import OpenAPI YAML

Chọn 1 trong 2 file:

* `openapi_dispatch_endpoint_only.yaml` → Hub/Dispatch
* `openapi_worker_only1.yaml` → Worker

### 5.3 Kiểm tra server URL trong YAML

Sau khi import, xem mục **Servers**:

* Nếu dùng ngrok: `https://xxxxx.ngrok-free.app`

⚠️ URL sai → GPT không gọi được API.

---

## Bước 6 — Authentication (API Token)

### 6.1 Lấy token trong `.env`

```env
GPT_AGENT_TOKEN=xxxxxx
```

### 6.2 Nhập vào Action

Chọn **API Key**, rồi nhập:

* **Key Name:** `Authorization`
* **Value:** `Bearer <TOKEN>`

Ví dụ:

```
Bearer abcdef123456
```

⚠️ Thiếu chữ `Bearer` → dễ bị **401 Unauthorized**.

---

## Bước 7 — Test Action trong ChatGPT

1. **Save**
2. Mở GPT vừa tạo và thử gọi action

**Lưu ý:** Khi tunnel đổi URL → chạy lại `start_ngrok.bat` để cập nhật YAML.

---

## Bước 8 — Checklist khi bị lỗi

### 8.3 Token đúng chưa?

Sai token thường gây:

* `401 Unauthorized`

### 8.4 YAML đúng endpoint chưa?

Mở YAML kiểm tra:

```yaml
servers:
  - url: https://xxxx.ngrok-free.app
```

Sai URL → sửa thủ công hoặc chạy script auto update.

---

## Lưu ý khi Publish GPT

* Publish GPT → người khác có thể dùng Actions
* Nhưng họ **không có token** trong `.env` → request sẽ fail
* Muốn chia sẻ thật → cần cơ chế token riêng / token theo user

⚠️ Không nên publish nếu đang dùng token cá nhân.

---

---

# Vận hành Hub/Worker bằng Extension Bus

## 4.1 Cài extension “extension bus”

1. Chrome → `chrome://extensions`
2. Bật **Developer mode**
3. **Load unpacked**
4. Chọn thư mục unpacked tên **`extension bus`**
5. (Tuỳ chọn) Pin extension để dễ mở Dashboard

## 4.2 Mở Dashboard

1. Click icon **extension bus**
2. Mở **Dashboard / Registry**

## 4.3 Thiết lập tab HUB (tab ChatGPT có Dispatch Action)

1. Mở **1 tab ChatGPT** và chọn đúng **GPT Hub**
   *(Custom GPT đã cấu hình Actions = `openapi_dispatch_endpoint_only.yaml`)*
2. Quay lại Dashboard → chọn đúng tab đó trong danh sách
3. Ở phần **Set**:

   * Chọn **Action/GPT = tab Hub**
   * Bấm **Set as Hub**

## 4.4 Thiết lập các tab WORKER (tab ChatGPT có Worker Action)

Lặp lại cho từng worker:

1. Mở tab ChatGPT mới và chọn đúng **GPT Worker**
   *(Custom GPT đã cấu hình Actions = `openapi_worker_only1.yaml` hoặc worker tương ứng)*
2. Quay lại Dashboard → chọn đúng tab worker
3. Bấm **Connect**
4. Điền metadata (tuỳ chọn nhưng nên có):

   * `label` *(optional)*
   * `role` *(bắt buộc)*
   * `skills/capabilities` *(tuỳ chọn)*
5. Bấm **Connect**

## 4.5 Giao việc qua HUB (Inject Draft + Focus)

1. Trên Dashboard → bấm **Inject Draft + Focus**
2. Chuyển sang tab Hub → nhập lệnh
3. Hub sẽ điều phối xuống worker theo `skills/metadata`

---
"""
        
        readme_path = setup_dir / "SETUP_README.md"
        readme_path.write_text(readme_content, encoding='utf-8')
        print(f"[OK] Created SETUP_README.md: {readme_path}")
        return True
    except Exception as e:
        print(f"[FAIL] Error creating SETUP_README.md: {e}")
        return False

def create_auto_update_ngrok_script(setup_dir: pathlib.Path) -> bool:
    """Create auto_update_ngrok.py script (fallback if exe not available)"""
    try:
        script_path = setup_dir / "auto_update_ngrok.py"
        
        # Check if exe already exists (preferred)
        exe_path = setup_dir / "auto_update_ngrok.exe"
        if exe_path.exists():
            print(f"[OK] auto_update_ngrok.exe already exists, skipping Python script")
            return True
        
        # Try to read from source file first (when running as script)
        if not getattr(sys, 'frozen', False):
            source_file = pathlib.Path(__file__).parent / "auto_update_ngrok.py"
            if source_file.exists():
                try:
                    script_content = source_file.read_text(encoding='utf-8')
                    script_path.write_text(script_content, encoding='utf-8')
                    print(f"[OK] Created auto_update_ngrok.py (fallback): {script_path}")
                    return True
                except Exception as e:
                    print(f"[WARN] Could not read source file, creating from template: {e}")
        else:
            # Running as exe - try to read from bundled data
            try:
                bundled_file = pathlib.Path(sys._MEIPASS) / "auto_update_ngrok.py"
                if bundled_file.exists():
                    script_content = bundled_file.read_text(encoding='utf-8')
                    script_path.write_text(script_content, encoding='utf-8')
                    print(f"[OK] Created auto_update_ngrok.py (fallback): {script_path}")
                    return True
            except Exception:
                pass
        
        # Fallback: create from template (if source file not found)
        script_content = '''#!/usr/bin/env python3
"""
Auto-update ngrok URL in OpenAPI files when ngrok starts
Monitors ngrok API and updates openapi_dispatch_endpoint_only.yaml and openapi_worker_only1.yaml automatically
"""
import json
import re
import sys
import time
import pathlib
from pathlib import Path

try:
    import requests
except ImportError:
    print("ERROR: requests library not found. Install with: pip install requests")
    sys.exit(1)

NGROK_API = "http://127.0.0.1:4040/api/tunnels"
POLL_INTERVAL = 5  # Check every 5 seconds
MAX_RETRIES = 12  # Try for 1 minute (12 * 5s)

def get_setup_dir() -> Path:
    """Get directory containing OpenAPI files (same directory as exe or batch file)"""
    if getattr(sys, 'frozen', False):
        # Running as exe - use exe directory
        return Path(sys.executable).parent.resolve()
    else:
        # Running as script - try to find files in script directory first
        script_dir = Path(__file__).parent.resolve()
        if (script_dir / "openapi_dispatch_endpoint_only.yaml").exists():
            return script_dir
        
        # Fallback: try current working directory (for batch files in same dir)
        cwd = Path.cwd().resolve()
        if (cwd / "openapi_dispatch_endpoint_only.yaml").exists():
            return cwd
        
        # Fallback: use script directory
        return Path(__file__).parent.resolve()

def get_ngrok_url():
    """Get public HTTPS URL from ngrok API."""
    try:
        resp = requests.get(NGROK_API, timeout=2)
        resp.raise_for_status()
        data = resp.json()
        
        # Find HTTPS tunnel
        for tunnel in data.get("tunnels", []):
            if tunnel.get("proto") == "https":
                return tunnel.get("public_url")
        
        # Fallback: any tunnel
        if data.get("tunnels"):
            return data["tunnels"][0].get("public_url")
        
        return None
    except requests.exceptions.RequestException:
        return None
    except Exception:
        return None

def update_openapi(url: str, openapi_path: Path) -> bool:
    """Update openapi file with new ngrok URL."""
    if not openapi_path.exists():
        print(f"WARNING: {openapi_path.name} not found, skipping update")
        return False
    
    try:
        content = openapi_path.read_text(encoding="utf-8")
        original_content = content
        
        # Debug
        print(f"Updating {openapi_path.name}...")
        
        # Pattern: Match any line with "- url:" followed by http(s) URL
        # IMPORTANT: Use raw string to avoid escape sequence warnings
        pattern = r'(\\s*-\\s+url:\\s+)(https?://[^\\s\\n#]+)'
        
        # Use subn to count replacements
        new_content, n_replacements = re.subn(pattern, rf'\\1{url}', content, flags=re.MULTILINE)
        
        if n_replacements == 0:
            print(f"[WARN] Could not find URL pattern to replace in {openapi_path.name}")
            return False
        
        if new_content == original_content:
            print(f"[OK] {openapi_path.name} already has correct ngrok URL")
            return True
        
        # Pattern matched and content changed - write the update
        openapi_path.write_text(new_content, encoding="utf-8")
        print(f"[OK] Updated {openapi_path.name} with ngrok URL: {url}")
        return True
    except Exception as e:
        print(f"ERROR: Failed to update {openapi_path.name}: {e}")
        return False

def wait_for_ngrok_and_update():
    """Wait for ngrok to start and update OpenAPI files"""
    setup_dir = get_setup_dir()
    
    files_to_update = [
        setup_dir / "openapi_dispatch_endpoint_only.yaml",
        setup_dir / "openapi_worker_only1.yaml"
    ]
    
    # Log file paths for debugging
    log_file = setup_dir / "ngrok_update.log"
    
    def log(msg):
        """Log message to both console and file"""
        try:
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} - {msg}\\n")
        except:
            pass
        print(msg)
    
    log(f"Starting ngrok auto-update...")
    log(f"Setup directory: {setup_dir}")
    log(f"Monitoring: {NGROK_API}")
    
    last_url = None
    
    for attempt in range(MAX_RETRIES):
        url = get_ngrok_url()
        
        if url:
            if url != last_url:
                log(f"Found ngrok URL: {url}")
                
                any_success = False
                for file_path in files_to_update:
                    if update_openapi(url, file_path):
                        any_success = True
                
                if any_success:
                    log("[OK] Auto-update finished")
                    return True
                else:
                    log(f"[WARN] Failed to update any files (attempt {attempt + 1})")
                
                last_url = url
            else:
                # Same URL as last time - check if files are already correct
                all_correct = True
                for file_path in files_to_update:
                    if not update_openapi(url, file_path):
                        all_correct = False
                
                if all_correct:
                    log(f"[OK] All files up-to-date")
                    return True
                
                time.sleep(POLL_INTERVAL)
        else:
            if attempt == 0:
                log("ngrok not detected yet, waiting...")
            elif attempt % 3 == 0:  # Log every 3 attempts
                log(f"Still waiting for ngrok... (attempt {attempt + 1}/{MAX_RETRIES})")
            time.sleep(POLL_INTERVAL)
    
    log(f"[WARN] ngrok not detected after {MAX_RETRIES * POLL_INTERVAL} seconds")
    return False

def main():
    """Main function"""
    if wait_for_ngrok_and_update():
        print("\\n[OK] Auto-update completed")
    else:
        print("\\n[WARN] Auto-update incomplete (ngrok may not be running)")
        print("   You can run this script manually when ngrok is ready")

if __name__ == "__main__":
    main()
'''
        script_path.write_text(script_content, encoding='utf-8')
        print(f"[OK] Created auto_update_ngrok.py: {script_path}")
        return True
    except Exception as e:
        print(f"[FAIL] Error creating auto_update_ngrok.py: {e}")
        return False

def create_batch_files(setup_dir: pathlib.Path) -> bool:
    """Create batch files for starting ngrok"""
    try:
        # start_ngrok.bat
        start_ngrok_content = """@echo off
REM Start ngrok tunnel for GPT Agent and auto-update openapi.yaml
cd /d "%~dp0"

REM Read PORT from .env
set PORT=3210
if exist .env (
    for /f "tokens=1,2 delims==" %%a in (.env) do (
        if "%%a"=="PORT" set PORT=%%b
    )
)

REM Check if ngrok is available (silent check)
ngrok version >nul 2>&1
if errorlevel 1 (
    echo ERROR: ngrok is not installed or not in PATH
    echo Please install ngrok from https://ngrok.com/download
    pause
    exit /b 1
)

REM Stop any existing ngrok processes silently
tasklist /FI "IMAGENAME eq ngrok.exe" 2>nul | find /I /N "ngrok.exe">nul
if "%ERRORLEVEL%"=="0" (
    taskkill /IM ngrok.exe /F >nul 2>&1
    timeout /t 2 /nobreak >nul
)

REM Start ngrok tunnel in new window immediately
echo Starting ngrok on port %PORT%...
start "ngrok Tunnel" cmd /k "ngrok http %PORT%"

REM Wait a bit for ngrok to initialize
timeout /t 8 /nobreak >nul

REM Auto-update OpenAPI files (prefer exe, fallback to Python script)
if exist "auto_update_ngrok.exe" (
    auto_update_ngrok.exe
) else if exist "auto_update_ngrok.py" (
    python auto_update_ngrok.py
) else (
    echo WARNING: auto_update_ngrok.exe or auto_update_ngrok.py not found
    echo Please update openapi.yaml manually with ngrok URL
)

exit
"""
        
        # start_all.bat - Simple launcher for gpt_agent.exe and start_ngrok.bat
        start_all_content = """@echo off
REM Start GPT Agent and ngrok (launcher)
echo ========================================
echo Starting GPT Agent with ngrok
echo ========================================
echo.

cd /d "%~dp0"

REM Read PORT from .env
set PORT=3210
if exist .env (
    for /f "tokens=1,2 delims==" %%a in (.env) do (
        if "%%a"=="PORT" set PORT=%%b
    )
)

REM Check if ngrok is available
ngrok version >nul 2>&1
if errorlevel 1 (
    echo ERROR: ngrok is not installed or not in PATH
    echo.
    echo Please install ngrok:
    echo 1. Download from https://ngrok.com/download
    echo 2. Extract ngrok.exe to a folder in PATH
    echo 3. Or place ngrok.exe in this directory
    echo.
    pause
    exit /b 1
)

REM Stop any existing processes to avoid conflicts
tasklist /FI "IMAGENAME eq gpt_agent.exe" 2>nul | find /I /N "gpt_agent.exe">nul
if "%ERRORLEVEL%"=="0" (
    echo Stopping existing gpt_agent.exe...
    taskkill /IM gpt_agent.exe /F >nul 2>&1
    timeout /t 1 /nobreak >nul
)

tasklist /FI "IMAGENAME eq ngrok.exe" 2>nul | find /I /N "ngrok.exe">nul
if "%ERRORLEVEL%"=="0" (
    echo Stopping existing ngrok...
    taskkill /IM ngrok.exe /F >nul 2>&1
    timeout /t 1 /nobreak >nul
)

REM Start backend in minimized window
echo Starting backend server on port %PORT%...
start /min "GPT Agent Backend" cmd /k "gpt_agent.exe"

REM Wait a bit for server to start
timeout /t 5 /nobreak >nul

REM Start ngrok in minimized window
echo Starting ngrok tunnel on port %PORT%...
start /min "ngrok Tunnel" cmd /k "ngrok http %PORT%"

REM Wait a bit for ngrok to initialize
timeout /t 3 /nobreak >nul

REM Auto-update OpenAPI files (prefer exe, fallback to Python script)
echo.
echo Updating OpenAPI files with ngrok URL...
if exist "auto_update_ngrok.exe" (
    auto_update_ngrok.exe
) else if exist "auto_update_ngrok.py" (
    python auto_update_ngrok.py
) else (
    echo WARNING: auto_update_ngrok.exe or auto_update_ngrok.py not found
    echo Please update OpenAPI files manually with ngrok URL
)

echo.
echo ========================================
echo Both services started!
echo ========================================
echo.
echo Backend: http://127.0.0.1:3210
echo ngrok: Check the ngrok window for public URL
echo OpenAPI files: Auto-updated with ngrok URL
echo.
echo Services are running in minimized windows.
echo To stop services, close the minimized windows or run:
echo   taskkill /IM gpt_agent.exe /F
echo   taskkill /IM ngrok.exe /F
echo.
echo Closing this window in 3 seconds...
timeout /t 3 /nobreak >nul
"""
        
        # Write batch files
        start_ngrok_path = setup_dir / "start_ngrok.bat"
        start_all_path = setup_dir / "start_all.bat"
        
        start_ngrok_path.write_text(start_ngrok_content, encoding='utf-8')
        start_all_path.write_text(start_all_content, encoding='utf-8')
        
        print(f"[OK] Created start_ngrok.bat: {start_ngrok_path}")
        print(f"[OK] Created start_all.bat: {start_all_path}")
        return True
    except Exception as e:
        print(f"[FAIL] Error creating batch files: {e}")
        return False

def extract_extension_bus(setup_dir: pathlib.Path) -> bool:
    """Extract 'extension bus' from bundled data to setup directory"""
    try:
        dest_path = setup_dir / "extension bus"
        if dest_path.exists():
            print(f"[INFO] 'extension bus' directory already exists, skipping extraction.")
            return True
        
        # Determine source path
        if getattr(sys, 'frozen', False):
            # Running as exe - use bundled data
            source_path = pathlib.Path(sys._MEIPASS) / "extension bus"
        else:
            # Running as script
            source_path = pathlib.Path(__file__).parent / "extension bus"
            
        if source_path.exists():
            shutil.copytree(source_path, dest_path)
            print(f"[OK] Extracted 'extension bus' to: {dest_path}")
            return True
        else:
            print(f"[WARN] 'extension bus' source not found at: {source_path}")
            return False
            
    except Exception as e:
        print(f"[FAIL] Error extracting 'extension bus': {e}")
        return False

def setup_all_files() -> bool:
    """Generate all setup files"""
    print("=" * 60)
    print("Generating Setup Files")
    print("=" * 60)
    print()
    
    setup_dir = get_setup_dir()
    print(f"Setup directory: {setup_dir}")
    print()
    
    # Generate token
    token = generate_token(64)
    print(f"Generated API token: {token[:20]}...")
    print()
    
    # Create files
    success = True
    success &= create_env_file(setup_dir, token)
    # create_openapi_yaml removed
    success &= create_instructions_file(setup_dir, token)
    # Note: public_key.pem not needed - public key is embedded in exe
    success &= create_ngrok_config(setup_dir)
    success &= create_readme(setup_dir, token)
    
    # Create batch files
    success &= create_batch_files(setup_dir)
    
    # Create auto_update_ngrok.py script
    success &= create_auto_update_ngrok_script(setup_dir)
    
    # Extract extension bus (non-blocking — server works without it)
    ext_ok = extract_extension_bus(setup_dir)
    if not ext_ok:
        print("[INFO] Extension bus sẽ không có trong dist lần này.")
        print("[INFO] Để cài thủ công: load unpacked từ Chrome_Extension repo vào Chrome.")
        # Không set success = False — server vẫn chạy được không cần extension
    
    print()
    if success:
        print("=" * 60)
        print("[OK] All setup files created successfully!")
        print("=" * 60)
        return True
    else:
        print("=" * 60)
        print("[FAIL] Some files failed to create")
        print("=" * 60)
        return False

if __name__ == "__main__":
    success = setup_all_files()
    sys.exit(0 if success else 1)

