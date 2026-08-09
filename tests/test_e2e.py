import requests
import time
import os

# Ensure auth token is set
token = "ElA1Q1em2SxnUQM3yupk1sCZMffq_btLQUjMI5TGAbuV2wsIt1ZNcW8A8Jes5CeA"
headers = {"Authorization": f"Bearer {token}"}
KERNEL_URL = "http://127.0.0.1:3210"
SERVICE_URL = "http://127.0.0.1:32101"

print("====================================")
print("E2E Test: Kernel <-> UI Service")
print("====================================")

# Wait for both services to be ready
time.sleep(2)

print("\n--- Test 1: Proxy /v1/ui/active_window ---")
try:
    r = requests.get(f"{KERNEL_URL}/v1/ui/active_window?job_id=test_job_e2e", headers=headers)
    print(f"Status Code: {r.status_code}")
    print(f"Response: {r.json()}")
    if r.status_code == 200 and "status" in r.json():
        print("✅ Proxy /v1/ui/active_window passed")
    else:
        print("❌ Proxy /v1/ui/active_window failed")
except Exception as e:
    print(f"❌ Failed: {e}")

print("\n--- Test 2: Proxy /v1/term/start ---")
try:
    r = requests.post(f"{KERNEL_URL}/v1/term/start", json={
        "job_id": "test_job_e2e",
        "command": "echo Hello",
        "cwd": "C:\\"
    }, headers=headers)
    print(f"Status Code: {r.status_code}")
    print(f"Response: {r.json()}")
    if r.status_code == 200 and "session_id" in r.json():
        print("✅ Proxy /v1/term/start passed")
    else:
        print("❌ Proxy /v1/term/start failed")
except Exception as e:
    print(f"❌ Failed: {e}")

print("\n--- Test 3: SDK Stub api.routers.ui ---")
try:
    import sys
    sys.path.append(os.path.abspath("."))
    from api.routers.ui import ui_active_window
    resp = ui_active_window("test_job_e2e")
    print(f"Response Object: {resp}")
    if resp.status in ("OK", "DONE"):
        print("✅ SDK Stub ui_active_window passed")
    else:
        print("❌ SDK Stub ui_active_window failed")
except Exception as e:
    print(f"❌ Failed: {e}")

print("\n--- Test 4: Internal Callback Event Logging ---")
try:
    # Ensure job folder exists so the callback doesn't 404/500
    os.makedirs(f".gpt-agent/jobs/test_job_e2e", exist_ok=True)
    # Directly ask the service to find text, this should trigger an event
    r = requests.post(f"{SERVICE_URL}/v1/ui/find_text", json={
        "job_id": "test_job_e2e",
        "text": "File"
    }, headers=headers)
    print(f"Service Response Status Code: {r.status_code}")
    
    # Wait for callback to be processed
    time.sleep(2)
    
    # Read the events log in the kernel
    events_path = f".gpt-agent/jobs/test_job_e2e/events.ndjson"
    if os.path.exists(events_path):
        with open(events_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
            print(f"Events Logged: {len(lines)}")
            if len(lines) > 0:
                print(f"Last Event: {lines[-1].strip()[:100]}...")
                print("✅ Internal Callback passed")
            else:
                print("❌ Internal Callback failed (empty file)")
    else:
        print("❌ Internal Callback failed (file not found)")
except Exception as e:
    print(f"❌ Failed: {e}")

print("\n--- Test 5: Proxy /v1/ui/snapshot ---")
try:
    r = requests.post(f"{KERNEL_URL}/v1/ui/snapshot", json={
        "job_id": "test_job_e2e",
        "mode": "desktop",
        "save_artifact": False
    }, headers=headers)
    print(f"Status Code: {r.status_code}")
    if r.status_code == 200 and "status" in r.json():
        print("? Proxy /v1/ui/snapshot passed")
    else:
        print(f"? Proxy /v1/ui/snapshot failed: {r.text}")
except Exception as e:
    print(f"? Failed: {e}")

print("\n--- Test 6: Proxy /v1/term/send & read ---")
try:
    r_start = requests.post(f"{KERNEL_URL}/v1/term/start", json={
        "job_id": "test_job_e2e",
        "command": "echo E2E_Term_Test",
        "cwd": "C:\\"
    }, headers=headers)
    
    session_id = r_start.json().get("session_id")
    if session_id:
        r_send = requests.post(f"{KERNEL_URL}/v1/term/send", json={
            "job_id": "test_job_e2e",
            "session_id": session_id,
            "input_data": "echo Hello again"
        }, headers=headers)
        
        time.sleep(1)
        
        r_read = requests.post(f"{KERNEL_URL}/v1/term/read", json={
            "job_id": "test_job_e2e",
            "session_id": session_id,
            "max_bytes": 1024
        }, headers=headers)
        
        if r_send.status_code == 200 and r_read.status_code == 200:
            print("? Proxy /v1/term/send & read passed")
        else:
            print(f"? Proxy /v1/term/send & read failed. send:{r_send.status_code}, read:{r_read.status_code}")
    else:
        print("? Could not get session_id for term/send test")
except Exception as e:
    print(f"? Failed: {e}")

print("\n====================================")
print("E2E Tests Extended Finished")
print("====================================")
