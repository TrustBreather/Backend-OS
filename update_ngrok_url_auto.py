"""
Auto-update ngrok URL in openapi.yaml from ngrok API
"""

import requests
import pathlib
import re
import sys

# Fix encoding
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except:
        pass

def get_ngrok_url():
    """Get public HTTPS URL from ngrok API."""
    try:
        r = requests.get("http://127.0.0.1:4040/api/tunnels", timeout=2)
        if r.status_code == 200:
            data = r.json()
            tunnels = data.get("tunnels", [])
            https_tunnels = [t for t in tunnels if t.get("proto") == "https"]
            
            if https_tunnels:
                return https_tunnels[0].get("public_url")
            else:
                print("[ERROR] Không tìm thấy HTTPS tunnel trong ngrok")
                return None
        else:
            print(f"[ERROR] ngrok API trả status {r.status_code}")
            return None
    except requests.exceptions.ConnectionError:
        print("[ERROR] ngrok không chạy hoặc không truy cập được http://127.0.0.1:4040")
        print("   → Chạy: start_ngrok.bat hoặc ngrok http 3210")
        return None
    except Exception as e:
        print(f"[ERROR] Lỗi: {e}")
        return None

def update_openapi_yaml(new_url):
    """Update server URL in openapi.yaml."""
    yaml_path = pathlib.Path("openapi.yaml")
    
    if not yaml_path.exists():
        print("[ERROR] File openapi.yaml không tồn tại")
        return False
    
    content = yaml_path.read_text(encoding="utf-8")
    
    # Replace server URL
    # Pattern: servers:\n  - url: <old_url>
    pattern = r'(servers:\s*\n\s*-\s*url:\s*)(.+)'
    
    def replace_url(match):
        return match.group(1) + new_url
    
    new_content = re.sub(pattern, replace_url, content)
    
    if new_content == content:
        print("[WARNING] Không tìm thấy server URL để thay thế")
        return False
    
    # Backup: write current content to backup file BEFORE modifying
    backup_path = yaml_path.with_suffix(".yaml.backup")
    backup_path.write_text(content, encoding="utf-8")
    print(f"[OK] Backup created: {backup_path}")
    
    # Write new content
    yaml_path.write_text(new_content, encoding="utf-8")
    
    return True

def main():
    print("=" * 60)
    print("Auto-update ngrok URL in openapi.yaml")
    print("=" * 60)
    print()
    
    # Get ngrok URL
    print("Đang lấy ngrok URL...")
    ngrok_url = get_ngrok_url()
    
    if not ngrok_url:
        print("\n[ERROR] Không thể lấy ngrok URL")
        print("\nHãy:")
        print("  1. Start ngrok: start_ngrok.bat")
        print("  2. Hoặc nhập URL thủ công:")
        manual_url = input("  Nhập ngrok HTTPS URL: ").strip()
        if manual_url:
            ngrok_url = manual_url
        else:
            print("  Hủy bỏ.")
            return
    
    print(f"[OK] Ngrok URL: {ngrok_url}")
    print()
    
    # Update openapi.yaml
    print("Đang update openapi.yaml...")
    if update_openapi_yaml(ngrok_url):
        print(f"[OK] Đã update openapi.yaml với URL: {ngrok_url}")
        print()
        print("Next steps:")
        print("  1. Refresh ChatGPT Actions schema")
        print("  2. Test với endpoint /health")
    else:
        print("[ERROR] Không thể update openapi.yaml")
        print("   → Kiểm tra file openapi.yaml có đúng format không")

if __name__ == "__main__":
    main()

