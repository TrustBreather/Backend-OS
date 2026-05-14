import requests
import time
import json
import uuid
from typing import Dict, Any

import random

# CONFIGURATION
BASE_URL = "http://localhost:3210"
GPT_AGENT_TOKEN = "w0KOHDvic5MF6vCYEQ-O37XmIVWiqjqivRjyQdN7pOJ57ftOJ5Mv8f53-06V-pj-" 
HEADERS = {"Authorization": f"Bearer {GPT_AGENT_TOKEN}"}
TAB_ID = random.randint(10000, 99999)  # Truly unique tab ID for this run

def log(msg):
    print(f"[TEST] {msg}")

def get_worker_status(tab_id):
    res = requests.get(f"{BASE_URL}/v1/swarm/workers", headers=HEADERS)
    if not res.ok:
        return None
    workers = res.json().get("workers", [])
    for w in workers:
        if w.get("tab_id") == tab_id:
            return w
    return None

def run_test():
    print("--- Swarm Deep Verification: Results & State ---")
    
    # 1. Setup: Register Tab
    log(f"Registering Tab {TAB_ID}...")
    requests.post(f"{BASE_URL}/v1/swarm/register", json={
        "tab_id": TAB_ID, "role": "verifier", "connection_id": 9999
    }, headers=HEADERS)
    
    # Check Initial State
    status = get_worker_status(TAB_ID)
    log(f"Initial Status: {status.get('status') if status else 'Not Found'} (Payload: {status.get('current_task_payload') if status else 'None'})")
    if not status or status.get('status') != "idle":
        log("FAIL: Tab should be idle.")
        return

    # 2. Enqueue Task
    task_id = f"test-final-{uuid.uuid4().hex[:6]}"
    log(f"Enqueuing task {task_id}...")
    requests.post(f"{BASE_URL}/v1/swarm/external/enqueue", json={
        "tab_id": TAB_ID, "text": "Verify me", "client_job_id": task_id
    }, headers=HEADERS)
    
    # Verify BUSY state
    # We must "pick up" the task via polling first to make it busy
    log("Simulating extension polling (picking up task)...")
    poll_res = requests.get(f"{BASE_URL}/v1/swarm/pending_tasks?tab_id={TAB_ID}", headers=HEADERS)
    if not poll_res.ok:
        log(f"FAIL: Polling failed. {poll_res.text}")
        return

    status = get_worker_status(TAB_ID)
    log(f"Status after pickup: {status.get('status')}")
    log(f"Payload Content: {json.dumps(status.get('current_task_payload'), indent=2)}")
    if not status.get('current_task_payload'):
        log("FAIL: Tab should have payload after pickup.")
        # return # Continue anyway to test recovery

    # 3. Start Stream Listener (SSE-like)
    # We poll the stream endpoint to see what the 3rd party would get
    log(f"Confirming stream existence for task {task_id}...")
    stream_check = requests.get(f"{BASE_URL}/v1/swarm/streams/{task_id}?offset=0", headers=HEADERS)
    if not stream_check.ok:
        log(f"FAIL: Stream not found for external task. {stream_check.text}")
    
    # 4. Trigger Cancel while polling
    log("Triggering CANCEL...")
    recover_res = requests.post(f"{BASE_URL}/v1/swarm/tabs/{TAB_ID}/recover?action=cancel", headers=HEADERS)
    log(f"Recover response: {recover_res.status_code}")
    
    # 5. Check Result in Stream
    log("Checking stream for [CANCELLED] marker...")
    time.sleep(3) # Wait longer for backend append
    
    # Check disk existence as sanity check
    stream_path = f".gpt-agent/swarm/streams/{task_id}.ndjson"
    import os
    if os.path.exists(stream_path):
        log(f"Sanity: Stream file exists on disk: {stream_path}")
        with open(stream_path, "r", encoding="utf-8") as f:
             log(f"Sanity: File content: {f.read()}")
    else:
        log(f"Sanity: Stream file NOT found on disk: {stream_path}")

    stream_res = requests.get(f"{BASE_URL}/v1/swarm/streams/{task_id}?offset=0", headers=HEADERS)
    if stream_res.ok:
        events = stream_res.json().get("events", [])
        found_cancelled = False
        for e in events:
            if e.get("kind") == "done" and "[CANCELLED]" in str(e.get("text", "")):
                found_cancelled = True
                break
        if found_cancelled:
            log("SUCCESS: 3rd party RECEIVED [CANCELLED] result.")
        else:
            log(f"FAIL: [CANCELLED] result not found. Events: {events}")
    else:
        log(f"FAIL: Could not fetch stream. {stream_res.text}")

    # 6. Verify State Recovery
    status = get_worker_status(TAB_ID)
    log(f"Final Status after cancel: {status.get('status')} (Payload: {status.get('current_task_payload')})")
    if status and status.get('status') == "idle" and status.get('current_task_payload') is None:
        log("SUCCESS: Tab state recovered to IDLE and payload cleared.")
    else:
        log("FAIL: Tab state NOT recovered correctly.")

if __name__ == "__main__":
    run_test()
