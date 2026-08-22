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
HEADLESS_CONCURRENCY=false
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
        # "instruction_for_swarm.txt",
        # "instruction_for_worker.txt",
        # "openapi_dispatch_endpoint_only.yaml",
        # "openapi_worker_only1.yaml",
        "client_config.json",
        "mcp_client_config.json",
        # "SWARM_AI_GUIDANCE.md"
    ]
    
    all_ok = True
    for filename in files_to_create:
        try:
            content = read_template_file(filename)
            if content:
                if filename in ["client_config.json", "mcp_client_config.json"] and token:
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

def create_readme_files(setup_dir: pathlib.Path, token: str) -> bool:
    '''Create separate README files with setup instructions'''
    try:
        # 1. README_DEEPSEEK_PROXY.md
        proxy_content = f"""---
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

## 5. Xử Lý Sự Cố (Troubleshooting)

- **Lỗi 502 Bad Gateway:** Điều này có nghĩa là phân hệ chạy ngầm đang khởi động chậm hoặc bị chặn bởi tường lửa. Hãy thử khởi động lại ứng dụng.
- **Hệ thống phản hồi chậm:** Nếu gọi quá nhiều yêu cầu cùng lúc, hãy đảm bảo bạn đã bật tính năng `HEADLESS_CONCURRENCY` trong cấu hình. Thỉnh thoảng, bạn cũng có thể mở Dashboard và nhấn nút Reset để làm mới kết nối.
"""
        (setup_dir / "README_DEEPSEEK_PROXY.md").write_text(proxy_content, encoding='utf-8')
        print(f"[OK] Created README_DEEPSEEK_PROXY.md")

        # 2. README_MCP.md
        mcp_content = f"""---
# Hướng Dẫn Sử Dụng Model Context Protocol (MCP)

Hệ thống cung cấp kết nối MCP (Model Context Protocol) cho phép các IDE AI (như Claude Desktop, Cursor) sử dụng các chức năng (tools) của Backend OS (File System, Run Command, UI Automation) một cách native.

## 1. Cấu hình Endpoint

- **MCP SSE Endpoint:** `http://127.0.0.1:3210/mcp/sse`
- File cấu hình cho Client (`mcp_client_config.json`) đã được tự động sinh ra trong thư mục này với Token an toàn của bạn.

## 2. Cách thiết lập cho Claude Desktop

1. Mở file cấu hình của Claude Desktop (thường ở `%APPDATA%\\Claude\\claude_desktop_config.json` trên Windows hoặc `~/Library/Application Support/Claude/claude_desktop_config.json` trên Mac).
2. Copy nội dung từ file `mcp_client_config.json` vừa được sinh ra và dán vào file cấu hình của Claude Desktop.
3. Khởi động lại Claude Desktop. 

Khi chat với Claude, hệ thống sẽ tự động cung cấp các tool của Backend OS (như đọc file, chạy lệnh terminal) cho Claude.
"""
        (setup_dir / "README_MCP.md").write_text(mcp_content, encoding='utf-8')
        print(f"[OK] Created README_MCP.md")

        # 3. README_BACKENDOS.md
        backendos_content = f"""---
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
"""
        (setup_dir / "README_BACKENDOS.md").write_text(backendos_content, encoding='utf-8')
        print(f"[OK] Created README_BACKENDOS.md")
        
        # Xóa file README cũ nếu tồn tại
        old_readme = setup_dir / "README_HEADLESS.md"
        if old_readme.exists():
            old_readme.unlink()
            
        return True
    except Exception as e:
        print(f"[FAIL] Error creating README files: {e}")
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
echo MCP SSE Endpoint: http://127.0.0.1:3210/mcp/sse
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
    success &= create_readme_files(setup_dir, token)
    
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

