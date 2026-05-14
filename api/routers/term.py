from fastapi import APIRouter, HTTPException, Depends, Request
from typing import Optional, List, Dict, Any
import os
import uuid
import logging
import pathlib
import threading
import subprocess
import re
import codecs

from api.models import (
    TermStartRequest, TermStartResponse,
    TermSendRequest, TermSendResponse,
    TermReadRequest, TermReadResponse,
    TermStopRequest, TermStopResponse,
    Status, SuggestedNext
)
from api.deps import auth_dep
from jobs.manager import load_job_meta, append_event
from utils.path_utils import resolve_job_cwd, validate_path_security
from utils.security_utils import check_network_allowed
from terminal.session_manager import (
    register_term_metadata, register_term_session, get_term_session, 
    cleanup_term_session, _now, _trim_buffer, TERM_SESSION_IDLE_SEC
)
from terminal.pty_helpers import _spawn_winpty_if_available, _start_pipe_drainers, TERM_READ_CHUNK_BYTES

import sys

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Terminal"])

@router.post("/v1/term/start", response_model=TermStartResponse, dependencies=[Depends(auth_dep)])
def term_start(req: TermStartRequest):
    """Start an interactive terminal session."""
    try:
        meta = load_job_meta(req.job_id)
        
        from utils.validation import validate_windows_reserved
        if sys.platform == "win32":
            validate_windows_reserved(req.command)
            if req.cwd:
                validate_windows_reserved(req.cwd)
        
        resolved_cwd = resolve_job_cwd(req.job_id, req.cwd)
        validate_path_security(req.job_id, resolved_cwd)
        check_network_allowed(req.job_id, req.command)
        
        session_id = f"term_{uuid.uuid4().hex[:12]}"
        
        register_term_metadata(session_id, {
            "job_id": req.job_id,
            "shell": req.shell,
            "cwd": req.cwd,
            "command": req.command,
            "timeout_sec": req.timeout_sec,
            "force_pty": req.force_pty,
            "requires_admin": req.requires_admin,
            "show_console": req.show_console
        })
        
        # Command construction logic
        if req.shell == "cmd":
            command = req.command
            if any(ord(c) > 127 for c in command):
                command = f"chcp 65001>nul & {command}"
            
            if req.requires_admin and sys.platform == "win32":
                style = "Normal" if req.show_console else "Hidden"
                ps_elevate_cmd = f'Start-Process cmd.exe -ArgumentList "/c {command}" -Verb RunAs -WindowStyle {style}'
                shell_cmd = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
            else:
                shell_cmd = ["cmd.exe", "/k", command]
        else:  # powershell
            ps_prefix = "$OutputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::UTF8; [Console]::InputEncoding=[Text.UTF8Encoding]::UTF8; "
            full_command = ps_prefix + req.command
            if req.requires_admin and sys.platform == "win32":
                style = "Normal" if req.show_console else "Hidden"
                ps_elevate_cmd = f'Start-Process powershell.exe -ArgumentList "-NoProfile -Command \\"{full_command}\\"" -Verb RunAs -WindowStyle {style}'
                shell_cmd = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
            else:
                shell_cmd = ["powershell.exe", "-NoExit", "-NoProfile", "-Command", full_command]
        
        kind, pty_proc = _spawn_winpty_if_available(shell_cmd, resolved_cwd)
        if req.force_pty and kind != "pty":
             return TermStartResponse(
                status="FAILED",
                session_id="",
                summary="force_pty=true but PTY not available",
                suggested_next="ask_user"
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
                "last_activity": _now(),
                "timeout_sec": req.timeout_sec
            }
            def _pty_drain():
                while True:
                    try:
                        chunk = pty_proc.read(TERM_READ_CHUNK_BYTES)
                        if not chunk: break
                        if isinstance(chunk, str): chunk = chunk.encode("utf-8")
                        with session["lock"]:
                            session["stdout_buf"].extend(chunk)
                            session["stdout_base"] = _trim_buffer(session["stdout_buf"], session["stdout_base"])
                            session["data_event"].set()
                    except: break
                session["data_event"].set()
            t = threading.Thread(target=_pty_drain, daemon=True)
            t.start()
            session["threads"] = [t]
        else:
            process = subprocess.Popen(
                shell_cmd, cwd=str(resolved_cwd),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=False,
                creationflags=subprocess.CREATE_NEW_CONSOLE if (req.show_console and sys.platform == "win32") else 0
            )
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
                "last_activity": _now(),
                "timeout_sec": req.timeout_sec
            }
            _start_pipe_drainers(session, _trim_buffer)

        register_term_session(session_id, session)
        
        append_event(req.job_id, {
            "level": "info", "type": "term_start", "session_id": session_id
        })
        
        return TermStartResponse(
            status="OK", session_id=session_id, summary=f"Started {session_id}"
        )
    except Exception as e:
        return TermStartResponse(status="FAILED", session_id="", summary=str(e))

@router.post("/v1/term/send", response_model=TermSendResponse, dependencies=[Depends(auth_dep)])
def term_send(req: TermSendRequest):
    """Send input to terminal."""
    try:
        session = get_term_session(req.session_id)
        if session["job_id"] != req.job_id:
            raise HTTPException(status_code=403, detail="Forbidden")
        
        session["last_activity"] = _now()
        
        input_str = req.input_data or ""
        if req.append_newline and not input_str.endswith("\n"):
            input_str += "\n"
            
        data = input_str.encode("utf-8")
        if session["kind"] == "pty":
            session["process"].write(input_str)
        else:
            session["stdin_stream"].write(data)
            session["stdin_stream"].flush()
            
        return TermSendResponse(status="OK", summary="Sent input")
    except Exception as e:
        return TermSendResponse(status="FAILED", summary=str(e))

@router.post("/v1/term/read", response_model=TermReadResponse, dependencies=[Depends(auth_dep)])
def term_read(req: TermReadRequest):
    """Read output from terminal."""
    try:
        session = get_term_session(req.session_id)
        if session["job_id"] != req.job_id:
            raise HTTPException(status_code=403, detail="Forbidden")
        
        session["last_activity"] = _now()
        
        stdout_off = req.stdout_offset if req.stdout_offset is not None else req.offset
        stderr_off = req.stderr_offset if req.stderr_offset is not None else 0
        
        if req.wait_ms > 0:
            session["data_event"].wait(timeout=req.wait_ms / 1000.0)
        session["data_event"].clear()
        
        with session["lock"]:
            sbase = session["stdout_base"]
            ebase = session["stderr_base"]
            
            stdout_off = max(stdout_off, sbase)
            stderr_off = max(stderr_off, ebase)
            
            s_rel = stdout_off - sbase
            e_rel = stderr_off - ebase
            
            s_chunk = bytes(session["stdout_buf"][s_rel:s_rel + req.max_bytes])
            e_chunk = bytes(session["stderr_buf"][e_rel:e_rel + req.max_bytes])
            
            new_stdout_off = stdout_off + len(s_chunk)
            new_stderr_off = stderr_off + len(e_chunk)

        def _decode(b: bytes) -> str:
            return b.decode("utf-8", errors="replace")
        
        output = _decode(s_chunk)
        stderr = _decode(e_chunk)
        
        # Clean ANSI
        ansi_escape = re.compile(r'\x1b\[[0-9;]*m|\x1b\[[0-9;]*[A-Za-z]|\x1b\]0;[^\x07]*\x07')
        output = ansi_escape.sub('', output)
        stderr = ansi_escape.sub('', stderr)
        
        is_complete = False
        exit_code = None
        p = session["process"]
        if session["kind"] == "pty":
            is_complete = not p.isalive()
            if is_complete: exit_code = getattr(p, "exitstatus", None)
        else:
            exit_code = p.poll()
            is_complete = exit_code is not None

        return TermReadResponse(
            status="OK" if not is_complete else "DONE",
            output=output, stderr=stderr,
            offset=new_stdout_off, stdout_offset=new_stdout_off, stderr_offset=new_stderr_off,
            stdout_base_offset=sbase, stderr_base_offset=ebase,
            is_complete=is_complete, exit_code=exit_code,
            summary="Read terminal output"
        )
    except Exception as e:
        return TermReadResponse(
            status="FAILED", output="", offset=0, stdout_offset=0, stderr_offset=0,
            summary=str(e)
        )

@router.post("/v1/term/stop", response_model=TermStopResponse, dependencies=[Depends(auth_dep)])
def term_stop(req: TermStopRequest):
    """Stop terminal session."""
    try:
        session = get_term_session(req.session_id)
        if session["job_id"] != req.job_id:
             raise HTTPException(status_code=403, detail="Forbidden")
        
        cleanup_term_session(req.session_id)
        return TermStopResponse(status="OK", summary="Stopped session")
    except Exception as e:
        return TermStopResponse(status="FAILED", summary=str(e))
