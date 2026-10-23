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


def compact_context_tool_definition() -> dict:
    """Return the internal schema used when parsing the compaction control tool.

    The tool is described separately by ``build_tool_guidance`` and is not
    part of the caller-provided tool list.  Parser/recovery layers still need
    the same schema so a malformed provider envelope can receive normal
    schema feedback instead of being classified as an unknown tool.
    """

    return {
        "type": "function",
        "function": {
            "name": COMPACT_TOOL_NAME,
            "description": "BackendOS internal context handoff control.",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {
                        "type": "string",
                        "description": "Complete resumable working-memory checkpoint.",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Optional reason for the handoff.",
                    },
                },
                "required": ["summary"],
                "additionalProperties": False,
            },
        },
    }


AUTO_COMPACTION_PROMPT = (
    "[BACKENDOS AUTOMATIC CONTEXT HANDOFF — PREPARE]\n"
    "Treat this as a planning cue, not an immediate tool command. Continue the "
    "active task and tool-result loop; choose when a handoff best preserves continuity.\n"
    "Prefer a boundary after a meaningful tool result, when intent, state, evidence, remaining work, "
    "and next action are clear. Reassess later if not ready. Do not wait until every TODO/task/goal "
    "is complete or until final plain-text output closes the tool-result loop; if work remains, hand "
    "off before finalization so the next session can finish it.\n"
    "When ready, call `backendos_compact_context`. Its `summary` must be exhaustive, self-contained, "
    "and loss-minimizing—not short, abstract, or distilled. Preserve: user intent/corrections; "
    "chronology; completed/current/pending/superseded/failed work; exact files, paths, symbols, "
    "commands, parameters, APIs, values; tool calls/results, outputs, errors, retries; transitions, "
    "decisions, constraints, assumptions, risks, evidence, failure reasons, and exact next actions.\n"
    "Preserve each client's own TODOs/tasks/goals, priorities, stage, progress, blockers, and next "
    "action. If a TODO/planning tool or list exists, synchronize the handoff with it, preserve the "
    "active item/progress, reconcile new instructions, and avoid duplicates or restarts; otherwise "
    "preserve equivalent state here. Omit nothing material, keep exact values, maximize useful detail, "
    "and do not expose private hidden chain-of-thought. Use reason=automatic_turn_threshold. The "
    "next session should resume and finish."
)
AUTO_COMPACTION_REMINDER = (
    "[BACKENDOS CONTEXT HANDOFF — STILL PENDING]\n"
    "Choose a suitable point in the current task, now or after a later user message or tool result, "
    "and call `backendos_compact_context` before sending a final plain-text response while any "
    "TODO, task, or goal remains. Here, final plain-text means ending your turn without a tool call "
    "or waiting for a tool result; that would stop the current tool loop before unfinished work is "
    "handed off."
)
_TURN_STATE_TTL_SECONDS = 24 * 60 * 60
_MAX_TURN_STATES = 2048


@dataclass
class _TurnState:
    turns: int = 0
    prompt_armed: bool = False
    prompt_count: int = 0
    updated_at: float = 0.0
    tab_id: int | None = None
    threshold: int = 0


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
    *,
    tab_id: int | None = None,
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
        state.threshold = normalized_threshold
        if tab_id is not None:
            try:
                state.tab_id = int(tab_id)
            except (TypeError, ValueError):
                state.tab_id = None
        if not enabled or normalized_threshold < 1:
            return ""
        if not state.prompt_armed:
            if state.turns <= normalized_threshold:
                return ""
            state.prompt_armed = True
        state.prompt_count += 1
        return AUTO_COMPACTION_PROMPT if state.prompt_count == 1 else AUTO_COMPACTION_REMINDER


def get_client_turn_progress(
    tab_id: int | None,
    threshold: int,
    enabled: bool = True,
) -> dict:
    """Return read-only UI telemetry for the latest turn state of a tab.

    This function deliberately does not increment, arm, release, or reset a
    turn state.  The checkpoint decision remains owned exclusively by
    ``register_client_turn_and_maybe_prompt`` and the existing pipeline.
    """

    try:
        normalized_tab_id = int(tab_id) if tab_id is not None else None
    except (TypeError, ValueError):
        normalized_tab_id = None
    try:
        normalized_threshold = max(1, int(threshold))
    except (TypeError, ValueError):
        normalized_threshold = 1

    base = {
        "available": False,
        "enabled": bool(enabled),
        "tab_id": normalized_tab_id,
        "turns": 0,
        "threshold": normalized_threshold,
        "progress": 0.0,
        "state": "disabled" if not enabled else "unknown",
        "updated_at": None,
    }
    if normalized_tab_id is None or not enabled:
        return base

    now = time.time()
    with _TURN_STATE_LOCK:
        _expire_turn_states_locked(now)
        matching_states = [
            state
            for state in _TURN_STATES.values()
            if state.tab_id == normalized_tab_id
        ]
        if not matching_states:
            return base

        state = max(matching_states, key=lambda item: item.updated_at)
        turns = max(0, int(state.turns))
        state_threshold = state.threshold if state.threshold > 0 else normalized_threshold
        display_turns = min(turns, state_threshold)
        return {
            "available": True,
            "enabled": True,
            "tab_id": normalized_tab_id,
            "source": "v1_chat_completion",
            "turns": display_turns,
            "threshold": state_threshold,
            "progress": min(1.0, display_turns / state_threshold),
            "state": "pending" if state.prompt_armed else "tracking",
            "updated_at": int(state.updated_at * 1000),
        }


def get_latest_client_turn_progress(threshold: int, enabled: bool = True) -> dict:
    """Return progress for the most recently observed v1 chat client round.

    The latest state is selected only from states recorded by
    ``register_client_turn_and_maybe_prompt``.  The Extension therefore does
    not infer a client from registered-tab metadata or worker heartbeats.
    """

    if not enabled:
        return get_client_turn_progress(None, threshold, enabled=False)

    try:
        normalized_threshold = max(1, int(threshold))
    except (TypeError, ValueError):
        normalized_threshold = 1

    now = time.time()
    with _TURN_STATE_LOCK:
        _expire_turn_states_locked(now)
        matching_states = [
            state
            for state in _TURN_STATES.values()
            if state.tab_id is not None
        ]
        if not matching_states:
            return get_client_turn_progress(None, normalized_threshold, enabled=True)

        state = max(matching_states, key=lambda item: item.updated_at)
        turns = max(0, int(state.turns))
        state_threshold = state.threshold if state.threshold > 0 else normalized_threshold
        display_turns = min(turns, state_threshold)
        return {
            "available": True,
            "enabled": True,
            "tab_id": state.tab_id,
            "source": "v1_chat_completion",
            "turns": display_turns,
            "threshold": state_threshold,
            "progress": min(1.0, display_turns / state_threshold),
            "state": "pending" if state.prompt_armed else "tracking",
            "updated_at": int(state.updated_at * 1000),
        }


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
