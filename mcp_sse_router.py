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
from api.routers.term import term_start, term_send, term_read
from api.routers.ui import ui_snapshot, ui_click, ui_type

logger = logging.getLogger("mcp_sse_router")

# Active SSE sessions mapping: session_id -> asyncio.Queue
_mcp_sessions: Dict[str, asyncio.Queue] = {}

router = APIRouter(prefix="/mcp", tags=["mcp"])


def ensure_default_job() -> None:
    """
    Ensure the persistent 'mcp_default_session' context exists.
    Acts as a smart default for agents connecting without explicit job tracking.
    """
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
        except Exception as e:
            logger.warning(f"[MCP] Failed to initialize default job context: {e}")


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
                        "description": "Shell type (powershell, cmd).",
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
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
                },
                "required": ["session_id"],
            },
        },
        {
            "name": "ui_snapshot",
            "description": "Capture a visual screenshot of the OS desktop or window, complete with automated OCR block extraction and UI accessibility tree hierarchy.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "description": "Capture mode (desktop, window, region).",
                        "default": "desktop",
                    },
                    "ocr_enabled": {
                        "type": "boolean",
                        "description": "Perform OCR text block extraction.",
                        "default": true,
                    },
                    "ui_tree_enabled": {
                        "type": "boolean",
                        "description": "Extract Windows accessibility UI controls tree.",
                        "default": true,
                    },
                    "job_id": {"type": "string", "description": "Optional Job ID context."},
                },
                "required": [],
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
    ]


async def execute_mcp_tool(
    tool_name: str, args: Dict[str, Any], request: Request
) -> List[Dict[str, Any]]:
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
                input_data=args.get("input_data", ""),
                append_newline=args.get("append_newline", True),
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
            )
            tr_resp = await asyncio.to_thread(term_read, tr_req)

            out_text = f"Status: {tr_resp.status}\nComplete: {tr_resp.is_complete}\nOutput:\n{tr_resp.output}"
            if tr_resp.stderr:
                out_text += f"\nStderr:\n{tr_resp.stderr}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "ui_snapshot":
            us_req = UISnapshotRequest(
                job_id=job_id,
                mode=args.get("mode", "desktop"),
                ocr_enabled=args.get("ocr_enabled", True),
                ui_tree_enabled=args.get("ui_tree_enabled", True),
            )
            us_resp = await asyncio.to_thread(ui_snapshot, us_req)

            out_text = f"Status: {us_resp.status}\nSummary: {us_resp.summary}\n"
            if us_resp.artifact:
                out_text += f"Artifact ID: {us_resp.artifact.id}\n"

            if us_resp.ocr_text:
                out_text += f"\n--- OCR Text ---\n{us_resp.ocr_text[:2000]}"

            if us_resp.ui_elements:
                out_text += f"\n--- UI Controls Tree ({len(us_resp.ui_elements)} elements) ---\n"
                for el in us_resp.ui_elements[:50]:
                    out_text += f"Type: {el.type}, Text: '{el.text}', Rect: {el.rect}, ControlID: {el.control_id}\n"

            blocks.append({"type": "text", "text": out_text.strip()})

            # Provide native rich image blocks if visual snapshot succeeds
            if us_resp.artifact:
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

        else:
            blocks.append({"type": "text", "text": f"Tool '{tool_name}' is not supported."})

    except HTTPException as http_exc:
        blocks.append(
            {
                "type": "text",
                "text": f"Execution failed (HTTP {http_exc.status_code}): {http_exc.detail}",
            }
        )
    except Exception as exc:
        logger.error(f"[MCP] Tool execution error for {tool_name}: {exc}", exc_info=True)
        blocks.append({"type": "text", "text": f"Execution failed with error: {str(exc)}"})

    return blocks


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

            while True:
                message = await queue.get()
                if message is None:
                    break
                yield {"event": "message", "data": json.dumps(message, ensure_ascii=False)}
        except asyncio.CancelledError:
            logger.info(f"[MCP SSE] Client disconnected, session_id={session_id}")
        finally:
            _mcp_sessions.pop(session_id, None)

    return EventSourceResponse(event_generator())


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
                response["result"] = {"resources": []}
            elif method == "prompts/list":
                response["result"] = {"prompts": []}
            elif method == "tools/call":
                params = payload.get("params", {})
                tool_name = params.get("name", "")
                tool_args = params.get("arguments", {})

                content_blocks = await execute_mcp_tool(tool_name, tool_args, request)
                response["result"] = {"content": content_blocks, "isError": False}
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
