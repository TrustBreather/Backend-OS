import os
import sys
import time
import threading
import subprocess
from typing import List, Dict, Any

MAX_TERM_BUFFER_BYTES = int(os.getenv("MAX_TERM_BUFFER_BYTES", "2097152"))
TERM_SESSION_IDLE_SEC = int(os.getenv("TERM_SESSION_IDLE_SEC", "900"))
TERM_READ_CHUNK_BYTES = int(os.getenv("TERM_READ_CHUNK_BYTES", "4096"))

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
