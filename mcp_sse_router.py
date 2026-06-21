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
from api.routers.fs import fs_list, fs_read, fs_write
from api.routers.term import term_start, term_send, term_read, term_stop
from api.routers.ui import ui_snapshot, ui_click, ui_type, ui_find_text, ui_key, ui_wait_text, ui_click_text
from api.routers.jobs import execute_plan

logger = logging.getLogger("mcp_sse_router")

# Active SSE sessions mapping: session_id -> asyncio.Queue
_mcp_sessions: Dict[str, asyncio.Queue] = {}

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
            ws_root = pathlib.Path(os.path.expanduser("~")) / "agent_ws"
            ws_root.mkdir(parents=True, exist_ok=True)
            ws = ws_root / jid
            ws.mkdir(parents=True, exist_ok=True)
            meta = {
                "job_id": jid,
                "goal": "Persistent MCP default session for agent interactions",
                "workspace_path": str(ws),
                "policy": Policy().model_dump(),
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
            logger.info(f"[MCP] Initialized default job context at {ws}")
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
            "name": "command_execution",
            "description": "Execute shell commands with security policy gating, automatic output capture, and full context tracking. Supports running background processes and automatically handles execution environment constraints.",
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
                    "job_id": {
                        "type": "string",
                        "description": "Optional Job ID context. Defaults to persistent mcp_default_session if omitted.",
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
                },
                "required": ["path"],
            },
        },
        {
            "name": "fs_write",
            "description": "Write or overwrite content to a file securely within the workspace. Automatically creates parent directories if needed.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Target file path."},
                    "content": {
                        "type": "string",
                        "description": "Content string to write into the file.",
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
                },
                "required": ["path", "content"],
            },
        },
        {
            "name": "term_start",
            "description": "Start an interactive, persistent terminal session for commands requiring long-running interaction or REPL capabilities.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Initial command or shell to start.",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "Starting directory for the terminal session.",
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
                },
                "required": ["command", "cwd"],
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."}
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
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
                            "type": "object"
                        }
                    },
                    "job_id": {"type": "string", "description": "Optional Job ID context."}
                },
                "required": ["plan"],
            },
        },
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
        if tool_name == "command_execution":
            req = RunCommandRequest(
                job_id=job_id,
                command=args.get("command", ""),
                shell=args.get("shell", "powershell"),
                cwd=args.get("cwd", "."),
                timeout_sec=args.get("timeout_sec", 30),
                requires_admin=args.get("requires_admin", False),
            )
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
            )
            r_resp = await asyncio.to_thread(fs_read, r_req, request)

            out_text = (
                f"Status: {r_resp.status}\nTruncated: {r_resp.truncated}\nContent:\n{r_resp.content}"
            )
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

            out_text = f"Status: {w_resp.status}\nSummary: {w_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "term_start":
            ts_req = TermStartRequest(
                job_id=job_id,
                command=args.get("command", ""),
                cwd=args.get("cwd", "."),
                shell=args.get("shell", "powershell"),
                timeout_sec=args.get("timeout_sec", 900),
            )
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
            
            def _normalize_mcp_plan(raw_plan):
                normalized = []
                for i, step in enumerate(raw_plan or [], 1):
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
            blocks.append({"type": "text", "text": out_text.strip()})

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
