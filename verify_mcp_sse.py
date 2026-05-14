#!/usr/bin/env python3
"""
End-to-End Verification Script for BackendOS Model Context Protocol (MCP) SSE Server.
Tests connection establishment, discovery, capabilities handshake, and live tool execution.
Designed to target a 5-digit port exposed over ngrok or local loopback.
"""

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

try:
    import requests
except ImportError:
    print("[ERROR] requests library required. Please run: pip install requests")
    sys.exit(1)

from dotenv import load_dotenv

# Auto-resolve environment token matching active server configuration
env_path = Path(__file__).parent / ".env"
if env_path.exists():
    load_dotenv(env_path)
else:
    load_dotenv()

TOKEN = os.getenv("GPT_AGENT_TOKEN", "")
PORT = int(os.getenv("PORT", "32100"))  # Defaulting to 5-digit port validation
BASE_URL = f"http://127.0.0.1:{PORT}"
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}

# Global orchestration state shared between SSE listening thread and main driver
captured_session_id: Optional[str] = None
sse_event_payloads: Dict[Any, Any] = {}
stop_sse_listener = threading.Event()


def print_step(title: str) -> None:
    print(f"\n{'='*60}\n>>> {title}\n{'='*60}")


def sse_listener_thread() -> None:
    """
    Simulates a long-lived MCP Agent connection consuming raw SSE events.
    """
    global captured_session_id
    url = f"{BASE_URL}/mcp/sse"
    print(f"[SSE Consumer] Connecting stream interface -> {url}")

    try:
        with requests.get(url, headers=HEADERS, stream=True, timeout=10) as response:
            if response.status_code != 200:
                print(
                    f"[SSE Consumer Error] Handshake failed with status {response.status_code}"
                )
                print(f"Details: {response.text}")
                return

            print("[SSE Consumer] Connected successfully. Awaiting data frames...")
            current_event: Optional[str] = None

            for line_bytes in response.iter_lines():
                if stop_sse_listener.is_set():
                    break

                if not line_bytes:
                    continue

                line = line_bytes.decode("utf-8", errors="replace").strip()
                # Debug logging of raw SSE frame delivery
                print(f"  [RAW SSE] {line}")

                if line.startswith("event:"):
                    current_event = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    data_str = line.split(":", 1)[1].strip()
                    if current_event == "endpoint":
                        if "session_id=" in data_str:
                            captured_session_id = data_str.split("session_id=")[1].strip()
                            print(
                                f"[SSE Consumer] Handshake Complete. SessionID={captured_session_id}"
                            )
                    elif current_event == "message":
                        try:
                            msg_json = json.loads(data_str)
                            msg_id = msg_json.get("id")
                            if msg_id is not None:
                                sse_event_payloads[msg_id] = msg_json
                        except json.JSONDecodeError:
                            print("[SSE Consumer Error] Malformed JSON data payload received.")

    except requests.exceptions.RequestException as e:
        print(f"[SSE Consumer Exception] Stream interrupted: {e}")


def post_jsonrpc(session_id: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Submits standard JSON-RPC payloads to the message ingestion route.
    """
    url = f"{BASE_URL}/mcp/messages?session_id={session_id}"
    req_id = payload.get("id")
    print(f"[JSON-RPC POST] Submitting Method={payload.get('method')} ID={req_id}")

    try:
        res = requests.post(url, json=payload, headers=HEADERS, timeout=5)
        print(f"[JSON-RPC POST] Acknowledgment HTTP {res.status_code}: {res.text.strip()}")
        if res.status_code not in [200, 202]:
            return None

        # Return asynchronously retrieved SSE message block matching req_id
        if req_id is None:
            return {"status": "notification_sent"}

        # Block waiting for matching SSE message event frame delivery
        start_wait = time.time()
        while time.time() - start_wait < 8.0:
            if req_id in sse_event_payloads:
                print(f"[SSE Consumer] Received response matching Request ID={req_id}")
                return sse_event_payloads.pop(req_id)
            time.sleep(0.1)

        print(f"[Error] Timed out waiting for SSE JSON-RPC response matching ID={req_id}")
        return None

    except Exception as err:
        print(f"[JSON-RPC POST Exception] Dispatch failed: {err}")
        return None


def run_verification() -> None:
    print_step(f"MCP SSE Server Verification Pipeline (Target Port: {PORT})")
    if not TOKEN:
        print("[WARNING] GPT_AGENT_TOKEN not found in local .env. Using unauthorized fallback.")
    else:
        masked = TOKEN[:6] + "..." + TOKEN[-4:] if len(TOKEN) > 10 else TOKEN
        print(f"Active Client Security Token Context: {masked}")

    # Spin up consumer loop matching specifications
    listener = threading.Thread(target=sse_listener_thread, daemon=True)
    listener.start()

    print("\nWaiting for EventSource handshake completion...")
    start_time = time.time()
    while captured_session_id is None and time.time() - start_time < 5.0:
        time.sleep(0.2)

    if captured_session_id is None:
        print("\n[VERIFICATION FAILED] Could not capture SessionID during EventSource init.")
        print(
            f"Ensure server is running on port {PORT} with command: uvicorn app:app --port {PORT}"
        )
        stop_sse_listener.set()
        sys.exit(1)

    print_step("Phase 1: Session Capabilities Initialization Handshake")
    init_req = {
        "jsonrpc": "2.0",
        "id": 101,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "mcp-verifier-agent", "version": "1.0.0"},
        },
    }

    init_res = post_jsonrpc(captured_session_id, init_req)
    if not init_res or "result" not in init_res:
        print("[VERIFICATION FAILED] capabilities initialization handshake unfulfilled.")
        stop_sse_listener.set()
        sys.exit(1)

    print("Handshake Response Data Payload:")
    print(json.dumps(init_res["result"], indent=2))

    # Send confirmation notifications
    notify_req = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    post_jsonrpc(captured_session_id, notify_req)

    print_step("Phase 2: Full Mapped Tools Discovery Verification")
    list_req = {"jsonrpc": "2.0", "id": 102, "method": "tools/list", "params": {}}

    list_res = post_jsonrpc(captured_session_id, list_req)
    if not list_res or "result" not in list_res:
        print("[VERIFICATION FAILED] tools discovery request returned no result payload.")
        stop_sse_listener.set()
        sys.exit(1)

    tools = list_res["result"].get("tools", [])
    print(f"Successfully discovered {len(tools)} BackendOS mapped tools:")
    for t in tools:
        print(f"  ✓ {t.get('name')}: {t.get('description')[:80]}...")

    # Ensure complete tool suite presence
    expected_tools = {
        "command_execution",
        "fs_list",
        "fs_read",
        "fs_write",
        "term_start",
        "term_send",
        "term_read",
        "ui_snapshot",
        "ui_click",
        "ui_type",
    }
    discovered_names = {t.get("name") for t in tools}
    missing = expected_tools - discovered_names
    if missing:
        print(f"[VERIFICATION FAILED] Missing expected mapped tools schemas: {missing}")
        stop_sse_listener.set()
        sys.exit(1)

    print_step("Phase 3: Live Command Execution Sandbox Validation")
    call_req = {
        "jsonrpc": "2.0",
        "id": 103,
        "method": "tools/call",
        "params": {
            "name": "command_execution",
            "arguments": {
                "command": "echo MCP Protocol Transport Fully Operational Across Security Jails",
                "shell": "powershell",
            },
        },
    }

    call_res = post_jsonrpc(captured_session_id, call_req)
    if not call_res or "result" not in call_res:
        print("[VERIFICATION FAILED] Live tool invocation failed to return content payload.")
        stop_sse_listener.set()
        sys.exit(1)

    print("Execution Content Delivery Results:")
    print(json.dumps(call_res["result"], indent=2))

    is_err = call_res["result"].get("isError", True)
    content = call_res["result"].get("content", [])

    if is_err or not content or "Fully Operational" not in str(content):
        print(
            "[WARNING] Content validation verification output missing target execution strings."
        )
        print("Note: If server environment jails blocked local echo, review server logs.")
    else:
        print("\n>>> [SUCCESS] All Verification Gates Cleared Successfully! <<<")
        print("MCP SSE Transport Server operates robustly, maps tools perfectly,")
        print("and processes complete lifecycles seamlessly on target 5-digit ports.")

    stop_sse_listener.set()
    time.sleep(0.5)


if __name__ == "__main__":
    run_verification()
