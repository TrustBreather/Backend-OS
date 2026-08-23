#!/usr/bin/env python3
"""
Model Context Protocol (MCP) SSE Transport Router.
Implements standards-compliant MCP EventSource stream and JSON-RPC message passing.
Secured using existing BackendOS authentication middleware.
"""

import asyncio
import base64
import json
import logging
import os
import pathlib
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from api.models import (
    Policy,
    RunCommandRequest,
    FsListRequest,
    FsReadRequest,
    FsWriteRequest,
    TermStartRequest,
    TermSendRequest,
    TermReadRequest,
    UISnapshotRequest,
    UIClickRequest,
    UITypeRequest,
    UIFindTextRequest,
    UIKeyRequest,
    UIWaitTextRequest,
    UIClickTextRequest,
)
from api.deps import auth_dep
from jobs import (
    job_dir,
    artifacts_dir,
    append_event,
)

# Tool implementations are now in their respective routers
from api.routers.commands import run_command
from api.routers.fs import fs_list, fs_read, fs_write, fs_replace, fs_search
from api.routers.term import term_start, term_send, term_read, term_stop
from api.routers.ui import ui_snapshot, ui_click, ui_type, ui_find_text, ui_key, ui_wait_text, ui_click_text
from api.routers.jobs import execute_plan

# UI Computer Use V2 — import new tool handlers (graceful degradation if not available)
try:
    from api.routers.ui import (
        ui_observe, ui_click_element, ui_type_text,
        ui_wait_condition, ui_verify, ui_scroll,
        ui_focus_window, ui_list_windows,
        ui_seek, ui_heal,
        ui_drag_within, ui_draw_line, ui_action_chain,
        ui_engine_step, ui_engine_run, ui_engine_context,
        ui_engine_debug_trace, ui_engine_diagnose, ui_engine_reset_context,
    )
    _CU_MCP_AVAILABLE = True
except ImportError:
    _CU_MCP_AVAILABLE = False

logger = logging.getLogger("mcp_sse_router")
logger.setLevel(logging.INFO)
import sys

if not any(isinstance(h, logging.FileHandler) and h.baseFilename.endswith("mcp_debug.log") for h in logger.handlers):
    mode = 'w' if os.environ.get("MCP_LOG_NEW_ON_START", "true").lower() == "true" else 'a'
    file_handler = logging.FileHandler("mcp_debug.log", mode=mode, encoding="utf-8")
    if mode == 'w':
        from datetime import datetime
        file_handler.stream.write(f"--- New MCP Log Lifecycle Started at {datetime.now().isoformat()} ---\n")
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logger.addHandler(file_handler)

class _MCPColorFormatter(logging.Formatter):
    def format(self, record):
        # ANSI Cyan color for MCP logs
        return f"\033[96m{super().format(record)}\033[0m"

import sys
if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler) for h in logger.handlers):
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(_MCPColorFormatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logger.addHandler(stream_handler)
    logger.propagate = False  # Prevent double logging to the root logger

# Active SSE sessions mapping: session_id -> asyncio.Queue
_mcp_sessions: Dict[str, asyncio.Queue] = {}

# Semaphore to prevent Windows OS overload when LLMs launch too many concurrent shells
os_heavy_semaphore = asyncio.Semaphore(20)

router = APIRouter(prefix="/mcp", tags=["mcp"])


_default_job_ensured = False

def _read_resource(uri: str) -> List[Dict[str, Any]]:
    contents = []
    if uri and uri.startswith("file://"):
        try:
            import mimetypes
            path = uri[len("file://"):]
            mime_type, _ = mimetypes.guess_type(path)
            mime_type = mime_type or "application/octet-stream"
            with open(path, "rb") as f:
                data = f.read()
                try:
                    text_data = data.decode("utf-8")
                    contents.append({"uri": uri, "mimeType": "text/plain", "text": text_data})
                except UnicodeDecodeError:
                    import base64
                    b64_data = base64.b64encode(data).decode("utf-8")
                    contents.append({"uri": uri, "mimeType": mime_type, "blob": b64_data})
        except Exception as e:
            logger.warning(f"[MCP] Failed to read resource {uri}: {e}")
    return contents

def ensure_default_job() -> None:
    """
    Ensure the persistent 'mcp_default_session' context exists.
    Acts as a smart default for agents connecting without explicit job tracking.
    """
    global _default_job_ensured
    if _default_job_ensured:
        return
    jid = "mcp_default_session"
    jd = job_dir(jid)
    if not jd.exists():
        try:
            jd.mkdir(parents=True, exist_ok=True)
            
            # Read custom workspace from environment
            mcp_ws_env = os.getenv("MCP_WORKSPACE")
            if mcp_ws_env:
                if mcp_ws_env == ".":
                    ws = pathlib.Path.cwd()
                else:
                    ws = pathlib.Path(mcp_ws_env).resolve()
            else:
                ws_root = pathlib.Path(os.path.expanduser("~")) / "agent_ws"
                ws_root.mkdir(parents=True, exist_ok=True)
                ws = ws_root / jid
                ws.mkdir(parents=True, exist_ok=True)
                
            # Check if path escape is allowed
            allow_escape = os.getenv("MCP_ALLOW_PATH_ESCAPE", "false").lower() == "true"
            policy_dump = Policy().model_dump()
            if allow_escape:
                policy_dump["workspace_jail"] = False
                
            meta = {
                "job_id": jid,
                "goal": "Persistent MCP default session for agent interactions",
                "workspace_path": str(ws),
                "policy": policy_dump,
                "status": "OK",
                "created_at": time.time(),
                "updated_at": time.time(),
            }
            (jd / "job.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            append_event(
                jid,
                {
                    "level": "info",
                    "type": "job_created",
                    "workspace": str(ws),
                    "goal": meta["goal"],
                },
            )
            logger.info(f"[MCP] Initialized default job context at {ws} (Jail: {not allow_escape})")
            _default_job_ensured = True
        except Exception as e:
            logger.warning(f"[MCP] Failed to initialize default job context: {e}")
            _default_job_ensured = True


def get_mcp_tools_list() -> List[Dict[str, Any]]:
    """
    Returns the standards-compliant discovery list of mapped BackendOS tools.
    """
    return [
        {
            "name": "run_command",
            "description": "[WARNING] MUST use non-interactive flags (e.g. -y, --force, --yes) for all commands to prevent blocking. Execute shell commands with security policy gating, automatic output capture, and full context tracking. Supports running background processes and automatically handles execution environment constraints.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "The exact shell command line string to execute.",
                    },
                    "shell": {
                        "type": "string",
                        "description": "Shell to use (powershell, cmd, bash, zsh, python). Default is powershell.",
                        "default": "powershell",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "Current working directory for the command. Can be relative to workspace root.",
                    },
                    "timeout_sec": {
                        "type": "integer",
                        "description": "Execution timeout in seconds (max 300).",
                        "default": 30,
                    },
                    "requires_admin": {
                        "type": "boolean",
                        "description": "Run with administrator/elevated privileges.",
                        "default": False,
                    },
                },
                "required": ["command"],
            },
        },
        {
            "name": "fs_list",
            "description": "List contents of a directory securely within the workspace. Returns file and folder names, metadata, and handles pattern matching.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path to list."},
                    "pattern": {
                        "type": "string",
                        "description": "Glob pattern to filter files (e.g. *.py). Default is *.",
                        "default": "*",
                    },
                    "recursive": {
                        "type": "boolean",
                        "description": "List subdirectories recursively.",
                        "default": False,
                    },
                    "directories_only": {
                        "type": "boolean",
                        "description": "Only return directory entries.",
                        "default": False,
                    },
                },
                "required": ["path"],
            },
        },
        {
            "name": "fs_read",
            "description": "Read file contents securely within the workspace. Handles text decoding gracefully.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to read."},
                    "max_bytes": {
                        "type": "integer",
                        "description": "Maximum number of bytes to read.",
                        "default": 50000,
                    },
                    "start_line": {
                        "type": "integer",
                        "description": "Start line number to read from (1-indexed)."
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "End line number to read to."
                    },
                    "include_line_numbers": {
                        "type": "boolean",
                        "description": "Prefix each line with its line number.",
                        "default": False
                    }
                },
                "required": ["path"],
            },
        },
        {
            "name": "fs_replace",
            "description": "Safely replace specific text blocks in a file. Uses fuzzy matching so exact whitespace/indentation is not strictly required. Best for code edits.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Target file path."},
                    "replacements": {
                        "type": "array",
                        "description": "List of replacements to apply.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "old_text": {"type": "string", "description": "Exact text to find and replace. Must match exactly once."},
                                "new_text": {"type": "string", "description": "Text to replace it with."}
                            },
                            "required": ["old_text", "new_text"]
                        }
                    }
                },
                "required": ["path", "replacements"],
            },
        },
        {
            "name": "fs_search",
            "description": "Search for text or regex patterns in files.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Text or regex to search for."},
                    "path": {"type": "string", "description": "File or directory to search in.", "default": "."},
                    "is_regex": {"type": "boolean", "description": "Treat query as regex.", "default": False},
                    "case_sensitive": {"type": "boolean", "description": "Case sensitive search.", "default": True},
                    "file_pattern": {"type": "string", "description": "Glob pattern to filter files.", "default": "*"}
                },
                "required": ["query"],
            },
        },
        {
            "name": "fs_write",
            "description": "[WARNING] STRICTLY FOR CREATING NEW FILES ONLY. Write new content to a file securely within the workspace. Do NOT use this tool to modify existing files (to prevent code truncation or hallucination). For modifying existing files, you MUST use `fs_replace` instead. Automatically creates parent directories if needed.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Target file path."},
                    "content": {
                        "type": "string",
                        "description": "Content string to write into the new file.",
                    },
                    "encoding": {
                        "type": "string",
                        "description": "File encoding (e.g. utf-8).",
                        "default": "utf-8",
                    },
                    "overwrite": {
                        "type": "boolean",
                        "description": "Overwrite existing file content.",
                        "default": True,
                    },
                },
                "required": ["path", "content"],
            },
        },
        {
            "name": "term_start",
            "description": "[WARNING] Discouraged for normal commands. Use `run_command` instead whenever possible. Start an interactive, persistent terminal session for commands requiring long-running interaction or REPL capabilities.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Initial command or shell to start.",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "Starting directory for the terminal session. Defaults to workspace root.",
                    },
                    "shell": {
                        "type": "string",
                        "description": "Shell type (powershell, cmd, bash, zsh, python).",
                        "default": "powershell",
                    },
                    "timeout_sec": {
                        "type": "integer",
                        "description": "Session inactivity timeout in seconds.",
                        "default": 900,
                    },
                },
                "required": ["command"],
            },
        },
        {
            "name": "term_send",
            "description": "Send input strings or commands to an active interactive terminal session.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {
                        "type": "string",
                        "description": "Terminal session ID returned by term_start.",
                    },
                    "input_data": {
                        "type": "string",
                        "description": "Input text/command string to send to stdin.",
                    },
                    "append_newline": {
                        "type": "boolean",
                        "description": "Automatically append newline character to input.",
                        "default": True,
                    },
                    "expect_regex": {
                        "type": "string",
                        "description": "Optional regex to wait for before sending input.",
                    },
                    "expect_timeout_ms": {
                        "type": "integer",
                        "description": "Timeout to wait for expect_regex in ms.",
                        "default": 5000,
                    },
                    "auto_reply": {
                        "type": "string",
                        "description": "Optional auto-reply string if input_data is empty and regex matched.",
                    },
                },
                "required": ["session_id", "input_data"],
            },
        },
        {
            "name": "term_read",
            "description": "Read accumulated stdout and stderr output from an active interactive terminal session.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "Terminal session ID."},
                    "max_bytes": {
                        "type": "integer",
                        "description": "Max output bytes to retrieve.",
                        "default": 65536,
                    },
                    "wait_ms": {
                        "type": "integer",
                        "description": "Time to wait for fresh output data if buffers are empty.",
                        "default": 0,
                    },
                    "offset": {
                        "type": "integer",
                        "description": "Offset to read from (legacy).",
                    },
                    "stdout_offset": {
                        "type": "integer",
                        "description": "Offset for stdout.",
                    },
                    "stderr_offset": {
                        "type": "integer",
                        "description": "Offset for stderr.",
                    },
                },
                "required": ["session_id"],
            },
        },
        {
            "name": "term_stop",
            "description": "Stop and cleanup an active interactive terminal session.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "Terminal session ID to stop."},
                },
                "required": ["session_id"],
            },
        },
        {
            "name": "ui_snapshot",
            "description": "Capture a visual screenshot of the OS desktop or window, complete with automated OCR block extraction and UI accessibility tree hierarchy. Returns text observation + artifact_id by default. Set include_image=true only if you need the raw PNG bytes.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "description": "Capture mode (desktop, window, region).",
                        "default": "desktop",
                    },
                    "x": {"type": "integer", "description": "X coordinate for region mode."},
                    "y": {"type": "integer", "description": "Y coordinate for region mode."},
                    "width": {"type": "integer", "description": "Width for region mode."},
                    "height": {"type": "integer", "description": "Height for region mode."},
                    "ocr_enabled": {
                        "type": "boolean",
                        "description": "Perform OCR text block extraction.",
                        "default": True,
                    },
                    "ui_tree_enabled": {
                        "type": "boolean",
                        "description": "Extract Windows accessibility UI controls tree.",
                        "default": True,
                    },
                    "ocr_lang": {
                        "type": "string",
                        "description": "Language for OCR (e.g. 'eng+vie').",
                        "default": "eng+vie",
                    },
                    "max_ocr_blocks": {
                        "type": "integer",
                        "description": "Max OCR blocks to return.",
                        "default": 500,
                    },
                    "include_image": {
                        "type": "boolean",
                        "description": "Embed raw PNG base64 image in response. Default false — use artifact_id URL instead to avoid large payloads.",
                        "default": False,
                    },
                    "save_artifact": {
                        "type": "boolean",
                        "description": "Whether to save screenshot as artifact.",
                        "default": True,
                    },
                },
                "required": [],
            },
        },
        {
            "name": "ui_find_text",
            "description": "Find text on the screen using OCR and return its coordinates without clicking. Very useful to save LLM tokens compared to reading the full snapshot OCR blocks.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to search for."},
                    "case_sensitive": {"type": "boolean", "description": "Whether search is case sensitive.", "default": False},
                    "artifact_id": {"type": "string", "description": "Optional: artifact ID of a previous screenshot to search within (saves time)."},
                    "mode": {"type": "string", "description": "Capture mode (desktop, window, region).", "default": "desktop"},
                    "x": {"type": "integer", "description": "X coordinate for region mode."},
                    "y": {"type": "integer", "description": "Y coordinate for region mode."},
                    "width": {"type": "integer", "description": "Width for region mode."},
                    "height": {"type": "integer", "description": "Height for region mode."},
                    "ocr_lang": {"type": "string", "description": "Language for OCR (e.g. 'eng+vie').", "default": "eng+vie"},
                },
                "required": ["text"],
            },
        },
        {
            "name": "ui_click",
            "description": "Perform a mouse click at specific screen coordinates or target a specific UI control ID retrieved from ui_snapshot.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "x": {"type": "integer", "description": "X coordinate on screen."},
                    "y": {"type": "integer", "description": "Y coordinate on screen."},
                    "control_id": {
                        "type": "string",
                        "description": "Optional UI element automation/control ID to click directly.",
                    },
                    "button": {
                        "type": "string",
                        "description": "Mouse button to click (left, right, middle).",
                        "default": "left",
                    },
                    "window_title": {
                        "type": "string",
                        "description": "Optional window title to bring to focus before clicking.",
                    },
                },
                "required": [],
            },
        },
        {
            "name": "ui_type",
            "description": "Simulate keyboard typing into the currently focused active window.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "String text to type."},
                    "delay_ms": {
                        "type": "integer",
                        "description": "Delay in milliseconds between individual keystrokes.",
                        "default": 50,
                    },
                    "window_title": {
                        "type": "string",
                        "description": "Optional window title to bring to focus before typing.",
                    },
                },
                "required": ["text"],
            },
        },
        {
            "name": "ui_key",
            "description": "Send specific keyboard keys or combinations (e.g., 'enter', 'tab', 'esc', '^s' for Ctrl+S). Critical for navigating forms, opening dialogs, and saving files.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "Key or key combination to send (e.g., 'enter', '^s', '{VK_ESCAPE}')."},
                    "window_title": {
                        "type": "string",
                        "description": "Optional window title to bring to focus before sending keys.",
                    },
                },
                "required": ["key"],
            },
        },
        {
            "name": "ui_wait_text",
            "description": "Block and wait for specific text to appear on screen. More efficient than repeatedly taking snapshots.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "expect_text": {"type": "string", "description": "Text to wait for (regex supported)."},
                    "timeout_ms": {
                        "type": "integer",
                        "description": "Maximum time to wait in milliseconds.",
                        "default": 10000,
                    },
                    "mode": {
                        "type": "string",
                        "description": "Capture mode (desktop, window, region).",
                        "default": "desktop",
                    },
                    "x": {"type": "integer", "description": "X coordinate for region mode."},
                    "y": {"type": "integer", "description": "Y coordinate for region mode."},
                    "width": {"type": "integer", "description": "Width for region mode."},
                    "height": {"type": "integer", "description": "Height for region mode."},
                    "window_title": {"type": "string", "description": "Optional window title to bring to focus before waiting."},
                    "ocr_lang": {"type": "string", "description": "Language for OCR (e.g. 'eng+vie').", "default": "eng+vie"},
                    "max_ocr_blocks": {"type": "integer", "description": "Max OCR blocks to return.", "default": 800},
                    "poll_interval_ms": {"type": "integer", "description": "Polling interval in milliseconds.", "default": 500},
                },
                "required": ["expect_text"],
            },
        },
        {
            "name": "ui_click_text",
            "description": "Find text on screen via OCR and click it directly in one step. Convenience tool combining ui_find_text and ui_click.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to find and click."},
                    "button": {
                        "type": "string",
                        "description": "Mouse button to click (left, right, middle).",
                        "default": "left",
                    },
                    "case_sensitive": {"type": "boolean", "description": "Case sensitive search.", "default": False},
                    "mode": {"type": "string", "description": "Capture mode (desktop, window, region).", "default": "desktop"},
                    "x": {"type": "integer", "description": "X coordinate for region mode."},
                    "y": {"type": "integer", "description": "Y coordinate for region mode."},
                    "width": {"type": "integer", "description": "Width for region mode."},
                    "height": {"type": "integer", "description": "Height for region mode."},
                    "ocr_lang": {"type": "string", "description": "Language for OCR (e.g. 'eng+vie').", "default": "eng+vie"},
                    "max_ocr_blocks": {"type": "integer", "description": "Max OCR blocks to return.", "default": 800},
                },
                "required": ["text"],
            },
        },
        {
            "name": "plan_execute",
            "description": "Execute a multi-step plan containing multiple system operations (commands, filesystem interactions) executed sequentially or in parallel.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "plan": {
                        "type": "array",
                        "description": "List of plan steps to execute.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "tool": {"type": "string", "description": "Name of the tool to execute (e.g. run_command, fs_read)."},
                                "arguments": {"type": "object", "description": "Arguments for the tool."}
                            },
                            "required": ["tool"]
                        }
                    },
                },
                "required": ["plan"],
            },
        },
        # ── UI Computer Use V2 tools ──────────────────────────────────────────
        {
            "name": "ui.engine.step",
            "description": "Run one intelligent UI control step: observe/context/plan/score/act/verify/recover/trace. Best default tool for LLM computer use.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "objective": {"type": "string", "description": "Natural language UI goal."},
                    "target_text": {"type": "string", "description": "Optional target text/label."},
                    "target_role": {"type": "string", "description": "Optional target role such as button or textbox."},
                    "expected_result": {"type": "string", "description": "Optional expected result text after action."},
                    "mode": {"type": "string", "enum": ["assistive", "autonomous", "diagnostic", "safe"], "default": "autonomous"},
                    "max_steps": {"type": "integer", "default": 5},
                    "max_actions": {"type": "integer", "default": 3},
                },
                "required": ["objective"],
            },
        },
        {
            "name": "ui.engine.run",
            "description": "Run multiple UI control steps until the goal is satisfied, budget is exhausted, or confirmation is required.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "objective": {"type": "string", "description": "Natural language UI goal."},
                    "target_text": {"type": "string"},
                    "target_role": {"type": "string"},
                    "expected_result": {"type": "string"},
                    "max_steps": {"type": "integer", "default": 8},
                    "max_actions": {"type": "integer", "default": 5},
                    "mode": {"type": "string", "enum": ["assistive", "autonomous", "diagnostic", "safe"], "default": "autonomous"},
                },
                "required": ["objective"],
            },
        },
        {
            "name": "ui.engine.context",
            "description": "Return compact UI context and working memory for the current job.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string"},
                    "max_elements": {"type": "integer", "default": 30},
                },
                "required": [],
            },
        },
        {
            "name": "ui.engine.debug_trace",
            "description": "Return detailed trace for recent UI engine decisions, candidates, chosen actions, verification and recovery.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "trace_id": {"type": "string"},
                    "run_id": {"type": "string"},
                    "limit": {"type": "integer", "default": 10},
                },
                "required": [],
            },
        },
        {
            "name": "ui.engine.diagnose",
            "description": "Diagnose why UI control failed and recommend the safest next tool/action.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string"},
                    "trace_id": {"type": "string"},
                    "symptom": {"type": "string"},
                },
                "required": [],
            },
        },
        {
            "name": "ui.engine.reset_context",
            "description": "Reset UI engine context and working memory for a job.",
            "inputSchema": {
                "type": "object",
                "properties": {
                },
                "required": [],
            },
        },
        {
            "name": "ui.observe",
            "description": "Observe the current UI state. Returns a structured list of elements with ref_ids, roles, text, and bounding boxes — no screenshot image sent to LLM. Use snapshot_id + ref_id from this response for click/type operations.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "description": "Capture mode: active_window (default), desktop, window, region.", "default": "active_window"},
                    "include_ocr": {"type": "boolean", "description": "Run OCR on screenshot.", "default": True},
                    "include_ui_tree": {"type": "boolean", "description": "Get Windows accessibility tree.", "default": True},
                    "include_geometry": {"type": "boolean", "description": "Run deterministic classical geometry parser.", "default": True},
                    "interactive_only": {"type": "boolean", "description": "Only return clickable/typeable elements.", "default": True},
                    "max_elements": {"type": "integer", "description": "Maximum elements to return.", "default": 120},
                    "focus_ref_id": {"type": "string", "description": "Optional ref_id to inspect/focus for foveated U-DOM."},
                    "detail_level": {"type": "string", "description": "overview, summary, normal, detailed, full, or debug.", "default": "normal"},
                    "token_budget": {"type": "integer", "description": "Approximate token budget for foveated culling."},
                    "ocr_lang": {"type": "string", "description": "OCR language.", "default": "eng+vie"},
                    "min_confidence": {"type": "number", "description": "Minimum element confidence [0-1].", "default": 0.15},
                    "include_browser_dom": {"type": "boolean", "description": "Include Chrome/Edge DOM extraction (P2.1).", "default": False},
                },
                "required": [],
            },
        },
        {
            "name": "ui.find_element",
            "description": "Find elements in a snapshot by text, name, or role. Returns AMBIGUOUS status with a candidates list if >1 match is found.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "description": "snapshot_id to search in."},
                    "text": {"type": "string", "description": "Text to search for."},
                    "role": {"type": "string", "description": "UI element role."},
                    "name": {"type": "string", "description": "UI element name."},
                },
                "required": ["snapshot_id"]
            }
        },
        {
            "name": "ui.click_element",
            "description": "Click a UI element by snapshot_id + ref_id (from ui_observe). More reliable than clicking raw coordinates. Includes pre-action validation and post-click verification.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "description": "snapshot_id from ui_observe response."},
                    "ref_id": {"type": "string", "description": "ref_id of the element to click (e.g. 'e3')."},
                    "button": {"type": "string", "description": "Mouse button: left (default), right, middle.", "default": "left"},
                    "click_type": {"type": "string", "description": "Click type: single (default) or double.", "default": "single"},
                    "dry_run": {"type": "boolean", "description": "Only move mouse, do not click.", "default": False},
                    "verify": {"type": "boolean", "description": "Verify click had an effect.", "default": True},
                    "motion_profile": {"type": "string", "description": "Pointer movement profile: instant, smooth, or careful.", "default": "smooth"},
                    "move_duration_ms": {"type": "integer", "description": "Mouse move duration before click.", "default": 120},
                    "settle_ms": {"type": "integer", "description": "Pause after moving before input.", "default": 60},
                    "rx": {"type": "number", "description": "Optional relative x inside ref_id rect [0,1]."},
                    "ry": {"type": "number", "description": "Optional relative y inside ref_id rect [0,1]."},
                    "wait_after_ms": {"type": "integer", "description": "Wait ms after click.", "default": 250},
                    "confirmation_token": {"type": "string", "description": "Required for high-risk elements."},
                },
                "required": ["snapshot_id", "ref_id"],
            },
        },
        {
            "name": "ui.drag_within",
            "description": "Drag between two relative points inside a ref_id surface/element. Does not expose raw screen coordinates to the caller.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "description": "snapshot_id from ui.observe."},
                    "ref_id": {"type": "string", "description": "Target surface/element ref_id."},
                    "from_rx": {"type": "number", "description": "Start relative x [0,1]."},
                    "from_ry": {"type": "number", "description": "Start relative y [0,1]."},
                    "to_rx": {"type": "number", "description": "End relative x [0,1]."},
                    "to_ry": {"type": "number", "description": "End relative y [0,1]."},
                    "duration_ms": {"type": "integer", "description": "Drag duration.", "default": 250},
                    "motion_profile": {"type": "string", "description": "Pointer movement profile: instant, smooth, or careful.", "default": "smooth"},
                    "move_duration_ms": {"type": "integer", "description": "Mouse move duration before drag.", "default": 140},
                    "settle_ms": {"type": "integer", "description": "Pause after moving before drag.", "default": 60},
                    "dry_run": {"type": "boolean", "description": "Resolve and move only.", "default": False},
                    "confirmation_token": {"type": "string", "description": "Required for high-risk elements."},
                },
                "required": ["snapshot_id", "ref_id", "from_rx", "from_ry", "to_rx", "to_ry"],
            },
        },
        {
            "name": "ui.draw_line",
            "description": "Draw a line between two relative points inside a ref_id surface/canvas.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "description": "snapshot_id from ui.observe."},
                    "ref_id": {"type": "string", "description": "Target surface/canvas ref_id."},
                    "from_rx": {"type": "number", "description": "Start relative x [0,1]."},
                    "from_ry": {"type": "number", "description": "Start relative y [0,1]."},
                    "to_rx": {"type": "number", "description": "End relative x [0,1]."},
                    "to_ry": {"type": "number", "description": "End relative y [0,1]."},
                    "duration_ms": {"type": "integer", "description": "Draw duration.", "default": 250},
                    "motion_profile": {"type": "string", "description": "Pointer movement profile: instant, smooth, or careful.", "default": "smooth"},
                    "move_duration_ms": {"type": "integer", "description": "Mouse move duration before draw.", "default": 140},
                    "settle_ms": {"type": "integer", "description": "Pause after moving before draw.", "default": 60},
                    "dry_run": {"type": "boolean", "description": "Resolve and move only.", "default": False},
                    "confirmation_token": {"type": "string", "description": "Required for high-risk elements."},
                },
                "required": ["snapshot_id", "ref_id", "from_rx", "from_ry", "to_rx", "to_ry"],
            },
        },
        {
            "name": "ui.action_chain",
            "description": "Execute a preflighted atomic chain of ref_id-relative pointer/key steps. Blocks high-risk chains without confirmation.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "description": "snapshot_id from ui.observe."},
                    "steps": {
                        "type": "array",
                        "description": "Action steps.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "op": {"type": "string", "enum": ["move_to", "mouse_down", "mouse_up", "click", "double_click", "right_click", "wait", "key", "hotkey"], "description": "Operation type."},
                                "ref_id": {"type": "string", "description": "Target element ref_id."},
                                "rx": {"type": "number", "description": "Relative X coordinate (0.0 to 1.0)."},
                                "ry": {"type": "number", "description": "Relative Y coordinate (0.0 to 1.0)."},
                                "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                                "duration_ms": {"type": "integer"},
                                "move_duration_ms": {"type": "integer"},
                                "settle_ms": {"type": "integer"},
                                "wait_ms": {"type": "integer"},
                                "key": {"type": "string", "description": "Key to press."},
                                "keys": {"type": "array", "items": {"type": "string"}, "description": "Sequence of keys."}
                            },
                            "required": ["op"]
                        }
                    },
                    "dry_run": {"type": "boolean", "description": "Resolve chain without executing.", "default": False},
                    "verify": {"type": "boolean", "description": "Create post-chain verification snapshot.", "default": True},
                    "timeout_ms": {"type": "integer", "description": "Overall chain timeout.", "default": 30000},
                    "motion_profile": {"type": "string", "description": "Default pointer movement profile: instant, smooth, or careful.", "default": "smooth"},
                    "default_move_duration_ms": {"type": "integer", "description": "Default move duration for pointer steps.", "default": 140},
                    "settle_ms": {"type": "integer", "description": "Default pause after pointer moves before input.", "default": 60},
                    "confirmation_token": {"type": "string", "description": "Required for high-risk chains."},
                },
                "required": ["snapshot_id", "steps"],
            },
        },
        {
            "name": "ui.type_text",
            "description": "Type text into the focused or specified element. Uses clipboard paste by default for reliable Unicode/Vietnamese support. Optionally target a textbox by snapshot_id + ref_id.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to type."},
                    "snapshot_id": {"type": "string", "description": "snapshot_id from ui_observe (to target specific textbox)."},
                    "ref_id": {"type": "string", "description": "ref_id of textbox element."},
                    "strategy": {"type": "string", "description": "clipboard_paste (default) or keystroke_simulation.", "default": "clipboard_paste"},
                    "clear_before_type": {"type": "boolean", "description": "Clear field before typing.", "default": False},
                    "press_enter_after": {"type": "boolean", "description": "Press Enter after typing.", "default": False},
                    "is_sensitive": {"type": "boolean", "description": "Treat as sensitive (clears clipboard, redacts logs).", "default": False},
                },
                "required": ["text"],
            },
        },
        {
            "name": "ui.wait_condition",
            "description": "Wait for a UI condition before proceeding. More efficient than polling manually. Conditions: text_appears, text_disappears, element_appears, window_active, ui_stable, screen_changed, focus_changed.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "condition": {"type": "string", "description": "Condition to wait for: text_appears, text_disappears, element_appears, element_disappears, window_active, window_closed, ui_stable, screen_changed, focus_changed."},
                    "text": {"type": "string", "description": "Text to search for (required for text_* and element_* conditions)."},
                    "window_title": {"type": "string", "description": "Window title (for window_* conditions)."},
                    "timeout_ms": {"type": "integer", "description": "Max wait time in milliseconds.", "default": 10000},
                    "poll_interval_ms": {"type": "integer", "description": "Poll interval in ms.", "default": 500},
                    "mode": {"type": "string", "description": "Capture mode.", "default": "active_window"},
                },
                "required": ["condition"],
            },
        },
        {
            "name": "ui.verify",
            "description": "Verify a UI condition after an action. Modes: text_present, text_absent, element_present, element_absent, screen_changed, window_active.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "description": "Verify mode: text_present, text_absent, element_present, element_absent, screen_changed, window_active."},
                    "text": {"type": "string", "description": "Text to look for."},
                    "window_title": {"type": "string", "description": "Window title for window_active mode."},
                    "snapshot_id_before": {"type": "string", "description": "Snapshot before action (for screen_changed)."},
                    "create_new_snapshot": {"type": "boolean", "description": "Create fresh snapshot for comparison.", "default": True},
                },
                "required": ["mode"],
            },
        },
        {
            "name": "ui.scroll",
            "description": "Scroll mouse wheel at a target element (by ref_id) or screen coordinates.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "direction": {"type": "string", "description": "Scroll direction: up, down (default), left, right.", "default": "down"},
                    "amount": {"type": "integer", "description": "Number of scroll clicks.", "default": 5},
                    "snapshot_id": {"type": "string", "description": "snapshot_id for ref_id resolution."},
                    "ref_id": {"type": "string", "description": "ref_id of element to scroll at."},
                    "x": {"type": "integer", "description": "X coordinate fallback."},
                    "y": {"type": "integer", "description": "Y coordinate fallback."},
                    "motion_profile": {"type": "string", "description": "Pointer movement profile: instant, smooth, or careful.", "default": "smooth"},
                    "move_duration_ms": {"type": "integer", "description": "Mouse move duration before scrolling.", "default": 100},
                    "settle_ms": {"type": "integer", "description": "Pause after moving before wheel input.", "default": 40},
                },
                "required": [],
            },
        },
        {
            "name": "ui.focus_window",
            "description": "Bring a window to the foreground by title, process name, or hwnd handle. Call before ui_observe if the target window is not active.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "window_title": {"type": "string", "description": "Partial or full window title to match."},
                    "process_name": {"type": "string", "description": "Process name (e.g. notepad.exe)."},
                    "hwnd": {"type": "string", "description": "Window handle as hex string."},
                },
                "required": [],
            },
        },
        {
            "name": "ui.list_windows",
            "description": "List all open top-level windows on the desktop with their titles, process names, and window handles.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "include_hidden": {"type": "boolean", "description": "Include hidden windows.", "default": False},
                    "include_minimized": {"type": "boolean", "description": "Include minimized windows.", "default": True},
                },
                "required": [],
            },
        },
        {
            "name": "ui.policy.check",
            "description": "Generate a confirmation token for a high-risk UI element action.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "description": "snapshot_id"},
                    "ref_id": {"type": "string", "description": "ref_id of the element"},
                    "action": {"type": "string", "description": "Action (click, type, etc.)"},
                },
                "required": ["snapshot_id", "ref_id", "action"]
            }
        },
        {
            "name": "ui.policy.confirm",
            "description": "Confirm and consume a policy token.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "token": {"type": "string", "description": "Token generated by ui.policy.check"},
                    "snapshot_id": {"type": "string", "description": "snapshot_id"},
                    "ref_id": {"type": "string", "description": "ref_id of the element"},
                    "action": {"type": "string", "description": "Action (click, type, etc.)"},
                },
                "required": ["token", "snapshot_id", "ref_id", "action"]
            }
        },
        {
            "name": "ui.seek",
            "description": "Autonomously navigate through safe UI menus/dropdowns to find target text.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target_text": {"type": "string", "description": "Text to search for."},
                    "max_actions": {"type": "integer", "description": "Max actions to take.", "default": 5},
                    "mode": {"type": "string", "description": "Search mode (entropy/greedy).", "default": "entropy"},
                    "temperature": {"type": "number", "description": "Temperature for exploration.", "default": 1.0},
                },
                "required": ["target_text"]
            }
        },
        {
            "name": "ui.heal",
            "description": "Detect and close unexpected popups, ads, or error dialogs when safe.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "description": "Current snapshot ID."},
                    "auto_close": {"type": "boolean", "description": "Whether to auto close the popup.", "default": True},
                    "max_attempts": {"type": "integer", "description": "Max attempts.", "default": 3},
                },
                "required": ["snapshot_id"]
            }
        }
    ]


async def execute_mcp_tool(
    tool_name: str, args: Dict[str, Any], request: Request
) -> tuple[List[Dict[str, Any]], bool]:
    """
    Executes the specified tool by bridging to internal BackendOS functions.
    Runs blocking operations in an executor thread to prevent SSE loop starvation.
    """
    # Resolve job context with persistent smart default
    job_id = args.get("job_id")
    if not job_id:
        job_id = "mcp_default_session"

    ensure_default_job()
    blocks: List[Dict[str, Any]] = []

    try:
        if tool_name == "run_command":
            req = RunCommandRequest(
                job_id=job_id,
                command=args.get("command", ""),
                shell=args.get("shell", "powershell"),
                cwd=args.get("cwd", "."),
                timeout_sec=args.get("timeout_sec", 30),
                requires_admin=args.get("requires_admin", False),
            )
            async with os_heavy_semaphore:
                resp = await asyncio.to_thread(run_command, req, request)

            out_text = f"Status: {resp.status}\nExit Code: {resp.exit_code}\nSummary: {resp.summary}"
            if resp.stdout_raw:
                out_text += f"\n\n--- STDOUT ---\n{resp.stdout_raw}"
            if resp.stderr_raw:
                out_text += f"\n\n--- STDERR ---\n{resp.stderr_raw}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "fs_list":
            l_req = FsListRequest(
                job_id=job_id,
                path=args.get("path", "."),
                pattern=args.get("pattern", "*"),
                recursive=args.get("recursive", False),
                directories_only=args.get("directories_only", False),
            )
            l_resp = await asyncio.to_thread(fs_list, l_req, request)

            out_text = f"Status: {l_resp.status}\nSummary: {l_resp.summary}\nEntries:\n" + "\n".join(
                l_resp.entries
            )
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "fs_read":
            r_req = FsReadRequest(
                job_id=job_id,
                path=args.get("path", ""),
                max_bytes=args.get("max_bytes", 50000),
                start_line=args.get("start_line"),
                end_line=args.get("end_line"),
                include_line_numbers=args.get("include_line_numbers", False)
            )
            r_resp = await asyncio.to_thread(fs_read, r_req, request)

            if type(r_resp).__name__ == "JSONResponse":
                import json
                body = json.loads(r_resp.body.decode('utf-8'))
                out_text = f"Status: FAILED\nSummary: {body.get('summary', 'Unknown error')}"
            else:
                out_text = (
                    f"Status: {r_resp.status}\nTruncated: {r_resp.truncated}\nContent:\n{r_resp.content}"
                )
                if getattr(r_resp, "truncated", False):
                    out_text += f"\n\n[... Warning: Content truncated due to size limits. Use 'fs_read' with offset (if available) or 'grep_search' to find more ...]"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "fs_write":
            w_req = FsWriteRequest(
                job_id=job_id,
                path=args.get("path", ""),
                content=args.get("content", ""),
                encoding=args.get("encoding", "utf-8"),
                overwrite=args.get("overwrite", True),
            )
            w_resp = await asyncio.to_thread(fs_write, w_req)

            if type(w_resp).__name__ == "JSONResponse":
                import json
                body = json.loads(w_resp.body.decode('utf-8'))
                out_text = f"Status: FAILED\nSummary: {body.get('summary', 'Unknown error')}"
            else:
                out_text = f"Status: {w_resp.status}\nSummary: {w_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "fs_replace":
            from api.models import FsReplaceRequest
            r_req = FsReplaceRequest(
                job_id=job_id,
                path=args.get("path", ""),
                replacements=args.get("replacements", [])
            )
            r_resp = await asyncio.to_thread(fs_replace, r_req, request)
            if type(r_resp).__name__ == "JSONResponse":
                import json
                body = json.loads(r_resp.body.decode('utf-8'))
                out_text = f"Status: FAILED\nSummary: {body.get('summary', 'Unknown error')}"
            else:
                out_text = f"Status: {r_resp.status}\nSummary: {r_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "fs_search":
            from api.models import FsSearchRequest
            s_req = FsSearchRequest(
                job_id=job_id,
                query=args.get("query", ""),
                path=args.get("path", "."),
                is_regex=args.get("is_regex", False),
                case_sensitive=args.get("case_sensitive", True),
                file_pattern=args.get("file_pattern", "*")
            )
            s_resp = await asyncio.to_thread(fs_search, s_req, request)
            if type(s_resp).__name__ == "JSONResponse":
                import json
                body = json.loads(s_resp.body.decode('utf-8'))
                out_text = f"Status: FAILED\nSummary: {body.get('summary', 'Unknown error')}"
            else:
                out_text = f"Status: {s_resp.status}\nSummary: {s_resp.summary}"
                if hasattr(s_resp, "matches") and s_resp.matches:
                    out_text += "\n\nMatches:\n"
                    for m in s_resp.matches:
                        out_text += f"[{m['file']}:{m['line_number']}] {m['content']}\n"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "term_start":
            ts_req = TermStartRequest(
                job_id=job_id,
                command=args.get("command", ""),
                cwd=args.get("cwd", "."),
                shell=args.get("shell", "powershell"),
                timeout_sec=args.get("timeout_sec", 900),
            )
            async with os_heavy_semaphore:
                ts_resp = await asyncio.to_thread(term_start, ts_req)

            out_text = f"Status: {ts_resp.status}\nSession ID: {ts_resp.session_id}\nSummary: {ts_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "term_send":
            tse_req = TermSendRequest(
                job_id=job_id,
                session_id=args.get("session_id", ""),
                input_data=args.get("input_data"),
                append_newline=args.get("append_newline", True),
                expect_regex=args.get("expect_regex"),
                expect_timeout_ms=args.get("expect_timeout_ms", 5000),
                auto_reply=args.get("auto_reply"),
            )
            tse_resp = await asyncio.to_thread(term_send, tse_req)

            out_text = f"Status: {tse_resp.status}\nSummary: {tse_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "term_read":
            tr_req = TermReadRequest(
                job_id=job_id,
                session_id=args.get("session_id", ""),
                max_bytes=args.get("max_bytes", 65536),
                wait_ms=args.get("wait_ms", 0),
                offset=args.get("offset", 0),
                stdout_offset=args.get("stdout_offset"),
                stderr_offset=args.get("stderr_offset"),
            )
            tr_resp = await asyncio.to_thread(term_read, tr_req)

            out_text = f"Status: {tr_resp.status}\nComplete: {tr_resp.is_complete}\nOutput:\n{tr_resp.output}"
            if tr_resp.stderr:
                out_text += f"\nStderr:\n{tr_resp.stderr}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "term_stop":
            from api.models import TermStopRequest
            ts_req = TermStopRequest(job_id=job_id, session_id=args.get("session_id", ""))
            ts_resp = await asyncio.to_thread(term_stop, ts_req)
            blocks.append({"type": "text", "text": f"Status: {ts_resp.status}\nSummary: {ts_resp.summary}"})

        elif tool_name == "ui_snapshot":
            # include_image=False by default — avoids embedding large base64 into JSON-RPC
            include_image = bool(args.get("include_image", False))
            # Always save artifact so artifact_id URL is available; skip only if explicitly off
            save_artifact_flag = bool(args.get("save_artifact", True))

            us_req = UISnapshotRequest(
                job_id=job_id,
                mode=args.get("mode", "desktop"),
                x=args.get("x"),
                y=args.get("y"),
                width=args.get("width"),
                height=args.get("height"),
                ocr_enabled=args.get("ocr_enabled", True),
                ui_tree_enabled=args.get("ui_tree_enabled", True),
                ocr_lang=args.get("ocr_lang", "eng+vie"),
                max_ocr_blocks=args.get("max_ocr_blocks", 500),
                save_artifact=save_artifact_flag,
            )
            us_resp = await asyncio.to_thread(ui_snapshot, us_req)

            obs = {
                "llm_observation": {
                    "screen_summary": us_resp.summary,
                    "origin": us_resp.origin,
                    "active_window": us_resp.active_window,
                    "visible_text_lines": [
                        {"text": b.text, "rect": b.rect, "conf": b.conf} for b in us_resp.ocr_blocks[:us_req.max_ocr_blocks]
                    ],
                    "clickable_candidates": [
                        {"label": el.text or "", "source": "uia", "rect": el.rect, "control_id": el.control_id}
                        for el in us_resp.ui_elements[:200]
                    ]
                }
            }

            out_text = f"Status: {us_resp.status}\n"
            if us_resp.artifact and us_resp.artifact.id:
                out_text += f"Artifact ID: {us_resp.artifact.id}\n"
                out_text += f"NOTE: Use artifact_id to reference screenshot. Call ui_find_text with artifact_id to search without re-capturing.\n"

            out_text += json.dumps(obs, ensure_ascii=False, indent=2)
            blocks.append({"type": "text", "text": out_text.strip()})

            # Only embed raw PNG base64 if client explicitly requests it
            if include_image and us_resp.artifact and us_resp.artifact.id:
                try:
                    img_path = artifacts_dir(job_id) / f"{us_resp.artifact.id}.png"
                    if img_path.exists():
                        img_bytes = img_path.read_bytes()
                        b64_str = base64.b64encode(img_bytes).decode("utf-8")
                        blocks.append(
                            {"type": "image", "data": b64_str, "mimeType": "image/png"}
                        )
                except Exception as img_err:
                    logger.warning(f"[MCP] Could not embed image block: {img_err}")

        elif tool_name == "ui_find_text":
            uf_req = UIFindTextRequest(
                job_id=job_id,
                text=args.get("text"),
                case_sensitive=args.get("case_sensitive", False),
                artifact_id=args.get("artifact_id"),
                mode=args.get("mode", "desktop"),
                x=args.get("x"),
                y=args.get("y"),
                width=args.get("width"),
                height=args.get("height"),
                ocr_lang=args.get("ocr_lang", "eng+vie"),
            )
            uf_resp = await asyncio.to_thread(ui_find_text, uf_req)

            ox, oy = uf_resp.origin or [0, 0]
            out_text = f"Status: {uf_resp.status}\nSummary: {uf_resp.summary}\n"
            out_text += f"Origin (screen offset): x={ox}, y={oy}\n"
            if uf_resp.matches:
                out_text += "Matches:\n"
                for m in uf_resp.matches[:10]:
                    out_text += f"- Text: '{m.text}' | Rect: {m.rect} | Conf: {m.conf}\n"
                    if m.rect and len(m.rect) == 4:
                        # Absolute screen coordinates = origin + local rect center
                        cx = ox + m.rect[0] + m.rect[2] // 2
                        cy = oy + m.rect[1] + m.rect[3] // 2
                        out_text += f"  Suggested absolute click: x={cx}, y={cy}\n"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "ui_click":
            uc_req = UIClickRequest(
                job_id=job_id,
                x=args.get("x"),
                y=args.get("y"),
                control_id=args.get("control_id"),
                button=args.get("button", "left"),
                window_title=args.get("window_title"),
            )
            uc_resp = await asyncio.to_thread(ui_click, uc_req)

            out_text = f"Status: {uc_resp.status}\nSummary: {uc_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "ui_type":
            ut_req = UITypeRequest(
                job_id=job_id,
                text=args.get("text", ""),
                delay_ms=args.get("delay_ms", 50),
                window_title=args.get("window_title"),
            )
            ut_resp = await asyncio.to_thread(ui_type, ut_req)

            out_text = f"Status: {ut_resp.status}\nSummary: {ut_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "ui_key":
            uk_req = UIKeyRequest(
                job_id=job_id,
                key=args.get("key", ""),
                window_title=args.get("window_title"),
            )
            uk_resp = await asyncio.to_thread(ui_key, uk_req)

            out_text = f"Status: {uk_resp.status}\nSummary: {uk_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "ui_wait_text":
            uw_req = UIWaitTextRequest(
                job_id=job_id,
                expect_text=args.get("expect_text", ""),
                timeout_ms=args.get("timeout_ms", 10000),
                mode=args.get("mode", "desktop"),
                x=args.get("x"),
                y=args.get("y"),
                width=args.get("width"),
                height=args.get("height"),
                window_title=args.get("window_title"),
                ocr_lang=args.get("ocr_lang", "eng+vie"),
                max_ocr_blocks=args.get("max_ocr_blocks", 800),
                poll_interval_ms=args.get("poll_interval_ms", 500),
            )
            uw_resp = await ui_wait_text(uw_req)

            out_text = f"Status: {uw_resp.status}\nMatched: {uw_resp.matched}\nSummary: {uw_resp.summary}"
            if uw_resp.matched_text:
                out_text += f"\nMatched Text: {uw_resp.matched_text}"
            if uw_resp.snapshot_artifact_id:
                out_text += f"\nArtifact ID: {uw_resp.snapshot_artifact_id}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "ui_click_text":
            uct_req = UIClickTextRequest(
                job_id=job_id,
                text=args.get("text", ""),
                button=args.get("button", "left"),
                case_sensitive=args.get("case_sensitive", False),
                mode=args.get("mode", "desktop"),
                x=args.get("x"),
                y=args.get("y"),
                width=args.get("width"),
                height=args.get("height"),
                ocr_lang=args.get("ocr_lang", "eng+vie"),
                max_ocr_blocks=args.get("max_ocr_blocks", 800),
            )
            uct_resp = await asyncio.to_thread(ui_click_text, uct_req)

            out_text = f"Status: {uct_resp.status}\nClicked: {uct_resp.clicked}\nSummary: {uct_resp.summary}"
            if uct_resp.clicked:
                out_text += f"\nAt: x={uct_resp.x}, y={uct_resp.y}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "plan_execute":
            from api.models import PlanExecuteRequest
            
            def _normalize_mcp_plan(raw_plan: Any) -> List[Dict[str, Any]]:
                normalized = []
                for i, step in enumerate(raw_plan or [], 1):
                    if not isinstance(step, dict):
                        normalized.append(step)
                        continue
                    if "type" in step:
                        normalized.append(step)
                        continue
                    tool = step.get("tool") or step.get("name")
                    step_args = step.get("arguments") or step.get("args") or {}
                    if tool:
                        normalized.append({
                            "id": step.get("id") or f"step_{i}",
                            "type": tool,
                            **step_args,
                        })
                    else:
                        normalized.append(step)
                return normalized

            pe_req = PlanExecuteRequest(
                job_id=job_id,
                plan=_normalize_mcp_plan(args.get("plan", []))
            )
            pe_resp = await asyncio.to_thread(execute_plan, pe_req, request)
            
            out_text = f"Status: {pe_resp.status}\nSummary: {pe_resp.summary}"
            if pe_resp.failed_step_id:
                out_text += f"\nFailed Step: {pe_resp.failed_step_id}"
                
            if getattr(pe_resp, "steps", None):
                out_text += "\n\nStep Breakdown:"
                for s in pe_resp.steps:
                    icon = "[✓]" if getattr(s, "status", "") in ("DONE", "OK") else ("[✗]" if getattr(s, "status", "") == "FAILED" else "[!]")
                    s_id = getattr(s, "id", "unknown")
                    s_status = getattr(s, "status", "UNKNOWN")
                    s_summary = getattr(s, "summary", "")
                    out_text += f"\n{icon} {s_id} - {s_status}"
                    if s_status not in ("DONE", "OK") and s_summary:
                        out_text += f" (Reason: {s_summary})"
                        
            blocks.append({"type": "text", "text": out_text.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.engine.step":
            from ui_computer_use_contract.engine_models import UIEngineBudget, UIEngineGoal, UIEngineStepRequest
            step_req = UIEngineStepRequest(
                job_id=job_id,
                goal=UIEngineGoal(
                    objective=args.get("objective", ""),
                    target_text=args.get("target_text"),
                    target_role=args.get("target_role"),
                    expected_result=args.get("expected_result"),
                ),
                mode=args.get("mode", "autonomous"),
                budget=UIEngineBudget(
                    max_steps=args.get("max_steps", 5),
                    max_actions=args.get("max_actions", 3),
                ),
                return_context=args.get("return_context", True),
                return_trace=args.get("return_trace", False),
            )
            step_resp = await asyncio.to_thread(ui_engine_step, step_req)
            out = f"Status: {step_resp.status}\nDone: {step_resp.done}\nSummary: {step_resp.summary}\nTrace ID: {step_resp.trace_id}"
            if step_resp.action_taken:
                out += f"\nAction: {step_resp.action_taken.action_type} ref={step_resp.action_taken.ref_id} confidence={step_resp.action_taken.confidence:.2f}"
            if step_resp.needs_llm_decision:
                out += f"\nNeeds LLM decision: true\nSuggested next action: {step_resp.suggested_next_action}"
            if step_resp.candidates:
                compact = [c.model_dump() for c in step_resp.candidates[:5]]
                out += f"\nTop candidates: {json.dumps(compact, ensure_ascii=False)}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.engine.run":
            from ui_computer_use_contract.engine_models import UIEngineBudget, UIEngineGoal, UIEngineRunRequest
            run_req = UIEngineRunRequest(
                job_id=job_id,
                goal=UIEngineGoal(
                    objective=args.get("objective", ""),
                    target_text=args.get("target_text"),
                    target_role=args.get("target_role"),
                    expected_result=args.get("expected_result"),
                ),
                mode=args.get("mode", "autonomous"),
                budget=UIEngineBudget(
                    max_steps=args.get("max_steps", 8),
                    max_actions=args.get("max_actions", 5),
                ),
                return_trace=args.get("return_trace", True),
            )
            run_resp = await asyncio.to_thread(ui_engine_run, run_req)
            out = f"Status: {run_resp.status}\nDone: {run_resp.done}\nSteps: {run_resp.steps_performed}\nActions: {run_resp.actions_performed}\nSummary: {run_resp.summary}"
            if run_resp.final_snapshot_id:
                out += f"\nFinal snapshot_id: {run_resp.final_snapshot_id}"
            if run_resp.trace_ids:
                out += f"\nTrace IDs: {', '.join(run_resp.trace_ids[-10:])}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.engine.context":
            from ui_computer_use_contract.engine_models import UIEngineContextRequest
            ctx_req = UIEngineContextRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id"),
                max_elements=args.get("max_elements", 30),
            )
            ctx_resp = await asyncio.to_thread(ui_engine_context, ctx_req)
            out = f"Status: {ctx_resp.status}\nSummary: {ctx_resp.summary}\nContext: {json.dumps(ctx_resp.context_frame.model_dump(), ensure_ascii=False)}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.engine.debug_trace":
            from ui_computer_use_contract.engine_models import UIEngineDebugTraceRequest
            trace_req = UIEngineDebugTraceRequest(
                job_id=job_id,
                trace_id=args.get("trace_id"),
                run_id=args.get("run_id"),
                limit=args.get("limit", 10),
            )
            trace_resp = await asyncio.to_thread(ui_engine_debug_trace, trace_req)
            out = f"Status: {trace_resp.status}\nSummary: {trace_resp.summary}\nTraces: {json.dumps([t.model_dump() for t in trace_resp.traces], ensure_ascii=False)}"
            if trace_resp.diagnosis:
                out += f"\nDiagnosis: {json.dumps(trace_resp.diagnosis, ensure_ascii=False)}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.engine.diagnose":
            from ui_computer_use_contract.engine_models import UIEngineDiagnoseRequest
            diag_req = UIEngineDiagnoseRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id"),
                trace_id=args.get("trace_id"),
                symptom=args.get("symptom"),
            )
            diag_resp = await asyncio.to_thread(ui_engine_diagnose, diag_req)
            out = f"Status: {diag_resp.status}\nRoot cause: {diag_resp.root_cause}\nSummary: {diag_resp.summary}\nEvidence: {diag_resp.evidence}\nRecommended fix: {diag_resp.recommended_fix}\nSafe next tool: {diag_resp.safe_next_tool}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.engine.reset_context":
            from ui_computer_use_contract.engine_models import UIEngineResetContextRequest
            reset_resp = await asyncio.to_thread(ui_engine_reset_context, UIEngineResetContextRequest(job_id=job_id))
            blocks.append({"type": "text", "text": f"Status: {reset_resp.status}\nSummary: {reset_resp.summary}"})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.observe":
            from ui_computer_use_contract.ui_models import UIObserveRequest
            obs_req = UIObserveRequest(
                job_id=job_id,
                mode=args.get("mode", "active_window"),
                include_ocr=args.get("include_ocr", True),
                include_ui_tree=args.get("include_ui_tree", True),
                include_geometry=args.get("include_geometry", True),
                interactive_only=args.get("interactive_only", True),
                max_elements=args.get("max_elements", 120),
                focus_ref_id=args.get("focus_ref_id"),
                detail_level=args.get("detail_level", "normal"),
                token_budget=args.get("token_budget"),
                ocr_lang=args.get("ocr_lang", "eng+vie"),
                min_confidence=args.get("min_confidence", 0.15),
            )
            obs_resp = await asyncio.to_thread(ui_observe, obs_req)
            out = f"Status: {obs_resp.status}\nSnapshot ID: {obs_resp.snapshot_id}\nSummary: {obs_resp.summary}\n"
            if obs_resp.screen_summary:
                out += f"Screen: {obs_resp.screen_summary}\n"
            out += f"\nElements ({obs_resp.element_count}):\n"
            for e in obs_resp.elements[:obs_req.max_elements]:
                rect_str = f" rect={e.rect.as_list}" if e.rect else ""
                out += f"  {e.ref_id}: [{e.role}] {e.name or e.text or ''}  conf={e.confidence:.2f}{rect_str}\n"
            if obs_resp.warnings:
                out += f"Warnings: {obs_resp.warnings}\n"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.find_element":
            from ui_computer_use_contract.ui_models import UIFindElementRequest
            from api.routers.ui import ui_find_element
            find_req = UIFindElementRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id", ""),
                text=args.get("text"),
                role=args.get("role"),
                name=args.get("name"),
            )
            find_resp = await asyncio.to_thread(ui_find_element, find_req)
            out = f"Status: {find_resp.status}\nMatches: {find_resp.matches_count}\nSummary: {find_resp.summary}"
            if find_resp.target:
                out += f"\nTarget ref_id: {find_resp.target.ref_id}"
            if find_resp.candidates:
                out += f"\nCandidates: {json.dumps(find_resp.candidates)}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.click_element":
            from ui_computer_use_contract.ui_models import UIClickElementRequest
            click_req = UIClickElementRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id", ""),
                ref_id=args.get("ref_id", ""),
                button=args.get("button", "left"),
                click_type=args.get("click_type", "single"),
                dry_run=args.get("dry_run", False),
                verify=args.get("verify", True),
                rx=args.get("rx"),
                ry=args.get("ry"),
                motion_profile=args.get("motion_profile", "smooth"),
                move_duration_ms=args.get("move_duration_ms", 120),
                settle_ms=args.get("settle_ms", 60),
                wait_after_ms=args.get("wait_after_ms", 250),
                confirmation_token=args.get("confirmation_token"),
            )
            click_resp = await asyncio.to_thread(ui_click_element, click_req)
            out = f"Status: {click_resp.status}\nClicked: {click_resp.clicked}\nSummary: {click_resp.summary}"
            if click_resp.x is not None:
                out += f"\nAt: ({click_resp.x}, {click_resp.y})"
            if click_resp.next_snapshot_id:
                out += f"\nNext snapshot_id: {click_resp.next_snapshot_id}"
            if click_resp.verification:
                out += f"\nVerification: {click_resp.verification}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.drag_within":
            from ui_computer_use_contract.ui_models import UIDragWithinRequest
            drag_req = UIDragWithinRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id", ""),
                ref_id=args.get("ref_id", ""),
                from_rx=args.get("from_rx", 0.5),
                from_ry=args.get("from_ry", 0.5),
                to_rx=args.get("to_rx", 0.5),
                to_ry=args.get("to_ry", 0.5),
                duration_ms=args.get("duration_ms", 250),
                motion_profile=args.get("motion_profile", "smooth"),
                move_duration_ms=args.get("move_duration_ms", 140),
                settle_ms=args.get("settle_ms", 60),
                dry_run=args.get("dry_run", False),
                confirmation_token=args.get("confirmation_token"),
            )
            drag_resp = await asyncio.to_thread(ui_drag_within, drag_req)
            out = f"Status: {drag_resp.status}\nExecuted: {drag_resp.executed}\nSummary: {drag_resp.summary}"
            if drag_resp.from_xy and drag_resp.to_xy:
                out += f"\nFrom: {drag_resp.from_xy}\nTo: {drag_resp.to_xy}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.draw_line":
            from ui_computer_use_contract.ui_models import UIDrawLineRequest
            draw_req = UIDrawLineRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id", ""),
                ref_id=args.get("ref_id", ""),
                from_rx=args.get("from_rx", 0.5),
                from_ry=args.get("from_ry", 0.5),
                to_rx=args.get("to_rx", 0.5),
                to_ry=args.get("to_ry", 0.5),
                duration_ms=args.get("duration_ms", 250),
                motion_profile=args.get("motion_profile", "smooth"),
                move_duration_ms=args.get("move_duration_ms", 140),
                settle_ms=args.get("settle_ms", 60),
                dry_run=args.get("dry_run", False),
                confirmation_token=args.get("confirmation_token"),
            )
            draw_resp = await asyncio.to_thread(ui_draw_line, draw_req)
            out = f"Status: {draw_resp.status}\nExecuted: {draw_resp.executed}\nSummary: {draw_resp.summary}"
            if draw_resp.from_xy and draw_resp.to_xy:
                out += f"\nFrom: {draw_resp.from_xy}\nTo: {draw_resp.to_xy}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.action_chain":
            from ui_computer_use_contract.ui_models import UIActionChainRequest
            chain_req = UIActionChainRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id", ""),
                steps=args.get("steps", []),
                dry_run=args.get("dry_run", False),
                verify=args.get("verify", True),
                timeout_ms=args.get("timeout_ms", 30000),
                motion_profile=args.get("motion_profile", "smooth"),
                default_move_duration_ms=args.get("default_move_duration_ms", 140),
                settle_ms=args.get("settle_ms", 60),
                confirmation_token=args.get("confirmation_token"),
            )
            chain_resp = await asyncio.to_thread(ui_action_chain, chain_req)
            out = (
                f"Status: {chain_resp.status}\nExecuted: {chain_resp.executed}\n"
                f"Steps: {chain_resp.steps_executed}/{chain_resp.steps_total}\nSummary: {chain_resp.summary}"
            )
            if chain_resp.next_snapshot_id:
                out += f"\nNext snapshot_id: {chain_resp.next_snapshot_id}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.type_text":
            from ui_computer_use_contract.ui_models import UITypeTextRequest
            type_req = UITypeTextRequest(
                job_id=job_id,
                text=args.get("text", ""),
                snapshot_id=args.get("snapshot_id"),
                ref_id=args.get("ref_id"),
                strategy=args.get("strategy", "clipboard_paste"),
                clear_before_type=args.get("clear_before_type", False),
                press_enter_after=args.get("press_enter_after", False),
                is_sensitive=args.get("is_sensitive", False),
            )
            type_resp = await asyncio.to_thread(ui_type_text, type_req)
            out = f"Status: {type_resp.status}\nTyped: {type_resp.typed}\nChars: {type_resp.chars_count}\nSummary: {type_resp.summary}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.wait_condition":
            from ui_computer_use_contract.ui_models import UIWaitConditionRequest
            wait_req = UIWaitConditionRequest(
                job_id=job_id,
                condition=args.get("condition", "text_appears"),
                text=args.get("text"),
                window_title=args.get("window_title"),
                timeout_ms=args.get("timeout_ms", 10000),
                poll_interval_ms=args.get("poll_interval_ms", 500),
                mode=args.get("mode", "active_window"),
            )
            wait_resp = await asyncio.to_thread(ui_wait_condition, wait_req)
            out = f"Status: {wait_resp.status}\nMatched: {wait_resp.matched}\nElapsed: {wait_resp.elapsed_ms}ms ({wait_resp.attempts} attempts)\nSummary: {wait_resp.summary}"
            if wait_resp.snapshot_id:
                out += f"\nSnapshot ID: {wait_resp.snapshot_id}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.verify":
            from ui_computer_use_contract.ui_models import UIVerifyRequest
            ver_req = UIVerifyRequest(
                job_id=job_id,
                mode=args.get("mode", "text_present"),
                text=args.get("text"),
                window_title=args.get("window_title"),
                snapshot_id_before=args.get("snapshot_id_before"),
                create_new_snapshot=args.get("create_new_snapshot", True),
            )
            ver_resp = await asyncio.to_thread(ui_verify, ver_req)
            out = f"Status: {ver_resp.status}\nPassed: {ver_resp.passed}\nConfidence: {ver_resp.confidence:.2f}\nSummary: {ver_resp.summary}"
            if ver_resp.evidence:
                out += f"\nEvidence: {ver_resp.evidence}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.scroll":
            from ui_computer_use_contract.ui_models import UIScrollRequest
            scroll_req = UIScrollRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id"),
                ref_id=args.get("ref_id"),
                direction=args.get("direction", "down"),
                amount=args.get("amount", 5),
                x=args.get("x"),
                y=args.get("y"),
                motion_profile=args.get("motion_profile", "smooth"),
                move_duration_ms=args.get("move_duration_ms", 100),
                settle_ms=args.get("settle_ms", 40),
            )
            scroll_resp = await asyncio.to_thread(ui_scroll, scroll_req)
            blocks.append({"type": "text", "text": f"Status: {scroll_resp.status}\nSummary: {scroll_resp.summary}"})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.focus_window":
            from ui_computer_use_contract.ui_models import UIFocusWindowRequest
            fw_req = UIFocusWindowRequest(
                job_id=job_id,
                window_title=args.get("window_title"),
                process_name=args.get("process_name"),
                hwnd=args.get("hwnd"),
            )
            fw_resp = await asyncio.to_thread(ui_focus_window, fw_req)
            blocks.append({"type": "text", "text": f"Status: {fw_resp.status}\nSummary: {fw_resp.summary}"})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.list_windows":
            from ui_computer_use_contract.ui_models import UIListWindowsRequest
            lw_req = UIListWindowsRequest(
                job_id=job_id,
                include_hidden=args.get("include_hidden", False),
                include_minimized=args.get("include_minimized", True),
            )
            lw_resp = await asyncio.to_thread(ui_list_windows, lw_req)
            out = f"Status: {lw_resp.status}\nWindows ({lw_resp.count}):\n"
            for w in lw_resp.windows[:50]:
                out += f"  - {w.title!r}  pid={w.pid}  hwnd={w.hwnd}\n"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.policy.check":
            from api.routers.ui import ui_policy_check, UIPolicyCheckRequest
            chk_req = UIPolicyCheckRequest(
                snapshot_id=args.get("snapshot_id", ""),
                ref_id=args.get("ref_id", ""),
                action=args.get("action", ""),
            )
            chk_resp = await asyncio.to_thread(ui_policy_check, chk_req)
            out = f"Status: {chk_resp.status}\nToken: {chk_resp.token}\nSummary: {chk_resp.summary}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.policy.confirm":
            from api.routers.ui import ui_policy_confirm, UIPolicyConfirmRequest
            conf_req = UIPolicyConfirmRequest(
                token=args.get("token", ""),
                snapshot_id=args.get("snapshot_id", ""),
                ref_id=args.get("ref_id", ""),
                action=args.get("action", ""),
            )
            conf_resp = await asyncio.to_thread(ui_policy_confirm, conf_req)
            out = f"Status: {conf_resp.status}\nSummary: {conf_resp.summary}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.seek":
            from ui_computer_use_contract.ui_models import UISeekRequest
            seek_req = UISeekRequest(
                job_id=job_id,
                target_text=args.get("target_text", ""),
                max_actions=args.get("max_actions", 5),
                mode=args.get("mode", "entropy"),
                temperature=args.get("temperature", 1.0),
            )
            seek_resp = await asyncio.to_thread(ui_seek, seek_req)
            out = f"Status: {seek_resp.status}\nFound: {seek_resp.target_found}\nActions: {seek_resp.actions_performed}\nSummary: {seek_resp.summary}"
            if seek_resp.target_ref_id:
                out += f"\nTarget ref_id: {seek_resp.target_ref_id}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.heal":
            from ui_computer_use_contract.ui_models import UIHealRequest
            heal_req = UIHealRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id", ""),
                auto_close=args.get("auto_close", True),
                max_attempts=args.get("max_attempts", 3),
            )
            heal_resp = await asyncio.to_thread(ui_heal, heal_req)
            out = f"Status: {heal_resp.status}\nHealed: {heal_resp.healed}\nAnomaly Type: {heal_resp.anomaly_type}\nSummary: {heal_resp.summary}"
            if heal_resp.action_taken:
                out += f"\nAction taken: {heal_resp.action_taken}"
            blocks.append({"type": "text", "text": out.strip()})

        else:
            blocks.append({"type": "text", "text": f"Tool '{tool_name}' is not supported."})
            return blocks, True

        return blocks, False

    except HTTPException as http_exc:
        blocks.append(
            {
                "type": "text",
                "text": f"Execution failed (HTTP {http_exc.status_code}): {http_exc.detail}",
            }
        )
        return blocks, True
    except Exception as exc:
        if exc.__class__.__name__ == "ValidationError":
            friendly_errors = []
            if hasattr(exc, "errors") and callable(exc.errors):
                for err in exc.errors():
                    loc = ".".join(str(l) for l in err.get("loc", []))
                    msg = err.get("msg", "")
                    friendly_errors.append(f"- Field '{loc}': {msg}")
            friendly_text = "Validation Error: You provided invalid arguments.\n" + "\n".join(friendly_errors)
            blocks.append({"type": "text", "text": friendly_text})
            return blocks, True

        logger.error(f"[MCP] Tool execution error for {tool_name}: {exc}", exc_info=True)
        blocks.append({"type": "text", "text": f"Execution failed with error: {str(exc)}"})
        return blocks, True


@router.get("/sse", dependencies=[Depends(auth_dep)])
async def mcp_sse(request: Request) -> EventSourceResponse:
    """
    Establish an MCP SSE connection stream.
    Gated by authentication middleware verifying GPT_AGENT_TOKEN.
    """
    session_id = f"mcp_sess_{uuid.uuid4().hex}"
    queue: asyncio.Queue[Optional[Dict[str, Any]]] = asyncio.Queue()
    _mcp_sessions[session_id] = queue

    logger.info(f"[MCP SSE] Client connected, session_id={session_id}")
    ensure_default_job()

    async def event_generator():
        try:
            # Emit standard endpoint event targeting POST JSON-RPC messaging route
            post_url = f"/mcp/messages?session_id={session_id}"
            yield {"event": "endpoint", "data": post_url}

            # FIX WARN-003: Use wait_for with timeout for heartbeat to prevent proxy timeouts
            # and detect dead connections early.
            HEARTBEAT_INTERVAL = 25.0  # Send ping every 25s (before typical 30s proxy timeout)
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_INTERVAL)
                    if message is None:
                        break
                    yield {"event": "message", "data": json.dumps(message, ensure_ascii=False)}
                except asyncio.TimeoutError:
                    # Send keepalive ping to maintain connection
                    yield {"event": "ping", "data": str(int(time.time()))}
        except asyncio.CancelledError:
            logger.info(f"[MCP SSE] Client disconnected, session_id={session_id}")
        finally:
            _mcp_sessions.pop(session_id, None)

    return EventSourceResponse(event_generator())


@router.post("/sse", dependencies=[Depends(auth_dep)])
async def mcp_stateless(request: Request) -> Dict[str, Any]:
    """
    Stateless HTTP POST transport for MCP (used by Grok and other simple connectors).
    Handles standard JSON-RPC in a single synchronous response.
    """
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="JSON-RPC payload must be an object")

    if payload.get("jsonrpc") != "2.0":
        raise HTTPException(status_code=400, detail="Invalid JSON-RPC version. Must be '2.0'")

    method = payload.get("method")
    req_id = payload.get("id")

    # Pure notifications omit response delivery
    if req_id is None:
        if method == "notifications/initialized":
            logger.info(f"[MCP Stateless] Client acknowledged successful init.")
        return {}

    response: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id}

    try:
        if method == "initialize":
            response["result"] = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
                "serverInfo": {"name": "backend-os-mcp-kernel", "version": "1.0.0"},
            }
        elif method == "ping":
            response["result"] = {}
        elif method == "tools/list":
            response["result"] = {"tools": get_mcp_tools_list()}
        elif method == "resources/list":
            resources = []
            try:
                ad = artifacts_dir("mcp_default_session")
                if ad.exists():
                    for f in ad.iterdir():
                        if f.is_file():
                            resources.append({
                                "uri": f"file://{f.absolute()}",
                                "name": f.name,
                                "mimeType": "application/octet-stream"
                            })
            except Exception:
                pass
            response["result"] = {"resources": resources}
        elif method == "resources/read":
            params = payload.get("params", {})
            uri = params.get("uri")
            response["result"] = {"contents": _read_resource(uri)}
        elif method == "prompts/list":
            response["result"] = {"prompts": []}
        elif method == "tools/call":
            params = payload.get("params", {})
            tool_name = params.get("name", "")
            tool_args = params.get("arguments", {})

            content_blocks, is_error = await execute_mcp_tool(tool_name, tool_args, request)
            response["result"] = {"content": content_blocks, "isError": is_error}
        else:
            response["error"] = {
                "code": -32601,
                "message": f"Method not found: {method}",
            }
    except Exception as err:
        logger.error(f"[MCP Stateless] JSON-RPC execution error: {err}", exc_info=True)
        if method == "tools/call":
            response["result"] = {
                "content": [{"type": "text", "text": f"Error executing tool: {err}"}],
                "isError": True,
            }
        else:
            response["error"] = {
                "code": -32500,
                "message": f"Internal execution error: {err}",
            }

    return response

@router.post("/messages", dependencies=[Depends(auth_dep)])
async def mcp_messages(request: Request, session_id: str) -> Dict[str, str]:
    """
    Handle incoming JSON-RPC calls over established SSE transport sessions.
    """
    if session_id not in _mcp_sessions:
        raise HTTPException(status_code=404, detail="MCP session not found or expired")

    queue = _mcp_sessions[session_id]

    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="JSON-RPC payload must be an object")

    if payload.get("jsonrpc") != "2.0":
        raise HTTPException(status_code=400, detail="Invalid JSON-RPC version. Must be '2.0'")

    method = payload.get("method")
    req_id = payload.get("id")

    # Pure notifications omit response delivery
    if req_id is None:
        if method == "notifications/initialized":
            logger.info(f"[MCP SSE] Session {session_id} acknowledged successful init.")
        return {"status": "accepted"}

    async def process_task() -> None:
        response: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id}
        try:
            if method == "initialize":
                response["result"] = {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
                    "serverInfo": {"name": "backend-os-mcp-kernel", "version": "1.0.0"},
                }
            elif method == "ping":
                response["result"] = {}
            elif method == "tools/list":
                response["result"] = {"tools": get_mcp_tools_list()}
            elif method == "resources/list":
                resources = []
                try:
                    ad = artifacts_dir("mcp_default_session")
                    if ad.exists():
                        for f in ad.iterdir():
                            if f.is_file():
                                resources.append({
                                    "uri": f"file://{f.absolute()}",
                                    "name": f.name,
                                    "mimeType": "application/octet-stream"
                                })
                except Exception:
                    pass
                response["result"] = {"resources": resources}
            elif method == "resources/read":
                params = payload.get("params", {})
                uri = params.get("uri")
                response["result"] = {"contents": _read_resource(uri)}
            elif method == "prompts/list":
                response["result"] = {"prompts": []}
            elif method == "tools/call":
                params = payload.get("params", {})
                tool_name = params.get("name", "")
                tool_args = params.get("arguments", {})

                content_blocks, is_error = await execute_mcp_tool(tool_name, tool_args, request)
                response["result"] = {"content": content_blocks, "isError": is_error}
            else:
                response["error"] = {
                    "code": -32601,
                    "message": f"Method not found: {method}",
                }
        except Exception as err:
            logger.error(f"[MCP] JSON-RPC execution error: {err}", exc_info=True)
            if method == "tools/call":
                response["result"] = {
                    "content": [{"type": "text", "text": f"Error executing tool: {err}"}],
                    "isError": True,
                }
            else:
                response["error"] = {
                    "code": -32500,
                    "message": f"Internal execution error: {err}",
                }

        await queue.put(response)

    asyncio.create_task(process_task())
    return {"status": "accepted"}
