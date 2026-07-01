"""Per-job context store for UI Control Engine."""
from __future__ import annotations

import hashlib
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from ui_computer_use_contract.ui_models import UIBaseResponse, UIElementCU, UISnapshotState
from ui_computer_use.snapshot_store import SNAPSHOT_STORE

from .budgets import make_observe_request
from .models import UIActionCandidate, UIElementIdentity, UIEngineContextRequest, UIEngineContextResponse, UIEngineGoal


class UIJobContext(BaseModel):
    job_id: str
    created_at: float
    updated_at: float
    latest_snapshot_id: Optional[str] = None
    snapshot_ids: List[str] = Field(default_factory=list)
    element_memory: Dict[str, UIElementIdentity] = Field(default_factory=dict)
    last_focus_ref_id: Optional[str] = None
    last_goal: Optional[UIEngineGoal] = None
    last_successful_action: Optional[UIActionCandidate] = None
    consecutive_failures: int = 0
    trace_ids: List[str] = Field(default_factory=list)
    notes: List[str] = Field(default_factory=list)


def normalize_label(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().lower())


def _short_hash(value: str, length: int = 16) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="ignore")).hexdigest()[:length]


def _label_for_element(element: UIElementCU) -> str:
    direct = element.name or element.text or element.value or element.description
    if direct:
        return direct
    if element.nearby_text:
        return " ".join(text for text in element.nearby_text if text)
    return ""


def bucket_rect(element: UIElementCU, bucket_size: int = 24) -> str:
    if not element.rect:
        return ""
    rect = element.rect
    return "|".join(str(int(value / bucket_size)) for value in (rect.x, rect.y, rect.width, rect.height))


def compute_stable_id(element: UIElementCU) -> str:
    label = normalize_label(_label_for_element(element))
    raw = "|".join(
        [
            str(element.role or ""),
            label,
            str(element.automation_id or ""),
            str(element.control_id or ""),
            str(element.class_name or ""),
            bucket_rect(element),
        ]
    )
    return _short_hash(raw)


def _identity_from_element(element: UIElementCU, snapshot: UISnapshotState) -> UIElementIdentity:
    label = normalize_label(_label_for_element(element))
    rect_bucket = bucket_rect(element)
    return UIElementIdentity(
        stable_id=compute_stable_id(element),
        last_ref_id=element.ref_id,
        last_snapshot_id=snapshot.snapshot_id,
        role=str(element.role or "unknown"),
        label=label,
        automation_id=element.automation_id,
        control_id=element.control_id,
        class_name=element.class_name,
        rect_hash=_short_hash(rect_bucket, 12) if rect_bucket else None,
        text_hash=_short_hash(label, 12) if label else None,
        seen_count=1,
        last_seen_at=snapshot.created_at,
    )


class UIContextStore:
    def __init__(self, max_jobs: int = 200, max_snapshots_per_job: int = 50) -> None:
        self.max_jobs = max_jobs
        self.max_snapshots_per_job = max_snapshots_per_job
        self._jobs: "OrderedDict[str, UIJobContext]" = OrderedDict()
        self._lock = threading.RLock()

    def get_or_create(self, job_id: str) -> UIJobContext:
        now = time.time()
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                job = UIJobContext(job_id=job_id, created_at=now, updated_at=now)
                self._jobs[job_id] = job
                self._gc_locked()
            else:
                self._jobs.move_to_end(job_id)
            return job

    def get(self, job_id: str) -> Optional[UIJobContext]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                self._jobs.move_to_end(job_id)
            return job

    def update_from_snapshot(self, snapshot: UISnapshotState) -> UIJobContext:
        with self._lock:
            job = self.get_or_create(snapshot.job_id)
            job.updated_at = time.time()
            job.latest_snapshot_id = snapshot.snapshot_id
            if snapshot.snapshot_id not in job.snapshot_ids:
                job.snapshot_ids.append(snapshot.snapshot_id)
            if len(job.snapshot_ids) > self.max_snapshots_per_job:
                job.snapshot_ids = job.snapshot_ids[-self.max_snapshots_per_job :]
            focused = next((e for e in snapshot.elements if e.focused), None)
            job.last_focus_ref_id = focused.ref_id if focused else job.last_focus_ref_id
            for element in snapshot.elements:
                if not element.ref_id:
                    continue
                identity = _identity_from_element(element, snapshot)
                existing = job.element_memory.get(identity.stable_id)
                if existing is None:
                    job.element_memory[identity.stable_id] = identity
                else:
                    existing.last_ref_id = element.ref_id
                    existing.last_snapshot_id = snapshot.snapshot_id
                    existing.last_seen_at = snapshot.created_at
                    existing.seen_count += 1
                    if identity.label:
                        existing.label = identity.label
            self._jobs[snapshot.job_id] = job
            self._jobs.move_to_end(snapshot.job_id)
            self._gc_locked()
            return job

    def remember_trace(self, job_id: str, trace_id: str) -> None:
        with self._lock:
            job = self.get_or_create(job_id)
            if trace_id not in job.trace_ids:
                job.trace_ids.append(trace_id)
            job.trace_ids = job.trace_ids[-100:]
            job.updated_at = time.time()

    def record_result(
        self,
        job_id: str,
        goal: Optional[UIEngineGoal],
        action: Optional[UIActionCandidate],
        success: bool,
        note: Optional[str] = None,
    ) -> UIJobContext:
        with self._lock:
            job = self.get_or_create(job_id)
            job.last_goal = goal
            if success:
                job.consecutive_failures = 0
                if action is not None:
                    job.last_successful_action = action
            else:
                job.consecutive_failures += 1
            if note:
                job.notes.append(note)
                job.notes = job.notes[-25:]
            job.updated_at = time.time()
            return job

    def reset(self, job_id: str) -> None:
        with self._lock:
            self._jobs.pop(job_id, None)

    def export_memory(self, job_id: str, include_trace_summary: bool = True) -> Dict[str, Any]:
        with self._lock:
            job = self.get(job_id)
            if job is None:
                return {}
            elements = sorted(job.element_memory.values(), key=lambda item: (item.last_seen_at, item.seen_count), reverse=True)
            payload: Dict[str, Any] = {
                "job_id": job.job_id,
                "latest_snapshot_id": job.latest_snapshot_id,
                "snapshot_ids": job.snapshot_ids[-10:],
                "last_focus_ref_id": job.last_focus_ref_id,
                "last_successful_action": job.last_successful_action.model_dump() if job.last_successful_action else None,
                "consecutive_failures": job.consecutive_failures,
                "elements": [item.model_dump() for item in elements[:80]],
                "notes": job.notes[-10:],
            }
            if include_trace_summary:
                payload["trace_ids"] = job.trace_ids[-20:]
            return payload

    def _gc_locked(self) -> None:
        while len(self._jobs) > self.max_jobs:
            self._jobs.popitem(last=False)


UI_CONTEXT_STORE = UIContextStore()


def _resolve_context_snapshot(req: UIEngineContextRequest) -> UISnapshotState:
    if req.snapshot_id:
        snapshot = SNAPSHOT_STORE.get(req.snapshot_id)
        if snapshot is not None:
            return snapshot
    job = UI_CONTEXT_STORE.get(req.job_id)
    if job and job.latest_snapshot_id:
        snapshot = SNAPSHOT_STORE.get(job.latest_snapshot_id)
        if snapshot is not None:
            return snapshot
    latest = SNAPSHOT_STORE.latest_for_job(req.job_id)
    if latest is not None:
        return latest
    from ui_computer_use.perception import build_observation

    snapshot = build_observation(make_observe_request(req.job_id, "light"))
    SNAPSHOT_STORE.put(snapshot)
    return snapshot


def build_engine_context_response(req: UIEngineContextRequest) -> UIEngineContextResponse:
    from .summarizer import build_context_frame

    snapshot = _resolve_context_snapshot(req)
    context = UI_CONTEXT_STORE.update_from_snapshot(snapshot)
    frame = build_context_frame(req.job_id, snapshot, goal=context.last_goal, max_elements=req.max_elements if req.compact else min(req.max_elements, 200))
    memory = UI_CONTEXT_STORE.export_memory(req.job_id, include_trace_summary=req.include_trace_summary) if req.include_memory else {}
    return UIEngineContextResponse(
        status="OK",
        job_id=req.job_id,
        summary=f"Built UI engine context for snapshot {snapshot.snapshot_id}.",
        context_frame=frame,
        memory=memory,
        suggested_next="Use ui.engine.step for the next control action.",
    )


def reset_engine_context(job_id: str) -> UIBaseResponse:
    UI_CONTEXT_STORE.reset(job_id)
    return UIBaseResponse(
        status="OK",
        job_id=job_id,
        summary="UI engine context reset.",
        suggested_next="Call ui.engine.context or ui.engine.step to start a fresh context.",
    )
