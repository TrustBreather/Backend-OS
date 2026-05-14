"""
Hiển thị token để copy vào ChatGPT Actions
"""

from dotenv import load_dotenv
import os
import sys

# Fix encoding
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except:
        pass

load_dotenv()
token = os.getenv("GPT_AGENT_TOKEN", "dev-token-change-me")

print("=" * 60)
print("TOKEN ĐỂ COPY VÀO CHATGPT ACTIONS:")
print("=" * 60)
print()
print(token)
print()
print("=" * 60)
print("LƯU Ý:")
print("=" * 60)
print("1. Copy token trên (CHỈ token, KHÔNG có 'Bearer')")
print("2. Paste vào ChatGPT Actions → Authentication tab")
print("3. ChatGPT tự thêm 'Bearer' prefix")
print("4. Đảm bảo không có space/newline")
print("5. Refresh action schema sau khi đổi token")
print("=" * 60)

