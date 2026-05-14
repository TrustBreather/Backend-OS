import time
import uuid
import threading
import pathlib
from typing import Dict, Any, Optional

# Global state for public file tickets (used by openaiFileResponse)
_PUBLIC_FILE_TICKETS: Dict[str, Dict[str, Any]] = {}
_PUBLIC_FILE_TICKETS_LOCK = threading.Lock()

def prune_expired_public_tickets(now: Optional[float] = None) -> None:
    now = now or time.time()
    with _PUBLIC_FILE_TICKETS_LOCK:
        expired = [k for k, v in _PUBLIC_FILE_TICKETS.items() if v.get("exp", 0) <= now]
        for k in expired:
            _PUBLIC_FILE_TICKETS.pop(k, None)

def create_public_ticket(path: pathlib.Path, filename: str, mime_type: str, ttl_sec: int = 600, ticket_id: Optional[str] = None) -> str:
    prune_expired_public_tickets()
    ticket = ticket_id or uuid.uuid4().hex
    with _PUBLIC_FILE_TICKETS_LOCK:
        _PUBLIC_FILE_TICKETS[ticket] = {
            "path": str(path),
            "filename": filename,
            "mime_type": mime_type,
            "exp": time.time() + ttl_sec,
        }
    return ticket

def get_public_ticket(ticket: str) -> Optional[Dict[str, Any]]:
    prune_expired_public_tickets()
    with _PUBLIC_FILE_TICKETS_LOCK:
        return _PUBLIC_FILE_TICKETS.get(ticket)
