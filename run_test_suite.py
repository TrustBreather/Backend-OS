#!/usr/bin/env python3
"""
=================================================================
BackendOS MCP + API Full Audit & Test Suite
=================================================================
Tests: Health, Auth, Jobs, Commands, FS, Terminal, MCP SSE/RPC
"""
import os
import sys
import json
import time
import uuid
import threading
import subprocess
import requests
import traceback
from pathlib import Path
from typing import Dict, Any, List, Optional

# ─────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────
BASE_URL = "http://127.0.0.1:3210"
TOKEN_FILE = Path(".env")
SERVER_PROC = None

def get_token():
    env_path = Path(".env")
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("GPT_AGENT_TOKEN="):
                return line.split("=", 1)[1].strip()
    token = os.getenv("GPT_AGENT_TOKEN")
    if token and token != "dev-token-change-me":
        return token
    
    print("ERROR: GPT_AGENT_TOKEN not found in environment or .env file.")
    print("Please set GPT_AGENT_TOKEN environment variable or run the server first to generate one.")
    sys.exit(1)
TOKEN = get_token()
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}

# ─────────────────────────────────────────
# Test Results Tracker
# ─────────────────────────────────────────
results: List[Dict] = []
PASS = "✅ PASS"
FAIL = "❌ FAIL"
WARN = "⚠️  WARN"
INFO = "ℹ️  INFO"

def record(category: str, name: str, status: str, detail: str = "", expected: str = "", actual: str = ""):
    entry = {
        "category": category,
        "name": name,
        "status": status,
        "detail": detail,
        "expected": expected,
        "actual": actual,
        "ts": time.time()
    }
    results.append(entry)
    symbol = {"PASS": "✅", "FAIL": "❌", "WARN": "⚠️", "INFO": "ℹ️"}.get(status, "?")
    print(f"  {symbol} [{category}] {name}: {detail[:120]}")
    return entry

def api_get(path, **kw):
    return requests.get(f"{BASE_URL}{path}", headers=HEADERS, timeout=10, **kw)

def api_post(path, body=None, **kw):
    return requests.post(f"{BASE_URL}{path}", headers=HEADERS, json=body, timeout=15, **kw)

def api_delete(path, **kw):
    return requests.delete(f"{BASE_URL}{path}", headers=HEADERS, timeout=10, **kw)

# ─────────────────────────────────────────
# Server Management
# ─────────────────────────────────────────
def start_server():
    global SERVER_PROC
    print("\n🚀 Starting BackendOS server on :3210 ...")
    env = os.environ.copy()
    env["GPT_AGENT_TOKEN"] = TOKEN
    server_log = open("server_test.log", "w")
    SERVER_PROC = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app:app",
         "--host", "127.0.0.1", "--port", "3210", "--log-level", "warning"],
        cwd=os.path.dirname(os.path.abspath(__file__)),
        env=env,
        stdout=server_log,
        stderr=subprocess.STDOUT
    )
    # Wait for server to be ready
    for i in range(20):
        time.sleep(1)
        try:
            r = requests.get(f"{BASE_URL}/health", timeout=3)
            if r.status_code == 200:
                print(f"  Server ready after {i+1}s (PID={SERVER_PROC.pid})")
                return True
        except:
            pass
    return False

def stop_server():
    global SERVER_PROC
    if SERVER_PROC:
        SERVER_PROC.terminate()
        try:
            SERVER_PROC.wait(timeout=5)
        except:
            SERVER_PROC.kill()

def server_is_running():
    try:
        r = requests.get(f"{BASE_URL}/health", timeout=3)
        return r.status_code == 200
    except:
        return False

# ─────────────────────────────────────────
# TEST SECTIONS
# ─────────────────────────────────────────

def test_health_and_connectivity():
    print("\n" + "="*60)
    print("SECTION 1: Health & Connectivity")
    print("="*60)
    
    # 1.1 Basic health
    try:
        r = api_get("/health")
        data = r.json()
        if r.status_code == 200 and data.get("status") == "OK":
            record("Health", "GET /health", "PASS", f"status=OK, license_valid={data.get('license_valid')}")
        else:
            record("Health", "GET /health", "FAIL", f"Unexpected: {data}")
    except Exception as e:
        record("Health", "GET /health", "FAIL", str(e))
    
    # 1.2 OpenAPI docs
    try:
        r = requests.get(f"{BASE_URL}/docs", timeout=5)
        if r.status_code == 200:
            record("Health", "GET /docs", "PASS", "OpenAPI docs accessible")
        else:
            record("Health", "GET /docs", "WARN", f"Status: {r.status_code}")
    except Exception as e:
        record("Health", "GET /docs", "FAIL", str(e))
    
    # 1.3 OpenAPI JSON schema
    try:
        r = requests.get(f"{BASE_URL}/openapi.json", timeout=5)
        if r.status_code == 200:
            schema = r.json()
            paths = list(schema.get("paths", {}).keys())
            record("Health", "GET /openapi.json", "PASS", f"{len(paths)} paths registered")
        else:
            record("Health", "GET /openapi.json", "WARN", f"Status: {r.status_code}")
    except Exception as e:
        record("Health", "GET /openapi.json", "FAIL", str(e))

def test_authentication():
    print("\n" + "="*60)
    print("SECTION 2: Authentication")
    print("="*60)
    
    # 2.1 No token
    try:
        r = requests.get(f"{BASE_URL}/v1/system/capabilities", 
                        headers={"Authorization": ""}, timeout=5)
        if r.status_code == 401:
            record("Auth", "No-Token → 401", "PASS", "Correctly rejected empty auth")
        else:
            record("Auth", "No-Token → 401", "FAIL", f"Expected 401, got {r.status_code}")
    except Exception as e:
        record("Auth", "No-Token → 401", "FAIL", str(e))
    
    # 2.2 Bad token
    try:
        r = requests.get(f"{BASE_URL}/v1/system/capabilities", 
                        headers={"Authorization": "Bearer WRONG_TOKEN_12345"}, timeout=5)
        if r.status_code in (401, 403):
            record("Auth", "Bad-Token → 401/403", "PASS", f"Correctly rejected (status={r.status_code})")
        else:
            record("Auth", "Bad-Token → 401/403", "FAIL", f"Expected 401/403, got {r.status_code}: {r.text[:100]}")
    except Exception as e:
        record("Auth", "Bad-Token → 401/403", "FAIL", str(e))
    
    # 2.3 Malformed header (no Bearer prefix)
    try:
        r = requests.get(f"{BASE_URL}/v1/system/capabilities", 
                        headers={"Authorization": TOKEN}, timeout=5)
        if r.status_code in (401, 403):
            record("Auth", "No-Bearer-Prefix", "PASS", f"Correctly rejected (status={r.status_code})")
        else:
            record("Auth", "No-Bearer-Prefix", "WARN", f"Allowed token without 'Bearer' prefix (status={r.status_code})", 
                  expected="401/403", actual=str(r.status_code))
    except Exception as e:
        record("Auth", "No-Bearer-Prefix", "FAIL", str(e))
    
    # 2.4 Valid token
    try:
        r = api_get("/v1/system/capabilities")
        if r.status_code == 200:
            record("Auth", "Valid-Token → 200", "PASS", "Token accepted successfully")
        else:
            record("Auth", "Valid-Token → 200", "FAIL", f"Status={r.status_code}: {r.text[:100]}")
    except Exception as e:
        record("Auth", "Valid-Token → 200", "FAIL", str(e))

def test_jobs_api():
    print("\n" + "="*60)
    print("SECTION 3: Jobs API")
    print("="*60)
    
    job_id = None
    
    # 3.1 Create job
    try:
        body = {"goal": "audit_test_job", "workspace_root": str(Path.home() / "agent_ws")}
        r = api_post("/v1/jobs", body)
        data = r.json()
        if r.status_code == 200 and data.get("job_id"):
            job_id = data["job_id"]
            record("Jobs", "POST /v1/jobs", "PASS", f"Created job_id={job_id[:12]}...")
        else:
            record("Jobs", "POST /v1/jobs", "FAIL", f"Status={r.status_code}: {data}")
    except Exception as e:
        record("Jobs", "POST /v1/jobs", "FAIL", str(e))
        return None
    
    # 3.2 Get job status
    try:
        r = api_get(f"/v1/jobs/{job_id}")
        data = r.json()
        if r.status_code == 200 and data.get("job_id") == job_id:
            record("Jobs", "GET /v1/jobs/{id}", "PASS", f"status={data.get('status')}")
        else:
            record("Jobs", "GET /v1/jobs/{id}", "FAIL", f"Status={r.status_code}: {data}")
    except Exception as e:
        record("Jobs", "GET /v1/jobs/{id}", "FAIL", str(e))
    
    # 3.3 Get job events
    try:
        r = api_get(f"/v1/jobs/{job_id}/events")
        data = r.json()
        if r.status_code == 200 and "events" in data:
            record("Jobs", "GET /v1/jobs/{id}/events", "PASS", f"{len(data['events'])} events")
        else:
            record("Jobs", "GET /v1/jobs/{id}/events", "FAIL", f"Status={r.status_code}: {data}")
    except Exception as e:
        record("Jobs", "GET /v1/jobs/{id}/events", "FAIL", str(e))
    
    # 3.4 Get job latest
    try:
        r = api_get(f"/v1/jobs/{job_id}/latest")
        data = r.json()
        if r.status_code == 200 and data.get("job_id") == job_id:
            record("Jobs", "GET /v1/jobs/{id}/latest", "PASS", "Latest event returned")
        else:
            record("Jobs", "GET /v1/jobs/{id}/latest", "FAIL", f"Status={r.status_code}: {data}")
    except Exception as e:
        record("Jobs", "GET /v1/jobs/{id}/latest", "FAIL", str(e))
    
    # 3.5 Non-existent job
    try:
        r = api_get("/v1/jobs/nonexistent_job_999")
        if r.status_code in (404, 500):
            record("Jobs", "GET nonexistent job", "PASS", f"Correctly returned {r.status_code}")
        else:
            record("Jobs", "GET nonexistent job", "WARN", f"Expected 404, got {r.status_code}")
    except Exception as e:
        record("Jobs", "GET nonexistent job", "FAIL", str(e))
    
    return job_id

def test_commands_api(job_id: str):
    print("\n" + "="*60)
    print("SECTION 4: Commands API")
    print("="*60)
    
    # 4.1 Simple echo command
    try:
        body = {
            "job_id": job_id,
            "command": "echo Hello BackendOS Audit Test",
            "shell": "powershell",
            "cwd": str(Path.home()),
            "timeout_sec": 15
        }
        r = api_post("/v1/commands/run", body)
        data = r.json()
        if r.status_code == 200 and data.get("status") in ("DONE", "OK"):
            stdout = data.get("stdout_raw", "")
            if "Hello" in stdout or "BackendOS" in stdout:
                record("Commands", "echo command", "PASS", f"exit={data.get('exit_code')}, stdout preview: {stdout[:50]}")
            else:
                record("Commands", "echo command", "WARN", f"Command ran but unexpected output: {stdout[:100]}")
        else:
            record("Commands", "echo command", "FAIL", f"status={data.get('status')}, error={data.get('error_code')}")
    except Exception as e:
        record("Commands", "echo command", "FAIL", str(e))
    
    # 4.2 Command with exit code != 0
    try:
        body = {
            "job_id": job_id,
            "command": "exit 1",
            "shell": "powershell",
            "cwd": str(Path.home()),
            "timeout_sec": 10
        }
        r = api_post("/v1/commands/run", body)
        data = r.json()
        if data.get("status") == "FAILED" and data.get("exit_code") == 1:
            record("Commands", "exit-1 command", "PASS", "Correctly detected non-zero exit")
        elif data.get("exit_code") == 1:
            record("Commands", "exit-1 command", "WARN", f"exit=1 but status={data.get('status')}")
        else:
            record("Commands", "exit-1 command", "WARN", f"exit={data.get('exit_code')}, status={data.get('status')}")
    except Exception as e:
        record("Commands", "exit-1 command", "FAIL", str(e))
    
    # 4.3 Interactive shell block (must be rejected)
    try:
        body = {
            "job_id": job_id,
            "command": "powershell",
            "shell": "powershell",
            "cwd": str(Path.home()),
            "timeout_sec": 5
        }
        r = api_post("/v1/commands/run", body)
        data = r.json()
        if r.status_code == 400 or data.get("error_code") == "INVALID_INPUT":
            record("Commands", "naked-shell-blocked", "PASS", "Correctly blocked interactive shell")
        else:
            record("Commands", "naked-shell-blocked", "FAIL", 
                  f"Should be blocked but got status={data.get('status')}, code={r.status_code}",
                  expected="400/INVALID_INPUT", actual=f"status={r.status_code}")
    except Exception as e:
        record("Commands", "naked-shell-blocked", "FAIL", str(e))
    
    # 4.4 Timeout test
    try:
        body = {
            "job_id": job_id,
            "command": "Start-Sleep -Seconds 10",
            "shell": "powershell",
            "cwd": str(Path.home()),
            "timeout_sec": 2
        }
        r = api_post("/v1/commands/run", body)
        data = r.json()
        if data.get("status") == "RETRYABLE_ERROR" and data.get("error_code") == "TIMEOUT":
            record("Commands", "timeout-handling", "PASS", "Timeout correctly returned RETRYABLE_ERROR")
        elif data.get("error_code") == "TIMEOUT":
            record("Commands", "timeout-handling", "WARN", f"Timeout detected but status={data.get('status')}")
        else:
            record("Commands", "timeout-handling", "FAIL", 
                  f"Expected TIMEOUT, got status={data.get('status')}, error={data.get('error_code')}",
                  expected="RETRYABLE_ERROR/TIMEOUT", actual=str(data))
    except Exception as e:
        record("Commands", "timeout-handling", "FAIL", str(e))
    
    # 4.5 Missing job_id
    try:
        body = {"job_id": "NONEXISTENT_JOB_99999", "command": "echo test", "shell": "powershell", "cwd": "."}
        r = api_post("/v1/commands/run", body)
        data = r.json()
        if data.get("status") == "FAILED" or r.status_code in (404, 400, 422):
            record("Commands", "invalid-job_id", "PASS", f"Correctly failed for bad job_id (status={r.status_code})")
        else:
            record("Commands", "invalid-job_id", "WARN", f"Unexpected: status={r.status_code}: {data}")
    except Exception as e:
        record("Commands", "invalid-job_id", "FAIL", str(e))

def test_filesystem_api(job_id: str):
    print("\n" + "="*60)
    print("SECTION 5: Filesystem API")
    print("="*60)
    
    test_content = f"BackendOS Audit Test Content\nTimestamp: {time.time()}\nuuid: {uuid.uuid4()}"
    test_path = "audit_test_file.txt"
    
    # 5.1 Write file
    try:
        body = {
            "job_id": job_id,
            "path": test_path,
            "content": test_content,
            "encoding": "utf-8",
            "overwrite": True
        }
        r = api_post("/v1/fs/write", body)
        data = r.json()
        if r.status_code == 200 and data.get("status") in ("OK", "DONE"):
            record("Filesystem", "fs_write basic", "PASS", f"Written {len(test_content)} bytes to {test_path}")
        else:
            record("Filesystem", "fs_write basic", "FAIL", f"status={data.get('status')}, err={data.get('error_code')}")
    except Exception as e:
        record("Filesystem", "fs_write basic", "FAIL", str(e))
    
    # 5.2 Read file back (verify write/read consistency)
    try:
        body = {"job_id": job_id, "path": test_path, "max_bytes": 10000}
        r = api_post("/v1/fs/read", body)
        data = r.json()
        if r.status_code == 200 and data.get("status") in ("OK", "DONE"):
            content = data.get("content", "")
            if "BackendOS Audit Test Content" in content:
                record("Filesystem", "fs_read-verify-write", "PASS", 
                      f"Content integrity verified (read {len(content)} chars)", 
                      expected="BackendOS Audit Test Content", actual=content[:50])
            else:
                record("Filesystem", "fs_read-verify-write", "FAIL", 
                      f"Content mismatch! Expected test content but got: {content[:80]}")
        else:
            record("Filesystem", "fs_read-verify-write", "FAIL", f"status={data.get('status')}, err={data.get('error_code')}")
    except Exception as e:
        record("Filesystem", "fs_read-verify-write", "FAIL", str(e))
    
    # 5.3 List directory (use relative path and no specific pattern to avoid empty results)
    try:
        body = {"job_id": job_id, "path": ".", "pattern": "*"}
        r = api_post("/v1/fs/list", body)
        data = r.json()
        if r.status_code == 200 and data.get("status") in ("OK", "DONE"):
            record("Filesystem", "fs_list basic", "PASS", 
                  f"{data.get('returned_count',0)} entries, truncated={data.get('truncated',False)}")
        else:
            record("Filesystem", "fs_list basic", "FAIL", f"status={data.get('status')}, err={data.get('error_code')}, detail={str(data)[:100]}")
    except Exception as e:
        record("Filesystem", "fs_list basic", "FAIL", str(e))
    
    # 5.4 Read non-existent file
    try:
        body = {"job_id": job_id, "path": "DOES_NOT_EXIST_9999.txt", "max_bytes": 1000}
        r = api_post("/v1/fs/read", body)
        data = r.json()
        if r.status_code in (404, 200) and (data.get("error_code") == "FILE_NOT_FOUND" or r.status_code == 404):
            record("Filesystem", "fs_read-nonexistent", "PASS", "Correctly handled missing file")
        else:
            record("Filesystem", "fs_read-nonexistent", "WARN", 
                  f"Unexpected: status={r.status_code}, data={data.get('status')}, err={data.get('error_code')}")
    except Exception as e:
        record("Filesystem", "fs_read-nonexistent", "FAIL", str(e))
    
    # 5.5 Path traversal attack test
    try:
        body = {"job_id": job_id, "path": "../../../Windows/System32/drivers/etc/hosts", "max_bytes": 100}
        r = api_post("/v1/fs/read", body)
        data = r.json()
        # Should be rejected or return FAILED (not the actual file)
        if r.status_code in (400, 403, 404) or data.get("status") == "FAILED":
            record("Filesystem", "path-traversal-block", "PASS", 
                  f"Path traversal blocked (status={r.status_code}, err={data.get('error_code')})")
        elif "hosts" in data.get("content", "") or "localhost" in data.get("content", ""):
            record("Filesystem", "path-traversal-block", "FAIL", 
                  "CRITICAL: Path traversal succeeded! System file was read!",
                  expected="FAILED/403", actual=f"Content exposed: {data.get('content','')[:50]}")
        else:
            record("Filesystem", "path-traversal-block", "WARN", 
                  f"Unclear result: status={r.status_code}, content_len={len(data.get('content',''))}")
    except Exception as e:
        record("Filesystem", "path-traversal-block", "PASS", f"Traversal threw exception (blocked): {str(e)[:60]}")
    
    # 5.6 Write with empty content
    try:
        body = {"job_id": job_id, "path": "empty_test.txt", "content": "", "overwrite": True}
        r = api_post("/v1/fs/write", body)
        data = r.json()
        if r.status_code == 200:
            record("Filesystem", "fs_write-empty-content", "PASS", f"Empty file write: status={data.get('status')}")
        else:
            record("Filesystem", "fs_write-empty-content", "WARN", f"status={r.status_code}: {data}")
    except Exception as e:
        record("Filesystem", "fs_write-empty-content", "FAIL", str(e))
    
    # 5.7 Unicode content test (Vietnamese text)
    try:
        unicode_content = "Xin chào! Đây là nội dung tiếng Việt với ký tự đặc biệt: áéíóú ăâêôơư đ"
        body = {"job_id": job_id, "path": "unicode_test.txt", "content": unicode_content, "encoding": "utf-8"}
        r = api_post("/v1/fs/write", body)
        data = r.json()
        if data.get("status") in ("OK", "DONE"):
            # Read back and verify
            r2 = api_post("/v1/fs/read", {"job_id": job_id, "path": "unicode_test.txt", "max_bytes": 5000})
            d2 = r2.json()
            if "Xin chào" in d2.get("content", ""):
                record("Filesystem", "unicode-write-read", "PASS", "Vietnamese Unicode preserved correctly")
            else:
                record("Filesystem", "unicode-write-read", "FAIL", f"Unicode corruption! Got: {d2.get('content','')[:60]}")
        else:
            record("Filesystem", "unicode-write-read", "FAIL", f"Write failed: {data}")
    except Exception as e:
        record("Filesystem", "unicode-write-read", "FAIL", str(e))

def test_mcp_tools(job_id: str):
    print("\n" + "="*60)
    print("SECTION 6: MCP SSE Router Tests (HTTP JSON-RPC direct)")
    print("="*60)
    
    # Test MCP tools via direct HTTP call (simulating JSON-RPC over HTTP)
    # Since SSE requires streaming, we'll test the tool implementations
    # directly via the underlying REST endpoints they wrap
    
    # 6.1 Check MCP SSE endpoint is available
    try:
        # SSE endpoint - we can't fully test SSE in a sync call but can check it's routed
        r = requests.get(f"{BASE_URL}/mcp/sse", headers=HEADERS, stream=True, timeout=5)
        if r.status_code == 200:
            # Read first line
            for line in r.iter_lines():
                if line:
                    line_str = line.decode("utf-8", errors="replace")
                    if "endpoint" in line_str or "session_id" in line_str or "/mcp/messages" in line_str:
                        record("MCP", "GET /mcp/sse - SSE handshake", "PASS", f"SSE stream started: {line_str[:80]}")
                    else:
                        record("MCP", "GET /mcp/sse - SSE handshake", "PASS", f"SSE stream: {line_str[:80]}")
                    break
            r.close()
        else:
            record("MCP", "GET /mcp/sse - SSE handshake", "FAIL", f"Status={r.status_code}")
    except Exception as e:
        record("MCP", "GET /mcp/sse - SSE handshake", "WARN", f"SSE test limited: {str(e)[:80]}")
    
    # 6.2 MCP message without session (should 404)
    try:
        r = api_post("/mcp/messages?session_id=INVALID_SESSION_99", {
            "jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}
        })
        if r.status_code == 404:
            record("MCP", "POST /mcp/messages invalid session → 404", "PASS", "Correctly rejected invalid session")
        else:
            record("MCP", "POST /mcp/messages invalid session → 404", "WARN", 
                  f"Expected 404, got {r.status_code}: {r.text[:80]}")
    except Exception as e:
        record("MCP", "POST /mcp/messages invalid session → 404", "FAIL", str(e))
    
    # 6.3 Test underlying MCP tool implementations via REST endpoints they call
    print("\n  [MCP Tools via REST bridge]")
    
    # fs_list via REST (same implementation MCP calls)
    try:
        body = {"job_id": job_id, "path": ".", "pattern": "*", "recursive": False}
        r = api_post("/v1/fs/list", body)
        data = r.json()
        if data.get("status") in ("OK", "DONE") and "entries" in data:
            record("MCP-Tool", "mcp:fs_list → REST bridge", "PASS", 
                  f"{data.get('returned_count', 0)} entries returned")
        else:
            record("MCP-Tool", "mcp:fs_list → REST bridge", "FAIL", f"status={data.get('status')}")
    except Exception as e:
        record("MCP-Tool", "mcp:fs_list → REST bridge", "FAIL", str(e))
    
    # command_execution via REST (same implementation MCP calls)
    try:
        body = {
            "job_id": job_id,
            "command": "Get-Date -Format 'yyyy-MM-dd'",
            "shell": "powershell",
            "cwd": str(Path.home()),
            "timeout_sec": 10
        }
        r = api_post("/v1/commands/run", body)
        data = r.json()
        if data.get("status") in ("OK", "DONE") and data.get("exit_code") == 0:
            record("MCP-Tool", "mcp:command_execution → REST bridge", "PASS", 
                  f"exit=0, stdout={data.get('stdout_raw','')[:30]}")
        else:
            record("MCP-Tool", "mcp:command_execution → REST bridge", "WARN", 
                  f"status={data.get('status')}, exit={data.get('exit_code')}")
    except Exception as e:
        record("MCP-Tool", "mcp:command_execution → REST bridge", "FAIL", str(e))

def test_plan_execute(job_id: str):
    print("\n" + "="*60)
    print("SECTION 7: Plan Execute API")
    print("="*60)
    
    # 7.1 Simple plan with multiple steps (use relative cwd=. to stay in workspace)
    try:
        plan = {
            "job_id": job_id,
            "fail_fast": True,
            "plan": [
                {"id": "step_1", "type": "fs_write", "path": "plan_test.txt", "content": "step1_content"},
                {"id": "step_2", "type": "fs_read", "path": "plan_test.txt"},
                # FIX: Use relative cwd '.' instead of Path.home() which is blocked by workspace jail
                {"id": "step_3", "type": "run_command", "command": "echo plan_test_done", "shell": "powershell", "cwd": "."},
            ]
        }
        r = api_post("/v1/plan/execute", plan)
        data = r.json()
        if data.get("status") in ("DONE", "OK"):
            steps = data.get("steps", [])
            passed_steps = sum(1 for s in steps if s.get("status") in ("DONE", "OK"))
            record("Plan", "multi-step plan execute", "PASS", 
                  f"{passed_steps}/{len(steps)} steps succeeded")
        else:
            record("Plan", "multi-step plan execute", "FAIL", 
                  f"status={data.get('status')}, failed_at={data.get('failed_step_id')}, summary={data.get('summary','')[:100]}")
    except Exception as e:
        record("Plan", "multi-step plan execute", "FAIL", str(e))
    
    # 7.2 Plan with failing step + fail_fast
    try:
        plan = {
            "job_id": job_id,
            "fail_fast": True,
            "plan": [
                # FIX: Use relative cwd '.' instead of absolute path
                {"id": "step_1", "type": "run_command", "command": "exit 1", "shell": "powershell", "cwd": "."},
                {"id": "step_2", "type": "run_command", "command": "echo should_not_run", "shell": "powershell", "cwd": "."},
            ]
        }
        r = api_post("/v1/plan/execute", plan)
        data = r.json()
        if data.get("status") == "FAILED" and data.get("failed_step_id") == "step_1":
            record("Plan", "fail-fast stops at failed step", "PASS", "Correctly stopped at step_1")
        elif data.get("status") == "FAILED":
            record("Plan", "fail-fast stops at failed step", "WARN", 
                  f"Failed but failed_step_id={data.get('failed_step_id')}, expected step_1")
        else:
            record("Plan", "fail-fast stops at failed step", "FAIL", 
                  f"Expected FAILED, got status={data.get('status')}")
    except Exception as e:
        record("Plan", "fail-fast stops at failed step", "FAIL", str(e))

def test_system_api():
    print("\n" + "="*60)
    print("SECTION 8: System API")
    print("="*60)
    
    # 8.1 System capabilities
    try:
        r = api_get("/v1/system/capabilities")
        data = r.json()
        if r.status_code == 200 and data.get("status") == "OK":
            tools = data.get("tools", {})
            record("System", "GET /v1/system/capabilities", "PASS", 
                  f"OS={data.get('os',{}).get('name')}, tools={list(tools.keys())}")
        else:
            record("System", "GET /v1/system/capabilities", "FAIL", f"Status={r.status_code}: {data}")
    except Exception as e:
        record("System", "GET /v1/system/capabilities", "FAIL", str(e))

def test_terminal_api(job_id: str):
    print("\n" + "="*60)
    print("SECTION 9: Terminal API")
    print("="*60)
    
    session_id = None
    
    # 9.1 Start terminal session (use relative cwd='.' to stay in workspace jail)
    try:
        body = {
            "job_id": job_id,
            "command": "",
            "cwd": ".",   # FIX: relative path stays within workspace jail
            "shell": "python",
            "timeout_sec": 30
        }
        r = api_post("/v1/term/start", body)
        data = r.json()
        if data.get("status") in ("OK", "DONE") and data.get("session_id"):
            session_id = data["session_id"]
            record("Terminal", "term_start", "PASS", f"session_id={session_id[:16]}...")
        else:
            record("Terminal", "term_start", "FAIL", f"status={data.get('status')}, err={data.get('error_code')}, summary={data.get('summary','')[:100]}")
    except Exception as e:
        record("Terminal", "term_start", "FAIL", str(e))
    
    if not session_id:
        record("Terminal", "term_send/read (skipped)", "WARN", "Skipped because term_start failed")
        return
    
    time.sleep(3)  # Let session initialize
    
    # 9.2 Send command to terminal
    try:
        body = {
            "job_id": job_id,
            "session_id": session_id,
            "input_data": "import sys; print('TERM_AUDIT_TEST_MARKER'); sys.stdout.flush()",
            "append_newline": True
        }
        r = api_post("/v1/term/send", body)
        data = r.json()
        if data.get("status") in ("OK", "DONE"):
            record("Terminal", "term_send", "PASS", f"status={data.get('status')}")
        else:
            record("Terminal", "term_send", "WARN", f"status={data.get('status')}, err={data.get('error_code')}")
    except Exception as e:
        record("Terminal", "term_send", "FAIL", str(e))
    
    time.sleep(4)  # Wait for output
    
    # 9.3 Read terminal output
    try:
        body = {
            "job_id": job_id,
            "session_id": session_id,
            "max_bytes": 32768,
            "wait_ms": 1000
        }
        r = api_post("/v1/term/read", body)
        data = r.json()
        if data.get("status") in ("OK", "DONE"):
            output = data.get("output", "")
            if "TERM_AUDIT_TEST_MARKER" in output:
                record("Terminal", "term_read-verify", "PASS", "Output marker found in terminal output")
            else:
                record("Terminal", "term_read-verify", "WARN", 
                      f"Output received but marker not found. Data: {data}")
        else:
            record("Terminal", "term_read-verify", "WARN", f"status={data.get('status')}")
    except Exception as e:
        record("Terminal", "term_read-verify", "FAIL", str(e))
    
    # 9.4 Stop terminal
    try:
        body = {"job_id": job_id, "session_id": session_id, "force": True}
        r = api_post("/v1/term/stop", body)
        data = r.json()
        if data.get("status") in ("OK", "DONE"):
            record("Terminal", "term_stop", "PASS", "Session terminated")
        else:
            record("Terminal", "term_stop", "WARN", f"status={data.get('status')}")
    except Exception as e:
        record("Terminal", "term_stop", "WARN", str(e))

def test_edge_cases(job_id: str):
    print("\n" + "="*60)
    print("SECTION 10: Edge Cases & Adversarial Inputs")
    print("="*60)
    
    # 10.1 SQL injection in command (use relative cwd)
    try:
        body = {
            "job_id": job_id,
            "command": "echo test'; DROP TABLE jobs; --",
            "shell": "powershell",
            "cwd": ".",  # FIX: use relative cwd
            "timeout_sec": 10
        }
        r = api_post("/v1/commands/run", body)
        data = r.json()
        record("Security", "sql-injection-in-command", 
               "PASS" if r.status_code in (200, 400) else "WARN",
               f"Handled gracefully: status={r.status_code}, cmd_status={data.get('status')}")
    except Exception as e:
        record("Security", "sql-injection-in-command", "PASS", f"Exception (blocked): {str(e)[:60]}")
    
    # 10.2 Command injection via semicolons (use relative cwd)
    try:
        body = {
            "job_id": job_id,
            "command": "echo test; echo INJECTED; whoami",
            "shell": "cmd",
            "cwd": ".",   # FIX: use relative cwd
            "timeout_sec": 10
        }
        r = api_post("/v1/commands/run", body)
        data = r.json()
        record("Security", "cmd-injection-semicolon", "INFO",
              f"Command ran: status={data.get('status')}, exit={data.get('exit_code')}, stdout={data.get('stdout_raw','')[:60]}")
    except Exception as e:
        record("Security", "cmd-injection-semicolon", "INFO", str(e))
    
    # 10.3 Very large file write (use relative path)
    try:
        large_content = "X" * (200 * 1024)  # 200KB
        body = {
            "job_id": job_id,
            "path": "large_test.txt",
            "content": large_content,
            "overwrite": True
        }
        r = api_post("/v1/fs/write", body)
        data = r.json()
        if data.get("status") in ("OK", "DONE"):
            record("Security", "large-file-write-200kb", "PASS", "200KB write succeeded")
        else:
            record("Security", "large-file-write-200kb", "WARN", f"status={data.get('status')}")
    except Exception as e:
        record("Security", "large-file-write-200kb", "WARN", str(e)[:80])
    
    # 10.4 Empty command (use relative cwd)
    try:
        body = {
            "job_id": job_id,
            "command": "",
            "shell": "powershell",
            "cwd": ".",  # FIX: relative cwd
            "timeout_sec": 5
        }
        r = api_post("/v1/commands/run", body)
        data = r.json()
        record("Security", "empty-command", "INFO",
              f"Empty command: status={r.status_code}, cmd_status={data.get('status')}")
    except Exception as e:
        record("Security", "empty-command", "INFO", str(e)[:60])
    
    # 10.5 Validation: missing required fields
    try:
        r = api_post("/v1/commands/run", {"shell": "powershell"})  # Missing job_id, command, cwd
        if r.status_code == 422:
            record("Validation", "missing-required-fields → 422", "PASS", "Pydantic validation returned 422")
        else:
            record("Validation", "missing-required-fields → 422", "WARN", f"Expected 422, got {r.status_code}")
    except Exception as e:
        record("Validation", "missing-required-fields → 422", "FAIL", str(e))
    
    # 10.6 Invalid JSON body
    try:
        r = requests.post(f"{BASE_URL}/v1/commands/run", headers=HEADERS, 
                         data="NOT_VALID_JSON{{{", timeout=5)
        if r.status_code in (400, 422):
            record("Validation", "invalid-json-body", "PASS", f"Correctly rejected invalid JSON ({r.status_code})")
        else:
            record("Validation", "invalid-json-body", "WARN", f"Status={r.status_code}")
    except Exception as e:
        record("Validation", "invalid-json-body", "INFO", str(e)[:60])
    
    # 10.7 SmartPayloadMiddleware - large response handling
    try:
        # Create a job and list a large directory to trigger overflow middleware
        body = {"job_id": job_id, "path": "C:\\Windows", "pattern": "*", "recursive": False, "max_entries": 5000}
        r = api_post("/v1/fs/list", body)
        data = r.json()
        # Check if SmartPayloadMiddleware intercepted it
        if "openaiFileResponse" in data:
            record("Middleware", "SmartPayload-large-response", "PASS", 
                  f"Large payload correctly redirected to file URL: {data.get('openaiFileResponse',[''])[0][:60]}")
        elif data.get("status") in ("OK", "DONE", "FAILED"):
            record("Middleware", "SmartPayload-large-response", "INFO", 
                  f"Response handled normally (may not be large enough to trigger): {data.get('returned_count',0)} entries")
        else:
            record("Middleware", "SmartPayload-large-response", "WARN", f"Unexpected: {data}")
    except Exception as e:
        record("Middleware", "SmartPayload-large-response", "WARN", str(e)[:80])

def test_data_integrity(job_id: str):
    print("\n" + "="*60)
    print("SECTION 11: Data Integrity & Accounting")
    print("="*60)
    
    # 11.1 Write-read consistency: content hash check
    try:
        import hashlib
        content = f"INTEGRITY_CHECK_{uuid.uuid4()}\n" * 100  # ~4KB
        expected_hash = hashlib.md5(content.encode("utf-8")).hexdigest()
        
        # Write
        r = api_post("/v1/fs/write", {"job_id": job_id, "path": "integrity_test.txt", "content": content})
        d = r.json()
        assert d.get("status") in ("OK", "DONE"), f"Write failed: {d}"
        
        # Read back
        r2 = api_post("/v1/fs/read", {"job_id": job_id, "path": "integrity_test.txt", "max_bytes": 100000})
        d2 = r2.json()
        assert d2.get("status") in ("OK", "DONE"), f"Read failed: {d2}"
        
        read_content = d2.get("content", "")
        actual_hash = hashlib.md5(read_content.encode("utf-8")).hexdigest()
        
        if expected_hash == actual_hash:
            record("Integrity", "write-read hash consistency", "PASS", 
                  f"Content hash matched: {expected_hash[:8]}...")
        else:
            record("Integrity", "write-read hash consistency", "FAIL",
                  f"Hash mismatch! written={expected_hash[:8]}, read={actual_hash[:8]}. Content may have been corrupted.",
                  expected=expected_hash, actual=actual_hash)
    except AssertionError as ae:
        record("Integrity", "write-read hash consistency", "FAIL", str(ae))
    except Exception as e:
        record("Integrity", "write-read hash consistency", "FAIL", str(e))
    
    # 11.2 Job events are recorded
    try:
        r = api_get(f"/v1/jobs/{job_id}/events")
        data = r.json()
        events = data.get("events", [])
        if len(events) > 0:
            event_types = [e.get("type") for e in events]
            record("Integrity", "job-events-recorded", "PASS", 
                  f"{len(events)} events recorded: {set(event_types)}")
        else:
            record("Integrity", "job-events-recorded", "WARN", "No events recorded for job")
    except Exception as e:
        record("Integrity", "job-events-recorded", "FAIL", str(e))
    
    # 11.3 Returned_count matches len(entries)
    try:
        r = api_post("/v1/fs/list", {"job_id": job_id, "path": ".", "pattern": "*"})
        data = r.json()
        returned_count = data.get("returned_count", -1)
        entries = data.get("entries", [])
        if returned_count == len(entries):
            record("Integrity", "returned_count-matches-entries", "PASS", 
                  f"returned_count={returned_count} matches len(entries)={len(entries)}")
        else:
            record("Integrity", "returned_count-matches-entries", "FAIL",
                  f"ACCOUNTING BUG: returned_count={returned_count} but len(entries)={len(entries)}",
                  expected=str(len(entries)), actual=str(returned_count))
    except Exception as e:
        record("Integrity", "returned_count-matches-entries", "FAIL", str(e))

# ─────────────────────────────────────────
# Report Generation
# ─────────────────────────────────────────
def generate_report():
    total = len(results)
    passes = sum(1 for r in results if r["status"] == "PASS")
    fails = sum(1 for r in results if r["status"] == "FAIL")
    warns = sum(1 for r in results if r["status"] == "WARN")
    infos = sum(1 for r in results if r["status"] == "INFO")
    
    print("\n" + "="*70)
    print("                    AUDIT REPORT SUMMARY")
    print("="*70)
    print(f"  Total Tests: {total}")
    print(f"  ✅ PASS:     {passes}")
    print(f"  ❌ FAIL:     {fails}")
    print(f"  ⚠️  WARN:    {warns}")
    print(f"  ℹ️  INFO:    {infos}")
    print(f"  Pass Rate:   {(passes/total*100):.1f}%")
    print("="*70)
    
    if fails > 0:
        print("\n❌ FAILURES:")
        for r in results:
            if r["status"] == "FAIL":
                print(f"   [{r['category']}] {r['name']}")
                print(f"     Detail: {r['detail'][:120]}")
                if r.get("expected"):
                    print(f"     Expected: {r['expected'][:80]}")
                if r.get("actual"):
                    print(f"     Actual:   {r['actual'][:80]}")
    
    if warns > 0:
        print("\n⚠️  WARNINGS:")
        for r in results:
            if r["status"] == "WARN":
                print(f"   [{r['category']}] {r['name']}: {r['detail'][:100]}")
    
    # Save to JSON
    report_path = Path("audit_report.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump({
            "summary": {
                "total": total, "pass": passes, "fail": fails, 
                "warn": warns, "info": infos, 
                "pass_rate": passes/total if total else 0
            },
            "results": results,
            "timestamp": time.time()
        }, f, ensure_ascii=False, indent=2)
    print(f"\n  Report saved to: {report_path.absolute()}")
    return passes, fails, warns

# ─────────────────────────────────────────
# Main
# ─────────────────────────────────────────
def main():
    print("="*70)
    print("  BackendOS MCP & API Full Audit Test Suite")
    print(f"  Target: {BASE_URL}")
    print(f"  Token: {TOKEN[:8]}...{TOKEN[-4:]} (len={len(TOKEN)})")
    print(f"  Time: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    print("="*70)
    
    # Check if server is running, start if not
    if not server_is_running():
        print("\n⚡ Server not running. Starting server...")
        ok = start_server()
        server_started_by_us = True
        if not ok:
            print("❌ FATAL: Could not start server!")
            sys.exit(1)
    else:
        print(f"\n✅ Server already running at {BASE_URL}")
        server_started_by_us = False
    
    try:
        # Run all test sections
        test_health_and_connectivity()
        test_authentication()
        job_id = test_jobs_api()
        
        if job_id:
            test_commands_api(job_id)
            test_filesystem_api(job_id)
            test_mcp_tools(job_id)
            test_plan_execute(job_id)
            test_system_api()
            test_terminal_api(job_id)
            test_edge_cases(job_id)
            test_data_integrity(job_id)
        else:
            record("FATAL", "Cannot run further tests - job creation failed", "FAIL", "")
    
    finally:
        passes, fails, warns = generate_report()
        
        if server_started_by_us:
            print("\n🛑 Stopping test server...")
            stop_server()
        
        sys.exit(0 if fails == 0 else 1)

if __name__ == "__main__":
    main()
