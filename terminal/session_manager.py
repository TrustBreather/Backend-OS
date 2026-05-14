import os
import sys
import time
import threading
import logging
import subprocess
from typing import Dict, Any
from fastapi import HTTPException

# Ensure parent root is reachable for sibling imports
root_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if root_path not in sys.path:
    sys.path.append(root_path)

from terminal.pty_utils import TERM_SESSION_IDLE_SEC

logger = logging.getLogger("backendos.terminal")

_term_sessions: Dict[str, Any] = {}
_term_lock = threading.Lock()
_term_session_metadata: Dict[str, Dict[str, Any]] = {}

def _now() -> float:
    return time.time()

def _term_session_gc() -> None:
    """Kill and remove idle or expired sessions (lifespan enforcement)."""
    now = _now()
    with _term_lock:
        dead = []
        for sid, s in _term_sessions.items():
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
            time.sleep(10)
            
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
            if session_id in _term_session_metadata:
                logger.info(f"Session {session_id} not found but metadata exists (likely timed out)")
                raise HTTPException(
                    status_code=408,
                    detail="Terminal session timeout. Use POST /v1/term/start to create new session."
                )
            else:
                raise HTTPException(status_code=404, detail="Terminal session not found")
        session = _term_sessions[session_id]
        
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
                        try:
                            process.terminate()
                            try:
                                process.wait(timeout=2)
                                logger.info(f"Process terminated gracefully for session {session_id}")
                            except subprocess.TimeoutExpired:
                                process.kill()
                                logger.warning(f"Process force killed for session {session_id}")
                        except Exception as e:
                            logger.error(f"Failed to terminate process for session {session_id}: {e}")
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
