"""Data models for UI Control Engine 0.3."""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from ui_computer_use_contract.ui_models import UIBaseResponse

UIEngineMode = Literal["assistive", "autonomous", "diagnostic", "safe"]
ObservationTier = Literal["micro", "light", "standard", "heavy"]
UIActionType = Literal["click", "double_click", "type", "key", "scroll", "wait", "seek", "heal", "observe", "noop"]
UIActionRisk = Literal["low", "medium", "high", "critical"]
UIExecutionStatus = Literal["PENDING", "OK", "FAILED", "PARTIAL", "NEEDS_CONFIRMATION"]
DiagnosisRootCause = Literal[
    "perception_failed",
    "target_not_found",
    "ambiguous_target",
    "stale_snapshot",
    "window_changed",
    "click_no_effect",
    "typing_failed",
    "blocked_by_popup",
    "permission_or_policy",
    "timeout",
    "unknown",
]


class UIEngineGoal(BaseModel):
    objective: str = Field(description="Natural language goal, e.g. 'open Settings', 'click Save', 'fill email'.")
    target_text: Optional[str] = None
    target_role: Optional[str] = None
    expected_result: Optional[str] = None
    constraints: List[str] = Field(default_factory=list)
    risk_tolerance: Literal["low", "medium", "high"] = "low"


class UIEngineBudget(BaseModel):
    max_steps: int = Field(default=5, ge=1, le=50)
    max_actions: int = Field(default=3, ge=0, le=30)
    timeout_ms: int = Field(default=15000, ge=500, le=300000)
    observe_budget_ms: int = Field(default=2500, ge=100, le=30000)
    action_budget_ms: int = Field(default=3000, ge=100, le=30000)
    allow_ocr: bool = True
    allow_ui_tree: bool = True
    allow_dom: bool = True
    allow_heal: bool = True
    allow_seek: bool = True
    allow_retries: bool = True


class UIEngineContextFrame(BaseModel):
    frame_id: str
    job_id: str
    created_at: float
    snapshot_id: Optional[str] = None
    active_window_title: Optional[str] = None
    active_process_name: Optional[str] = None
    screen_summary: str = ""
    compact_elements: List[Dict[str, Any]] = Field(default_factory=list)
    focused_ref_id: Optional[str] = None
    candidate_refs: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    metrics: Dict[str, Any] = Field(default_factory=dict)


class UIElementIdentity(BaseModel):
    stable_id: str
    last_ref_id: str
    last_snapshot_id: str
    role: str
    label: str
    automation_id: Optional[str] = None
    control_id: Optional[str] = None
    class_name: Optional[str] = None
    rect_hash: Optional[str] = None
    text_hash: Optional[str] = None
    seen_count: int = 1
    last_seen_at: float


class UIActionCandidate(BaseModel):
    action_type: UIActionType
    ref_id: Optional[str] = None
    snapshot_id: Optional[str] = None
    text: Optional[str] = None
    key: Optional[str] = None
    direction: Optional[Literal["up", "down", "left", "right"]] = None
    reason: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    risk: UIActionRisk = "low"
    expected_effect: Optional[str] = None
    score_breakdown: Dict[str, float] = Field(default_factory=dict)


class UIActionTrace(BaseModel):
    trace_id: str
    job_id: str
    step_index: int
    started_at: float
    ended_at: Optional[float] = None
    goal: Optional[UIEngineGoal] = None
    before_snapshot_id: Optional[str] = None
    after_snapshot_id: Optional[str] = None
    candidates: List[UIActionCandidate] = Field(default_factory=list)
    chosen_action: Optional[UIActionCandidate] = None
    execution_status: UIExecutionStatus = "PENDING"
    verification: Dict[str, Any] = Field(default_factory=dict)
    recovery: Dict[str, Any] = Field(default_factory=dict)
    error_code: Optional[str] = None
    summary: str = ""
    raw_metrics: Dict[str, Any] = Field(default_factory=dict)


class UIEngineStepRequest(BaseModel):
    job_id: str
    goal: UIEngineGoal
    mode: UIEngineMode = "autonomous"
    budget: UIEngineBudget = Field(default_factory=UIEngineBudget)
    snapshot_id: Optional[str] = None
    use_existing_context: bool = True
    require_confirmation_for_medium_risk: bool = True
    return_context: bool = True
    return_trace: bool = False


class UIEngineStepResponse(UIBaseResponse):
    step_id: str
    goal: UIEngineGoal
    action_taken: Optional[UIActionCandidate] = None
    candidates: List[UIActionCandidate] = Field(default_factory=list)
    before_snapshot_id: Optional[str] = None
    after_snapshot_id: Optional[str] = None
    context_frame: Optional[UIEngineContextFrame] = None
    trace_id: Optional[str] = None
    done: bool = False
    needs_llm_decision: bool = False
    suggested_next_action: Optional[str] = None


class UIEngineRunRequest(BaseModel):
    job_id: str
    goal: UIEngineGoal
    mode: UIEngineMode = "autonomous"
    budget: UIEngineBudget = Field(default_factory=UIEngineBudget)
    stop_when: Literal["goal_satisfied", "no_progress", "budget_exhausted", "needs_confirmation"] = "goal_satisfied"
    return_trace: bool = True


class UIEngineRunResponse(UIBaseResponse):
    run_id: str
    goal: UIEngineGoal
    done: bool = False
    steps_performed: int = 0
    actions_performed: int = 0
    final_snapshot_id: Optional[str] = None
    final_context: Optional[UIEngineContextFrame] = None
    trace_ids: List[str] = Field(default_factory=list)
    action_path: List[UIActionCandidate] = Field(default_factory=list)


class UIEngineContextRequest(BaseModel):
    job_id: str
    snapshot_id: Optional[str] = None
    compact: bool = True
    max_elements: int = Field(default=30, ge=1, le=200)
    include_memory: bool = True
    include_trace_summary: bool = True


class UIEngineContextResponse(UIBaseResponse):
    context_frame: UIEngineContextFrame
    memory: Dict[str, Any] = Field(default_factory=dict)


class UIEngineDebugTraceRequest(BaseModel):
    job_id: str
    trace_id: Optional[str] = None
    run_id: Optional[str] = None
    limit: int = Field(default=20, ge=1, le=200)
    include_candidates: bool = True
    include_metrics: bool = True


class UIEngineDebugTraceResponse(UIBaseResponse):
    traces: List[UIActionTrace] = Field(default_factory=list)
    diagnosis: Optional[Dict[str, Any]] = None


class UIEngineDiagnoseRequest(BaseModel):
    job_id: str
    snapshot_id: Optional[str] = None
    trace_id: Optional[str] = None
    symptom: Optional[str] = None


class UIEngineDiagnoseResponse(UIBaseResponse):
    root_cause: DiagnosisRootCause = "unknown"
    evidence: List[str] = Field(default_factory=list)
    recommended_fix: List[str] = Field(default_factory=list)
    safe_next_tool: Optional[str] = None


class UIEngineResetContextRequest(BaseModel):
    job_id: str


class ExecutionResult(BaseModel):
    candidate: UIActionCandidate
    status: UIExecutionStatus
    summary: str
    error_code: Optional[str] = None
    raw_response: Dict[str, Any] = Field(default_factory=dict)
    before_snapshot_id: Optional[str] = None
    after_snapshot_id: Optional[str] = None
    x: Optional[int] = None
    y: Optional[int] = None
    verified_by_primitive: Optional[bool] = None


class UIBenchmarkResult(BaseModel):
    scenario_name: str
    attempts: int
    success_count: int
    success_rate: float
    avg_steps: float
    avg_latency_ms: float
    failure_breakdown: Dict[str, int] = Field(default_factory=dict)
