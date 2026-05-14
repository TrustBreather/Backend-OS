"""
Script để generate token và tạo/update file .env
"""

import secrets
import pathlib
import os
import sys

# Fix encoding for Windows console
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except:
        pass

def generate_token(length=32):
    """Generate a secure random token."""
    return secrets.token_urlsafe(length)

def create_or_update_env(token=None):
    """Create or update .env file with token."""
    env_path = pathlib.Path(".env")
    
    if token is None:
        token = generate_token()
    
    # Read existing .env if exists
    existing_vars = {}
    if env_path.exists():
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    existing_vars[key.strip()] = value.strip()
    
    # Update GPT_AGENT_TOKEN
    existing_vars["GPT_AGENT_TOKEN"] = token
    
    # Write .env file
    with open(env_path, "w", encoding="utf-8") as f:
        f.write("# Local GPT Agent Configuration\n")
        f.write("# Auto-generated token - DO NOT commit this file\n\n")
        f.write(f"GPT_AGENT_TOKEN={token}\n\n")
        
        # Write other vars if exist
        for key, value in existing_vars.items():
            if key != "GPT_AGENT_TOKEN":
                f.write(f"{key}={value}\n")
    
    return token

if __name__ == "__main__":
    print("=" * 50)
    print("Local GPT Agent - Token Generator")
    print("=" * 50)
    print()
    
    env_path = pathlib.Path(".env")
    
    if env_path.exists():
        print(f"⚠️  File .env đã tồn tại")
        response = input("Bạn có muốn tạo token mới? (y/n): ").strip().lower()
        if response != "y":
            print("Hủy bỏ.")
            exit(0)
    
    print("Đang generate token...")
    token = create_or_update_env()
    
    print()
    print("✅ Token đã được tạo và lưu vào .env")
    print()
    print(f"Token: {token}")
    print()
    print("📝 Lưu ý:")
    print("  - Token này sẽ được dùng cho API authentication")
    print("  - Copy token này vào ChatGPT Actions (Authentication tab)")
    print("  - KHÔNG commit file .env vào Git")
    print()
    print("✅ Hoàn tất!")

