from __future__ import annotations

import os
import sys

# Add device_plane to path to allow bare imports of consolidated modules
device_plane_path = os.path.join(os.path.dirname(__file__), "device_plane")
if os.path.exists(device_plane_path) and device_plane_path not in sys.path:
    sys.path.append(device_plane_path)
import json
import uuid
import time
import pathlib
import subprocess
import re
import shutil
import threading
import hashlib
import codecs
import queue
import select
import unicodedata
from typing import Optional, Literal, List, Dict, Any, Tuple, Union
from datetime import datetime
from logging.handlers import RotatingFileHandler

from fastapi import FastAPI, HTTPException, Depends, Header, Request, Body, BackgroundTasks
from fastapi.exceptions import RequestValidationError
from sse_starlette.sse import EventSourceResponse
import asyncio
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from dotenv import load_dotenv
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from fastapi.middleware.cors import CORSMiddleware

# ... (other imports) ...

app = FastAPI()

# Add CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Allow all origins for local dev extension
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


import file_actions_helpers as file_helpers
import auth_verifier

# Modular Packages
import swarm
import jobs
from jobs.approvals import (
    _job_lock, _approval_locks, _approvals_file, _pending_approvals_file,
    _read_json, _write_json_atomic, _command_digest,
    _upsert_pending_approval, _pop_pending_approval, _peek_pending_approval
)
from jobs.manager import (
    append_event, append_stream_log, save_artifact, load_job_meta,
    stream_log_path, events_path
)

# Shared Utilities
from utils.path_utils import resolve_job_path, validate_path_security, resolve_job_cwd
from utils.error_utils import get_user_friendly_error
from utils.ticket_utils import create_public_ticket, prune_expired_public_tickets, get_public_ticket, _PUBLIC_FILE_TICKETS as _PUBLIC_FILE_TICKETS, _PUBLIC_FILE_TICKETS_LOCK as _PUBLIC_FILE_TICKETS_LOCK

# Connect Routers
import openai_bridge
from api.routers import devices as devices_router
from api.routers import fs as fs_router
from api.routers import term as term_router
from api.routers import artifacts as artifacts_router
from api.routers import ui as ui_router
from api.routers import jobs as jobs_router

app.include_router(openai_bridge.router)
app.include_router(swarm.router)
app.include_router(devices_router.router)
app.include_router(fs_router.router)
app.include_router(term_router.router)
app.include_router(artifacts_router.router)
app.include_router(ui_router.router)
app.include_router(jobs_router.router)

from jobs.artifacts import job_dir, artifacts_dir
from jobs.context import update_job_context

from api.models import (
    SwarmDispatchRequest, SwarmRegisterRequest, SwarmHarvestRequest,
    SwarmUnregisterRequest, SwarmExternalEnqueueRequest, SwarmExternalHarvestRequest,
    ProvisionCallbackRequest
)

# Safe print helper for Windows console compatibility
def safe_print(message: str):
    """Print message safely, replacing emoji on Windows to avoid encoding errors"""
    if sys.platform == "win32":
        # Replace emoji với text equivalents
        message = message.replace("⚠️", "[WARNING]")
        message = message.replace("✅", "[OK]")
        message = message.replace("❌", "[ERROR]")
        message = message.replace("🔒", "[SECURITY]")
    print(message)

# -------------------------
# Integrity Check (Anti-Tamper)
# -------------------------
@app.on_event("startup")
async def verify_integrity():
    """
    Silent secondary license check.
    If launcher is bypassed, this will stop the app.
    """
    try:
        # Check if we are in a dev environment (skip check)
        # But for protection, we might want to enforce valid dev license too.
        # Here we just use the strict verifier.
        
        # 1. Get License Key
        key = auth_verifier.get_license_key()
        if not key:
            sys.stderr.write("[FATAL] License key missing.\\n")
            sys.exit(1)
            
        # 2. Verify Signature
        if not auth_verifier.verify_license_key(key):
            sys.stderr.write("[FATAL] Integrity check failed.\\n")
            sys.exit(1)
            
        # 3. (Optional) Check key file hash/consistency if needed 
        # but signature verification is strong enough for now.
        
    except Exception:
        # Fail safe: if check errors out, assume tampering
        sys.exit(1)

# -------------------------
# Config
# -------------------------
def get_base_dir() -> pathlib.Path:
    """Get base directory for storing logs and job data.
    
    - If running as exe: use exe directory (logs next to exe)
    - If running as script: use home directory
    - Falls back to home if exe directory is not writable
    """
    if getattr(sys, 'frozen', False):
        # Running as exe - try to use exe directory first
        exe_dir = pathlib.Path(sys.executable).parent.resolve()
        base_dir = exe_dir / ".gpt-agent"
        try:
            # Test if we can write to exe directory
            base_dir.mkdir(parents=True, exist_ok=True)
            test_file = base_dir / ".test_write"
            test_file.write_text("test")
            test_file.unlink()
            return base_dir
        except (PermissionError, OSError):
            # Fallback to home if exe dir is not writable (e.g., Program Files)
            home = pathlib.Path(os.path.expanduser("~"))
            return home / ".gpt-agent"
    else:
        # Running as script - use current working directory (Project Root)
        return pathlib.Path().cwd() / ".gpt-agent"

BASE_DIR = get_base_dir()
JOBS_DIR = BASE_DIR / "jobs"
OVERFLOW_DIR = BASE_DIR / "overflow_cache"
SWARM_STREAMS_DIR = BASE_DIR / "swarm" / "streams" # Side-car real-time logs (Side-channel)
BASE_DIR.mkdir(parents=True, exist_ok=True)
JOBS_DIR.mkdir(parents=True, exist_ok=True)
OVERFLOW_DIR.mkdir(parents=True, exist_ok=True)
SWARM_STREAMS_DIR.mkdir(parents=True, exist_ok=True)

# Security: Generate random token if not set, or fail if using default
# Determine .env file location first (same logic for load and save)
# Try project root first (CWD), then fallback to BASE_DIR
env_file = pathlib.Path.cwd() / ".env"
if not env_file.exists():
    env_file = BASE_DIR / ".env"

# Load environment variables from .env file (use same env_file path for consistency)
# This ensures token is loaded from the same location it will be saved to
load_dotenv(dotenv_path=env_file)

DEFAULT_TOKEN = "dev-token-change-me"
LOCAL_TOKEN = os.environ.get("GPT_AGENT_TOKEN", None)

if LOCAL_TOKEN is None or LOCAL_TOKEN == DEFAULT_TOKEN:
    # Generate secure random token
    import secrets
    import string
    alphabet = string.ascii_letters + string.digits + "-_"
    LOCAL_TOKEN = ''.join(secrets.choice(alphabet) for _ in range(64))
    
    # Save to .env file (create if doesn't exist)
    # Use the same env_file path determined above
    try:
        # Create .env if doesn't exist
        if not env_file.exists():
            env_file.write_text("", encoding='utf-8')
        
        # Read existing .env and update token
        content = env_file.read_text(encoding='utf-8', errors='ignore')
        if "GPT_AGENT_TOKEN=" not in content:
            if content and not content.endswith("\n"):
                content += "\n"
            content += f"GPT_AGENT_TOKEN={LOCAL_TOKEN}\n"
            content += "# (You can change this token in .env file to anything you want)\n"
        else:
            # Update existing token line
            import re
            content = re.sub(r'GPT_AGENT_TOKEN=.*', f'GPT_AGENT_TOKEN={LOCAL_TOKEN}', content)
            
            # Add comment if not exists
            if "# (You can change this token" not in content:
                content = content.replace(f'GPT_AGENT_TOKEN={LOCAL_TOKEN}', f'GPT_AGENT_TOKEN={LOCAL_TOKEN}\n# (You can change this token in .env file to anything you want)')

            if not content.endswith("\n"):
                content += "\n"
        
        env_file.write_text(content, encoding='utf-8')
        
        # Reload environment to ensure token is available for this session
        load_dotenv(dotenv_path=env_file, override=True)
        LOCAL_TOKEN = os.environ.get("GPT_AGENT_TOKEN", LOCAL_TOKEN)
        
        print("=" * 60)
        safe_print("[WARNING] SECURITY: Generated new random token and saved to .env")
        print(f"   Token: {LOCAL_TOKEN[:20]}... (length: {len(LOCAL_TOKEN)})")
        print(f"   Saved to: {env_file}")
        print("   Use this token in ChatGPT Actions configuration")
        print("   (You can change this token in .env file to anything you want)")
        print("=" * 60)
    except Exception as e:
        print("=" * 60)
        safe_print("[WARNING] SECURITY WARNING: Using generated token (not saved to .env)")
        print(f"   Token: {LOCAL_TOKEN[:20]}... (length: {len(LOCAL_TOKEN)})")
        print(f"   Error saving to .env: {e}")
        print("   Please set GPT_AGENT_TOKEN environment variable manually")
        print("=" * 60)
else:
    # Token was loaded from existing .env
    print("=" * 60)
    safe_print("[OK] SECURITY: Token loaded from .env")
    masked_loaded = LOCAL_TOKEN[:4] + "***" + LOCAL_TOKEN[-4:] if len(LOCAL_TOKEN) > 8 else "***"
    print(f"   Token: {masked_loaded} (length: {len(LOCAL_TOKEN)})")
    print("   (You can change this token in .env file to anything you want)")
    print("=" * 60)

# Synchronize session token with obfuscated auth module
auth_verifier.set_session_token(LOCAL_TOKEN)


# Log token on startup (MASKED FOR SECURITY)
print("=" * 60)
masked_token_log = LOCAL_TOKEN[:4] + "***" + LOCAL_TOKEN[-4:] if len(LOCAL_TOKEN) > 8 else "***"
print(f"SERVER TOKEN LOADED: {masked_token_log}")
print("   (Full token length:", len(LOCAL_TOKEN), "chars)")
print("=" * 60)

# -------------------------
# Security
# -------------------------
def auth_dep(authorization: str = Header(default="")):
    # Only log auth failures to reduce overhead (optimize for latency)
    verbose_auth = os.getenv("VERBOSE_AUTH", "0") == "1"
    
    # Handle None or empty header
    if not authorization:
        print("[AUTH FAIL] Missing Authorization header")
        raise HTTPException(status_code=401, detail="Missing Authorization header")
    
    # Slice using index 7 to skip "Bearer " (or "bearer ")
    token = authorization[7:].strip()
    
    if token != LOCAL_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid token")
    
    # Multi-layered verification (Token + License + HDID)
    # This calls into the obfuscated auth_verifier module
    is_valid, message = auth_verifier.verify_session(token)
    
    if not is_valid:
        # Always log auth failures for security
        print(f"[AUTH FAIL] {message}")
        if verbose_auth:
            token_masked = token[:4] + "***" + token[-4:] if len(token) > 8 else "***"
            print(f"   Received: '{token_masked}'")
        raise HTTPException(status_code=403, detail=f"Authentication Failed: {message}")

    
    if verbose_auth:
        print("[AUTH SUCCESS] Token validated")
    return True

@app.get("/auth/local_token")
async def get_local_token():
    """Extension calls this to auto-fetch the current token for SSE."""
    safe_print(f"[AUTH] Extension requested local token (returning {LOCAL_TOKEN[:10]}...)")
    return {"token": LOCAL_TOKEN}

# -------------------------
# Models
# -------------------------
Status = Literal["OK", "DONE", "FAILED", "RETRYABLE_ERROR", "NEED_APPROVAL", "NEED_INPUT"]
Shell = Literal["cmd", "powershell", "bash", "zsh", "python"]
ErrorCode = Literal[
    "COMMAND_NOT_FOUND",
    "SHELL_NOT_FOUND",
    "PERMISSION_DENIED",
    "FILE_NOT_FOUND",
    "JOB_NOT_FOUND",
    "CONNECTOR_REJECTED",
    "CONNECTOR_NOT_FOUND",
    "CONNECTOR_EXECUTION_FAILED",
    "CONNECTOR_CAPABILITY_NOT_FOUND",
    "CONNECTOR_TEMPLATE_UNRESOLVED",
    "FILE_EXISTS",
    "FILE_LOCKED",
    "INVALID_PATH",
    "ENCODING_ERROR",
    "TIMEOUT",
    "MISSING_DEPENDENCY",
    "SYNTAX_ERROR",
    "READ_ERROR",
    "WRITE_ERROR",
    "IO_ERROR",
    "NETWORK_DENIED",
    "MISSING_FIELD",
    "INVALID_INPUT",
    "UNKNOWN_TYPE",
    "UNKNOWN",
    "MEMORY_LIMIT_EXCEEDED",
    # Connector plane error codes
    "APPROVAL_REQUIRED",
    "CONNECTOR_SETUP_ERROR",
    "INTERNAL_ERROR",
    "LEASE_REQUIRED"
]
SuggestedNext = Literal["continue", "retry", "change_command", "ask_user", "approve_required", "use_terminal", "call_capabilities", "call_exec", "fs_read", "term_send", "term_read", "term_stop"]

class Policy(BaseModel):
    # Default = FULL POWER (single-user mode):
    # - no workspace jail
    # - allow network
    # - no command approval gating
    workspace_jail: bool = False
    allow_network: bool = True
    require_approval_patterns: List[str] = Field(default_factory=list)
    # Workspace isolation for commands (v0.2.0+)
    # When False (default): commands run in workspace regardless of cwd
    # When True: commands can run with absolute cwd outside workspace
    allow_external_cwd: bool = False

class CreateJobRequest(BaseModel):
    goal: str
    workspace_root: str = Field(default_factory=lambda: str((pathlib.Path(os.path.expanduser("~")) / "agent_ws")))
    policy: Policy = Field(default_factory=Policy)

class CreateJobResponse(BaseModel):
    job_id: str
    status: Status
    workspace_path: str
    goal: str
# Models are now in api/models.py
# (Keeping some local ones if they are not yet migrated)

# -------------------------
# Plan Execution (Composite Endpoint)
# -------------------------
class PlanStep(BaseModel):
    id: str
    type: Literal["run_command", "fs_write", "fs_read", "fs_list"]
    shell: Optional[Shell] = None
    cwd: Optional[str] = None
    command: Optional[str] = None
    approval_token: Optional[str] = None
    path: Optional[str] = None
    content: Optional[str] = None
    pattern: Optional[str] = "*"
    recursive: bool = False
    directories_only: bool = False
    max_bytes: int = 50_000  # 50KB (OLD default)
    encoding: str = "utf-8"  # Changed from utf-8-sig to match FsWriteRequest default
    overwrite: bool = True
    timeout_sec: int = 60
    retry: Optional[Dict[str, Any]] = Field(default=None)  # {"max_attempts": 2, "retry_on": ["TIMEOUT"]}

class PlanExecuteRequest(BaseModel):
    job_id: str
    plan: List[PlanStep]
    fail_fast: bool = True  # Dừng ngay khi step fail
    capture: CaptureSettings = Field(default_factory=CaptureSettings)

class PlanStepResult(BaseModel):
    id: str
    status: Status
    exit_code: Optional[int] = None
    summary: str
    error_code: Optional[str] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    suggested_next: Optional[str] = None
    stdout_raw: Optional[str] = None
    stderr_raw: Optional[str] = None
    content: Optional[str] = None  # For fs_read
    entries: Optional[List[str]] = None  # For fs_list
    truncated: Optional[bool] = None  # For fs_read

class PlanExecuteResponse(BaseModel):
    status: Status
    job_id: str
    summary: str
    steps: List[PlanStepResult]
    failed_step_id: Optional[str] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)

# -------------------------
# Terminal Session management
_term_sessions: Dict[str, Dict[str, Any]] = {}
_term_lock = threading.Lock()





# Configurable preview limits for JOB_CONTEXT.md
JOB_CONTEXT_PREVIEW_CHARS = int(os.getenv("JOB_CONTEXT_PREVIEW_CHARS", "2000"))  # Default 2KB per stdout/stderr

def update_job_context(job_id: str) -> None:
    """Update JOB_CONTEXT.md in workspace with current job state (mini context for GPT Action)."""
    try:
        meta = load_job_meta(job_id)
        workspace_path = pathlib.Path(meta.get("workspace_path", ""))
        if not workspace_path or not workspace_path.exists():
            return
        
        context_file = workspace_path / "JOB_CONTEXT.md"
        
        # Read events to build context
        # OPTIMIZATION: Only keep last N events in memory to avoid reading/parsing
        # entire large files (e.g., 100MB). This prevents timeout/treo.
        events_p = events_path(job_id)
        events = []
        if events_p.exists():
            # Use deque with maxlen to automatically keep only last N events
            # This is memory-efficient and avoids parsing entire file
            from collections import deque
            max_events_to_read = int(os.getenv("JOB_CONTEXT_MAX_EVENTS", "5000"))
            event_deque = deque(maxlen=max_events_to_read)
            
            try:
                # Read file line by line, but only keep last N in deque
                # This way we don't need to read entire file into memory
                with events_p.open("r", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        line = line.strip()
                        if line:
                            try:
                                event_deque.append(json.loads(line))
                            except:
                                pass
                
                # Convert deque to list (already in correct order, last N events)
                events = list(event_deque)
            except Exception:
                pass  # Best-effort: if read fails, continue with empty events
        
        # Build context summary
        goal = meta.get("goal", "N/A")
        status = meta.get("status", "OK")
        created_at = meta.get("created_at", 0)
        updated_at = meta.get("updated_at", 0)
        
        # Extract key information from events
        commands_run = []
        files_created = []
        files_read = []
        files_listed = []
        terminal_sessions = []
        terminal_operations = []
        ui_snapshots = []
        screenshots = []
        approvals = []
        devices_found = []
        device_verbs_executed = []
        plans_executed = []
        api_requests = []
        api_responses = []
        errors = []
        
        # Map command_start to command_end for full command info
        command_starts = {}  # ts -> command_start event
        command_ends = []  # List of command_end events with full info
        
        for event in events:
            event_type = event.get("type", "")
            
            if event_type == "api_request" or event_type == "api_request_full":
                method = event.get("method", "")
                path = event.get("path", "")
                if path and path != "/health":  # Skip health checks
                    req_data = {
                        "method": method,
                        "path": path,
                        "ts": event.get("ts", ""),
                        "request_body": event.get("request_body") if event_type == "api_request_full" else None
                    }
                    api_requests.append(req_data)
            
            elif event_type == "api_response" or event_type == "api_response_full":
                method = event.get("method", "")
                path = event.get("path", "")
                status_code = event.get("status_code", 0)
                if path and path != "/health":  # Skip health checks
                    resp_data = {
                        "method": method,
                        "path": path,
                        "status_code": status_code,
                        "process_time_ms": event.get("process_time_ms", 0),
                        "ts": event.get("ts", ""),
                        "response_body": event.get("response_body") if event_type == "api_response_full" else None
                    }
                    api_responses.append(resp_data)
            
            elif event_type == "command_start":
                cmd = event.get("cmd", event.get("command", ""))
                shell = event.get("shell", "")
                ts = event.get("ts", "")
                if cmd:
                    command_starts[ts] = {
                        "cmd": cmd,
                        "shell": shell,
                        "cwd": event.get("cwd", ""),
                        "ts": ts
                    }
            
            elif event_type == "command_end":
                exit_code = event.get("exit_code", 0)
                artifact_id = event.get("artifact_id")
                stdout_preview = event.get("stdout_preview", "")
                stderr_preview = event.get("stderr_preview", "")
                ts = event.get("ts", "")
                
                # Try to find matching command_start (same timestamp or closest)
                cmd_info = None
                for start_ts, start_data in command_starts.items():
                    # Convert timestamps to epoch seconds for comparison
                    def _ts_to_epoch(ts_str: str) -> float:
                        """Convert timestamp string to epoch seconds"""
                        if not ts_str:
                            return 0.0
                        try:
                            # Support "YYYY-MM-DDTHH:MM:SS" format
                            dt = datetime.strptime(ts_str, "%Y-%m-%dT%H:%M:%S")
                            return dt.timestamp()
                        except Exception:
                            # Fallback: try ISO format (with timezone/microseconds)
                            try:
                                ts_iso = ts_str.replace("Z", "+00:00")
                                return datetime.fromisoformat(ts_iso).timestamp()
                            except Exception:
                                return 0.0
                    
                    if start_ts == ts or abs(_ts_to_epoch(start_ts) - _ts_to_epoch(ts)) < 60:
                        cmd_info = start_data
                        break
                
                command_ends.append({
                    "cmd": cmd_info["cmd"] if cmd_info else "unknown",
                    "shell": cmd_info["shell"] if cmd_info else "unknown",
                    "cwd": cmd_info.get("cwd", "") if cmd_info else "",
                    "exit_code": exit_code,
                    "artifact_id": artifact_id,
                    "stdout_preview": stdout_preview,
                    "stderr_preview": stderr_preview,
                    "ts": ts
                })
                
                if exit_code != 0:
                    errors.append({"type": "command_failed", "exit_code": exit_code, "ts": ts})
            
            elif event_type == "fs_write":
                path = event.get("path", "")
                if path:
                    files_created.append({"path": path, "bytes": event.get("bytes", 0), "ts": event.get("ts", "")})
            
            elif event_type == "fs_read":
                path = event.get("path", "")
                if path:
                    files_read.append({"path": path, "bytes": event.get("bytes", 0), "truncated": event.get("truncated", False), "ts": event.get("ts", "")})
            
            elif event_type == "fs_list":
                path = event.get("path", "")
                if path:
                    entries_count = len(event.get("entries", []))
                    files_listed.append({"path": path, "entries_count": entries_count, "ts": event.get("ts", "")})
            
            elif event_type == "term_start":
                session_id = event.get("session_id", "")
                if session_id:
                    terminal_sessions.append({"session_id": session_id, "shell": event.get("shell", ""), "command": event.get("command", "")[:100], "ts": event.get("ts", "")})
            
            elif event_type in ("term_send", "term_read", "term_stop"):
                session_id = event.get("session_id", "")
                if session_id:
                    terminal_operations.append({"type": event_type, "session_id": session_id, "ts": event.get("ts", "")})
            
            elif event_type == "ui_snapshot":
                artifact_id = event.get("artifact_id", "")
                if artifact_id:
                    ui_snapshots.append({"artifact_id": artifact_id, "ts": event.get("ts", "")})
            
            elif event_type == "screenshot_capture":
                artifact_id = event.get("artifact_id", "")
                if artifact_id:
                    screenshots.append({"artifact_id": artifact_id, "ts": event.get("ts", "")})
            
            elif event_type in ("approval_required", "approval_granted", "approval_used"):
                command = event.get("command", "")
                approval_token = event.get("approval_token", "")
                approvals.append({"type": event_type, "command": command[:100] if command else "", "approval_token": approval_token, "ts": event.get("ts", "")})
            
            elif event_type == "device_found":
                device_id = event.get("device_id", "")
                if device_id:
                    devices_found.append({"device_id": device_id, "connector_id": event.get("connector_id", ""), "ts": event.get("ts", "")})
            
            elif event_type == "device_exec_completed":
                device_id = event.get("device_id", "")
                verb_id = event.get("verb_id", "")
                if device_id and verb_id:
                    device_verbs_executed.append({"device_id": device_id, "verb_id": verb_id, "status": event.get("status", ""), "ts": event.get("ts", "")})
            
            elif event_type == "plan_completed":
                total_steps = event.get("total_steps", 0)
                successful_steps = event.get("successful_steps", 0)
                plans_executed.append({"total_steps": total_steps, "successful_steps": successful_steps, "ts": event.get("ts", "")})
            
            elif event.get("level") == "error":
                errors.append({"type": event_type, "error": str(event.get("error", ""))[:200], "ts": event.get("ts", "")})
        
        # Generate context markdown
        context_lines = [
            "# Job Context",
            "",
            f"**Job ID:** `{job_id}`",
            f"**Goal:** {goal}",
            f"**Status:** {status}",
            f"**Created:** {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(created_at)) if created_at else 'N/A'}",
            f"**Last Updated:** {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(updated_at)) if updated_at else 'N/A'}",
            "",
            "---",
            "",
            "## Summary",
            "",
            f"- **API Requests:** {len(api_requests)}",
            f"- **API Responses:** {len(api_responses)}",
            f"- **Commands Executed:** {len(command_ends)}",
            f"- **Files Created/Modified:** {len(files_created)}",
            f"- **Files Read:** {len(files_read)}",
            f"- **Files Listed:** {len(files_listed)}",
            f"- **Terminal Sessions:** {len(terminal_sessions)}",
            f"- **Terminal Operations:** {len(terminal_operations)}",
            f"- **UI Snapshots:** {len(ui_snapshots)}",
            f"- **Screenshots:** {len(screenshots)}",
            f"- **Approvals:** {len(approvals)}",
            f"- **Devices Found:** {len(devices_found)}",
            f"- **Device Verbs Executed:** {len(device_verbs_executed)}",
            f"- **Plans Executed:** {len(plans_executed)}",
            f"- **Errors:** {len(errors)}",
            "",
            "---",
            "",
        ]
        
        if api_requests:
            context_lines.extend([
                "## API Requests (GPT Action → BackendOS) - Full Log",
                "",
            ])
            for req in api_requests[-15:]:  # Last 15 requests
                context_lines.append(f"### {req['method']} {req['path']} - {req['ts']}")
                if req.get('request_body'):
                    context_lines.append("**Request Body:**")
                    context_lines.append("```json")
                    context_lines.append(json.dumps(req['request_body'], indent=2, ensure_ascii=False))
                    context_lines.append("```")
                context_lines.append("")
        
        if api_responses:
            context_lines.extend([
                "## API Responses (BackendOS → GPT Action) - Full Log",
                "",
            ])
            for resp in api_responses[-15:]:  # Last 15 responses
                status_emoji = "✅" if resp['status_code'] < 400 else "❌"
                context_lines.append(f"### {status_emoji} {resp['method']} {resp['path']} → {resp['status_code']} ({resp['process_time_ms']}ms) - {resp['ts']}")
                if resp.get('response_body'):
                    context_lines.append("**Response Body:**")
                    context_lines.append("```json")
                    # Truncate large response bodies for display
                    resp_body = resp['response_body']
                    if isinstance(resp_body, dict):
                        # Remove very long fields for display
                        display_body = {}
                        for k, v in resp_body.items():
                            if isinstance(v, str) and len(v) > 1000:
                                display_body[k] = v[:1000] + f"... [truncated, {len(v)} chars total]"
                            else:
                                display_body[k] = v
                        context_lines.append(json.dumps(display_body, indent=2, ensure_ascii=False))
                    else:
                        context_lines.append(json.dumps(resp_body, indent=2, ensure_ascii=False))
                    context_lines.append("```")
                context_lines.append("")
                context_lines.append("---")
                context_lines.append("")
        
        # Load artifacts for commands to get full stdout/stderr
        artifacts_path = artifacts_dir(job_id)
        artifact_cache = {}  # artifact_id -> content
        
        if command_ends:
            context_lines.extend([
                "## Commands Executed (Full Log)",
                "",
            ])
            for cmd in command_ends[-10:]:  # Last 10 commands
                context_lines.append(f"### Command: `{cmd['cmd']}` ({cmd['shell']}) - {cmd['ts']}")
                context_lines.append(f"- **CWD:** `{cmd['cwd']}`")
                context_lines.append(f"- **Exit Code:** {cmd['exit_code']}")
                
                # Try to load full stdout/stderr from artifact
                if cmd.get('artifact_id') and artifacts_path.exists():
                    artifact_file = artifacts_path / f"{cmd['artifact_id']}.txt"
                    if artifact_file.exists():
                        try:
                            full_output = artifact_file.read_text(encoding="utf-8", errors="replace")
                            # Split stdout/stderr using clear marker (---STDERR---)
                            # This avoids issues with multi-line stdout
                            if "---STDERR---" in full_output:
                                parts = full_output.split("---STDERR---", 1)
                                stdout_full = parts[0].rstrip() if len(parts) > 0 else ""
                                stderr_full = parts[1].lstrip() if len(parts) > 1 else ""
                            else:
                                # Fallback: if no marker, assume all is stdout (backward compatibility)
                                stdout_full = full_output
                                stderr_full = ""
                            
                            context_lines.append("")
                            context_lines.append("**STDOUT:**")
                            context_lines.append("```")
                            # Limit to last 2000 chars to avoid huge context
                            stdout_display = stdout_full[-2000:] if len(stdout_full) > 2000 else stdout_full
                            if len(stdout_full) > 2000:
                                stdout_display = f"... [truncated, showing last 2000 chars of {len(stdout_full)} total]\n{stdout_display}"
                            context_lines.append(stdout_display)
                            context_lines.append("```")
                            
                            if stderr_full:
                                context_lines.append("")
                                context_lines.append("**STDERR:**")
                                context_lines.append("```")
                                stderr_display = stderr_full[-2000:] if len(stderr_full) > 2000 else stderr_full
                                if len(stderr_full) > 2000:
                                    stderr_display = f"... [truncated, showing last 2000 chars of {len(stderr_full)} total]\n{stderr_display}"
                                context_lines.append(stderr_display)
                                context_lines.append("```")
                        except Exception as e:
                            context_lines.append(f"- **Artifact Error:** {str(e)}")
                            if cmd.get('stdout_preview'):
                                context_lines.append(f"- **STDOUT Preview:** {cmd['stdout_preview'][:JOB_CONTEXT_PREVIEW_CHARS]}")
                            if cmd.get('stderr_preview'):
                                context_lines.append(f"- **STDERR Preview:** {cmd['stderr_preview'][:JOB_CONTEXT_PREVIEW_CHARS]}")
                    else:
                        # Fallback to preview
                        if cmd.get('stdout_preview'):
                            context_lines.append(f"- **STDOUT Preview:** {cmd['stdout_preview'][:JOB_CONTEXT_PREVIEW_CHARS]}")
                        if cmd.get('stderr_preview'):
                            context_lines.append(f"- **STDERR Preview:** {cmd['stderr_preview'][:JOB_CONTEXT_PREVIEW_CHARS]}")
                else:
                    # No artifact, use preview
                    if cmd.get('stdout_preview'):
                        context_lines.append(f"- **STDOUT Preview:** {cmd['stdout_preview'][:JOB_CONTEXT_PREVIEW_CHARS]}")
                    if cmd.get('stderr_preview'):
                        context_lines.append(f"- **STDERR Preview:** {cmd['stderr_preview'][:JOB_CONTEXT_PREVIEW_CHARS]}")
                
                context_lines.append("")
                context_lines.append("---")
                context_lines.append("")
        
        if files_created:
            context_lines.extend([
                "## Files Created/Modified",
                "",
            ])
            for f in files_created[-10:]:  # Last 10 files
                context_lines.append(f"- `{f['path']}` ({f['bytes']} bytes) - {f['ts']}")
            context_lines.append("")
        
        if files_read:
            context_lines.extend([
                "## Files Read",
                "",
            ])
            for f in files_read[-10:]:  # Last 10 files
                truncated_str = " (truncated)" if f.get('truncated') else ""
                context_lines.append(f"- `{f['path']}` ({f['bytes']} bytes{truncated_str}) - {f['ts']}")
            context_lines.append("")
        
        if files_listed:
            context_lines.extend([
                "## Directories Listed",
                "",
            ])
            for f in files_listed[-10:]:  # Last 10 listings
                context_lines.append(f"- `{f['path']}` ({f['entries_count']} entries) - {f['ts']}")
            context_lines.append("")
        
        if terminal_sessions:
            context_lines.extend([
                "## Terminal Sessions Started",
                "",
            ])
            for term in terminal_sessions[-10:]:  # Last 10 sessions
                context_lines.append(f"- Session `{term['session_id']}` ({term['shell']}) - Command: `{term['command']}` - {term['ts']}")
            context_lines.append("")
        
        if terminal_operations:
            context_lines.extend([
                "## Terminal Operations",
                "",
            ])
            for op in terminal_operations[-15:]:  # Last 15 operations
                context_lines.append(f"- `{op['type']}` on session `{op['session_id']}` - {op['ts']}")
            context_lines.append("")
        
        if ui_snapshots:
            context_lines.extend([
                "## UI Snapshots",
                "",
            ])
            for snap in ui_snapshots[-10:]:  # Last 10 snapshots
                context_lines.append(f"- Artifact `{snap['artifact_id']}` - {snap['ts']}")
            context_lines.append("")
        
        if screenshots:
            context_lines.extend([
                "## Screenshots Captured",
                "",
            ])
            for shot in screenshots[-10:]:  # Last 10 screenshots
                context_lines.append(f"- Artifact `{shot['artifact_id']}` - {shot['ts']}")
            context_lines.append("")
        
        if approvals:
            context_lines.extend([
                "## Approvals",
                "",
            ])
            for appr in approvals[-10:]:  # Last 10 approvals
                status_emoji = "⏳" if appr['type'] == "approval_required" else "✅" if appr['type'] == "approval_granted" else "✓"
                context_lines.append(f"- {status_emoji} **{appr['type']}**: `{appr['command']}` - Token: `{appr['approval_token']}` - {appr['ts']}")
            context_lines.append("")
        
        if devices_found:
            context_lines.extend([
                "## Devices Found",
                "",
            ])
            for d in devices_found:
                context_lines.append(f"- `{d['device_id']}` ({d['connector_id']}) - {d['ts']}")
            context_lines.append("")
        
        if device_verbs_executed:
            context_lines.extend([
                "## Device Verbs Executed",
                "",
            ])
            for v in device_verbs_executed[-10:]:
                context_lines.append(f"- `{v['verb_id']}` on `{v['device_id']}` - Status: {v['status']} - {v['ts']}")
            context_lines.append("")
        
        if plans_executed:
            context_lines.extend([
                "## Plans Executed",
                "",
            ])
            for p in plans_executed:
                context_lines.append(f"- {p['successful_steps']}/{p['total_steps']} steps successful - {p['ts']}")
            context_lines.append("")
        
        if errors:
            context_lines.extend([
                "## Errors",
                "",
            ])
            for e in errors[-5:]:  # Last 5 errors
                context_lines.append(f"- **{e['type']}:** {e.get('error', 'N/A')} - {e.get('ts', '')}")
            context_lines.append("")
        
        context_lines.extend([
            "---",
            "",
            "## Notes",
            "",
            "- This file is automatically generated and updated by the BackendOS system.",
            "- For detailed events, see `~/.gpt-agent/jobs/{job_id}/events.ndjson`",
            "- For artifacts (logs, screenshots), see `~/.gpt-agent/jobs/{job_id}/artifacts/`",
            "",
            f"*Last updated: {time.strftime('%Y-%m-%d %H:%M:%S')}*",
        ])
        
        # Write context file
        with context_file.open("w", encoding="utf-8") as f:
            f.write("\n".join(context_lines))
            
    except Exception as e:
        # Best-effort: don't fail if context update fails
        logger.debug(f"Failed to update job context for {job_id}: {e}")

# -------------------------
# Terminal Session Helpers
# -------------------------
# Term session tuning
MAX_TERM_BUFFER_BYTES = int(os.getenv("MAX_TERM_BUFFER_BYTES", "2097152"))  # 2MB per stream
TERM_SESSION_IDLE_SEC = int(os.getenv("TERM_SESSION_IDLE_SEC", "900"))      # 15 min
TERM_READ_CHUNK_BYTES = int(os.getenv("TERM_READ_CHUNK_BYTES", "4096"))

# Session metadata for auto-renewal
_term_session_metadata: Dict[str, Dict[str, Any]] = {}

                )
                # Pass silently in non-strict mode (legacy behavior)
    except HTTPException:
        # Re-raise HTTPException (jail violation or check failure)
        raise
    except Exception as e:
        # Outer exception: job not found, meta load failed, etc.
        # In strict mode, fail-closed even for outer exceptions
        strict_mode = os.getenv("WORKSPACE_JAIL_STRICT", "1").lower() in ("1", "true", "yes")
        if strict_mode:
            logger.error(
                f"Workspace jail check failed (outer exception, strict mode): "
                f"job_id={job_id}, path={target_path}, error={type(e).__name__}: {e}",
                exc_info=True
            )
            raise HTTPException(
                status_code=400,
                detail=f"Workspace jail check failed: {type(e).__name__}: {e}. "
                       f"Cannot validate path (job may not exist or metadata invalid)."
            )
        else:
            # Non-strict mode: log warning and allow (legacy behavior)
            logger.warning(
                f"Workspace jail check failed silently (non-strict mode): "
                f"job_id={job_id}, path={target_path}, error={type(e).__name__}: {e}"
            )
            # Pass silently in non-strict mode (legacy behavior)

def detect_risky(command: str, patterns: List[str]) -> bool:
    """Detect risky commands using substring match and PowerShell verb equivalents."""
    # If patterns list is empty, no risky detection (full power mode)
    if not patterns:
        return False
    
    lower = command.lower()
    
    # Substring match (existing)
    if any(p.lower() in lower for p in patterns):
        return True
    
    # PowerShell verb equivalents (only check if patterns list is not empty)
    ps_verb_map = {
        "rm ": ["remove-item", "remove-itemproperty"],
        "del ": ["remove-item", "delete-item"],
        "rmdir ": ["remove-item", "-itemtype", "directory"],
        "reg ": ["set-itemproperty", "remove-itemproperty", "new-itemproperty"],
        "shutdown": ["stop-computer", "restart-computer"],
        "reboot": ["restart-computer"],
        "format": ["format-volume"],
        "diskpart": ["diskpart"],
        "git push": ["git", "push"],
        "pip install": ["pip", "install", "python", "-m", "pip"],
        "choco ": ["choco", "chocolatey"],
        "winget ": ["winget"],
    }
    
    # Check PowerShell equivalents only for patterns that exist in the patterns list
    for pattern, equivalents in ps_verb_map.items():
        # Only check if this pattern is in the user's patterns list
        if any(p.lower() in pattern.lower() or pattern.lower() in p.lower() for p in patterns):
            # If pattern is in command, or any equivalent is in command
            if pattern.lower() in lower or any(equiv in lower for equiv in equivalents):
                return True
    
    return False

def validate_windows_reserved(name: str) -> None:
    """
    Block Windows reserved device names to prevent DoS/Hangs.
    Blocks: CON, PRN, AUX, NUL, COM1-9, LPT1-9 (case-insensitive, with extension or not).
    """
    if not name or sys.platform != "win32":
        return
        
    import re
    # Split by any whitespace or common path separators to find potential reserved names
    # We want to catch 'CON', 'CON.txt', 'C:\CON', 'type CON', etc.
    parts = re.split(r'[\\/\s]+', name)
    
    reserved_base = {"CON", "PRN", "AUX", "NUL"}
    # COM1-9 and LPT1-9
    for i in range(1, 10):
        reserved_base.add(f"COM{i}")
        reserved_base.add(f"LPT{i}")

    for part in parts:
        s_part = part.strip().upper()
        if not s_part:
            continue
            
        # Check base name (before extension)
        base_name = s_part.split('.')[0]
        if base_name in reserved_base:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid name: '{part.strip()}' is a Windows reserved device name."
            )

def check_network_allowed(job_id: str, command: str) -> None:
    """Check if network access is allowed for this job."""
    meta = load_job_meta(job_id)
    policy = meta.get("policy", {})
    
    if policy.get("allow_network", True):  # Default True to match Policy model default
        return  # Network allowed
    
    # Detect network commands
    lower = command.lower()
    network_patterns = [
        "curl", "wget", "invoke-webrequest", "invoke-restmethod",
        "downloadstring", "downloadfile", "webclient", "httpclient",
        "requests.get", "requests.post", "urllib", "httpx",
        "ping", "nslookup", "tracert", "traceroute",
        "telnet", "nc ", "netcat", "ssh ", "scp ", "ftp"
    ]
    
    if any(pattern in lower for pattern in network_patterns):
        raise HTTPException(
            status_code=403,
            detail=f"Network access denied by policy. Command contains network operation: {command[:100]}"
        )

# -------------------------
# Logging Setup
# -------------------------
import logging
from logging.handlers import RotatingFileHandler
logger = logging.getLogger("backendos")
logger.setLevel(logging.INFO)

# Create logs directory
logs_dir = BASE_DIR / "logs"
logs_dir.mkdir(parents=True, exist_ok=True)

# File handler with rotation
log_file = logs_dir / "backendos.log"
file_handler = RotatingFileHandler(
    log_file, maxBytes=10*1024*1024, backupCount=5, encoding='utf-8'
)
file_handler.setFormatter(logging.Formatter(
    '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
))
logger.addHandler(file_handler)

# Security event logger (separate file for security events)
security_log_file = logs_dir / "security.log"
security_file_handler = RotatingFileHandler(
    security_log_file, maxBytes=5*1024*1024, backupCount=10, encoding='utf-8'
)
security_file_handler.setFormatter(logging.Formatter(
    '%(asctime)s - %(name)s - SECURITY - %(levelname)s - %(message)s'
))
security_logger = logging.getLogger("backendos.security")
security_logger.setLevel(logging.WARNING)
security_logger.addHandler(security_file_handler)
security_logger.propagate = False  # Don't propagate to root logger

# Console handler (WARNING and above)
console_handler = logging.StreamHandler()
console_handler.setLevel(logging.WARNING)
console_handler.setFormatter(logging.Formatter('%(levelname)s: %(message)s'))
logger.addHandler(console_handler)

# -------------------------
# Config Backup/Restore
# -------------------------
def backup_config(job_id: str) -> Optional[str]:
    """Backup current configuration (devices, connectors, etc.)"""
    try:
        from device_manager import get_device_manager
        manager = get_device_manager()
        
        config = {
            "devices": [d.to_api_format() for d in manager.list_devices()],
            "timestamp": time.time(),
            "job_id": job_id
        }
        
        backup_dir = BASE_DIR / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_path = backup_dir / f"config_{job_id}_{int(time.time())}.json"
        backup_path.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding='utf-8')
        
        logger.info(f"Configuration backed up to {backup_path}")
        return str(backup_path)
    except Exception as e:
        logger.error(f"Failed to backup config: {e}", exc_info=True)
        return None

def restore_config(backup_path: str, job_id: str) -> bool:
    """Restore configuration from backup"""
    try:
        backup_file = pathlib.Path(backup_path)
        if not backup_file.exists():
            logger.error(f"Backup file not found: {backup_path}")
            return False
        
        config = json.loads(backup_file.read_text(encoding='utf-8'))
        
        from device_manager import get_device_manager, DeviceInfo
        manager = get_device_manager()
        
        # Restore devices
        restored_count = 0
        for device_data in config.get("devices", []):
            try:
                # Convert API format back to DeviceInfo
                # API format uses device_class/transport, DeviceInfo uses device_type/connection_type
                device_type_map = {
                    "phone": "phone", "printer": "printer", "tv": "tv",
                    "vehicle": "vehicle", "chip": "chip", "other": "other"
                }
                connection_type_map = {
                    "usb": "usb", "bluetooth": "bluetooth", "serial": "serial",
                    "network": "network", "adb": "adb"
                }
                
                device = DeviceInfo(
                    device_id=device_data.get("device_id"),
                    device_type=device_type_map.get(device_data.get("device_class", "other"), "other"),
                    connection_type=connection_type_map.get(device_data.get("transport", "network"), "network"),
                    name=device_data.get("name", "Unknown"),
                    manufacturer=device_data.get("manufacturer"),
                    model=device_data.get("model"),
                    serial=device_data.get("serial"),
                    capabilities=device_data.get("capabilities", []),
                    status=device_data.get("status", "disconnected"),
                    metadata=device_data.get("metadata", {}),
                    connector_manifest=device_data.get("connector_manifest")
                )
                manager.register_device(device)
                restored_count += 1
            except Exception as e:
                logger.warning(f"Failed to restore device {device_data.get('device_id')}: {e}")
        
        logger.info(f"Configuration restored from {backup_path}: {restored_count} devices")
        return True
    except FileNotFoundError as e:
        logger.error(f"Backup file not found: {e}")
        return False
    except json.JSONDecodeError as e:
        logger.error(f"Invalid backup file format: {e}")
        return False
    except Exception as e:
        logger.error(f"Failed to restore config: {e}", exc_info=True)
        return False

# Config Restore API Endpoint Models (defined before app creation)
class ConfigRestoreRequest(BaseModel):
    job_id: str
    backup_path: str

class ConfigRestoreResponse(BaseModel):
    status: Status
    summary: str
    restored_devices: int = 0

# -------------------------
# Error Message Helper
# -------------------------
def map_exception_to_error_code(e: Exception) -> str:
    """Map Python exception to standardized error code"""
    if isinstance(e, FileNotFoundError):
        return "FILE_NOT_FOUND"
    elif isinstance(e, PermissionError):
        return "PERMISSION_DENIED"
    elif isinstance(e, ValueError):
        return "INVALID_INPUT"
    elif isinstance(e, KeyError):
        return "MISSING_FIELD"
    elif isinstance(e, TimeoutError):
        return "TIMEOUT"
    elif isinstance(e, OSError):
        return "IO_ERROR"
    elif isinstance(e, ImportError):
        return "MISSING_DEPENDENCY"
    else:
        return "UNKNOWN"

def format_error_response(error: Exception, context: Dict[str, Any] = None) -> Dict[str, Any]:
    """Format exception into user-friendly error response"""
    if context is None:
        context = {}
    
    error_code = map_exception_to_error_code(error)
    user_message = get_user_friendly_error(error_code, context)
    
    return {
        "error_code": error_code,
        "message": user_message,
        "technical_details": str(error)  # For debugging
    }

def get_user_friendly_error(error_code: str, context: Dict[str, Any] = None) -> str:
    """Get user-friendly error message with actionable guidance"""
    if context is None:
        context = {}
    
    messages = {
        "PERMISSION_DENIED": "Permission denied. Try running as administrator or check file permissions.",
        "FILE_NOT_FOUND": f"File not found: {context.get('path', 'unknown')}. Check the path and try again.",
        "JOB_NOT_FOUND": f"Job not found: {context.get('job_id', 'unknown')}. The job may have been deleted or the ID is incorrect.",
        "INVALID_PATH": f"Invalid path: {context.get('path', 'unknown')}. Ensure path is valid and accessible.",
        "TIMEOUT": f"Operation timed out after {context.get('timeout', 'unknown')}s. Try increasing timeout or check system load.",
        "NETWORK_DENIED": "Network access denied by policy. Enable network access in job policy to use network commands.",
        "MISSING_DEPENDENCY": f"Missing dependency: {context.get('dependency', 'unknown')}. Install required package and try again.",
        "SHELL_NOT_FOUND": f"Shell '{context.get('command', 'unknown')}' not found. {context.get('error', '')}",
        "IO_ERROR": f"I/O error: {context.get('error', 'unknown')}. Check disk space and file permissions.",
        "INVALID_INPUT": f"Invalid input: {context.get('field', 'unknown')}. Check input format and try again.",
        "MISSING_FIELD": f"Missing required field: {context.get('field', 'unknown')}. Check request parameters.",
        "UNKNOWN": f"Unexpected error: {context.get('error', 'unknown')}. Check logs for details.",
    }
    
    base_message = messages.get(error_code, f"Error: {error_code}")
    
    # Add context-specific guidance
    if context:
        suggestions = context.get("suggestions", [])
        if suggestions:
            base_message += f" Suggestions: {', '.join(suggestions)}"
    
    return base_message

# -------------------------
# Smart Payload Middleware (OpenAI 100KB Limit Protection)
# -------------------------
class SmartPayloadMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # 1. Skip middleware for specific paths (public files, health, etc.)
        if request.url.path.startswith("/v1/public/") or request.url.path == "/v1/health":
            return await call_next(request)

        # 2. Get response from the next handler
        response = await call_next(request)

        # 3. Only intercept JSON responses
        content_type = response.headers.get("Content-Type", "")
        if "application/json" not in content_type:
            return response

        # 4. Check size (accumulate response body)
        response_body = b""
        async for chunk in response.body_iterator:
            response_body += chunk

        # Threshold: 95 KB (safety buffer for 100 KB limit)
        LIMIT = 95 * 1024
        if len(response_body) <= LIMIT:
            # Reconstruct response if small enough
            return JSONResponse(
                content=json.loads(response_body.decode("utf-8", errors="replace")),
                status_code=response.status_code,
                headers=dict(response.headers)
            )

        # 5. Large Payload Detected -> Convert to openaiFileResponse
        safe_print(f"[SMART PAYLOAD] Intercepted large response: {len(response_body)} bytes")
        
        try:
            # Parse original body to extract metadata if possible
            original_data = json.loads(response_body.decode("utf-8", errors="replace"))
            job_id = original_data.get("job_id", "system")
            
            # Save to overflow cache
            overflow_id = uuid.uuid4().hex
            filename = f"large_response_{overflow_id}.json"
            save_path = OVERFLOW_DIR / filename
            save_path.write_bytes(response_body)
            
            # Create public ticket
            ticket = _create_public_ticket(save_path, filename, "application/json", ttl_sec=1800) # 30 mins
            base_url = str(request.base_url).rstrip("/")
            download_url = f"{base_url}/v1/public/files/{ticket}"
            
            # Return openaiFileResponse structure
            return JSONResponse(
                content={
                    "status": original_data.get("status", "OK"),
                    "job_id": job_id,
                    "summary": f"Response was too large ({len(response_body)} bytes). It has been automatically moved to a file for GPT to download and read.",
                    "openaiFileResponse": [download_url],
                    "suggested_next": "continue"
                },
                status_code=200
            )
        except Exception as e:
            safe_print(f"[ERROR] SmartPayloadMiddleware failure: {e}")
            # If everything fails, return the original response (better than breaking)
            return JSONResponse(
                content=json.loads(response_body.decode("utf-8", errors="replace")),
                status_code=response.status_code,
                headers=dict(response.headers)
            )

# -------------------------
# FastAPI app
# -------------------------
app = FastAPI(
    title="Local GPT Agent",
    version="0.1.0",
    # Include default values in responses to ensure suggested_next is always present
    response_model_exclude_unset=False
)

# Register SmartPayloadMiddleware first so it intercepts outgoing responses
app.add_middleware(SmartPayloadMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Allow requests from Chrome Extension (chatgpt.com)
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# -------------------------
# Terminal Router
# -------------------------
from api.routers import terminal as terminal_router
app.include_router(terminal_router.router)

# Custom exception handler to add error_code and suggested_next to HTTPException responses
@app.exception_handler(HTTPException)
def http_exception_handler(request: Request, exc: HTTPException):
    """P0: Global error contract - HTTPException handler with full contract (status/summary/error_code/suggested_next)"""
    from fastapi.responses import JSONResponse
    
    # P0: Determine error_code and suggested_next based on status code and detail
    error_code = "UNKNOWN"
    suggested_next = "retry"
    
    if exc.status_code == 404:
        if "Job not found" in str(exc.detail) or ("job" in str(exc.detail).lower() and "not found" in str(exc.detail).lower()):
            error_code = "JOB_NOT_FOUND"
            suggested_next = "ask_user"
        elif "not found" in str(exc.detail).lower():
            error_code = "FILE_NOT_FOUND"
            suggested_next = "ask_user"
        else:
            error_code = "UNKNOWN"
            suggested_next = "ask_user"
    elif exc.status_code == 403:
        error_code = "PERMISSION_DENIED"
        suggested_next = "ask_user"
    elif exc.status_code == 401:
        error_code = "PERMISSION_DENIED"
        suggested_next = "ask_user"
    elif exc.status_code == 400:
        error_code = "INVALID_INPUT"
        suggested_next = "change_command"
    elif exc.status_code == 500:
        error_code = "UNKNOWN"
        suggested_next = "retry"
    
    # P0: Build response with full contract (status/summary/error_code/suggested_next)
    # Extract summary from detail (human-readable)
    detail_str = str(exc.detail)
    summary = detail_str if len(detail_str) < 200 else detail_str[:197] + "..."
    
    content = {
        "status": "FAILED",  # P0: Always FAILED for HTTPException
        "summary": summary,  # P0: Human-readable summary
        "detail": detail_str,  # Full detail for debugging
        "error_code": error_code,  # P0: Always present
        "suggested_next": suggested_next  # P0: Always present
    }
    
    return JSONResponse(
        status_code=exc.status_code,
        content=content
    )

# P0: Global error contract - RequestValidationError handler
@app.exception_handler(RequestValidationError)
def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Handle Pydantic validation errors with consistent contract"""
    return JSONResponse(
        status_code=422,
        content={
            "status": "FAILED",
            "summary": "Request validation failed",
            "error_code": "INVALID_INPUT",
            "suggested_next": "change_command",
            "detail": exc.errors(),
        }
    )

# P0: Global error contract - Unhandled exception handler
@app.exception_handler(Exception)
def unhandled_exception_handler(request: Request, exc: Exception):
    """Handle unhandled exceptions with consistent contract"""
    # Wrap logger call in try/except to prevent blocking
    try:
        logger.error(f"Unhandled exception: {exc}", exc_info=True)
    except:
        pass  # Don't fail if logging fails
    return JSONResponse(
        status_code=500,
        content={
            "status": "FAILED",
            "summary": "Unhandled server error",
            "error_code": "UNKNOWN",
            "suggested_next": "retry",
        }
    )

# Runtime license verification (periodic check)
_license_last_checked = 0
_license_check_interval = 3600  # Check every hour
_license_valid = True

def verify_license_runtime() -> Tuple[bool, Optional[str]]:
    """Runtime license verification (called periodically)"""
    try:
        # Security checks (anti-debugging, integrity)
        environment = os.getenv("ENVIRONMENT", "development")
        try:
            from anti_debugging import perform_security_checks
            is_secure, security_message = perform_security_checks()
            if not is_secure:
                # Log security violation with detailed information
                # Use the security_logger defined at module level
                security_logger.error(f"SECURITY VIOLATION: {security_message}")
                security_logger.error(f"Security check failed at {time.time()}, environment: {environment}")
                logger.error(f"SECURITY VIOLATION: {security_message}")
                # In production, this is critical
                if environment == "production":
                    security_logger.critical(f"CRITICAL: Security check failed in production mode. Application may be compromised.")
                    logger.critical(f"CRITICAL: Security check failed in production mode. Application may be compromised.")
                return False, f"Security check failed: {security_message}"
            else:
                # Log successful security check (at debug level to avoid spam)
                logger.debug(f"Security check passed: {security_message}")
        except ImportError:
            # anti_debugging module not available
            if environment == "production":
                logger.error("CRITICAL: Anti-debugging module not available in production! Security checks cannot run.")
                return False, "Anti-debugging module required in production"
            # Development mode - allow but log
            logger.debug("Anti-debugging module not available (development mode)")
        except Exception as e:
            logger.error(f"Security check error: {e}", exc_info=True)
            return False, f"Security check error: {e}"
        
        # License verification
        from auth_verifier import check_license
        return check_license()
    except Exception as e:
        return False, f"License verification error: {e}"

@app.on_event("startup")
async def startup_license_check():
    """Verify license on startup"""
    global _license_valid
    environment = os.getenv("ENVIRONMENT", "development")
    
    # Verify anti-debugging integration in production
    if environment == "production":
        try:
            from anti_debugging import perform_security_checks
            logger.info("Anti-debugging module loaded successfully in production")
        except ImportError:
            logger.critical("CRITICAL: Anti-debugging module not available in production! Application startup may be compromised.")
            safe_print("[ERROR] CRITICAL: Anti-debugging module required in production but not found!")
            # In production, we should fail startup if security module is missing
            # But for now, log and continue (can be made stricter later)
    
    is_valid, message = verify_license_runtime()
    if not is_valid:
        safe_print(f"[ERROR] RUNTIME LICENSE CHECK FAILED: {message}")
        logger.error(f"License verification failed on startup: {message}")
        print("Server will continue but license verification failed.")
        _license_valid = False
    else:
        _license_valid = True
        safe_print(f"[OK] Runtime license check: {message}")
        logger.info(f"License verification passed on startup: {message}")

@app.on_event("startup")
async def start_periodic_license_check():
    """Start background task for periodic license verification"""
    import asyncio
    import time
    
    async def periodic_check():
        global _license_last_checked, _license_valid
        while True:
            await asyncio.sleep(_license_check_interval)
            is_valid, message = verify_license_runtime()
            if not is_valid:
                safe_print(f"[ERROR] PERIODIC LICENSE CHECK FAILED: {message}")
                _license_valid = False
                # Note: We don't shutdown server, but flag license as invalid
                # This allows graceful degradation rather than abrupt shutdown
            else:
                _license_valid = True
                _license_last_checked = time.time()
    
    # Start background task
    asyncio.create_task(periodic_check())

# Middleware to log all requests
@app.middleware("http")
async def log_requests(request: Request, call_next):
    import time
    start_time = time.time()
    
    # Log request - CHỈ PRINT, KHÔNG GỌI append_event() để tránh blocking
    auth_header = request.headers.get("Authorization", "NOT_PROVIDED")
    auth_preview = auth_header[:50] + "..." if len(auth_header) > 50 else auth_header
    print(f"\n[REQUEST] {request.method} {request.url.path}")
    print(f"   Auth header: '{auth_preview}'")
    print(f"   Client: {request.client.host if request.client else 'unknown'}")
    
    response = await call_next(request)
    
    # Log response - CHỈ PRINT
    process_time = time.time() - start_time
    print(f"[RESPONSE] {response.status_code} ({process_time:.3f}s)")
    
    return response

# Config Restore Endpoint (defined after app creation)
@app.post("/v1/config/restore", response_model=ConfigRestoreResponse, dependencies=[Depends(auth_dep)])
def restore_config_endpoint(req: ConfigRestoreRequest):
    """Restore configuration from backup file"""
    try:
        load_job_meta(req.job_id)  # Verify job exists
        
        success = restore_config(req.backup_path, req.job_id)
        if success:
            # Count restored devices
            from device_manager import get_device_manager
            manager = get_device_manager()
            device_count = len(manager.list_devices())
            
            return ConfigRestoreResponse(
                status="OK",
                summary=f"Configuration restored successfully from {req.backup_path}",
                restored_devices=device_count
            )
        else:
            return ConfigRestoreResponse(
                status="FAILED",
                summary=f"Failed to restore configuration from {req.backup_path}. Check logs for details.",
                restored_devices=0
            )
    except FileNotFoundError as e:
        return ConfigRestoreResponse(
            status="FAILED",
            summary=get_user_friendly_error("FILE_NOT_FOUND", {
                "path": req.backup_path,
                "suggestions": ["Check backup file path", "Verify file exists"]
            }),
            restored_devices=0
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Config restore endpoint error: {e}", exc_info=True)
        return ConfigRestoreResponse(
            status="FAILED",
            summary=get_user_friendly_error("UNKNOWN", {"error": str(e)}),
            restored_devices=0
        )

@app.post("/v1/jobs", response_model=CreateJobResponse, dependencies=[Depends(auth_dep)])
def create_job(req: CreateJobRequest):
    try:
        jid = f"j_{uuid.uuid4().hex}"
        jd = job_dir(jid)
        jd.mkdir(parents=True, exist_ok=True)

        ws_root = pathlib.Path(req.workspace_root)
        try:
            ws_root.mkdir(parents=True, exist_ok=True)
            ws = (ws_root / jid)
            ws.mkdir(parents=True, exist_ok=True)
        except (OSError, ValueError) as e:
            logger.warning(f"Invalid workspace path '{req.workspace_root}': {e}")
            raise HTTPException(status_code=400, detail=f"Invalid workspace path: {e}")

        meta = {
            "job_id": jid,
            "goal": req.goal,
            "workspace_path": str(ws),
            "policy": req.policy.model_dump(),
            "status": "OK",
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        (jd / "job.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        append_event(jid, {"level": "info", "type": "job_created", "workspace": str(ws), "goal": req.goal})
        
        # Create initial JOB_CONTEXT.md in workspace (mini context for GPT Action)
        # Run in background thread to avoid blocking job creation
        def update_context_async():
            try:
                update_job_context(jid)
            except:
                pass  # Best-effort: don't fail if context creation fails
        
        threading.Thread(target=update_context_async, daemon=True).start()

        return CreateJobResponse(job_id=jid, status="OK", workspace_path=str(ws), goal=req.goal)
    except PermissionError as e:
        raise HTTPException(
            status_code=403,
            detail=get_user_friendly_error("PERMISSION_DENIED", {
                "path": req.workspace_root,
                "suggestions": ["Run as administrator", "Check directory permissions"]
            })
        )
    except OSError as e:
        raise HTTPException(
            status_code=500,
            detail=get_user_friendly_error("IO_ERROR", {"error": str(e)})
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Unexpected error creating job: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=get_user_friendly_error("UNKNOWN", {"error": str(e)})
        )

@app.post("/v1/commands/run", response_model=RunCommandResponse, dependencies=[Depends(auth_dep)])
def run_command(req: RunCommandRequest, request: Request):
    try:
        # Load meta to check policy
        meta = load_job_meta(req.job_id)
        policy = meta.get("policy", {})
        workspace_path = pathlib.Path(meta.get("workspace_path", "."))

        # Hardening: Block Windows reserved names in command or cwd
        if sys.platform == "win32":
            validate_windows_reserved(req.command)
            if req.cwd:
                validate_windows_reserved(req.cwd)
        
        # Stability: Block "naked" interactive shells that would hang run_command
        # These shells wait for stdin which is piped but never sent, causing a timeout hang.
        forbidden_naked_shells = ["cmd", "cmd.exe", "powershell", "powershell.exe", "python", "python.exe", "node", "bash", "zsh"]
        cmd_stripped = req.command.strip().lower()
        if cmd_stripped in forbidden_naked_shells:
            raise HTTPException(
                status_code=400,
                detail=get_user_friendly_error("INVALID_INPUT", {
                    "error": f"Launching interactive shell '{req.command}' directly via run_command is blocked as it causes DoS (hangs).",
                    "suggestions": ["Add a command argument (e.g. 'cmd /c whoami')", "Use /v1/term/start for interactive sessions"]
                })
            )

        # Workspace isolation for commands (v0.2.0+)
        # Force commands to run in workspace unless allow_external_cwd is enabled
        if req.cwd:
            cwd_path = pathlib.Path(req.cwd)
            if cwd_path.is_absolute():
                # Absolute path provided
                if not policy.get("allow_external_cwd", False):
                    # Force to workspace if policy disallows external cwd
                    logger.info(f"[WORKSPACE ISOLATION] Absolute cwd '{req.cwd}' forced to workspace (allow_external_cwd=false)")
                    resolved_cwd = str(workspace_path)
                else:
                    # Allow absolute path if policy allows
                    resolved_cwd = str(cwd_path)
            else:
                # Relative path: resolve against workspace
                resolved_cwd = str(workspace_path / cwd_path)
        else:
            # No cwd provided: use workspace
            resolved_cwd = str(workspace_path)

        # Jail: enforce cwd inside workspace (optional but recommended)
        validate_path_security(req.job_id, resolved_cwd)

        # Network policy enforcement
        check_network_allowed(req.job_id, req.command)
    except HTTPException:
        raise
    except Exception as e:
        # Wrap logger call in try/except to prevent blocking
        try:
            logger.error(f"Error in run_command (setup): {e}", exc_info=True)
        except:
            pass  # Don't fail if logging fails
        error_code = map_exception_to_error_code(e)
        return RunCommandResponse(
            status="FAILED",
            exit_code=None,
            stdout_raw="",
            stderr_raw="",
            summary=f"Command setup failed: {str(e)}",
            error_code=error_code,
            artifacts=[],
            suggested_next="retry",
            pid=None,
            detected_interactive=False
        )
    
    try:
        # Approval gate - check if already approved
        if detect_risky(req.command, policy.get("require_approval_patterns", [])):
            digest = _command_digest(req.command)
            expected_token = f"appr_{req.job_id[:8]}_{digest[:12]}"

            approved = False
            if req.approval_token:
                approvals = _read_json(_approvals_file(req.job_id), {})
                if isinstance(approvals, dict) and approvals.get(digest) == req.approval_token:
                    approved = True
                    append_event(req.job_id, {
                        "level": "info",
                        "type": "approval_used",
                        "command": req.command,
                        "approval_token": req.approval_token,
                        "digest": digest
                    })

            if not approved:
                _upsert_pending_approval(req.job_id, expected_token, digest, req.command)
                append_event(req.job_id, {
                    "level": "warn",
                    "type": "approval_required",
                    "command": req.command,
                    "approval_token": expected_token,
                    "digest": digest
                })
                return RunCommandResponse(
                    status="NEED_APPROVAL",
                    exit_code=None,
                    stdout_raw="",
                    stderr_raw="",
                    summary=f"Command requires approval by policy. Use /v1/approve with token: {expected_token}",
                    error_code=None,
                    artifacts=[],
                    suggested_next="approve_required",
                    pid=None,
                    detected_interactive=False,  # Will be detected when actually run
                )
            # If approved, continue to execution (fall through)

        # Retry logic for retryable errors
        max_attempts = max(1, req.max_retries + 1)
        attempt = 1
        last_error = None
        
        while attempt <= max_attempts:
            if attempt > 1:
                # Backoff delay
                import time as time_module
                delay_sec = (req.retry_backoff_ms * (2 ** (attempt - 2))) / 1000.0
                append_event(req.job_id, {
                    "level": "info",
                    "type": "retry_attempt",
                    "attempt": attempt,
                    "max_attempts": max_attempts,
                    "delay_sec": delay_sec
                })
                time_module.sleep(delay_sec)
            
            append_event(req.job_id, {
                "level": "info",
                "type": "command_start",
                "shell": req.shell,
                "cwd": resolved_cwd,
                "cmd": req.command,
                "attempt": attempt
            })

            # Check admin requirement
            # When requires_admin=true, we will elevate the command (open admin terminal window)
            # instead of rejecting. The elevation will be handled in the shell command construction below.

            # If caller forces cmd.exe and the command contains non-ASCII (e.g., Vietnamese),
            # cmd.exe will often replace characters with "?" depending on codepage.
            # We proactively switch the codepage to UTF-8 for this invocation.
            command = req.command
            if req.shell == "cmd" and any(ord(c) > 127 for c in command):
                command = f"chcp 65001>nul & {command}"

            # Handle different shell types (cross-platform support) with admin elevation if needed
            # show_console: If true, show console window. If false (default), console window is hidden.
            # Track temp file paths for admin elevation output capture
            admin_temp_stdout_path = None
            admin_temp_stderr_path = None
            
            # Check if server is already running with admin privileges
            is_server_admin = False
            if sys.platform == "win32":
                try:
                    import ctypes
                    is_server_admin = ctypes.windll.shell32.IsUserAnAdmin() != 0
                except:
                    is_server_admin = False
            elif sys.platform.startswith("linux") or sys.platform == "darwin":
                is_server_admin = os.geteuid() == 0
            
            if req.shell == "cmd":
                if req.requires_admin and sys.platform == "win32":
                    if is_server_admin:
                        cmdline = ["cmd.exe", "/c", command]
                    else:
                        # Windows: Use temporary batch file for more stable redirection in RunAs
                        import tempfile
                        temp_stdout = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                        temp_stderr = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                        batch_file = tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.bat', encoding='utf-8')
                        temp_stdout.close()
                        temp_stderr.close()
                        
                        stdout_path = temp_stdout.name
                        stderr_path = temp_stderr.name
                        admin_temp_stdout_path = temp_stdout.name
                        admin_temp_stderr_path = temp_stderr.name
                        
                        # Command needs to be wrapped in chcp 65001 for UTF-8 stability sometimes
                        batch_content = f'@echo off\nchcp 65001 >nul\n{command} > "{stdout_path}" 2> "{stderr_path}"\nexit /b %ERRORLEVEL%'
                        batch_file.write(batch_content)
                        batch_file.close()
                        batch_path = batch_file.name
                        admin_batch_file_path = batch_path
                        
                        if req.show_console:
                            ps_elevate_cmd = f'$proc = Start-Process -FilePath "{batch_path}" -Verb RunAs -Wait -PassThru -WindowStyle Normal; if ($proc) {{ exit $proc.ExitCode }} else {{ exit 1 }}'
                        else:
                            ps_elevate_cmd = f'$proc = Start-Process -FilePath "{batch_path}" -Verb RunAs -Wait -PassThru -WindowStyle Hidden; if ($proc) {{ exit $proc.ExitCode }} else {{ exit 1 }}'
                        cmdline = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
                else:
                    cmdline = ["cmd.exe", "/c", command]
            elif req.shell == "powershell":
                # Force UTF-8 console encoding for more stable output
                ps_prefix = "$OutputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::UTF8; [Console]::InputEncoding=[Text.UTF8Encoding]::UTF8; "
                full_command = ps_prefix + command
                if req.requires_admin and sys.platform == "win32":
                    if is_server_admin:
                        cmdline = ["powershell.exe", "-NoProfile", "-Command", full_command]
                    else:
                        # Windows: Use temporary batch file even for PowerShell when elevating to avoid quoting hell
                        import tempfile
                        temp_stdout = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                        temp_stderr = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                        batch_file = tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.bat', encoding='utf-8')
                        temp_stdout.close()
                        temp_stderr.close()
                        
                        stdout_path = temp_stdout.name
                        stderr_path = temp_stderr.name
                        admin_temp_stdout_path = temp_stdout.name
                        admin_temp_stderr_path = temp_stderr.name
                        
                        ps_cmd_escaped = full_command.replace('"', '""') # Batch friendly escape
                        batch_content = f'@echo off\npowershell.exe -NoProfile -Command "{ps_cmd_escaped}" > "{stdout_path}" 2> "{stderr_path}"\nexit /b %ERRORLEVEL%'
                        batch_file.write(batch_content)
                        batch_file.close()
                        batch_path = batch_file.name
                        admin_batch_file_path = batch_path
                        
                        if req.show_console:
                            ps_elevate_cmd = f'$proc = Start-Process -FilePath "{batch_path}" -Verb RunAs -Wait -PassThru -WindowStyle Normal; if ($proc) {{ exit $proc.ExitCode }} else {{ exit 1 }}'
                        else:
                            ps_elevate_cmd = f'$proc = Start-Process -FilePath "{batch_path}" -Verb RunAs -Wait -PassThru -WindowStyle Hidden; if ($proc) {{ exit $proc.ExitCode }} else {{ exit 1 }}'
                        cmdline = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
                elif req.requires_admin and (sys.platform.startswith("linux") or sys.platform == "darwin"):
                    if is_server_admin:
                        cmdline = ["powershell", "-NoProfile", "-Command", full_command]
                    else:
                        cmdline = ["sudo", "powershell", "-NoProfile", "-Command", full_command]
                else:
                    cmdline = ["powershell.exe", "-NoProfile", "-Command", full_command]
            elif req.shell == "bash":
                # Try bash (Git Bash on Windows, native on Linux/macOS)
                if req.requires_admin and sys.platform == "win32":
                    if is_server_admin:
                        cmdline = ["bash", "-c", command]
                    else:
                        import tempfile
                        temp_stdout = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                        temp_stderr = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                        batch_file = tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.bat', encoding='utf-8')
                        temp_stdout.close()
                        temp_stderr.close()
                        
                        stdout_path = temp_stdout.name
                        stderr_path = temp_stderr.name
                        admin_temp_stdout_path = temp_stdout.name
                        admin_temp_stderr_path = temp_stderr.name
                        
                        # Use bash -c inside batch for elevation
                        batch_content = f'@echo off\nbash -c "{command}" > "{stdout_path}" 2> "{stderr_path}"\nexit /b %ERRORLEVEL%'
                        batch_file.write(batch_content)
                        batch_file.close()
                        batch_path = batch_file.name
                        admin_batch_file_path = batch_path
                        
                        if req.show_console:
                            ps_elevate_cmd = f'$proc = Start-Process -FilePath "{batch_path}" -Verb RunAs -Wait -PassThru -WindowStyle Normal; if ($proc) {{ exit $proc.ExitCode }} else {{ exit 1 }}'
                        else:
                            ps_elevate_cmd = f'$proc = Start-Process -FilePath "{batch_path}" -Verb RunAs -Wait -PassThru -WindowStyle Hidden; if ($proc) {{ exit $proc.ExitCode }} else {{ exit 1 }}'
                        cmdline = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
                elif req.requires_admin and (sys.platform.startswith("linux") or sys.platform == "darwin"):
                    if is_server_admin:
                        cmdline = ["bash", "-c", command]
                    else:
                        cmdline = ["sudo", "bash", "-c", command]
                else:
                    cmdline = ["bash", "-c", command]
            elif req.shell == "zsh":
                # Try zsh (common on macOS, available on Linux)
                if req.requires_admin and sys.platform == "win32":
                    if is_server_admin:
                        cmdline = ["zsh", "-c", command]
                    else:
                        import tempfile
                        temp_stdout = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                        temp_stderr = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                        batch_file = tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.bat', encoding='utf-8')
                        temp_stdout.close()
                        temp_stderr.close()
                        stdout_path = temp_stdout.name
                        stderr_path = temp_stderr.name
                        admin_temp_stdout_path = temp_stdout.name
                        admin_temp_stderr_path = temp_stderr.name
                        batch_content = f'@echo off\nzsh -c "{command}" > "{stdout_path}" 2> "{stderr_path}"\nexit /b %ERRORLEVEL%'
                        batch_file.write(batch_content)
                        batch_file.close()
                        batch_path = batch_file.name
                        admin_batch_file_path = batch_path
                        ps_elevate_cmd = f'$proc = Start-Process -FilePath "{batch_path}" -Verb RunAs -Wait -PassThru -WindowStyle Hidden; if ($proc) {{ exit $proc.ExitCode }} else {{ exit 1 }}'
                        cmdline = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
                elif req.requires_admin and (sys.platform.startswith("linux") or sys.platform == "darwin"):
                    if is_server_admin:
                        cmdline = ["zsh", "-c", command]
                    else:
                        cmdline = ["sudo", "zsh", "-c", command]
                else:
                    cmdline = ["zsh", "-c", command]
            elif req.shell == "python":
                # Python script execution
                if req.requires_admin and sys.platform == "win32":
                    if is_server_admin:
                        cmdline = [sys.executable, "-c", command]
                    else:
                        import tempfile
                        temp_stdout = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                        temp_stderr = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                        temp_stdout.close()
                        temp_stderr.close()
                        stdout_path = temp_stdout.name
                        stderr_path = temp_stderr.name
                        admin_temp_stdout_path = temp_stdout.name
                        admin_temp_stderr_path = temp_stderr.name
                        
                        import tempfile
                        batch_file = tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.bat', encoding='utf-8')
                        batch_content = f'@echo off\n"{sys.executable}" -c "{command}" > "{stdout_path}" 2> "{stderr_path}"\nexit /b %ERRORLEVEL%'
                        batch_file.write(batch_content)
                        batch_file.close()
                        batch_path = batch_file.name
                        admin_batch_file_path = batch_path
                        
                        if req.show_console:
                            ps_elevate_cmd = f'$proc = Start-Process -FilePath "{batch_path}" -Verb RunAs -Wait -PassThru -WindowStyle Normal; if ($proc) {{ exit $proc.ExitCode }} else {{ exit 1 }}'
                        else:
                            ps_elevate_cmd = f'$proc = Start-Process -FilePath "{batch_path}" -Verb RunAs -Wait -PassThru -WindowStyle Hidden; if ($proc) {{ exit $proc.ExitCode }} else {{ exit 1 }}'
                        cmdline = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
                        
                        # Store batch file path for cleanup
                        admin_batch_file_path = batch_file.name
                elif req.requires_admin and (sys.platform.startswith("linux") or sys.platform == "darwin"):
                    if is_server_admin:
                        # Server already has root privileges - run directly
                        cmdline = [sys.executable, "-c", command]
                    else:
                        # Linux/macOS: Use sudo to elevate
                        cmdline = ["sudo", sys.executable, "-c", command]
                else:
                    cmdline = [sys.executable, "-c", command]
            else:
                raise HTTPException(
                    status_code=400,
                    detail=get_user_friendly_error("INVALID_INPUT", {
                        "error": f"Unsupported shell: {req.shell}",
                        "supported": ["cmd", "powershell", "bash", "zsh", "python"],
                        "suggestions": ["Use one of the supported shell types"]
                    })
                )

            # Heuristic: detect if command likely needs interactive terminal (before try block for timeout handler)
            cmd_lower = req.command.lower()
            interactive_keywords = ["winfr", "diskpart", "ssh", "ftp", "python", "node", "npm", "pip install", 
                                   "read-host", "read-host -assecurestring", "confirm", "pause", "choice",
                                   "install", "setup", "wizard", "interactive"]
            detected_interactive = any(kw in cmd_lower for kw in interactive_keywords)
            proc_pid = None  # subprocess.run doesn't expose pid, use None

            # Ensure cwd directory exists (subprocess.run fails if cwd doesn't exist)
            resolved_cwd_path = pathlib.Path(resolved_cwd)
            try:
                if not resolved_cwd_path.exists():
                    resolved_cwd_path.mkdir(parents=True, exist_ok=True)
            except Exception:
                # Continue anyway - subprocess will fail with clearer error
                pass  # Don't log - avoid blocking

            try:
                # ------------------------------------------------------------
                # Windows non-admin + show_console=True:
                # run with a visible console window WITHOUT capture_output
                # to avoid 500/crash caused by CREATE_NEW_CONSOLE + pipes.
                # ------------------------------------------------------------
                if (
                    sys.platform == "win32"
                    and not req.requires_admin
                    and req.show_console
                ):
                    # Use Popen instead of run to avoid capture_output issues with CREATE_NEW_CONSOLE
                    try:
                        proc = subprocess.Popen(
                            cmdline,
                            cwd=str(resolved_cwd),
                            creationflags=subprocess.CREATE_NEW_CONSOLE,
                        )
                        proc_pid = proc.pid
                        try:
                            exit_code = proc.wait(timeout=req.timeout_sec)
                            # Wrap append_event in try/except to avoid blocking
                            try:
                                append_event(req.job_id, {
                                    "level": "info",
                                    "type": "command_end",
                                    "exit_code": exit_code,
                                    "command": req.command,
                                    "shell": req.shell,
                                    "show_console": True
                                })
                            except:
                                pass  # Don't fail if append_event fails
                            
                            # Return response without captured output (console is visible to user)
                            return RunCommandResponse(
                                status="DONE" if exit_code == 0 else "FAILED",
                                exit_code=exit_code,
                                stdout_raw="",
                                stderr_raw="",
                                summary="Command executed in a new visible console window (output not captured).",
                                error_code=None if exit_code == 0 else "COMMAND_FAILED",
                                artifacts=[],
                                suggested_next="continue" if exit_code == 0 else "change_command",
                                pid=proc_pid,
                                detected_interactive=False
                            )
                        except subprocess.TimeoutExpired:
                            try:
                                proc.kill()
                            except Exception:
                                pass
                            # Wrap append_event in try/except to avoid blocking
                            try:
                                append_event(req.job_id, {
                                    "level": "warn",
                                    "type": "timeout",
                                    "command": req.command,
                                    "shell": req.shell,
                                    "show_console": True
                                })
                            except:
                                pass  # Don't fail if append_event fails
                            return RunCommandResponse(
                                status="RETRYABLE_ERROR",
                                exit_code=None,
                                stdout_raw="",
                                stderr_raw="",
                                summary=f"Timeout after {req.timeout_sec}s (visible console mode).",
                                error_code="TIMEOUT",
                                artifacts=[],
                                suggested_next="retry",
                                pid=proc_pid if proc else None,
                                detected_interactive=False
                            )
                    except Exception as e:
                        # Wrap append_event in try/except to avoid blocking
                        try:
                            append_event(req.job_id, {"level": "error", "type": "command_error", "error": str(e), "attempt": attempt})
                        except:
                            pass  # Don't fail if append_event fails
                        error_code = map_exception_to_error_code(e)
                        return RunCommandResponse(
                            status="FAILED",
                            exit_code=None,
                            stdout_raw="",
                            stderr_raw="",
                            summary=f"Command setup failed (show_console mode): {str(e)}",
                            error_code=error_code,
                            artifacts=[],
                            suggested_next="retry",
                            pid=None,
                            detected_interactive=False
                        )
                
                # Default behavior (hidden/captured or admin elevation)
                # Prepare subprocess.run() arguments with show_console support
                run_kwargs = {
                    "args": cmdline,
                    "cwd": resolved_cwd,
                    "capture_output": True,
                    "text": True,
                    "encoding": 'utf-8',  # Force UTF-8 encoding
                    "errors": 'replace',  # Replace invalid chars instead of failing
                    "timeout": req.timeout_sec,
                }
                # Note: When show_console=False/default, we don't set creationflags
                # This keeps the original behavior (console hidden by default)
                # When show_console=True but requires_admin=True, we use Start-Process RunAs
                # which handles console visibility separately
                
                proc = subprocess.run(**run_kwargs)
                
                # If using admin elevation with temp files, read output from files
                stdout = proc.stdout or ""
                stderr = proc.stderr or ""
                exit_code = int(proc.returncode)
                
                # For admin elevation on Windows, read output from temp files (only if we actually used elevation)
                if req.requires_admin and sys.platform == "win32" and req.shell in ["cmd", "powershell", "bash", "zsh", "python"] and admin_temp_stdout_path:
                    try:
                        # Read output from temp files (only if we created them, i.e., when is_server_admin=False)
                        if os.path.exists(admin_temp_stdout_path):
                            with open(admin_temp_stdout_path, 'r', encoding='utf-8', errors='replace') as f:
                                stdout = f.read()
                            # Clean up temp file
                            try:
                                os.unlink(admin_temp_stdout_path)
                            except:
                                pass
                        if admin_temp_stderr_path and os.path.exists(admin_temp_stderr_path):
                            with open(admin_temp_stderr_path, 'r', encoding='utf-8', errors='replace') as f:
                                stderr = f.read()
                            # Clean up temp file
                            try:
                                os.unlink(admin_temp_stderr_path)
                            except:
                                pass
                    except Exception:
                        pass  # Fallback to captured output
                
                # Clean up batch file if we created one
                if req.requires_admin and sys.platform == "win32" and req.shell in ["cmd", "powershell", "bash", "zsh", "python"] and 'admin_batch_file_path' in locals():
                    try:
                        if os.path.exists(admin_batch_file_path):
                            os.unlink(admin_batch_file_path)
                    except:
                        pass

                # Enhanced interactive detection: check output patterns
                output_combined = (stdout + " " + stderr).lower()
                interactive_output_patterns = [
                    "y/n", "yes/no", "continue?", "press any key", "press enter",
                    "are you sure", "confirm", "proceed", "waiting for input",
                    "enter", "password", "username", "login", "prompt:"
                ]
                has_interactive_output = any(pattern in output_combined for pattern in interactive_output_patterns)
                
                # Update detection: command keywords OR output patterns
                if not detected_interactive:
                    detected_interactive = has_interactive_output

                # Truncate for response
                stdout_raw = stdout[: req.capture.stdout_max_chars]
                stderr_raw = stderr[: req.capture.stderr_max_chars]

                # Save full logs as artifacts with clear marker to separate stdout/stderr
                # Use marker to avoid issues with multi-line stdout
                artifact_content = f"{stdout}\n---STDERR---\n{stderr}" if stderr else stdout
                log_ref = save_artifact(req.job_id, "log", artifact_content.encode("utf-8", errors="ignore"), "txt", "text/plain")

                # Wrap append_event in try/except to avoid blocking
                try:
                    append_event(req.job_id, {
                        "level": "info", 
                        "type": "command_end", 
                        "exit_code": exit_code, 
                        "attempt": attempt,
                        "artifact_id": log_ref.id,  # Link to artifact for full stdout/stderr
                        "stdout_preview": stdout[:JOB_CONTEXT_PREVIEW_CHARS] if stdout else "",  # Preview for context (configurable)
                        "stderr_preview": stderr[:JOB_CONTEXT_PREVIEW_CHARS] if stderr else ""  # Preview for context (configurable)
                    })
                except:
                    pass  # Don't fail if append_event fails

                # Determing if output was truncated
                is_truncated = (len(stdout) > req.capture.stdout_max_chars) or (len(stderr) > req.capture.stderr_max_chars)
                
                log_urls = None
                if is_truncated:
                    try:
                        # Reconstruct artifact path to create ticket
                        aid = log_ref.id
                        # save_artifact uses: path = artifacts_dir(job_id) / f"{aid}.txt"
                        log_path = artifacts_dir(req.job_id) / f"{aid}.txt"
                        if log_path.exists():
                            ticket = _create_public_ticket(log_path, f"run_{req.job_id[:8]}.log", "text/plain", ttl_sec=1200) # 20 mins
                            base_url = str(request.base_url).rstrip("/")
                            log_urls = [f"{base_url}/v1/public/files/{ticket}"]
                    except Exception as e:
                        logger.warning(f"Failed to create public ticket for run_command log: {e}")

                error_code = map_error_code(exit_code, stderr)
                
                # Success or non-retryable error: return immediately
                if exit_code == 0:
                    status: Status = "DONE"
                    suggested_next = "continue"
                else:
                    status: Status = "FAILED"
                    # Determine if error is retryable
                    is_retryable = error_code in ["TIMEOUT"] and attempt < max_attempts
                    
                    if is_retryable:
                        # Continue retry loop
                        last_error = (error_code, stderr_raw, stdout_raw)
                        attempt += 1
                        continue
                    else:
                        # Non-retryable or max attempts reached
                        if error_code == "TIMEOUT":
                            suggested_next = "retry"
                        elif error_code == "COMMAND_NOT_FOUND":
                            suggested_next = "change_command"
                        elif error_code == "MISSING_DEPENDENCY":
                            suggested_next = "ask_user"
                        elif error_code == "PERMISSION_DENIED":
                            suggested_next = "ask_user"
                        else:
                            suggested_next = "change_command"
                    
                # Override suggested_next if interactive detected (regardless of exit code)
                if detected_interactive:
                    suggested_next = "use_terminal"  # Signal GPT to use term/* endpoints

                return RunCommandResponse(
                    status=status,
                    exit_code=exit_code,
                    stdout_raw=stdout_raw,
                    stderr_raw=stderr_raw,
                    summary=f"Command finished with exit code {exit_code}",
                    error_code=error_code,
                    artifacts=[log_ref],
                    suggested_next=suggested_next,
                )

            except PermissionError as e:
                # Permission denied when launching shell/command
                append_event(req.job_id, {"level": "error", "type": "command_error", "error": str(e), "attempt": attempt})
                error_msg = str(e)
                return RunCommandResponse(
                    status="FAILED",
                    exit_code=None,
                    stdout_raw="",
                    stderr_raw=error_msg,
                    summary=f"Permission denied when launching shell: {error_msg}",
                    error_code="PERMISSION_DENIED",
                    artifacts=[],
                    suggested_next="ask_user",
                    pid=proc_pid,
                    detected_interactive=detected_interactive
                )
            except OSError as e:
                # OS-level errors (e.g., WinError 193, invalid exe, path issues)
                append_event(req.job_id, {"level": "error", "type": "command_error", "error": str(e), "attempt": attempt})
                error_msg = str(e)
                # Map common OSError patterns to error codes
                error_str_lower = error_msg.lower()
                if "cannot find" in error_str_lower or "no such file" in error_str_lower:
                    error_code = "FILE_NOT_FOUND"
                    suggested_next = "change_command"
                elif "permission" in error_str_lower or "denied" in error_str_lower or "access" in error_str_lower:
                    error_code = "PERMISSION_DENIED"
                    suggested_next = "ask_user"
                else:
                    error_code = "IO_ERROR"
                    suggested_next = "change_command"
                
                return RunCommandResponse(
                    status="FAILED",
                    exit_code=None,
                    stdout_raw="",
                    stderr_raw=error_msg,
                    summary=f"OS error when running command: {error_msg}",
                    error_code=error_code,
                    artifacts=[],
                    suggested_next=suggested_next,
                    pid=proc_pid,
                    detected_interactive=detected_interactive
                )
            except FileNotFoundError as e:
                # Directory not found or command not found
                # Wrap append_event in try/except to avoid blocking
                try:
                    append_event(req.job_id, {"level": "error", "type": "command_error", "error": str(e), "attempt": attempt})
                except:
                    pass  # Don't fail if append_event fails
                error_msg = str(e)
                if "No such file or directory" in error_msg or "cannot find the path" in error_msg.lower() or "cwd" in error_msg.lower():
                    error_code = "FILE_NOT_FOUND"
                    summary = f"Working directory not found: {resolved_cwd}. The directory will be created automatically on next attempt."
                    suggested_next = "retry"  # Directory can be created
                else:
                    error_code = "COMMAND_NOT_FOUND"
                    summary = f"Command or directory not found: {error_msg}"
                    suggested_next = "change_command"  # Command doesn't exist, suggest change
                return RunCommandResponse(
                    status="FAILED",
                    exit_code=None,
                    stdout_raw="",
                    stderr_raw="",
                    summary=summary,
                    error_code=error_code,
                    artifacts=[],
                    suggested_next=suggested_next,
                    pid=proc_pid,
                    detected_interactive=detected_interactive
                )
            except subprocess.TimeoutExpired as e:
                # Capture partial output if available (critical for self-healing + debugging)
                stdout = ""
                stderr = ""
                try:
                    if getattr(e, "stdout", None):
                        stdout = e.stdout if isinstance(e.stdout, str) else (e.stdout.decode("utf-8", errors="replace") if isinstance(e.stdout, (bytes, bytearray)) else "")
                    if getattr(e, "stderr", None):
                        stderr = e.stderr if isinstance(e.stderr, str) else (e.stderr.decode("utf-8", errors="replace") if isinstance(e.stderr, (bytes, bytearray)) else "")
                except Exception:
                    pass

                stdout_raw = (stdout or "")[: req.capture.stdout_max_chars]
                stderr_raw = (stderr or "Timeout")[: req.capture.stderr_max_chars]

                log_ref = None
                try:
                    payload = (stdout + "\n\n[STDERR]\n" + stderr).encode("utf-8", errors="ignore")
                    log_ref = save_artifact(req.job_id, "log", payload, "txt", "text/plain")
                except Exception:
                    log_ref = None

                append_event(req.job_id, {
                    "level": "error",
                    "type": "timeout",
                    "attempt": attempt,
                    "timeout_sec": req.timeout_sec,
                    "artifact_id": (log_ref.id if log_ref else None),
                })
                
                # Retry timeout if we have attempts left
                if attempt < max_attempts:
                    last_error = ("TIMEOUT", f"Timeout after {req.timeout_sec}s", stderr_raw)
                    # Preserve last partial logs for final response if retries exhausted later
                    last_timeout_artifacts = [log_ref] if log_ref else []
                    attempt += 1
                    continue
                
                # Max attempts reached
                return RunCommandResponse(
                    status="RETRYABLE_ERROR",
                    exit_code=None,
                    stdout_raw=stdout_raw,
                    stderr_raw=stderr_raw,
                    summary=get_user_friendly_error("TIMEOUT", {
                        "timeout": req.timeout_sec,
                        "attempts": max_attempts,
                        "suggestions": ["Increase timeout_sec", "Check system load", "Verify command is not hanging"]
                    }),
                    error_code="TIMEOUT",
                    attempt=attempt,
                    max_attempts=max_attempts,
                    retry_after_ms=None,
                    artifacts=([log_ref] if log_ref else []),
                    suggested_next="retry",
                    pid=None,
                    detected_interactive=detected_interactive,
                )
            
            # Should not reach here, but handle gracefully
            error_code, stderr_raw, stdout_raw = last_error or ("UNKNOWN", "", "")
            # Detect interactive for final response (use command from request)
            cmd_lower = req.command.lower()
            interactive_keywords = ["winfr", "diskpart", "ssh", "ftp", "python", "node", "npm", "pip install", 
                                   "read-host", "read-host -assecurestring", "confirm", "pause", "choice",
                                   "install", "setup", "wizard", "interactive"]
            detected_interactive = any(kw in cmd_lower for kw in interactive_keywords)
            
            # Map error code to user-friendly message
            error_context = {
                "attempts": max_attempts,
                "command": req.command[:50] if len(req.command) > 50 else req.command
            }
            user_message = get_user_friendly_error(error_code, error_context) if error_code else f"Command failed after {max_attempts} attempts."
            
            return RunCommandResponse(
                status="FAILED",
                exit_code=None,
                stdout_raw=stdout_raw,
                stderr_raw=stderr_raw,
                summary=user_message,
                error_code=error_code,
                attempt=max_attempts,
                max_attempts=max_attempts,
                artifacts=[],
                suggested_next="ask_user",
                pid=None,
                detected_interactive=detected_interactive,
            )
    except Exception as e:
        # Catch any unhandled exceptions in run_command
        # Wrap logger call in try/except to prevent blocking
        try:
            logger.error(f"Unhandled exception in run_command: {e}", exc_info=True)
        except:
            pass  # Don't fail if logging fails
        error_code = map_exception_to_error_code(e)
        return RunCommandResponse(
            status="FAILED",
            exit_code=None,
            stdout_raw="",
            stderr_raw=str(e),
            summary=f"Unhandled server error: {str(e)}",
            error_code=error_code,
            artifacts=[],
            suggested_next="retry",
            pid=None,
            detected_interactive=False
async def get_local_token(request: Request):
    """
    Get the API token for local extensions/tools.
    Restricted to localhost requests only.
    """
    client_host = request.client.host
    if client_host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(status_code=403, detail="Access denied. Localhost only.")
    
    return {"token": LOCAL_TOKEN}

@app.get("/health")
async def health_check():
    """Health check endpoint - optimized for low latency"""
    # Simple response without any processing for maximum speed
    return {"ok": True}

@app.get("/v1/agent/public_url", dependencies=[Depends(auth_dep)])
def get_public_url():
    """Get current public URL (ngrok tunnel)"""
    try:
        import requests
        response = requests.get("http://127.0.0.1:4040/api/tunnels", timeout=2)
        if response.status_code == 200:
            tunnels = response.json().get("tunnels", [])
            if tunnels:
                public_url = tunnels[0].get("public_url", "")
                config = tunnels[0].get("config", {})
                addr = config.get("addr", "")
                
                return {
                    "public_url": public_url,
                    "local_addr": addr,
                    "tunnel_state": "active",
                    "last_changed_at": None  # Would track this in production
                }
        
        return {
            "public_url": None,
            "tunnel_state": "inactive",
            "last_changed_at": None
        }
    except Exception as e:
        return {
            "public_url": None,
            "tunnel_state": "error",
            "error": str(e)
        }

# Catalog endpoints for canonicalization pipeline
class CatalogSummaryResponse(BaseModel):
    status: Status
    connectors_loaded: int = 0
    connectors_disabled: int = 0
    playbooks_loaded: int = 0
    verbs_loaded: int = 0
    errors_count: int = 0
    summary: str

class CatalogConnectorInfo(BaseModel):
    connector_id: str
    version: str
    status: str  # "loaded" or "disabled"
    digest: Optional[str] = None

class CatalogConnectorsResponse(BaseModel):
    status: Status
    connectors: List[CatalogConnectorInfo] = Field(default_factory=list)
    summary: str

@app.get("/v1/catalog/summary", response_model=CatalogSummaryResponse, dependencies=[Depends(auth_dep)])
def get_catalog_summary():
    """Get catalog summary (connectors/playbooks/verbs loaded)"""
    try:
        from canonical_pipeline import CanonicalPipeline
        
        pipeline = CanonicalPipeline()
        graph = pipeline.process_all()
        
        connectors_loaded = sum(len(pack.connectors) for pack in graph.packs)
        connectors_disabled = sum(len(pack.errors) for pack in graph.packs)
        playbooks_loaded = sum(len(pack.playbooks) for pack in graph.packs)
        verbs_loaded = sum(len(pack.verbs) for pack in graph.packs)
        errors_count = sum(len(pack.errors) for pack in graph.packs)
        
        return CatalogSummaryResponse(
            status="OK",
            connectors_loaded=connectors_loaded,
            connectors_disabled=connectors_disabled,
            playbooks_loaded=playbooks_loaded,
            verbs_loaded=verbs_loaded,
            errors_count=errors_count,
            summary=f"Loaded {connectors_loaded} connectors, {playbooks_loaded} playbooks, {verbs_loaded} verbs"
        )
    except Exception as e:
        return CatalogSummaryResponse(
            status="FAILED",
            summary=f"Failed to get catalog summary: {e}"
        )

@app.get("/v1/catalog/connectors", response_model=CatalogConnectorsResponse, dependencies=[Depends(auth_dep)])
def list_catalog_connectors():
    """List all connectors in catalog"""
    try:
        from canonical_pipeline import CanonicalPipeline
        
        pipeline = CanonicalPipeline()
        graph = pipeline.process_all()
        
        connectors = []
        for pack in graph.packs:
            for connector in pack.connectors:
                connectors.append(CatalogConnectorInfo(
                    connector_id=connector.connector_id,
                    version=connector.version,
                    status="loaded",
                    digest=connector.digest
                ))
            # Also include disabled connectors from errors
            for error in pack.errors:
                if error.unit.get("kind") == "connector":
                    connectors.append(CatalogConnectorInfo(
                        connector_id=error.unit.get("id", "unknown"),
                        version="unknown",
                        status="disabled",
                        digest=None
                    ))
        
        return CatalogConnectorsResponse(
            status="OK",
            connectors=connectors,
            summary=f"Found {len(connectors)} connectors"
        )
    except Exception as e:
        return CatalogConnectorsResponse(
            status="FAILED",
            summary=f"Failed to list connectors: {e}"
        )

@app.post("/v1/catalog/reload", response_model=CatalogSummaryResponse, dependencies=[Depends(auth_dep)])
def reload_catalog():
    """Reload catalog (reprocess all packs)"""
    try:
        from canonical_pipeline import CanonicalPipeline
        
        # Force reload by creating new pipeline instance
        pipeline = CanonicalPipeline()
        graph = pipeline.process_all()
        
        connectors_loaded = sum(len(pack.connectors) for pack in graph.packs)
        connectors_disabled = sum(len(pack.errors) for pack in graph.packs)
        playbooks_loaded = sum(len(pack.playbooks) for pack in graph.packs)
        verbs_loaded = sum(len(pack.verbs) for pack in graph.packs)
        errors_count = sum(len(pack.errors) for pack in graph.packs)
        
        return CatalogSummaryResponse(
            status="OK",
            connectors_loaded=connectors_loaded,
            connectors_disabled=connectors_disabled,
            playbooks_loaded=playbooks_loaded,
            verbs_loaded=verbs_loaded,
            errors_count=errors_count,
            summary=f"Reloaded: {connectors_loaded} connectors, {playbooks_loaded} playbooks, {verbs_loaded} verbs"
        )
    except Exception as e:
        return CatalogSummaryResponse(
            status="FAILED",
            summary=f"Failed to reload catalog: {e}"
        )

# -------------------------
# Verb & Playbook Endpoints (Capability Layer)
# -------------------------
class VerbListResponse(BaseModel):
    status: Status
    verbs: List[str] = Field(default_factory=list)
    summary: str

class VerbInfoResponse(BaseModel):
    status: Status
    verb: Optional[Dict[str, Any]] = None
    summary: str

class VerbExecuteRequest(BaseModel):
    job_id: str
    verb_id: str
    parameters: Dict[str, Any] = Field(default_factory=dict)
    approval_token: Optional[str] = None  # Optional approval token for gated verbs

class VerbExecuteResponse(BaseModel):
    status: Status
    verb_id: str
    output: Dict[str, Any] = Field(default_factory=dict)
    evidence: Dict[str, Any] = Field(default_factory=dict)
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    summary: str
    error_code: Optional[ErrorCode] = None
    suggested_next: SuggestedNext = "continue"
    changed: ChangedInfo = Field(default_factory=ChangedInfo)

class PlaybookListResponse(BaseModel):
    status: Status
    playbooks: List[str] = Field(default_factory=list)
    summary: str

class PlaybookInfoResponse(BaseModel):
    status: Status
    playbook: Optional[Dict[str, Any]] = None
    summary: str

@app.get("/v1/verbs/list", response_model=VerbListResponse, dependencies=[Depends(auth_dep)])
def list_verbs():
    """List all available verbs"""
    try:
        from verb_registry import get_registry
        registry = get_registry()
        verbs = registry.list_verbs()
        return VerbListResponse(
            status="OK",
            verbs=verbs,
            summary=f"Found {len(verbs)} verbs"
        )
    except Exception as e:
        return VerbListResponse(
            status="FAILED",
            summary=f"Failed to list verbs: {e}"
        )

@app.get("/v1/verbs/{verb_id}", response_model=VerbInfoResponse, dependencies=[Depends(auth_dep)])
def get_verb_info(verb_id: str):
    """Get verb definition and schema"""
    try:
        from verb_registry import get_registry
        registry = get_registry()
        verb_def = registry.get_verb(verb_id)
        if verb_def:
            return VerbInfoResponse(
                status="OK",
                verb=verb_def.dict(),
                summary=f"Verb definition for {verb_id}"
            )
        else:
            return VerbInfoResponse(
                status="FAILED",
                summary=f"Verb not found: {verb_id}"
            )
    except Exception as e:
        return VerbInfoResponse(
            status="FAILED",
            summary=f"Failed to get verb info: {e}"
        )

@app.post("/v1/verbs/{verb_id}/execute", response_model=VerbExecuteResponse, dependencies=[Depends(auth_dep)])
def execute_verb(verb_id: str, req: VerbExecuteRequest):
    """Execute a verb"""
    try:
        load_job_meta(req.job_id)  # Verify job exists
        
        from verb_executor import VerbExecutor
        executor = VerbExecutor()
        # Get approval_token from request if available
        approval_token = getattr(req, 'approval_token', None)
        result = executor.execute_verb(verb_id, req.job_id, req.parameters, approval_token=approval_token)
        
        # Extract artifacts from result (if available)
        artifacts = getattr(result, 'artifacts', [])
        if not artifacts and isinstance(result.evidence, dict):
            # Fallback: extract from evidence bundle
            artifacts = result.evidence.get("artifacts", [])
        
        # Extract changed info from result if available
        changed = ChangedInfo()
        if hasattr(result, 'changed'):
            changed = result.changed
        elif isinstance(result.output, dict):
            # Try to extract from output
            if 'files_created' in result.output:
                changed.files_created = result.output['files_created']
            if 'files_modified' in result.output:
                changed.files_modified = result.output['files_modified']
        
        # Determine suggested_next based on status
        suggested_next = "continue"
        if result.status == "FAILED":
            suggested_next = "retry"
        elif result.status == "NEED_APPROVAL":
            suggested_next = "approve_required"
        
        return VerbExecuteResponse(
            status=result.status,
            verb_id=verb_id,
            output=result.output,
            evidence=result.evidence,
            artifacts=artifacts,
            summary=result.error or f"Verb {verb_id} executed",
            suggested_next=suggested_next,
            changed=changed
        )
    except HTTPException:
        raise
    except Exception as e:
        return VerbExecuteResponse(
            status="FAILED",
            verb_id=verb_id,
            summary=f"Execution failed: {e}",
            suggested_next="retry",
            changed=ChangedInfo()
        )

@app.get("/v1/playbooks/list", response_model=PlaybookListResponse, dependencies=[Depends(auth_dep)])
def list_playbooks():
    """List all available playbooks"""
    try:
        from playbook_loader import get_loader
        loader = get_loader()
        playbooks = loader.list_playbooks()
        return PlaybookListResponse(
            status="OK",
            playbooks=playbooks,
            summary=f"Found {len(playbooks)} playbooks"
        )
    except Exception as e:
        return PlaybookListResponse(
            status="FAILED",
            summary=f"Failed to list playbooks: {e}"
        )

@app.get("/v1/playbooks/{playbook_id}", response_model=PlaybookInfoResponse, dependencies=[Depends(auth_dep)])
def get_playbook_info(playbook_id: str):
    """Get playbook definition"""
    try:
        from playbook_loader import get_loader
        loader = get_loader()
        playbook = loader.get_playbook(playbook_id)
        if playbook:
            return PlaybookInfoResponse(
                status="OK",
                playbook=playbook.dict(),
                summary=f"Playbook definition for {playbook_id}"
            )
        else:
            return PlaybookInfoResponse(
                status="FAILED",
                summary=f"Playbook not found: {playbook_id}"
            )
    except Exception as e:
        return PlaybookInfoResponse(
            status="FAILED",
            summary=f"Failed to get playbook info: {e}"
        )

# -------------------------

# -------------------------
# Device Plane Router
# -------------------------
from api.routers import devices as devices_router
app.include_router(devices_router.router)
# -------------------------
# System Endpoints (Recovery/Safe Mode)
# -------------------------
class SystemHealthResponse(BaseModel):
    status: Status
    service_running: bool = False
    safe_mode: bool = False
    network_available: bool = True
    ngrok_active: bool = False
    port: int = 3210
    uptime_sec: float = 0.0
    summary: str

class SystemDiagnoseResponse(BaseModel):
    status: Status
    checks: Dict[str, Any] = Field(default_factory=dict)
    issues: List[str] = Field(default_factory=list)
    recommendations: List[str] = Field(default_factory=list)
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    summary: str

class SystemRecoverRequest(BaseModel):
    job_id: str
    recovery_type: Literal["restart_service", "reconnect_ngrok", "change_port", "restore_config"] = "restart_service"
    parameters: Dict[str, Any] = Field(default_factory=dict)

class SystemRecoverResponse(BaseModel):
    status: Status
    action_taken: str
    summary: str

# Track service start time
_service_start_time = time.time()

def _is_safe_mode() -> bool:
    """Detect if running in Safe Mode"""
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\SafeBoot\Option"
        )
        try:
            value, _ = winreg.QueryValueEx(key, "OptionValue")
            return value == 1  # Safe Mode
        finally:
            winreg.CloseKey(key)
    except:
        return False

def _check_ngrok_active() -> bool:
    """Check if ngrok is running"""
    try:
        import requests
        response = requests.get("http://127.0.0.1:4040/api/tunnels", timeout=2)
        return response.status_code == 200
    except:
        return False

@app.get("/v1/system/health", response_model=SystemHealthResponse, dependencies=[Depends(auth_dep)])
def system_health():
    """Get system health status"""
    try:
        import socket
        
        # Check if service is running (port is listening)
        service_running = False
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(1)
            result = sock.connect_ex(('127.0.0.1', int(os.getenv("PORT", "3210"))))
            service_running = result == 0
            sock.close()
        except:
            pass
        
        # Check Safe Mode
        safe_mode = _is_safe_mode()
        
        # Check network
        network_available = True
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(2)
            sock.connect(("8.8.8.8", 53))
            sock.close()
        except:
            network_available = False
        
        # Check ngrok
        ngrok_active = _check_ngrok_active()
        
        # Uptime
        uptime_sec = time.time() - _service_start_time
        
        port = int(os.getenv("PORT", "3210"))
        
        summary = f"Service: {'Running' if service_running else 'Stopped'}, Safe Mode: {safe_mode}, Network: {'OK' if network_available else 'Offline'}, ngrok: {'Active' if ngrok_active else 'Inactive'}"
        
        return SystemHealthResponse(
            status="OK",
            service_running=service_running,
            safe_mode=safe_mode,
            network_available=network_available,
            ngrok_active=ngrok_active,
            port=port,
            uptime_sec=uptime_sec,
            summary=summary
        )
    except Exception as e:
        return SystemHealthResponse(
            status="FAILED",
            summary=f"Health check failed: {e}"
        )

@app.post("/v1/system/diagnose", response_model=SystemDiagnoseResponse, dependencies=[Depends(auth_dep)])
def system_diagnose(job_id: str):
    """Run system diagnostics"""
    try:
        load_job_meta(job_id)  # Verify job exists
        
        checks = {}
        issues = []
        recommendations = []
        artifacts = []
        
        # Check 1: Service status
        try:
            import socket
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(1)
            port = int(os.getenv("PORT", "3210"))
            result = sock.connect_ex(('127.0.0.1', port))
            checks["service_listening"] = result == 0
            sock.close()
            if result != 0:
                issues.append(f"Service not listening on port {port}")
                recommendations.append("Check if service is running")
        except Exception as e:
            checks["service_listening"] = False
            issues.append(f"Failed to check service: {e}")
        
        # Check 2: Network connectivity
        try:
            import socket
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(2)
            sock.connect(("8.8.8.8", 53))
            checks["network_connectivity"] = True
            sock.close()
        except:
            checks["network_connectivity"] = False
            issues.append("No network connectivity")
            recommendations.append("Check network connection")
        
        # Check 3: ngrok status
        ngrok_active = _check_ngrok_active()
        checks["ngrok_active"] = ngrok_active
        if not ngrok_active:
            issues.append("ngrok not active")
            recommendations.append("Start ngrok tunnel if needed")
        
        # Check 4: Safe Mode
        safe_mode = _is_safe_mode()
        checks["safe_mode"] = safe_mode
        if safe_mode:
            recommendations.append("Running in Safe Mode - some features may be limited")
        
        # Check 5: Disk space
        try:
            import shutil
            total, used, free = shutil.disk_usage(BASE_DIR)
            checks["disk_space_mb"] = free // (1024 * 1024)
            if free < 100 * 1024 * 1024:  # Less than 100MB
                issues.append("Low disk space")
                recommendations.append("Free up disk space")
        except Exception as e:
            checks["disk_space_mb"] = None
            issues.append(f"Failed to check disk space: {e}")
        
        # Check 6: Port availability
        port = int(os.getenv("PORT", "3210"))
        checks["port"] = port
        try:
            import socket
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(1)
            result = sock.connect_ex(('127.0.0.1', port))
            if result == 0:
                checks["port_available"] = False
                issues.append(f"Port {port} is already in use")
                recommendations.append(f"Change port in .env or stop conflicting service")
            else:
                checks["port_available"] = True
            sock.close()
        except Exception as e:
            checks["port_available"] = None
            issues.append(f"Failed to check port: {e}")
        
        summary = f"Diagnostics complete: {len(issues)} issues found, {len(recommendations)} recommendations"
        
        return SystemDiagnoseResponse(
            status="OK",
            checks=checks,
            issues=issues,
            recommendations=recommendations,
            artifacts=artifacts,
            summary=summary
        )
    except HTTPException:
        raise
    except Exception as e:
        return SystemDiagnoseResponse(
            status="FAILED",
            summary=f"Diagnostics failed: {e}"
        )

@app.post("/v1/system/recover", response_model=SystemRecoverResponse, dependencies=[Depends(auth_dep)])
def system_recover(req: SystemRecoverRequest):
    """Trigger system recovery"""
    try:
        load_job_meta(req.job_id)  # Verify job exists
        
        action_taken = ""
        
        if req.recovery_type == "restart_service":
            # Note: Cannot restart service from within service
            # This would need external script
            action_taken = "Service restart requested (requires external script)"
            recommendations = ["Run: net stop GPTAgentService && net start GPTAgentService"]
        
        elif req.recovery_type == "reconnect_ngrok":
            # Try to restart ngrok (without PIPE to avoid deadlock)
            try:
                import subprocess
                import pathlib
                
                # Kill existing ngrok
                subprocess.run(['taskkill', '/F', '/IM', 'ngrok.exe'], capture_output=True)
                time.sleep(1)
                
                # Start new ngrok - redirect to log file
                port = int(os.getenv("PORT", "3210"))
                log_dir = pathlib.Path(os.getenv("LOG_DIR", pathlib.Path.home() / ".gpt_agent"))
                log_dir.mkdir(parents=True, exist_ok=True)
                ngrok_log = log_dir / "ngrok_recovery.log"
                
                with open(ngrok_log, 'a', encoding='utf-8') as log_file:
                    subprocess.Popen(
                        ['ngrok', 'http', str(port)],
                        stdout=log_file,
                        stderr=subprocess.STDOUT,
                        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
                    )
                
                action_taken = f"ngrok reconnected, log: {ngrok_log}"
            except Exception as e:
                action_taken = f"Failed to reconnect ngrok: {e}"
        
        elif req.recovery_type == "change_port":
            new_port = req.parameters.get("port", 3211)
            # Update .env file
            try:
                env_file = pathlib.Path(".env")
                if env_file.exists():
                    content = env_file.read_text()
                    # Replace PORT line
                    import re
                    content = re.sub(r'^PORT=.*$', f'PORT={new_port}', content, flags=re.MULTILINE)
                    if f'PORT={new_port}' not in content:
                        content += f'\nPORT={new_port}\n'
                    env_file.write_text(content)
                    action_taken = f"Port changed to {new_port} (restart required)"
                else:
                    action_taken = ".env file not found"
            except Exception as e:
                action_taken = f"Failed to change port: {e}"
        
        elif req.recovery_type == "restore_config":
            # FIX: Config restore not implemented
            # Config restore requires backup system and restore mechanism
            # For now, return clear error message
            action_taken = "Config restore not yet implemented. Configuration restore functionality requires backup system which is not yet available. Use manual configuration or connector-specific restore methods."
        
        else:
            action_taken = f"Unknown recovery type: {req.recovery_type}"
        
        return SystemRecoverResponse(
            status="OK",
            action_taken=action_taken,
            summary=f"Recovery action: {action_taken}"
        )
    except HTTPException:
        raise
    except Exception as e:
        return SystemRecoverResponse(
            status="FAILED",
            action_taken="",
            summary=f"Recovery failed: {e}"
        )


# -------------------------
# GPT Actions: Sending/Returning files (openaiFileIdRefs / openaiFileResponse)
# -------------------------
# Ref: https://platform.openai.com/docs/actions/sending-files
# - Input:  `openaiFileIdRefs` (runtime: array of {name,id,mime_type,download_link})
# - Output: `openaiFileResponse` (array of base64 objects OR array of URLs)
# Notes:
# - ChatGPT Actions will send up to 10 files; download_link is valid for ~5 minutes.
# - Returned files must be non-image/non-video and <= 10 MB each. Returning a ZIP is allowed.

# Import file actions helpers
from file_actions_helpers import (
    sanitize_filename,
    ensure_extension,
    guess_mime_type,
    validate_returnable_file,
    chunk_file,
    cleanup_older_than,
    build_file_manifest,
    MAX_FILE_BYTES_DEFAULT,
    FORBIDDEN_MIME_PREFIXES_DEFAULT
)

# In-memory, short-lived tickets for unauthenticated download (URL-mode openaiFileResponse)
_PUBLIC_FILE_TICKETS: Dict[str, Dict[str, Any]] = {}
_PUBLIC_FILE_TICKETS_LOCK = threading.Lock()


def _prune_expired_public_tickets(now: float | None = None) -> None:
    now = now or time.time()
    with _PUBLIC_FILE_TICKETS_LOCK:
        expired = [k for k, v in _PUBLIC_FILE_TICKETS.items() if v.get("exp", 0) <= now]
        for k in expired:
            _PUBLIC_FILE_TICKETS.pop(k, None)


def _create_public_ticket(path: pathlib.Path, filename: str, mime_type: str, ttl_sec: int = 600, ticket_id: str | None = None) -> str:
    _prune_expired_public_tickets()
    ticket = ticket_id or uuid.uuid4().hex
    with _PUBLIC_FILE_TICKETS_LOCK:
        _PUBLIC_FILE_TICKETS[ticket] = {
            "path": str(path),
            "filename": filename,
            "mime_type": mime_type,
            "exp": time.time() + ttl_sec,
        }
    return ticket


@app.get("/v1/public/files/{ticket}", include_in_schema=True)
def public_file_download(ticket: str):
    """Public (no-auth) file download used by openaiFileResponse URL mode."""
    _prune_expired_public_tickets()
    with _PUBLIC_FILE_TICKETS_LOCK:
        entry = _PUBLIC_FILE_TICKETS.get(ticket)
    if not entry:
        raise HTTPException(status_code=404, detail="Ticket not found or expired")

    path = pathlib.Path(entry["path"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="File not found")

    # FileResponse sets Content-Disposition with filename
    return FileResponse(
        path=str(path),
        filename=entry.get("filename") or path.name,
        media_type=entry.get("mime_type") or "application/octet-stream",
    )


class OpenAIFileIdRefObject(BaseModel):
    """Runtime object provided by ChatGPT Actions in openaiFileIdRefs."""
    name: Optional[str] = None
    id: Optional[str] = None
    mime_type: Optional[str] = None
    download_link: Optional[str] = None


class IngestOpenAIFilesRequest(BaseModel):
    job_id: Optional[str] = None
    goal: Optional[str] = "ingest conversation files"
    # In OpenAPI schema, items are usually strings; at runtime Actions sends objects.
    openaiFileIdRefs: List[Any] = Field(default_factory=list, description="Conversation file references from ChatGPT Actions")
    output_name: str = "ingested_files.md"
    return_mode: Literal["inline", "url"] = "inline"  # base64 in response or public URL(s)


class IngestOpenAIFilesResponse(BaseModel):
    status: Status
    job_id: str
    summary: str
    saved_paths: List[str] = Field(default_factory=list)
    artifacts: List[ArtifactRef] = Field(default_factory=list)



@app.post("/v1/actions/ingest_files", response_model=IngestOpenAIFilesResponse, dependencies=[Depends(auth_dep)])
def ingest_conversation_files(req: IngestOpenAIFilesRequest, request: Request):
    """Download up to 10 conversation files, store them in the job workspace, and return a consolidated dump."""
    # Ensure job
    if req.job_id:
        job_id = req.job_id
        meta = load_job_meta(job_id)
    else:
        created = create_job(CreateJobRequest(goal=req.goal or "ingest conversation files"))
        job_id = created.job_id
        meta = load_job_meta(job_id)

    # Normalize refs (accept strings or dicts)
    raw = req.openaiFileIdRefs or []
    if len(raw) > 10:
        raw = raw[:10]

    refs: List[OpenAIFileIdRefObject] = []
    for item in raw:
        if isinstance(item, OpenAIFileIdRefObject):
            refs.append(item)
        elif isinstance(item, dict):
            try:
                refs.append(OpenAIFileIdRefObject.model_validate(item))
            except Exception:
                # best-effort parse
                refs.append(OpenAIFileIdRefObject(**{k: item.get(k) for k in ["name", "id", "mime_type", "download_link"]}))
        elif isinstance(item, str):
            refs.append(OpenAIFileIdRefObject(id=item))

    ws = pathlib.Path(meta["workspace_path"])
    inputs_dir = ws / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)

    saved_paths: List[str] = []
    
    # Use streaming download helper from file_actions_helpers
    try:
        # Action refs usually arrive as a list of dicts. 
        # file_helpers.download_openai_file_id_refs handles parsing and streaming.
        downloaded = file_helpers.download_openai_file_id_refs(
            openaiFileIdRefs=req.openaiFileIdRefs or [],
            dest_dir=str(inputs_dir),
            timeout_seconds=15
        )
    except Exception as e:
        safe_print(f"[ERROR] Failed to download files: {e}")
        raise HTTPException(status_code=400, detail=f"Failed to download files: {str(e)}")

    for df in downloaded:
        saved_paths.append(df.local_path)
        # Record each downloaded file as an artifact for tracking/provenance
        try:
            with open(df.local_path, "rb") as f:
                content = f.read()
            ext = df.original_name.split(".")[-1] if "." in df.original_name else "bin"
            save_artifact(job_id, f"openai_upload_{df.file_id}", content, ext, df.mime_type)
        except Exception as e:
            safe_print(f"[WARNING] Failed to save artifact for {df.original_name}: {e}")

    if not downloaded:
         raise HTTPException(status_code=400, detail="No files were successfully downloaded from openaiFileIdRefs.")

    # 2. Combine files into a Markdown Dump for GPT consumption
    dump_name = file_helpers.sanitize_filename(req.output_name.replace(".zip", ".md") or "ingested_files.md")
    if not dump_name.lower().endswith(".md"):
        dump_name += ".md"

    temp_dump_path = artifacts_dir(job_id) / f"temp_{uuid.uuid4().hex}_{dump_name}"
    
    # Convert DownloadedFile objects to tuples for create_markdown_dump compatibility
    # Format: (abs_path, original_filename, mime_type)
    dump_input = [(df.local_path, df.original_name, df.mime_type) for df in downloaded]
    
    success, msg = file_helpers.create_markdown_dump(dump_input, str(temp_dump_path))
    if not success:
        return IngestOpenAIFilesResponse(status="FAILED", job_id=job_id, summary=f"Failed to create dump: {msg}")

    dump_bytes = temp_dump_path.read_bytes()
    
    # Check size for splitting (9.5MB safety limit for 10MB cap)
    SAFE_LIMIT = file_helpers.MAX_FILE_BYTES_DEFAULT
    openai_file_response: List[Any] | None = None
    all_artifacts: List[ArtifactRef] = []
    
    if len(dump_bytes) <= SAFE_LIMIT:
        # --- SINGLE FILE MODE ---
        # Note: temp_dump_path is preserved (no unlink) per user request for local OS.
        
        # Save final dump as artifact
        dump_art = save_artifact(job_id, "openai_dump", dump_bytes, "md", "text/markdown")
        all_artifacts.append(dump_art)
        dump_final_path = artifacts_dir(job_id) / f"{dump_art.id}.md"
        
        # Decide return mode (inline vs URL)
        return_mode = req.return_mode
        if return_mode == "inline" and len(dump_bytes) > 2 * 1024 * 1024: # Fallback to URL if > 2MB
            return_mode = "url"

        if return_mode == "inline":
            b64 = base64.b64encode(dump_bytes).decode("ascii")
            openai_file_response = [{
                "name": dump_name,
                "mime_type": "text/markdown",
                "content": b64,
            }]
            # Register ticket anyway in case GPT wants to download the artifact ID directly
            _create_public_ticket(dump_final_path, dump_name, "text/markdown", ttl_sec=1200, ticket_id=dump_art.id)
        else:
            ticket = _create_public_ticket(dump_final_path, dump_name, "text/markdown", ttl_sec=1200, ticket_id=dump_art.id)
            base = str(request.base_url).rstrip("/")
            url = f"{base}/v1/public/files/{ticket}"
            openai_file_response = [url]
            
    else:
        # --- CHUNKED MODE (URL ONLY) ---
        try:
            safe_print(f"[INFO] Dump {dump_name} size {len(dump_bytes)} > {SAFE_LIMIT}. Chunking...")
            # Use file_helpers.chunk_file for standardized chunking
            chunks = file_helpers.chunk_file(str(temp_dump_path), chunk_size_bytes=SAFE_LIMIT)
            # original temp is preserved (no unlink)
            
            openai_file_response = []
            base = str(request.base_url).rstrip("/")
            
            for i, chunk_path_str in enumerate(chunks):
                chunk_path = pathlib.Path(chunk_path_str)
                c_bytes = chunk_path.read_bytes()
                c_name = chunk_path.name # e.g. uploaded_files.md.part1
                
                # Save each chunk as a separate artifact
                c_art = save_artifact(job_id, f"openai_dump_part{i+1}", c_bytes, "md", "text/markdown")
                all_artifacts.append(c_art)
                c_final_path = artifacts_dir(job_id) / f"{c_art.id}.md"
                
                # Create signed public ticket for each chunk
                ticket = _create_public_ticket(c_final_path, c_name, "text/markdown", ttl_sec=600)
                url = f"{base}/v1/public/files/{ticket}"
                openai_file_response.append(url)
                
                # chunk temp is preserved (no unlink)
                
        except Exception as e:
            import traceback
            err_msg = traceback.format_exc()
            log_path = BASE_DIR / "debug_chunk_error.log"
            try:
                log_path.write_text(err_msg, encoding='utf-8')
            except:
                pass
            safe_print(f"[ERROR] Chunking failed: {e}")
            raise HTTPException(status_code=500, detail=f"Chunking failed: {str(e)}")

    return IngestOpenAIFilesResponse(
        status="OK",
        job_id=job_id,
        summary=f"Ingested {len(downloaded)} file(s) and combined into {dump_name}",
        saved_paths=saved_paths,
        artifacts=all_artifacts,
    )





# Register MCP SSE router
try:
    from mcp_sse_router import router as mcp_router
    app.include_router(mcp_router)
    print("[OK] MCP SSE Router successfully included.")
except Exception as e:
    print(f"[ERROR] Failed to include MCP SSE Router: {e}")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("PORT", "3210")))
