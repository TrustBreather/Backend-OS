import os
import sys
import json
import time
import hashlib
import threading
import pathlib
import logging
from typing import Optional, Dict, Any

# Ensure parent root is reachable for sibling imports
root_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if root_path not in sys.path:
    sys.path.append(root_path)

from jobs.artifacts import job_dir

logger = logging.getLogger("backendos.approvals")

_approval_locks: Dict[str, Any] = {}
_lock_lock = threading.Lock()

def _job_lock(job_id: str, lock_map: Dict[str, Any]) -> threading.Lock:
    """Get/create per-job lock for file-based state with memory leak protection."""
    with _lock_lock:
        if len(lock_map) > 1000:
            # Memory leak protection: cleanup unused locks
            keys_to_delete = []
            for k, lk in lock_map.items():
                if lk.acquire(blocking=False):
                    lk.release()
                    keys_to_delete.append(k)
            
            # Prune to keep under limit
            for k in keys_to_delete:
                if len(lock_map) <= 500:
                    break
                del lock_map[k]
                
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

def _write_json_atomic(path: pathlib.Path, obj) -> None:
    """Write JSON atomically using temp file + replace with retry logic."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    json_str = json.dumps(obj, ensure_ascii=False, indent=2)
    
    tmp.write_text(json_str, encoding="utf-8")
    
    max_retries = 3
    retry_delay_ms = 100
    
    for attempt in range(max_retries):
        try:
            tmp.replace(path)
            return
        except (PermissionError, OSError) as e:
            if attempt < max_retries - 1:
                retry_delay_ms = min(retry_delay_ms * 2, 200)
                time.sleep(retry_delay_ms / 1000.0)
                try:
                    logger.warning(
                        f"Atomic replace failed (attempt {attempt + 1}/{max_retries}) for {path}: {e}. Retrying..."
                    )
                except Exception:  # noqa: BLE001 — broad catch intentional
                    pass
            else:
                try:
                    logger.warning(
                        f"Atomic replace failed after {max_retries} attempts for {path}: {e}. Direct write fallback."
                    )
                except Exception:  # noqa: BLE001 — broad catch intentional
                    pass
                try:
                    path.write_text(json_str, encoding="utf-8")
                    try:
                        tmp.unlink()
                    except Exception:
                        pass
                    return
                except Exception as fallback_error:
                    try:
                        logger.error(f"Both atomic replace and direct write failed for {path}: {fallback_error}")
                    except Exception:  # noqa: BLE001 — broad catch intentional
                        pass
                    raise

def _read_json(path: pathlib.Path, default):
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        try:
            logger.warning(f"Failed to read JSON from {path}: {e}")
        except Exception:  # noqa: BLE001 — broad catch intentional
            pass
        return default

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
