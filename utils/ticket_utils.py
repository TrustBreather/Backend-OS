import os
import uuid
import time
import threading
import logging
import pathlib
from typing import Dict, Any, Optional

logger = logging.getLogger(__name__)

from collections import OrderedDict

# Global ticket registry (for simplicity in this modular architecture)
# In production, this should use Redis or a DB
MAX_TICKETS = 1000
_public_tickets: OrderedDict = OrderedDict()
_ticket_lock = threading.Lock()

def create_public_ticket(file_path: pathlib.Path, display_name: str, content_type: str, ttl_sec: int = 1200) -> str:
    """Create a temporary public access ticket for a file."""
    ticket_id = f"tk_{uuid.uuid4().hex}"
    expires_at = time.time() + ttl_sec
    
    with _ticket_lock:
        if len(_public_tickets) >= MAX_TICKETS:
            # Clean up the oldest ticket
            _public_tickets.popitem(last=False)
            
        _public_tickets[ticket_id] = {
            "path": file_path,
            "name": display_name,
            "type": content_type,
            "expires": expires_at
        }
    
    return ticket_id

def get_ticket_info(ticket_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve ticket info if valid and not expired."""
    with _ticket_lock:
        ticket = _public_tickets.get(ticket_id)
        if not ticket:
            return None
        
        if time.time() > ticket["expires"]:
            _public_tickets.pop(ticket_id, None)
            return None
            
        # Update LRU status
        _public_tickets.move_to_end(ticket_id)
        
        return ticket

def cleanup_expired_tickets():
    """Remove expired tickets from the registry."""
    now = time.time()
    with _ticket_lock:
        to_remove = [tid for tid, info in _public_tickets.items() if now > info["expires"]]
        for tid in to_remove:
            _public_tickets.pop(tid, None)
