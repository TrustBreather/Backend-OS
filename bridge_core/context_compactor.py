"""Native browser-context rotation for long-running BackendOS sessions."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path


COMPACT_TOOL_NAME = "backendos_compact_context"
MAX_CONTEXT_SUMMARY_CHARS = 4 * 1024 * 1024


@dataclass(frozen=True)
class ContextSnapshot:
    context_id: str
    tab_id: int
    summary: str
    path: Path
    created_at: float


def _snapshot_dir() -> Path:
    directory = Path(__file__).resolve().parent.parent / ".gpt-agent" / "swarm" / "context_snapshots"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def save_context_snapshot(tab_id: int, summary: str, reason: str = "") -> ContextSnapshot:
    """Persist a bounded summary before a browser tab is rotated."""
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("backendos_compact_context requires a non-empty summary")

    summary = summary.strip()
    if len(summary) > MAX_CONTEXT_SUMMARY_CHARS:
        raise ValueError(
            f"context summary exceeds the {MAX_CONTEXT_SUMMARY_CHARS} character limit"
        )

    created_at = time.time()
    context_id = f"ctx-{uuid.uuid4().hex[:12]}"
    snapshot_dir = _snapshot_dir()
    metadata_path = snapshot_dir / f"{context_id}.json"
    readable_path = snapshot_dir / f"{context_id}.md"
    payload = {
        "context_id": context_id,
        "tab_id": int(tab_id),
        "reason": str(reason or ""),
        "created_at": created_at,
        "summary": summary,
    }
    # Keep the structured JSON artifact for durable metadata and compatibility,
    # but hand the model a plain-text snapshot.  JSON escapes embedded newlines
    # inside one long `summary` line, which causes line-limited file readers to
    # inject truncation markers into otherwise complete checkpoints.
    metadata_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    readable_path.write_text(summary + "\n", encoding="utf-8")
    return ContextSnapshot(
        context_id=context_id,
        tab_id=int(tab_id),
        summary=summary,
        path=readable_path,
        created_at=created_at,
    )


def build_compaction_bootstrap(snapshot: ContextSnapshot, previous_tab_id: int) -> str:
    """Create the first prompt for the replacement provider tab."""
    snapshot_path = snapshot.path.resolve()
    return (
        "[BACKENDOS CONTEXT ROTATION — CONTINUE SESSION]\n"
        "Read the snapshot first.\n"
        f"snapshot_path={snapshot_path}\n"
        "[BACKENDOS CONTEXT ROTATION — END]\n"
    )
