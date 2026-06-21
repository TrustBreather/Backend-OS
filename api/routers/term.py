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
    get_term_metadata, register_term_metadata,
    register_term_session, get_term_session, cleanup_term_session,
    _trim_buffer, _spawn_winpty_if_available, _start_pipe_drainers, TERM_READ_CHUNK_BYTES,
    _now, TERM_SESSION_IDLE_SEC
)

import sys

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Terminal"])

@router.post("/v1/term/start", response_model=TermStartResponse, dependencies=[Depends(auth_dep)])
def term_start(req: TermStartRequest):
    """Start an interactive terminal session."""
    try:
        meta = load_job_meta(req.job_id)
        policy = meta.get("policy", {})
        
        from utils.validation import validate_windows_reserved
        if sys.platform == "win32":
            validate_windows_reserved(req.command)
            if req.cwd:
                validate_windows_reserved(req.cwd)
        
        resolved_cwd = resolve_job_cwd(req.job_id, req.cwd)
        
        # FIX BUG-001: Respect allow_external_cwd policy before strict jail check.
        # If cwd is absolute and external cwd is not explicitly allowed,
        # fall back to workspace root instead of hard-failing.
        if pathlib.Path(resolved_cwd).is_absolute() and not policy.get("allow_external_cwd", False):
            import pathlib as _pl
            workspace_path = _pl.Path(meta["workspace_path"]).resolve(strict=False)
            try:
                _pl.Path(resolved_cwd).resolve(strict=False).relative_to(workspace_path)
                # Path is within workspace — OK to proceed
            except (ValueError, TypeError):
                # Absolute path outside workspace: fall back to workspace root
                logger.warning(
                    f"[term_start] cwd='{req.cwd}' is outside workspace jail. "
                    f"allow_external_cwd=False → using workspace root as cwd."
                )
                resolved_cwd = str(workspace_path)
        else:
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
        else:  # fallback to powershell block explicitly, then others
            if req.shell == "powershell":
                ps_prefix = "$OutputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::UTF8; [Console]::InputEncoding=[Text.UTF8Encoding]::UTF8; "
                full_command = ps_prefix + req.command
                if req.requires_admin and sys.platform == "win32":
                    style = "Normal" if req.show_console else "Hidden"
                    ps_elevate_cmd = f'Start-Process powershell.exe -ArgumentList "-NoProfile -Command \\"{full_command}\\"" -Verb RunAs -WindowStyle {style}'
                    shell_cmd = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
                else:
                    shell_cmd = ["powershell.exe", "-NoExit", "-NoProfile", "-Command", full_command]
            elif req.shell == "bash":
                shell_cmd = ["bash", "-lc", req.command or "bash"]
            elif req.shell == "zsh":
                shell_cmd = ["zsh", "-lc", req.command or "zsh"]
            elif req.shell == "python":
                shell_cmd = [sys.executable, "-i"]
            else:
                raise HTTPException(status_code=400, detail=f"Unsupported shell: {req.shell}")
        
        if req.force_pty:
            kind, pty_proc = _spawn_winpty_if_available(shell_cmd, resolved_cwd)
            if kind != "pty":
                 return TermStartResponse(
                    status="FAILED",
                    session_id="",
                    summary="force_pty=true but PTY not available",
                    suggested_next="ask_user"
                )
        else:
            kind = "pipe"
            pty_proc = None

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
                import pexpect
                while True:
                    try:
                        chunk = pty_proc.read_nonblocking(TERM_READ_CHUNK_BYTES, timeout=0.1)
                        if not chunk: break
                        if isinstance(chunk, str): chunk = chunk.encode("utf-8")
                        with session["lock"]:
                            session["stdout_buf"].extend(chunk)
                            session["stdout_base"] = _trim_buffer(session["stdout_buf"], session["stdout_base"])
                            session["data_event"].set()
                    except pexpect.EOF:
                        break
                    except pexpect.TIMEOUT:
                        pass
                    except Exception as e:
                        logger.error(f"PTY drain error: {e}")
                        break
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
    """Send input to terminal session with optional server-side expect."""
    try:
        session = get_term_session(req.session_id)
        if session["job_id"] != req.job_id:
            raise HTTPException(status_code=403, detail="Session does not belong to this job")
        
        session["last_activity"] = _now()
        
        # Server-side expect: wait for pattern before sending
        if req.expect_regex:
            import re
            import time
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
            if sys.platform == "win32":
                input_data += "\r\n"
            else:
                input_data += "\n"
        
        if session.get("kind") == "pty":
            p = session["process"]
            try:
                if hasattr(p, "send"):
                    p.send(input_data)
                else:
                    p.write(input_data)
            except TypeError:
                if hasattr(p, "send"):
                    p.send(input_data.encode("utf-8", errors="replace"))
                else:
                    p.write(input_data.encode("utf-8", errors="replace"))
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

@router.post("/v1/term/read", response_model=TermReadResponse, dependencies=[Depends(auth_dep)])
def term_read(req: TermReadRequest):
    """Read output from terminal session."""
    try:
        session = get_term_session(req.session_id)
        if session["job_id"] != req.job_id:
            raise HTTPException(status_code=403, detail="Session does not belong to this job")
        
        if req.max_bytes is not None and int(req.max_bytes) <= 0:
            raise HTTPException(status_code=422, detail="max_bytes must be greater than 0")
        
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
            
            logger.warning(f"term_read: session={req.session_id}, len(sb)={len(sb)}, len(eb)={len(eb)}, req.stdout_offset={stdout_off}")
            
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
        
        import codecs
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
        import re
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
