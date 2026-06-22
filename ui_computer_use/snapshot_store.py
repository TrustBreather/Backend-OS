"""
UI Computer Use Runtime — In-memory snapshot store.

Thread-safe LRU cache with TTL eviction. Snapshots are identified by
snapshot_id and held for ttl_sec seconds (default 15 min).
"""
from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict
from typing import Optional

from .models import UISnapshotState


def new_snapshot_id() -> str:
    """Generate a stable, sortable snapshot ID."""
    return f"snap_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"


class SnapshotStore:
    """
    In-memory snapshot store with LRU eviction and TTL.

    Parameters
    ----------
    max_items:  Maximum number of snapshots to keep. Oldest removed first.
    ttl_sec:    Time-to-live in seconds. Expired snapshots are lazily evicted.
    """

    def __init__(self, max_items: int = 100, ttl_sec: int = 900) -> None:
        self.max_items = max_items
        self.ttl_sec = ttl_sec
        self._lock = threading.RLock()
        self._items: OrderedDict[str, UISnapshotState] = OrderedDict()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def put(self, snapshot: UISnapshotState) -> None:
        """Insert or update a snapshot, evicting stale / excess items."""
        with self._lock:
            self._gc_locked()
            self._items[snapshot.snapshot_id] = snapshot
            self._items.move_to_end(snapshot.snapshot_id)
            while len(self._items) > self.max_items:
                self._items.popitem(last=False)

    def get(self, snapshot_id: str) -> Optional[UISnapshotState]:
        """Retrieve a snapshot by ID, or None if not found / expired."""
        with self._lock:
            self._gc_locked()
            item = self._items.get(snapshot_id)
            if item is not None:
                self._items.move_to_end(snapshot_id)
            return item

    def latest_for_job(self, job_id: str) -> Optional[UISnapshotState]:
        """Return newest non-expired snapshot for a job."""
        with self._lock:
            self._gc_locked()
            candidates = [snap for snap in self._items.values() if snap.job_id == job_id]
            if not candidates:
                return None
            return max(candidates, key=lambda s: s.created_at)

    def previous_for_job(self, job_id: str, snapshot_id: str) -> Optional[UISnapshotState]:
        """Return snapshot immediately before snapshot_id within the same job."""
        with self._lock:
            self._gc_locked()
            current = self._items.get(snapshot_id)
            if current is None:
                return None
            candidates = [
                snap for snap in self._items.values()
                if snap.job_id == job_id and snap.created_at < current.created_at
            ]
            if not candidates:
                return None
            return max(candidates, key=lambda s: s.created_at)

    def remove(self, snapshot_id: str) -> None:
        """Explicitly delete a snapshot."""
        with self._lock:
            self._items.pop(snapshot_id, None)

    def clear(self) -> None:
        """Remove all snapshots (useful in tests)."""
        with self._lock:
            self._items.clear()

    def size(self) -> int:
        with self._lock:
            return len(self._items)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _gc_locked(self) -> None:
        """Evict expired snapshots. Must be called while holding _lock."""
        now = time.time()
        expired = [
            sid
            for sid, snap in self._items.items()
            if now - snap.created_at > self.ttl_sec
        ]
        for sid in expired:
            self._items.pop(sid, None)


# ---------------------------------------------------------------------------
# Module-level singleton — imported everywhere that needs snapshot lookup.
# ---------------------------------------------------------------------------
SNAPSHOT_STORE: SnapshotStore = SnapshotStore()
