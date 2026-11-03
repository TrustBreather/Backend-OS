import os
import sys
import json
import time
import hashlib
import threading
import queue
import pathlib
import logging
import re
from typing import Dict, Any, Optional
from fastapi import HTTPException

# Ensure parent root is reachable for sibling imports
root_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if root_path not in sys.path:
    sys.path.append(root_path)

from core.config import SWARM_STREAMS_DIR
from jobs.artifacts import job_dir
from jobs.approvals import _job_lock
from jobs.context import update_job_context, _infer_job_status

logger = logging.getLogger("backendos.manager")

_context_queue = queue.Queue()

def _context_worker():
    while True:
        try:
            job_id, event = _context_queue.get()
            if job_id is None:
                break
            try:
                update_job_context(job_id)
            except Exception:
                pass
            try:
                meta_path = job_dir(job_id) / "job.json"
                lock = _job_lock(job_id, _event_locks)
                with lock:
                    if meta_path.exists():
                        content = meta_path.read_text(encoding="utf-8")
                        if content.strip():
                            meta = json.loads(content)
                            meta["updated_at"] = time.time()
                            meta["status"] = _infer_job_status(meta.get("status", "OK"), event)
                            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
        except Exception as e:
            logger.error(f"Error in context worker: {e}")
        finally:
            _context_queue.task_done()

_worker_thread = threading.Thread(target=_context_worker, daemon=True)
_worker_thread.start()

_event_locks: Dict[str, Any] = {}
_stream_locks: Dict[str, Any] = {}
_stream_last_text: Dict[str, str] = {}
_TERMINAL_STREAM_KINDS = frozenset({"done", "continuation_failed", "timeout"})

DEFAULT_EVENT_FIELD_LENGTH = 64 * 1024
MAX_EVENT_FIELD_LENGTH_HARD = 1024 * 1024

def events_path(job_id: str) -> pathlib.Path:
    return job_dir(job_id) / "events.ndjson"

def stream_log_path(stream_id: str) -> pathlib.Path:
    """Gets path for a stream log file (safe name)."""
    safe_id = "".join(c for c in stream_id if c.isalnum() or c in ("-", "_")).strip()
    return SWARM_STREAMS_DIR / f"{safe_id}.ndjson"

def validate_job_id(job_id: str):
    import re
    if not job_id or not isinstance(job_id, str) or len(job_id) > 64:
        raise HTTPException(status_code=400, detail="Invalid job_id: too long or empty")
    if not re.match(r'^[a-zA-Z0-9_\-]+$', job_id):
        raise HTTPException(status_code=400, detail="Invalid job_id format")

def load_job_meta(job_id: str) -> Dict[str, Any]:
    validate_job_id(job_id)
    meta_path = job_dir(job_id) / "job.json"
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail="Job not found")
    
    lock = _job_lock(job_id, _event_locks)
    with lock:
        try:
            content = meta_path.read_text(encoding="utf-8")
            if not content.strip():
                raise HTTPException(status_code=404, detail="Job metadata is empty")
            return json.loads(content)
        except json.JSONDecodeError as e:
            try:
                logger.error(f"Failed to parse job metadata for {job_id}: {e}")
            except Exception:  # noqa: BLE001 — broad catch intentional
                pass
            raise HTTPException(status_code=500, detail="Failed to load job metadata: Invalid JSON format")
        except HTTPException:
            raise
        except Exception as e:
            try:
                logger.error(f"Failed to load job metadata for {job_id}: {e}", exc_info=True)
            except Exception:  # noqa: BLE001 — broad catch intentional
                pass
            raise HTTPException(status_code=500, detail=f"Failed to load job metadata: {e}")

def append_event(job_id: str, event: Dict[str, Any]) -> None:
    """Append event to NDJSON log with thread safety."""
    import re
    if not job_id or not isinstance(job_id, str) or len(job_id) > 64 or not re.match(r'^[a-zA-Z0-9_\-]+$', job_id):
        logger.warning(f"Invalid job_id in append_event: {job_id}")
        return

    event = dict(event)
    event["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    
    try:
        configured_field_length = int(
            os.getenv("MAX_EVENT_FIELD_LENGTH", str(DEFAULT_EVENT_FIELD_LENGTH))
        )
        max_field_length = min(
            MAX_EVENT_FIELD_LENGTH_HARD,
            max(1, configured_field_length),
        )
    except (TypeError, ValueError):
        max_field_length = DEFAULT_EVENT_FIELD_LENGTH
    cmd_digest = None
    
    for key, value in list(event.items()):
        if isinstance(value, str) and len(value) > max_field_length:
            if key in ("command", "cmd"):
                cmd_digest = hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:12]
                event[key] = value[:max_field_length] + f"... [truncated, digest={cmd_digest}]"
    
    if cmd_digest is not None:
        event["cmd_digest"] = cmd_digest
    
    for key, value in list(event.items()):
        if isinstance(value, str) and len(value) > max_field_length and key not in ("command", "cmd", "cmd_digest"):
            event[key] = value[:max_field_length] + f"... [truncated {len(value) - max_field_length} chars]"
    
    event_json = json.dumps(event, ensure_ascii=False) + "\n"
    events_file = events_path(job_id)
    
    lock = _job_lock(job_id, _event_locks)
    
    with lock:
        with events_file.open("a", encoding="utf-8") as f:
            f.write(event_json)
        
        important_events = {
            "job_created", "command_end", "fs_write", "fs_read", "fs_list",
            "term_start", "term_send", "term_read", "term_stop",
            "ui_snapshot", "screenshot_capture",
            "approval_required", "approval_granted", "approval_used",
            "device_found", "device_exec_completed", "plan_completed",
            "api_request", "api_response"
        }
        if event.get("type") in important_events or event.get("level") == "error":
            # Push to background queue instead of spawning thread per event
            try:
                _context_queue.put_nowait((job_id, event))
            except Exception as e:
                logger.error(f"Failed to queue event for {job_id}: {e}")
        
    try:
        max_events_size_mb = int(os.getenv("MAX_EVENTS_SIZE_MB", "100"))
        if max_events_size_mb > 0 and events_file.exists():
            size_mb = events_file.stat().st_size / (1024 * 1024)
            if size_mb > max_events_size_mb:
                def rotate_async():
                    try:
                        with events_file.open("rb") as f:
                            f.seek(0, 2)
                            total_size = f.tell()
                            f.seek(total_size // 2, 0)
                            chunk = f.read(65536)
                            nl_pos = chunk.find(b"\n")
                            if nl_pos >= 0:
                                keep_from = total_size // 2 + nl_pos + 1
                                f.seek(keep_from, 0)
                                new_content = f.read()
                                temp_file = events_file.with_suffix(".tmp")
                                with temp_file.open("wb") as out:
                                    out.write(new_content)
                                temp_file.replace(events_file)
                    except Exception:
                        pass
                threading.Thread(target=rotate_async, daemon=True).start()
    except Exception:
        pass

def _last_stream_kind(path: pathlib.Path) -> Optional[str]:
    """Return the final persisted stream-event kind without loading large text."""

    if not path.exists():
        return None

    # A terminal ``done`` event can include a large model response.  Scan
    # backwards only until the beginning of its NDJSON line, then inspect the
    # small JSON prefix where ``kind`` is emitted by the append endpoint.
    chunk_size = 8 * 1024
    try:
        with path.open("rb") as handle:
            cursor = handle.seek(0, os.SEEK_END)
            buffered = b""
            while cursor > 0:
                read_size = min(chunk_size, cursor)
                cursor -= read_size
                handle.seek(cursor)
                buffered = handle.read(read_size) + buffered
                trimmed = buffered.rstrip(b"\r\n")
                if not trimmed:
                    return None

                line_start = trimmed.rfind(b"\n")
                if line_start >= 0:
                    prefix = trimmed[line_start + 1 : line_start + 4097]
                    break
                if cursor == 0:
                    prefix = trimmed[:4096]
                    break
            else:
                return None
    except OSError:
        return None

    match = re.search(rb'"kind"\s*:\s*"([^"]+)"', prefix)
    if match is None:
        return None
    return match.group(1).decode("utf-8", errors="replace")


def append_stream_log(stream_id: str, entry: Dict[str, Any]) -> bool:
    """Append one stream event, rejecting stale updates after a terminal event.

    Browser transport requests are independent and may arrive out of order. A
    delayed full snapshot after ``done`` must never be appended as a fresh
    delta, because the bridge would concatenate it onto a completed native
    block. The terminal guard is derived from the persisted NDJSON tail, so it
    survives a process restart instead of relying on a second in-memory cache.
    """
    entry = dict(entry)
    if "ts" not in entry:
        entry["ts"] = time.time()
    p = stream_log_path(stream_id)
    lock = _job_lock(stream_id, _stream_locks)

    with lock:
        # ``done``, an explicit continuation failure, and a server timeout are
        # terminal for a generated browser stream. For an active stream,
        # _stream_last_text is already authoritative in this process, so avoid
        # rescanning the NDJSON tail for every provider snapshot. If there is
        # no in-memory baseline (first event, restart, or a terminal stream),
        # read the durable tail once to preserve restart/late-event fencing.
        if stream_id not in _stream_last_text and _last_stream_kind(p) in _TERMINAL_STREAM_KINDS:
            return False

        # Structured provider events are part of the durable stream contract,
        # but they are not cumulative text. Persist them without changing the
        # text baseline so the next snapshot/delta is diffed against the same
        # provider text that preceded the structured event.
        if entry.get("kind") == "tool_call":
            entry["text"] = ""
            entry["delta"] = ""
            log_line = json.dumps(entry, ensure_ascii=False) + "\n"
            with p.open("a", encoding="utf-8") as f:
                f.write(log_line)
            return True

        full_text = entry.get("text", "")
        last_text = _stream_last_text.get(stream_id, "")
        is_terminal = entry.get("kind") in _TERMINAL_STREAM_KINDS
        is_snapshot = entry.get("kind") == "snapshot"
        is_retry_marker = entry.get("kind") == "retrying"
        preserve_full_snapshot = False

        # ``retrying`` is a control-plane marker. It must not replace the
        # provider's last full snapshot: the next DeepSeek continuation can
        # arrive under a new provider stream_id while still targeting the same
        # BackendOS task_id. Keeping the baseline lets the following full
        # snapshot be diffed against the original logical stream instead of
        # being treated as a provider rewrite.
        if is_retry_marker:
            entry["delta"] = full_text
            log_line = json.dumps(entry, ensure_ascii=False) + "\n"
            with p.open("a", encoding="utf-8") as f:
                f.write(log_line)
            return True

        if is_snapshot and last_text:
            if last_text.startswith(full_text):
                # A stale/equal full snapshot contains no information the
                # bridge has not already seen. Dropping it is safer than
                # replaying it as a second delta.
                return False
            if not full_text.startswith(last_text):
                # The provider revised the snapshot rather than extending it.
                # Keep its full text so StreamOrchestrator can reset its
                # cumulative buffer instead of concatenating incompatible text.
                delta = full_text
                preserve_full_snapshot = True
            else:
                delta = full_text[len(last_text):]
        elif full_text.startswith(last_text):
            delta = full_text[len(last_text):]
        else:
            delta = full_text

        if not delta and not is_terminal:
            return False

        if is_terminal:
            _stream_last_text.pop(stream_id, None)
        else:
            _stream_last_text[stream_id] = full_text

        entry["delta"] = delta
        if not is_terminal and not preserve_full_snapshot:
            entry["text"] = ""

        log_line = json.dumps(entry, ensure_ascii=False) + "\n"
        with p.open("a", encoding="utf-8") as f:
            f.write(log_line)

    try:
        max_size_mb = int(os.getenv("MAX_STREAM_SIZE_MB", "50"))
        if max_size_mb > 0 and p.stat().st_size > max_size_mb * 1024 * 1024:
            def rotate_stream_async():
                try:
                    with p.open("rb") as f:
                        f.seek(0, 2)
                        total = f.tell()
                        f.seek(max(0, total - (max_size_mb * 1024 * 1024 // 4)))
                        f.read(1024)
                        rest = f.read()
                        temp = p.with_suffix(".tmp")
                        temp.write_bytes(rest)
                        temp.replace(p)
                except Exception:  # noqa: BLE001 — broad catch intentional
                    pass
            threading.Thread(target=rotate_stream_async, daemon=True).start()
    except Exception:  # noqa: BLE001 — broad catch intentional
        pass

    return True
