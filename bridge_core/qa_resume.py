"""In-process rendezvous between checkpoint QA and the client-facing stream."""

from __future__ import annotations

import asyncio
from typing import Any, Optional


_RESUME_WAITERS: dict[str, asyncio.Future[Optional[str]]] = {}
_QA_PARENT_STREAMS: dict[str, str] = {}


def register_qa_resume(parent_stream_job_id: str) -> asyncio.Future[Optional[str]]:
    """Register the open chat stream that must receive the QA continuation."""

    key = str(parent_stream_job_id)
    existing = _RESUME_WAITERS.get(key)
    if existing is not None and not existing.done():
        return existing
    future: asyncio.Future[Optional[str]] = asyncio.get_running_loop().create_future()
    _RESUME_WAITERS[key] = future
    return future


def bind_qa_job(qa_job_id: str, parent_stream_job_id: str) -> None:
    _QA_PARENT_STREAMS[str(qa_job_id)] = str(parent_stream_job_id)


def parent_stream_for_qa_job(qa_job_id: str) -> Optional[str]:
    return _QA_PARENT_STREAMS.get(str(qa_job_id))


def has_qa_resume(parent_stream_job_id: str) -> bool:
    future = _RESUME_WAITERS.get(str(parent_stream_job_id))
    return future is not None and not future.done()


def resolve_qa_job(qa_job_id: str, continuation_job_id: Optional[str]) -> bool:
    """Resolve and remove a QA-to-client rendezvous, if the client is waiting."""

    qa_key = str(qa_job_id)
    parent_key = _QA_PARENT_STREAMS.pop(qa_key, None)
    if parent_key is None:
        return False
    future = _RESUME_WAITERS.pop(parent_key, None)
    if future is None or future.done():
        return False
    future.set_result(str(continuation_job_id) if continuation_job_id else None)
    return True


def cancel_qa_resume(parent_stream_job_id: str) -> None:
    parent_key = str(parent_stream_job_id)
    _RESUME_WAITERS.pop(parent_key, None)
    for qa_job_id, bound_parent in list(_QA_PARENT_STREAMS.items()):
        if bound_parent == parent_key:
            _QA_PARENT_STREAMS.pop(qa_job_id, None)


def clear_qa_resume_state() -> None:
    """Test/process-reset hook; no persistent state is stored here."""

    for future in _RESUME_WAITERS.values():
        if not future.done():
            future.cancel()
    _RESUME_WAITERS.clear()
    _QA_PARENT_STREAMS.clear()
