"""Trace store for UI Control Engine decisions and actions."""
from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict, defaultdict
from typing import Any, Dict, List, Optional

from .models import UIActionCandidate, UIActionTrace, UIEngineDebugTraceRequest, UIEngineDebugTraceResponse, UIEngineStepRequest, UIExecutionStatus


class UITraceStore:
    def __init__(self, max_traces: int = 1000) -> None:
        self.max_traces = max_traces
        self._lock = threading.RLock()
        self._traces: "OrderedDict[str, UIActionTrace]" = OrderedDict()
        self._job_index: Dict[str, List[str]] = defaultdict(list)
        self._run_index: Dict[str, List[str]] = defaultdict(list)

    def start_trace(self, req: UIEngineStepRequest) -> UIActionTrace:
        with self._lock:
            trace = UIActionTrace(
                trace_id=f"trace_{uuid.uuid4().hex[:16]}",
                job_id=req.job_id,
                step_index=len(self._job_index.get(req.job_id, [])),
                started_at=time.time(),
                goal=req.goal,
            )
            self._traces[trace.trace_id] = trace
            self._job_index[req.job_id].append(trace.trace_id)
            self._gc_locked()
            return trace

    def update_trace(
        self,
        trace_id: str,
        *,
        before_snapshot_id: Optional[str] = None,
        after_snapshot_id: Optional[str] = None,
        candidates: Optional[List[UIActionCandidate]] = None,
        chosen_action: Optional[UIActionCandidate] = None,
        execution_status: Optional[UIExecutionStatus] = None,
        verification: Optional[Dict[str, Any]] = None,
        recovery: Optional[Dict[str, Any]] = None,
        error_code: Optional[str] = None,
        summary: Optional[str] = None,
        raw_metrics: Optional[Dict[str, Any]] = None,
        end: bool = False,
    ) -> UIActionTrace:
        with self._lock:
            trace = self._traces[trace_id]
            if before_snapshot_id is not None:
                trace.before_snapshot_id = before_snapshot_id
            if after_snapshot_id is not None:
                trace.after_snapshot_id = after_snapshot_id
            if candidates is not None:
                trace.candidates = candidates
            if chosen_action is not None:
                trace.chosen_action = chosen_action
            if execution_status is not None:
                trace.execution_status = execution_status
            if verification is not None:
                trace.verification = verification
            if recovery is not None:
                trace.recovery = recovery
            if error_code is not None:
                trace.error_code = error_code
            if summary is not None:
                trace.summary = summary
            if raw_metrics is not None:
                trace.raw_metrics.update(raw_metrics)
            if end:
                trace.ended_at = time.time()
                trace.raw_metrics["duration_ms"] = round((trace.ended_at - trace.started_at) * 1000.0, 1)
            self._traces.move_to_end(trace_id)
            return trace

    def remember_run_trace(self, run_id: str, trace_id: str) -> None:
        with self._lock:
            self._run_index[run_id].append(trace_id)

    def get(self, trace_id: str) -> Optional[UIActionTrace]:
        with self._lock:
            trace = self._traces.get(trace_id)
            if trace is not None:
                self._traces.move_to_end(trace_id)
            return trace

    def list_for_job(self, job_id: str, limit: int = 20) -> List[UIActionTrace]:
        with self._lock:
            ids = self._job_index.get(job_id, [])[-limit:]
            return [self._traces[trace_id] for trace_id in ids if trace_id in self._traces]

    def list_for_run(self, run_id: str, limit: int = 20) -> List[UIActionTrace]:
        with self._lock:
            ids = self._run_index.get(run_id, [])[-limit:]
            return [self._traces[trace_id] for trace_id in ids if trace_id in self._traces]

    def latest_for_job(self, job_id: str) -> Optional[UIActionTrace]:
        traces = self.list_for_job(job_id, limit=1)
        return traces[-1] if traces else None

    def _gc_locked(self) -> None:
        while len(self._traces) > self.max_traces:
            trace_id, trace = self._traces.popitem(last=False)
            if trace_id in self._job_index.get(trace.job_id, []):
                self._job_index[trace.job_id].remove(trace_id)
            for run_ids in self._run_index.values():
                if trace_id in run_ids:
                    run_ids.remove(trace_id)


UI_TRACE_STORE = UITraceStore()


def _filtered_trace(trace: UIActionTrace, include_candidates: bool, include_metrics: bool) -> UIActionTrace:
    item = trace.model_copy(deep=True)
    if not include_candidates:
        item.candidates = []
    if not include_metrics:
        item.raw_metrics = {}
    return item


def _trace_diagnosis(traces: List[UIActionTrace]) -> Optional[Dict[str, Any]]:
    failed = next((trace for trace in reversed(traces) if trace.execution_status in {"FAILED", "PARTIAL"}), None)
    if failed is None:
        return None
    if failed.error_code:
        return {"trace_id": failed.trace_id, "error_code": failed.error_code, "summary": failed.summary}
    if failed.verification and failed.verification.get("verified") is False:
        return {"trace_id": failed.trace_id, "root_cause": "verify_failed", "summary": failed.summary}
    return {"trace_id": failed.trace_id, "root_cause": "unknown", "summary": failed.summary}


def get_debug_trace_response(req: UIEngineDebugTraceRequest) -> UIEngineDebugTraceResponse:
    if req.trace_id:
        trace = UI_TRACE_STORE.get(req.trace_id)
        traces = [trace] if trace else []
    elif req.run_id:
        traces = UI_TRACE_STORE.list_for_run(req.run_id, limit=req.limit)
    else:
        traces = UI_TRACE_STORE.list_for_job(req.job_id, limit=req.limit)
    filtered = [_filtered_trace(trace, req.include_candidates, req.include_metrics) for trace in traces]
    return UIEngineDebugTraceResponse(
        status="OK" if filtered else "FAILED",
        job_id=req.job_id,
        summary=f"Returned {len(filtered)} UI engine trace(s).",
        traces=filtered,
        diagnosis=_trace_diagnosis(filtered),
        suggested_next="Use ui.engine.diagnose for root-cause guidance." if filtered else "Run ui.engine.step first.",
    )
