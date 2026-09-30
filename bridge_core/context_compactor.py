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
    path = _snapshot_dir() / f"{context_id}.json"
    payload = {
        "context_id": context_id,
        "tab_id": int(tab_id),
        "reason": str(reason or ""),
        "created_at": created_at,
        "summary": summary,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return ContextSnapshot(
        context_id=context_id,
        tab_id=int(tab_id),
        summary=summary,
        path=path,
        created_at=created_at,
    )


def build_compaction_bootstrap(snapshot: ContextSnapshot, previous_tab_id: int) -> str:
    """Create the first prompt for the replacement provider tab."""
    return (
        "[BACKENDOS CONTEXT ROTATION — CONTINUE SESSION]\n"
        "This is a continuation of an existing conversation after BackendOS compacted its browser context. "
        "Treat the snapshot below as authoritative working memory. Do not ask the user to repeat it. "
        "Continue the user's task normally from this state. Do not mention the tab rotation unless asked.\n\n"
        f"context_id={snapshot.context_id}\n"
        f"previous_tab_id={int(previous_tab_id)}\n"
        "[BEGIN BACKENDOS CONTEXT SNAPSHOT]\n"
        f"{snapshot.summary}\n"
        "[END BACKENDOS CONTEXT SNAPSHOT]\n\n"
        "[BACKENDOS CONTEXT ROTATION — END]\n"
    )
