import threading
import uuid
import time
import os
import logging
import subprocess
from typing import Dict, Any, Optional, List
from fastapi import HTTPException

logger = logging.getLogger(__name__)

# Constants
MAX_TERM_BUFFER_BYTES = int(os.getenv("MAX_TERM_BUFFER_BYTES", "2097152"))  # 2MB per stream
TERM_SESSION_IDLE_SEC = int(os.getenv("TERM_SESSION_IDLE_SEC", "1800"))    # 30 mins

# Global state for terminal sessions
_term_lock = threading.Lock()
_term_session_metadata: Dict[str, Dict[str, Any]] = {}
_term_sessions: Dict[str, Dict[str, Any]] = {}

def _now() -> float:
    return time.time()

def _trim_buffer(buf: bytearray, base_offset: int) -> int:
    """Keep only the last MAX_TERM_BUFFER_BYTES, return new base_offset."""
    if len(buf) <= MAX_TERM_BUFFER_BYTES:
        return base_offset
    drop = len(buf) - MAX_TERM_BUFFER_BYTES
    del buf[:drop]
    return base_offset + drop

def term_session_gc():
    """Garbage collect idle or dead terminal sessions."""
    now = _now()
    dead = []
    with _term_lock:
        for sid, s in list(_term_sessions.items()):
            # Check if process died
            p = s.get("process")
            if p:
                if s.get("kind") == "pty":
                    try:
                        if not p.isalive():
                            dead.append((sid, "terminated"))
                            continue
                    except Exception:
                        pass
                else:
                    if p.poll() is not None:
                        dead.append((sid, "terminated"))
                        continue
            
            # Check idle timeout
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
                    p = s.get("process")
                    if p:
                        try:
                            if s.get("kind") == "pty" and hasattr(p, "close"):
                                p.close()
                            else:
                                p.kill()
                        except Exception:
                            pass
            finally:
                _term_sessions.pop(sid, None)

def start_term_gc_loop():
    """Background thread to periodically run GC on terminal sessions."""
    def _loop():
        while True:
            try:
                term_session_gc()
            except Exception as e:
                logger.error(f"Error in terminal GC loop: {e}")
            time.sleep(10)
            
    t = threading.Thread(target=_loop, name="term_gc_loop", daemon=True)
    t.start()
    return t

# Initialize background GC loop
start_term_gc_loop()

def get_term_metadata(session_id: str) -> Optional[Dict[str, Any]]:
    with _term_lock:
        return _term_session_metadata.get(session_id)

def register_term_metadata(session_id: str, metadata: Dict[str, Any]):
    with _term_lock:
        _term_session_metadata[session_id] = metadata

def register_term_session(session_id: str, session: Dict[str, Any]):
    with _term_lock:
        _term_sessions[session_id] = session

def get_term_session(session_id: str) -> Dict[str, Any]:
    """Get terminal session, raise 404 if not found. Check timeout and kill if expired."""
    term_session_gc()
    with _term_lock:
        if session_id not in _term_sessions:
            if session_id in _term_session_metadata:
                raise HTTPException(
                    status_code=408,
                    detail=f"Terminal session timeout. Use POST /v1/term/start to create new session."
                )
            else:
                raise HTTPException(status_code=404, detail="Terminal session not found")
        
        session = _term_sessions[session_id]
        
        # Check inactivity timeout
        timeout_sec = session.get("timeout_sec") or TERM_SESSION_IDLE_SEC
        last = session.get("last_activity", session.get("created_at", 0.0))
        idle = _now() - last
        
        if timeout_sec is not None and idle > timeout_sec:
            _term_sessions.pop(session_id, None)
            raise HTTPException(
                status_code=408,
                detail=f"Terminal session idle timeout after {timeout_sec}s (no activity)"
            )
        
        return session

def cleanup_term_session(session_id: str) -> None:
    with _term_lock:
        if session_id in _term_sessions:
            session = _term_sessions[session_id]
            process = session.get("process")
            if process:
                try:
                    if session.get("kind") == "pty" and hasattr(process, "close"):
                        process.close()
                    else:
                        process.terminate()
                        process.wait(timeout=2)
                except Exception:
                    try:
                        process.kill()
                    except Exception:
                        pass
            _term_sessions.pop(session_id, None)

# --- PTY Helpers ---
TERM_READ_CHUNK_BYTES = 4096

def _spawn_winpty_if_available(shell_cmd: List[str], cwd: str):
    """Attempt to spawn via winpty (pexpect) for better interactivity on Windows."""
    try:
        import pexpect
        from pexpect import popen_spawn
        
        # Use subprocess.list2cmdline to safely escape command list for Windows
        cmd_str = subprocess.list2cmdline(shell_cmd)
        
        # Spawn process using pexpect (supports PTY-like behavior on Windows via ConPTY/winpty)
        p = popen_spawn.PopenSpawn(cmd_str, cwd=str(cwd))
        return "pty", p
    except Exception as e:
        logger.debug(f"winpty/pexpect not available or failed: {e}")
        return "pipe", None

def _start_pipe_drainers(session: Dict[str, Any], trim_buffer_fn, term_read_chunk_bytes: int = 4096) -> None:
    """Start background threads to drain stdout/stderr for PIPE-based sessions."""
    def _drain(stream, buf_name, base_name):
        while True:
            try:
                if hasattr(stream, "read1"):
                    chunk = stream.read1(term_read_chunk_bytes)
                else:
                    chunk = os.read(stream.fileno(), term_read_chunk_bytes)
                if not chunk:
                    break
                with session["lock"]:
                    session[buf_name].extend(chunk)
                    session[base_name] = trim_buffer_fn(session[buf_name], session[base_name])
                    session["data_event"].set()
            except Exception as e:
                logger.error(f"Pipe drainer error for {buf_name}: {e}")
                break
        session["data_event"].set()

    t1 = threading.Thread(target=_drain, args=(session["stdout_stream"], "stdout_buf", "stdout_base"), daemon=True)
    t2 = threading.Thread(target=_drain, args=(session["stderr_stream"], "stderr_buf", "stderr_base"), daemon=True)
    t1.start()
    t2.start()
    session["threads"] = [t1, t2]
