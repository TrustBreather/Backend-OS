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

# Connect OpenAI Bridge for Swarm Extensions
import openai_bridge
app.include_router(openai_bridge.router)
import base64
import zipfile
import mimetypes
from io import BytesIO
import swarm_engine  # Import Swarm Engine
from urllib.request import Request as UrlRequest, urlopen
from urllib.error import URLError, HTTPError
import file_actions_helpers as file_helpers
import auth_verifier


# Safe print helper for Windows console compatibility
def safe_print(message: str):
    """Print message safely, replacing emoji on Windows to avoid encoding errors"""
    if sys.platform == "win32":
        # Replace emoji vß╗¢i text equivalents
        message = message.replace("ΓÜá∩╕Å", "[WARNING]")
        message = message.replace("Γ£à", "[OK]")
        message = message.replace("Γ¥î", "[ERROR]")
        message = message.replace("≡ƒöÆ", "[SECURITY]")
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

class CaptureSettings(BaseModel):
    stdout_max_chars: int = 8000  # OLD default
    stderr_max_chars: int = 8000  # OLD default

class RunCommandRequest(BaseModel):
    job_id: str
    shell: Shell = "powershell"
    cwd: str
    command: str
    timeout_sec: int = Field(30, ge=1, le=300) # Hardened: Default 30s, Max 300s
    capture: CaptureSettings = Field(default_factory=CaptureSettings)
    max_retries: int = 0
    retry_backoff_ms: int = 500
    approval_token: Optional[str] = None
    requires_admin: bool = False
    show_console: bool = False

class ArtifactRef(BaseModel):
    id: str
    kind: str
    mime: Optional[str] = None

class ChangedInfo(BaseModel):
    files_created: List[str] = Field(default_factory=list)
    files_modified: List[str] = Field(default_factory=list)
    files_deleted: List[str] = Field(default_factory=list)

class RunCommandResponse(BaseModel):
    status: Status
    exit_code: Optional[int] = None
    stdout_raw: str = ""
    stderr_raw: str = ""
    summary: str = ""
    error_code: Optional[str] = None
    attempt: int = 1
    max_attempts: int = 1
    retry_after_ms: Optional[int] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)
    suggested_next: SuggestedNext = "continue"
    pid: Optional[int] = None  # Process ID for tracking
    detected_interactive: bool = False  # Heuristic: command likely needs interactive terminal

class FsListRequest(BaseModel):
    job_id: str
    path: str = Field(..., min_length=1)
    pattern: str = "*"
    recursive: bool = False
    directories_only: bool = False
    max_entries: int = Field(default=2000, ge=1, le=20000)  # OLD default

class FsListResponse(BaseModel):
    status: Status
    entries: List[str]
    returned_count: int = 0
    truncated: bool = False
    summary: str
    error_code: Optional[str] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)
    suggested_next: SuggestedNext = Field(default="continue", description="Next step suggestion")

class SwarmStreamAppendRequest(BaseModel):
    stream_id: str
    tab_id: Optional[int] = None
    task_id: Optional[str] = None
    mission_id: Optional[str] = None
    kind: Literal["snapshot", "delta", "done"]
    text: str
    ts: Optional[float] = None
    stream_alias: Optional[str] = None

class SwarmTestWebhookRequest(BaseModel):
    url: str
    secret: Optional[str] = None
    header_name: Optional[str] = "X-BackendOSSwarm-Signature"

class SwarmStreamReadResponse(BaseModel):
    stream_id: str
    events: List[Dict[str, Any]]
    next_offset: int
    truncated: bool
    summary: str

class FsReadRequest(BaseModel):
    job_id: str
    path: str = Field(..., min_length=1)
    max_bytes: int = 50_000  # 50KB (OLD default)

class FsReadResponse(BaseModel):
    status: Status
    content: str = ""
    truncated: bool = False
    summary: str = ""
    error_code: Optional[str] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)
    suggested_next: SuggestedNext = "continue"

class FsWriteRequest(BaseModel):
    job_id: str
    path: str = Field(..., min_length=1)
    content: str
    encoding: str = "utf-8"  # Default to utf-8 (no BOM) to avoid content mismatch. Use "utf-8-sig" explicitly if BOM needed
    overwrite: bool = True
    atomic: bool = True  # Use atomic write (write temp then replace) to avoid file lock issues

class FsWriteResponse(BaseModel):
    status: Status
    summary: str
    error_code: Optional[str] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)
    suggested_next: SuggestedNext = "fs_read"  # Default: suggest reading the file after writing

class FsPatchRequest(BaseModel):
    job_id: str
    path: str = Field(..., min_length=1)
    unified_diff: str

class FsPatchResponse(BaseModel):
    status: Status
    summary: str
    error_code: Optional[str] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)
    suggested_next: SuggestedNext = Field(default="continue", description="Next step suggestion")

class ScreenshotRequest(BaseModel):
    job_id: str
    mode: Literal["desktop", "window", "region"] = "desktop"
    copy_to_clipboard: bool = True

class ScreenshotResponse(BaseModel):
    status: Status
    artifact: Optional[ArtifactRef] = None
    clipboard: Dict[str, Any] = Field(default_factory=dict)
    summary: str
    error_code: Optional[str] = None

class FormatToolResultRequest(BaseModel):
    job_id: str
    action: str
    response: Dict[str, Any]

class ApproveRequest(BaseModel):
    job_id: str
    approval_token: str
    approved: bool

class ApproveResponse(BaseModel):
    status: Status
    message: str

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
    fail_fast: bool = True  # Dß╗½ng ngay khi step fail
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
# Interactive Terminal Session Models
# -------------------------
class TermStartRequest(BaseModel):
    job_id: str
    shell: Shell = "powershell"
    cwd: str
    command: str
    timeout_sec: int = 900  # Default 15 min (increased from 30s as requested)
    force_pty: bool = False  # Require PTY; fail if not available
    requires_admin: bool = False  # Run shell with administrator privileges (Windows: runas, Linux: sudo)
    show_console: bool = False  # If true, show console window. If false (default), console window is hidden.

class TermStartResponse(BaseModel):
    status: Status
    session_id: str
    summary: str
    suggested_next: SuggestedNext = "term_send"  # After starting, suggest sending input

class TermSendRequest(BaseModel):
    job_id: str
    session_id: str
    input_data: Optional[str] = None  # Optional to match openapi.yaml (can use auto_reply instead)
    append_newline: bool = True
    expect_regex: Optional[str] = None  # Optional: wait for pattern before sending (server-side expect)
    expect_timeout_ms: int = 5000  # Timeout for expect_regex (milliseconds)
    auto_reply: Optional[str] = None  # Auto-reply if expect_regex matches (if input_data is None)

class TermSendResponse(BaseModel):
    status: Status
    summary: str
    suggested_next: SuggestedNext = "term_read"  # After sending, suggest reading output

class TermReadRequest(BaseModel):
    job_id: str
    session_id: str
    stdout_offset: Optional[int] = None  # Byte offset for stdout
    stderr_offset: Optional[int] = None  # Byte offset for stderr
    offset: int = 0  # Legacy: treated as stdout_offset if stdout_offset not provided
    max_bytes: int = 65536  # 64KB (OLD default)
    wait_ms: int = 0  # Wait for new data (milliseconds)

class TermReadResponse(BaseModel):
    status: Status
    output: str
    stderr: str = ""
    offset: int  # Legacy: same as stdout_offset
    stdout_offset: int  # Next stdout offset to read from
    stderr_offset: int  # Next stderr offset to read from
    stdout_base_offset: int = 0  # Base offset (buffer may have been trimmed)
    stderr_base_offset: int = 0  # Base offset (buffer may have been trimmed)
    is_complete: bool = False  # True if process has terminated
    exit_code: Optional[int] = None
    summary: str
    suggested_next: SuggestedNext = "term_send"  # Default: if not complete, suggest sending more input

class TermStopRequest(BaseModel):
    job_id: str
    session_id: str
    force: bool = False  # Force kill if True

class TermStopResponse(BaseModel):
    status: Status
    summary: str

# -------------------------
# OS Perception / UI Automation Models
# -------------------------
class UISnapshotRequest(BaseModel):
    job_id: str
    mode: Literal["desktop", "window", "region"] = "desktop"
    x: Optional[int] = None  # For region mode
    y: Optional[int] = None  # For region mode
    width: Optional[int] = None  # For region mode
    height: Optional[int] = None  # For region mode
    ocr_enabled: bool = True
    ui_tree_enabled: bool = True  # Windows UIA tree
    ocr_lang: str = "eng+vie"  # OCR language
    max_ocr_blocks: int = 500  # Max OCR blocks to return

class UIElement(BaseModel):
    type: str  # "button", "text", "input", etc.
    text: Optional[str] = None
    rect: Optional[List[int]] = None  # [x, y, width, height]
    control_id: Optional[str] = None
    enabled: bool = True

class OCRBlock(BaseModel):
    text: str
    conf: float  # Confidence score
    rect: List[int]  # [x, y, w, h] relative to snapshot origin

class UISnapshotResponse(BaseModel):
    status: Status
    artifact: Optional[ArtifactRef] = None  # Screenshot artifact
    ocr_text: Optional[str] = None  # Extracted text from OCR (concatenated)
    ocr_blocks: List[OCRBlock] = Field(default_factory=list)  # OCR blocks with bounding boxes
    ui_elements: List[UIElement] = Field(default_factory=list)  # UI tree
    active_window: Optional[Dict[str, Any]] = None  # {title, exe, pid, rect}
    origin: List[int] = Field(default_factory=lambda: [0, 0])  # [origin_x, origin_y] for mapping rect->screen
    summary: str

class UIFindTextRequest(BaseModel):
    job_id: str
    text: str  # Text to find (e.g., "OK", "Yes", "Cancel")
    artifact_id: Optional[str] = None  # Use existing screenshot, or capture new if None
    case_sensitive: bool = False  # Case-sensitive search
    ocr_lang: str = "eng+vie"  # OCR language

class UIFindTextResponse(BaseModel):
    status: Status
    matches: List[OCRBlock] = Field(default_factory=list)  # Found OCR blocks with text
    origin: List[int] = Field(default_factory=lambda: [0, 0])  # [origin_x, origin_y] for coordinate mapping
    summary: str

class UIClickTextRequest(BaseModel):
    job_id: str
    text: str  # Text to find and click
    mode: Literal["desktop", "window", "region"] = "desktop"
    x: Optional[int] = None  # For region mode
    y: Optional[int] = None  # For region mode
    width: Optional[int] = None  # For region mode
    height: Optional[int] = None  # For region mode
    button: Literal["left", "right", "middle"] = "left"
    case_sensitive: bool = False  # Case-sensitive search
    ocr_lang: str = "eng+vie"
    max_ocr_blocks: int = 800

class UIClickTextResponse(BaseModel):
    status: Status
    summary: str
    clicked: bool = False
    x: Optional[int] = None
    y: Optional[int] = None
    matched_text: Optional[str] = None
    rect: Optional[List[int]] = None

class UIWaitTextRequest(BaseModel):
    job_id: str
    expect_text: str  # Text pattern to wait for (regex supported)
    timeout_ms: int = 10000  # Timeout in milliseconds
    mode: Literal["desktop", "window", "region"] = "desktop"
    x: Optional[int] = None
    y: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None
    window_title: Optional[str] = None  # Focus window by title before waiting
    ocr_lang: str = "eng+vie"
    max_ocr_blocks: int = 800
    poll_interval_ms: int = 500  # How often to check (milliseconds)

class UIWaitTextResponse(BaseModel):
    status: Status
    matched: bool = False  # Whether text was found
    ocr_text: str = ""  # Full OCR text when matched
    ocr_blocks: List[OCRBlock] = Field(default_factory=list)  # OCR blocks when matched
    snapshot_artifact_id: Optional[str] = None  # Artifact ID of snapshot when matched
    summary: str
    clicked: bool = False  # Whether text was clicked (always false for wait_text)
    x: Optional[int] = None  # X coordinate of matched text (if available)
    y: Optional[int] = None  # Y coordinate of matched text (if available)
    matched_text: Optional[str] = None  # The matched text string
    rect: Optional[List[int]] = None  # Bounding box of matched text [x, y, width, height]

class UIClickRequest(BaseModel):
    job_id: str
    x: Optional[int] = None
    y: Optional[int] = None
    control_id: Optional[str] = None  # Click by control ID from UI tree
    button: Literal["left", "right", "middle"] = "left"
    window_title: Optional[str] = None  # Focus window by title before clicking

class UIClickResponse(BaseModel):
    status: Status
    summary: str

class UITypeRequest(BaseModel):
    job_id: str
    text: str
    delay_ms: int = 50
    window_title: Optional[str] = None  # Focus window by title before typing  # Delay between keystrokes

class UITypeResponse(BaseModel):
    status: Status
    summary: str

class UIKeyRequest(BaseModel):
    job_id: str
    key: str
    window_title: Optional[str] = None  # Focus window by title before sending key  # "Enter", "Esc", "Tab", "Alt+F4", etc.

class UIKeyResponse(BaseModel):
    status: Status
    summary: str

class UIActiveWindowResponse(BaseModel):
    status: Status
    title: Optional[str] = None
    exe: Optional[str] = None
    pid: Optional[int] = None
    rect: Optional[List[int]] = None  # [x, y, width, height]
    summary: str

# -------------------------
# Helpers: jobs + artifacts + NDJSON
# -------------------------
def job_dir(job_id: str) -> pathlib.Path:
    return JOBS_DIR / job_id

def artifacts_dir(job_id: str) -> pathlib.Path:
    d = job_dir(job_id) / "artifacts"
    d.mkdir(parents=True, exist_ok=True)
    return d

def events_path(job_id: str) -> pathlib.Path:
    p = job_dir(job_id) / "events.ndjson"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p

# Thread-safe event logging
_event_locks: Dict[str, Any] = {}
_lock_lock = threading.Lock()

_approval_locks: Dict[str, Any] = {}

# Terminal Session management
_term_sessions: Dict[str, Dict[str, Any]] = {}
_term_lock = threading.Lock()

def _job_lock(job_id: str, lock_map: Dict[str, Any]) -> threading.Lock:
    """Get/create per-job lock for file-based state (approvals, etc)."""
    with _lock_lock:
        if job_id not in lock_map:
            lock_map[job_id] = threading.Lock()
        return lock_map[job_id]

def _command_digest(command: str) -> str:
    """Stable digest for commands (survives process restarts)."""
    cmd = (command or "").strip()
    return hashlib.sha256(cmd.encode("utf-8", errors="ignore")).hexdigest()

def _approvals_file(job_id: str) -> pathlib.Path:
    return job_dir(job_id) / "approvals.json"

def _pending_approvals_file(job_id: str) -> pathlib.Path:
    return job_dir(job_id) / "pending_approvals.json"

def _read_json(path: pathlib.Path, default):
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        # Wrap logger call in try/except to prevent blocking
        try:
            logger.warning(f"Failed to read JSON from {path}: {e}")
        except:
            pass  # Don't fail if logging fails
        return default

def _write_json_atomic(path: pathlib.Path, obj) -> None:
    """
    Write JSON atomically using temp file + replace.
    
    On Windows, tmp.replace() can fail with PermissionError if target file is locked
    by AV/Indexing/Editor. This function retries with backoff, then falls back to
    direct write if replace fails.
    """
    import time
    tmp = path.with_suffix(path.suffix + ".tmp")
    json_str = json.dumps(obj, ensure_ascii=False, indent=2)
    
    # Write to temp file first
    tmp.write_text(json_str, encoding="utf-8")
    
    # Try atomic replace with retry (Windows file locking issue)
    max_retries = 3
    retry_delay_ms = 100  # Start with 100ms
    
    for attempt in range(max_retries):
        try:
            tmp.replace(path)
            return  # Success
        except (PermissionError, OSError) as e:
            if attempt < max_retries - 1:
                # Retry with exponential backoff to avoid continuous failures on Windows
                # Use small delays (50ms, 100ms, 200ms) to balance between avoiding blocking and allowing file locks to clear
                retry_delay_ms = min(retry_delay_ms * 2, 200)  # Exponential backoff: 100ms ΓåÆ 200ms ΓåÆ 200ms
                time.sleep(retry_delay_ms / 1000.0)  # Convert ms to seconds
                # Wrap logger call in try/except to prevent blocking
                try:
                    logger.warning(
                        f"Atomic replace failed (attempt {attempt + 1}/{max_retries}) for {path}: {e}. Retrying after {retry_delay_ms}ms..."
                    )
                except:
                    pass  # Don't fail if logging fails
            else:
                # Last attempt failed - fallback to direct write
                # Wrap logger call in try/except to prevent blocking
                try:
                    logger.warning(
                        f"Atomic replace failed after {max_retries} attempts for {path}: {e}. "
                        f"Falling back to direct write."
                    )
                except:
                    pass  # Don't fail if logging fails
                try:
                    # Fallback: write directly (may lose atomicity but avoids 500 error)
                    path.write_text(json_str, encoding="utf-8")
                    # Clean up temp file
                    try:
                        tmp.unlink()
                    except Exception:
                        pass  # Best effort cleanup
                    return
                except Exception as fallback_error:
                    # Even direct write failed - this is a real problem
                    # Wrap logger call in try/except to prevent blocking
                    try:
                        logger.error(f"Both atomic replace and direct write failed for {path}: {fallback_error}")
                    except:
                        pass  # Don't fail if logging fails
                    raise

def _upsert_pending_approval(job_id: str, approval_token: str, digest: str, command: str) -> None:
    """Record that a token is pending approval (idempotent)."""
    lock = _job_lock(job_id, _approval_locks)
    with lock:
        pf = _pending_approvals_file(job_id)
        pending = _read_json(pf, {})
        if not isinstance(pending, dict):
            pending = {}
        pending[approval_token] = {
            "digest": digest,
            "command": command,
            "created_at": time.time(),
        }
        # Keep pending list bounded
        max_pending = int(os.getenv("MAX_PENDING_APPROVALS", "200"))
        if max_pending > 0 and len(pending) > max_pending:
            items = sorted(pending.items(), key=lambda kv: kv[1].get("created_at", 0))
            pending = dict(items[-max_pending:])
        _write_json_atomic(pf, pending)

def _pop_pending_approval(job_id: str, approval_token: str) -> Optional[Dict[str, Any]]:
    lock = _job_lock(job_id, _approval_locks)
    with lock:
        pf = _pending_approvals_file(job_id)
        pending = _read_json(pf, {})
        if not isinstance(pending, dict) or approval_token not in pending:
            return None
        entry = pending.pop(approval_token)
        _write_json_atomic(pf, pending)
        return entry

def _peek_pending_approval(job_id: str, approval_token: str) -> Optional[Dict[str, Any]]:
    lock = _job_lock(job_id, _approval_locks)
    with lock:
        pending = _read_json(_pending_approvals_file(job_id), {})
        if not isinstance(pending, dict):
            return None
        return pending.get(approval_token)

def _prune_artifacts(job_id: str) -> None:
    """Best-effort retention to prevent disk blow-up under stress.
    
    NOTE: No lock needed (like original stable version) - best-effort cleanup.
    Race condition is rare and handled by try/except.
    """
    try:
        max_files = int(os.getenv("MAX_ARTIFACT_FILES", "300"))
        if max_files <= 0:
            return
        ad = artifacts_dir(job_id)
        files = [p for p in ad.glob("*") if p.is_file()]
        if len(files) <= max_files:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        for p in files[: max(0, len(files) - max_files)]:
            try:
                p.unlink()
            except Exception as e:
                # Log warning with context for debugging
                logger.warning(
                    f"Failed to prune artifact file (best-effort, continuing): "
                    f"job_id={job_id}, file={p}, error={type(e).__name__}: {e}"
                )
    except Exception as e:
        # Log warning with context for debugging (best-effort operation, don't fail job)
        logger.warning(
            f"Failed to prune artifacts (best-effort, continuing): "
            f"job_id={job_id}, error={type(e).__name__}: {e}",
            exc_info=True
        )

# -------------------------
# Job status inference
# -------------------------
def _infer_job_status(prev_status: str, event: Dict[str, Any]) -> str:
    """Infer persisted job status from an event (best-effort)."""
    prev = (prev_status or "OK").upper()
    
    et = str(event.get("type", "")).lower()
    level = str(event.get("level", "")).lower()

    # Priority 1: Timeout is retryable, not permanent failure (check before level=error)
    # This prevents job from getting stuck in FAILED state due to a single timeout
    if et == "timeout":
        return "RETRYABLE_ERROR"
    
    # Priority 2: Error states can override DONE (allow DONE -> FAILED)
    # But timeout is already handled above, so this won't catch timeout events
    if level == "error":
        return "FAILED"
    
    # Priority 2: Approval states
    if et == "approval_required":
        return "NEED_APPROVAL"
    if et in {"approval_granted", "approval_used"}:
        return "OK"
    
    # Priority 3: Completion states (only from explicit completion events)
    # DONE only comes from plan_completed or job_completed, NOT from command_end
    # This prevents premature DONE that could hide subsequent errors
    if et == "plan_completed":
        # Fix: Use final_status from event if available, and don't regress from RETRYABLE_ERROR to DONE
        final_status = event.get("final_status", "").upper()
        if final_status:
            # If event has final_status, use it (prevents regress from RETRYABLE_ERROR to DONE)
            if final_status in {"DONE", "FAILED", "RETRYABLE_ERROR", "NEED_APPROVAL"}:
                return final_status
        # If no final_status, check if prev status is RETRYABLE_ERROR (don't regress)
        if prev == "RETRYABLE_ERROR":
            return "RETRYABLE_ERROR"  # Don't regress from RETRYABLE_ERROR to DONE
        return "DONE"
    if et == "job_completed":
        return "DONE"
    
    # Fix: Handle device_exec_completed event to reflect device failures in job status
    if et == "device_exec_completed":
        event_status = event.get("status", "").upper()
        if event_status == "FAILED":
            return "FAILED"
        elif event_status == "RETRYABLE_ERROR":
            return "RETRYABLE_ERROR"
        # If status is OK/DONE, don't change job status (device success doesn't override job errors)
        return prev
    
    # command_end does NOT set DONE (job remains OK/active until plan/job completion)
    # This allows errors after a successful command to be properly tracked
    # However, if exit_code==0, set status to OK to clear any previous RETRYABLE_ERROR/FAILED
    # This prevents job from being stuck in error state after a successful retry
    if et == "command_end":
        exit_code = event.get("exit_code", -1)
        if exit_code != 0:
            return "FAILED"
        # exit_code == 0: clear error states, set to OK (not DONE, as job may continue)
        return "OK"
    
    # Never regress FAILED (but allow DONE -> FAILED if error occurs)
    if prev == "FAILED":
        return "FAILED"
    
    # Fix: Never regress RETRYABLE_ERROR to DONE (unless explicitly cleared by OK)
    if prev == "RETRYABLE_ERROR" and et not in {"command_end", "approval_granted", "approval_used"}:
        # Only allow clearing RETRYABLE_ERROR with successful command or approval
        return "RETRYABLE_ERROR"

    # Default: still active
    return prev if prev in {"OK", "DONE", "NEED_APPROVAL", "RETRYABLE_ERROR"} else "OK"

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
                "## API Requests (GPT Action ΓåÆ BackendOS) - Full Log",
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
                "## API Responses (BackendOS ΓåÆ GPT Action) - Full Log",
                "",
            ])
            for resp in api_responses[-15:]:  # Last 15 responses
                status_emoji = "Γ£à" if resp['status_code'] < 400 else "Γ¥î"
                context_lines.append(f"### {status_emoji} {resp['method']} {resp['path']} ΓåÆ {resp['status_code']} ({resp['process_time_ms']}ms) - {resp['ts']}")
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
                status_emoji = "ΓÅ│" if appr['type'] == "approval_required" else "Γ£à" if appr['type'] == "approval_granted" else "Γ£ô"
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

def append_event(job_id: str, event: Dict[str, Any]) -> None:
    """Append event to NDJSON log with thread safety."""
    # Sanitize event BEFORE acquiring lock to minimize lock hold time
    event = dict(event)
    event["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    
    # Sanitize event: truncate long string fields to prevent extremely long lines
    # that could break tail-read (max ~4KB per field, except for structured data)
    MAX_FIELD_LENGTH = int(os.getenv("MAX_EVENT_FIELD_LENGTH", "4096"))
    cmd_digest = None
    
    # First pass: handle cmd/command fields and compute digest
    for key, value in list(event.items()):  # Use list() to avoid modification during iteration
        if isinstance(value, str) and len(value) > MAX_FIELD_LENGTH:
            if key in ("command", "cmd"):
                # Compute digest from original value before truncation
                cmd_digest = hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:12]
                event[key] = value[:MAX_FIELD_LENGTH] + f"... [truncated, digest={cmd_digest}]"
    
    # Add cmd_digest if we computed it
    if cmd_digest is not None:
        event["cmd_digest"] = cmd_digest
    
    # Second pass: truncate other long string fields
    for key, value in list(event.items()):
        if isinstance(value, str) and len(value) > MAX_FIELD_LENGTH and key not in ("command", "cmd", "cmd_digest"):
            # Truncate but keep prefix for debugging
            event[key] = value[:MAX_FIELD_LENGTH] + f"... [truncated {len(value) - MAX_FIELD_LENGTH} chars]"
    
    # Prepare JSON string before acquiring lock
    event_json = json.dumps(event, ensure_ascii=False) + "\n"
    events_file = events_path(job_id)
    
    # Get or create lock for this job
    lock = _job_lock(job_id, _event_locks)
    
    # Hold lock only for the actual file write (minimize lock time)
    with lock:
        with events_file.open("a", encoding="utf-8") as f:
            f.write(event_json)
        
        # Update job context file in workspace (best-effort, async-like)
        # Only update for important events to avoid I/O overhead
        # Run in background thread to avoid blocking append_event()
        important_events = {
            "job_created", "command_end", "fs_write", "fs_read", "fs_list",
            "term_start", "term_send", "term_read", "term_stop",
            "ui_snapshot", "screenshot_capture",
            "approval_required", "approval_granted", "approval_used",
            "device_found", "device_exec_completed", "plan_completed",
            "api_request", "api_response"
        }
        if event.get("type") in important_events or event.get("level") == "error":
            # Run update_job_context() in background thread to avoid blocking append_event()
            def update_context_async():
                try:
                    update_job_context(job_id)
                except:
                    pass  # Don't fail if context update fails
            threading.Thread(target=update_context_async, daemon=True).start()
            
            # Touch job meta while holding the lock to avoid race conditions
            # Only do this for important events to avoid I/O overhead in loops
            try:
                meta_path = job_dir(job_id) / "job.json"
                if meta_path.exists():
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    meta["updated_at"] = time.time()
                    meta["status"] = _infer_job_status(meta.get("status", "OK"), event)
                    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            except:
                pass
        
    # Rotate events log if too large (prevent I/O bottleneck)
    # Move rotation outside lock to avoid blocking other threads
    try:
        max_events_size_mb = int(os.getenv("MAX_EVENTS_SIZE_MB", "100"))  # Default 100MB
        if max_events_size_mb > 0 and events_file.exists():
            size_mb = events_file.stat().st_size / (1024 * 1024)
            if size_mb > max_events_size_mb:
                # Rotate in background thread to avoid blocking
                def rotate_async():
                    try:
                        # Rotate: keep last 50% of file (by lines, approximate)
                        # This is best-effort to prevent disk blow-up while keeping recent history
                        with events_file.open("rb") as f:
                            f.seek(0, 2)
                            total_size = f.tell()
                            # Keep last 50% (seek to middle)
                            f.seek(total_size // 2, 0)
                            # Find next newline
                            chunk = f.read(65536)
                            nl_pos = chunk.find(b"\n")
                            if nl_pos >= 0:
                                keep_from = total_size // 2 + nl_pos + 1
                                # Read from keep_from to end
                                f.seek(keep_from, 0)
                                new_content = f.read()
                                # Write back (atomic-ish: write to temp then replace)
                                temp_file = events_file.with_suffix(".tmp")
                                with temp_file.open("wb") as out:
                                    out.write(new_content)
                                temp_file.replace(events_file)
                    except Exception:
                        pass  # Never let rotation break logging
                threading.Thread(target=rotate_async, daemon=True).start()
    except Exception:
        pass  # Never let rotation check break logging

def stream_log_path(stream_id: str) -> Path:
    """Gets path for a stream log file (safe name)."""
    # Sanitize stream_id to prevent path traversal
    safe_id = "".join(c for c in stream_id if c.isalnum() or c in ("-", "_")).strip()
    return SWARM_STREAMS_DIR / f"{safe_id}.ndjson"

_stream_last_text = {} # In-memory cache for delta calc
_stream_locks = {}     # Locks for stream files

def append_stream_log(stream_id: str, entry: Dict[str, Any]) -> None:
    """Append stream entry to NDJSON log with smart delta optimization."""
    entry = dict(entry)
    if "ts" not in entry:
        entry["ts"] = time.time()
        
    full_text = entry.get("text", "")
    last_text = _stream_last_text.get(stream_id, "")
    is_done = entry.get("kind") == "done"
    
    # Calculate delta (Smart Delta)
    if full_text.startswith(last_text):
        delta = full_text[len(last_text):]
    else:
        delta = full_text
        
    # Skip if nothing changed and not the final message
    if not delta and not is_done:
        return
        
    # Update cache
    if is_done:
        _stream_last_text.pop(stream_id, None)
    else:
        _stream_last_text[stream_id] = full_text
        
    # Optimize entry for storage: keep delta, clear full text for middle snapshots to save space
    entry["delta"] = delta
    if not is_done:
        entry["text"] = "" 
    
    # Prep log line
    log_line = json.dumps(entry, ensure_ascii=False) + "\n"
    p = stream_log_path(stream_id)
    
    lock = _job_lock(stream_id, _stream_locks)
    with lock:
        with p.open("a", encoding="utf-8") as f:
            f.write(log_line)
            
    # Rotation (simplified for streams: cap total size per file)
    try:
        max_size_mb = int(os.getenv("MAX_STREAM_SIZE_MB", "50"))
        if max_size_mb > 0 and p.stat().st_size > max_size_mb * 1024 * 1024:
            # Atomic truncate (keep last 25% for streams)
            def rotate_stream_async():
                try:
                    with p.open("rb") as f:
                        f.seek(0, 2)
                        total = f.tell()
                        f.seek(max(0, total - (max_size_mb * 1024 * 1024 // 4)))
                        f.read(1024) # Skip partial line
                        rest = f.read()
                        temp = p.with_suffix(".tmp")
                        temp.write_bytes(rest)
                        temp.replace(p)
                except:
                    pass
            threading.Thread(target=rotate_stream_async, daemon=True).start()
    except:
        pass

def save_artifact(job_id: str, kind: str, content: bytes, ext: str, mime: Optional[str] = None) -> ArtifactRef:
    """Save artifact (simple version like original stable - no lock)"""
    aid = f"{kind}_{uuid.uuid4().hex[:8]}"
    path = artifacts_dir(job_id) / f"{aid}.{ext}"
    # Cap log artifacts to avoid disk blow-up
    if kind == "log":
        max_bytes = int(os.getenv("MAX_LOG_ARTIFACT_BYTES", "1048576"))  # 1MB default
        if max_bytes > 0 and len(content) > max_bytes:
            marker = f"\n...[log truncated: {len(content)} bytes -> {max_bytes} bytes]...\n".encode("utf-8")
            keep = max_bytes - len(marker)
            if keep <= 0:
                content = content[-max_bytes:]
            else:
                content = marker + content[-keep:]
    path.write_bytes(content)
    _prune_artifacts(job_id)
    return ArtifactRef(id=aid, kind=kind, mime=mime)

def load_job_meta(job_id: str) -> Dict[str, Any]:
    meta_path = job_dir(job_id) / "job.json"
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail="Job not found")
    
    # Use lock to avoid concurrent read/write race condition (prevent JSON corruption errors)
    lock = _job_lock(job_id, _event_locks)
    with lock:
        try:
            content = meta_path.read_text(encoding="utf-8")
            if not content.strip():
                # Empty file - treat as not found
                raise HTTPException(status_code=404, detail="Job metadata is empty")
            meta = json.loads(content)
            return meta
        except json.JSONDecodeError as e:
            # JSON parse error - likely corrupted file or concurrent write
            try:
                logger.error(f"Failed to parse job metadata for {job_id}: {e}")
            except:
                pass
            raise HTTPException(status_code=500, detail=f"Failed to load job metadata: Invalid JSON format")
        except HTTPException:
            raise  # Re-raise HTTPException as-is
        except Exception as e:
            # Wrap logger call in try/except to prevent blocking
            try:
                logger.error(f"Failed to load job metadata for {job_id}: {e}", exc_info=True)
            except:
                pass  # Don't fail if logging fails
            raise HTTPException(status_code=500, detail=f"Failed to load job metadata: {e}")

# -------------------------
# Terminal Session Helpers
# -------------------------
# Term session tuning
MAX_TERM_BUFFER_BYTES = int(os.getenv("MAX_TERM_BUFFER_BYTES", "2097152"))  # 2MB per stream
TERM_SESSION_IDLE_SEC = int(os.getenv("TERM_SESSION_IDLE_SEC", "900"))      # 15 min
TERM_READ_CHUNK_BYTES = int(os.getenv("TERM_READ_CHUNK_BYTES", "4096"))

# Session metadata for auto-renewal
_term_session_metadata: Dict[str, Dict[str, Any]] = {}

def _now() -> float:
    return time.time()

def _trim_buffer(buf: bytearray, base_offset: int) -> int:
    """Keep only the last MAX_TERM_BUFFER_BYTES, return new base_offset."""
    if len(buf) <= MAX_TERM_BUFFER_BYTES:
        return base_offset
    drop = len(buf) - MAX_TERM_BUFFER_BYTES
    del buf[:drop]
    return base_offset + drop

def _spawn_winpty_if_available(shell_cmd: List[str], cwd: str):
    """
    Best-effort PTY on Windows via pywinpty/winpty.
    Returns (kind, proc) or (None, None) if not available.
    """
    try:
        # Common module name for pywinpty is 'winpty'
        from winpty import PtyProcess  # type: ignore
        cmdline = subprocess.list2cmdline(shell_cmd)
        proc = PtyProcess.spawn(cmdline, cwd=cwd)
        return "pty", proc
    except Exception:
        return None, None

def _start_pipe_drainers(session: Dict[str, Any]) -> None:
    """
    Drain stdout/stderr in background threads into byte buffers.
    This avoids blocking reads in request handlers and stabilizes offsets.
    """
    def _drain(name: str):
        stream = session.get(name)
        if stream is None:
            return
        while True:
            try:
                chunk = stream.read(TERM_READ_CHUNK_BYTES)
                if not chunk:
                    break
                with session["lock"]:
                    if name == "stdout_stream":
                        session["stdout_buf"].extend(chunk)
                        session["stdout_base"] = _trim_buffer(session["stdout_buf"], session["stdout_base"])
                    else:
                        session["stderr_buf"].extend(chunk)
                        session["stderr_base"] = _trim_buffer(session["stderr_buf"], session["stderr_base"])
                    session["data_event"].set()
            except Exception:
                break
        session["data_event"].set()

    t1 = threading.Thread(target=_drain, args=("stdout_stream",), daemon=True)
    t2 = threading.Thread(target=_drain, args=("stderr_stream",), daemon=True)
    t1.start()
    t2.start()
    session["threads"] = [t1, t2]

def _term_session_gc() -> None:
    """Kill and remove idle or expired sessions (lifespan enforcement)."""
    now = _now()
    with _term_lock:
        dead = []
        for sid, s in _term_sessions.items():
            # Per-session inactivity timeout (override or fallback global idle)
            limit = s.get("timeout_sec") or TERM_SESSION_IDLE_SEC
            last = s.get("last_activity", s.get("created_at", 0.0))
            idle = now - last
            if limit is not None and idle > limit:
                dead.append((sid, "idle"))
                    
        for sid, reason in dead:
            s = _term_sessions.get(sid)
            try:
                if s:
                    logger.warning(f"GC: Killing {reason} terminal session {sid} (job_id={s.get('job_id')})")
                    if s.get("kind") == "pty":
                        p = s.get("process")
                        try:
                            if hasattr(p, "close"):
                                p.close()
                        except Exception:
                            pass
                    else:
                        p = s.get("process")
                        try:
                            p.kill()
                        except Exception:
                            pass
            finally:
                _term_sessions.pop(sid, None)

def _start_term_gc_loop():
    """Background thread to periodically run GC on terminal sessions."""
    def _loop():
        while True:
            try:
                _term_session_gc()
            except Exception as e:
                try:
                    logger.error(f"Error in terminal GC loop: {e}")
                except:
                    pass
            time.sleep(10)  # Check every 10 seconds
            
    t = threading.Thread(target=_loop, name="term_gc_loop", daemon=True)
    t.start()
    return t

# Initialize background GC loop
_start_term_gc_loop()

def _cleanup_term_session(session_id: str) -> None:
    """Cleanup terminal session."""
    with _term_lock:
        if session_id in _term_sessions:
            session = _term_sessions[session_id]
            process = session.get("process")
            if process and process.poll() is None:
                try:
                    process.terminate()
                    process.wait(timeout=2)
                except Exception:
                    try:
                        process.kill()
                    except Exception:
                        pass
            _term_sessions.pop(session_id, None)

def _get_term_session(session_id: str) -> Dict[str, Any]:
    """Get terminal session, raise 404 if not found. Check timeout and kill if expired.
    
    If session not found but metadata exists, raise 408 with renewal hint.
    """
    _term_session_gc()
    with _term_lock:
        if session_id not in _term_sessions:
            # Check if we have metadata for this session (was created before)
            if session_id in _term_session_metadata:
                # Session existed but timed out - suggest renewal
                logger.info(f"Session {session_id} not found but metadata exists (likely timed out)")
                raise HTTPException(
                    status_code=408,
                    detail=f"Terminal session timeout. Use POST /v1/term/start to create new session."
                )
            else:
                # Session never existed or metadata cleaned up
                raise HTTPException(status_code=404, detail="Terminal session not found")
        session = _term_sessions[session_id]
        
        # Check inactivity timeout (NOT lifespan)
        timeout_sec = session.get("timeout_sec") or TERM_SESSION_IDLE_SEC
        last = session.get("last_activity", session.get("created_at", 0.0))
        idle = _now() - last
        
        if timeout_sec is not None and idle > timeout_sec:
            logger.warning(
                f"Terminal session {session_id} idle-timeout: "
                f"idle={idle:.1f}s, limit={timeout_sec}s, job_id={session.get('job_id')}"
            )
            
            process = session.get("process")
            if process:
                try:
                    if session.get("kind") == "pty":
                        if hasattr(process, "close"):
                            process.close()
                    else:
                        # GRACEFUL SHUTDOWN: Try SIGTERM first, then SIGKILL
                        try:
                            process.terminate()  # SIGTERM
                            # Wait up to 2 seconds for graceful shutdown
                            try:
                                process.wait(timeout=2)
                                logger.info(f"Process terminated gracefully for session {session_id}")
                            except subprocess.TimeoutExpired:
                                # Process didn't exit, force kill
                                process.kill()  # SIGKILL
                                logger.warning(f"Process force killed for session {session_id}")
                        except Exception as e:
                            logger.error(f"Failed to terminate process for session {session_id}: {e}")
                            # Fallback to kill
                            try:
                                process.kill()
                            except Exception:
                                pass
                except Exception as e:
                    logger.error(f"Error killing process for session {session_id}: {e}")
            
            _term_sessions.pop(session_id, None)
            raise HTTPException(
                status_code=408,
                detail=f"Terminal session idle timeout after {timeout_sec}s (no activity)"
            )
        
        return session

# -------------------------
# UI Automation Helpers
# -------------------------
def _ocr_image_blocks(img_bytes: bytes, lang: str = "eng+vie", max_blocks: int = 500) -> List[Dict[str, Any]]:
    """OCR with bounding boxes. Returns blocks: {text, conf, rect:[x,y,w,h]}."""
    try:
        from PIL import Image
        import io
        import pytesseract
        img = Image.open(io.BytesIO(img_bytes))
        # Try requested lang, fallback to eng
        try:
            data = pytesseract.image_to_data(img, lang=lang, output_type=pytesseract.Output.DICT)
        except Exception:
            data = pytesseract.image_to_data(img, lang="eng", output_type=pytesseract.Output.DICT)
        blocks: List[Dict[str, Any]] = []
        n = len(data.get("text", []))
        for i in range(n):
            t = (data["text"][i] or "").strip()
            if not t:
                continue
            try:
                conf = float(data.get("conf", ["-1"])[i])
            except Exception:
                conf = -1.0
            x = int(data["left"][i]); y = int(data["top"][i])
            w = int(data["width"][i]); h = int(data["height"][i])
            blocks.append({"text": t, "conf": conf, "rect": [x, y, w, h]})
            if len(blocks) >= max_blocks:
                break
        return blocks
    except ImportError:
        # Fallback: easyocr (if available)
        try:
            from PIL import Image
            import io
            import easyocr
            import numpy as np
            img = Image.open(io.BytesIO(img_bytes))
            reader = easyocr.Reader(["en", "vi"], gpu=False)
            results = reader.readtext(np.array(img))
            blocks = []
            for (bbox, t, conf) in results[:max_blocks]:
                # bbox: [[x1,y1],[x2,y2],[x3,y3],[x4,y4]]
                xs = [p[0] for p in bbox]; ys = [p[1] for p in bbox]
                x1, y1, x2, y2 = int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))
                blocks.append({"text": str(t), "conf": float(conf), "rect": [x1, y1, x2 - x1, y2 - y1]})
            return blocks
        except Exception:
            return []
    except Exception:
        return []

def _ocr_blocks_to_text(blocks: List[Dict[str, Any]]) -> str:
    """Simple concatenation; caller can still use blocks for precise clicking."""
    return " ".join([b.get("text","") for b in blocks if b.get("text")]).strip()

def _get_ui_tree_windows(max_elements: int = 200) -> List[UIElement]:
    """Get Windows UI Automation tree from active window."""
    try:
        import pywinauto
        from pywinauto import Application
        from pywinauto.findwindows import ElementNotFoundError
        
        elements: List[UIElement] = []
        
        try:
            # Connect to active window
            app = Application(backend="uia").connect(active_only=True)
            if not app.windows():
                return []
            
            # Get top-level window
            top_window = app.top_window()
            
            def walk_element(elem, depth=0, max_depth=5):
                """Recursively walk UIA tree."""
                if depth > max_depth or len(elements) >= max_elements:
                    return
                
                try:
                    # Get element info
                    control_type = getattr(elem, "element_info", None)
                    if control_type:
                        control_type_name = str(control_type.control_type)
                    else:
                        control_type_name = "Unknown"
                    
                    # Get text/label
                    text = ""
                    try:
                        text = elem.window_text() if hasattr(elem, "window_text") else ""
                    except:
                        pass
                    
                    # Get rectangle
                    rect = None
                    try:
                        if hasattr(elem, "rectangle"):
                            r = elem.rectangle()
                            rect = [r.left, r.top, r.width(), r.height()]
                    except:
                        pass
                    
                    # Get automation ID or name for control_id
                    control_id = None
                    try:
                        if hasattr(elem, "element_info"):
                            control_id = getattr(elem.element_info, "automation_id", None) or \
                                        getattr(elem.element_info, "name", None)
                    except:
                        pass
                    
                    # Only add if has useful info (text, rect, or control_id)
                    if text or rect or control_id:
                        elements.append(UIElement(
                            type=control_type_name,
                            text=text[:200] if text else "",  # Limit text length
                            rect=rect or [0, 0, 0, 0],
                            control_id=str(control_id) if control_id else None
                        ))
                    
                    # Walk children
                    try:
                        if hasattr(elem, "children"):
                            for child in elem.children():
                                walk_element(child, depth + 1, max_depth)
                    except:
                        pass
                        
                except Exception:
                    pass  # Skip problematic elements
            
            # Start walking from top window
            walk_element(top_window)
            
        except ElementNotFoundError:
            return []
        except Exception:
            return []
        
        return elements[:max_elements]
        
    except ImportError:
        return []  # pywinauto not available
    except Exception:
        return []

def _get_active_window_info() -> Optional[Dict[str, Any]]:
    """Get active window information (Windows)."""
    try:
        import win32gui
        import win32process
        import win32api
        import win32con
        hwnd = win32gui.GetForegroundWindow()
        title = win32gui.GetWindowText(hwnd)
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        rect = win32gui.GetWindowRect(hwnd)
        exe = None
        try:
            handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, pid)
            exe = win32process.GetModuleFileNameEx(handle, 0)
        except:
            pass
        return {
            "title": title,
            "pid": pid,
            "rect": [rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]],
            "exe": exe
        }
    except ImportError:
        return None
    except Exception:
        return None

def _focus_window_by_title(title_pattern: str) -> bool:
    """Find and focus window by title pattern (Windows)."""
    try:
        import win32gui
        import win32con
        
        def enum_windows_callback(hwnd, windows):
            if win32gui.IsWindowVisible(hwnd):
                window_title = win32gui.GetWindowText(hwnd)
                if title_pattern.lower() in window_title.lower():
                    windows.append((hwnd, window_title))
            return True
        
        windows = []
        win32gui.EnumWindows(enum_windows_callback, windows)
        
        if windows:
            hwnd, _ = windows[0]  # Take first match
            # Bring to front
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
            win32gui.BringWindowToTop(hwnd)
            return True
        return False
    except ImportError:
        return False
    except Exception:
        return False

def _focus_window_by_hwnd(hwnd: int) -> bool:
    """Focus window by handle (Windows)."""
    try:
        import win32gui
        import win32con
        if win32gui.IsWindow(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
            win32gui.BringWindowToTop(hwnd)
            return True
        return False
    except ImportError:
        return False
    except Exception:
        return False

def _click_at(x: int, y: int, button: str = "left") -> bool:
    """Click at coordinates (Windows)."""
    try:
        import pyautogui
        if button == "left":
            pyautogui.click(x, y)
        elif button == "right":
            pyautogui.rightClick(x, y)
        elif button == "middle":
            pyautogui.middleClick(x, y)
        return True
    except ImportError:
        # Fallback: use win32api
        try:
            import win32api
            import win32con
            win32api.SetCursorPos((x, y))
            if button == "left":
                win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, x, y, 0, 0)
                win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, x, y, 0, 0)
            elif button == "right":
                win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTDOWN, x, y, 0, 0)
                win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTUP, x, y, 0, 0)
            return True
        except:
            return False
    except Exception:
        return False

def _type_text(text: str, delay_ms: int = 50) -> bool:
    """Type text (Windows)."""
    try:
        import pyautogui
        pyautogui.write(text, interval=delay_ms / 1000.0)
        return True
    except ImportError:
        # Fallback: use win32api
        try:
            import win32api
            import win32con
            import time
            for char in text:
                vk = win32api.VkKeyScan(char)
                if vk != -1:
                    vk_code = vk & 0xFF
                    shift_state = (vk >> 8) & 0xFF
                    
                    # Press modifier keys if needed
                    if shift_state & 1:  # SHIFT
                        win32api.keybd_event(win32con.VK_SHIFT, 0, 0, 0)
                    if shift_state & 2:  # CTRL
                        win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
                    if shift_state & 4:  # ALT
                        win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
                    
                    # Press the key
                    win32api.keybd_event(vk_code, 0, 0, 0)
                    time.sleep(delay_ms / 1000.0)
                    win32api.keybd_event(vk_code, 0, win32con.KEYEVENTF_KEYUP, 0)
                    
                    # Release modifier keys
                    if shift_state & 4:  # ALT
                        win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
                    if shift_state & 2:  # CTRL
                        win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
                    if shift_state & 1:  # SHIFT
                        win32api.keybd_event(win32con.VK_SHIFT, 0, win32con.KEYEVENTF_KEYUP, 0)
            return True
        except:
            return False
    except Exception:
        return False

def _send_key(key: str) -> bool:
    """Send key (Enter, Esc, Tab, etc.)."""
    try:
        import pyautogui
        key_map = {
            "Enter": "enter",
            "Esc": "escape",
            "Tab": "tab",
            "Space": "space",
            "Backspace": "backspace",
            "Delete": "delete",
            "Alt+F4": ["alt", "f4"],
        }
        if key in key_map:
            mapped = key_map[key]
            if isinstance(mapped, list):
                # Key combination - use hotkey
                pyautogui.hotkey(*[k.lower() for k in mapped])
            else:
                # Single key - use press
                pyautogui.press(mapped)
            return True
        elif "+" in key:
            # Key combination like "Alt+F4"
            keys = [k.strip().lower() for k in key.split("+")]
            pyautogui.hotkey(*keys)
            return True
        else:
            pyautogui.press(key.lower())
            return True
    except ImportError:
        # Fallback: use win32api
        try:
            import win32api
            import win32con
            vk_map = {
                "Enter": win32con.VK_RETURN,
                "Esc": win32con.VK_ESCAPE,
                "Tab": win32con.VK_TAB,
                "Space": win32con.VK_SPACE,
                "Backspace": win32con.VK_BACK,
                "Delete": win32con.VK_DELETE,
            }
            if key in vk_map:
                win32api.keybd_event(vk_map[key], 0, 0, 0)
                win32api.keybd_event(vk_map[key], 0, win32con.KEYEVENTF_KEYUP, 0)
                return True
            return False
        except:
            return False
    except Exception:
        return False

def _normalize_unicode_path(path_str: str) -> str:
    """
    Normalize Unicode path for Windows compatibility.
    Handles Unicode characters that might cause issues on Windows filesystem.
    """
    try:
        # Normalize Unicode characters (NFC normalization)
        import unicodedata
        normalized = unicodedata.normalize('NFC', path_str)
        return normalized
    except Exception:
        # Fallback: return as-is if normalization fails
        return path_str

def _resolve_against_workspace(workspace: pathlib.Path, target_path: str) -> pathlib.Path:
    """
    Resolve a path for a job:
    - If relative, treat it as relative to workspace (NOT server CWD).
    - If absolute, keep it.
    - Normalizes Unicode paths for Windows compatibility.
    - Backward compatibility: "workspace" or "/workspace" ΓåÆ workspace root (.)
    """
    target_path = target_path.strip()
    
    # Backward compatibility: allow "workspace" to mean workspace root
    if target_path in ("workspace", "/workspace"):
        target_path = "."
    
    try:
        # Normalize Unicode path
        normalized_path = _normalize_unicode_path(target_path)
        p = pathlib.Path(normalized_path)
        if not p.is_absolute():
            # Empty or "." means workspace root
            if not target_path or target_path == ".":
                return workspace
            p = workspace / p
        # Use resolve with strict=False to handle non-existent paths
        resolved = p.resolve(strict=False)
        return resolved
    except Exception as e:
        # If path resolution fails, try without normalization as fallback
        try:
            p = pathlib.Path(target_path)
            if not p.is_absolute():
                p = workspace / p
            return p.resolve(strict=False)
        except Exception:
            # Last resort: return the path as-is (will fail later with better error message)
            return workspace / target_path

def resolve_job_path(job_id: str, target_path: str) -> pathlib.Path:
    meta = load_job_meta(job_id)
    ws = pathlib.Path(meta["workspace_path"]).resolve(strict=False)
    return _resolve_against_workspace(ws, target_path)

def resolve_job_cwd(job_id: str, cwd: str) -> str:
    return str(resolve_job_path(job_id, cwd))

def infer_encoding_from_path(file_path: str) -> str:
    """
    Infer encoding from file extension and name:
    - .json, .yaml, .yml, .js, .ts, .jsx, .tsx, .html, .css, .py, .md, .xml, .svg ΓåÆ utf-8 (no BOM)
    - Special files without extension: .env, .gitignore, Dockerfile ΓåÆ utf-8 (no BOM)
    - .txt, .log, .csv ΓåÆ utf-8-sig (BOM for Notepad compatibility)
    - Default: utf-8-sig (backward compatible)
    """
    p = pathlib.Path(file_path)
    ext = p.suffix.lower()
    name_lower = p.name.lower()
    
    # Files that should NOT have BOM (for parsers/frontend)
    # Check both extension and full filename for dotfiles/files without extension
    no_bom_exts = {".json", ".yaml", ".yml", ".js", ".ts", ".jsx", ".tsx", 
                    ".html", ".css", ".py", ".md", ".xml", ".svg", ".toml",
                    ".ini", ".conf", ".config"}
    
    # Special files without extension (dotfiles or common config files)
    no_bom_names = {".env", ".gitignore", ".dockerignore", "dockerfile", 
                     ".editorconfig", ".prettierrc", ".eslintrc"}
    
    # Files that should have BOM (for Notepad/Windows tools)
    bom_exts = {".txt", ".log", ".csv", ".bat", ".ps1", ".cmd"}
    
    if ext in no_bom_exts or name_lower in no_bom_names:
        return "utf-8"
    elif ext in bom_exts:
        return "utf-8-sig"
    else:
        # Default: utf-8-sig for backward compatibility
        return "utf-8-sig"

def validate_path_security(job_id: str, target_path: str) -> None:
    """
    Validate that the path is secure:
    1. Checks workspace jail if enabled.
    2. Blocks Windows reserved device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9).
    """
    try:
        # 1. Windows Reserved Names Guard (Global)
        if sys.platform == "win32":
            validate_windows_reserved(target_path)

        # 2. Workspace Jail Guard
        meta = load_job_meta(job_id)
        policy = meta.get("policy", {})
        # Default to False (Full Power) to match Policy model default
        if not policy.get("workspace_jail", False):
            return
        
        # Check if strict mode is enabled (default: True when workspace_jail=True)
        strict_mode = os.getenv("WORKSPACE_JAIL_STRICT", "1").lower() in ("1", "true", "yes")
        
        # Use strict=False to handle paths that don't exist yet (e.g., fs_write before mkdir)
        ws = pathlib.Path(meta["workspace_path"]).resolve(strict=False)
        tp = _resolve_against_workspace(ws, target_path)
        
        try:
            tp.relative_to(ws)
        except (ValueError, TypeError) as e:
            # Path escapes jail - this is a legitimate error, raise HTTPException
            raise HTTPException(status_code=400, detail=f"Path escapes workspace jail: {tp} not under {ws}")
        except Exception as e:
            # Other exceptions (e.g., Unicode issues, path resolution errors)
            # In strict mode (default), fail-closed: raise error instead of silently allowing
            if strict_mode:
                logger.error(
                    f"Workspace jail check failed (strict mode): job_id={job_id}, "
                    f"path={target_path}, error={type(e).__name__}: {e}",
                    exc_info=True
                )
                raise HTTPException(
                    status_code=400,
                    detail=f"Workspace jail check failed: {type(e).__name__}: {e}. "
                           f"Path may contain invalid characters or be unresolvable."
                )
            else:
                # Non-strict mode (legacy behavior): log warning and allow
                logger.warning(
                    f"Workspace jail check failed (non-strict mode, allowing): "
                    f"job_id={job_id}, path={target_path}, error={type(e).__name__}: {e}"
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

def summarize_output(stdout: str, stderr: str, exit_code: int, error_code: Optional[str] = None) -> str:
    """Generate a concise summary of command output for GPT."""
    if exit_code == 0:
        # Success: summarize what was done
        if stdout.strip():
            lines = stdout.strip().splitlines()
            if len(lines) == 1:
                return f"Command succeeded: {lines[0][:150]}"
            else:
                return f"Command succeeded. Output: {lines[0][:100]}... ({len(lines)} lines)"
        return "Command succeeded with no output."
    
    # Failure: prioritize error information
    if error_code:
        error_context = {
            "COMMAND_NOT_FOUND": "Command not found or not in PATH",
            "PERMISSION_DENIED": "Permission denied",
            "FILE_NOT_FOUND": "File or directory not found",
            "FILE_EXISTS": "File already exists",
            "MISSING_DEPENDENCY": "Missing required dependency or module",
            "TIMEOUT": "Command timed out",
        }.get(error_code, "Command failed")
        
        if stderr.strip():
            first_error = stderr.strip().splitlines()[0][:150]
            return f"{error_context}: {first_error}"
        elif stdout.strip():
            first_line = stdout.strip().splitlines()[0][:150]
            return f"{error_context}: {first_line}"
        return error_context
    
    # Fallback: use stderr or stdout
    if stderr.strip():
        first = stderr.strip().splitlines()[0][:200]
        return f"Command failed (exit {exit_code}): {first}"
    if stdout.strip():
        first = stdout.strip().splitlines()[0][:200]
        return f"Command failed (exit {exit_code}): {first}"
    return f"Command failed with exit code {exit_code}"

def map_error_code(exit_code: int, stderr: str) -> Optional[str]:
    """Map command output to standardized error codes."""
    if exit_code == 0:
        return None
    
    s = (stderr or "").lower()
    
    # Windows CMD errors
    if "not recognized as an internal or external command" in s or "'" in s and "is not recognized" in s:
        return "COMMAND_NOT_FOUND"
    if "access is denied" in s or "permission denied" in s:
        return "PERMISSION_DENIED"
    if "cannot find the file" in s or "the system cannot find" in s:
        return "FILE_NOT_FOUND"
    if "already exists" in s or "file exists" in s or "cannot create a file when that file already exists" in s:
        return "FILE_EXISTS"
    
    # Python errors
    if "modulenotfounderror" in s or "no module named" in s or "importerror" in s:
        return "MISSING_DEPENDENCY"
    if "syntaxerror" in s or "indentationerror" in s:
        return "SYNTAX_ERROR"
    if "filenotfounderror" in s or "file not found" in s:
        return "FILE_NOT_FOUND"
    
    # PowerShell errors
    if "cannot find path" in s:
        return "FILE_NOT_FOUND"
    if "access denied" in s:
        return "PERMISSION_DENIED"
    
    # Generic patterns
    if "not found" in s:
        return "FILE_NOT_FOUND"
    if "denied" in s or "forbidden" in s:
        return "PERMISSION_DENIED"
    
    return "UNKNOWN"

# -------------------------
# Logging Setup
# -------------------------
import logging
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

# Connect OpenAI Bridge for Swarm Extensions
import openai_bridge
app.include_router(openai_bridge.router)

@app.get("/v1/test/large_payload", include_in_schema=False)
def test_large_payload(size_kb: int = 150):
    """Debug endpoint to verify SmartPayloadMiddleware."""
    data = "A" * (size_kb * 1024)
    return {
        "status": "OK",
        "job_id": "test_job",
        "summary": "This is a very large response dummy data.",
        "data": data
    }


# -------------------------
# SWARM HUB API
# -------------------------
class SwarmAssignment(BaseModel):
    tab_id: Union[int, str]
    instruction: str
    submit_enabled: bool = True
    depends_on: Optional[List[Union[int, str]]] = None
    template: Optional[str] = None
    inject_policy: str = "append"
    context_max_chars: int = 12000

class SwarmDispatchRequest(BaseModel):
    mission_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    step_id: str = Field(default="step_1")
    auto_provision: bool = False
    assignments: List[SwarmAssignment]
    
    # NEW params for Flow Control
    mode: str = Field(default="overwrite", description="dispatch mode: 'overwrite', 'strict', or 'queue'")
    reject_if_busy: bool = Field(default=True, description="If mode='strict' & busy, reject request")
    max_queue: int = Field(default=50, description="Max pending missions in queue") # tab_id -> prompt
    
class SwarmHarvestRequest(BaseModel):
    tab_id: int
    content: str
    mission_id: Optional[str] = None # Guard for stale/overwritten missions
    task_id: Optional[str] = None
    
class SwarmRegisterRequest(BaseModel):
    tab_id: int
    role: str
    provision_id: Optional[str] = None
    connection_id: Optional[int] = None
    external_webhook: Optional[str] = None
    webhook_secret: Optional[str] = None
    webhook_header: Optional[str] = "X-BackendOSSwarm-Signature"

class SwarmUnregisterRequest(BaseModel):
    tab_id: int

class SwarmExternalEnqueueRequest(BaseModel):
    tab_id: int
    text: str
    client_job_id: Optional[str] = None
    callback_url: Optional[str] = None
    webhook_secret: Optional[str] = None

class SwarmExternalHarvestRequest(BaseModel):
    tab_id: int
    content: str
    job_id: str

# -------------------------
# SSE Provisioning System (Client <-> Extension)
# -------------------------
provisioning_queues: Dict[int, asyncio.Queue] = {}
pending_provisions: Dict[str, asyncio.Future] = {}
pending_registrations: Dict[str, asyncio.Future] = {} # Keyed by provision_id

class ProvisionRequest(BaseModel):
    role: str
    provider: Optional[str] = None
    enable_stream_sync: bool = False
    stream_external_alias: Optional[str] = None
    external_webhook: Optional[str] = None
    webhook_secret: Optional[str] = None

class ProvisionCallbackRequest(BaseModel):
    provision_id: str
    tab_id: int

@app.get("/v1/swarm/ping")
async def swarm_ping():
    return {"status": "ok"}

@app.get("/v1/swarm/sse/events")
async def sse_events(request: Request):
    """Extension connects to this endpoint to receive provision commands."""
    token = request.query_params.get("token")
    if not token or token != LOCAL_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid token")

    connection_id = id(request)
    provisioning_queues[connection_id] = asyncio.Queue()

    async def event_generator():
        # Initial greeting with connection_id for isolation
        yield {
            "event": "INIT",
            "data": json.dumps({"connection_id": connection_id})
        }
        
        try:
            while True:
                if await request.is_disconnected():
                    break
                message = await provisioning_queues[connection_id].get()
                yield {
                    "event": "PROVISION",
                    "data": json.dumps(message)
                }
        except asyncio.CancelledError:
            pass
        finally:
            if connection_id in provisioning_queues:
                del provisioning_queues[connection_id]

    return EventSourceResponse(event_generator())

async def _internal_provision_tab(role: str, enable_stream_sync: bool = False, stream_external_alias: Optional[str] = None, external_webhook: Optional[str] = None, webhook_secret: Optional[str] = None, provider: Optional[str] = None):
    if not provisioning_queues:
        raise HTTPException(status_code=503, detail="No active extension connected to SSE.")

    provision_id = str(uuid.uuid4())
    loop = asyncio.get_running_loop()
    
    # Absolute uniqueness: Key by provision_id, not role
    reg_future = loop.create_future()
    pending_registrations[provision_id] = reg_future

    message = {
        "provision_id": provision_id,
        "role": role,
        "provider": provider,
        "enable_stream_sync": enable_stream_sync,
        "stream_external_alias": stream_external_alias,
        "external_webhook": external_webhook,
        "webhook_secret": webhook_secret
    }

    for q in list(provisioning_queues.values()):
        await q.put(message)

    try:
        # Wait until the worker actually registers itself with the specific provision_id
        tab_id = await asyncio.wait_for(reg_future, timeout=30.0)
        return tab_id
    except asyncio.TimeoutError:
        if provision_id in pending_registrations:
            del pending_registrations[provision_id]
        raise HTTPException(status_code=504, detail=f"Extension did not REGISTER tab for role '{role}' (ID: {provision_id}) in time.")

@app.post("/v1/swarm/tabs/provision")
async def provision_tab(req: ProvisionRequest, authorization: str = Header(None)):
    auth_dep(authorization)
    tab_id = await _internal_provision_tab(
        req.role, 
        enable_stream_sync=req.enable_stream_sync, 
        stream_external_alias=req.stream_external_alias,
        external_webhook=req.external_webhook, 
        webhook_secret=req.webhook_secret,
        provider=req.provider
    )
    return {"status": "ok", "tab_id": tab_id}

@app.post("/v1/swarm/tabs/provision_callback")
async def provision_callback(req: ProvisionCallbackRequest, authorization: str = Header(None)):
    auth_dep(authorization)
    
    provision_id = req.provision_id
    if provision_id in pending_provisions:
        future = pending_provisions.pop(provision_id)
        if not future.done():
            future.set_result(req.tab_id)
        return {"status": "ok"}
    else:
        raise HTTPException(status_code=404, detail="Provision ID not found or expired.")


@app.post("/v1/swarm/dispatch")
async def swarm_dispatch(req: SwarmDispatchRequest, authorization: str = Header(None)):
    """Hub uses this to assign tasks to workers"""
    auth_dep(authorization)
    
    resolved_ids = {}
    tasks_provisioning = 0
    
    # PHASE 1: Identity Bootstrap (if auto_provision is enabled)
    if req.auto_provision:
        roles_to_provision = []
        
        # Determine the connection_id of the requester (Hub) to isolate workers
        # Fallback to None if not identifiable, which forces new provision for safety
        requester_cid = None
        hub_id = swarm_engine.swarm_engine.hub_tab_id
        if hub_id in swarm_engine.swarm_engine.tabs:
            requester_cid = swarm_engine.swarm_engine.tabs[hub_id].connection_id

        for a in req.assignments:
            if isinstance(a.tab_id, str):
                role = a.tab_id
                # SCOPED REUSE: Only reuse if role is known AND belongs to the same connection (user session)
                found_tid = None
                for tid, tab in swarm_engine.swarm_engine.tabs.items():
                    if tab.role == role and tab.connection_id == requester_cid and requester_cid is not None:
                        found_tid = tid
                        break
                
                if found_tid:
                    resolved_ids[role] = found_tid
                else:
                    # Mark for provisioning if not already in the list to avoid duplicate requests
                    if role not in roles_to_provision:
                        roles_to_provision.append(role)
        
        if roles_to_provision:
            tasks_provisioning = len(roles_to_provision)
            # Parallel provisioning
            provision_tasks = [
                _internal_provision_tab(role) for role in roles_to_provision
            ]
            results = await asyncio.gather(*provision_tasks, return_exceptions=True)
            
            for role, res in zip(roles_to_provision, results):
                if isinstance(res, Exception):
                    # If one fails, we might still want to try others or abort?
                    # For now, let's raise the first exception we hit
                    raise res
                resolved_ids[role] = res

    # PHASE 2: DAG Normalization & Dispatch
    assignments_dict = {}
    for a in req.assignments:
        # Use resolved ID if it was a bootstrap role
        tid = resolved_ids.get(a.tab_id, a.tab_id)
        
        # Guard: Ensure we have an integer ID now
        try:
            tid_int = int(tid)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail=f"Unresolved role alias: {tid}. Ensure auto_provision=true or use integer tab_id.")

        # BLUEPRINT RESOLUTION: Resolve depends_on
        raw_deps = a.depends_on or []
        resolved_deps = []
        for dep in raw_deps:
            if isinstance(dep, str):
                # Map Role -> ID
                if dep in resolved_ids:
                    resolved_deps.append(int(resolved_ids[dep]))
                else:
                    # If index-based like "0", "1" (common GPT hallucination)
                    try:
                        idx = int(dep)
                        if 0 <= idx < len(req.assignments):
                            target_role = req.assignments[idx].tab_id
                            if target_role in resolved_ids:
                                resolved_deps.append(int(resolved_ids[target_role]))
                            else:
                                resolved_deps.append(idx) # Fallback to literal if digit
                    except:
                        raise HTTPException(status_code=400, detail=f"Cannot resolve dependency role: {dep}")
            else:
                resolved_deps.append(int(dep))

        # BLUEPRINT RESOLUTION: Resolve template Role Aliases
        processed_template = a.template
        if processed_template:
            for role, tid in resolved_ids.items():
                processed_template = processed_template.replace(f"TAB_{role}", f"TAB_{tid}")
                processed_template = processed_template.replace(f"RESULT_{role}", f"RESULT_{tid}")
                # Support XML/Tags style even for roles
                processed_template = processed_template.replace(f"<TAB_{role}/>", f"<TAB_{tid}/>")
                processed_template = processed_template.replace(f"<TAB_{role}>", f"<TAB_{tid}>")

        assignments_dict[tid_int] = {
            "instruction": a.instruction,
            "submit_enabled": bool(a.submit_enabled),
            "depends_on": resolved_deps,
            "template": processed_template,
            "inject_policy": a.inject_policy,
            "context_max_chars": int(a.context_max_chars)
        }
    
    result = swarm_engine.swarm_engine.dispatch_mission(
        req.mission_id, 
        req.step_id, 
        assignments_dict,
        mode=req.mode,
        reject_if_busy=req.reject_if_busy,
        max_queue=req.max_queue
    )
    
    # Inject extra metadata into response
    if req.auto_provision:
        result["resolved_ids"] = resolved_ids
        result["tasks_provisioning"] = tasks_provisioning
        
    return result

@app.post("/v1/swarm/register")
async def swarm_register(req: SwarmRegisterRequest, authorization: str = Header(None)):
    """Extension uses this to register a tab role"""
    auth_dep(authorization)
    success = swarm_engine.swarm_engine.register_tab(
        tab_id=req.tab_id, 
        role=req.role, 
        connection_id=req.connection_id,
        external_webhook=req.external_webhook, 
        webhook_secret=req.webhook_secret,
        webhook_header=req.webhook_header
    )
    
    # Resolve any pending bootstrap futures using provision_id correlation
    pid = req.provision_id
    if success and pid and pid in pending_registrations:
        future = pending_registrations.pop(pid)
        if not future.done():
            future.set_result(req.tab_id)

    return {
        "status": "ok" if success else "error",
        "tab_id": req.tab_id,
        "role": req.role
    }


@app.post("/v1/swarm/harvest")
async def swarm_harvest(req: SwarmHarvestRequest, authorization: str = Header(None)):
    """Extension uses this to submit worker results"""
    auth_dep(authorization)
    success = swarm_engine.swarm_engine.submit_result(
        req.tab_id, req.content, req.mission_id, req.task_id
    )
    if success and req.task_id:
        # --- [DOUBLE-TAP FIX] ---
        # Mß╗Ñc ─æ├¡ch: Giß║úi quyß║┐t lß╗ùi treo 60 gi├óy (Fatal Idle Timeout) khi stream=False.
        # Vß║Ñn ─æß╗ü: Browser Extension ─æ├┤i khi bß╗Å qua luß╗ông Stream ─æß╗â nhß║úy thß║│ng v├áo Harvest 
        #         khi AI phß║ún hß╗ôi qu├í nhanh, khiß║┐n OpenAI Bridge ─æß╗⌐ng ─æß╗úi t├¡n hiß╗çu [DONE] v├┤ tß║¡n.
        # Giß║úi ph├íp: ├ëp hß╗ç thß╗æng tß╗▒ nhß║»n tin "Done" v├á b├╣ ─æß║»p dß╗» liß╗çu ngay khi l├║a (Harvest) vß╗ü.
        
        # 1. Catch up: ─Éß║úm bß║úo luß╗ông stream c├│ ─æß║ºy ─æß╗º nß╗Öi dung cuß╗æi c├╣ng (ph├▓ng hß╗¥ Extension ch╞░a kß╗ïp stream)
        append_stream_log(req.task_id, {"kind": "text", "text": req.content})
        
        # 2. Signal Completion: Bß║»n t├¡n hiß╗çu kß║┐t th├║c ─æß╗â gß╗í treo cho OpenAI Bridge ngay lß║¡p tß╗⌐c.
        append_stream_log(req.task_id, {"kind": "done", "text": req.content})
    return {"status": "ok" if success else "error"}

@app.get("/v1/swarm/pending_tasks")
async def swarm_pending(tab_id: int, authorization: str = Header(None)):
    """Extension uses this to poll for instructions"""
    auth_dep(authorization)
    task = swarm_engine.swarm_engine.get_pending_tasks(tab_id)
    # Always return a stable JSON shape so heartbeat/clients don't mis-handle None.
    if not task:
        return {"registered": False, "error": "NO_TASK_OBJECT"}
    
    return {
        "registered": task.get("registered", True),
        "prompt": task.get("prompt") if "prompt" in task else task.get("text"),
        "mission_id": task.get("mission_id"),
        "step_id": task.get("step_id"),
        "role": task.get("role"),
        "task_id": task.get("task_id"),
        "submit_enabled": task.get("submit_enabled", True),
        "pressEnter": task.get("pressEnter", True),
        "humanLike": task.get("humanLike", True),
    }

@app.get("/v1/swarm/workers")
async def swarm_workers(authorization: str = Header(None)):
    """Hub uses this to see available roles"""
    auth_dep(authorization)
    workers = swarm_engine.swarm_engine.list_workers()
    return {"status": "ok", "workers": workers}

@app.post("/v1/swarm/unregister")
async def swarm_unregister(req: SwarmUnregisterRequest, authorization: str = Header(None)):
    """Extension uses this to stop being a worker"""
    auth_dep(authorization)
    success = swarm_engine.swarm_engine.unregister_tab(req.tab_id)
    return {"status": "ok" if success else "error"}
@app.post("/v1/swarm/tabs/{tab_id}/recover")
async def swarm_recover_tab(tab_id: int, action: str = "cancel", authorization: str = Header(None)):
    """Dashboard uses this to force recovery of a stuck task on a tab"""
    auth_dep(authorization)
    result = swarm_engine.swarm_engine.recover_tab_task(tab_id, action)
    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result.get("error"))
    
    # --- [CLEAN FIX: UNBLOCK STREAM] ---
    if action == "cancel" and result.get("task_id"):
        # Signal completion to any waiting SSE streams
        append_stream_log(result["task_id"], {"kind": "done", "text": "[CANCELLED]"})
        
    return result

# --- EXTERNAL MODE (WEB ENGINE) ---

@app.get("/v1/swarm/external/result")
async def swarm_external_result(task_id: str, authorization: str = Header(None)):
    """External tools use this to pull results"""
    auth_dep(authorization)
    res = swarm_engine.swarm_engine.external_results.get(task_id)
    if not res:
        raise HTTPException(status_code=404, detail=f"External job result not found for {task_id}")
    return {"status": "ok", "result": res}

@app.get("/v1/swarm/jobs/status")
async def swarm_job_status(job_id: str, authorization: str = Header(None)):
    """Check if a job is actively queued, assigned, or finished. Returns 404 if completely vanished/cancelled."""
    auth_dep(authorization)
    
    # Check if finished
    if job_id in swarm_engine.swarm_engine.external_results:
        return {"status": "finished"}
        
    with swarm_engine.swarm_engine.lock:
        # Check active mission tasks
        if swarm_engine.swarm_engine.active_mission:
            for task in swarm_engine.swarm_engine.active_mission.tasks.values():
                if task.task_id == job_id:
                    return {"status": task.status}
                    
        # Check pending queues (including external)
        for tab_queue in swarm_engine.swarm_engine.pending_injections.values():
            for task in tab_queue:
                if task.get("task_id") == job_id:
                    return {"status": "queued"}
                    
        # Check tracked tasks on workers
        for tab in swarm_engine.swarm_engine.tabs.values():
            if tab.current_task_payload and tab.current_task_payload.get("task_id") == job_id:
                return {"status": "assigned_stuck"}
                
    raise HTTPException(status_code=404, detail="Job not found in any active tracker (Cancelled?)")


@app.post("/v1/swarm/external/enqueue")
async def swarm_external_enqueue(req: SwarmExternalEnqueueRequest, authorization: str = Header(None)):
    """External tools use this to push work directly to a worker tab"""
    auth_dep(authorization)
    
    # ≡ƒÜ¿ FIX: Verify Tab ID actually exists in the active pool 
    # (Prevents requests from hanging if the tab was closed due to 15m TTL or manual closure)
    if req.tab_id not in swarm_engine.swarm_engine.tabs:
        raise HTTPException(
            status_code=404, 
            detail=f"Target Worker Tab ID {req.tab_id} is not registered or has been closed."
        )

    # Generate job_id if not provided
    job_id = req.client_job_id or f"ext_{uuid.uuid4().hex[:8]}"
    
    # Enqueue injection with synthetic mission/task IDs
    swarm_engine.swarm_engine._queue_injection_no_lock(
        tab_id=req.tab_id,
        prompt=req.text,
        mission_id=f"ext:{uuid.uuid4().hex[:6]}",
        step_id="external_step",
        task_id=job_id,
        submit_enabled=True
    )
    
    # Store callback and secret if provided
    if req.callback_url:
        swarm_engine.swarm_engine.external_callbacks[job_id] = req.callback_url
    if req.webhook_secret:
        swarm_engine.swarm_engine.external_webhook_secrets[job_id] = req.webhook_secret
        
    if req.callback_url or req.webhook_secret:
        swarm_engine.swarm_engine.save_state()
        
    return {
        "status": "ok",
        "job_id": job_id,
        "tab_id": req.tab_id
    }

@app.post("/v1/swarm/external/harvest")
async def swarm_external_harvest(req: SwarmExternalHarvestRequest, background_tasks: BackgroundTasks, authorization: str = Header(None)):
    """Extension uses this when worker is in External Mode"""
    auth_dep(authorization)
    
    # Engine returns callback_url if found, else True/False
    res = swarm_engine.swarm_engine.submit_external_result(
        tab_id=req.tab_id,
        result_text=req.content,
        job_id=req.job_id
    )
    
    if isinstance(res, tuple):
        callback_url, secret, header_name = res
        # Trigger webhook in background
        background_tasks.add_task(
            notify_external_webhook,
            callback_url,
            req.job_id,
            req.content,
            req.tab_id,
            secret,
            header_name
        )

    if res:
        # Double-Tap: 1. Catch up any missing text, 2. Signal completion (unblocks bridge loop)
        append_stream_log(req.job_id, {"kind": "text", "text": req.content})
        append_stream_log(req.job_id, {"kind": "done", "text": req.content})

    return {"status": "ok" if res else "error"}

# --- STREAM SYNC (Real-time side-care) ---

@app.post("/v1/swarm/streams/append", dependencies=[Depends(auth_dep)])
async def swarm_stream_append(req: SwarmStreamAppendRequest):
    """Extension uses this to sync partial/delta stream data"""
    entry = req.dict()
    if entry.get("ts") is None:
        entry["ts"] = time.time()
    
    targets = [req.stream_id]
    
    if req.task_id and req.task_id != req.stream_id:
        targets.append(req.task_id)

    safe_alias = None
    if req.stream_alias:
        safe_alias = "".join(c for c in req.stream_alias if c.isalnum() or c in ("-", "_")).strip()
        if safe_alias and safe_alias not in targets:
            targets.append(safe_alias)

    for key in targets:
        if safe_alias and key == safe_alias:
            alias_entry = entry.copy()
            alias_entry["_mirrored_from"] = req.stream_id
            append_stream_log(key, alias_entry)
        else:
            append_stream_log(key, entry)
        
    return {"status": "ok"}

@app.get("/v1/swarm/streams/{stream_id}", dependencies=[Depends(auth_dep)])
async def swarm_stream_read(stream_id: str, offset: int = 0, max_bytes: int = 262144):
    """External tools use this to tail-read stream data (NDJSON)"""
    try:
        p = stream_log_path(stream_id)
        if not p.exists():
            return {
                "stream_id": stream_id,
                "events": [],
                "next_offset": 0,
                "truncated": False,
                "summary": "Stream not found"
            }
            
        file_size = p.stat().st_size
        if offset < 0: offset = 0
        if offset > file_size: offset = file_size
        
        with p.open("rb") as f:
            f.seek(offset)
            data = f.read(max_bytes)
            
        if not data:
            return {
                "stream_id": stream_id,
                "events": [],
                "next_offset": offset,
                "truncated": False,
                "summary": "No new data"
            }
            
        # NDJSON handling: split and drop partial last line
        last_nl = data.rfind(b"\n")
        if last_nl == -1:
            # Check if this is a single small JSON blob without newline
            try:
                ev = json.loads(data.decode("utf-8", errors="replace"))
                return {
                    "stream_id": stream_id,
                    "events": [ev],
                    "next_offset": offset + len(data),
                    "truncated": False,
                    "summary": "Read 1 event"
                }
            except:
                return {
                    "stream_id": stream_id,
                    "events": [],
                    "next_offset": offset,
                    "truncated": True,
                    "summary": "Partial line, increase max_bytes"
                }
        
        chunk = data[:last_nl + 1]
        next_offset = offset + len(chunk)
        
        events = []
        for line in chunk.splitlines():
            if not line.strip(): continue
            try:
                events.append(json.loads(line.decode("utf-8", errors="replace")))
            except:
                continue
                
        return {
            "stream_id": stream_id,
            "events": events,
            "next_offset": next_offset,
            "truncated": (len(chunk) < len(data)),
            "summary": f"Read {len(events)} events"
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/v1/swarm/test_webhook", dependencies=[Depends(auth_dep)])
async def test_webhook(req: SwarmTestWebhookRequest):
    """Trigger a dummy ping to verify webhook reachability"""
    import requests
    import hmac
    import hashlib
    import json
    import time

    payload = {
        "event": "ping",
        "message": "Verify Webhook Connection",
        "ts": time.time()
    }
    
    payload_json = json.dumps(payload)
    headers = {"Content-Type": "application/json"}
    
    if req.secret:
        signature = hmac.new(
            req.secret.encode('utf-8'),
            payload_json.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()
        hname = req.header_name or "X-BackendOSSwarm-Signature"
        headers[hname] = signature
        
    try:
        response = requests.post(req.url, data=payload_json, headers=headers, timeout=10)
        return {
            "success": response.status_code < 300,
            "status_code": response.status_code,
            "response_body": response.text[:200]
        }
    except Exception as e:
        return {
            "success": False,
            "error": str(e)
        }

def notify_external_webhook(url: str, job_id: str, content: str, tab_id: int, secret: Optional[str] = None, header_name: str = "X-BackendOSSwarm-Signature"):
    """Notify external tool of completion via POST webhook (Synchronous helper for BackgroundTasks)"""
    import requests
    import hmac
    import hashlib
    import json
    import time
    
    payload = {
        "job_id": job_id,
        "tab_id": tab_id,
        "content": content,
        "status": "completed",
        "ts": time.time()
    }
    
    payload_json = json.dumps(payload)
    headers = {"Content-Type": "application/json"}
    
    if secret:
        # Calculate HMAC-SHA256 signature
        signature = hmac.new(
            secret.encode('utf-8'),
            payload_json.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()
        hname = header_name or "X-BackendOSSwarm-Signature"
        headers[hname] = signature
    
    try:
        # Use a reasonable timeout
        requests.post(url, data=payload_json, headers=headers, timeout=10)
    except Exception:
        pass

# -------------------------
# UI AUTOMATION (Pin Window)
# -------------------------
class PinWindowRequest(BaseModel):
    chrome_window_id: Optional[int] = None
    bounds: Dict[str, int] # {left, top, width, height}

def pin_chrome_window_topmost(bounds: Dict[str, int]) -> bool:
    """Find a Chrome window by bounds and set it to TOPMOST using pywin32"""
    try:
        if sys.platform != "win32":
            return False
            
        import win32gui
        import win32con

        target = {
            "left": int(bounds.get("left", 0)),
            "top": int(bounds.get("top", 0)),
            "width": int(bounds.get("width", 0)),
            "height": int(bounds.get("height", 0)),
        }

        # Tolerance because Chrome windows have shadow/borders depending on OS theme
        TOL = 20

        found = {"hwnd": None}

        def enum_handler(hwnd, _):
            if found["hwnd"]: return # Already found
            
            if not win32gui.IsWindowVisible(hwnd):
                return

            # Chrome_WidgetWin_1 is the standard class for Chrome windows
            cls = win32gui.GetClassName(hwnd)
            if cls != "Chrome_WidgetWin_1":
                return

            try:
                # GetWindowRect returns (left, top, right, bottom)
                l, t, r, b = win32gui.GetWindowRect(hwnd)
                w, h = r - l, b - t

                # Check if matches target bounds within tolerance
                if (abs(l - target["left"]) <= TOL and
                    abs(t - target["top"]) <= TOL and
                    abs(w - target["width"]) <= TOL and
                    abs(h - target["height"]) <= TOL):
                    
                    # Check if already topmost
                    ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
                    if not (ex_style & win32con.WS_EX_TOPMOST):
                        found["hwnd"] = hwnd
            except Exception:
                pass

        win32gui.EnumWindows(enum_handler, None)

        hwnd = found["hwnd"]
        if not hwnd:
            print(f"[UI] Unpinned Window not found for bounds {target}. Might be already pinned.")
            return False

        # HWND_TOPMOST = -1
        # SWP_NOMOVE = 0x0002
        # SWP_NOSIZE = 0x0001
        # SWP_SHOWWINDOW = 0x0040
        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_TOPMOST,
            0, 0, 0, 0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW
        )
        print(f"[UI] Pinned window {hwnd} to TOPMOST")
        return True
    except Exception as e:
        print(f"[UI] pin_chrome_window_topmost failed: {e}")
        return False

@app.post("/v1/swarm/ui/pin_window")
async def pin_window(body: PinWindowRequest, authorization: str = Header(default="")):
    """Extension calls this to pin a PiP window always-on-top"""
    auth_dep(authorization)
    ok = pin_chrome_window_topmost(bounds=body.bounds)
    return {"status": "ok" if ok else "error"}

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
    
    # Log request - CHß╗ê PRINT, KH├öNG Gß╗îI append_event() ─æß╗â tr├ính blocking
    auth_header = request.headers.get("Authorization", "NOT_PROVIDED")
    auth_preview = auth_header[:50] + "..." if len(auth_header) > 50 else auth_header
    print(f"\n[REQUEST] {request.method} {request.url.path}")
    print(f"   Auth header: '{auth_preview}'")
    print(f"   Client: {request.client.host if request.client else 'unknown'}")
    
    response = await call_next(request)
    
    # Log response - CHß╗ê PRINT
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
        )

@app.post("/v1/fs/list", response_model=FsListResponse, dependencies=[Depends(auth_dep)])
def fs_list(req: FsListRequest, request: Request):
    p = resolve_job_path(req.job_id, req.path)
    validate_path_security(req.job_id, str(p))
    if not p.exists():
        return FsListResponse(
            status="FAILED",
            entries=[],
            returned_count=0,
            truncated=False,
            summary=get_user_friendly_error("FILE_NOT_FOUND", {
                "path": req.path,
                "suggestions": ["Check spelling", "Verify path exists", "Check permissions"]
            }),
            error_code="FILE_NOT_FOUND"
        )

    pattern = req.pattern or "*"
    max_entries = int(req.max_entries or 2000)
    entries: List[str] = []
    truncated = False
    try:
        # Try to access the path first to catch permission errors early
        try:
            # Check if we can access the directory
            if p.is_dir():
                _ = list(p.iterdir())[:1]  # Try to list at least one item
            elif p.is_file():
                _ = p.stat()  # Try to stat the file
        except PermissionError as pe:
            # Catch permission error early and return user-friendly message
            logger.warning(f"Permission denied accessing path {req.path}: {pe}")
            return FsListResponse(
                status="FAILED",
                entries=[],
                returned_count=0,
                truncated=False,
                summary=get_user_friendly_error("PERMISSION_DENIED", {
                    "path": req.path,
                    "suggestions": ["Run as administrator", "Check file permissions", "Verify path is accessible"]
                }),
                error_code="PERMISSION_DENIED"
            )
        
        if req.recursive:
            it = p.rglob(pattern)
        else:
            it = p.glob(pattern)

        all_entries = []
        for x in it:
            if req.directories_only and not x.is_dir():
                continue
            all_entries.append(str(x))
            if len(all_entries) >= 20000: # Hard cap for public ticket file (prevent OOM)
                break

        truncated = len(all_entries) > max_entries
        entries = all_entries[:max_entries]

        summary = f"Found {len(all_entries)} entries matching {pattern}."
        if truncated:
            summary += f" Truncated to first {max_entries} entries in preview; use the download link for the full list (up to 20k)."

        file_urls = None
        if truncated:
            try:
                # Save the full list to an artifact TXT file
                aid = f"fs_list_{uuid.uuid4().hex[:8]}"
                full_list_text = "\n".join(all_entries)
                save_path = artifacts_dir(req.job_id) / f"{aid}.txt"
                save_path.write_text(full_list_text, encoding="utf-8")
                
                ticket = _create_public_ticket(save_path, f"fs_list_{req.job_id[:8]}.txt", "text/plain", ttl_sec=600)
                base_url = str(request.base_url).rstrip("/")
                file_urls = [f"{base_url}/v1/public/files/{ticket}"]
            except Exception as e:
                logger.warning(f"Failed to create public ticket for fs_list download: {e}")

        return FsListResponse(
            status="DONE",
            entries=entries,
            returned_count=len(entries),
            truncated=truncated,
            summary=summary,
            suggested_next="continue",
        )
    except PermissionError as e:
        return FsListResponse(
            status="FAILED",
            entries=[],
            returned_count=0,
            truncated=False,
            summary=get_user_friendly_error("PERMISSION_DENIED", {"path": req.path}),
            error_code="PERMISSION_DENIED"
        )
    except OSError as e:
        return FsListResponse(
            status="FAILED",
            entries=[],
            returned_count=0,
            truncated=False,
            summary=get_user_friendly_error("IO_ERROR", {"error": str(e), "path": req.path}),
                error_code="IO_ERROR",
                suggested_next="retry"  # I/O error might be transient
            )
    except Exception as e:
        logger.error(f"Unexpected error in fs_list: {e}", exc_info=True)
        return FsListResponse(
            status="FAILED",
            entries=[],
            returned_count=0,
            truncated=False,
            summary=get_user_friendly_error("UNKNOWN", {"error": str(e)}),
            error_code="UNKNOWN"
        )

@app.post("/v1/fs/read", response_model=FsReadResponse, dependencies=[Depends(auth_dep)])
def fs_read(req: FsReadRequest, request: Request):
    try:
        load_job_meta(req.job_id)  # Verify job exists first - will raise HTTPException if not found
    except HTTPException:
        raise  # Re-raise HTTPException (will be handled by exception handler to add error_code/suggested_next)
    
    p = resolve_job_path(req.job_id, req.path)
    validate_path_security(req.job_id, str(p))
    if not p.exists():
        raise HTTPException(status_code=404, detail="File not found")

    # Stream read to avoid loading large files into RAM
    try:
        # Cap max_bytes to 100MB to prevent MemoryError attacks
        safe_max_bytes = min(req.max_bytes, 100 * 1024 * 1024)
        
        with p.open("rb") as f:
            data = f.read(safe_max_bytes + 1)  # Read max_bytes + 1 to detect truncation
        truncated = len(data) > safe_max_bytes
        slice_bytes = data[:safe_max_bytes]
    except (MemoryError, OverflowError):
        return FsReadResponse(
            status="FAILED",
            content="",
            truncated=False,
            summary="Requested read size too large (max 100MB)",
            error_code="MEMORY_LIMIT_EXCEEDED",
            suggested_next="ask_user"
        )
    except PermissionError as e:
        logger.warning(f"Permission denied reading file {req.path}: {e}")
        return FsReadResponse(
            status="FAILED",
            content="",
            truncated=False,
            summary=get_user_friendly_error("PERMISSION_DENIED", {"path": req.path}),
            error_code="PERMISSION_DENIED"
        )
    except FileNotFoundError:
        return FsReadResponse(
            status="FAILED",
            content="",
            truncated=False,
            summary=get_user_friendly_error("FILE_NOT_FOUND", {
                "path": req.path,
                "suggestions": ["Check file path", "Verify file exists"]
            }),
            error_code="FILE_NOT_FOUND",
            suggested_next="ask_user"  # File not found, ask user
        )
    except OSError as e:
        logger.error(f"I/O error reading file {req.path}: {e}")
        return FsReadResponse(
            status="FAILED",
            content="",
            truncated=False,
            summary=get_user_friendly_error("IO_ERROR", {"error": str(e), "path": req.path}),
            error_code="IO_ERROR",
            suggested_next="retry"  # IO error, suggest retry
        )
    except Exception as e:
        logger.error(f"Unexpected error in fs_read: {e}", exc_info=True)
        return FsReadResponse(
            status="FAILED",
            content="",
            truncated=False,
            summary=get_user_friendly_error("UNKNOWN", {"error": str(e)}),
            error_code="READ_ERROR",
            suggested_next="retry"  # Read error, suggest retry
        )
    
    # Best-effort decode (handle BOM + common Windows encodings)
    try:
        if slice_bytes.startswith(codecs.BOM_UTF8):
            text = slice_bytes.decode("utf-8-sig", errors="replace")
        elif slice_bytes.startswith(codecs.BOM_UTF16_LE) or slice_bytes.startswith(codecs.BOM_UTF16_BE):
            text = slice_bytes.decode("utf-16", errors="replace")
        else:
            try:
                text = slice_bytes.decode("utf-8")
            except UnicodeDecodeError:
                # Vietnamese Windows default is often Windows-1258
                try:
                    text = slice_bytes.decode("cp1258")
                except Exception:
                    text = slice_bytes.decode("utf-8", errors="replace")
    except Exception:
        text = slice_bytes.decode("utf-8", errors="replace")
    
    # FIX: Normalize newlines for consistency (Windows \r\n -> \n)
    # This ensures write/read consistency: if we write \n, we read \n
    text = text.replace('\r\n', '\n').replace('\r', '\n')

    file_urls = None
    if truncated:
        try:
            # Generate a public ticket for the full file
            # Default TTL 10 mins is fine for a quick read
            # Detect mime type from extension
            ext = p.suffix.lower().lstrip(".")
            import mimetypes
            mime = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
            
            ticket = _create_public_ticket(p, p.name, mime, ttl_sec=600)
            base_url = str(request.base_url).rstrip("/")
            file_urls = [f"{base_url}/v1/public/files/{ticket}"]
        except Exception as e:
            logger.warning(f"Failed to create public ticket for truncated fs_read: {e}")

    return FsReadResponse(
        status="DONE",
        content=text,
        truncated=truncated,
        summary=f"Read {min(len(data), req.max_bytes)} bytes" + (" (truncated)." if truncated else "."),
        suggested_next="continue",
    )

@app.post("/v1/fs/write", response_model=FsWriteResponse, dependencies=[Depends(auth_dep)])
def fs_write(req: FsWriteRequest):
    """Write content to a file in the workspace."""
    try:
        # Step 1: Resolve and Validate Security (Raises HTTPException on fail)
        normalized_path = _normalize_unicode_path(req.path)
        p = resolve_job_path(req.job_id, normalized_path)
        validate_path_security(req.job_id, str(p))
        
        # Step 2: Handle Prerequisites (exists check)
        existed = p.exists()
        if existed and not req.overwrite:
            return FsWriteResponse(
                status="FAILED",
                summary="File exists and overwrite=false.",
                error_code="FILE_EXISTS",
                suggested_next="ask_user"
            )

        # Step 3: Create parent directories
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            logger.warning(f"Failed to create parent directories for {req.path}: {e}")
            return FsWriteResponse(
                status="FAILED",
                summary=f"Failed to create directory structure: {str(e)}",
                error_code="INVALID_PATH"
            )

        # Step 4: Determine Encoding
        encoding = req.encoding
        if encoding.lower() == "auto":
            encoding = infer_encoding_from_path(str(p))

        # Step 5: Perform Write Operation
        try:
            encoded_content = req.content.encode(encoding, errors='replace')
            
            if req.atomic:
                # Atomic write via temp file
                temp_file = p.parent / (p.name + f".{uuid.uuid4().hex[:8]}.tmp")
                try:
                    temp_file.write_bytes(encoded_content)
                    if p.exists():
                        p.unlink() # Windows replace fallback if temp_file.replace fails
                    temp_file.replace(p)
                except Exception as e:
                    if temp_file.exists(): temp_file.unlink()
                    raise e
            else:
                # Standard write
                p.write_bytes(encoded_content)

        except (UnicodeEncodeError, UnicodeDecodeError, LookupError) as e:
            return FsWriteResponse(
                status="FAILED",
                summary=f"Encoding error: {str(e)}",
                error_code="ENCODING_ERROR",
                suggested_next="change_command"
            )
        except PermissionError as e:
            return FsWriteResponse(
                status="FAILED",
                summary=f"Permission denied or file locked: {str(e)}",
                error_code="FILE_LOCKED",
                suggested_next="retry"
            )
        except OSError as e:
            return FsWriteResponse(
                status="FAILED",
                summary=f"IO Error: {str(e)}",
                error_code="IO_ERROR",
                suggested_next="retry"
            )

        # Step 6: Logging and Success
        changed = ChangedInfo(
            files_created=[str(p)] if not existed else [],
            files_modified=[str(p)] if existed else [],
            files_deleted=[]
        )
        
        try:
            append_event(req.job_id, {
                "level": "info", 
                "type": "fs_write", 
                "path": str(p), 
                "bytes": len(encoded_content)
            })
        except:
            pass

        return FsWriteResponse(
            status="DONE",
            summary=f"Wrote {p.name} ({len(req.content)} chars).",
            changed=changed,
            suggested_next="fs_read"
        )

    except HTTPException:
        # Re-raise security/job errors (400, 404)
        raise
    except Exception as e:
        logger.error(f"Unexpected error in fs_write: {e}", exc_info=True)
        return FsWriteResponse(
            status="FAILED",
            summary=f"Unexpected error: {str(e)}",
            error_code="WRITE_ERROR",
            suggested_next="retry"
        )

def apply_unified_diff(file_path: pathlib.Path, unified_diff: str, job_id: Optional[str] = None) -> tuple[bool, str, Optional[str]]:
    """
    Apply unified diff to a file.
    Returns: (success, summary, error_message)
    """
    try:
        # Read current file content
        if not file_path.exists():
            return (False, "File not found", "FILE_NOT_FOUND")
        
        original_content = file_path.read_text(encoding="utf-8", errors="replace")
        lines = original_content.splitlines(keepends=True)
        
        # Parse unified diff
        diff_lines = unified_diff.splitlines()
        new_lines = list(lines)
        current_line = 0
        i = 0
        
        while i < len(diff_lines):
            line = diff_lines[i]
            
            # Skip header lines
            if line.startswith("---") or line.startswith("+++") or line.startswith("diff") or line.startswith("index"):
                i += 1
                continue
            
            # Parse hunk header: @@ -start,count +start,count @@
            if line.startswith("@@"):
                # Extract line numbers
                match = re.search(r"@@\s*-(\d+)(?:,(\d+))?\s*\+(\d+)(?:,(\d+))?\s*@@", line)
                if match:
                    old_start = int(match.group(1)) - 1  # Convert to 0-based
                    old_count = int(match.group(2) or 1)
                    new_start = int(match.group(3)) - 1
                    new_count = int(match.group(4) or 1)
                    
                    # Adjust current_line to match old_start
                    current_line = old_start
                    i += 1
                    
                    # Process hunk lines - collect operations
                    hunk_ops = []  # List of (op, content) where op is '+', '-', or ' '
                    while i < len(diff_lines) and not diff_lines[i].startswith("@@"):
                        hunk_line = diff_lines[i]
                        if hunk_line.startswith(" "):
                            # Context line (unchanged)
                            hunk_ops.append((" ", hunk_line[1:]))
                        elif hunk_line.startswith("+"):
                            # Line to add
                            hunk_ops.append(("+", hunk_line[1:]))
                        elif hunk_line.startswith("-"):
                            # Line to remove
                            hunk_ops.append(("-", hunk_line[1:]))
                        i += 1
                    
                    # Apply hunk operations in order
                    # Process from current_line position
                    offset = 0
                    for op, content in hunk_ops:
                        pos = current_line + offset
                        if op == " ":
                            # Context line - verify it matches (or skip if mismatch for robustness)
                            if pos < len(new_lines):
                                expected = new_lines[pos].rstrip("\n\r")
                                actual = content.rstrip("\n\r")
                                if expected != actual and job_id:
                                    # Context mismatch - log but continue
                                    append_event(job_id, {
                                        "level": "warn",
                                        "type": "patch_context_mismatch",
                                        "path": str(file_path),
                                        "line": pos + 1,
                                        "expected": expected[:50],
                                        "actual": actual[:50]
                                    })
                            offset += 1
                        elif op == "-":
                            # Remove line
                            if pos < len(new_lines):
                                new_lines.pop(pos)
                            offset -= 1
                        elif op == "+":
                            # Add line
                            new_lines.insert(pos, content + "\n")
                            offset += 1
                    
                    # Move to next position after this hunk
                    current_line += offset
                else:
                    i += 1
            else:
                i += 1
        
        # Write patched content
        patched_content = "".join(new_lines)
        file_path.write_text(patched_content, encoding="utf-8")
        
        return (True, f"Applied patch to {file_path.name}", None)
    
    except Exception as e:
        return (False, f"Failed to apply patch: {e}", "UNKNOWN")

@app.post("/v1/fs/apply_patch", response_model=FsPatchResponse, dependencies=[Depends(auth_dep)])
def fs_apply_patch(req: FsPatchRequest):
    """Apply unified diff patch to a file."""
    p = resolve_job_path(req.job_id, req.path)
    validate_path_security(req.job_id, str(p))
    
    # Save patch as artifact first
    patch_ref = save_artifact(req.job_id, "patch", req.unified_diff.encode("utf-8"), "diff", "text/plain")
    append_event(req.job_id, {"level": "info", "type": "patch_received", "path": str(p), "artifact": patch_ref.id})
    
    # Try to apply patch
    if not p.exists():
        return FsPatchResponse(
            status="FAILED",
            summary="File not found. Cannot apply patch.",
            error_code="FILE_NOT_FOUND",
            artifacts=[patch_ref],
            changed=ChangedInfo(),
        )
    
    # Backup original file
    backup_path = p.with_suffix(p.suffix + ".backup")
    backup_artifact = None
    try:
        if p.exists():
            shutil.copy2(p, backup_path)
            backup_artifact = save_artifact(req.job_id, "backup", backup_path.read_bytes(), "backup", "application/octet-stream")
    except Exception as e:
        append_event(req.job_id, {"level": "warn", "type": "backup_failed", "error": str(e)})
    
    # Apply patch
    success, summary, error_code = apply_unified_diff(p, req.unified_diff, req.job_id)
    
    if success:
        existed = True  # File existed (we checked above)
        artifacts_list = [patch_ref]
        if backup_artifact:
            artifacts_list.append(backup_artifact)
        
        changed = ChangedInfo(
            files_modified=[str(p)],
            files_created=[],
            files_deleted=[]
        )
        append_event(req.job_id, {"level": "info", "type": "patch_applied", "path": str(p)})
        
        return FsPatchResponse(
            status="DONE",
            summary=summary,
            artifacts=artifacts_list,
            changed=changed,
            error_code=None,
        )
    else:
        # Restore backup if patch failed
        if backup_path.exists():
            try:
                shutil.copy2(backup_path, p)
                append_event(req.job_id, {"level": "info", "type": "patch_rollback", "path": str(p)})
            except Exception:
                pass
        
        return FsPatchResponse(
            status="FAILED",
            summary=summary,
            error_code=error_code,
            artifacts=[patch_ref],
            changed=ChangedInfo(),
        )

@app.get("/v1/artifacts/{job_id}/{artifact_id}/meta", dependencies=[Depends(auth_dep)])
def artifact_meta(job_id: str, artifact_id: str):
    ad = artifacts_dir(job_id)
    # Find file by prefix
    matches = list(ad.glob(f"{artifact_id}.*"))
    if not matches:
        raise HTTPException(status_code=404, detail="Artifact not found")
    f = matches[0]
    return {"artifact_id": artifact_id, "filename": f.name, "path": str(f), "size": f.stat().st_size}

@app.get("/v1/artifacts/{job_id}/{artifact_id}/download", dependencies=[Depends(auth_dep)])
def artifact_download(job_id: str, artifact_id: str):
    ad = artifacts_dir(job_id)
    matches = list(ad.glob(f"{artifact_id}.*"))
    if not matches:
        raise HTTPException(status_code=404, detail="Artifact not found")
    f = matches[0]
    return FileResponse(path=str(f), filename=f.name)

@app.get("/v1/jobs/{job_id}/artifacts", dependencies=[Depends(auth_dep)])
def list_job_artifacts(job_id: str):
    """List all artifacts for a job"""
    try:
        load_job_meta(job_id)  # Verify job exists
        
        artifacts_path = artifacts_dir(job_id)
        artifacts_list = []
        
        if artifacts_path.exists():
            for f in artifacts_path.glob("*"):
                if f.is_file():
                    stem = f.stem  # e.g. "log_ab12cd34"
                    kind = stem.split("_")[0] if "_" in stem else "unknown"
                    artifacts_list.append({
                        "id": stem,
                        "kind": kind,
                        "filename": f.name,
                        "size": f.stat().st_size,
                        "mtime": f.stat().st_mtime
                    })
        
        # Sort by modified time (newest first)
        artifacts_list.sort(key=lambda x: x.get("mtime", 0), reverse=True)
        
        return {
            "job_id": job_id,
            "status": "OK",
            "artifacts": artifacts_list,
            "count": len(artifacts_list),
            "summary": f"Found {len(artifacts_list)} artifact(s)"
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to list artifacts: {e}")

@app.post("/v1/screenshot/capture", response_model=ScreenshotResponse, dependencies=[Depends(auth_dep)])
def screenshot_capture(req: ScreenshotRequest):
    """Capture screenshot and optionally copy to clipboard."""
    try:
        # Try to import PIL/Pillow for screenshot
        try:
            from PIL import ImageGrab
            import io
        except ImportError:
            return ScreenshotResponse(
                status="FAILED",
                summary="PIL/Pillow not installed. Install with: pip install Pillow",
                error_code="MISSING_DEPENDENCY"
            )
        
        # Capture screenshot
        if req.mode == "desktop":
            img = ImageGrab.grab()
        else:
            # For window/region, default to full screen for MVP
            img = ImageGrab.grab()
        
        # Save to bytes
        img_bytes = io.BytesIO()
        img.save(img_bytes, format="PNG")
        img_bytes.seek(0)
        img_data = img_bytes.getvalue()
        
        # Save as artifact
        artifact_ref = save_artifact(req.job_id, "screenshot", img_data, "png", "image/png")
        
        # Copy to clipboard if requested (Windows)
        clipboard_info = {}
        if req.copy_to_clipboard:
            try:
                # Try pywin32 first (Windows)
                try:
                    import win32clipboard
                    # CF_DIB expects a DIB (BMP without the 14-byte file header), not PNG bytes.
                    bmp_io = io.BytesIO()
                    img.convert("RGB").save(bmp_io, format="BMP")
                    dib_bytes = bmp_io.getvalue()[14:]
                    win32clipboard.OpenClipboard()
                    try:
                        win32clipboard.EmptyClipboard()
                        win32clipboard.SetClipboardData(win32clipboard.CF_DIB, dib_bytes)
                    finally:
                        win32clipboard.CloseClipboard()
                    clipboard_info = {"has_image": True, "method": "CF_DIB"}
                except ImportError:
                    # Fallback: use PIL's clipboard support if available
                    try:
                        img.save("clipboard")  # PIL can save to clipboard on some systems
                        clipboard_info = {"has_image": True, "method": "PIL"}
                    except Exception:
                        clipboard_info = {"has_image": False, "note": "Clipboard not available. Install pywin32 for Windows clipboard support."}
            except Exception as e:
                clipboard_info = {"has_image": False, "error": str(e)}
        
        append_event(req.job_id, {
            "level": "info",
            "type": "screenshot_captured",
            "mode": req.mode,
            "artifact": artifact_ref.id
        })
        
        return ScreenshotResponse(
            status="DONE",
            artifact=artifact_ref,
            clipboard=clipboard_info,
            summary=f"Captured {req.mode} screenshot ({img.width}x{img.height})"
        )
    except Exception as e:
        append_event(req.job_id, {"level": "error", "type": "screenshot_failed", "error": str(e)})
        return ScreenshotResponse(
            status="FAILED",
            summary=f"Screenshot failed: {e}",
            error_code="UNKNOWN"
        )

# Approval cache for secure random tokens (in-memory with TTL)
# This is a module-level dict that will be initialized on first use
_approval_cache = {}

@app.post("/v1/approve", response_model=ApproveResponse, dependencies=[Depends(auth_dep)])
def approve_action(req: ApproveRequest):
    """Approve or reject a pending action that requires approval."""
    try:
        # Initialize approval cache if not exists
        if not hasattr(approve_action, "_approval_cache"):
            approve_action._approval_cache = {}
        
        # Check approval cache first (for new secure random tokens)
        cache_entry = approve_action._approval_cache.get(req.approval_token)
        if cache_entry:
            import time
            if cache_entry.get("expires_at", 0) < time.time():
                # Token expired
                approve_action._approval_cache.pop(req.approval_token, None)
                return ApproveResponse(status="FAILED", message="Approval token has expired.")
            
            # Verify token matches this job
            if cache_entry.get("job_id") != req.job_id:
                return ApproveResponse(status="FAILED", message="Approval token does not match this job.")
            
            # Token is valid, proceed with approval
            if req.approved:
                # Mark as approved in cache (keep until expiry)
                cache_entry["approved"] = True
                cache_entry["approved_at"] = time.time()
                
                append_event(req.job_id, {
                    "level": "info",
                    "type": "approval_granted",
                    "approval_token": req.approval_token,
                    "verb_id": cache_entry.get("verb_id", "unknown"),
                    "device_id": cache_entry.get("device_id", "unknown")
                })
                return ApproveResponse(
                    status="DONE",
                    message="Approval granted. You can now retry the command with the approval_token."
                )
            else:
                # Deny approval, remove from cache
                approve_action._approval_cache.pop(req.approval_token, None)
                append_event(req.job_id, {
                    "level": "warn",
                    "type": "approval_denied",
                    "approval_token": req.approval_token,
                    "verb_id": cache_entry.get("verb_id", "unknown")
                })
                return ApproveResponse(
                    status="DONE",
                    message="Approval denied. Command will not be executed."
                )
        
        # Fallback to legacy file-based approval system (for backward compatibility)
        meta = load_job_meta(req.job_id)
        
        # Prefer file-based pending approvals (exact token match), fallback to bounded events scan
        pending_entry = _peek_pending_approval(req.job_id, req.approval_token)
        command = ""
        digest = None

        if pending_entry:
            command = pending_entry.get("command", "")
            digest = pending_entry.get("digest")
        else:
            events_path_file = events_path(req.job_id)
            if events_path_file.exists():
                with events_path_file.open("r", encoding="utf-8") as f:
                    lines = f.readlines()
                    for line in reversed(lines[-200:]):
                        try:
                            ev = json.loads(line.strip())
                            if ev.get("type") == "approval_required" and ev.get("approval_token") == req.approval_token:
                                command = ev.get("command", "")
                                digest = ev.get("digest")
                                break
                        except Exception:
                            continue
        
        if not command:
            return ApproveResponse(status="FAILED", message="No pending approval found for this token.")

        if not digest:
            digest = _command_digest(command)

        expected_token = f"appr_{req.job_id[:8]}_{digest[:12]}"
        if req.approval_token != expected_token:
            return ApproveResponse(status="FAILED", message="Invalid approval token for this command.")
        
        if req.approved:
            # Save approval to file for verification
            lock = _job_lock(req.job_id, _approval_locks)
            with lock:
                approvals_file = _approvals_file(req.job_id)
                approvals = _read_json(approvals_file, {})
                if not isinstance(approvals, dict):
                    approvals = {}
                approvals[digest] = req.approval_token
                _write_json_atomic(approvals_file, approvals)

            # Remove pending entry (best effort)
            _pop_pending_approval(req.job_id, req.approval_token)
            
            append_event(req.job_id, {
                "level": "info",
                "type": "approval_granted",
                "approval_token": req.approval_token,
                "command": command,
                "digest": digest
            })
            return ApproveResponse(
                status="DONE",
                message="Approval granted. You can now retry the command with the approval_token."
            )
        else:
            _pop_pending_approval(req.job_id, req.approval_token)
            append_event(req.job_id, {
                "level": "warn",
                "type": "approval_denied",
                "approval_token": req.approval_token,
                "command": command,
                "digest": digest
            })
            return ApproveResponse(
                status="DONE",
                message="Approval denied. Command will not be executed."
            )
    except Exception as e:
        return ApproveResponse(
            status="FAILED",
            message=f"Approval processing failed: {e}"
        )

@app.get("/v1/jobs/{job_id}", dependencies=[Depends(auth_dep)])
def get_job_status(job_id: str):
    """Get job status and metadata."""
    try:
        meta = load_job_meta(job_id)
        return {
            "job_id": job_id,
            "status": meta.get("status", "OK"),
            "goal": meta.get("goal", ""),
            "workspace_path": meta.get("workspace_path", ""),
            "created_at": meta.get("created_at"),
            "updated_at": meta.get("updated_at"),
            "suggested_next": "continue"  # After checking status, suggest continuing workflow
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to get job: {e}")

@app.get("/v1/jobs/{job_id}/latest", dependencies=[Depends(auth_dep)])
def get_job_latest(job_id: str):
    """Get latest result/status for a job (for polling by extension)."""
    try:
        meta = load_job_meta(job_id)
        
        # Read last event (tail-read for O(1) performance instead of O(n) readlines)
        events_path_file = events_path(job_id)
        latest_event = None
        if events_path_file.exists():
            try:
                # Tail-read: seek from end, read backwards to find last line
                with events_path_file.open("rb") as f:
                    # Seek to end, then read backwards in chunks
                    f.seek(0, 2)  # Seek to end
                    file_size = f.tell()
                    if file_size == 0:
                        pass  # Empty file
                    else:
                        # Robust tail-read: if event line is longer than chunk, read more chunks
                        chunk_size = min(65536, file_size)
                        max_chunks = 10  # Safety limit: read at most 10 chunks (640KB)
                        chunks_read = 0
                        
                        while chunks_read < max_chunks:
                            read_start = max(0, file_size - chunk_size * (chunks_read + 1))
                            read_size = min(chunk_size, file_size - read_start)
                            f.seek(read_start, 0)
                            chunk = f.read(read_size).decode("utf-8", errors="ignore")
                            
                            # Pick the last *parseable* JSON line (handles trailing newline / partial line)
                            for raw_line in reversed(chunk.splitlines()):
                                line = raw_line.strip()
                                if not line:
                                    continue
                                try:
                                    latest_event = json.loads(line)
                                    break  # Found valid JSON, exit both loops
                                except json.JSONDecodeError:
                                    # Could be a partial/truncated line at the head/tail of chunk
                                    continue
                            
                            if latest_event is not None:
                                break  # Found valid event, exit chunk loop
                            
                            chunks_read += 1
                            if read_start == 0:
                                break  # Reached beginning of file
            except Exception:
                        pass
        
        # Get latest artifacts
        artifacts_path = artifacts_dir(job_id)
        artifacts_list = []
        if artifacts_path.exists():
            for f in artifacts_path.glob("*"):
                if f.is_file():
                    stem = f.stem  # e.g. "log_ab12cd34" (must be preserved for download/meta)
                    kind = stem.split("_")[0] if "_" in stem else "unknown"
                    artifacts_list.append({
                        # IMPORTANT: "id" must match artifact_id used by /download and /meta
                        "id": stem,
                        "kind": kind,
                        "filename": f.name,
                        "size": f.stat().st_size,
                        "mtime": f.stat().st_mtime
                    })
        
        # Sort by modified time so "latest" is actually latest
        if artifacts_list:
            artifacts_list.sort(key=lambda x: x.get("mtime", 0), reverse=True)
        
        return {
            "job_id": job_id,
            "status": meta.get("status", "OK"),
            "goal": meta.get("goal", ""),
            "workspace_path": meta.get("workspace_path", ""),
            "latest_event": latest_event,
            # Return latest 5 artifacts
            "artifacts": artifacts_list[:5],
            "updated_at": meta.get("updated_at", time.time())
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to get job status: {e}")

@app.get("/v1/jobs/{job_id}/events", dependencies=[Depends(auth_dep)])
def get_job_events(job_id: str, offset: int = 0, max_bytes: int = 65536, max_events: int = 200):  # OLD default
    """
    Tail-read events.ndjson from a byte offset (stable for polling).
    Returns only complete JSON lines (NDJSON). If a partial line is cut, it is held for next call.
    """
    try:
        meta = load_job_meta(job_id)
        p = events_path(job_id)
        if not p.exists():
            return {
                "job_id": job_id,
                "status": "OK",
                "events": [],
                "next_offset": 0,
                "truncated": False,
                "summary": "No events yet."
            }

        file_size = p.stat().st_size
        if offset < 0:
            offset = 0
        if offset > file_size:
            offset = file_size

        with p.open("rb") as f:
            f.seek(offset, 0)
            data = f.read(max(1, int(max_bytes)))

        if not data:
            return {
                "job_id": job_id,
                "status": "OK",
                "events": [],
                "next_offset": offset,
                "truncated": False,
                "summary": "No new events."
            }

        # Keep only complete lines
        last_nl = data.rfind(b"\n")
        truncated = False
        if last_nl == -1:
            # Possibly a single very long line; try parse as one JSON object
            try:
                ev = json.loads(data.decode("utf-8", errors="replace").strip())
                return {
                    "job_id": job_id,
                    "status": "OK",
                    "events": [ev],
                    "next_offset": offset + len(data),
                    "truncated": False,
                    "summary": "Read 1 event (single-line chunk)."
                }
            except Exception:
                return {
                    "job_id": job_id,
                    "status": "OK",
                    "events": [],
                    "next_offset": offset,
                    "truncated": True,
                    "summary": "Event line exceeds max_bytes; increase max_bytes."
                }

        chunk = data[: last_nl + 1]
        next_offset = offset + len(chunk)
        if last_nl + 1 < len(data):
            truncated = True

        events: List[Dict[str, Any]] = []
        for raw in chunk.splitlines():
            if not raw:
                continue
            try:
                ev = json.loads(raw.decode("utf-8", errors="replace"))
                events.append(ev)
            except Exception:
                # Skip malformed line (should be rare)
                continue
            if len(events) >= int(max_events):
                truncated = True
                break

        return {
            "job_id": job_id,
            "status": meta.get("status", "OK"),
            "events": events,
            "next_offset": next_offset,
            "truncated": truncated,
            "summary": f"Read {len(events)} event(s)."
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/v1/format_tool_result", dependencies=[Depends(auth_dep)])
def format_tool_result(req: FormatToolResultRequest):
    """Format API response to TOOL_RESULT text block for GPT."""
    resp = req.response
    
    # Extract key fields
    job_id = req.job_id
    status = resp.get("status", "UNKNOWN")
    action = req.action
    exit_code = resp.get("exit_code")
    error_code = resp.get("error_code")
    stderr_summary = resp.get("stderr_summary", resp.get("stderr_raw", ""))[:200]
    stdout_summary = resp.get("stdout_summary", resp.get("stdout_raw", ""))[:200]
    artifacts = ",".join([a.get("id", "") for a in resp.get("artifacts", [])])
    suggested_next = resp.get("suggested_next", "continue")
    
    # Build TOOL_RESULT block
    lines = [
        "[TOOL_RESULT]",
        f"job_id={job_id}",
        f"status={status}",
        f"action={action}",
    ]
    
    if exit_code is not None:
        lines.append(f"exit_code={exit_code}")
    
    if error_code:
        lines.append(f"error_code={error_code}")
    
    if stderr_summary:
        lines.append(f"stderr_summary={stderr_summary}")
    elif stdout_summary:
        lines.append(f"stdout_summary={stdout_summary}")
    
    if artifacts:
        lines.append(f"artifacts={artifacts}")
    
    lines.append(f"suggested_next={suggested_next}")
    lines.append("[/TOOL_RESULT]")
    
    return {"tool_result_text": "\n".join(lines)}

@app.post("/v1/plan/execute", response_model=PlanExecuteResponse, dependencies=[Depends(auth_dep)])
def execute_plan(req: PlanExecuteRequest, request: Request):
    """Execute a plan of multiple steps sequentially."""
    try:
        meta = load_job_meta(req.job_id)
        policy = meta["policy"]
        workspace_path = meta["workspace_path"]
        
        append_event(req.job_id, {
            "level": "info",
            "type": "plan_started",
            "step_count": len(req.plan),
            "fail_fast": req.fail_fast
        })
        
        results = []
        all_artifacts = []
        all_changed = ChangedInfo()
        
        for step in req.plan:
            # Determine cwd for this step
            step_cwd = step.cwd or workspace_path
            if step_cwd:
                step_cwd = str(resolve_job_path(req.job_id, step_cwd))
                validate_path_security(req.job_id, step_cwd)
            
            append_event(req.job_id, {
                "level": "info",
                "type": "plan_step_start",
                "step_id": step.id,
                "step_type": step.type
            })
            
            step_result = None
            
            # Execute step based on type
            if step.type == "run_command":
                if not step.command:
                    step_result = PlanStepResult(
                        id=step.id,
                        status="FAILED",
                        summary="Missing 'command' field for run_command step",
                        error_code="MISSING_FIELD"
                    )
                else:
                    # Check network policy
                    try:
                        check_network_allowed(req.job_id, step.command)
                    except HTTPException as e:
                        step_result = PlanStepResult(
                            id=step.id,
                            status="FAILED",
                            summary=e.detail,
                            error_code="PERMISSION_DENIED",
                            suggested_next="ask_user"
                        )
                        results.append(step_result)
                        if req.fail_fast:
                            return PlanExecuteResponse(
                                status="FAILED",
                                job_id=req.job_id,
                                summary=f"Plan execution stopped at step '{step.id}': {e.detail}",
                                failed_step_id=step.id,
                                steps=results,
                                artifacts=all_artifacts,
                                changed=all_changed
                            )
                        continue
                    
                    # Delegate gating/retries/logging to run_command (supports approval_token)
                    # Fix: Ensure max_retries is never negative (default to 1 attempt if max_attempts missing)
                    max_attempts = (step.retry or {}).get("max_attempts", 1)
                    max_retries = max(0, int(max_attempts) - 1)
                    cmd_req = RunCommandRequest(
                        job_id=req.job_id,
                        shell=step.shell or "powershell",
                            cwd=step_cwd,
                            command=step.command,
                            timeout_sec=step.timeout_sec,
                            capture=req.capture,
                        approval_token=step.approval_token,
                        max_retries=max_retries,
                            retry_backoff_ms=500
                        )
                    cmd_result = run_command(cmd_req, request)
                    
                    step_result = PlanStepResult(
                            id=step.id,
                            status=cmd_result.status,
                            exit_code=cmd_result.exit_code,
                            summary=cmd_result.summary,
                            error_code=cmd_result.error_code,
                            artifacts=cmd_result.artifacts,
                            suggested_next=cmd_result.suggested_next,
                            stdout_raw=cmd_result.stdout_raw,
                            stderr_raw=cmd_result.stderr_raw,
                        )
                    all_artifacts.extend(cmd_result.artifacts)
                    all_changed.files_created.extend(cmd_result.changed.files_created)
                    all_changed.files_modified.extend(cmd_result.changed.files_modified)
                    all_changed.files_deleted.extend(cmd_result.changed.files_deleted)
            
            elif step.type == "fs_write":
                if not step.path:
                    step_result = PlanStepResult(
                        id=step.id,
                        status="FAILED",
                        summary="Missing required field 'path' for fs_write step. Please provide the file path (e.g., 'folder_1/system.log').",
                        error_code="MISSING_FIELD",
                        suggested_next="change_command"
                    )
                elif step.content is None:
                    step_result = PlanStepResult(
                        id=step.id,
                        status="FAILED",
                        summary="Missing required field 'content' for fs_write step. Please provide the file content to write.",
                        error_code="MISSING_FIELD",
                        suggested_next="change_command"
                    )
                else:
                    try:
                        write_req = FsWriteRequest(
                            job_id=req.job_id,
                            path=step.path,
                            content=step.content,
                            encoding=step.encoding,
                            overwrite=step.overwrite
                        )
                        write_result = fs_write(write_req)
                        
                        step_result = PlanStepResult(
                            id=step.id,
                            status=write_result.status,
                            summary=write_result.summary,
                            error_code=write_result.error_code,
                            artifacts=write_result.artifacts,
                            suggested_next="continue" if write_result.status == "DONE" else "change_command"
                        )
                        all_artifacts.extend(write_result.artifacts)
                        all_changed.files_created.extend(write_result.changed.files_created)
                        all_changed.files_modified.extend(write_result.changed.files_modified)
                        all_changed.files_deleted.extend(write_result.changed.files_deleted)
                    except HTTPException as e:
                        step_result = PlanStepResult(
                            id=step.id,
                            status="FAILED",
                            summary=str(e.detail),
                            error_code="PERMISSION_DENIED" if e.status_code == 400 else "INVALID_INPUT"
                        )
            
            elif step.type == "fs_read":
                if not step.path:
                    step_result = PlanStepResult(
                        id=step.id,
                        status="FAILED",
                        summary="Missing 'path' field for fs_read step",
                        error_code="MISSING_FIELD"
                    )
                else:
                    try:
                        read_req = FsReadRequest(
                            job_id=req.job_id,
                            path=step.path,
                            max_bytes=step.max_bytes
                        )
                        read_result = fs_read(read_req, request)
                        
                        step_result = PlanStepResult(
                            id=step.id,
                            status=read_result.status,
                            summary=read_result.summary,
                            error_code=read_result.error_code,
                            artifacts=read_result.artifacts,
                            content=read_result.content,
                            truncated=read_result.truncated,
                        )
                        all_artifacts.extend(read_result.artifacts)
                    except HTTPException as e:
                        step_result = PlanStepResult(
                            id=step.id,
                            status="FAILED",
                            summary=str(e.detail),
                            error_code="FILE_NOT_FOUND" if e.status_code == 404 else "PERMISSION_DENIED"
                        )
            
            elif step.type == "fs_list":
                if not step.path:
                    step_result = PlanStepResult(
                        id=step.id,
                        status="FAILED",
                        summary="Missing 'path' field for fs_list step",
                        error_code="MISSING_FIELD"
                    )
                else:
                    try:
                        list_req = FsListRequest(
                            job_id=req.job_id,
                            path=step.path,
                            pattern=step.pattern,
                            recursive=step.recursive,
                            directories_only=step.directories_only
                        )
                        list_result = fs_list(list_req, request)
                        
                        step_result = PlanStepResult(
                            id=step.id,
                            status=list_result.status,
                            summary=list_result.summary,
                            error_code=list_result.error_code,
                            artifacts=list_result.artifacts,
                            entries=list_result.entries,
                            truncated=list_result.truncated,
                        )
                        all_artifacts.extend(list_result.artifacts)
                    except HTTPException as e:
                        step_result = PlanStepResult(
                            id=step.id,
                            status="FAILED",
                            summary=str(e.detail),
                            error_code="PERMISSION_DENIED" if e.status_code == 400 else "INVALID_INPUT"
                        )
            
            else:
                step_result = PlanStepResult(
                    id=step.id,
                    status="FAILED",
                    summary=f"Unknown step type: {step.type}",
                    error_code="UNKNOWN_TYPE"
                )
            
            results.append(step_result)
            
            append_event(req.job_id, {
                "level": "info" if step_result.status == "DONE" else "warn",
                "type": "plan_step_end",
                "step_id": step.id,
                "status": step_result.status
            })
            
            # Fail fast: stop if step failed and fail_fast is True
            if req.fail_fast and step_result.status not in ["DONE", "OK"]:
                append_event(req.job_id, {
                    "level": "warn",
                    "type": "plan_failed_fast",
                    "failed_step_id": step.id
                })
                if step_result.status == "NEED_APPROVAL":
                    return PlanExecuteResponse(
                        status="NEED_APPROVAL",
                        job_id=req.job_id,
                        summary=f"Plan paused at step '{step.id}' awaiting approval: {step_result.summary}",
                        failed_step_id=step.id,
                        steps=results,
                        artifacts=all_artifacts,
                        changed=all_changed
                    )
                # Fix: Return RETRYABLE_ERROR if step status is RETRYABLE_ERROR (don't convert to FAILED)
                if step_result.status == "RETRYABLE_ERROR":
                    return PlanExecuteResponse(
                        status="RETRYABLE_ERROR",
                        job_id=req.job_id,
                        summary=f"Plan execution stopped at step '{step.id}' due to timeout/retryable error: {step_result.summary}",
                        failed_step_id=step.id,
                        steps=results,
                        artifacts=all_artifacts,
                        changed=all_changed
                    )
                return PlanExecuteResponse(
                    status="FAILED",
                    job_id=req.job_id,
                    summary=f"Plan execution stopped at step '{step.id}': {step_result.summary}",
                    failed_step_id=step.id,
                    steps=results,
                    artifacts=all_artifacts,
                    changed=all_changed
                )
        
        # All steps completed
        # Fix: Count both "DONE" and "OK" as successful (consistent with fail_fast check)
        success_count = sum(1 for r in results if r.status in ["DONE", "OK"])
        
        # Fix: Coi RETRYABLE_ERROR l├á failed (timeout kh├┤ng n├¬n ─æ╞░ß╗úc coi l├á success)
        has_failed = any(r.status in ["FAILED", "RETRYABLE_ERROR"] for r in results)
        has_retryable_error = any(r.status == "RETRYABLE_ERROR" for r in results)
        has_need_approval = any(r.status == "NEED_APPROVAL" for r in results)
        
        if has_failed:
            # Fix: Trß║ú RETRYABLE_ERROR nß║┐u c├│ step timeout (─æß╗â caller biß║┐t phß║úi retry)
            if has_retryable_error and not any(r.status == "FAILED" for r in results):
                final_status = "RETRYABLE_ERROR"
                summary = f"Plan completed with retryable errors (timeout). {success_count}/{len(results)} steps successful."
            else:
                final_status = "FAILED"
                summary = f"Completed {len(results)} steps ({success_count} successful)."
            failed_step_id = None
        elif has_need_approval:
            final_status = "NEED_APPROVAL"
            pending = [r.id for r in results if r.status == "NEED_APPROVAL"]
            first_pending = pending[0] if pending else None
            summary = f"Plan paused awaiting approval for step(s): {', '.join(pending)}. Completed {success_count}/{len(results)}."
            failed_step_id = first_pending
        else:
            final_status = "DONE"
            summary = f"Plan completed successfully. {success_count}/{len(results)} steps successful."
            failed_step_id = None
        
        # Fix: Append plan_completed event with final_status to prevent regress from RETRYABLE_ERROR to DONE
        event_level = "info"
        if final_status == "FAILED":
            event_level = "error"
        elif final_status == "RETRYABLE_ERROR":
            event_level = "warn"
        elif final_status == "NEED_APPROVAL":
            event_level = "warn"
        
        append_event(req.job_id, {
            "level": event_level,
            "type": "plan_completed",
            "total_steps": len(results),
            "successful_steps": success_count,
            "final_status": final_status  # Fix: Include final_status in event
        })
        
        return PlanExecuteResponse(
            status=final_status,
            job_id=req.job_id,
            summary=summary,
            failed_step_id=failed_step_id,
            steps=results,
            artifacts=all_artifacts,
            changed=all_changed
        )
    except HTTPException:
        raise
    except Exception as e:
        append_event(req.job_id, {"level": "error", "type": "plan_error", "error": str(e)})
        raise HTTPException(status_code=500, detail=f"Plan execution failed: {str(e)}")

@app.delete("/v1/jobs/{job_id}", dependencies=[Depends(auth_dep)])
def delete_job(job_id: str):
    """Delete a job and all its artifacts/logs."""
    try:
        jd = job_dir(job_id)
        if not jd.exists():
            raise HTTPException(status_code=404, detail="Job not found")
        
        # Delete entire job directory
        shutil.rmtree(jd)
        
        # Clean up per-job locks if exist
        with _lock_lock:
            _event_locks.pop(job_id, None)
            _approval_locks.pop(job_id, None)
        
        # Clean up terminal sessions for this job
        with _term_lock:
            sessions_to_remove = [sid for sid, sess in _term_sessions.items() if sess.get("job_id") == job_id]
            for sid in sessions_to_remove:
                _cleanup_term_session(sid)
        
        return {"status": "DONE", "message": f"Job {job_id} and all artifacts deleted"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to delete job: {str(e)}")

# -------------------------
# Interactive Terminal Session Endpoints
# -------------------------
@app.post("/v1/term/start", response_model=TermStartResponse, dependencies=[Depends(auth_dep)])
def term_start(req: TermStartRequest):
    """Start an interactive terminal session."""
    try:
        # Load meta to check policy
        meta = load_job_meta(req.job_id)
        workspace_path = pathlib.Path(meta.get("workspace_path", "."))

        # Hardening: Block Windows reserved names in command or cwd
        if sys.platform == "win32":
            validate_windows_reserved(req.command)
            if req.cwd:
                validate_windows_reserved(req.cwd)
        
        policy = meta.get("policy", {})
        
        # Resolve relative cwd against workspace
        resolved_cwd = resolve_job_cwd(req.job_id, req.cwd)
        
        # Check workspace jail
        validate_path_security(req.job_id, resolved_cwd)
        
        # Check network policy
        check_network_allowed(req.job_id, req.command)
        
        # Check admin requirement
        # When requires_admin=true, we will elevate the terminal (open admin terminal window)
        # instead of rejecting. The elevation will be handled in the shell command construction below.
        
        # Generate session ID
        session_id = f"term_{uuid.uuid4().hex[:12]}"
        
        # Store metadata for auto-renewal (in case session times out)
        with _term_lock:
            _term_session_metadata[session_id] = {
                "job_id": req.job_id,
                "shell": req.shell,
                "cwd": req.cwd,
                "command": req.command,
                "timeout_sec": req.timeout_sec,
                "force_pty": req.force_pty,
                "requires_admin": req.requires_admin,
                "show_console": req.show_console
            }
        
        # Prepare command with admin elevation if needed
        if req.shell == "cmd":
            # For cmd.exe, handle Unicode
            if any(ord(c) > 127 for c in req.command):
                command = f"chcp 65001>nul & {req.command}"
            else:
                command = req.command
            
            if req.requires_admin and sys.platform == "win32":
                # Windows: Use Start-Process with Verb="RunAs" to open new admin cmd window
                # This will show UAC prompt and open a new admin cmd window
                if req.show_console:
                    # Show console window: use -WindowStyle Normal
                    ps_elevate_cmd = f'Start-Process cmd.exe -ArgumentList "/c {command}" -Verb RunAs -WindowStyle Normal'
                else:
                    # Hide elevated console reliably: use -WindowStyle Hidden (NoNewWindow is unreliable with RunAs)
                    ps_elevate_cmd = f'Start-Process cmd.exe -ArgumentList "/c {command}" -Verb RunAs -WindowStyle Hidden'
                shell_cmd = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
            else:
                # Use /k to keep the session alive for interactive terminals (term/start)
                # /c would close the window/session immediately after command finishes
                shell_cmd = ["cmd.exe", "/k", command]
        else:  # powershell
            # Force UTF-8 console encoding for more stable interactive output
            ps_prefix = "$OutputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::UTF8; [Console]::InputEncoding=[Text.UTF8Encoding]::UTF8; "
            full_command = ps_prefix + req.command
            
            if req.requires_admin and sys.platform == "win32":
                # Windows: Use Start-Process with Verb="RunAs" to open new admin PowerShell window
                # This will show UAC prompt and open a new admin PowerShell window
                if req.show_console:
                    # Show console window: use -WindowStyle Normal
                    ps_elevate_cmd = f'Start-Process powershell.exe -ArgumentList "-NoProfile -Command \\"{full_command}\\"" -Verb RunAs -WindowStyle Normal'
                else:
                    # Hide elevated console reliably: use -WindowStyle Hidden (NoNewWindow is unreliable with RunAs)
                    ps_elevate_cmd = f'Start-Process powershell.exe -ArgumentList "-NoProfile -Command \\"{full_command}\\"" -Verb RunAs -WindowStyle Hidden'
                shell_cmd = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
            elif req.requires_admin and (sys.platform.startswith("linux") or sys.platform == "darwin"):
                # Linux/macOS: Use sudo to elevate
                if req.shell == "powershell":
                    shell_cmd = ["sudo", "powershell", "-NoProfile", "-Command", full_command]
                else:
                    shell_cmd = ["sudo", req.shell, "-c", full_command]
            else:
                # Add -NoExit to keep the session alive for interactive terminals
                shell_cmd = ["powershell.exe", "-NoExit", "-NoProfile", "-Command", full_command]
        
        # Prefer PTY if available; fallback to PIPE.
        kind, pty_proc = _spawn_winpty_if_available(shell_cmd, resolved_cwd)
        if req.force_pty and kind != "pty":
            return TermStartResponse(
                status="FAILED",
                session_id="",
                summary="force_pty=true but PTY is not available (install pywinpty or enable ConPTY/winpty).",
                suggested_next="ask_user"  # User needs to fix PTY setup
            )
        
        if kind == "pty" and pty_proc is not None:
            session = {
                "job_id": req.job_id,
                "kind": "pty",
                "process": pty_proc,
                "lock": threading.Lock(),
                "data_event": threading.Event(),
                "stdout_buf": bytearray(),
                "stderr_buf": bytearray(),
                "stdout_base": 0,
                "stderr_base": 0,
                "created_at": _now(),
                "start_time": _now(),  # Store start time for timeout enforcement
                "timeout_sec": req.timeout_sec,  # Store timeout for enforcement
                "last_activity": _now(),
            }
            # Reader thread for PTY output (merged)
            def _pty_drain():
                while True:
                    try:
                        chunk = pty_proc.read(TERM_READ_CHUNK_BYTES)
                        if not chunk:
                            break
                        if isinstance(chunk, str):
                            chunk = chunk.encode("utf-8", errors="replace")
                        with session["lock"]:
                            session["stdout_buf"].extend(chunk)
                            session["stdout_base"] = _trim_buffer(session["stdout_buf"], session["stdout_base"])
                            session["data_event"].set()
                    except Exception:
                        break
                session["data_event"].set()
            t = threading.Thread(target=_pty_drain, daemon=True)
            t.start()
            session["threads"] = [t]
        else:
            # PIPE mode: use resolved_cwd to ensure workspace jail is enforced
            # (req.cwd may be relative or unvalidated path)
            popen_kwargs = {
                "args": shell_cmd,
                "cwd": str(resolved_cwd),
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": False
            }
            # On Windows, if show_console=True and not using admin elevation, create new console window
            if req.show_console and sys.platform == "win32" and not req.requires_admin:
                popen_kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE
            process = subprocess.Popen(**popen_kwargs)
            session = {
                "job_id": req.job_id,
                "kind": "pipe",
                "process": process,
                "stdout_stream": process.stdout,
                "stderr_stream": process.stderr,
                "stdin_stream": process.stdin,
                "lock": threading.Lock(),
                "data_event": threading.Event(),
                "stdout_buf": bytearray(),
                "stderr_buf": bytearray(),
                "stdout_base": 0,
                "stderr_base": 0,
                "created_at": _now(),
                "start_time": _now(),  # Store start time for timeout enforcement
                "timeout_sec": req.timeout_sec,  # Store timeout for enforcement
                "last_activity": _now(),
            }
            _start_pipe_drainers(session)
        
        # Store session
        with _term_lock:
            _term_sessions[session_id] = session
        
        append_event(req.job_id, {
            "level": "info",
            "type": "term_start",
            "session_id": session_id,
            "cwd": resolved_cwd,
            "command": req.command,
            "shell": req.shell
        })
        
        return TermStartResponse(
            status="OK",
            session_id=session_id,
            summary=f"Terminal session started: {session_id}",
            suggested_next="term_send"  # After starting, suggest sending input
        )
    except HTTPException:
        raise
    except Exception as e:
        return TermStartResponse(
            status="FAILED",
            session_id="",
            summary=f"Failed to start terminal session: {e}",
            suggested_next="retry"  # Suggest retry on failure
        )

@app.post("/v1/term/send", response_model=TermSendResponse, dependencies=[Depends(auth_dep)])
def term_send(req: TermSendRequest):
    """Send input to terminal session with optional server-side expect."""
    try:
        session = _get_term_session(req.session_id)
        if session["job_id"] != req.job_id:
            raise HTTPException(status_code=403, detail="Session does not belong to this job")
        
        session["last_activity"] = _now()
        
        # Server-side expect: wait for pattern before sending
        if req.expect_regex:
            import re
            pattern = re.compile(req.expect_regex, re.IGNORECASE | re.MULTILINE)
            timeout_sec = req.expect_timeout_ms / 1000.0
            start_time = time.time()
            matched = False
            
            while time.time() - start_time < timeout_sec:
                # Read current output (Tail Scan for performance)
                TAIL_BYTES = 32768  # 32KB tail scan to avoid heavy regex on full buffers
                with session["lock"]:
                    sb = session.get("stdout_buf", bytearray())
                    eb = session.get("stderr_buf", bytearray())
                    combined_tail = bytes(sb[-TAIL_BYTES:]) + bytes(eb[-TAIL_BYTES:])
                
                text_tail = combined_tail.decode("utf-8", errors="replace")
                if pattern.search(text_tail):
                    matched = True
                    break
                
                # Wait for data or timeout (Event-driven instead of busy-loop)
                session["data_event"].clear()
                session["data_event"].wait(timeout=0.1)
            
            if not matched:
                return TermSendResponse(
                    status="FAILED",
                    summary=f"Expect pattern '{req.expect_regex}' not found within {req.expect_timeout_ms}ms",
                    suggested_next="retry"  # Suggest retry on timeout
                )
            
            # Normalized input resolution (User Patch applied)
            input_data = req.input_data
            if input_data is None:
                 input_data = req.auto_reply or ""
        else:
            # If no expect_regex, use input_data or default to empty
            input_data = req.input_data or ""
        
        if not input_data:
            return TermSendResponse(
                status="FAILED", 
                summary="No input_data or auto_reply provided",
                suggested_next="ask_user"  # User needs to provide input
            )
        
        if req.append_newline:
            input_data += "\n"
        
        if session.get("kind") == "pty":
            p = session["process"]
            p.write(input_data)
        else:
            p = session["process"]
            if p.poll() is not None:
                return TermSendResponse(
                    status="FAILED", 
                    summary="Process has already terminated",
                    suggested_next="term_stop"  # Process is done, suggest stopping
                )
            stdin = session.get("stdin_stream")
            if stdin is None:
                return TermSendResponse(
                    status="FAILED", 
                    summary="Process stdin not available",
                    suggested_next="term_read"  # Can't send, but can read
                )
            stdin.write(input_data.encode("utf-8", errors="replace"))
            stdin.flush()
        
        # FIX: Refresh activity on send to prevent GC while interacted with
        session["last_activity"] = _now()
        
        append_event(req.job_id, {
            "level": "info",
            "type": "term_send",
            "session_id": req.session_id,
            "bytes": len(input_data)
        })
        
        return TermSendResponse(status="OK", summary=f"Sent {len(input_data)} bytes to session")
    except HTTPException:
        raise
    except Exception as e:
        return TermSendResponse(
            status="FAILED",
            summary=f"Failed to send input: {e}",
            suggested_next="retry"  # Suggest retry on failure
        )

@app.post("/v1/term/read", response_model=TermReadResponse, dependencies=[Depends(auth_dep)])
def term_read(req: TermReadRequest):
    """Read output from terminal session."""
    try:
        session = _get_term_session(req.session_id)
        if session["job_id"] != req.job_id:
            raise HTTPException(status_code=403, detail="Session does not belong to this job")
        
        session["last_activity"] = _now()
        
        # Back-compat: if only 'offset' provided, treat it as stdout_offset.
        stdout_off = req.stdout_offset if req.stdout_offset is not None else req.offset
        stderr_off = req.stderr_offset if req.stderr_offset is not None else 0
        
        wait_ms = int(req.wait_ms or 0)
        if wait_ms > 0:
            session["data_event"].wait(timeout=wait_ms / 1000.0)
        session["data_event"].clear()
        
        with session["lock"]:
            sb = session["stdout_buf"]
            eb = session["stderr_buf"]
            sbase = session["stdout_base"]
            ebase = session["stderr_base"]
            
            # Clamp offsets if client fell behind trimmed buffer
            if stdout_off < sbase:
                stdout_off = sbase
            if stderr_off < ebase:
                stderr_off = ebase
            
            s_rel = max(0, stdout_off - sbase)
            e_rel = max(0, stderr_off - ebase)
            
            s_chunk = bytes(sb[s_rel:s_rel + req.max_bytes])
            e_chunk = bytes(eb[e_rel:e_rel + req.max_bytes])
            
            new_stdout_off = stdout_off + len(s_chunk)
            new_stderr_off = stderr_off + len(e_chunk)
        
        def _decode(b: bytes) -> str:
            # Best-effort decode for interactive output
            try:
                if b.startswith(codecs.BOM_UTF8):
                    return b.decode("utf-8-sig", errors="replace")
                return b.decode("utf-8", errors="replace")
            except Exception:
                return b.decode("utf-8", errors="replace")
        
        output = _decode(s_chunk)
        stderr = _decode(e_chunk)
        
        is_complete = False
        exit_code = None
        if session.get("kind") == "pty":
            p = session["process"]
            try:
                is_complete = not p.isalive()
                if is_complete:
                    exit_code = getattr(p, "exitstatus", None)
            except Exception:
                pass
        else:
            p = session["process"]
            code = p.poll()
            is_complete = code is not None
            exit_code = code
        
        # Determine suggested_next based on is_complete
        if is_complete:
            suggested_next = "continue"  # Process finished, can continue
        else:
            suggested_next = "term_send"  # Process still running, suggest sending more input
        
        # Strip ANSI/VT escape sequences for cleaner output
        ansi_escape = re.compile(r'\x1b\[[0-9;]*m|\x1b\[[0-9;]*[A-Za-z]|\x1b\]0;[^\x07]*\x07')
        output_clean = ansi_escape.sub('', output)
        stderr_clean = ansi_escape.sub('', stderr)
        
        append_event(req.job_id, {
            "level": "info",
            "type": "term_read",
            "session_id": req.session_id,
            "bytes": len(s_chunk) + len(e_chunk)
        })
        
        return TermReadResponse(
            status="OK" if not is_complete else "DONE",
            output=output_clean,  # Use cleaned output (strip ANSI)
            stderr=stderr_clean,  # Use cleaned stderr (strip ANSI)
            offset=new_stdout_off,              # legacy field
            stdout_offset=new_stdout_off,
            stderr_offset=new_stderr_off,
            stdout_base_offset=session.get("stdout_base", 0),
            stderr_base_offset=session.get("stderr_base", 0),
            is_complete=is_complete,
            exit_code=exit_code,
            summary="Read terminal output",
            suggested_next=suggested_next
        )
    except HTTPException:
        raise
    except Exception as e:
        return TermReadResponse(
            status="FAILED",
            output="",
            stderr="",
            offset=0,
            stdout_offset=0,
            stderr_offset=0,
            stdout_base_offset=0,
            stderr_base_offset=0,
            is_complete=False,
            exit_code=None,
            summary=f"Failed to read output: {e}",
            suggested_next="retry"  # Suggest retry on failure
        )

@app.post("/v1/term/stop", response_model=TermStopResponse, dependencies=[Depends(auth_dep)])
def term_stop(req: TermStopRequest):
    """Stop terminal session."""
    try:
        session = _get_term_session(req.session_id)
        if session["job_id"] != req.job_id:
            raise HTTPException(status_code=403, detail="Session does not belong to this job")
        
        if session.get("kind") == "pty":
            p = session["process"]
            try:
                if req.force and hasattr(p, "close"):
                    p.close()
                elif hasattr(p, "close"):
                    p.close()
            except Exception as e:
                logger.warning(f"Failed to close PTY session {req.session_id}: {e}")
        else:
            p = session["process"]
            try:
                if req.force:
                    p.kill()
                else:
                    p.terminate()
                    try:
                        p.wait(timeout=2)
                    except Exception as e:
                        logger.warning(f"Process wait timeout for session {req.session_id}, killing: {e}")
                        p.kill()
            except Exception as e:
                logger.warning(f"Failed to stop process for session {req.session_id}: {e}")
        
        with _term_lock:
            _term_sessions.pop(req.session_id, None)
            # Clean up metadata to prevent memory leak
            _term_session_metadata.pop(req.session_id, None)
        
        append_event(req.job_id, {
            "level": "info",
            "type": "term_stop",
            "session_id": req.session_id
        })
        
        return TermStopResponse(status="OK", summary="Terminal session stopped")
    except HTTPException:
        raise
    except Exception as e:
        return TermStopResponse(
            status="FAILED",
            summary=f"Failed to stop session: {e}"
        )

# -------------------------
# OS Perception / UI Automation Endpoints
# -------------------------
@app.post("/v1/ui/snapshot", response_model=UISnapshotResponse, dependencies=[Depends(auth_dep)])
def ui_snapshot(req: UISnapshotRequest):
    """Capture screenshot and extract UI information (OCR + UI tree)."""
    try:
        try:
            from PIL import ImageGrab
            import io
        except ImportError:
            return UISnapshotResponse(
                status="FAILED",
                summary="PIL/Pillow not installed",
                ocr_text=None,
                ocr_blocks=[],
                ui_elements=[],
                active_window=None,
                origin=[0,0],
                artifact=None
            )
        
        # Decide capture bbox + origin mapping
        origin_x, origin_y = 0, 0
        bbox = None
        active_window = _get_active_window_info()
        if req.mode == "desktop":
            bbox = None
        elif req.mode == "window":
            if active_window and active_window.get("rect"):
                rx, ry, rw, rh = active_window["rect"]
                origin_x, origin_y = int(rx), int(ry)
                bbox = (origin_x, origin_y, origin_x + int(rw), origin_y + int(rh))
            else:
                bbox = None
        else:  # region
            if req.x is None or req.y is None or req.width is None or req.height is None:
                return UISnapshotResponse(
                    status="FAILED",
                    summary="Region mode requires x,y,width,height",
                    ocr_text=None,
                    ocr_blocks=[],
                    ui_elements=[],
                    active_window=active_window,
                    origin=[0,0],
                    artifact=None
                )
            origin_x, origin_y = int(req.x), int(req.y)
            bbox = (origin_x, origin_y, origin_x + int(req.width), origin_y + int(req.height))
        
        # ImageGrab.grab() on Windows doesn't support bbox directly, so we grab full screen and crop
        img = ImageGrab.grab()
        if bbox:
            # Crop to bbox: (x1, y1, x2, y2)
            img = img.crop(bbox)
        img_bytes = io.BytesIO()
        img.save(img_bytes, format="PNG")
        img_data = img_bytes.getvalue()
        artifact_ref = save_artifact(req.job_id, "screenshot", img_data, "png", "image/png")
        
        # OCR if enabled
        ocr_text = None
        ocr_blocks: List[Dict[str, Any]] = []
        if req.ocr_enabled:
            lang = req.ocr_lang or "eng+vie"
            max_blocks = int(req.max_ocr_blocks or 500)
            ocr_blocks = _ocr_image_blocks(img_data, lang=lang, max_blocks=max_blocks)
            ocr_text = _ocr_blocks_to_text(ocr_blocks)
        
        # UI tree if enabled (Windows)
        ui_elements = []
        if req.ui_tree_enabled:
            ui_elements = _get_ui_tree_windows()
        
        # Active window info already captured
        # origin maps OCR rects to screen coords: screen = origin + rect.xy
        
        append_event(req.job_id, {
            "level": "info",
            "type": "ui_snapshot",
            "mode": req.mode,
            "artifact_id": artifact_ref.id
        })
        
        # Convert ocr_blocks dicts to OCRBlock models
        ocr_block_models = [OCRBlock(**b) for b in ocr_blocks]
        
        return UISnapshotResponse(
            status="OK",
            artifact=artifact_ref,
            ocr_text=ocr_text,
            ocr_blocks=ocr_block_models,
            ui_elements=ui_elements,
            active_window=active_window,
            origin=[origin_x, origin_y],
            summary=f"Captured {req.mode} snapshot ({img.width}x{img.height})"
        )
    except Exception as e:
        return UISnapshotResponse(
            status="FAILED",
            summary=f"Screenshot failed: {e}",
            ocr_text=None,
            ocr_blocks=[],
            ui_elements=[],
            active_window=None,
            origin=[0,0],
            artifact=None
        )

@app.post("/v1/ui/find_text", response_model=UIFindTextResponse, dependencies=[Depends(auth_dep)])
def ui_find_text(req: UIFindTextRequest):
    """Find text in the latest screenshot or a specified artifact."""
    try:
        # Load image bytes (from artifact or take a new snapshot)
        img_bytes = None
        origin = [0, 0]
        if req.artifact_id:
            # Use artifact directly
            artifact_path = artifacts_dir(req.job_id) / f"{req.artifact_id}.png"
            if not artifact_path.exists():
                raise HTTPException(status_code=404, detail="Artifact not found")
            with artifact_path.open("rb") as f:
                img_bytes = f.read()
        else:
            snap = ui_snapshot(UISnapshotRequest(
                job_id=req.job_id,
                mode="desktop",
                ocr_enabled=True,
                ui_tree_enabled=False
            ))
            if snap.status != "OK" or not snap.artifact:
                return UIFindTextResponse(status="FAILED", matches=[], summary="Snapshot failed")
            artifact_path = artifacts_dir(req.job_id) / f"{snap.artifact.id}.png"
            with artifact_path.open("rb") as f:
                img_bytes = f.read()
            origin = snap.origin or [0,0]
        
        blocks = _ocr_image_blocks(img_bytes, lang=req.ocr_lang, max_blocks=1000)
        q = req.text.strip()
        matches: List[Dict[str, Any]] = []
        
        # Case-sensitive or case-insensitive search
        if req.case_sensitive:
            # Case-sensitive: exact match
            for b in blocks:
                t = str(b.get("text",""))
                if q in t:
                    m = dict(b)
                    matches.append(m)
        else:
            # Case-insensitive: lowercase comparison
            q_low = q.lower()
            for b in blocks:
                t = str(b.get("text",""))
                if q_low in t.lower():
                    m = dict(b)
                    matches.append(m)
        
        # Sort best confidence first
        matches.sort(key=lambda x: x.get("conf",-1), reverse=True)
        
        # Convert to OCRBlock models
        match_models = [OCRBlock(**m) for m in matches[:50]]
        
        return UIFindTextResponse(
            status="OK" if matches else "FAILED",
            matches=match_models,
            origin=origin,
            summary=f"Found {len(matches)} matches" if matches else "No matches"
        )
    except HTTPException:
        raise
    except Exception as e:
        return UIFindTextResponse(status="FAILED", matches=[], summary=f"Find text failed: {e}")

@app.post("/v1/ui/click", response_model=UIClickResponse, dependencies=[Depends(auth_dep)])
def ui_click(req: UIClickRequest):
    """Click at coordinates or control."""
    try:
        # Focus window if specified
        if req.window_title:
            _focus_window_by_title(req.window_title)
            time.sleep(0.2)  # Small delay for window to come to front
        
        if req.control_id:
            # Click by control ID using pywinauto
            try:
                import pywinauto
                from pywinauto import Application
                
                # Get window
                if req.window_title:
                    app = Application().connect(title=req.window_title)
                    window = app.window(title=req.window_title)
                else:
                    app = Application().connect(active=True)
                    window = app.active()
                
                # Find control by ID (automation_id or control_id)
                control = None
                try:
                    # Try automation_id first (Windows UIA AutomationId)
                    control = window.child_window(automation_id=req.control_id)
                    # Wait a bit for control to be found
                    control.wait('exists', timeout=1)
                except:
                    try:
                        # Fallback: try by name/text
                        control = window.child_window(name=req.control_id)
                        control.wait('exists', timeout=1)
                    except:
                        try:
                            # Last resort: try by control_id (legacy)
                            control = window.child_window(control_id=req.control_id)
                            control.wait('exists', timeout=1)
                        except:
                            pass
                
                if not control:
                    return UIClickResponse(
                        status="FAILED",
                        summary=f"Control ID '{req.control_id}' not found in window. Try using automation_id or name from UI tree."
                    )
                
                # Click the control
                control.click_input()
                
                logger.info(f"Clicked control ID {req.control_id} in window {req.window_title or 'active'}")
                return UIClickResponse(
                    status="DONE",
                    summary=f"Clicked control ID {req.control_id}"
                )
            except ImportError:
                logger.error("pywinauto not available for control ID clicking")
                return UIClickResponse(
                    status="FAILED",
                    summary="Click by control_id requires pywinauto. Install with: pip install pywinauto"
                )
            except Exception as e:
                logger.error(f"Failed to click by control ID {req.control_id}: {e}", exc_info=True)
                return UIClickResponse(
                    status="FAILED",
                    summary=f"Click by control_id failed: {str(e)}. Ensure pywinauto is installed and control ID is valid."
                )
        
        # Fallback to coordinates click
        if req.x is None or req.y is None:
            return UIClickResponse(
                status="FAILED",
                summary="x and y coordinates required"
            )
        
        # Validate coordinates (must be non-negative)
        if req.x < 0 or req.y < 0:
            return UIClickResponse(
                status="FAILED",
                summary=f"Invalid coordinates: x={req.x}, y={req.y}. Coordinates must be non-negative."
            )
        
        success = _click_at(req.x, req.y, req.button)
        
        append_event(req.job_id, {
            "level": "info",
            "type": "ui_click",
            "x": req.x,
            "y": req.y,
            "button": req.button
        })
        
        return UIClickResponse(
            status="DONE" if success else "FAILED",
            summary=f"Clicked at ({req.x}, {req.y}) with {req.button} button"
        )
    except Exception as e:
        return UIClickResponse(
            status="FAILED",
            summary=f"Click failed: {e}"
        )

@app.post("/v1/ui/type", response_model=UITypeResponse, dependencies=[Depends(auth_dep)])
def ui_type(req: UITypeRequest):
    """Type text into active window."""
    try:
        # Focus window if specified
        if req.window_title:
            _focus_window_by_title(req.window_title)
            time.sleep(0.2)  # Small delay for window to come to front
        
        success = _type_text(req.text, req.delay_ms)
        
        append_event(req.job_id, {
            "level": "info",
            "type": "ui_type",
            "text_length": len(req.text)
        })
        
        return UITypeResponse(
            status="DONE" if success else "FAILED",
            summary=f"Typed {len(req.text)} characters"
        )
    except Exception as e:
        return UITypeResponse(
            status="FAILED",
            summary=f"Type failed: {e}"
        )

@app.post("/v1/ui/key", response_model=UIKeyResponse, dependencies=[Depends(auth_dep)])
def ui_key(req: UIKeyRequest):
    """Send key (Enter, Esc, Tab, etc.)."""
    try:
        success = _send_key(req.key)
        
        append_event(req.job_id, {
            "level": "info",
            "type": "ui_key",
            "key": req.key
        })
        
        return UIKeyResponse(
            status="DONE" if success else "FAILED",
            summary=f"Sent key: {req.key}"
        )
    except Exception as e:
        return UIKeyResponse(
            status="FAILED",
            summary=f"Send key failed: {e}"
        )

@app.post("/v1/ui/wait_text", response_model=UIWaitTextResponse, dependencies=[Depends(auth_dep)])
def ui_wait_text(req: UIWaitTextRequest):
    """Wait for text to appear in UI (analog of term_send expect_regex for UI)."""
    try:
        import re
        try:
            pattern = re.compile(req.expect_text, re.IGNORECASE | re.MULTILINE)
        except re.error as e:
            return UIWaitTextResponse(
                status="FAILED",
                matched=False,
                clicked=False,
                summary=f"Invalid regex pattern '{req.expect_text}': {e}"
            )
        
        # Focus window if specified
        if req.window_title:
            _focus_window_by_title(req.window_title)
            time.sleep(0.2)  # Small delay for window to come to front
        
        timeout_sec = req.timeout_ms / 1000.0
        poll_interval_sec = req.poll_interval_ms / 1000.0
        start_time = time.time()
        
        while time.time() - start_time < timeout_sec:
            try:
                # Take snapshot
                snapshot_req = UISnapshotRequest(
                    job_id=req.job_id,
                    mode=req.mode,
                    x=req.x,
                    y=req.y,
                    width=req.width,
                    height=req.height,
                    ocr_enabled=True,
                    ocr_lang=req.ocr_lang,
                    max_ocr_blocks=req.max_ocr_blocks,
                    ui_tree_enabled=False
                )
                snapshot_resp = ui_snapshot(snapshot_req)
                
                if snapshot_resp.status != "OK":
                    return UIWaitTextResponse(
                        status="FAILED",
                        matched=False,
                        clicked=False,
                        matched_text=None,
                        summary=f"Failed to take snapshot: {snapshot_resp.summary}"
                    )
                
                # Check if pattern matches
                ocr_text = snapshot_resp.ocr_text or ""
                match = pattern.search(ocr_text)
                if match:
                    artifact_id = snapshot_resp.artifact.id if snapshot_resp.artifact else None
                    matched_text = match.group(0) if match else None
                    return UIWaitTextResponse(
                        status="OK",
                        matched=True,
                        clicked=False,
                        ocr_text=ocr_text,
                        ocr_blocks=snapshot_resp.ocr_blocks or [],
                        snapshot_artifact_id=artifact_id,
                        matched_text=matched_text,
                        summary=f"Text pattern '{req.expect_text}' found in UI"
                    )
                
                # Wait before next poll
                time.sleep(poll_interval_sec)
            except Exception as e:
                # If snapshot fails, continue to next iteration or timeout
                time.sleep(poll_interval_sec)
                continue
        
        # Timeout
        return UIWaitTextResponse(
            status="FAILED",
            matched=False,
            clicked=False,
            matched_text=None,
            summary=f"Text pattern '{req.expect_text}' not found within {req.timeout_ms}ms"
        )
    except Exception as e:
        return UIWaitTextResponse(
            status="FAILED",
            matched=False,
            clicked=False,
            matched_text=None,
            summary=f"Error in ui_wait_text: {str(e)}"
        )

@app.post("/v1/ui/click_text", response_model=UIClickTextResponse, dependencies=[Depends(auth_dep)])
def ui_click_text(req: UIClickTextRequest):
    """Snapshot + OCR + click the best text match."""
    try:
        snap = ui_snapshot(UISnapshotRequest(
            job_id=req.job_id,
            mode=req.mode or "desktop",
            x=req.x, y=req.y, width=req.width, height=req.height,
            ocr_enabled=True,
            ui_tree_enabled=False,
            ocr_lang=req.ocr_lang or "eng+vie",
            max_ocr_blocks=req.max_ocr_blocks or 800
        ))
        if snap.status != "OK":
            return UIClickTextResponse(
                status="FAILED",
                summary=snap.summary,
                clicked=False,
                x=None,
                y=None,
                matched_text=None,
                rect=None
            )
        
        q = req.text.strip()
        best = None
        
        # Case-sensitive or case-insensitive search
        if req.case_sensitive:
            # Case-sensitive: exact match
            for b in (snap.ocr_blocks or []):
                t = str(b.text or "")
                if q in t:
                    best = b
                    break
        else:
            # Case-insensitive: lowercase comparison
            q_low = q.lower()
            for b in (snap.ocr_blocks or []):
                t = str(b.text or "")
                if q_low in t.lower():
                    best = b
                    break
        if not best:
            return UIClickTextResponse(
                status="FAILED",
                summary="No text match to click",
                clicked=False,
                x=None,
                y=None,
                matched_text=None,
                rect=None
            )
        
        # Guard: check if rect is valid
        if not best.rect or len(best.rect) != 4:
            return UIClickTextResponse(
                status="FAILED",
                summary="OCR block has invalid rect (must be [x, y, width, height])",
                clicked=False,
                x=None,
                y=None,
                matched_text=best.text if best else None,
                rect=best.rect if best else None
            )
        
        ox, oy = (snap.origin or [0,0])
        rx, ry, rw, rh = best.rect
        cx = int(ox + rx + rw/2)
        cy = int(oy + ry + rh/2)
        ok = _click_at(cx, cy, button=req.button or "left")
        
        append_event(req.job_id, {
            "level": "info",
            "type": "ui_click_text",
            "text": req.text,
            "clicked": ok,
            "x": cx,
            "y": cy
        })
        
        return UIClickTextResponse(
            status="OK" if ok else "FAILED",
            summary="Clicked" if ok else "Click failed",
            clicked=ok,
            x=cx,
            y=cy,
            matched_text=best.text,
            rect=best.rect
        )
    except Exception as e:
        return UIClickTextResponse(
            status="FAILED",
            summary=f"Click text failed: {e}",
            clicked=False,
            x=None,
            y=None,
            matched_text=None,
            rect=None
        )

class SystemCapabilitiesResponse(BaseModel):
    status: Status
    os: Dict[str, Any]  # OS info: name, version, arch
    tools: Dict[str, bool]  # Available tools: python, node, git, imagemagick, etc.
    admin: bool  # Running with admin privileges
    summary: str

@app.get("/v1/system/capabilities", response_model=SystemCapabilitiesResponse, dependencies=[Depends(auth_dep)])
def system_capabilities():
    """Get system capabilities (OS, tools, admin status)."""
    import platform
    import shutil
    
    # OS info
    os_info = {
        "name": platform.system(),
        "version": platform.version(),
        "release": platform.release(),
        "arch": platform.machine(),
        "processor": platform.processor()
    }
    
    # Check available tools
    tools = {}
    tool_commands = {
        "python": ["python", "--version"],
        "node": ["node", "--version"],
        "npm": ["npm", "--version"],
        "git": ["git", "--version"],
        "imagemagick": ["magick", "-version"],
        "ffmpeg": ["ffmpeg", "-version"],
        "winget": ["winget", "--version"],
        "choco": ["choco", "--version"],
        "powershell": ["powershell", "-Command", "$PSVersionTable.PSVersion"],
    }
    
    for tool_name, cmd in tool_commands.items():
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                timeout=2,
                text=True
            )
            tools[tool_name] = result.returncode == 0
        except (FileNotFoundError, subprocess.TimeoutExpired, Exception):
            tools[tool_name] = False
    
    # Check admin privileges (Windows)
    is_admin = False
    boot_mode = None
    safe_mode_supported = False
    
    if platform.system() == "Windows":
        try:
            import ctypes
            is_admin = ctypes.windll.shell32.IsUserAnAdmin() != 0
            
            # Detect boot mode
            try:
                from safe_mode_support import get_boot_mode, is_service_whitelisted
                boot_mode = get_boot_mode()
                # Check if safe mode registration is supported (service can be whitelisted)
                safe_mode_supported = True
            except Exception:
                pass
        except Exception:
            pass
    else:
        # Linux/Mac: check if uid == 0
        is_admin = os.geteuid() == 0
    
    summary = f"OS: {os_info['name']} {os_info['release']}, Admin: {is_admin}, Tools: {sum(1 for v in tools.values() if v)}/{len(tools)}"
    if boot_mode:
        summary += f", Boot Mode: {boot_mode}"
    
    return SystemCapabilitiesResponse(
        status="OK",
        os=os_info,
        tools=tools,
        admin=is_admin,
        boot_mode=boot_mode,
        safe_mode_supported=safe_mode_supported,
        summary=summary
    )

@app.get("/v1/ui/active_window", response_model=UIActiveWindowResponse, dependencies=[Depends(auth_dep)])
def ui_active_window(job_id: str):
    """Get active window information."""
    try:
        load_job_meta(job_id)  # Verify job exists
        
        window_info = _get_active_window_info()
        
        if window_info:
            return UIActiveWindowResponse(
                status="DONE",
                title=window_info.get("title"),
                exe=window_info.get("exe"),
                pid=window_info.get("pid"),
                rect=window_info.get("rect"),
                summary="Active window information retrieved"
            )
        else:
            return UIActiveWindowResponse(
                status="FAILED",
                summary="Failed to get active window info (Windows API not available)"
            )
    except HTTPException:
        raise
    except Exception as e:
        return UIActiveWindowResponse(
            status="FAILED",
            summary=f"Failed to get active window: {e}"
        )

@app.get("/auth/local_token")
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
# Device Endpoints (Connector Framework)
# -------------------------
try:
    from device_models import (
        DeviceScanResponse, DeviceInfoResponse, DeviceConnectRequest, DeviceConnectResponse,
        DeviceDisconnectRequest, DeviceDisconnectResponse, DeviceDiagnoseRequest, DeviceDiagnoseResponse,
        DeviceFixRequest, DeviceFixResponse
    )
except ImportError:
    # Fallback if device_models not available
    class DeviceScanResponse(BaseModel):
        status: Status
        devices: List[Dict[str, Any]] = Field(default_factory=list)
        summary: str
        count: int = Field(default=0, description="Number of devices found")
        suggested_next: SuggestedNext = Field(default="continue", description="Next step suggestion: 'call_capabilities' if devices found, 'ask_user' if none")
        error_code: Optional[ErrorCode] = None
        artifacts: List[ArtifactRef] = Field(default_factory=list)
        changed: ChangedInfo = Field(default_factory=ChangedInfo)
    
    class DeviceInfoResponse(BaseModel):
        status: Status
        device: Optional[Dict[str, Any]] = None
        summary: str
    class DeviceConnectRequest(BaseModel):
        job_id: str
        device_id: str
    class DeviceConnectResponse(BaseModel):
        status: Status
        connected: bool = False
        summary: str
    class DeviceDisconnectRequest(BaseModel):
        job_id: str
        device_id: str
    class DeviceDisconnectResponse(BaseModel):
        status: Status
        summary: str
    class DeviceDiagnoseRequest(BaseModel):
        job_id: str
        device_id: Optional[str] = None  # Optional to match openapi.yaml (device_id in path)
    class DeviceDiagnoseResponse(BaseModel):
        status: Status
        report: Dict[str, Any] = Field(default_factory=dict)
        issues: List[str] = Field(default_factory=list)
        artifacts: List[Dict[str, Any]] = Field(default_factory=list)
        summary: str
    class DeviceFixRequest(BaseModel):
        job_id: str
        device_id: Optional[str] = None  # Optional to match openapi.yaml (device_id in path)
        playbook_id: Optional[str] = None
        parameters: Dict[str, Any] = Field(default_factory=dict)
        args: Optional[Dict[str, Any]] = None  # Alias for parameters (openapi.yaml uses 'args')
    class DeviceFixResponse(BaseModel):
        status: Status
        playbook_id: str
        steps_executed: List[str] = Field(default_factory=list)
        verified: bool = False
        summary: str
        evidence: List[Dict[str, Any]] = Field(default_factory=list)  # Rule #6: Evidence from playbook
        artifacts: List[Dict[str, Any]] = Field(default_factory=list)  # Rule #6: Artifacts from playbook

# DeviceScanRequest model (matching OpenAPI spec)
class DeviceScanRequest(BaseModel):
    job_id: str
    filters: Optional[Dict[str, Any]] = Field(default_factory=dict)
    timeout_sec: int = 20
    max_devices: int = 200

@app.post("/v1/devices/scan", response_model=DeviceScanResponse, dependencies=[Depends(auth_dep)])
async def scan_devices(req: DeviceScanRequest):
    """Scan for available devices (OpenAPI spec: requestBody)"""
    try:
        load_job_meta(req.job_id)  # Verify job exists
        
        # FIX: Run heavy scan operation in thread pool to prevent blocking event loop
        # This prevents /health and other endpoints from timing out during parallel scan
        import asyncio
        from device_manager import get_device_manager
        
        def _scan_and_filter_sync():
            """Synchronous scan + filter operation (runs in thread pool)"""
            manager = get_device_manager()
            devices = manager.scan_devices()
            
            # Filter by device_class if specified
            if req.filters.get("device_class"):
                device_classes = req.filters["device_class"]
                devices = [d for d in devices if d.to_api_format()["device_class"] in device_classes]
            
            # Filter by transport if specified
            if req.filters.get("transport"):
                transports = req.filters["transport"]
                devices = [d for d in devices if d.to_api_format()["transport"] in transports]
            
            # Filter by connector_id if specified
            if req.filters.get("connector_id"):
                connector_ids = req.filters["connector_id"]
                devices = [d for d in devices if d.connector_manifest in connector_ids]
            
            # Limit results
            devices = devices[:req.max_devices]
            
            # Register discovered devices
            for device in devices:
                manager.register_device(device)
            
            # Convert to API format (device_class/transport)
            api_devices = [d.to_api_format() for d in devices]
            
            return devices, api_devices
        
        # Run scan in thread pool to avoid blocking event loop
        loop = asyncio.get_running_loop()  # Use get_running_loop() instead of get_event_loop() (deprecated in Python 3.10+)
        # Emit event BEFORE scan (correct timeline)
        append_event(req.job_id, {
            "level": "info",
            "type": "device_scan_started",
            "filters": req.filters,
            "timeout_sec": req.timeout_sec
        })
        
        devices, api_devices = await loop.run_in_executor(None, _scan_and_filter_sync)
        
        for device in devices:
            api_device = device.to_api_format()
            append_event(req.job_id, {
                "level": "info",
                "type": "device_found",
                "device_id": device.device_id,
                "device_class": api_device["device_class"],
                "transport": api_device["transport"],
                "connector_id": device.connector_manifest or "unknown"
            })
        
        append_event(req.job_id, {
            "level": "info",
            "type": "device_scan_completed",
            "count": len(devices)
        })
        
        return DeviceScanResponse(
            status="OK",
            devices=api_devices,
            summary=f"Found {len(devices)} devices",
            count=len(devices),
            suggested_next="call_capabilities" if len(devices) > 0 else "ask_user",
            error_code=None,
            artifacts=[]
            # changed will use default_factory=ChangedInfo
        )
    except HTTPException:
        raise
    except Exception as e:
        return DeviceScanResponse(
            status="FAILED",
            devices=[],
            summary=f"Device scan failed: {e}",
            count=0,
            suggested_next="retry",
            error_code="UNKNOWN",
            artifacts=[]
            # changed will use default_factory=ChangedInfo
        )

@app.get("/v1/devices/list", response_model=DeviceScanResponse, dependencies=[Depends(auth_dep)])
def list_devices(job_id: Optional[str] = None):
    """List all registered devices
    
    Note: job_id is optional for this endpoint (design choice - listing doesn't require job context).
    If provided, it will be validated but not required.
    """
    try:
        # Optional job_id validation (if provided)
        if job_id:
            from utils.validation_utils import validate_job_id
            is_valid, error_msg = validate_job_id(job_id)
            if not is_valid:
                raise HTTPException(status_code=400, detail=f"Invalid job ID: {error_msg}")
        from device_manager import get_device_manager
        manager = get_device_manager()
        devices = manager.list_devices()
        
        # Convert devices to API format
        api_devices = []
        for d in devices:
            if hasattr(d, 'to_api_format'):
                api_devices.append(d.to_api_format())
            elif hasattr(d, 'model_dump'):
                api_devices.append(d.model_dump())
            elif hasattr(d, 'dict'):
                api_devices.append(d.dict())
            else:
                # Fallback: manual conversion
                api_devices.append({
                    "device_id": getattr(d, 'device_id', 'unknown'),
                    "device_class": getattr(d, 'device_type', 'other'),
                    "transport": getattr(d, 'connection_type', 'unknown'),
                    "name": getattr(d, 'name', 'Unknown')
                })
        
        return DeviceScanResponse(
            status="OK",
            devices=api_devices,
            summary=f"Found {len(devices)} registered devices",
            count=len(devices),
            suggested_next="call_capabilities" if len(devices) > 0 else "ask_user",
            error_code=None,
            artifacts=[]
            # changed will use default_factory from Field definition
        )
    except Exception as e:
        return DeviceScanResponse(
            status="FAILED",
            devices=[],
            summary=f"Failed to list devices: {e}",
            count=0,
            suggested_next="retry",
            error_code="UNKNOWN",
            artifacts=[]
            # changed will use default_factory from Field definition
        )

@app.get("/v1/devices/{device_id}", response_model=DeviceInfoResponse, dependencies=[Depends(auth_dep)])
def get_device_info(device_id: str, job_id: str):
    """Get device information (OpenAPI spec: requires job_id query)"""
    try:
        # Decode URL-encoded device_id before validation
        from urllib.parse import unquote
        from utils.validation_utils import validate_device_id, validate_job_id
        
        decoded_device_id = unquote(device_id)
        is_valid, error_msg = validate_device_id(decoded_device_id)
        if not is_valid:
            raise HTTPException(status_code=400, detail=f"Invalid device ID: {error_msg}")
        
        is_valid, error_msg = validate_job_id(job_id)
        if not is_valid:
            raise HTTPException(status_code=400, detail=f"Invalid job ID: {error_msg}")
        
        # Use decoded device_id for lookup
        device_id = decoded_device_id
        
        load_job_meta(job_id)  # Verify job exists
        
        from device_manager import get_device_manager
        manager = get_device_manager()
        device = manager.get_device(device_id)
        
        if device:
            # Convert to API format (device_class/transport)
            api_device = device.to_api_format()
            return DeviceInfoResponse(
                status="OK",
                device=api_device,
                summary=f"Device info for {device_id}"
            )
        else:
            raise HTTPException(status_code=404, detail=f"Device not found: {device_id}")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get device info: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to get device info: {e}")

@app.post("/v1/devices/{device_id}/connect", response_model=DeviceConnectResponse, dependencies=[Depends(auth_dep)])
def connect_device(device_id: str, req: DeviceConnectRequest):
    """Connect to a device"""
    try:
        load_job_meta(req.job_id)  # Verify job exists
        
        from device_manager import get_device_manager
        manager = get_device_manager()
        connected = manager.connect_device(device_id)
        
        return DeviceConnectResponse(
            status="OK" if connected else "FAILED",
            connected=connected,
            summary=f"Device {device_id} {'connected' if connected else 'connection failed'}",
            error_code=None if connected else "UNKNOWN",
            suggested_next="continue" if connected else "retry"
        )
    except HTTPException:
        raise
    except Exception as e:
        return DeviceConnectResponse(
            status="FAILED",
            summary=f"Connection failed: {e}",
            error_code="UNKNOWN",
            suggested_next="retry"
        )

@app.post("/v1/devices/{device_id}/disconnect", response_model=DeviceDisconnectResponse, dependencies=[Depends(auth_dep)])
def disconnect_device(device_id: str, req: DeviceDisconnectRequest):
    """Disconnect from a device"""
    try:
        load_job_meta(req.job_id)  # Verify job exists
        
        from device_manager import get_device_manager
        manager = get_device_manager()
        manager.disconnect_device(device_id)
        
        return DeviceDisconnectResponse(
            status="OK",
            summary=f"Device {device_id} disconnected",
            error_code=None,
            suggested_next="continue"
        )
    except HTTPException:
        raise
    except Exception as e:
        return DeviceDisconnectResponse(
            status="FAILED",
            summary=f"Disconnect failed: {e}",
            error_code="UNKNOWN",
            suggested_next="retry"
        )

@app.post("/v1/devices/{device_id}/diagnose", response_model=DeviceDiagnoseResponse, dependencies=[Depends(auth_dep)])
def diagnose_device(device_id: str, req: DeviceDiagnoseRequest):
    """Run connector-specific diagnosis and collect evidence - OpenAPI spec"""
    try:
        # Decode URL-encoded device_id before validation
        from urllib.parse import unquote
        from utils.validation_utils import validate_device_id, validate_job_id
        
        decoded_device_id = unquote(device_id)
        is_valid, error_msg = validate_device_id(decoded_device_id)
        if not is_valid:
            raise HTTPException(status_code=400, detail=f"Invalid device ID: {error_msg}")
        
        is_valid, error_msg = validate_job_id(req.job_id)
        if not is_valid:
            raise HTTPException(status_code=400, detail=f"Invalid job ID: {error_msg}")
        
        # Use decoded device_id for lookup
        device_id = decoded_device_id
        
        load_job_meta(req.job_id)  # Verify job exists
        
        from device_manager import get_device_manager
        manager = get_device_manager()
        device = manager.get_device(device_id)
        
        if not device:
            raise HTTPException(status_code=404, detail=f"Device not found: {device_id}")
        
        # Route to verb executor instead of calling driver directly (Rule #2, #4)
        # Use verb "printer.diagnose" or equivalent from connector manifest
        from verb_executor import VerbExecutor
        
        # Determine verb_id based on device class (not device_type)
        api_device = device.to_api_format()
        device_class = api_device.get("device_class", "generic")
        
        # Map device_class to diagnose verb
        diagnose_verb_map = {
            "printer": "printer.diagnose",
            "phone": "phone.diagnose",
            "tv": "tv.diagnose",
            "automotive": "automotive.diagnose",
            "mcu": "mcu.diagnose"
        }
        
        verb_id = diagnose_verb_map.get(device_class)
        if not verb_id:
            return DeviceDiagnoseResponse(
                status="FAILED",
                summary=f"Diagnostics not available for device class: {device_class}"
            )
        
        # Execute verb via executor (not direct driver call)
        executor = VerbExecutor()
        result = executor.execute_verb(verb_id, req.job_id, {"device_id": device_id}, approval_token=None)
        
        # Extract report and issues from verb result
        report = result.output if result.output else {}
        issues = []
        artifacts = []
        
        # Parse evidence and artifacts from result
        if result.evidence:
            if isinstance(result.evidence, dict):
                # Extract issues from evidence
                if result.evidence.get("queue_stuck"):
                    issues.append("Print queue is stuck")
                if result.evidence.get("driver_corrupt"):
                    issues.append("Printer driver may be corrupted")
                if not result.evidence.get("spooler_running"):
                    issues.append("Print spooler service is not running")
                
                # Extract artifacts
                evidence_artifacts = result.evidence.get("artifacts", [])
                if isinstance(evidence_artifacts, list):
                    artifacts = evidence_artifacts
        
        # If verb failed, return error
        if result.status != "OK":
            return DeviceDiagnoseResponse(
                status="FAILED",
                report=report,
                issues=issues,
                artifacts=artifacts,
                summary=result.error or f"Diagnostics failed for {device_id}",
                error_code="UNKNOWN",
                suggested_next="retry"
            )
        
        return DeviceDiagnoseResponse(
            status="OK",
            report=report,
            issues=issues,
            artifacts=artifacts,
            summary=f"Diagnostics completed for {device_id}: {len(issues)} issues found",
            error_code=None,
            suggested_next="continue"
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Diagnostics failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Diagnostics failed: {e}")

# Device lease management
class DeviceLeaseManager:
    """Manage device leases"""
    def __init__(self):
        self.leases: Dict[str, Dict[str, Any]] = {}  # device_id -> lease info
    
    def acquire_lease(self, device_id: str, job_id: str, ttl_sec: int = 120, wait: bool = False) -> Optional[Dict[str, Any]]:
        """Acquire lease for device"""
        import time
        import uuid
        
        # Check if device is already leased
        if device_id in self.leases:
            lease = self.leases[device_id]
            expires_at = lease.get("expires_at", 0)
            if time.time() < expires_at:
                if wait:
                    # Wait for lease to expire
                    wait_time = expires_at - time.time()
                    time.sleep(min(wait_time, 30))  # Max wait 30s
                else:
                    return None  # Device is locked
        
        # Create new lease
        lease_id = str(uuid.uuid4())
        lease = {
            "lease_id": lease_id,
            "device_id": device_id,
            "job_id": job_id,
            "expires_at": time.time() + ttl_sec,
            "holder": job_id
        }
        self.leases[device_id] = lease
        return lease
    
    def release_lease(self, device_id: str, lease_id: str) -> bool:
        """Release lease"""
        if device_id in self.leases:
            lease = self.leases[device_id]
            if lease.get("lease_id") == lease_id:
                del self.leases[device_id]
                return True
        return False

_lease_manager = DeviceLeaseManager()

class DeviceLockRequest(BaseModel):
    job_id: str
    ttl_sec: int = 120
    wait: bool = False

class DeviceLockResponse(BaseModel):
    status: Status
    summary: str
    lease: Optional[Dict[str, Any]] = None
    suggested_next: SuggestedNext = "continue"
    error_code: Optional[ErrorCode] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)

class DeviceUnlockRequest(BaseModel):
    job_id: str
    lease_id: str

class DeviceUnlockResponse(BaseModel):
    status: Status
    summary: str
    released: bool = False
    suggested_next: SuggestedNext = "continue"
    error_code: Optional[ErrorCode] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)

class DeviceExecRequest(BaseModel):
    job_id: str
    lease_id: Optional[str] = None
    verb_id: str
    params: Dict[str, Any] = Field(default_factory=dict)
    timeout_sec: Optional[int] = None
    approval_token: Optional[str] = None

class DeviceExecResponse(BaseModel):
    status: Status
    summary: str
    device_id: str
    verb_id: str
    result: Dict[str, Any] = Field(default_factory=dict)
    error_code: Optional[ErrorCode] = None
    suggested_next: SuggestedNext = "continue"
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)
    evidence: List[Dict[str, Any]] = Field(default_factory=list)
    approval_token: Optional[str] = None

# Rebuild model to ensure ErrorCode and SuggestedNext are recognized
DeviceExecResponse.model_rebuild()

class DeviceCapabilitiesResponse(BaseModel):
    status: Status
    device_id: str
    capabilities: List[Dict[str, Any]] = Field(default_factory=list)
    summary: str
    count: int = Field(default=0, description="Number of capabilities")
    suggested_next: SuggestedNext = Field(default="continue", description="Next step suggestion: 'call_exec' if capabilities found, 'ask_user' if none")
    error_code: Optional[ErrorCode] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)

@app.get("/v1/devices/{device_id}/capabilities", response_model=DeviceCapabilitiesResponse, dependencies=[Depends(auth_dep)])
def get_device_capabilities(device_id: str, job_id: str):
    """Get device capabilities (verbs) - OpenAPI spec"""
    try:
        # Decode URL-encoded device_id before validation
        from urllib.parse import unquote
        from utils.validation_utils import validate_device_id, validate_job_id
        
        decoded_device_id = unquote(device_id)
        is_valid, error_msg = validate_device_id(decoded_device_id)
        if not is_valid:
            raise HTTPException(status_code=400, detail=f"Invalid device ID: {error_msg}")
        
        is_valid, error_msg = validate_job_id(job_id)
        if not is_valid:
            raise HTTPException(status_code=400, detail=f"Invalid job ID: {error_msg}")
        
        # Use decoded device_id for lookup
        device_id = decoded_device_id
        
        load_job_meta(job_id)  # Verify job exists
        
        from device_manager import get_device_manager
        from connector_manifest import get_manifest_loader
        
        manager = get_device_manager()
        device = manager.get_device(device_id)
        
        if not device:
            raise HTTPException(status_code=404, detail=f"Device not found: {device_id}")
        
        # Get capabilities from connector manifest
        capabilities = []
        if device.connector_manifest:
            loader = get_manifest_loader()
            manifest = loader.get_manifest(device.connector_manifest)
            if manifest:
                for cap in manifest.get("capabilities", []):
                    capabilities.append({
                        "verb_id": cap.get("verb_id", ""),
                        "title": cap.get("title", ""),
                        "description": cap.get("description", ""),
                        "risk": cap.get("risk", "medium"),
                        "params_schema": cap.get("params_schema", {}),
                        "result_schema": cap.get("result_schema", {}),
                        "default_timeout_sec": cap.get("default_timeout_sec"),
                        "requires_network": cap.get("requires_network", True),  # Default True to match execution gate
                        "requires_lease": cap.get("requires_lease", False),
                        "approval_required": cap.get("approval_required", False)
                    })
        
        return DeviceCapabilitiesResponse(
            status="OK",
            device_id=device_id,
            capabilities=capabilities,
            summary=f"Found {len(capabilities)} capabilities for {device_id}",
            count=len(capabilities),
            suggested_next="call_exec" if len(capabilities) > 0 else "ask_user",
            error_code=None,
            artifacts=[],
            changed=ChangedInfo()
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get capabilities: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to get capabilities: {e}")

@app.post("/v1/devices/{device_id}/lock", response_model=DeviceLockResponse, dependencies=[Depends(auth_dep)])
def lock_device(device_id: str, req: DeviceLockRequest):
    """Acquire exclusive lease for device - OpenAPI spec"""
    try:
        from urllib.parse import unquote
        from utils.validation_utils import validate_device_id, validate_job_id
        
        decoded_device_id = unquote(device_id)
        is_valid, error_msg = validate_device_id(decoded_device_id)
        if not is_valid:
            raise HTTPException(status_code=400, detail=f"Invalid device ID: {error_msg}")
        
        load_job_meta(req.job_id)  # Verify job exists
        
        from device_manager import get_device_manager
        manager = get_device_manager()
        device = manager.get_device(decoded_device_id)
        
        if not device:
            return DeviceLockResponse(
                status="FAILED",
                summary=f"Device not found: {decoded_device_id}",
                suggested_next="ask_user",
                error_code="INVALID_INPUT"
            )
        
        # Acquire lease
        lease = _lease_manager.acquire_lease(decoded_device_id, req.job_id, req.ttl_sec, req.wait)
        
        if lease:
            from datetime import datetime
            expires_at = datetime.fromtimestamp(lease["expires_at"]).isoformat()
            return DeviceLockResponse(
                status="OK",
                summary=f"Lease acquired for {decoded_device_id}",
                lease={
                    "lease_id": lease["lease_id"],
                    "expires_at": expires_at,
                    "holder": lease["holder"]
                },
                error_code=None,
                suggested_next="continue"
            )
        else:
            return DeviceLockResponse(
                status="RETRYABLE_ERROR",
                summary=f"Device {decoded_device_id} is locked by another job",
                suggested_next="retry",
                error_code="LEASE_REQUIRED"
            )
    except HTTPException:
        raise
    except Exception as e:
        return DeviceLockResponse(
            status="FAILED",
            summary=f"Lock failed: {e}",
            suggested_next="ask_user",
            error_code="UNKNOWN"
        )

@app.post("/v1/devices/{device_id}/unlock", response_model=DeviceUnlockResponse, dependencies=[Depends(auth_dep)])
def unlock_device(device_id: str, req: DeviceUnlockRequest):
    """Release device lease - OpenAPI spec"""
    try:
        from urllib.parse import unquote
        from utils.validation_utils import validate_device_id, validate_job_id
        
        decoded_device_id = unquote(device_id)
        is_valid, error_msg = validate_device_id(decoded_device_id)
        if not is_valid:
            raise HTTPException(status_code=400, detail=f"Invalid device ID: {error_msg}")
        
        load_job_meta(req.job_id)  # Verify job exists
        
        released = _lease_manager.release_lease(decoded_device_id, req.lease_id)
        
        return DeviceUnlockResponse(
            status="OK",
            summary=f"Lease released for {decoded_device_id}",
            released=released,
            error_code=None,
            suggested_next="continue"
        )
    except HTTPException:
        raise
    except Exception as e:
        return DeviceUnlockResponse(
            status="FAILED",
            summary=f"Unlock failed: {e}",
            released=False,
            suggested_next="retry",
            error_code="UNKNOWN"
        )

@app.post("/v1/devices/{device_id}/exec", response_model=DeviceExecResponse, dependencies=[Depends(auth_dep)])
def exec_device_verb(device_id: str, req: DeviceExecRequest):
    """Execute a capability verb on device - OpenAPI spec"""
    try:
        # Decode URL-encoded device_id before validation
        from urllib.parse import unquote
        from utils.validation_utils import validate_device_id, validate_verb_id, validate_job_id
        
        decoded_device_id = unquote(device_id)
        is_valid, error_msg = validate_device_id(decoded_device_id)
        if not is_valid:
            raise HTTPException(status_code=400, detail=f"Invalid device ID: {error_msg}")
        
        is_valid, error_msg = validate_verb_id(req.verb_id)
        if not is_valid:
            raise HTTPException(status_code=400, detail=f"Invalid verb ID: {error_msg}")
        
        is_valid, error_msg = validate_job_id(req.job_id)
        if not is_valid:
            raise HTTPException(status_code=400, detail=f"Invalid job ID: {error_msg}")
        
        # Use decoded device_id for lookup
        device_id = decoded_device_id
        
        # Validate params (ensure it's a dict, not None or other type)
        if req.params is None:
            req.params = {}
        elif not isinstance(req.params, dict):
            raise HTTPException(status_code=400, detail="params must be a dictionary")
        
        load_job_meta(req.job_id)  # Verify job exists
        
        from device_manager import get_device_manager
        from verb_executor import VerbExecutor
        
        manager = get_device_manager()
        device = manager.get_device(device_id)
        
        if not device:
            raise HTTPException(status_code=404, detail=f"Device not found: {device_id}")
        
        # Check lease if required
        if req.lease_id:
            lease = _lease_manager.leases.get(device_id)
            if not lease or lease.get("lease_id") != req.lease_id:
                return DeviceExecResponse(
                    status="FAILED",
                    device_id=device_id,
                    verb_id=req.verb_id,
                    result={},
                    summary="Invalid or expired lease",
                    evidence=[],
                    error_code="LEASE_REQUIRED",
                    suggested_next="ask_user"
                )
        
        # Emit event
        append_event(req.job_id, {
            "level": "info",
            "type": "device_exec_started",
            "device_id": device_id,
            "verb_id": req.verb_id
        })
        
        # Route to ConnectorRuntime if verb belongs to connector (Commit 08)
        # Otherwise fallback to VerbExecutor (legacy verbs/)
        result = None
        evidence_bundle = None
        execution_error = None  # Track execution errors for logging
        
        # Check if device has connector manifest
        connector_id = device.connector_manifest
        if connector_id:
            try:
                from connector_manifest import get_manifest_loader
                from connector_runtime import execute_capability
                
                loader = get_manifest_loader()
                manifest = loader.get_manifest(connector_id, eligible_only=True)
                
                if not manifest:
                    # Manifest not found or rejected
                    if loader.get_manifest(connector_id, eligible_only=False):
                        # Manifest exists but was rejected
                        rejected_manifest = loader.get_manifest(connector_id, eligible_only=False)
                        validation_errors = rejected_manifest.get("_validation_errors", [])
                        logger.error(f"Manifest {connector_id} is invalid and cannot be executed: {validation_errors}")
                        # P0: Return immediately with CONNECTOR_REJECTED, do NOT fallback to VerbExecutor
                        return DeviceExecResponse(
                            status="FAILED",
                            device_id=device_id,
                            verb_id=req.verb_id,
                            result={},
                            summary=f"Connector manifest {connector_id} is invalid: {', '.join(validation_errors)}",
                            evidence=[],
                            error_code="CONNECTOR_REJECTED",
                            suggested_next="ask_user"
                        )
                    else:
                        logger.warning(f"Manifest {connector_id} not found")
                        # P0: Return immediately with CONNECTOR_NOT_FOUND, do NOT fallback to VerbExecutor
                        return DeviceExecResponse(
                            status="FAILED",
                            device_id=device_id,
                            verb_id=req.verb_id,
                            result={},
                            summary=f"Connector manifest {connector_id} not found",
                            evidence=[],
                            error_code="CONNECTOR_NOT_FOUND",
                            suggested_next="ask_user"
                        )
                
                if manifest:
                    # Check if verb_id is in connector capabilities
                    capabilities = manifest.get("capabilities", [])
                    has_capability = False
                    for cap in capabilities:
                        cap_verb_id = cap.get("verb_id") or cap.get("verb")
                        if cap_verb_id == req.verb_id:
                            has_capability = True
                            break
                    
                    if not has_capability:
                        # Verb not found in connector capabilities
                        return DeviceExecResponse(
                            status="FAILED",
                            device_id=device_id,
                            verb_id=req.verb_id,
                            result={},
                            summary=f"Verb {req.verb_id} not found in connector {connector_id} capabilities",
                            evidence=[],
                            error_code="INVALID_INPUT",
                            suggested_next="change_command"
                        )
                    
                    if has_capability:
                        # Check approval before executing (Rule #7)
                        # Get capability to check risk/approval
                        capability = None
                        for cap in capabilities:
                            cap_verb_id = cap.get("verb_id") or cap.get("verb")
                            if cap_verb_id == req.verb_id:
                                capability = cap
                                break
                        
                        # P0: Enforce requires_lease at kernel boundary
                        requires_lease = capability.get("requires_lease", False)
                        if requires_lease:
                            if not req.lease_id:
                                return DeviceExecResponse(
                                    status="FAILED",
                                    device_id=device_id,
                                    verb_id=req.verb_id,
                                    result={},
                                    summary=f"Verb {req.verb_id} requires lease but no lease_id provided",
                                    evidence=[],
                                    error_code="LEASE_REQUIRED",
                                    suggested_next="ask_user"
                                )
                            # Validate lease
                            lease = _lease_manager.leases.get(device_id)
                            if not lease or lease.get("lease_id") != req.lease_id:
                                return DeviceExecResponse(
                                    status="FAILED",
                                    device_id=device_id,
                                    verb_id=req.verb_id,
                                    result={},
                                    summary="Invalid or expired lease",
                                    evidence=[],
                                    error_code="LEASE_REQUIRED",
                                    suggested_next="ask_user"
                                )
                        
                        # P0: Enforce requires_network at kernel boundary
                        requires_network = capability.get("requires_network", True)  # Default True for backward compatibility
                        if not requires_network:
                            # Store requires_network flag in device_ctx for plan validation
                            # The plan will be checked for network operations after compilation
                            if device_ctx is None:
                                device_ctx = {}
                            device_ctx["requires_network"] = False
                        
                        # P1: Enforce requires_admin at kernel boundary
                        requirements = manifest.get("requirements", {})
                        permissions = requirements.get("permissions", {})
                        requires_admin = permissions.get("requires_admin", False)
                        
                        if requires_admin:
                            # Verify admin privileges before execution
                            is_admin = False
                            if sys.platform == "win32":
                                try:
                                    import ctypes
                                    is_admin = ctypes.windll.shell32.IsUserAnAdmin() != 0
                                except Exception:
                                    is_admin = False
                            elif sys.platform.startswith("linux") or sys.platform == "darwin":
                                try:
                                    is_admin = os.geteuid() == 0
                                except Exception:
                                    is_admin = False
                            
                            if not is_admin:
                                return DeviceExecResponse(
                                    status="FAILED",
                                    device_id=device_id,
                                    verb_id=req.verb_id,
                                    result={},
                                    summary=f"Verb {req.verb_id} requires administrator privileges. Please run as administrator/root.",
                                    evidence=[],
                                    error_code="PERMISSION_DENIED",
                                    suggested_next="ask_user"
                                )
                        
                        requires_approval = (
                            capability.get("approval_required", False) or
                            capability.get("risk") == "high" or
                            manifest.get("security", {}).get("requires_approval", False)
                        )
                        
                        # Check policy: In full power mode (require_approval_patterns: []), 
                        # only enforce approval if manifest explicitly requires it
                        # This preserves "full power" for owner mode
                        meta = load_job_meta(req.job_id)
                        policy = meta.get("policy", {})
                        approval_patterns = policy.get("require_approval_patterns", [])
                        
                        # In full power mode (empty patterns), only require approval if manifest explicitly says so
                        # In strict mode (non-empty patterns), always require approval for high-risk verbs
                        if approval_patterns:
                            # Strict mode: enforce approval for high-risk verbs
                            requires_approval = requires_approval or capability.get("risk") == "high"
                        
                        if requires_approval and not req.approval_token:
                            # Generate approval token
                            # In full power mode, use legacy token (no TTL) for backward compatibility
                            # In strict mode, use secure random token with TTL
                            use_secure_token = len(approval_patterns) > 0  # Strict mode
                            
                            if use_secure_token:
                                # P2: Generate secure random approval token with TTL (strict mode)
                                import secrets
                                import time
                                
                                approval_token = f"appr_{secrets.token_urlsafe(32)}"
                                expires_at = time.time() + 3600  # 1 hour TTL
                                
                                # Store in approval cache (in-memory with TTL)
                                if not hasattr(approve_action, "_approval_cache"):
                                    approve_action._approval_cache = {}
                                
                                approve_action._approval_cache[approval_token] = {
                                    "job_id": req.job_id,
                                    "verb_id": req.verb_id,
                                    "device_id": device_id,
                                    "expires_at": expires_at
                                }
                                
                                # Cleanup expired tokens (best effort)
                                current_time = time.time()
                                expired_tokens = [
                                    token for token, data in approve_action._approval_cache.items()
                                    if data.get("expires_at", 0) < current_time
                                ]
                                for token in expired_tokens:
                                    approve_action._approval_cache.pop(token, None)
                            else:
                                # Full power mode: Use legacy token (no TTL, backward compatible)
                                import hashlib
                                verb_digest = hashlib.sha256(f"{req.verb_id}:{req.job_id}".encode()).hexdigest()[:12]
                                approval_token = f"appr_{req.job_id[:8]}_{verb_digest}"
                            
                            append_event(req.job_id, {
                                "level": "warn",
                                "type": "approval_required",
                                "device_id": device_id,
                                "verb_id": req.verb_id,
                                "approval_token": approval_token
                            })
                            
                            return DeviceExecResponse(
                                status="NEED_APPROVAL",
                                device_id=device_id,
                                verb_id=req.verb_id,
                                approval_token=approval_token,
                                result={},
                                summary=f"Verb {req.verb_id} requires approval. Use approval_token: {approval_token}",
                                evidence=[],
                                error_code="APPROVAL_REQUIRED",
                                suggested_next="approve_required"
                            )
                        
                        # Execute via ConnectorRuntime
                        try:
                            # P0 Fix: Preserve device_ctx (including requires_network flag) when calling execute_capability
                            # Merge with device_id and connector_id instead of overwriting
                            if device_ctx is None:
                                device_ctx = {}
                            device_ctx = {**device_ctx, "device_id": device_id, "connector_id": connector_id}
                            
                            output, evidence_bundle = execute_capability(
                                connector_id=connector_id,
                                verb_id=req.verb_id,
                                job_id=req.job_id,
                                params=req.params,
                                device_ctx=device_ctx
                            )
                            
                            # Convert to VerbExecutionResult format for compatibility
                            from verb_executor import VerbExecutionResult
                            result = VerbExecutionResult(
                                verb_id=req.verb_id,
                                status="OK",
                                output=output,
                                evidence=evidence_bundle,
                                error=None
                            )
                        except Exception as e:
                            # Log error with classification
                            import traceback
                            error_type = type(e).__name__
                            error_msg = str(e)
                            
                            # Classify error
                            if "capability" in error_msg.lower() or "not found" in error_msg.lower():
                                error_category = "capability_not_found"
                                error_code = "CONNECTOR_CAPABILITY_NOT_FOUND"
                            elif "permission" in error_msg.lower() or "access" in error_msg.lower():
                                error_category = "permission_denied"
                                error_code = "PERMISSION_DENIED"
                            elif "timeout" in error_msg.lower():
                                error_category = "timeout"
                                error_code = "TIMEOUT"
                            elif "validation" in error_msg.lower() or "schema" in error_msg.lower() or "template" in error_msg.lower():
                                error_category = "validation_error"
                                error_code = "CONNECTOR_TEMPLATE_UNRESOLVED" if "template" in error_msg.lower() else "INVALID_INPUT"
                            else:
                                error_category = "execution_error"
                                error_code = "CONNECTOR_EXECUTION_FAILED"
                            
                            logger.error(f"ConnectorRuntime execution failed: {error_type}: {error_msg}")
                            logger.debug(f"Traceback: {traceback.format_exc()}")
                            
                            execution_error = {
                                "type": error_category,
                                "error_class": error_type,
                                "message": error_msg,
                                "connector_id": connector_id,
                                "verb_id": req.verb_id
                            }
                            
                            # FAIL-CLOSED: verb thuß╗Öc connector => kh├┤ng fallback sang VerbExecutor
                            # Return DeviceExecResponse immediately with proper error code
                            return DeviceExecResponse(
                                status="RETRYABLE_ERROR" if error_category == "timeout" else "FAILED",
                                device_id=device_id,
                                verb_id=req.verb_id,
                                result={},
                                summary=f"Connector execution failed ({error_category}): {error_msg}",
                                evidence=[],
                                error_code=error_code,
                                suggested_next="retry" if error_category == "timeout" else "ask_user"
                            )
            except Exception as e:
                # Log outer exception
                import traceback
                logger.error(f"Connector execution setup failed: {type(e).__name__}: {e}")
                logger.debug(f"Traceback: {traceback.format_exc()}")
                
                execution_error = {
                    "type": "setup_error",
                    "error_class": type(e).__name__,
                    "message": str(e),
                    "connector_id": connector_id
                }
                # FAIL-CLOSED: connector setup failed => do NOT fallback to VerbExecutor
                # Return DeviceExecResponse immediately with proper error code
                return DeviceExecResponse(
                    status="RETRYABLE_ERROR",
                    device_id=device_id,
                    verb_id=req.verb_id,
                    result={},
                    summary=f"Connector setup failed: {type(e).__name__}: {e}",
                    evidence=[],
                    error_code="CONNECTOR_EXECUTION_FAILED",
                    suggested_next="retry"
                )
        
        # Fallback to VerbExecutor ONLY for legacy verbs (no connector_id)
        # If connector_id exists and execution failed, we already returned error above (fail-closed)
        if result is None:
            from verb_executor import VerbExecutor
            executor = VerbExecutor()
            result = executor.execute_verb(req.verb_id, req.job_id, req.params, approval_token=req.approval_token)
            
            # Check if verb was not found (VerbExecutor returns FAILED with "Verb not found" error)
            if result.status == "FAILED" and result.error and "Verb not found" in result.error:
                return DeviceExecResponse(
                    status="FAILED",
                    device_id=device_id,
                    verb_id=req.verb_id,
                    result={},
                    summary=f"Verb {req.verb_id} not found",
                    evidence=[],
                    error_code="INVALID_INPUT",
                    suggested_next="change_command"
                )
        
        # Handle NEED_APPROVAL status (Rule #7)
        if result.status == "NEED_APPROVAL":
            # Extract approval token from error message or generate
            import hashlib
            verb_digest = hashlib.sha256(f"{req.verb_id}:{req.job_id}".encode()).hexdigest()[:12]
            approval_token = f"appr_{req.job_id[:8]}_{verb_digest}"
            
            append_event(req.job_id, {
                "level": "warn",
                "type": "approval_required",
                "device_id": device_id,
                "verb_id": req.verb_id,
                "approval_token": approval_token
            })
            
            return DeviceExecResponse(
                status="NEED_APPROVAL",
                device_id=device_id,
                verb_id=req.verb_id,
                approval_token=approval_token,
                result={},
                summary=result.error or f"Verb {req.verb_id} requires approval. Use approval_token: {approval_token}",
                evidence=[],
                error_code="APPROVAL_REQUIRED",
                suggested_next="approve_required"
            )
        
        # Fix: Set level based on result.status to reflect failures in job status
        event_level = "info"
        if result.status in ["FAILED", "RETRYABLE_ERROR"]:
            event_level = "error" if result.status == "FAILED" else "warn"
        
        append_event(req.job_id, {
            "level": event_level,
            "type": "device_exec_completed",
            "device_id": device_id,
            "verb_id": req.verb_id,
            "status": result.status,  # Fix: Include status in event for _infer_job_status
            "summary": result.error or "Verb executed"
        })
        
        # Extract evidence from result (Rule #6) - use EvidenceBundle
        from evidence.normalize import normalize_evidence
        
        evidence_bundle = evidence_bundle or result.evidence
        normalized_bundle = normalize_evidence(evidence_bundle)
        
        # Convert EvidenceBundle to API response format (list of {type, value})
        evidence_list = []
        
        # Add facts
        for fact in normalized_bundle.get("facts", []):
            evidence_list.append({
                "type": fact.get("kind", "fact"),
                "id": fact.get("id"),
                "value": fact.get("value")
            })
        
        # Add checks
        for check in normalized_bundle.get("checks", []):
            evidence_list.append({
                "type": "check",
                "id": check.get("id"),
                "value": {"ok": check.get("ok"), "details": check.get("details")}
            })
        
        # Add artifacts
        for artifact in normalized_bundle.get("artifacts", []):
            evidence_list.append({
                "type": artifact.get("kind", "artifact"),
                "id": artifact.get("id"),
                "value": {
                    "path": artifact.get("path"),
                    "content": artifact.get("content"),
                    "size_bytes": artifact.get("size_bytes")
                }
            })
        
        # Determine error_code and suggested_next based on result status
        error_code = None
        suggested_next = "continue" if result.status == "OK" else "retry"
        
        # If we have classified connector runtime failure, prefer structured mapping
        if execution_error and (error_code is None or error_code == "UNKNOWN"):
            error_type = execution_error.get("type")
            if error_type == "permission_denied":
                error_code = "PERMISSION_DENIED"
                suggested_next = "ask_user"
            elif error_type == "timeout":
                error_code = "TIMEOUT"
                suggested_next = "retry"
            elif error_type == "setup_error":
                error_code = "CONNECTOR_SETUP_ERROR"
                suggested_next = "retry"
            elif error_type in ("capability_not_found", "validation_error"):
                error_code = "INVALID_INPUT"
                suggested_next = "change_command"
            else:
                error_code = "UNKNOWN"
                suggested_next = "retry"
        
        # Do not overwrite a meaningful error_code already mapped above
        if result.status in ("FAILED", "RETRYABLE_ERROR") and (error_code is None or error_code == "UNKNOWN"):
            # Check error message to determine error_code
            if result.error:
                if "Verb not found" in result.error:
                    error_code = "INVALID_INPUT"
                    suggested_next = "change_command"
                elif "not found" in result.error.lower():
                    error_code = "INVALID_INPUT"
                    suggested_next = "change_command"
                else:
                    error_code = "UNKNOWN"
                    suggested_next = "retry"
            else:
                error_code = "UNKNOWN"
                suggested_next = "retry"
        
        return DeviceExecResponse(
            status=result.status,
            device_id=device_id,
            verb_id=req.verb_id,
            result=result.output,
            summary=result.error or f"Verb {req.verb_id} executed",
            evidence=evidence_list,  # Rule #6: Return evidence
            error_code=error_code,
            suggested_next=suggested_next
        )
    except HTTPException:
        raise
    except Exception as e:
        # P0: Always include error_code in exception response
        logger.error(f"Unexpected error in exec_device_verb: {type(e).__name__}: {e}", exc_info=True)
        return DeviceExecResponse(
            status="FAILED",
            device_id=device_id,
            verb_id=req.verb_id,
            result={},
            summary=f"Execution failed: {e}",
            evidence=[],
            error_code="INTERNAL_ERROR",
            suggested_next="ask_user"
        )

@app.post("/v1/devices/{device_id}/fix", response_model=DeviceFixResponse, dependencies=[Depends(auth_dep)])
def fix_device(device_id: str, req: DeviceFixRequest):
    """Fix device by running playbook - use device_class from API format"""
    try:
        load_job_meta(req.job_id)  # Verify job exists
        
        from device_manager import get_device_manager
        from playbook_loader import get_loader
        from playbook_executor import PlaybookExecutor
        
        manager = get_device_manager()
        device = manager.get_device(device_id)
        
        if not device:
            return DeviceFixResponse(
                status="FAILED",
                playbook_id="",
                summary=f"Device not found: {device_id}"
            )
        
        # Use device_class from API format (canonical)
        api_device = device.to_api_format()
        device_class = api_device["device_class"]
        
        # Auto-select playbook if not specified
        playbook_id = req.playbook_id
        if not playbook_id:
            loader = get_loader()
            playbooks = loader.get_playbooks_by_device_class(device_class)
            if playbooks:
                playbook_id = playbooks[0].id
            else:
                return DeviceFixResponse(
                    status="FAILED",
                    playbook_id="",
                    summary=f"No playbook found for device class: {device_class}"
                )
        
        # Emit events
        append_event(req.job_id, {
            "level": "info",
            "type": "device_fix_started",
            "device_id": device_id,
            "playbook_id": playbook_id
        })
        
        
        # Merge args into parameters if provided (openapi.yaml uses 'args')
        params = dict(req.parameters)
        if req.args:
            params.update(req.args)
        
        # Use device_id from path if not in body
        actual_device_id = req.device_id or device_id
        
        # Execute playbook
        executor = PlaybookExecutor()
        result = executor.execute_playbook(playbook_id, req.job_id, params)
        
        # Emit step events
        for step_id, step_result in result.step_results.items():
            append_event(req.job_id, {
                "level": "info",
                "type": "device_fix_step",
                "device_id": device_id,
                "playbook_id": playbook_id,
                "step_id": step_id,
                "status": step_result.status,
                "summary": step_result.error or "Step completed"
            })
        
        append_event(req.job_id, {
            "level": "info",
            "type": "device_fix_completed",
            "device_id": device_id,
            "playbook_id": playbook_id,
            "status": result.status,
            "summary": result.error or "Playbook executed"
        })
        
        # Extract evidence and artifacts from playbook result (Rule #6)
        evidence_list = []
        artifacts_list = []
        
        # Aggregate evidence from all step results
        for step_id, step_result in result.step_results.items():
            if step_result.evidence:
                if isinstance(step_result.evidence, dict):
                    for key, value in step_result.evidence.items():
                        evidence_list.append({
                            "type": f"{step_id}.{key}",
                            "value": value
                        })
                elif isinstance(step_result.evidence, list):
                    for ev in step_result.evidence:
                        if isinstance(ev, dict):
                            evidence_list.append(ev)
                        else:
                            evidence_list.append({"type": step_id, "value": ev})
        
        return DeviceFixResponse(
            status=result.status,
            playbook_id=playbook_id,
            steps_executed=list(result.step_results.keys()),
            verified=result.status == "OK",
            summary=result.error or f"Playbook {playbook_id} executed",
            evidence=evidence_list,  # Rule #6: Return evidence
            artifacts=artifacts_list  # Rule #6: Return artifacts
        )
    except HTTPException:
        raise
    except Exception as e:
        return DeviceFixResponse(
            status="FAILED",
            playbook_id=req.playbook_id or "",
            summary=f"Fix failed: {e}"
        )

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



# [DEBUG] Manual Injection Endpoint
class DebugInjectRequest(BaseModel):
    tab_id: int
    text: str

@app.post("/v1/swarm/debug/inject")
async def debug_inject(
    body: DebugInjectRequest,
    authorization: str = Header(default="")
):
    """
    Manually queue a prompt for a specific tab (Useful for forcing Hub injection).
    """
    auth_dep(authorization)
    
    # Use the engine to queue
    swarm_engine.swarm_engine.queue_injection(body.tab_id, body.text)
    
    return {
        "status": "ok", 
        "message": f"Injected prompt to Tab {body.tab_id}",
        "queue_length": len(swarm_engine.swarm_engine.pending_injections.get(body.tab_id, []))
    }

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
