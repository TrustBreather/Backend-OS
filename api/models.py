from __future__ import annotations

import os
import pathlib
from typing import Optional, Literal, List, Dict, Any

from pydantic import BaseModel, Field, field_validator


# -------------------------
# Core Type Aliases
# -------------------------
Status = Literal["OK", "DONE", "FAILED", "RETRYABLE_ERROR", "NEED_APPROVAL", "NEED_INPUT"]
Shell = Literal["cmd", "powershell", "bash", "zsh", "python"]
ErrorCode = Literal[
    "COMMAND_NOT_FOUND",
    "SHELL_NOT_FOUND",
    "PERMISSION_DENIED",
    "FILE_NOT_FOUND",
    "JOB_NOT_FOUND",
    "CONNECTOR_REJECTED",
    "CONNECTOR_NOT_FOUND",
    "CONNECTOR_EXECUTION_FAILED",
    "CONNECTOR_CAPABILITY_NOT_FOUND",
    "CONNECTOR_TEMPLATE_UNRESOLVED",
    "FILE_EXISTS",
    "FILE_LOCKED",
    "INVALID_PATH",
    "ENCODING_ERROR",
    "TIMEOUT",
    "MISSING_DEPENDENCY",
    "SYNTAX_ERROR",
    "READ_ERROR",
    "WRITE_ERROR",
    "IO_ERROR",
    "NETWORK_DENIED",
    "NETWORK_NOT_ALLOWED",  # canonical: command requires network but allow_network=False
    "MISSING_FIELD",
    "INVALID_INPUT",
    "UNKNOWN_TYPE",
    "UNKNOWN",
    "MEMORY_LIMIT_EXCEEDED",
    "EXECUTION_ERROR",      # canonical: command/plan step execution failed
    "POLICY_VIOLATION",     # canonical: request violates policy (e.g., overwrite=False, shell not allowed)
    "VALIDATION_ERROR",     # canonical: request did not pass schema/business validation
    "PAYLOAD_TOO_LARGE",    # canonical: response/request payload exceeded limit
    "URI_TOO_LONG",         # canonical: URL exceeded limit
    "JOB_NOT_FOUND",        # canonical: job_id not found
    # Connector plane error codes
    "APPROVAL_REQUIRED",
    "CONNECTOR_SETUP_ERROR",
    "INTERNAL_ERROR",
    "LEASE_REQUIRED"
]
SuggestedNext = Literal[
    "continue", "retry", "change_command", "ask_user", "approve_required", 
    "use_terminal", "call_capabilities", "call_exec", "fs_read", 
    "term_send", "term_read", "term_stop"
]

# -------------------------
# Common Shared Models
# -------------------------
class ArtifactRef(BaseModel):
    id: str
    kind: str
    mime: Optional[str] = None

class ChangedInfo(BaseModel):
    files_created: List[str] = Field(default_factory=list)
    files_modified: List[str] = Field(default_factory=list)
    files_deleted: List[str] = Field(default_factory=list)

class CaptureSettings(BaseModel):
    stdout_max_chars: int = 8000
    stderr_max_chars: int = 8000

# -------------------------
# Policy & Job Models
# -------------------------
class Policy(BaseModel):
    workspace_jail: bool = False
    allow_network: bool = True
    require_approval_patterns: List[str] = Field(default_factory=list)
    allow_external_cwd: bool = False

class CreateJobRequest(BaseModel):
    goal: str
    workspace_root: str = Field(
        default_factory=lambda: str(pathlib.Path(os.path.expanduser("~")) / "agent_ws")
    )
    policy: Policy = Field(default_factory=Policy)

class CreateJobResponse(BaseModel):
    job_id: str
    status: Status
    workspace_path: str
    goal: str

# -------------------------
# Command Execution Models
# -------------------------
class RunCommandRequest(BaseModel):
    job_id: str
    shell: Shell = "powershell"
    cwd: str
    command: str
    timeout_sec: int = Field(30, ge=1, le=300)
    capture: CaptureSettings = Field(default_factory=CaptureSettings)
    max_retries: int = 0
    retry_backoff_ms: int = 500
    approval_token: Optional[str] = None
    requires_admin: bool = False
    show_console: bool = False
    # P1-01: Explicit shell/network policy flags (backward compatible — default False preserves existing behavior)
    allow_shell: bool = Field(
        default=False,
        description="Explicitly allow shell-mode execution (semicolons, pipes, subshells). "
                    "Required when command uses shell operators. Default False."
    )
    allow_network: bool = Field(
        default=False,
        description="Allow network-related commands. When False, commands with network "
                    "operations (curl, wget, etc.) are blocked. Default False."
    )
    reason: Optional[str] = Field(
        default=None,
        description="Optional human-readable reason for this command execution (for audit log)."
    )

    @field_validator("command")
    @classmethod
    def command_must_not_be_empty(cls, v: str) -> str:
        """P1-01: Reject empty or whitespace-only commands."""
        if not v or not v.strip():
            raise ValueError("Command must not be empty or whitespace-only")
        return v

class RunCommandResponse(BaseModel):
    status: Status
    exit_code: Optional[int] = None
    stdout_raw: str = ""
    stderr_raw: str = ""
    summary: str = ""
    error_code: Optional[str] = None
    attempt: int = 1
    max_attempts: int = 1
    retry_after_ms: Optional[int] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)
    suggested_next: SuggestedNext = "continue"
    pid: Optional[int] = None
    detected_interactive: bool = False

# -------------------------
# Filesystem Models
# -------------------------
class FsListRequest(BaseModel):
    job_id: str
    path: str = Field(..., min_length=1)
    pattern: str = "*"
    recursive: bool = False
    directories_only: bool = False
    max_entries: int = Field(default=2000, ge=1, le=20000)

class FsListResponse(BaseModel):
    status: Status
    entries: List[str]
    returned_count: int = 0
    truncated: bool = False
    summary: str
    error_code: Optional[str] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)
    suggested_next: SuggestedNext = Field(default="continue", description="Next step suggestion")

class FsReadRequest(BaseModel):
    job_id: str
    path: str = Field(..., min_length=1)
    max_bytes: int = 50_000
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    include_line_numbers: bool = False

class FsReadResponse(BaseModel):
    status: Status
    content: str = ""
    truncated: bool = False
    summary: str = ""
    error_code: Optional[str] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)
    suggested_next: SuggestedNext = "continue"
    openaiFileResponse: Optional[List[str]] = None

class FsWriteRequest(BaseModel):
    job_id: str
    path: str = Field(..., min_length=1)
    content: str
    encoding: str = "utf-8"
    overwrite: bool = True
    atomic: bool = True

class FsWriteResponse(BaseModel):
    status: Status
    summary: str
    error_code: Optional[str] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)
    suggested_next: SuggestedNext = "fs_read"

class FsReplaceRequest(BaseModel):
    job_id: str
    path: str = Field(..., min_length=1)
    replacements: List[Dict[str, str]] = Field(..., description="List of dicts with 'old_text' and 'new_text'")

class FsReplaceResponse(BaseModel):
    status: Status
    summary: str
    error_code: Optional[str] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)
    suggested_next: SuggestedNext = "continue"

class FsSearchRequest(BaseModel):
    job_id: str
    query: str
    path: str = Field(default=".", description="File or directory to search")
    is_regex: bool = False
    case_sensitive: bool = True
    file_pattern: str = "*"
    
class FsSearchResponse(BaseModel):
    status: Status
    summary: str
    matches: List[Dict[str, Any]] = Field(default_factory=list, description="List of matched lines with file, line number, content")
    error_code: Optional[str] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)
    suggested_next: SuggestedNext = "continue"

# -------------------------
# Approval & Support Models
# -------------------------
class ApproveRequest(BaseModel):
    job_id: str
    approval_token: str
    approved: bool

class ApproveResponse(BaseModel):
    status: Status
    message: str

class ScreenshotRequest(BaseModel):
    job_id: str
    mode: Literal["desktop", "window", "region"] = "desktop"
    copy_to_clipboard: bool = True

class ScreenshotResponse(BaseModel):
    status: Status
    artifact: Optional[ArtifactRef] = None
    clipboard: Dict[str, Any] = Field(default_factory=dict)
    summary: str
    error_code: Optional[str] = None

class SystemCapabilitiesResponse(BaseModel):
    status: Status
    os: Dict[str, Any]
    tools: Dict[str, bool]
    admin: bool = False
    summary: str = ""

class SystemHealthResponse(BaseModel):
    status: Status
    service_running: bool
    safe_mode: bool
    network_available: bool
    ngrok_active: bool
    port: int
    uptime_sec: float
    summary: str

class SystemDiagnoseResponse(BaseModel):
    status: Status
    checks: Dict[str, Any]
    issues: List[str]
    recommendations: List[str]
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    summary: str

class SystemRecoverRequest(BaseModel):
    job_id: str
    recovery_type: Literal["restart_service", "reconnect_ngrok", "clear_logs", "reset_workspace"]

class SystemRecoverResponse(BaseModel):
    status: Status
    action_taken: str
    recommendations: List[str] = Field(default_factory=list)
    summary: str

class FormatToolResultRequest(BaseModel):
    job_id: str
    action: str
    response: Dict[str, Any]

# -------------------------
# Plan Execution Models
# -------------------------
class PlanStep(BaseModel):
    id: str
    type: Literal["run_command", "fs_write", "fs_read", "fs_list", "ui_snapshot", "ui_click", "ui_type", "ui_find_text", "ui_key", "ui_wait_text", "ui_click_text"]
    # --- Command / FS fields ---
    shell: Optional[Shell] = None
    cwd: Optional[str] = None
    command: Optional[str] = None
    approval_token: Optional[str] = None
    path: Optional[str] = None
    content: Optional[str] = None
    pattern: Optional[str] = "*"
    recursive: bool = False
    directories_only: bool = False
    max_bytes: int = 50_000
    encoding: str = "utf-8"
    overwrite: bool = True
    timeout_sec: int = 60
    retry: Optional[Dict[str, Any]] = Field(default=None)
    # --- UI Automation fields ---
    mode: Optional[Literal["desktop", "window", "region"]] = None
    x: Optional[int] = None
    y: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None
    text: Optional[str] = None           # ui_type, ui_find_text, ui_click_text
    key: Optional[str] = None            # ui_key
    expect_text: Optional[str] = None    # ui_wait_text
    button: Optional[Literal["left", "right", "middle"]] = None  # ui_click, ui_click_text
    control_id: Optional[str] = None     # ui_click
    window_title: Optional[str] = None   # ui_click, ui_type, ui_key, ui_wait_text
    case_sensitive: bool = False          # ui_find_text, ui_click_text
    ocr_lang: Optional[str] = None       # ui_snapshot, ui_find_text, ui_wait_text, ui_click_text
    ocr_backend: Optional[str] = None    # ui_wait_text, ui_snapshot
    timeout_ms: Optional[int] = None     # ui_wait_text (ms, not sec)
    poll_interval_ms: Optional[int] = None  # ui_wait_text
    delay_ms: Optional[int] = None       # ui_type


class PlanExecuteRequest(BaseModel):
    job_id: str
    plan: List[PlanStep]
    fail_fast: bool = True
    capture: CaptureSettings = Field(default_factory=CaptureSettings)

class PlanStepResult(BaseModel):
    id: str
    status: Status
    exit_code: Optional[int] = None
    summary: str
    error_code: Optional[str] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    suggested_next: Optional[str] = None
    stdout_raw: Optional[str] = None
    stderr_raw: Optional[str] = None
    content: Optional[str] = None
    entries: Optional[List[str]] = None
    truncated: Optional[bool] = None

class PlanExecuteResponse(BaseModel):
    status: Status
    job_id: str
    summary: str
    steps: List[PlanStepResult]
    failed_step_id: Optional[str] = None
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    changed: ChangedInfo = Field(default_factory=ChangedInfo)

# -------------------------
# Terminal Session Models
# -------------------------
class TermStartRequest(BaseModel):
    job_id: str
    shell: Shell = "powershell"
    cwd: str
    command: str
    timeout_sec: int = 900
    force_pty: bool = False
    requires_admin: bool = False
    show_console: bool = False

class TermStartResponse(BaseModel):
    status: Status
    session_id: str
    summary: str
    suggested_next: SuggestedNext = "term_send"

class TermSendRequest(BaseModel):
    job_id: str
    session_id: str
    input_data: Optional[str] = None
    append_newline: bool = True
    expect_regex: Optional[str] = None
    expect_timeout_ms: int = 5000
    auto_reply: Optional[str] = None

class TermSendResponse(BaseModel):
    status: Status
    summary: str
    suggested_next: SuggestedNext = "term_read"

class TermReadRequest(BaseModel):
    job_id: str
    session_id: str
    stdout_offset: Optional[int] = None
    stderr_offset: Optional[int] = None
    offset: int = 0
    max_bytes: int = 65536
    wait_ms: int = 0

class TermReadResponse(BaseModel):
    status: Status
    output: str
    stderr: str = ""
    offset: int
    stdout_offset: int
    stderr_offset: int
    stdout_base_offset: int = 0
    stderr_base_offset: int = 0
    is_complete: bool = False
    exit_code: Optional[int] = None
    summary: str
    suggested_next: SuggestedNext = "term_send"

class TermStopRequest(BaseModel):
    job_id: str
    session_id: str
    force: bool = False

class TermStopResponse(BaseModel):
    status: Status
    summary: str

# -------------------------
# UI Automation Models
# -------------------------
class UISnapshotRequest(BaseModel):
    job_id: str
    mode: Literal["desktop", "window", "region"] = "desktop"
    x: Optional[int] = None
    y: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None
    ocr_enabled: bool = True
    ui_tree_enabled: bool = True
    ocr_lang: str = "eng+vie"
    max_ocr_blocks: int = 500
    save_artifact: bool = True
    ocr_backend: Literal["tesseract", "easyocr", "auto"] = "auto"

class UIElement(BaseModel):
    type: str
    text: Optional[str] = None
    rect: Optional[List[int]] = None
    control_id: Optional[str] = None
    enabled: bool = True

class OCRBlock(BaseModel):
    text: str
    conf: float
    rect: List[int]

class UISnapshotResponse(BaseModel):
    status: Status
    artifact: Optional[ArtifactRef] = None
    ocr_text: Optional[str] = None
    ocr_blocks: List[OCRBlock] = Field(default_factory=list)
    ui_elements: List[UIElement] = Field(default_factory=list)
    active_window: Optional[Dict[str, Any]] = None
    origin: List[int] = Field(default_factory=lambda: [0, 0])
    summary: str

class UIFindTextRequest(BaseModel):
    job_id: str
    text: str
    artifact_id: Optional[str] = None
    mode: Literal["desktop", "window", "region"] = "desktop"
    x: Optional[int] = None
    y: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None
    case_sensitive: bool = False
    ocr_lang: str = "eng+vie"
    origin: Optional[List[int]] = None

class UIFindTextResponse(BaseModel):
    status: Status
    matches: List[OCRBlock] = Field(default_factory=list)
    origin: List[int] = Field(default_factory=lambda: [0, 0])
    summary: str

class UIClickTextRequest(BaseModel):
    job_id: str
    text: str
    mode: Literal["desktop", "window", "region"] = "desktop"
    x: Optional[int] = None
    y: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None
    button: Literal["left", "right", "middle"] = "left"
    case_sensitive: bool = False
    ocr_lang: str = "eng+vie"
    max_ocr_blocks: int = 800

class UIClickTextResponse(BaseModel):
    status: Status
    summary: str
    clicked: bool = False
    x: Optional[int] = None
    y: Optional[int] = None
    matched_text: Optional[str] = None
    rect: Optional[List[int]] = None

class UIWaitTextRequest(BaseModel):
    job_id: str
    expect_text: str
    timeout_ms: int = 10000
    mode: Literal["desktop", "window", "region"] = "desktop"
    x: Optional[int] = None
    y: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None
    window_title: Optional[str] = None
    ocr_lang: str = "eng+vie"
    max_ocr_blocks: int = 800
    poll_interval_ms: int = 500
    fast_mode: bool = True
    changed_region_only: bool = True
    ocr_backend: Literal["tesseract", "easyocr", "auto"] = "auto"

class UIWaitTextResponse(BaseModel):
    status: Status
    matched: bool = False
    ocr_text: str = ""
    ocr_blocks: List[OCRBlock] = Field(default_factory=list)
    snapshot_artifact_id: Optional[str] = None
    summary: str
    clicked: bool = False
    x: Optional[int] = None
    y: Optional[int] = None
    matched_text: Optional[str] = None
    rect: Optional[List[int]] = None

class UIClickRequest(BaseModel):
    job_id: str
    x: Optional[int] = None
    y: Optional[int] = None
    control_id: Optional[str] = None
    button: Literal["left", "right", "middle"] = "left"
    window_title: Optional[str] = None

class UIClickResponse(BaseModel):
    status: Status
    summary: str

class UITypeRequest(BaseModel):
    job_id: str
    text: str
    delay_ms: int = 50
    window_title: Optional[str] = None

class UITypeResponse(BaseModel):
    status: Status
    summary: str

class UIKeyRequest(BaseModel):
    job_id: str
    key: str
    window_title: Optional[str] = None

class UIKeyResponse(BaseModel):
    status: Status
    summary: str

class UIActiveWindowResponse(BaseModel):
    status: Status
    title: Optional[str] = None
    exe: Optional[str] = None
    pid: Optional[int] = None
    rect: Optional[List[int]] = None
    summary: str

# -------------------------
# Swarm Event Stream Models
# -------------------------
class SwarmStreamAppendRequest(BaseModel):
    stream_id: str
    tab_id: Optional[int] = None
    task_id: Optional[str] = None
    mission_id: Optional[str] = None
    kind: Literal["snapshot", "delta", "tool_call", "retrying", "continuation_failed", "done"]
    text: str = ""
    call_id: Optional[str] = Field(default=None, max_length=256)
    name: Optional[str] = Field(default=None, max_length=256)
    arguments: Any = None
    wire_type: Literal["function", "custom"] = "function"
    provider: Optional[str] = Field(default=None, max_length=64)
    source_event_id: Optional[str] = Field(default=None, max_length=256)
    output_index: Optional[int] = Field(default=None, ge=0, le=1_000_000)
    root_session_id: Optional[str] = Field(default=None, max_length=256)
    tool_registry_id: Optional[str] = Field(default=None, max_length=256)
    ts: Optional[float] = None
    is_fallback: Optional[bool] = None
    stream_alias: Optional[str] = None
    attempt: Optional[int] = Field(default=None, ge=1, le=1_000_000)
    retry_after_ms: Optional[int] = Field(default=None, ge=0, le=120000)
    retry_window_ms: Optional[int] = Field(default=None, ge=0, le=300000)
    retry_mode: Literal["bounded", "until_success"] = "bounded"
    continuation_action_id: Optional[str] = Field(default=None, max_length=128)
    continuation_reason: Optional[str] = Field(default=None, max_length=128)
    continuation_status: Optional[int] = Field(default=None, ge=0, le=599)
    # Provider-host terminal provenance. False means the prompt was never
    # accepted by the provider, so prompt-contract cache state may be rolled
    # back safely for a retry on the same physical tab. None keeps legacy
    # producers backward-compatible.
    provider_accepted: Optional[bool] = None
    submit_reason: Optional[str] = Field(default=None, max_length=128)

class SwarmStreamCompleteRequest(BaseModel):
    """Acknowledge completion of a stream-backed task without submitting a harvest."""
    task_id: str
    tab_id: Optional[int] = None

class SwarmTestWebhookRequest(BaseModel):
    url: str
    secret: Optional[str] = None
    header_name: Optional[str] = "X-BackendOSSwarm-Signature"

class SwarmStreamReadResponse(BaseModel):
    stream_id: str
    events: List[Dict[str, Any]]
    next_offset: int
    truncated: bool
    summary: str

# -------------------------
# Swarm Hub & Provisioning Models
# -------------------------
from typing import Union

class ProvisionRequest(BaseModel):
    role: str
    provider: Optional[str] = None
    enable_stream_sync: bool = False
    stream_external_alias: Optional[str] = None
    external_webhook: Optional[str] = None
    webhook_secret: Optional[str] = None

class ProvisionCallbackRequest(BaseModel):
    provision_id: str
    tab_id: int

class SwarmRetireTabRequest(BaseModel):
    tab_id: int
    replacement_tab_id: Optional[int] = None
    reason: Optional[str] = None

class SwarmAssignment(BaseModel):
    tab_id: Union[int, str]
    instruction: str
    submit_enabled: bool = True
    depends_on: Optional[List[Union[int, str]]] = None
    template: Optional[str] = None
    inject_policy: str = "append"
    context_max_chars: int = 12000

class SwarmDispatchRequest(BaseModel):
    mission_id: str = Field(default_factory=lambda: "mission_" + os.urandom(4).hex())
    step_id: str = Field(default="step_1")
    auto_provision: bool = False
    assignments: List[SwarmAssignment]
    mode: str = Field(default="overwrite", description="dispatch mode: 'overwrite', 'strict', or 'queue'")
    reject_if_busy: bool = Field(default=True, description="If mode='strict' & busy, reject request")
    max_queue: int = Field(default=50, description="Max pending missions in queue")

class SwarmHarvestRequest(BaseModel):
    tab_id: int
    content: str
    mission_id: Optional[str] = None
    task_id: Optional[str] = None

class SwarmRegisterRequest(BaseModel):
    tab_id: int
    role: str
    # ``role`` remains the orchestration/routing role. Registration kind is
    # separate so a manually attached Client can be made singleton without
    # blocking provisioned ``backend-os-browser`` worker tabs.
    # Omission preserves every pre-existing registration path.
    registration_kind: Optional[Literal["client", "worker", "hub", "electron"]] = None
    # Optional incarnation token prevents a delayed unregister from an old
    # Chrome tab instance from removing a newer registration that reused the
    # same numeric tab id.
    registration_id: Optional[str] = None
    # Electron browser-session identity.  Older Extension registrations omit
    # these fields and retain their historical routing behavior.
    profile_id: Optional[str] = Field(default=None, max_length=48)
    profile_name: Optional[str] = Field(default=None, max_length=80)
    provider: Optional[str] = None
    provision_id: Optional[str] = None
    connection_id: Optional[int] = None
    # None preserves an existing capability during role-only re-registration
    # (for example set_as_hub), while a worker registration can explicitly
    # advertise whether the Chrome side-car stream is enabled.
    stream_external_enabled: Optional[bool] = None
    # Optional initial prompt policy. None preserves the historical behavior;
    # Client can explicitly opt out when attaching an existing provider session.
    include_system_prompt: Optional[bool] = None
    external_webhook: Optional[str] = None
    webhook_secret: Optional[str] = None
    webhook_header: Optional[str] = "X-BackendOSSwarm-Signature"

class SwarmUnregisterRequest(BaseModel):
    tab_id: int
    registration_id: Optional[str] = None
    # A tab can be closed after PROVISION opens it but before the delayed
    # worker registration.  Echoing the provision ID lets the backend resolve
    # that pending request immediately instead of waiting for its timeout.
    provision_id: Optional[str] = None

class SwarmHeartbeatRequest(BaseModel):
    tab_id: int

class SwarmExternalEnqueueRequest(BaseModel):
    tab_id: int
    text: str
    # Preserve the structured OpenAI tool channel for provider-host adapters;
    # the rendered prompt remains the separate text contract.
    tools: Optional[List[Dict[str, Any]]] = None
    tool_choice: Optional[Any] = None
    parallel_tool_calls: Optional[bool] = None
    # Per-task parser dialect. Omitted by older callers (Standard markers).
    native_grammar_syntax_version: Optional[str] = None
    client_job_id: Optional[str] = None
    # Durable lineage for parser-generated grammar corrections.  This stays
    # metadata-only: the provider prompt remains the separate text contract.
    grammar_feedback_root_job_id: Optional[str] = None
    grammar_feedback_attempt: Optional[int] = None
    callback_url: Optional[str] = None
    webhook_secret: Optional[str] = None
    submit_enabled: bool = True
    # ``continuation`` is a correlated role=tool follow-up inside the same
    # logical client turn. ``feedback`` is an internal current-turn parser/
    # grammar correction. Both bypass only the fresh-turn pacing budget while
    # preserving the worker FIFO; ordinary user turns remain ``paced``.
    client_pacing_mode: Literal["paced", "continuation", "feedback"] = "paced"
    parent_tab_id: Optional[int] = None
    one_shot: bool = False
    # Legacy Extension compatibility metadata. New core lifecycle code must
    # retire physical workers through HostDriver instead of emitting this on
    # Electron-owned tasks.
    retire_tab_id: Optional[int] = None
    is_new_tab: Optional[bool] = None
    # Provider-host presentation metadata. Electron ChatGPT consumes this to
    # mention the configured BackendOS connector without coupling that policy
    # to the shared queue or to any vendored runtime.
    mention_connector: bool = True
    connector_name: Optional[str] = None
    # Internal lane marker: this task has a request-scoped OpenAI client-tool
    # registry bound for ChatGPT MCP. Electron uses it to require the
    # BackendOS-owned MCP ingress before touching the ChatGPT composer.
    client_tool_mcp_lane: bool = False
    # Request-scoped result lifecycle for the client-owned MCP lane.  Keep
    # this on the queued task so Electron can distinguish the long-lived
    # deferred provider job from the legacy browser-continuation path even if
    # the Dashboard toggle changes while a turn is in flight.
    client_tool_result_mode: Literal["browser_continuation", "mcp_deferred_result"] = "browser_continuation"
    # Generic provider-host execution metadata. The core transports these
    # values without interpreting provider-specific DOM semantics.
    provider_model: Optional[str] = None
    reasoning_effort: Optional[str] = None
    gemini_mcp_enabled: Optional[bool] = None
    gemini_file_upload_enabled: Optional[bool] = None
    gemini_multi_block_tool_enabled: Optional[bool] = None
    deepseek_file_upload_enabled: Optional[bool] = None
    deepseek_multi_block_tool_enabled: Optional[bool] = None
    qwen_file_upload_enabled: Optional[bool] = None
    qwen_multi_block_tool_enabled: Optional[bool] = None
    companion_tools_content: Optional[str] = None
    companion_grammar_content: Optional[str] = None

class SwarmExternalHarvestRequest(BaseModel):
    tab_id: int
    content: str
    job_id: str
    # Native workers echo this value in swarmExternalHarvest. Missing keeps
    # legacy callers compatible with the enqueue policy.
    close_after_harvest: Optional[bool] = None

class DebugInjectRequest(BaseModel):
    tab_id: int
    text: str


# -------------------------
# OpenAI File Ingestion Models
# -------------------------
class OpenAIFileRef(BaseModel):
    id: str
    name: str
    mime_type: Optional[str] = None
    download_link: Optional[str] = None

class IngestOpenAIFilesRequest(BaseModel):
    job_id: Optional[str] = None
    goal: str = "ingest conversation files"
    openaiFileIdRefs: List[OpenAIFileRef]
    output_name: str = "ingested_files.md"
    return_mode: Literal["inline", "url"] = "inline"

class IngestOpenAIFilesResponse(BaseModel):
    status: Status
    job_id: str
    summary: str
    saved_paths: List[str] = Field(default_factory=list)
    artifacts: List[ArtifactRef] = Field(default_factory=list)
    openai_file_response: Optional[List[Any]] = None

# -------------------------
# Catalog Models

# -------------------------
class CatalogConnectorInfo(BaseModel):
    connector_id: str
    version: str
    status: str  # "loaded" | "disabled"
    digest: Optional[str] = None

class CatalogSummaryResponse(BaseModel):
    status: str
    connectors_loaded: int = 0
    connectors_disabled: int = 0
    playbooks_loaded: int = 0
    verbs_loaded: int = 0
    errors_count: int = 0
    summary: str = ""

class CatalogConnectorsResponse(BaseModel):
    status: str
    connectors: List[CatalogConnectorInfo] = Field(default_factory=list)
    summary: str = ""

# ---------------------------------------------------------------------------
# UI Computer Use V2 — re-exports (backward-compatible addition)
# Models live in ui_computer_use/models.py but are re-exported here so that
# any code that does `from api.models import ...` can access them uniformly.
# ---------------------------------------------------------------------------
try:
    from ui_computer_use_contract.ui_models import (  # noqa: F401
        ActiveWindowCU,
        OCRBlockEx,
        Rect,
        UIBaseResponse,
        UIClickElementRequest,
        UIClickElementResponse,
        UIElementCU,
        UIFocusWindowRequest,
        UIListWindowsRequest,
        UIListWindowsResponse,
        UIObserveRequest,
        UIObserveResponse,
        UIScrollRequest,
        UISnapshotState,
        UITypeTextRequest,
        UITypeTextResponse,
        UIVerifyRequest,
        UIVerifyResponse,
        UIWaitConditionRequest,
        UIWaitConditionResponse,
    )
except ImportError:
    pass  # ui_computer_use not yet installed — graceful degradation

# ---------------------------------------------------------------------------
