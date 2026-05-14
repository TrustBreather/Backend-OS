import os
import sys
import threading
import subprocess
import logging
from typing import List, Dict, Any, Tuple

logger = logging.getLogger(__name__)

# Constants (shared with session_manager if needed)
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
                chunk = stream.read(term_read_chunk_bytes)
                if not chunk:
                    break
                with session["lock"]:
                    session[buf_name].extend(chunk)
                    session[base_name] = trim_buffer_fn(session[buf_name], session[base_name])
                    session["data_event"].set()
            except Exception:
                break
        session["data_event"].set()

    t1 = threading.Thread(target=_drain, args=(session["stdout_stream"], "stdout_buf", "stdout_base"), daemon=True)
    t2 = threading.Thread(target=_drain, args=(session["stderr_stream"], "stderr_buf", "stderr_base"), daemon=True)
    t1.start()
    t2.start()
    session["threads"] = [t1, t2]
