import requests
import json
import sys

# THÔNG TIN TỪ PHẢN HỒI CỦA SẾP (LẤY TỪ MỤC OPENCLAW JSON)
BASE_URL = "https://access-zero-by-trust-breather-support-together--trustbee.replit.app/v1"
API_KEY = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJ0YWJfaWQiOjEwNDg3NTEyNTMsInJvbGUiOiJkZWVwc2VlayIsInVzZXJfaWQiOiJjaGF0Z3B0X3VzZXIiLCJ0aWVyIjoiZnJlZSIsImlhdCI6MTc3MjUzNzg0OCwiZXhwIjoxNzcyNTM4NzQ4fQ.c0FJLo3rL84IFlGxV6zqbfx_7ZJJ6frFFDjVyZ8cSg4"
MODEL_ID = "backend-os-tab-1048751253"

def test_chat_completion():
    print(f"🔍 Đang kiểm tra kết nối tới Gateway...")
    print(f"📍 Endpoint: {BASE_URL}/chat/completions")
    print(f"🤖 Model: {MODEL_ID}")
    
    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json"
    }
    
    payload = {
        "model": MODEL_ID,
        "messages": [
            {"role": "user", "content": "Hello BackendOS! Hãy trả lời ngắn gọn: Bạn là ai?"}
        ],
        "stream": True  # Kích hoạt chế độ Stream SSE
    }
    
    try:
        response = requests.post(
            f"{BASE_URL}/chat/completions",
            headers=headers,
            json=payload,
            timeout=120, # Tăng timeout vì browser cần thời gian gõ chữ
            stream=True   # Yêu cầu requests giữ kết nối mở cho stream
        )
        
        print(f"📥 Status Code: {response.status_code}")
        
        if response.status_code == 200:
            print("✅ ĐANG NHẬN STREAM DỮ LIỆU REAL-TIME...")
            print("💬 AI: ", end="", flush=True)
            
            for line in response.iter_lines():
                if line:
                    decoded_line = line.decode('utf-8')
                    if decoded_line.startswith('data: '):
                        data_str = decoded_line[6:] # Bỏ chữ 'data: '
                        if data_str == '[DONE]':
                            print("\n🏁 KẾT THÚC STREAM.")
                            break
                        
                        try:
                            json_data = json.loads(data_str)
                            content = json_data['choices'][0]['delta'].get('content', '')
                            print(content, end="", flush=True) # In chữ ra ngay lập tức
                        except:
                            pass
        else:
            print("❌ LỖI KẾT NỐI!")
            print(f"Chi tiết: {response.text}")
            
    except Exception as e:
        print(f"💥 LỖI HỆ THỐNG: {str(e)}")

if __name__ == "__main__":
    test_chat_completion()
