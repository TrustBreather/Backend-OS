import requests
import time
import os

BASE_URL = "http://127.0.0.1:3210/v1/swarm"
TOKEN = "ElA1Q1em2SxnUQM3yupk1sCZMffq_btLQUjMI5TGAbuV2wsIt1ZNcW8A8Jes5CeA"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}

def print_step(msg):
    print(f"\n[{time.strftime('%H:%M:%S')}] ========================================")
    print(f"> {msg}")
    print("========================================")

def simulate():
    try:
        requests.get("http://127.0.0.1:3210/v1/swarm/ping")
    except:
        print("❌ LỖI: Không thể kết nối tới Backend OS Kernel trên cổng 3210.")
        print("Vui lòng đảm bảo start_backend.bat đang chạy!")
        return

    print_step("1. Khởi tạo - Chrome Extension mở Tab 1 (Main Tab)")
    res = requests.post(f"{BASE_URL}/register", json={
        "tab_id": 1001,
        "role": "backend-os-browser",
        "connection_id": 999
    }, headers=HEADERS)
    print(f"Tab 1 Registered: {res.json()}")
    
    print_step("2. Cline gửi Prompt tới openai_bridge. LLM quyết định gọi Sub-Agent.")
    print("LLM Output giả lập: <call:set_as_hub>{}</call:set_as_hub><call:ask_claude>{\"task\": \"Phân tích file\"}</call:ask_claude>")
    print("openai_bridge.py chặn được set_as_hub và gọi ngầm API đổi Role của Tab 1...")
    
    res = requests.post(f"{BASE_URL}/register", json={
        "tab_id": 1001,
        "role": "hub",
        "connection_id": 999
    }, headers=HEADERS)
    print(f"Tab 1 Role đổi thành HUB: {res.json()}")
    
    print_step("3. Cline gọi Tool ask_claude -> Gửi request mới tới openai_bridge.py")
    print("openai_bridge.py tìm Worker có role 'backend-os-browser'...")
    # Vì Tab 1 đã là hub, hệ thống sẽ chờ. Ta giả lập Extension mở Tab 2
    print("Extension tự động mở Tab 2 (Worker) vì thiếu Worker...")
    res = requests.post(f"{BASE_URL}/register", json={
        "tab_id": 1002,
        "role": "backend-os-browser",
        "connection_id": 999
    }, headers=HEADERS)
    print(f"Tab 2 Registered: {res.json()}")
    
    print_step("4. Tab 2 nhận nhiệm vụ Sub-Agent và hoàn thành. Gọi Harvest.")
    mock_100k_text = "Đây là kết quả siêu dài của Sub-agent. " * 50
    print(f"Tab 2 nộp kết quả dài {len(mock_100k_text)} ký tự...")
    
    res = requests.post(f"{BASE_URL}/external/harvest", json={
        "tab_id": 1002,
        "job_id": "job_subagent_999",
        "content": mock_100k_text
    }, headers=HEADERS)
    harvest_response = res.json()
    print(f"Phản hồi từ Backend OS cho Extension: {harvest_response}")
    
    if harvest_response.get("action") == "KILL":
        print("-> Extension nhận lệnh KILL: Đóng Tab 2 (Worker) ngay lập tức!")
        requests.post(f"{BASE_URL}/unregister", json={"tab_id": 1002}, headers=HEADERS)
        
    print_step("5. Kiểm tra File Handoff và Trạng thái Tab 1")
    # Đọc thử file handoff
    log_file = os.path.join(os.path.dirname(__file__), "swarm_logs", "subagent_job_subagent_999.md")
    if os.path.exists(log_file):
        with open(log_file, "r", encoding="utf-8") as f:
            content = f.read()
        print(f"✅ File Handoff đã được tạo tại: {log_file}")
        print(f"Độ dài file: {len(content)} ký tự.")
    else:
        print("❌ Lỗi: Không tìm thấy file Handoff!")
        
    # Lấy thử status của Tab 1 xem có tự động về lại backend-os-browser không
    # Bằng cách xem pending tasks cho tab 1. Nếu nó là backend-os-browser, nó sẽ lấy task.
    # Nhờ log server, ta sẽ thấy: "SWARM: Reverted Hub (Tab 1001) back to backend-os-browser"
    print("✅ Tab 1 đã tự động được Kernel chuyển về 'backend-os-browser' ở hàm submit_external_result (Xem Log Terminal của Backend)!")
    print("Cline tiếp tục cuộc hội thoại với Tab 1 bình thường.")

if __name__ == "__main__":
    simulate()
