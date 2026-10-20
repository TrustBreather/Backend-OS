"""Native browser-context rotation for long-running BackendOS sessions."""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path


COMPACT_TOOL_NAME = "backendos_compact_context"
MAX_CONTEXT_SUMMARY_CHARS = 4 * 1024 * 1024
AUTO_COMPACTION_PROMPT = (
    "[BACKENDOS AUTOMATIC CONTEXT HANDOFF — PREPARE]\n"
    "The current client session is becoming long. Treat this as a gentle planning signal, not an "
    "immediate command to call a tool. Continue the active task and its client-to-LLM tool-result "
    "loop normally, and decide for yourself when a handoff would preserve continuity best.\n"
    "A good time is usually after a meaningful tool result, when the current intent, state, evidence, "
    "remaining work, and next action can be recorded coherently. If compacting is not useful yet, "
    "continue the task and reassess later. Do not wait until every todo, task, or goal is complete "
    "and then close the loop with a final plain-text response.\n"
    "Here, done means the LLM emits only a plain-text final response instead of another tool call "
    "or a continuation that expects a client tool result. If meaningful work remains, prepare the "
    "handoff before that point so the next session can resume and finish the unfinished work.\n"
    "When you choose to compact, call `backendos_compact_context` and provide the handoff below. "
    "Prepare complete working context for the next session. The next session should resume and "
    "finish the task; it should not prepare another compaction just because it received this handoff.\n"
    "The `summary` argument must be an exhaustive, self-contained continuation dossier, "
    "not a short summary, abstract, or lossy distillation. Preserve maximum useful detail "
    "so the replacement tab can continue the task without reconstructing history.\n"
    "Include the complete user intent and every correction; the chronological work process; "
    "completed, current, pending, superseded, and failed work; exact files, paths, symbols, "
    "commands, parameters, APIs, values, tool calls, tool results, outputs, errors, retries, "
    "state transitions, decisions, compatibility constraints, assumptions, and unresolved risks; "
    "what was attempted and why it succeeded or failed; and the exact next actions in order.\n"
    "Do not omit details merely because they appear repetitive. Do not replace concrete evidence "
    "with general wording. Keep exact strings and values where they affect implementation or recovery. "
    "Write the longest useful checkpoint the available context allows, without exposing private "
    "hidden chain-of-thought; preserve observable decisions, evidence, state, failures, and recovery. "
    "Use reason=automatic_turn_threshold."
)
AUTO_COMPACTION_REMINDER = (
    "[BACKENDOS CONTEXT HANDOFF — NOTE] Reassess whether a handoff would help the active task. "
    "Continue normally if not; if useful, prepare it before a final plain-text response while "
    "meaningful work remains."
)
_TURN_STATE_TTL_SECONDS = 24 * 60 * 60
_MAX_TURN_STATES = 2048


@dataclass
class _TurnState:
    turns: int = 0
    prompt_armed: bool = False
    prompt_count: int = 0
    updated_at: float = 0.0


_TURN_STATE_LOCK = threading.RLock()
_TURN_STATES: dict[str, _TurnState] = {}


def _expire_turn_states_locked(now: float) -> None:
    expired = [
        key
        for key, state in _TURN_STATES.items()
        if now - state.updated_at > _TURN_STATE_TTL_SECONDS
    ]
    for key in expired:
        _TURN_STATES.pop(key, None)
    if len(_TURN_STATES) > _MAX_TURN_STATES:
        oldest = sorted(_TURN_STATES.items(), key=lambda item: item[1].updated_at)
        for key, _state in oldest[: len(_TURN_STATES) - _MAX_TURN_STATES]:
            _TURN_STATES.pop(key, None)


def register_client_turn_and_maybe_prompt(
    conversation_key: str,
    threshold: int,
    enabled: bool = True,
) -> str:
    """Count one client round trip and return the pending handoff prompt.

    The prompt is emitted on the request after the threshold is reached:
    threshold=100 means turns 1..100 are normal and turn 101 receives the
    handoff prompt.  Once armed, subsequent turns receive a shorter reminder
    until a successful rotation resets the state.
    """

    key = str(conversation_key or "").strip()
    if not key:
        return ""
    try:
        normalized_threshold = int(threshold)
    except (TypeError, ValueError):
        return ""
    now = time.time()
    with _TURN_STATE_LOCK:
        _expire_turn_states_locked(now)
        state = _TURN_STATES.setdefault(key, _TurnState(updated_at=now))
        state.turns += 1
        state.updated_at = now
        if not enabled or normalized_threshold < 1:
            return ""
        if not state.prompt_armed:
            if state.turns <= normalized_threshold:
                return ""
            state.prompt_armed = True
        state.prompt_count += 1
        return AUTO_COMPACTION_PROMPT if state.prompt_count == 1 else AUTO_COMPACTION_REMINDER


def reset_client_turns(conversation_key: str) -> None:
    """Start a fresh turn window after a successful context rotation."""

    key = str(conversation_key or "").strip()
    if not key:
        return
    with _TURN_STATE_LOCK:
        _TURN_STATES.pop(key, None)


def release_client_turn_prompt(conversation_key: str) -> None:
    """Allow a later request to retry after an automatic handoff failed."""

    key = str(conversation_key or "").strip()
    if not key:
        return
    with _TURN_STATE_LOCK:
        state = _TURN_STATES.get(key)
        if state is not None:
            state.prompt_armed = False
            state.prompt_count = 0
            state.updated_at = time.time()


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
