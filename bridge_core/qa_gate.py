"""Exact-parent QA gate shared by the checkpoint producer and next chat turn."""

from __future__ import annotations

import threading
import time
import uuid
import re
from dataclasses import dataclass
from typing import Any, Optional


QA_GATE_TTL_SECONDS = 15 * 60
QA_GATE_MAX_REPORT_CHARS = 100_000


@dataclass
class QAGate:
    gate_id: str
    parent_stream_job_id: str
    parent_tab_id: int
    conversation_key: str
    created_at: float
    status: str = "pending"
    qa_job_id: Optional[str] = None
    verdict: str = ""
    report: str = ""
    claim_id: Optional[str] = None
    claimed_at: Optional[float] = None


@dataclass(frozen=True)
class QAGateClaim:
    claim_id: str
    gate_id: str
    parent_stream_job_id: str
    parent_tab_id: int
    conversation_key: str
    qa_job_id: str
    verdict: str
    report: str


_LOCK = threading.RLock()
_GATES: dict[str, QAGate] = {}
_QA_TO_GATE: dict[str, str] = {}


def parse_qa_verdict(report: str) -> str:
    """Parse the backend-owned verdict field without changing the report body."""

    if not isinstance(report, str):
        return "UNKNOWN"
    first_line = next((line.strip() for line in report.splitlines() if line.strip()), "")
    match = re.fullmatch(r"\[(PASS|FAIL|BLOCKED)\]", first_line.upper())
    return match.group(1) if match else "UNKNOWN"


def derive_conversation_key(body: Any, tab_id: int) -> str:
    """Use an explicit client conversation id; fall back to the exact tab."""

    body = body if isinstance(body, dict) else {}
    metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
    for key in ("conversation_id", "session_id", "thread_id", "chat_id"):
        value = body.get(key)
        if value is None:
            value = metadata.get(key)
        if value is not None and str(value).strip():
            return f"id:{str(value).strip()}"
    return f"tab:{int(tab_id)}"


def _expire_locked(now: Optional[float] = None) -> None:
    now = time.time() if now is None else now
    expired = [
        gate_id
        for gate_id, gate in _GATES.items()
        if now - gate.created_at > QA_GATE_TTL_SECONDS
    ]
    for gate_id in expired:
        gate = _GATES.pop(gate_id, None)
        if gate and gate.qa_job_id:
            _QA_TO_GATE.pop(gate.qa_job_id, None)


def register_checkpoint(
    parent_stream_job_id: str,
    parent_tab_id: int,
    conversation_key: str,
) -> str:
    """Create one gate for a checkpoint; duplicate registration is idempotent."""

    with _LOCK:
        _expire_locked()
        for gate in _GATES.values():
            if (
                gate.parent_stream_job_id == str(parent_stream_job_id)
                and gate.parent_tab_id == int(parent_tab_id)
                and gate.conversation_key == str(conversation_key)
                and gate.status in {"pending", "ready", "claimed"}
            ):
                return gate.gate_id
        gate_id = f"qa-gate-{uuid.uuid4().hex[:12]}"
        _GATES[gate_id] = QAGate(
            gate_id=gate_id,
            parent_stream_job_id=str(parent_stream_job_id),
            parent_tab_id=int(parent_tab_id),
            conversation_key=str(conversation_key),
            created_at=time.time(),
        )
        return gate_id


def bind_qa_job(qa_job_id: str, parent_stream_job_id: str) -> bool:
    with _LOCK:
        gate = next(
            (
                item
                for item in _GATES.values()
                if item.parent_stream_job_id == str(parent_stream_job_id)
                and item.status in {"pending", "ready", "claimed"}
            ),
            None,
        )
        if gate is None:
            return False
        if gate.qa_job_id is not None:
            return str(gate.qa_job_id) == str(qa_job_id)
        gate.qa_job_id = str(qa_job_id)
        _QA_TO_GATE[str(qa_job_id)] = gate.gate_id
        return True


def complete_qa_job(qa_job_id: str, report: str) -> bool:
    """Store a QA result for the matching future client request."""

    with _LOCK:
        gate_id = _QA_TO_GATE.get(str(qa_job_id))
        gate = _GATES.get(gate_id) if gate_id else None
        if gate is None or gate.status not in {"pending", "ready"}:
            return False
        report = str(report or "")
        gate.report = report[:QA_GATE_MAX_REPORT_CHARS]
        gate.verdict = parse_qa_verdict(report)
        gate.status = "ready"
        return True


def claim_for_request(tab_id: int, conversation_key: str) -> Optional[QAGateClaim]:
    """Claim the oldest ready gate for this exact tab/conversation."""

    with _LOCK:
        _expire_locked()
        candidates = sorted(
            [
                gate
                for gate in _GATES.values()
                if gate.status in {"pending", "ready"}
                and gate.parent_tab_id == int(tab_id)
                and gate.conversation_key == str(conversation_key)
                and gate.qa_job_id
            ],
            key=lambda item: item.created_at,
        )
        if not candidates or candidates[0].status != "ready":
            return None
        gate = candidates[0]
        claim_id = f"qa-claim-{uuid.uuid4().hex[:12]}"
        gate.status = "claimed"
        gate.claim_id = claim_id
        gate.claimed_at = time.time()
        return QAGateClaim(
            claim_id=claim_id,
            gate_id=gate.gate_id,
            parent_stream_job_id=gate.parent_stream_job_id,
            parent_tab_id=gate.parent_tab_id,
            conversation_key=gate.conversation_key,
            qa_job_id=str(gate.qa_job_id),
            verdict=gate.verdict,
            report=gate.report,
        )


def ack_claim(claim_id: Optional[str]) -> bool:
    if not claim_id:
        return False
    with _LOCK:
        gate = next((item for item in _GATES.values() if item.claim_id == claim_id), None)
        if gate is None:
            return False
        _GATES.pop(gate.gate_id, None)
        if gate.qa_job_id:
            _QA_TO_GATE.pop(gate.qa_job_id, None)
        return True


def release_claim(claim_id: Optional[str]) -> bool:
    if not claim_id:
        return False
    with _LOCK:
        gate = next((item for item in _GATES.values() if item.claim_id == claim_id), None)
        if gate is None:
            return False
        gate.status = "ready"
        gate.claim_id = None
        gate.claimed_at = None
        return True


def cancel_checkpoint(parent_stream_job_id: str) -> None:
    with _LOCK:
        for gate_id, gate in list(_GATES.items()):
            if gate.parent_stream_job_id == str(parent_stream_job_id):
                _GATES.pop(gate_id, None)
                if gate.qa_job_id:
                    _QA_TO_GATE.pop(gate.qa_job_id, None)


def cancel_unbound_checkpoint(parent_stream_job_id: str) -> bool:
    """Remove only an unbound duplicate registration, never a live QA gate."""

    with _LOCK:
        for gate_id, gate in list(_GATES.items()):
            if (
                gate.parent_stream_job_id == str(parent_stream_job_id)
                and gate.qa_job_id is None
                and gate.status == "pending"
            ):
                _GATES.pop(gate_id, None)
                return True
    return False


def clear_gate_state() -> None:
    with _LOCK:
        _GATES.clear()
        _QA_TO_GATE.clear()
