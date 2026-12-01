import asyncio
import json
import re
import time
import uuid
from typing import Any, Dict, Optional
import httpx
from fastapi.responses import StreamingResponse, JSONResponse
from bridge_core.auth import get_app_token, get_base_url
from bridge_core.logger import log_to_file
from bridge_core.parsers import NativeGrammarError
from bridge_core.tool_calls.codec import (
    extract_optional_openai_tool_calls as _extract_optional_openai_tool_calls,
    native_tool_field_names as _native_tool_field_names,
    normalize_native_tool_name_for_schema as _normalize_native_tool_name_for_schema,
    parse_tool_block_payload as _parse_tool_block_payload,
)
from bridge_core.native_protocol import (
    find_native_example_block,
    find_native_close_line,
    find_legacy_tool_request_near_miss,
    find_native_missing_opener_near_miss,
    find_native_missing_opener_near_miss_block,
    find_native_near_miss_tool,
    find_native_standalone_boundary_near_miss_block,
    find_native_tool_block,
    find_native_compat_tool_block,
    find_unclosed_native_tool,
    classify_unclosed_native_tool_boundary,
    has_unclosed_native_cdata,
    iter_native_tool_blocks,
    normalize_attached_cdata_closes,
)
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.worker_handoff import (
    build_worker_handoff_instruction,
)
from bridge_core.tool_schema import (
    ToolSchemaError,
    format_tool_schema_repair,
    validate_tool_arguments,
    coerce_native_tool_arguments,
)
from bridge_core.pipeline.draft_recovery import (
    DraftRecoveryError,
    draft_store,
    extract_closed_cdata_drafts,
)
from bridge_core.qa_tools import QA_INTERNAL_TOOL_NAMES, execute_qa_internal_tool
from bridge_core.qa_gate import derive_conversation_key, register_checkpoint
from bridge_core.prompt_formatter import build_initial_system_prompt
from bridge_core.context_compactor import (
    COMPACT_TOOL_NAME,
    build_compaction_bootstrap,
    release_client_turn_prompt,
    reset_client_turns,
    save_context_snapshot,
)
from bridge_core.internal_tool_registry import (
    get_internal_tool_definitions,
    get_internal_tool_disabled_message,
    get_internal_tool_names,
    is_internal_tool_enabled,
)
from bridge_core.mcp_scanner import (
    MCPScannerError,
    dispatch_scanner_tool,
    scanner_logical_tool_from_provider_name,
)
from openai_bridge import (
    apply_prompt_shield, repair_json, validate_safe_url,
    extract_fallback_model_from_plugin, build_tool_guidance,
    finished_job_ids, hijacked_sessions,
    initiated_tabs, tab_tool_signatures, quarantine_tab_routing_state,
    get_active_hijacked_session, reset_tab_prompt_contract_state,
)
from bridge_core.hosts import (
    get_host_driver_for_registration_kind,
    get_host_driver_for_settings,
    get_host_driver_for_tab,
)
from bridge_core.settings_manager import (
    get_bridge_settings,
    is_gemini_file_upload_enabled,
    is_gemini_multi_block_tool_enabled,
    is_deepseek_file_upload_enabled,
    is_deepseek_multi_block_tool_enabled,
    is_qwen_file_upload_enabled,
    is_qwen_multi_block_tool_enabled,
    normalize_native_grammar_syntax_version,
)
from bridge_core.native_grammar_profiles import resolve_native_grammar_profile
from bridge_core.retry_policy import (
    MAX_BOUNDED_RETRY_WINDOW_MS,
    RetryLease,
    retry_lease_expiry_reason,
    start_or_refresh_retry_lease,
)
from bridge_core.response_wait_policy import normalize_provider_response_wait_timeout_ms
from bridge_core.utils import get_tool_signature
from jobs.manager import append_stream_log, stream_log_path

try:
    from bridge_core.pipeline.deepseek_foreign_tool_recovery import (
        analyze_deepseek_foreign_tools,
        strip_deepseek_safety_metadata,
    )
except ImportError:
    # The provider-specific recovery module is optional.  Removing it must
    # leave the native parser and ordinary text flow unchanged.
    analyze_deepseek_foreign_tools = None
    strip_deepseek_safety_metadata = None


_NATIVE_TOOL_OPEN = re.compile(
    r"^:::tool[ \t]+([^\r\n]+)\r?\n", re.MULTILINE
)
_CLOSED_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)


def _mask_closed_think_blocks(text: str) -> str:
    """Replace closed <think>...</think> spans with same-length spaces/newlines.

    Preserves exact character indices outside reasoning blocks and terminates
    each masked reasoning span with a newline so terminal native-grammar and
    grace scanners never match tool-shaped text inside provider reasoning or
    misclassify a tool opener immediately following ``</think>`` as an
    attached non-standalone opener.
    """
    if not isinstance(text, str):
        return text
    lower = text.lower()
    if "<think>" not in lower or "</think>" not in lower:
        return text

    def _mask_match(match: re.Match) -> str:
        masked = re.sub(r"[^\r\n]", " ", match.group(0))
        if masked:
            return masked[:-1] + "\n"
        return masked

    return _CLOSED_THINK_BLOCK_RE.sub(_mask_match, text)

# A stream may legitimately be absent while the browser starts. Keep only a
# short startup grace for that explicit "Stream not found" response; once a
# stream has produced progress, use the separate no-progress timeout below.
STREAM_NO_PROGRESS_TIMEOUT_SECONDS = 120.0
STREAM_MISSING_TIMEOUT_SECONDS = 4.0
# A browser worker can submit a provider turn before its task stream becomes
# observable.  The short grace above catches workers that disappear outright,
# while an assigned/queued worker must use the request's finite configured
# provider-response deadline.  Do not introduce a smaller hidden startup cap:
# it would cancel a live Gemini turn before the user-selected wait window.
STREAM_STATUS_POLL_INTERVAL_SECONDS = 5.0
STREAM_ACTIVE_POLL_INTERVAL_SECONDS = 0.005
STREAM_IDLE_POLL_INTERVAL_SECONDS = 0.05
STREAM_HTTP_TIMEOUT_SECONDS = 15.0
STREAM_RETRY_WINDOW_CAP_SECONDS = MAX_BOUNDED_RETRY_WINDOW_MS / 1000.0
# Keep the client-facing SSE transport active while the browser provider is
# thinking. This is deliberately separate from the application no-progress
# lease: a comment keeps proxies awake but does not prove worker progress.
STREAM_KEEPALIVE_INTERVAL_SECONDS = 15.0

# A malformed browser-model tool frame is worth a small number of explicit
# correction turns, but each correction is itself a new external job.  Without
# a persisted lineage, a repeatedly malformed model response can enqueue an
# unbounded grammar-feedback chain.  Keep the recovery bounded while retaining
# a second chance for a transient formatting mistake.
MAX_NATIVE_GRAMMAR_FEEDBACK_ATTEMPTS = 2


class NativeGrammarFeedbackLimitExceeded(RuntimeError):
    """Raised when a native grammar correction chain has exhausted its budget."""

    def __init__(self, *, root_job_id: str, attempted_feedback: int):
        self.root_job_id = root_job_id
        self.attempted_feedback = attempted_feedback
        super().__init__(
            "Native grammar correction limit reached after "
            f"{MAX_NATIVE_GRAMMAR_FEEDBACK_ATTEMPTS} attempts; no further correction "
            "prompt was queued and the rejected tool call was not executed."
        )


def _native_grammar_feedback_lineage(job_id: object) -> tuple[str, int]:
    """Return the durable grammar-feedback root and completed correction count.

    Normal client requests predate grammar-feedback metadata, so their current
    correction count is zero.  Legacy feedback jobs without the new metadata
    are conservatively treated as one already-issued correction rather than
    restarting an unbounded chain after an upgrade or partial state recovery.
    """

    current_job_id = str(job_id or "").strip() or "unknown-job"
    root_job_id = current_job_id
    fallback_attempt = 1 if current_job_id.startswith("grammar-feedback-") else 0
    current_attempt = fallback_attempt

    try:
        from swarm_engine import swarm_engine as engine

        with engine.lock:
            metadata = engine.external_job_metadata.get(current_job_id)
    except Exception as lineage_error:
        # Metadata lookup is an optimization/guardrail, not a reason to turn a
        # valid first correction into an opaque provider failure.  The fallback
        # still prevents a legacy feedback job from being treated as a root.
        log_to_file(
            "[Bridge] Native grammar feedback lineage lookup failed for "
            f"{current_job_id}: {lineage_error.__class__.__name__}"
        )
        return root_job_id, current_attempt

    if not isinstance(metadata, dict):
        return root_job_id, current_attempt

    metadata_root = metadata.get("grammar_feedback_root_job_id")
    if isinstance(metadata_root, str) and metadata_root.strip():
        root_job_id = metadata_root.strip()

    try:
        metadata_attempt = int(metadata.get("grammar_feedback_attempt"))
    except (TypeError, ValueError):
        metadata_attempt = fallback_attempt
    if metadata_attempt >= 0:
        current_attempt = metadata_attempt

    return root_job_id, current_attempt

# A missing side-car stream is not proof that the worker disappeared. The
# swarm status endpoint can still see a queued/assigned task while the browser
# provider is opening the response stream. Keep those statuses non-terminal;
# only an explicit missing/finished status or the separate no-progress lease
# may release the task.
_ACTIVE_JOB_STATUSES = frozenset({
    "queued",
    "pending",
    "assigned_stuck",
    "running",
    "in_progress",
    "active",
})

_CONTINUATION_FAILURE_REASONS = frozenset({
    "ack_timeout",
    "http_status",
    "fetch_rejected",
    "fetch_stream_error",
    "response_body_unavailable",
    "completion_ended_without_stream",
    "xhr_error",
    "xhr_abort",
    "xhr_timeout",
    "xhr_send_exception",
    "provider_placeholder",
    "provider_continuation_failed",
})

# Electron/provider-host failures share the historical ``continuation_failed``
# terminal event for wire compatibility, but many of them are not continuation
# failures at all.  Keep the public diagnostic bounded to known internal codes
# without collapsing submit, renderer, stream, or provider failures into the
# misleading legacy continuation bucket.
_PROVIDER_FAILURE_REASONS = _CONTINUATION_FAILURE_REASONS | frozenset({
    "provider_failure",
    "provider_submit_failed",
    "provider_submit_unconfirmed",
    "electron_submit_timeout",
    "electron_submit_ambiguous",
    "connector_row_missing",
    "electron_stream_terminal_missing",
    "provider_task_failed",
    "event_processing_failed",
    "stream_append_failed",
    "provider_empty",
    "gemini_quill_text_mismatch",
    "gemini_terminal_fence_failed",
    "deepseek_submit_unconfirmed",
    "deepseek_send_button_stayed_disabled",
    "deepseek_send_failed_no_retry",
    "deepseek_textarea_not_found",
    "deepseek_send_button_not_found",
    "provider_generating_settle_timeout",
    "deepseek_retry_exhausted",
    "deepseek_retry_transport_timeout",
    "deepseek_retry_timeout_failed",
    "interaction_failed",
    "cancelled",
    "worker_tab_closed",
    "electron_renderer_lost",
    "electron_target_destroyed",
    "electron_target_replaced",
    "surface_error",
    "navigation_install_failed",
    "event_drain_failed",
    "codex_chatgpt_runtime_failed",
    "codex_chatgpt_runtime_incomplete",
    "chatgpt_model_control_unavailable",
})


def _stream_provenance(job_id: str) -> str:
    """Return job/stream identity and raw NDJSON path for bridge diagnostics."""
    # Backend stream files are keyed by the current job/stream id. Keep both
    # labels explicit so a log line can be correlated without interpretation.
    return (
        f"job_id={job_id}; stream_id={job_id}; "
        f"stream_path={stream_log_path(job_id)}"
    )


def _read_terminal_stream_text(task_id: str) -> str | None:
    """Read the authoritative terminal text for a completed normal chat stream.

    Normal chat jobs use ``submit_enabled=False`` and complete through the
    persisted stream ``done`` event. They deliberately do not populate
    ``swarm_engine.external_results``; that store belongs to the explicit
    external-harvest contract. Keep the non-stream response adapter aligned
    with the same terminal stream source used by the streaming response.
    """

    path = stream_log_path(task_id)
    if not path.exists():
        return None

    terminal_text = None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for raw_line in handle:
                try:
                    event = json.loads(raw_line)
                except (TypeError, ValueError):
                    continue
                if event.get("kind") != "done":
                    continue
                text = event.get("text")
                if isinstance(text, str):
                    terminal_text = text
                elif isinstance(event.get("delta"), str):
                    terminal_text = event["delta"]
    except OSError as exc:
        log_to_file(f"[Bridge] Failed to read terminal stream text for {task_id}: {exc}")
        return None

    return terminal_text


def _set_retry_window_deadline(current_deadline, now, requested_window_ms):
    """Start one bounded retry lease; repeated markers cannot extend it forever."""
    if current_deadline is not None:
        return current_deadline
    lease, _ = start_or_refresh_retry_lease(
        None,
        now=now,
        requested_window_ms=requested_window_ms,
        requested_mode="bounded",
        attempt=1,
    )
    return lease.deadline


def _append_timeout_fence(job_id: str, reason: str) -> bool:
    """Persist a terminal timeout fence before task cleanup.

    The task stream is the authoritative client-facing stream. A durable fence
    prevents a delayed browser provider event from reopening it after the SSE
    response has already terminated.
    """

    try:
        return append_stream_log(
            job_id,
            {
                "kind": "timeout",
                "text": "",
                "timeout_reason": str(reason)[:512],
                "ts": time.time(),
            },
        )
    except Exception as fence_error:
        log_to_file(f"[Bridge] Failed to persist timeout fence for {job_id}: {fence_error}")
        return False


def _safe_continuation_failure_reason(value) -> str:
    """Keep provider-host terminal diagnostics bounded and non-sensitive.

    The function name is retained for compatibility with existing imports and
    persisted ``continuation_failed`` events.  Unknown/free-form provider text
    is intentionally reduced to the generic provider failure code.
    """
    return value if value in _PROVIDER_FAILURE_REASONS else "provider_failure"


def _provider_failure_message(reason: str) -> str:
    """Render legacy continuation wording only for genuine legacy reasons."""
    if reason in _CONTINUATION_FAILURE_REASONS:
        return (
            "Provider continuation failed before a replacement stream was created "
            f"({reason})."
        )
    return f"Provider task failed ({reason})."


def _openai_tool_arguments_string(arguments: Any) -> str:
    """Serialize structured provider arguments without text/native reparsing."""
    if isinstance(arguments, str):
        return arguments or "{}"
    if arguments is None:
        return "{}"
    return json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))


def _tool_call_signature(tool_name: str, arguments: Any) -> tuple[str, str]:
    """Canonical semantic signature used only to suppress duplicate fallback emissions."""
    wire_arguments = _openai_tool_arguments_string(arguments)
    try:
        parsed = json.loads(wire_arguments)
        canonical_arguments = json.dumps(
            parsed,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError, json.JSONDecodeError):
        canonical_arguments = wire_arguments.strip()
    return str(tool_name or "").strip(), canonical_arguments


def _structured_tool_call_from_event(
    event: Dict[str, Any],
    valid_tool_names: set[str],
) -> Dict[str, Any]:
    """Project one canonical stream ``tool_call`` event into OpenAI shape."""
    call_id = str(event.get("call_id") or "").strip()
    tool_name = str(event.get("name") or "").strip()
    wire_type = str(event.get("wire_type") or "function").strip().lower()
    if not call_id:
        raise ValueError("Structured tool_call event is missing call_id")
    if not tool_name:
        raise ValueError("Structured tool_call event is missing name")
    if valid_tool_names and tool_name not in valid_tool_names:
        raise ValueError(f"Structured tool_call references undeclared client tool '{tool_name}'")
    if wire_type != "function":
        raise ValueError(f"Unsupported structured tool_call wire_type '{wire_type}'")
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": tool_name,
            "arguments": _openai_tool_arguments_string(event.get("arguments")),
        },
    }


def _openai_stream_error(message: str, *, code: str) -> dict[str, dict[str, str]]:
    """Build an error event accepted by OpenAI-compatible streaming clients.

    Streaming clients commonly validate every ``data:`` JSON event as either
    a chat-completion chunk or an OpenAI error envelope.  Keeping ``error`` an
    object is therefore part of the wire contract; a string error value makes
    clients reject the whole stream before they can surface the provider
    failure.
    """

    return {
        "error": {
            "message": str(message),
            "type": "server_error",
            "code": str(code),
        }
    }


def _unicode_multiline_field_guidance(
    native_cdata_open: str,
    native_cdata_close: str,
    native_tool_close_marker: str,
) -> str:
    """Describe Unicode multiline framing using the active profile boundary."""

    return (
        "Unicode multiline field: use "
        f"key={native_cdata_open} for multiline values; each field closes with "
        f"standalone {native_cdata_close} before the next key=.\n"
    )


def _native_grammar_diagnostic(
    tool_name,
    grammar_error,
    *,
    block_body=None,
    declared_fields=None,
) -> str:
    """Return one short, bounded diagnostic for a rejected native block."""

    text = str(grammar_error or "").replace("\r", " ").replace("\n", " ").strip()
    text = text[:300]
    line_number = getattr(grammar_error, "line_number", None)
    if line_number is None:
        match = re.search(r"\bline\s+(\d+)\b", text, re.IGNORECASE)
        line_number = int(match.group(1)) if match else None

    lines = str(block_body or "").strip().splitlines()
    offending_line = ""
    if isinstance(line_number, int) and 1 <= line_number <= len(lines):
        offending_line = lines[line_number - 1].strip()

    fields = sorted(
        {
            str(field).strip()
            for field in (declared_fields or ())
            if str(field).strip()
        }
    )
    parameter = ""
    if offending_line.startswith(("@@", "＠", "＋", "－")):
        # A batch/scope marker is a grammar construct, not a parameter name.
        parameter = ""
    elif "=" in offending_line:
        parameter = offending_line.split("=", 1)[0].strip()
    elif offending_line in fields:
        parameter = offending_line
    else:
        # A bare continuation line has no parameter name of its own. The
        # nearest preceding assignment is the most useful bounded hint for a
        # model repairing a malformed multiline field.
        for previous_line in reversed(lines[: max(0, (line_number or 1) - 1)]):
            if "=" not in previous_line:
                continue
            candidate = previous_line.split("=", 1)[0].strip()
            if candidate:
                parameter = candidate
                break
    if not parameter:
        match = re.search(r"\bat\s+(?!line\b)([A-Za-z0-9_.\[\]]+)", text, re.IGNORECASE)
        if match:
            parameter = match.group(1)

    if "expected path=value" in text:
        expected = "path=value"
    elif "expected key=value" in text:
        expected = "key=value or the declared grammar"
    else:
        expected = "the declared native grammar"

    if not offending_line:
        received = "unavailable"
    elif offending_line.startswith(("@@", "＠", "＋", "－")):
        received = "batch or scope marker"
    elif "=" in offending_line:
        received = "assignment line"
    else:
        received = "bare continuation line"

    return (
        f"Native syntax error: tool_name={str(tool_name).strip() or 'unknown_tool'}; "
        f"parameter={parameter or 'unknown'}; "
        f"line={line_number if line_number is not None else 'unknown'}; "
        f"received={received}; "
        f"expected={expected}."
    )


def _provider_for_tab(tab_id: int | None) -> str:
    """Read provider metadata without making provider recovery mandatory."""

    if tab_id is None:
        return ""
    try:
        from swarm_engine import swarm_engine as engine

        with engine.lock:
            tab = engine.tabs.get(int(tab_id))
            return str(getattr(tab, "provider", "") or "").strip().lower()
    except Exception:
        return ""


def _response_wait_timeout_seconds(ctx: PipelineContext, tab_id: int | None) -> float:
    """Return the generic idle wait only for providers without DeepSeek retry.

    DeepSeek owns its existing Continue/regenerate retry contract and retains
    the legacy no-progress limit outside an active retry lease. Other browser
    providers use the backend-configured client wait window.
    """

    if _provider_for_tab(tab_id).startswith("deepseek"):
        return STREAM_NO_PROGRESS_TIMEOUT_SECONDS

    configured_response_wait_ms = getattr(
        ctx,
        "provider_response_wait_timeout_ms",
        None,
    )
    if configured_response_wait_ms is None:
        # Direct unit callers and legacy contexts did not snapshot the setting.
        return STREAM_NO_PROGRESS_TIMEOUT_SECONDS
    return (
        normalize_provider_response_wait_timeout_ms(configured_response_wait_ms)
        / 1000.0
    )


def _is_native_line_start(text: str, index: int) -> bool:
    """Return whether an absolute marker index is at a native line start."""

    return index <= 0 or text[index - 1] in "\r\n"


def _consume_checkpoint_fragment(
    pending_intent: str, remaining: str, profile=None
) -> tuple[str, bool, int]:
    """Consume checkpoint text while preserving strict native close semantics."""

    prior_intent_length = len(pending_intent)
    checkpoint_scan = pending_intent + remaining
    close_span = find_native_close_line(checkpoint_scan, profile=profile)
    if close_span is None:
        return checkpoint_scan, False, len(remaining)

    close_start, close_end = close_span
    consumed_new = max(0, close_end - prior_intent_length)
    return checkpoint_scan[:close_start], True, consumed_new


def _is_qa_worker_tab(tab_id: int) -> bool:
    """Return whether a registered tab is owned by the backend QA daemon."""

    try:
        from swarm_engine import swarm_engine as engine

        with engine.lock:
            tab = engine.tabs.get(int(tab_id))
            return bool(tab and str(getattr(tab, "role", "")).strip() == "qa_worker")
    except Exception as exc:
        log_to_file(f"[Bridge] Failed to identify QA worker tab {tab_id}: {exc}")
        return False


def _find_unclosed_native_tool(text: str, valid_tool_names=None, *, profile=None):
    """Return the first native tool opener with no complete closing line."""

    return find_unclosed_native_tool(text, valid_tool_names, profile=profile)


def _build_client_delegation_task(tool_name: str, tool_args) -> str:
    """Preserve an arbitrary client delegation call as a worker task.

    The client tool name is intentionally opaque to BackendOS.  The ordered
    set_as_hub -> next-tool protocol, not a hard-coded tool name, identifies
    the delegation.  Keep the original name and arguments in the worker task
    so the worker can interpret the client contract without Bridge branching
    on vendor-specific names.
    """
    if isinstance(tool_args, str):
        try:
            parsed_args = json.loads(tool_args)
        except (TypeError, ValueError):
            args_text = tool_args
        else:
            args_text = json.dumps(parsed_args, ensure_ascii=False, separators=(",", ":"))
    elif isinstance(tool_args, (dict, list)):
        args_text = json.dumps(tool_args, ensure_ascii=False, separators=(",", ":"))
    else:
        args_text = str(tool_args or "")
    return f"[CLIENT DELEGATION TOOL]\nname={tool_name}\narguments={args_text}"


def _register_emitted_client_tool(
    job_id: str,
    tool_name: str,
    tool_args: Any,
    default_call_id: Optional[str] = None,
    direct_tab_id: Optional[int] = None,
    standalone_boundary_grace: bool = False,
) -> str:
    """Register client-owned tool correlation for delegated or direct Electron turns."""
    call_id = default_call_id or f"call_{uuid.uuid4().hex[:12]}"
    try:
        from bridge_core.behavior import get_delegation_broker, ToolCallEnvelope
        broker = get_delegation_broker()
        lease = broker.get_worker_lease_by_job_id(job_id)
        if lease:
            call_env = ToolCallEnvelope(
                root_session_id=lease.root_session_id,
                worker_session_id=lease.worker_session_id,
                call_id=call_id,
                tool_name=tool_name,
                arguments=tool_args,
                source="worker",
                return_owner="client_harness",
                standalone_boundary_grace=bool(standalone_boundary_grace),
            )
            broker.register_tool_call(call_env)
            log_to_file(
                f"[Bridge] Registered client-owned tool call {call_id} ({tool_name}) "
                f"for worker lease {lease.worker_session_id} under root {lease.root_session_id}"
            )
        elif direct_tab_id is not None:
            broker.register_direct_tool_call(
                call_id=call_id,
                job_id=job_id,
                provider_worker_id=int(direct_tab_id),
                provider=_provider_for_tab(direct_tab_id),
                tool_name=tool_name,
                arguments=tool_args,
                standalone_boundary_grace=bool(standalone_boundary_grace),
            )
            log_to_file(
                f"[Bridge] Registered direct client-owned tool call {call_id} ({tool_name}) "
                f"for Tab {int(direct_tab_id)} job {job_id}"
            )
    except Exception as e:
        log_to_file(f"[Bridge] Warning registering tool call in broker: {e}")
    return call_id


def _parse_harvest_tool_args(
    raw_tag: str,
    tool_args,
    syntax_version=None,
    allow_batch: bool = True,
    profile=None,
):
    """Decode the terminal harvest arguments without losing native booleans.

    ``tool_args`` is normally already the JSON produced by the native parser,
    but the stream parser also has recovery paths that can leave it as a raw
    string.  The exact raw tool block is the authoritative fallback; parsing
    it again prevents ``close_after_harvest=true`` from silently becoming
    false merely because a snapshot boundary split the arguments.
    """
    candidates = []
    if isinstance(tool_args, dict):
        candidates.append(tool_args)
    elif isinstance(tool_args, str):
        candidates.append(tool_args)

    native_block = find_native_compat_tool_block(
        raw_tag or "",
        valid_tool_names={"swarmExternalHarvest"},
        profile=profile,
    )
    if native_block is not None and native_block.tool_name == "swarmExternalHarvest":
        try:
            candidates.append(
                _parse_tool_block_payload(
                    native_block.body.strip(),
                    syntax_version=syntax_version,
                    allow_batch=allow_batch,
                )
            )
        except Exception:
            pass

    for candidate in candidates:
        if isinstance(candidate, dict):
            return candidate
        if not isinstance(candidate, str):
            continue
        try:
            parsed = json.loads(candidate)
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if isinstance(parsed, dict):
            return parsed
    return {}


def _resolve_active_worker_handoff(hub_tab_id: int, requested_job_id: str = ""):
    """Return the live Hub→worker pair, recovering it after a process race."""
    worker_info = get_active_hijacked_session(
        hub_tab_id,
        sessions=hijacked_sessions,
    )
    if worker_info and (
        not requested_job_id
        or len(worker_info) < 2
        or str(worker_info[1]) == str(requested_job_id)
    ):
        return worker_info

    # The in-memory map is deliberately only a routing cache.  The engine's
    # persisted parent/job metadata is authoritative after a restart or when
    # an intermediate harvest raced the stream bridge.
    try:
        from swarm_engine import swarm_engine as engine

        with engine.lock:
            candidate_job_ids = []
            if requested_job_id:
                candidate_job_ids.append(str(requested_job_id))
            candidate_job_ids.extend(
                str(job_id)
                for job_id in engine.external_parent_tabs
                if str(job_id) not in candidate_job_ids
            )
            for raw_job_id in candidate_job_ids:
                try:
                    parent_tab_id = int(engine.external_parent_tabs.get(raw_job_id))
                except (TypeError, ValueError):
                    continue
                if parent_tab_id != int(hub_tab_id):
                    continue
                metadata = engine.external_job_metadata.get(raw_job_id) or {}
                try:
                    worker_tab_id = int(metadata.get("tab_id"))
                except (TypeError, ValueError):
                    continue
                if worker_tab_id == int(hub_tab_id):
                    continue
                if raw_job_id in getattr(engine, "external_results", {}):
                    continue
                recovered = (worker_tab_id, str(raw_job_id))
                hijacked_sessions[hub_tab_id] = recovered
                log_to_file(
                    f"[Bridge] Recovered Hub {hub_tab_id} -> Worker {worker_tab_id} "
                    f"for harvest job {raw_job_id} from engine state."
                )
                return recovered
    except Exception as err:
        log_to_file(f"[Bridge] Failed to recover worker handoff mapping: {err}")
    return None


async def _ack_stream_completion(
    stream_client,
    task_id: str,
    target_tab_id: int,
) -> bool:
    """Release the exact non-harvest task that owns a terminal stream."""

    completion_tab_id = target_tab_id
    active_worker_info = hijacked_sessions.get(target_tab_id)
    if active_worker_info:
        completion_tab_id = active_worker_info[0]

    try:
        complete_res = await stream_client.post(
            "/swarm/streams/complete",
            json={"task_id": task_id, "tab_id": completion_tab_id},
            headers={"Authorization": f"Bearer {get_app_token()}"},
            timeout=15.0,
        )
        if complete_res.status_code >= 300:
            log_to_file(
                f"[Bridge] Stream completion ACK failed for {task_id}: "
                f"HTTP {complete_res.status_code}"
            )
            return False

        complete_data = complete_res.json()
        log_to_file(
            f"[Bridge] Stream completion ACK for {task_id}: "
            f"cleared={complete_data.get('cleared', False)}"
        )
        return True
    except Exception as complete_err:
        # ACK failure must remain visible without corrupting an otherwise valid
        # provider response. Supervision can recover a stranded worker later.
        log_to_file(
            f"[Bridge] Stream completion ACK error for {task_id}: {complete_err}"
        )
        return False


async def cleanup_timed_out_stream_task(
    stream_client,
    task_id: str,
    target_tab_id: int,
    *,
    quarantine_tab: bool = False,
) -> None:
    """Release the exact task that owns a stream which timed out.

    Normal chat jobs use submit_enabled=False and are released by the guarded
    stream-completion ACK. A delegated worker uses explicit harvest and must
    instead be cancelled through the recovery endpoint when its side-car
    stream stalls; otherwise its current task remains busy forever.
    """
    completion_tab_id = target_tab_id
    worker_info = hijacked_sessions.get(target_tab_id)
    if worker_info and len(worker_info) >= 1:
        completion_tab_id = worker_info[0]

    # Snapshot job ownership before the completion ACK can delete metadata.
    # Electron may re-register under the same numeric tab ID while the HTTP
    # cleanup awaits: never fence its replacement based on an old timeout.
    quarantine_target_tab_id = completion_tab_id
    timeout_job_registration = None
    if quarantine_tab:
        from swarm_engine import swarm_engine as engine

        with engine.lock:
            job_metadata = engine.external_job_metadata.get(task_id)
            if isinstance(job_metadata, dict):
                timeout_job_registration = (
                    job_metadata.get("tab_id"),
                    job_metadata.get("registration_kind"),
                    job_metadata.get("registration_id"),
                )

    try:
        complete_res = await stream_client.post(
            "/swarm/streams/complete",
            json={"task_id": task_id, "tab_id": completion_tab_id},
            headers={"Authorization": f"Bearer {get_app_token()}"},
            timeout=15.0,
        )
        log_to_file(
            f"[Bridge] Timeout cleanup ACK for {task_id}: "
            f"HTTP {getattr(complete_res, 'status_code', 'unknown')}"
        )
    except Exception as cleanup_err:
        log_to_file(f"[Bridge] Timeout cleanup ACK failed for {task_id}: {cleanup_err}")

    # If the timed-out stream belongs to a delegated worker, the completion
    # ACK intentionally leaves submit_enabled=True tasks tracked. Cancel that
    # exact worker task as a second, task-id-correlated cleanup step.
    worker_info = hijacked_sessions.get(target_tab_id)

    if worker_info and len(worker_info) >= 2 and str(worker_info[1]) == str(task_id):
        worker_tab_id = worker_info[0]
        try:
            recover_res = await stream_client.post(
                f"/swarm/tabs/{int(worker_tab_id)}/recover",
                params={"action": "cancel"},
                headers={"Authorization": f"Bearer {get_app_token()}"},
                timeout=15.0,
            )
            log_to_file(
                f"[Bridge] Timeout worker recovery for {task_id} "
                f"(tab={worker_tab_id}): HTTP {getattr(recover_res, 'status_code', 'unknown')}"
            )
        except Exception as recover_err:
            log_to_file(
                f"[Bridge] Timeout worker recovery failed for {task_id}: {recover_err}"
            )
        finally:
            # Do not route subsequent Hub turns to a worker whose task was
            # cancelled by timeout. A future delegation may establish a new pair.
            hijacked_sessions.pop(target_tab_id, None)

    if quarantine_tab:
        try:
            with engine.lock:
                current_tab = engine.tabs.get(int(quarantine_target_tab_id))
                current_kind = getattr(current_tab, "registration_kind", None)
                current_registration_id = getattr(current_tab, "registration_id", None)
                old_tab_id, old_kind, old_registration_id = (
                    timeout_job_registration or (None, None, None)
                )
                # Either side of an Electron incarnation transition needs a
                # task-bound proof. Missing/legacy metadata is not such proof.
                electron_route = current_kind == "electron" or old_kind == "electron"
                valid_electron_owner = (
                    old_kind == "electron"
                    and current_kind == "electron"
                    and bool(old_registration_id)
                    and old_registration_id == current_registration_id
                    and old_tab_id == int(quarantine_target_tab_id)
                )
                active_payload = getattr(current_tab, "current_task_payload", None)
                newer_task_running = (
                    isinstance(active_payload, dict)
                    and bool(active_payload.get("task_id"))
                    and active_payload.get("task_id") != task_id
                )
                if (electron_route and not valid_electron_owner) or newer_task_running:
                    log_to_file(
                        f"[Bridge] Skipped stale timeout quarantine for job {task_id} "
                        f"tab {quarantine_target_tab_id}: job_registration={old_registration_id!r}, "
                        f"current_registration={current_registration_id!r}, "
                        f"newer_task_running={newer_task_running}."
                    )
                else:
                    quarantine_tab_routing_state(quarantine_target_tab_id)
                    log_to_file(
                        f"[Bridge] Quarantined timed-out stream tab {quarantine_target_tab_id}; "
                        "route is fenced until explicit recovery."
                    )
        except Exception as quarantine_err:
            log_to_file(
                f"[Bridge] Failed to quarantine timed-out stream tab "
                f"{quarantine_target_tab_id}: {quarantine_err}"
            )


class StreamOrchestrator:
    @staticmethod
    async def generate_sse(ctx: PipelineContext):
        base_url = get_base_url(ctx.request.url.port or 3210)
        request_port = ctx.request.url.port or 3210
        tools = list(getattr(ctx, "provider_tools", None) or ctx.tools or [])
        plugin_configs = ctx.plugin_configs
        job_id = ctx.job_id
        qa_internal_job_id = job_id
        grammar_feedback_limit_error: Optional[NativeGrammarFeedbackLimitExceeded] = None
        request_id = ctx.request_id
        target_tab_id = ctx.target_tab_id
        feedback_tab_id = (
            ctx.actual_enqueue_tab_id
            if ctx.actual_enqueue_tab_id is not None
            else target_tab_id
        )
        # ROUTING INVARIANT: target_tab_id is the stream currently being
        # polled, while feedback_tab_id owns parser/recovery follow-up
        # injections. They may differ during the initial enqueue/hijack, but
        # once context rotation activates a replacement tab they MUST move
        # together. A stale feedback_tab_id sends recovery to the retired tab,
        # gets a 404, and can expose the provider's unparsed continuation.
        model = ctx.model
        system_msg = ctx.system_msg
        shield_system_prompt = ctx.bridge_settings.get("shield_system_prompt", False)
        stream = ctx.stream
        response_wait_timeout_seconds = _response_wait_timeout_seconds(
            ctx,
            ctx.actual_enqueue_tab_id or target_tab_id,
        )
        
        bridge_settings = get_bridge_settings()
        is_qa_worker_tab = _is_qa_worker_tab(target_tab_id)
        internal_tool_names = get_internal_tool_names(bridge_settings)
        validation_tools = [
            tool
            for tool in (tools or [])
            if not (
                isinstance(tool, dict)
                and isinstance(tool.get("function"), dict)
                and tool["function"].get("name") in internal_tool_names
            )
        ]
        # Disabled internal tools remain in the validation view so a
        # hallucinated call can receive an explicit disabled-capability error.
        validation_tools.extend(get_internal_tool_definitions(bridge_settings))
        valid_tool_names = {
            t.get("function", {}).get("name")
            for t in validation_tools
            if isinstance(t, dict) and t.get("function", {}).get("name")
        }
        native_tool_fields = _native_tool_field_names(validation_tools)
        if is_qa_worker_tab:
            valid_tool_names.update(QA_INTERNAL_TOOL_NAMES)

        # Match the prompt/enqueue profile for this request even if Dashboard
        # settings change before streaming begins.
        grammar_settings = getattr(ctx, "bridge_settings", None) or bridge_settings
        use_native_grammar = grammar_settings.get("use_native_grammar_protocol", False)
        deepseek_foreign_recovery_enabled = bool(
            use_native_grammar
            and analyze_deepseek_foreign_tools is not None
            and _provider_for_tab(target_tab_id).startswith("deepseek")
        )
        native_grammar_profile = resolve_native_grammar_profile(
            grammar_settings.get("native_grammar_syntax_version")
        )
        native_grammar_syntax_version = native_grammar_profile.id
        use_native_grammar_batch = (
            grammar_settings.get("use_native_grammar_batch_mode", False)
            and native_grammar_profile.supports_batch
        )
        native_cdata_open = native_grammar_profile.cdata_open_marker
        native_cdata_close = native_grammar_profile.cdata_close_marker
        native_cdata_is_unicode = native_grammar_profile.uses_unicode_batch_rules
        if (
            not is_qa_worker_tab
            and str(bridge_settings.get("qa_daemon_enabled", True)).lower() != "false"
        ):
            valid_tool_names.add("checkpoint")

        def _build_task_companion_fields(task_job_id: str) -> dict[str, Any]:
            file_upload_enabled = (
                is_gemini_file_upload_enabled(grammar_settings)
                or is_deepseek_file_upload_enabled(grammar_settings)
                or is_qwen_file_upload_enabled(grammar_settings)
            )
            companion_tools = None
            companion_grammar = None
            if file_upload_enabled:
                from bridge_core.prompt_formatter import build_companion_artifacts

                companion_tools, companion_grammar = build_companion_artifacts(
                    tools,
                    settings=grammar_settings,
                    request_id=task_job_id,
                )
            return {
                "tools": list(tools) if tools else None,
                "native_grammar_syntax_version": native_grammar_syntax_version,
                "gemini_file_upload_enabled": is_gemini_file_upload_enabled(grammar_settings),
                "gemini_multi_block_tool_enabled": is_gemini_multi_block_tool_enabled(grammar_settings),
                "deepseek_file_upload_enabled": is_deepseek_file_upload_enabled(grammar_settings),
                "deepseek_multi_block_tool_enabled": is_deepseek_multi_block_tool_enabled(grammar_settings),
                "qwen_file_upload_enabled": is_qwen_file_upload_enabled(grammar_settings),
                "qwen_multi_block_tool_enabled": is_qwen_multi_block_tool_enabled(grammar_settings),
                "companion_tools_content": companion_tools,
                "companion_grammar_content": companion_grammar,
            }

        def schedule_qa_checkpoint(intent_text: str) -> None:
            """Register one exact-parent QA gate without holding the client stream."""

            if str(bridge_settings.get("qa_daemon_enabled", True)).lower() == "false":
                log_to_file("[Bridge] Checkpoint ignored because QA Daemon is disabled.")
                return
            intent_text = str(intent_text or "").strip()
            if not intent_text:
                log_to_file("[Bridge] Checkpoint ignored because intent is empty.")
                return
            conversation_key = derive_conversation_key(ctx.body, target_tab_id)
            gate_id = register_checkpoint(
                job_id,
                target_tab_id,
                conversation_key,
            )
            log_to_file(
                f"[Bridge] Registered QA gate {gate_id} for tab={target_tab_id} "
                f"conversation={conversation_key}."
            )
            from bridge_core.watchdog import _dispatch_qa_task

            asyncio.create_task(
                _dispatch_qa_task(
                    target_tab_id,
                    job_id,
                    intent_text,
                    tools=tools,
                    req_port=request_port,
                    request=ctx.request,
                )
            )

        async def reject_disabled_hub_control(client) -> str:
            """Reject a hallucinated set_as_hub without registering the tab."""

            error_job_id = f"hub-control-error-{str(uuid.uuid4())[:8]}"
            hub_companion = _build_task_companion_fields(error_job_id)
            response = await client.post(
                "/swarm/external/enqueue",
                json={
                    "text": (
                        "[System Error]\n"
                        "Native Hub-Agent is disabled in the Dashboard. "
                        "Do not call set_as_hub or client-provided delegation tools. "
                        "Continue with ordinary tools, or use launch_as_worker only "
                        "when it is explicitly available."
                    ),
                    "client_job_id": error_job_id,
                    "tab_id": target_tab_id,
                    "parent_tab_id": None,
                    "submit_enabled": False,
                    **hub_companion,
                },
                headers={"Authorization": f"Bearer {get_app_token()}"},
                timeout=30.0,
            )
            response.raise_for_status()
            return error_job_id

        async def reject_disabled_internal_tool(stream_client, tool_name: str) -> str:
            """Reject a disabled internal capability without re-prompting it."""

            error_job_id = f"internal-tool-error-{str(uuid.uuid4())[:8]}"
            tool_companion = _build_task_companion_fields(error_job_id)
            response = await stream_client.post(
                "/swarm/external/enqueue",
                json={
                    "text": get_internal_tool_disabled_message(tool_name),
                    "client_job_id": error_job_id,
                    "tab_id": target_tab_id,
                    "parent_tab_id": None,
                    "submit_enabled": False,
                    **tool_companion,
                },
                headers={"Authorization": f"Bearer {get_app_token()}"},
                timeout=30.0,
            )
            response.raise_for_status()
            return error_job_id

        async def enqueue_scanner_tool_result(
            stream_client,
            wire_tool_name: str,
            tool_args: Any,
        ) -> str:
            """Execute one Scanner meta-tool internally and resume this provider tab."""

            logical_name = scanner_logical_tool_from_provider_name(wire_tool_name)
            if logical_name is None:
                raise ValueError(f"{wire_tool_name!r} is not an MCP-Scanner provider tool")
            parsed_args = tool_args
            if isinstance(parsed_args, str):
                parsed_args = repair_json(parsed_args)
                if isinstance(parsed_args, str):
                    try:
                        parsed_args = json.loads(parsed_args)
                    except (TypeError, ValueError, json.JSONDecodeError):
                        pass
            if not isinstance(parsed_args, dict):
                result_payload: dict[str, Any] = {
                    "status": "error",
                    "owner": "mcp_scanner",
                    "tool": logical_name,
                    "error": {
                        "code": "SCANNER_INVALID_ARGUMENTS",
                        "message": "Scanner tool input must be an object",
                    },
                }
            else:
                try:
                    result_payload = await dispatch_scanner_tool(
                        logical_name,
                        parsed_args,
                        settings=getattr(ctx, "bridge_settings", None) or {},
                    )
                except MCPScannerError as scanner_error:
                    result_payload = {
                        "status": "error",
                        "owner": "mcp_scanner",
                        "tool": logical_name,
                        "error": scanner_error.public_dict(),
                    }
                except Exception as scanner_error:
                    log_to_file(
                        f"[Bridge] MCP-Scanner internal dispatch failed for {logical_name}: "
                        f"{scanner_error.__class__.__name__}"
                    )
                    result_payload = {
                        "status": "error",
                        "owner": "mcp_scanner",
                        "tool": logical_name,
                        "error": {
                            "code": "SCANNER_INTERNAL_ERROR",
                            "message": "BackendOS could not complete the MCP-Scanner request",
                        },
                    }

            scanner_job_id = f"scanner-tool-{str(uuid.uuid4())[:8]}"
            scanner_companion = _build_task_companion_fields(scanner_job_id)
            response = await stream_client.post(
                "/swarm/external/enqueue",
                json={
                    "text": (
                        f"[BackendOS MCP-Scanner Tool Result ({logical_name})]\n"
                        f"{json.dumps(result_payload, ensure_ascii=False)}"
                    ),
                    "client_job_id": scanner_job_id,
                    "tab_id": feedback_tab_id,
                    "parent_tab_id": None,
                    "submit_enabled": False,
                    **scanner_companion,
                },
                headers={"Authorization": f"Bearer {get_app_token()}"},
                timeout=30.0,
            )
            response.raise_for_status()
            log_to_file(
                f"[Bridge] Executed MCP-Scanner capability {logical_name} internally; "
                f"queued provider continuation {scanner_job_id}."
            )
            return scanner_job_id

        async def prepare_context_rotation(stream_client, current_tab_id, summary, reason):
            """Provision and enqueue a replacement for either stream mode."""
            from swarm_engine import swarm_engine as engine

            with engine.lock:
                current_tab = engine.tabs.get(int(current_tab_id))
                current_role = current_tab.role if current_tab else None
                current_provider = getattr(current_tab, "provider", None) if current_tab else None
                current_registration_kind = (
                    getattr(current_tab, "registration_kind", None)
                    if current_tab
                    else None
                )

            replacement_role = current_role or "backend-os-browser"
            if replacement_role in {"hub", "swarm_hub"}:
                replacement_role = "hub"
            replacement_provider = current_provider or bridge_settings.get("preferred_provider", "deepseek")
            snapshot = save_context_snapshot(current_tab_id, summary, reason)

            host_driver = (
                get_host_driver_for_registration_kind(
                    current_registration_kind,
                    settings=bridge_settings,
                )
                if current_tab is not None
                else get_host_driver_for_settings(bridge_settings)
            )
            new_tab_id = await host_driver.provision_worker(
                stream_client,
                role=replacement_role,
                enable_stream_sync=True,
                provider=replacement_provider,
            )
            if not new_tab_id:
                raise RuntimeError("replacement tab provisioning returned no tab_id")

            compact_job_id = f"compact-{str(uuid.uuid4())[:8]}"
            replacement_system_prompt = build_initial_system_prompt(
                system_msg,
                grammar_settings,
                is_new_tab=True,
                user_msg_count=1,
                provider=replacement_provider,
            )
            replacement_tool_guidance = build_tool_guidance(
                tools,
                settings=grammar_settings,
            )
            bootstrap_prompt = (
                f"{replacement_system_prompt}{replacement_tool_guidance}\n\n"
                f"{build_compaction_bootstrap(snapshot, current_tab_id)}"
            )
            compact_companion = _build_task_companion_fields(compact_job_id)
            enqueue_response = await stream_client.post(
                "/swarm/external/enqueue",
                json={
                    "text": bootstrap_prompt,
                    "client_job_id": compact_job_id,
                    "tab_id": new_tab_id,
                    "parent_tab_id": None,
                    "submit_enabled": False,
                    "one_shot": False,
                    **compact_companion,
                },
                headers={"Authorization": f"Bearer {get_app_token()}"},
                timeout=30.0,
            )
            enqueue_response.raise_for_status()

            # The compact bootstrap already contains this tab's initial system
            # contract and tool guidance. Record that fact before the next
            # client turn reaches PromptBuilder, otherwise that turn treats the
            # replacement as brand new and injects the whole contract again.
            initiated_tabs.add(int(new_tab_id))
            tab_tool_signatures[int(new_tab_id)] = get_tool_signature(tools)

            # Make the replacement authoritative before the old tab can be
            # unregistered. Otherwise unregistering the old tab clears the
            # cached tab-blind route and the next request auto-provisions
            # another worker.
            host_driver.activate_replacement_route(
                old_tab_id=int(current_tab_id),
                new_tab_id=int(new_tab_id),
                provider=replacement_provider,
            )
            reset_client_turns(ctx.conversation_key)

            # Retire through the owner of the old tab. Extension keeps its
            # durable RETIRE/SSE semantics; Electron uses its authenticated
            # lifecycle API. The replacement enqueue deliberately carries no
            # Extension-only ``retire_tab_id`` marker: physical lifecycle is
            # owned exclusively by the selected HostDriver.
            try:
                await host_driver.retire_worker(
                    tab_id=int(current_tab_id),
                    replacement_tab_id=int(new_tab_id),
                    reason=str(reason or "context_compaction"),
                )
            except Exception as retire_error:
                log_to_file(
                    f"[Bridge] Direct physical retire command failed for "
                    f"{current_tab_id}->{new_tab_id} on host={host_driver.name}: {retire_error}"
                )

            log_to_file(
                f"[Bridge] Context rotation prepared: {current_tab_id} -> {new_tab_id} "
                f"context_id={snapshot.context_id} provider={replacement_provider}"
            )
            return compact_job_id, int(new_tab_id)

        async def enqueue_native_grammar_feedback(
            stream_client,
            current_tab_id,
            tool_name,
            grammar_error,
            draft_sources=None,
            draft_args=None,
            parent_tab_id=None,
            unclosed_block=False,
            unclosed_cdata=False,
            unclosed_boundary_kind=None,
            error_stage="Parser",
            grammar_block_body=None,
            declared_fields=None,
            provider_diagnostic=None,
        ):
            """Return a continuation that feeds a parse/schema error to the browser LLM.

            A malformed native block has no valid OpenAI ``tool_call_id`` yet, so
            it cannot be represented as a normal client tool result.  Keep the
            feedback on the same browser session instead, using the same
            external-enqueue continuation path as plugin/tool results.
            """
            nonlocal grammar_feedback_limit_error

            feedback_root_job_id, completed_feedback_attempts = (
                _native_grammar_feedback_lineage(job_id)
            )
            next_feedback_attempt = completed_feedback_attempts + 1
            if next_feedback_attempt > MAX_NATIVE_GRAMMAR_FEEDBACK_ATTEMPTS:
                grammar_feedback_limit_error = NativeGrammarFeedbackLimitExceeded(
                    root_job_id=feedback_root_job_id,
                    attempted_feedback=next_feedback_attempt,
                )
                log_to_file(
                    "[Bridge] Native grammar feedback budget exhausted; "
                    f"root_job_id={feedback_root_job_id}; "
                    f"completed_attempts={completed_feedback_attempts}; "
                    f"{_stream_provenance(job_id)}"
                )
                raise grammar_feedback_limit_error

            new_draft_offers = draft_store.register(
                draft_sources or [],
                tool_name=tool_name,
                owner_tab_id=int(current_tab_id),
                parent_tab_id=(
                    int(parent_tab_id) if parent_tab_id is not None else None
                ),
            )
            draft_offers = list(new_draft_offers)
            if draft_args is not None:
                try:
                    draft_offers.extend(
                        draft_store.inspect_json(
                            draft_args,
                            tool_name=tool_name,
                            owner_tab_id=int(current_tab_id),
                            parent_tab_id=(
                                int(parent_tab_id) if parent_tab_id is not None else None
                            ),
                        )
                    )
                except DraftRecoveryError:
                    # The normal draft-recovery path owns invalid/expired
                    # tokens. Schema feedback must not expose or resurrect
                    # an invalid token.
                    pass
            feedback_job_id = f"grammar-feedback-{str(uuid.uuid4())[:8]}"
            grammar_error_text = str(grammar_error)
            syntax_diagnostic = ""
            if grammar_block_body is not None and error_stage != "Schema":
                syntax_diagnostic = _native_grammar_diagnostic(
                    tool_name,
                    grammar_error,
                    block_body=grammar_block_body,
                    declared_fields=declared_fields,
                )
            if unclosed_block:
                feedback_text = "Native tool block was not closed.\n"
                if unclosed_boundary_kind == "attached_close":
                    feedback_text += (
                        f"Boundary error: the active closer {native_tool_close_marker} has trailing text. "
                        "The closer must be the only content on its line. "
                        f"Emit exactly one standalone {native_tool_close_marker} line after the final "
                        "assignment and remove all trailing text after it.\n"
                    )
                elif unclosed_boundary_kind == "missing_close":
                    feedback_text += (
                        f"Boundary error: the active closer {native_tool_close_marker} is missing. "
                        f"End the block with one standalone {native_tool_close_marker} line.\n"
                    )
                if unclosed_cdata and not native_cdata_is_unicode:
                    feedback_text += (
                        "Close each CDATA field with standalone ]]> before the final standalone "
                        f"{native_tool_close_marker}.\n"
                    )
            elif provider_diagnostic:
                feedback_text = (
                    f"Previous native tool call for {tool_name} was rejected before execution.\n"
                    f"{provider_diagnostic}\n"
                )
            elif error_stage == "Schema":
                feedback_text = (
                    f"Previous native tool call for {tool_name} was rejected before execution.\n"
                    f"Schema error: {grammar_error_text}\n"
                    "Correct only the missing or invalid argument; preserve any offered draft tokens.\n"
                )
                if isinstance(grammar_error, ToolSchemaError):
                    schema_repair = format_tool_schema_repair(
                        validation_tools,
                        tool_name,
                        draft_args,
                        grammar_error,
                    )
                    if schema_repair:
                        feedback_text += "\n".join(schema_repair) + "\n"
            elif error_stage == "Recovery":
                feedback_text = (
                    f"The previous native tool call for {tool_name} was not executed.\n"
                    "This is an immediate correction turn, not a result, completion, or limit notice. "
                    "Emit the corrected native tool call now.\n"
                    f"Recovery note: {grammar_error_text}\n"
                )
            else:
                feedback_text = f"Previous native tool call for {tool_name} was rejected before execution.\n"
                if syntax_diagnostic:
                    feedback_text += syntax_diagnostic + "\n"
                else:
                    feedback_text += f"{error_stage} error: {grammar_error_text}\n"
                if (
                    not draft_offers
                    and (
                        "expected key=" in grammar_error_text
                        or "CDATA" in grammar_error_text
                        or "expected path=value" in grammar_error_text
                        or "Unicode batch marker" in grammar_error_text
                    )
                ):
                    if native_cdata_is_unicode:
                        if (
                            "expected path=value" in grammar_error_text
                            or "Unicode batch marker" in grammar_error_text
                        ):
                            feedback_text += (
                                "Unicode framing: use path=value for one-line values; "
                                f"use path={native_cdata_open} for real newlines, close with standalone "
                                f"{native_cdata_close}, and never emit bare continuation lines.\n"
                            )
                        else:
                            feedback_text += _unicode_multiline_field_guidance(
                                native_cdata_open,
                                native_cdata_close,
                                native_tool_close_marker,
                            )
                    else:
                        feedback_text += (
                            "CDATA: use key=<![CDATA[ for multiline values; each field closes with "
                            "standalone ]]> before the next key= or :::; never emit bare continuation lines.\n"
                        )
                if not use_native_grammar_batch and (
                    "@@" in grammar_error_text
                    or "batch array/scope grammar is disabled" in grammar_error_text
                ):
                    feedback_text += (
                        "Use direct key=value assignments with indexed paths such as "
                        "items[0].field=value or items[]=value in this tool-call format.\n"
                    )
                if not (
                    native_cdata_is_unicode
                    and (
                        "expected path=value" in grammar_error_text
                        or "Unicode batch marker" in grammar_error_text
                    )
                ):
                    feedback_text += "Use the declared schema.\n"
            if not draft_offers and (
                "expected path=value" in grammar_error_text
                or "Unicode batch marker" in grammar_error_text
            ):
                feedback_text += (
                    "No draft token is available because no safely framed multiline value "
                    "was recovered; regenerate the invalid field from the original task.\n"
                )
            if draft_offers:
                assignments = "\n".join(
                    f"{offer.field_path}={offer.token}" for offer in draft_offers
                )
                feedback_text += (
                    "Re-emit exactly one complete native tool call using the active grammar "
                    "established at the beginning. Output only that block; no answer, explanation, "
                    "summary, manual workaround, alternate syntax, or extra delimiters.\n"
                    "Keep all valid fields unchanged. Use these draft assignments literally:\n"
                    f"{assignments}\n"
                    "Do not regenerate, quote, or multiline-frame these fields; do not emit any "
                    "assignment outside the block."
                )
            else:
                feedback_text += (
                    "Do not repeat the rejected syntax. Verify the complete tool call against the exact "
                    "active grammar established at the beginning, including its required framing and fields; "
                    "emit only a complete block that parses under it, with no prose, mixed formats, or trailing syntax."
                )
            try:
                feedback_companion = _build_task_companion_fields(feedback_job_id)
                feedback_payload = {
                    "text": feedback_text,
                    "client_job_id": feedback_job_id,
                    "grammar_feedback_root_job_id": feedback_root_job_id,
                    "grammar_feedback_attempt": next_feedback_attempt,
                    "tab_id": int(current_tab_id),
                    "parent_tab_id": parent_tab_id,
                    "submit_enabled": False,
                    # Parser/schema correction belongs to the provider's
                    # current turn.  It must not wait behind a new-client
                    # prompt pacing cooldown.
                    "client_pacing_mode": "feedback",
                    "one_shot": False,
                    **feedback_companion,
                }
                # The stream orchestrator and SwarmEngine are in the same
                # BackendOS process. Production uses a real httpx client here;
                # enqueue directly at the authoritative owner instead of doing
                # a loopback HTTP POST that can stall behind the same process.
                # Lightweight unit clients retain the public HTTP path so the
                # wire contract remains covered independently.
                if type(stream_client).__module__.startswith("httpx"):
                    from swarm_engine import swarm_engine as engine

                    direct_result = await asyncio.to_thread(
                        engine.enqueue_external_task,
                        tab_id=feedback_payload["tab_id"],
                        text=feedback_payload["text"],
                        tools=feedback_payload.get("tools"),
                        native_grammar_syntax_version=feedback_payload.get("native_grammar_syntax_version"),
                        client_job_id=feedback_payload["client_job_id"],
                        grammar_feedback_root_job_id=feedback_payload[
                            "grammar_feedback_root_job_id"
                        ],
                        grammar_feedback_attempt=feedback_payload[
                            "grammar_feedback_attempt"
                        ],
                        submit_enabled=feedback_payload["submit_enabled"],
                        client_pacing_mode=feedback_payload["client_pacing_mode"],
                        parent_tab_id=feedback_payload["parent_tab_id"],
                        one_shot=feedback_payload["one_shot"],
                        gemini_file_upload_enabled=feedback_payload.get("gemini_file_upload_enabled"),
                        gemini_multi_block_tool_enabled=feedback_payload.get("gemini_multi_block_tool_enabled"),
                        deepseek_file_upload_enabled=feedback_payload.get("deepseek_file_upload_enabled"),
                        deepseek_multi_block_tool_enabled=feedback_payload.get("deepseek_multi_block_tool_enabled"),
                        qwen_file_upload_enabled=feedback_payload.get("qwen_file_upload_enabled"),
                        qwen_multi_block_tool_enabled=feedback_payload.get("qwen_multi_block_tool_enabled"),
                        companion_tools_content=feedback_payload.get("companion_tools_content"),
                        companion_grammar_content=feedback_payload.get("companion_grammar_content"),
                    )
                    if direct_result.get("status") == "error":
                        raise RuntimeError(
                            f"{direct_result.get('code', 'external_enqueue_failed')}: "
                            f"{direct_result.get('message', 'Native grammar feedback enqueue failed')}"
                        )
                else:
                    response = await stream_client.post(
                        "/swarm/external/enqueue",
                        json=feedback_payload,
                        headers={"Authorization": f"Bearer {get_app_token()}"},
                        timeout=30.0,
                    )
                    response.raise_for_status()
            except Exception:
                # Existing offers were only inspected for reuse; revoke only
                # values registered from this feedback attempt.
                draft_store.revoke(offer.token for offer in new_draft_offers)
                raise
            log_to_file(
                f"[Bridge] Queued native grammar feedback for tool {tool_name} "
                f"on Tab {current_tab_id}; continuation job {feedback_job_id}; "
                f"attempt={next_feedback_attempt}/{MAX_NATIVE_GRAMMAR_FEEDBACK_ATTEMPTS}; "
                f"drafts={len(draft_offers)}."
            )
            return feedback_job_id

        # Pre-compile regexes for native C execution speed
        native_tool_open_marker = ":::tool"
        native_tool_close_marker = ":::"
        native_checkpoint_open_marker = ":::checkpoint"
        native_example_open_marker = ":::#"
        if use_native_grammar:
            direct_tool_names = sorted(
                name for name in valid_tool_names
                if name not in {"tool", "checkpoint"}
            )
            native_tool_open_marker = native_grammar_profile.tool_open_marker
            native_tool_close_marker = native_grammar_profile.tool_close_marker
            native_checkpoint_open_marker = native_grammar_profile.checkpoint_open_marker
            native_example_open_marker = native_grammar_profile.example_open_marker
            direct_native_pattern = (
                rf"(?m:^:::(?P<native_direct>{'|'.join(re.escape(name) for name in direct_tool_names)})[ \t]*$)"
                if direct_tool_names and not native_grammar_profile.uses_unicode_frame_boundary
                else ""
            )
            escaped_native_tool_open = re.escape(native_tool_open_marker)
            decorated_native_tool_open = (
                rf"(?m:^[^\w\s\r\n]*?{escaped_native_tool_open})"
                if native_grammar_profile.uses_unicode_frame_boundary
                else ""
            )
            decorated_native_tool_branch = (
                f"|{decorated_native_tool_open}" if decorated_native_tool_open else ""
            )
            missing_native_tool_open = (
                rf"(?m:^(?P<native_missing>tool[ \t]+(?:{'|'.join(re.escape(name) for name in direct_tool_names)})[ \t]*$))"
                if native_grammar_profile.uses_unicode_frame_boundary and direct_tool_names
                else ""
            )
            main_tag_pattern = re.compile(
                rf'\\?<(think)|(?m:^{re.escape(native_example_open_marker)}){decorated_native_tool_branch}|(?m:^{escaped_native_tool_open})|(?m:^{re.escape(native_checkpoint_open_marker)})'
                r'|<tool[ \t]+requests[ \t]*>'
                + (f"|{direct_native_pattern}" if direct_native_pattern else "")
                + (f"|{missing_native_tool_open}" if missing_native_tool_open else "")
            )
            fsa_triggers = [
                "<think",
                "[think",
                "<tool requests>",
                native_example_open_marker,
                native_tool_open_marker,
                native_tool_close_marker,
                native_checkpoint_open_marker,
            ]
            if not native_grammar_profile.uses_unicode_frame_boundary:
                fsa_triggers.append(":::")
                fsa_triggers.extend(f":::{name}" for name in direct_tool_names)
        else:
            main_tag_pattern = re.compile(r'\\?<(call:|think)|\[?call:(\w+)|(?m:^:::checkpoint)')
            fsa_triggers = ["<call:", "[call:", "<think", "[think", ":::checkpoint"]

        # Optimize Dirty XML Fallback: Only match exactly the tools declared by the 3rd-party client
        if valid_tool_names:
            escaped_tools = [re.escape(name) for name in valid_tool_names]
            escaped_tools.append("think") # Always allow thinking tags
            fallback_tag_pattern = re.compile(r'\\?<(' + '|'.join(escaped_tools) + r')(?:\s*|\s+[^>]*?)>')
            for name in valid_tool_names:
                fsa_triggers.append(f"<{name}")
                fsa_triggers.append(f"\\<{name}")
                fsa_triggers.append(f"[{name}")
        else:
            fallback_tag_pattern = re.compile(r'\\?<([a-zA-Z0-9_]+)(?:\s*|\s+[^>]*?)>')
    
        standard_end_tag_pattern = re.compile(r'\\?<\/call(?:[:\w\-]+)?\\?>')
        structured_tool_calls_collected: list[Dict[str, Any]] = []

        async def sse_generator(is_streaming: bool = True):
            nonlocal job_id, target_tab_id, feedback_tab_id
            global finished_job_ids
            offset = max(0, int(getattr(ctx, "stream_resume_offset", 0) or 0))
            cumulative_buffer = ""
            sent_position = 0
            is_fallback_thinking = False
            in_think_block = False
            in_checkpoint_block = False
            pending_checkpoint_intent = ""
            checkpoint_closed = False
            processed_tool_positions = {}  # Track absolute positions -> full tag lengths of already-handled tool calls
            grace_native_tool_positions: set[int] = set()
            current_tool_index = 0
            emitted_tool_calls = False
            structured_tool_call_by_id: Dict[str, Dict[str, Any]] = {}
            structured_tool_signatures: set[tuple[str, str]] = set()
            pending_stream_switch = None
            pending_stream_switch_tab_id = None
            pending_stream_switch_preserve_tool_state = False
            pending_client_delegation = False
            hub_registered_for_delegation = False
            last_end_scan_pos = 0

    
            last_provider_progress_time = time.monotonic()
            missing_stream_since = None
            missing_stream_warning_logged = False
            last_status_check_time = 0.0
            last_known_job_status = None
            stream_has_progress = False
            retry_lease: RetryLease | None = None

            async def client_is_disconnected() -> bool:
                request = getattr(ctx, "request", None)
                checker = getattr(request, "is_disconnected", None)
                if not callable(checker):
                    return False
                try:
                    result = checker()
                    if asyncio.iscoroutine(result):
                        result = await result
                    return bool(result)
                except Exception as disconnect_check_error:
                    # A failed disconnect probe must not turn a healthy stream
                    # into a false terminal error. The normal stream deadlines
                    # remain the fallback cleanup mechanism.
                    log_to_file(
                        f"[Bridge] Client disconnect probe failed for {job_id}: "
                        f"{disconnect_check_error}"
                    )
                    return False

            async def terminate_disconnected_stream():
                log_to_file(f"[Bridge] Client disconnected; cleaning up Job {job_id}")
                await cleanup_timed_out_stream_task(
                    stream_client,
                    job_id,
                    target_tab_id,
                )
                finished_job_ids.add(job_id)

            async def terminate_stalled_stream(reason: str):
                """Cleanup the exact stream task and terminate the client SSE."""

                log_to_file(f"[Bridge] Job {job_id}: {reason}")
                # Fence the authoritative task stream before cleanup. A late
                # provider snapshot must not be accepted after this client has
                # received a terminal timeout response.
                _append_timeout_fence(job_id, reason)
                await cleanup_timed_out_stream_task(
                    stream_client,
                    job_id,
                    target_tab_id,
                    quarantine_tab=True,
                )
                finished_job_ids.add(job_id)
                chunk = {
                    "id": request_id,
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [{
                        "index": 0,
                        "delta": {
                            "content": f"\n\n[System: {reason}]",
                        },
                        "finish_reason": "stop",
                    }],
                }
                return [
                    f"data: {json.dumps(chunk)}\n\n",
                    f"data: {json.dumps(_openai_stream_error(reason, code='provider_stream_stalled'))}\n\n",
                    "data: [DONE]\n\n",
                ]

            async def terminate_continuation_failure(
                reason: str,
                *,
                provider_accepted: Optional[bool] = None,
                submit_reason: Optional[str] = None,
            ):
                """End an explicitly failed provider-host terminal without parsing thinking."""

                log_to_file(
                    f"[Bridge] Job {job_id}: provider task failed; reason={reason}"
                    + (f"; submit_reason={submit_reason}" if submit_reason else "")
                )
                if provider_accepted is False:
                    # PromptBuilder updates its prompt-contract caches while the
                    # request is being built. A provider prepare/submit failure
                    # can therefore leave an unsent prompt marked as delivered.
                    # Roll back only that optimistic prompt/session cache for
                    # the physical enqueue tab; keep routing/ownership intact so
                    # the same Electron worker can be reused on the next turn.
                    reset_tab_prompt_contract_state(feedback_tab_id)
                    log_to_file(
                        f"[Bridge] Rolled back prompt contract cache for tab "
                        f"{feedback_tab_id} after pre-acceptance provider failure."
                    )
                # The provider/UI is unavailable, not necessarily the worker
                # tab itself. Release the exact chat task, but do not quarantine
                # a reusable worker merely for a reported provider error.
                await cleanup_timed_out_stream_task(
                    stream_client,
                    job_id,
                    target_tab_id,
                    quarantine_tab=False,
                )
                finished_job_ids.add(job_id)
                message = _provider_failure_message(reason)
                chunk = {
                    "id": request_id,
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [{
                        "index": 0,
                        "delta": {"content": f"\n\n[System: {message}]"},
                        "finish_reason": "stop",
                    }],
                }
                return [
                    f"data: {json.dumps(chunk)}\n\n",
                    f"data: {json.dumps(_openai_stream_error(message, code=reason))}\n\n",
                    "data: [DONE]\n\n",
                ]
    
            async with httpx.AsyncClient(base_url=base_url) as stream_client:
                # DUMMY CHUNK TO PREVENT CLIENT TTFB TIMEOUT
                yield ": connected\n\n"
                last_keepalive_time = time.monotonic()
                next_stream_poll_delay = 0.0
        
                while True:
                    if next_stream_poll_delay > 0:
                        await asyncio.sleep(next_stream_poll_delay)

                    if await client_is_disconnected():
                        await terminate_disconnected_stream()
                        return

                    keepalive_interval = max(0.0, float(STREAM_KEEPALIVE_INTERVAL_SECONDS))
                    now_for_keepalive = time.monotonic()
                    if (
                        keepalive_interval > 0.0
                        and now_for_keepalive - last_keepalive_time >= keepalive_interval
                    ):
                        last_keepalive_time = now_for_keepalive
                        yield f": keepalive {int(time.time())}\n\n"
            
                    try:
                        stream_res = await stream_client.get(
                            f"/swarm/streams/{job_id}?offset={offset}",
                            headers={"Authorization": f"Bearer {get_app_token()}"},
                            timeout=STREAM_HTTP_TIMEOUT_SECONDS,
                        )
                        stream_res.raise_for_status()
                        data = stream_res.json()
                        events = data.get("events", [])
                        next_offset = data.get("next_offset", offset)
                        stream_summary = data.get("summary")
                        now = time.monotonic()

                        if events or next_offset != offset:
                            stream_has_progress = True
                            missing_stream_since = None
                            missing_stream_warning_logged = False
                            # Stay hot while the provider is actively writing;
                            # the next request should not add another fixed
                            # 50ms gap after a just-arrived event.
                            next_stream_poll_delay = STREAM_ACTIVE_POLL_INTERVAL_SECONDS
                        elif stream_summary == "Stream not found":
                            if missing_stream_since is None:
                                missing_stream_since = now
                            next_stream_poll_delay = STREAM_IDLE_POLL_INTERVAL_SECONDS
                        else:
                            missing_stream_since = None
                            missing_stream_warning_logged = False
                            next_stream_poll_delay = STREAM_IDLE_POLL_INTERVAL_SECONDS
                
                        deferred_batch_call_ids: list[str] = []
                        direct_batch_modes: set[str] = set()
                        deferred_broker = None
                        if events:
                            for candidate_event in events:
                                if candidate_event.get("kind") != "tool_call":
                                    continue
                                try:
                                    candidate_call = _structured_tool_call_from_event(
                                        candidate_event,
                                        valid_tool_names,
                                    )
                                except ValueError:
                                    continue
                                candidate_call_id = candidate_call["id"]
                                try:
                                    from bridge_core.behavior import get_delegation_broker

                                    deferred_broker = deferred_broker or get_delegation_broker()
                                    direct_record = deferred_broker.get_direct_tool_call(candidate_call_id)
                                except Exception as direct_lookup_error:
                                    log_to_file(
                                        f"[Bridge] Failed to inspect direct tool-call lifecycle "
                                        f"{candidate_call_id} for {job_id}: {direct_lookup_error}"
                                    )
                                    direct_record = None
                                if direct_record is None:
                                    continue
                                direct_batch_modes.add(direct_record.result_delivery_mode)
                                if direct_record.result_delivery_mode == "mcp_deferred_result":
                                    deferred_batch_call_ids.append(candidate_call_id)

                            if deferred_batch_call_ids:
                                if direct_batch_modes != {"mcp_deferred_result"}:
                                    reason = (
                                        "Structured tool-call batch mixes browser and deferred MCP "
                                        "result lifecycles"
                                    )
                                    for call_id in deferred_batch_call_ids:
                                        try:
                                            deferred_broker.cancel_direct_tool_call(
                                                call_id,
                                                reason=reason,
                                            )
                                        except Exception as cancel_error:
                                            log_to_file(
                                                f"[Bridge] Failed to cancel mixed-mode deferred call "
                                                f"{call_id}: {cancel_error}"
                                            )
                                    error_payload = _openai_stream_error(
                                        reason,
                                        code="mcp_deferred_mixed_mode",
                                    )
                                    yield f"data: {json.dumps(error_payload)}\n\n"
                                    yield "data: [DONE]\n\n"
                                    return
                                try:
                                    deferred_broker.set_direct_tool_resume_offset_batch(
                                        deferred_batch_call_ids,
                                        int(next_offset),
                                    )
                                except Exception as cursor_error:
                                    reason = (
                                        "Failed to persist deferred MCP provider-stream cursor: "
                                        f"{cursor_error}"
                                    )
                                    log_to_file(f"[Bridge] Job {job_id}: {reason}")
                                    for call_id in deferred_batch_call_ids:
                                        try:
                                            deferred_broker.cancel_direct_tool_call(
                                                call_id,
                                                reason=reason,
                                            )
                                        except Exception as cancel_error:
                                            log_to_file(
                                                f"[Bridge] Failed to cancel deferred call {call_id} "
                                                f"after cursor failure: {cancel_error}"
                                            )
                                    error_payload = _openai_stream_error(
                                        reason,
                                        code="mcp_deferred_cursor_failed",
                                    )
                                    yield f"data: {json.dumps(error_payload)}\n\n"
                                    yield "data: [DONE]\n\n"
                                    return

                            for event in events:
                                kind = event.get("kind")

                                # A deferred MCP action owns the provider turn past this
                                # client-visible tool boundary.  A terminal marker that
                                # happens to share the same durable poll batch must not
                                # ACK/cleanup the provider job before role=tool resolves
                                # the still-pending MCP action.
                                if deferred_batch_call_ids and kind == "done":
                                    continue

                                if kind in ("snapshot", "delta", "tool_call", "done"):
                                    last_provider_progress_time = now

                                if kind == "tool_call":
                                    retry_lease = None
                                    try:
                                        structured_call = _structured_tool_call_from_event(
                                            event,
                                            valid_tool_names,
                                        )
                                    except ValueError as structured_error:
                                        log_to_file(
                                            f"[Bridge] Rejected structured tool_call for {job_id}: "
                                            f"{structured_error}; {_stream_provenance(job_id)}"
                                        )
                                        continue

                                    structured_tool_name = str(
                                        structured_call.get("function", {}).get("name") or ""
                                    ).strip()
                                    if scanner_logical_tool_from_provider_name(structured_tool_name):
                                        structured_tool_signatures.add(
                                            _tool_call_signature(
                                                structured_tool_name,
                                                structured_call["function"].get("arguments", "{}"),
                                            )
                                        )
                                        pending_stream_switch = await enqueue_scanner_tool_result(
                                            stream_client,
                                            structured_tool_name,
                                            structured_call["function"].get("arguments", "{}"),
                                        )
                                        pending_stream_switch_tab_id = None
                                        pending_client_delegation = False
                                        continue

                                    call_id = structured_call["id"]
                                    prior_call = structured_tool_call_by_id.get(call_id)
                                    if prior_call is not None:
                                        if prior_call != structured_call:
                                            log_to_file(
                                                f"[Bridge] Conflicting duplicate structured tool_call id "
                                                f"{call_id} ignored; {_stream_provenance(job_id)}"
                                            )
                                        continue

                                    indexed_call = {
                                        "index": current_tool_index,
                                        **structured_call,
                                    }
                                    structured_tool_call_by_id[call_id] = structured_call
                                    structured_tool_signatures.add(
                                        _tool_call_signature(
                                            structured_call["function"]["name"],
                                            structured_call["function"]["arguments"],
                                        )
                                    )
                                    structured_tool_calls_collected.append(indexed_call)
                                    current_tool_index += 1
                                    emitted_tool_calls = True
                                    chunk = {
                                        "id": request_id,
                                        "object": "chat.completion.chunk",
                                        "created": int(time.time()),
                                        "model": model,
                                        "choices": [{
                                            "index": 0,
                                            "delta": {"tool_calls": [indexed_call]},
                                            "finish_reason": None,
                                        }],
                                    }
                                    yield f"data: {json.dumps(chunk)}\n\n"
                                    continue

                                if kind == "retrying":
                                    retry_lease, lease_state = start_or_refresh_retry_lease(
                                        retry_lease,
                                        now=now,
                                        requested_window_ms=event.get("retry_window_ms"),
                                        requested_mode=event.get("retry_mode"),
                                        attempt=event.get("attempt"),
                                    )
                                    log_to_file(
                                        f"[Bridge] Job {job_id}: provider retry marker "
                                        f"attempt={event.get('attempt', 'unknown')} "
                                        f"window_ms={event.get('retry_window_ms', 'default')} "
                                        f"mode={retry_lease.mode} lease={lease_state}"
                                    )
                                    # Retry markers are lease/control events. They
                                    # must never become assistant content or a
                                    # terminal event. A later snapshot/done clears
                                    # this pre-stream retry window.
                                    continue

                                if kind == "continuation_failed":
                                    failure_reason = _safe_continuation_failure_reason(
                                        event.get("continuation_reason")
                                    )
                                    for terminal_chunk in await terminate_continuation_failure(
                                        failure_reason,
                                        provider_accepted=event.get("provider_accepted"),
                                        submit_reason=event.get("submit_reason"),
                                    ):
                                        yield terminal_chunk
                                    return

                                if kind in ("snapshot", "done"):
                                    retry_lease = None
                                    new_full_text = event.get("text") or ""
                                    delta = event.get("delta") or ""
                                    is_fallback_event = bool(event.get("is_fallback"))

                                    if is_fallback_event:
                                        is_fallback_thinking = True
                                
                                    if new_full_text:
                                        new_full_text = apply_prompt_shield(new_full_text, shield_system_prompt)
                                    if delta:
                                        delta = apply_prompt_shield(delta, shield_system_prompt)
                                
                                    if new_full_text:
                                        if not pending_stream_switch:
                                            fallback_replacement = (
                                                is_fallback_event
                                                and (
                                                    in_think_block
                                                    or not new_full_text.startswith(cumulative_buffer)
                                                )
                                            )
                                            if len(cumulative_buffer) > 50 and not new_full_text.startswith(cumulative_buffer):
                                                norm_cum = re.sub(r"[\r\n\s]+", "", cumulative_buffer)
                                                norm_new = re.sub(r"[\r\n\s]+", "", new_full_text)
                                                if not norm_new.startswith(norm_cum):
                                                    log_to_file(f"[Bridge] Stream divergence detected! Resetting sent_position from {sent_position} to 0.")
                                                    sent_position = 0
                                            if fallback_replacement:
                                                # A think-only provider completion is
                                                # intentionally re-emitted as one raw
                                                # executable candidate. Partial events
                                                # may have opened <think> state, but the
                                                # fallback candidate is the authoritative
                                                # replacement and must be parsed from a
                                                # clean frame boundary.
                                                log_to_file(
                                                    f"[Bridge] Resetting stale think state for fallback candidate; "
                                                    f"{_stream_provenance(job_id)}"
                                                )
                                                sent_position = 0
                                                in_think_block = False
                                                in_checkpoint_block = False
                                                pending_checkpoint_intent = ""
                                                checkpoint_closed = False
                                                processed_tool_positions = {}
                                                last_end_scan_pos = 0
                                            cumulative_buffer = new_full_text
                                    elif delta:
                                        if not pending_stream_switch:
                                            cumulative_buffer += delta
                                
                                elif kind == "delta" and event.get("delta"):
                                    retry_lease = None
                                    if not pending_stream_switch:
                                        cumulative_buffer += event.get("delta")
                            
                            # Analyze a complete DeepSeek DSML envelope before
                            # Phase 2 can flush it as assistant text.  This is
                            # deliberately limited to a terminal snapshot with
                            # no native call already emitted; orphan closers
                            # and mixed native responses stay on the existing
                            # parser/text path.
                            if (
                                any(e.get("kind") == "done" for e in events)
                                and deepseek_foreign_recovery_enabled
                                and not pending_stream_switch
                                and not emitted_tool_calls
                            ):
                                try:
                                    foreign_finding = analyze_deepseek_foreign_tools(
                                        cumulative_buffer,
                                        validation_tools,
                                    )
                                    if foreign_finding is not None and foreign_finding.feedbackable:
                                        feedback_tool_name = (
                                            foreign_finding.tool_name or "unknown_tool"
                                        )
                                        foreign_bridge_settings = get_bridge_settings()
                                        if (
                                            feedback_tool_name in internal_tool_names
                                            and not is_internal_tool_enabled(
                                                feedback_tool_name,
                                                foreign_bridge_settings,
                                            )
                                        ):
                                            pending_stream_switch = await reject_disabled_internal_tool(
                                                stream_client,
                                                feedback_tool_name,
                                            )
                                        else:
                                            pending_stream_switch = await enqueue_native_grammar_feedback(
                                                stream_client,
                                                feedback_tab_id,
                                                feedback_tool_name,
                                                foreign_finding.diagnostic,
                                                draft_sources=list(foreign_finding.draft_sources),
                                                parent_tab_id=target_tab_id,
                                                error_stage="Provider",
                                                provider_diagnostic=foreign_finding.diagnostic,
                                            )
                                        pending_stream_switch_preserve_tool_state = False
                                        cumulative_buffer = ""
                                        sent_position = 0
                                        log_to_file(
                                            f"[Bridge] Queued DeepSeek foreign-tool recovery for "
                                            f"{foreign_finding.tool_name}; {_stream_provenance(job_id)}"
                                        )
                                    elif strip_deepseek_safety_metadata is not None:
                                        sanitized_buffer = strip_deepseek_safety_metadata(
                                            cumulative_buffer
                                        )
                                        if sanitized_buffer != cumulative_buffer:
                                            cumulative_buffer = sanitized_buffer
                                            sent_position = 0
                                            last_end_scan_pos = 0
                                            log_to_file(
                                                f"[Bridge] Removed non-executable DeepSeek safety metadata "
                                                f"before native parsing; {_stream_provenance(job_id)}"
                                            )
                                except NativeGrammarFeedbackLimitExceeded:
                                    # A foreign/legacy DeepSeek tool-shaped response must
                                    # remain fail-closed when its correction chain is spent.
                                    cumulative_buffer = ""
                                    sent_position = 0
                                    last_end_scan_pos = 0
                                except Exception as dsml_error:
                                    log_to_file(
                                        f"[Bridge] DeepSeek DSML recovery skipped: {dsml_error}; "
                                        f"{_stream_provenance(job_id)}"
                                    )

                            if (
                                any(e.get("kind") == "done" for e in events)
                                and use_native_grammar
                                and not pending_stream_switch
                            ):
                                masked_terminal_buffer = _mask_closed_think_blocks(
                                    cumulative_buffer
                                )
                                strict_native_candidate = find_native_compat_tool_block(
                                    masked_terminal_buffer,
                                    0,
                                    valid_tool_names,
                                    profile=native_grammar_profile,
                                )
                                boundary_near_miss = find_native_near_miss_tool(
                                    masked_terminal_buffer,
                                    valid_tool_names,
                                    profile=native_grammar_profile,
                                )
                                missing_opener_grace_block = (
                                    find_native_missing_opener_near_miss_block(
                                        masked_terminal_buffer,
                                        valid_tool_names,
                                        profile=native_grammar_profile,
                                    )
                                    if boundary_near_miss is None
                                    else None
                                )
                                boundary_grace_block = (
                                    find_native_standalone_boundary_near_miss_block(
                                        masked_terminal_buffer,
                                        valid_tool_names,
                                        profile=native_grammar_profile,
                                    )
                                    if boundary_near_miss is not None
                                    else None
                                )
                                near_miss = boundary_near_miss
                                legacy_near_miss = None
                                if (
                                    boundary_near_miss is not None
                                    and boundary_grace_block is not None
                                    and strict_native_candidate is not None
                                ):
                                    near_miss = None
                                    log_to_file(
                                        f"[Bridge] Strict native block at {strict_native_candidate.start} "
                                        f"takes priority over attached-opener near-miss at "
                                        f"{boundary_grace_block.start}; {_stream_provenance(job_id)}"
                                    )
                                elif (
                                    boundary_near_miss is not None
                                    and boundary_grace_block is not None
                                    and strict_native_candidate is None
                                ):
                                    # Recovery is intentionally local to the orchestrator. Insert a
                                    # synthetic line boundary so the existing strict parser, payload
                                    # parser, schema validator, and draft resolver remain authoritative.
                                    cumulative_buffer = (
                                        cumulative_buffer[:boundary_grace_block.start]
                                        + "\n"
                                        + cumulative_buffer[boundary_grace_block.start:]
                                    )
                                    grace_start = boundary_grace_block.start + 1
                                    grace_native_tool_positions.add(grace_start)
                                    if sent_position > boundary_grace_block.start:
                                        sent_position = boundary_grace_block.start
                                    last_end_scan_pos = 0
                                    near_miss = None
                                    log_to_file(
                                        f"[Bridge] Grace-reframed attached native opener for "
                                        f"{boundary_grace_block.tool_name} at {grace_start}; "
                                        f"normal parser/schema validation still required; "
                                        f"{_stream_provenance(job_id)}"
                                    )
                                elif (
                                    missing_opener_grace_block is not None
                                ):
                                    # Gemini occasionally emits a complete,
                                    # line-bounded ``tool <name>`` block but
                                    # drops only the Unicode opener. Reframe
                                    # this narrow candidate and let the normal
                                    # parser/schema path remain authoritative.
                                    marker_prefix = (
                                        native_tool_open_marker[:-len("tool")]
                                        if native_tool_open_marker.endswith("tool")
                                        else ""
                                    )
                                    if marker_prefix:
                                        first_reframed_start = None
                                        reframed_tools = []
                                        while missing_opener_grace_block is not None:
                                            block_start = missing_opener_grace_block.start
                                            cumulative_buffer = (
                                                cumulative_buffer[:block_start]
                                                + marker_prefix
                                                + cumulative_buffer[block_start:]
                                            )
                                            grace_start = block_start + len(marker_prefix)
                                            grace_native_tool_positions.add(grace_start)
                                            reframed_tools.append(missing_opener_grace_block.tool_name)
                                            if (
                                                first_reframed_start is None
                                                or block_start < first_reframed_start
                                            ):
                                                first_reframed_start = block_start
                                            missing_opener_grace_block = (
                                                find_native_missing_opener_near_miss_block(
                                                    _mask_closed_think_blocks(cumulative_buffer),
                                                    valid_tool_names,
                                                    profile=native_grammar_profile,
                                                )
                                            )
                                        if (
                                            first_reframed_start is not None
                                            and sent_position > first_reframed_start
                                        ):
                                            sent_position = first_reframed_start
                                        last_end_scan_pos = 0
                                        near_miss = None
                                        log_to_file(
                                            f"[Bridge] Grace-reframed missing native opener for "
                                            f"{','.join(reframed_tools)}; "
                                            "normal parser/schema validation still required; "
                                            f"{_stream_provenance(job_id)}"
                                        )
                                if near_miss is None:
                                    if (
                                        boundary_near_miss is None
                                        and strict_native_candidate is None
                                    ):
                                        near_miss = find_native_missing_opener_near_miss(
                                            _mask_closed_think_blocks(cumulative_buffer),
                                            valid_tool_names,
                                            profile=native_grammar_profile,
                                        )
                                if near_miss is None:
                                    if (
                                        boundary_near_miss is None
                                        and strict_native_candidate is None
                                    ):
                                        legacy_near_miss = find_legacy_tool_request_near_miss(
                                            _mask_closed_think_blocks(cumulative_buffer),
                                            valid_tool_names,
                                        )
                                        near_miss = legacy_near_miss
                                if near_miss is None and valid_tool_names:
                                    if (
                                        boundary_near_miss is None
                                        and strict_native_candidate is None
                                    ):
                                        dirty_xml_match = fallback_tag_pattern.search(cumulative_buffer[sent_position:])
                                        if dirty_xml_match and dirty_xml_match.group(1) != "think":
                                            d_tool_name = dirty_xml_match.group(1)
                                            if d_tool_name in valid_tool_names:
                                                near_miss = (
                                                    d_tool_name,
                                                    f"pseudo-XML tool tag <{d_tool_name}> was not closed; "
                                                    f"use the active native grammar instead.",
                                                )
                                if near_miss is not None:
                                    near_tool_name, near_reason = near_miss
                                    try:
                                        pending_stream_switch = await enqueue_native_grammar_feedback(
                                            stream_client,
                                            feedback_tab_id,
                                            near_tool_name,
                                            f"Native tool boundary error: {near_reason}; no call was executed.",
                                            parent_tab_id=target_tab_id,
                                            error_stage="Parser",
                                        )
                                        pending_stream_switch_preserve_tool_state = bool(
                                            emitted_tool_calls
                                        )
                                        cumulative_buffer = ""
                                        sent_position = 0
                                        log_to_file(
                                            f"[Bridge] Queued near-miss native feedback for "
                                            f"{near_tool_name}; {_stream_provenance(job_id)}"
                                        )
                                    except NativeGrammarFeedbackLimitExceeded:
                                        # Do not release the rejected executable-looking
                                        # near miss as ordinary assistant text at the cap.
                                        cumulative_buffer = ""
                                        sent_position = 0
                                        last_end_scan_pos = 0
                                    except Exception as near_miss_error:
                                        if legacy_near_miss is not None:
                                            # A recognized executable-looking legacy wrapper must
                                            # fail closed.  If correction enqueue itself fails, do
                                            # not expose the rejected request as ordinary assistant
                                            # content where a client might mistake it for a tool call.
                                            cumulative_buffer = ""
                                            sent_position = 0
                                        log_to_file(
                                            f"[Bridge] Near-miss native feedback skipped: {near_miss_error}; "
                                            f"{_stream_provenance(job_id)}"
                                        )

                            # Phase 2: Stateful Delta Parsing
                            while sent_position < len(cumulative_buffer):
                                remaining = cumulative_buffer[sent_position:]
                        
                                if in_checkpoint_block:
                                    (
                                        pending_checkpoint_intent,
                                        checkpoint_closed,
                                        consumed_new,
                                    ) = _consume_checkpoint_fragment(
                                        pending_checkpoint_intent,
                                        remaining,
                                        native_grammar_profile,
                                    )
                                    if checkpoint_closed:
                                        sent_position += consumed_new
                                        in_checkpoint_block = False
                                        continue
                                    else:
                                        sent_position += consumed_new
                                        continue
                        
                                if in_think_block:
                                    end_think_idx = remaining.find("</think>")
                                    if end_think_idx != -1:
                                        text_to_flush = remaining[:end_think_idx]
                                        if text_to_flush:
                                            chunk = {
                                                "id": request_id, "object": "chat.completion.chunk", 
                                                "created": int(time.time()), "model": model,
                                                "choices": [{"index": 0, "delta": {"reasoning_content": text_to_flush}, "finish_reason": None}]
                                            }
                                            yield f"data: {json.dumps(chunk)}\n\n"
                                        sent_position += end_think_idx + len("</think>")
                                        in_think_block = False
                                        continue
                                    else:
                                        flush_len = len(remaining)
                                        last_bracket = remaining.rfind('<')
                                        last_escaped_bracket = remaining.rfind('\\<')
                                        safe_point = max(last_bracket, last_escaped_bracket)
                                
                                        if safe_point == -1:
                                            safe_point = flush_len
                                    
                                        if safe_point > 0:
                                            text_to_flush = remaining[:safe_point]
                                            if text_to_flush:
                                                chunk = {
                                                    "id": request_id, "object": "chat.completion.chunk", 
                                                    "created": int(time.time()), "model": model,
                                                    "choices": [{"index": 0, "delta": {"reasoning_content": text_to_flush}, "finish_reason": None}]
                                                }
                                                yield f"data: {json.dumps(chunk)}\n\n"
                                            sent_position += safe_point
                                        break
                        
                                # Optimize: Fast scan for trigger characters before running expensive regex on large buffers
                                tag_match = None
                                is_dirty_xml = False
                        
                                if (
                                    '<' in remaining
                                    or '[' in remaining
                                    or '\\<' in remaining
                                    or ':::' in remaining
                                    or native_tool_open_marker in remaining
                                    or native_tool_close_marker in remaining
                                ):
                                    # Regex search for start of a tool call or think block
                                    tag_match = main_tag_pattern.search(remaining)
                            
                                    if not tag_match:
                                        tag_match = fallback_tag_pattern.search(remaining)
                                        if tag_match and tag_match.group(1) != 'think':
                                            matched_tag = tag_match.group(1)
                                            if is_fallback_thinking or matched_tag in valid_tool_names or matched_tag == native_tool_open_marker:
                                                is_dirty_xml = True
                                            else:
                                                tag_match = None
                                    else:
                                        if (
                                            native_tool_open_marker in tag_match.group(0)
                                            or tag_match.groupdict().get("native_direct")
                                        ):
                                            is_dirty_xml = True
                                
                                tag_start_idx = tag_match.start() if tag_match else -1
                        
                                # Skip already-processed tool positions after stream divergence reset
                                absolute_tag_pos = sent_position + tag_start_idx if tag_start_idx != -1 else -1
                                if tag_start_idx != -1 and absolute_tag_pos in processed_tool_positions:
                                    # This tag was already handled before the divergence reset. Skip its FULL length.
                                    full_tag_len = processed_tool_positions[absolute_tag_pos]
                                    sent_position += tag_start_idx + full_tag_len
                                    continue

                                if tag_start_idx == -1:
                                    # No tag waiting
                            
                                    # Finite State Automaton (FSA) Look-ahead Logic
                                    # Find the EARLIEST index where the suffix matches the prefix of any trigger tag.
                                    safe_point = -1
                                    triggers = fsa_triggers
                                    max_trigger_len = max((len(t) for t in triggers), default=0)
                                    start_idx = max(0, len(remaining) - max_trigger_len)
                            
                                    for i in range(start_idx, len(remaining)):
                                        suffix = remaining[i:]
                                        for trigger in triggers:
                                            if trigger.startswith(suffix):
                                                safe_point = i
                                                break
                                        if safe_point != -1:
                                            break
                            
                                    flush_len = safe_point if safe_point != -1 else len(remaining)
                                
                                    if flush_len > 0:
                                        text_to_flush = remaining[:flush_len]
                                        if text_to_flush:
                                            chunk = {
                                                "id": request_id, "object": "chat.completion.chunk", 
                                                "created": int(time.time()), "model": model,
                                                "choices": [{"index": 0, "delta": {"content": text_to_flush}, "finish_reason": None}]
                                            }
                                            yield f"data: {json.dumps(chunk)}\n\n"
                                        sent_position += flush_len
                                    break
                                elif tag_start_idx > 0:
                                    # Flush text before tag
                                    text_before = remaining[:tag_start_idx]
                                    # Interstitial prose does not consume the ordered
                                    # set_as_hub -> next executable tool pair. The
                                    # latch is consumed only when a real tool block
                                    # is parsed below.
                                    if text_before:
                                        chunk = {
                                            "id": request_id, "object": "chat.completion.chunk", 
                                            "created": int(time.time()), "model": model,
                                            "choices": [{"index": 0, "delta": {"content": text_before}, "finish_reason": None}]
                                        }
                                        yield f"data: {json.dumps(chunk)}\n\n"
                                    sent_position += tag_start_idx
                                else:
                                    # At the start of a tag
                                    found_tag = tag_match.group(0)

                                    if (
                                        use_native_grammar
                                        and found_tag.lower().startswith("<tool")
                                        and "requests" in found_tag.lower()
                                    ):
                                        # Do not stream legacy executable syntax while the provider
                                        # is still producing it.  A complete valid legacy request is
                                        # converted into same-tab grammar feedback by the terminal
                                        # detector above.  Inert/malformed examples are released as
                                        # ordinary text only after the provider turn is terminal.
                                        if not any(e.get("kind") == "done" for e in events):
                                            break
                                        chunk = {
                                            "id": request_id,
                                            "object": "chat.completion.chunk",
                                            "created": int(time.time()),
                                            "model": model,
                                            "choices": [{
                                                "index": 0,
                                                "delta": {"content": remaining[:1]},
                                                "finish_reason": None,
                                            }],
                                        }
                                        yield f"data: {json.dumps(chunk)}\n\n"
                                        sent_position += 1
                                        continue

                                    if found_tag == native_example_open_marker:
                                        example_block = find_native_example_block(
                                            remaining,
                                            tag_start_idx,
                                            native_grammar_profile,
                                        )
                                        if example_block is None:
                                            last_end_scan_pos = len(cumulative_buffer)
                                            break  # Wait for the complete raw example/comment.

                                        example_start, example_end = example_block
                                        raw_example = remaining[example_start:example_end]
                                        chunk = {
                                            "id": request_id, "object": "chat.completion.chunk",
                                            "created": int(time.time()), "model": model,
                                            "choices": [{
                                                "index": 0,
                                                "delta": {"content": raw_example},
                                                "finish_reason": None,
                                            }],
                                        }
                                        yield f"data: {json.dumps(chunk)}\n\n"
                                        sent_position += example_end
                                        continue

                                    if tag_match.group(1) == 'think':
                                        in_think_block = True
                                        sent_position += len(found_tag)
                                        continue
                                
                                    if native_checkpoint_open_marker in found_tag:
                                        checkpoint_absolute_start = sent_position + tag_start_idx
                                        if not _is_native_line_start(
                                            cumulative_buffer, checkpoint_absolute_start
                                        ):
                                            chunk = {
                                                "id": request_id,
                                                "object": "chat.completion.chunk",
                                                "created": int(time.time()),
                                                "model": model,
                                                "choices": [{
                                                    "index": 0,
                                                    "delta": {"content": found_tag},
                                                    "finish_reason": None,
                                                }],
                                            }
                                            yield f"data: {json.dumps(chunk)}\n\n"
                                            sent_position += len(found_tag)
                                            continue
                                        in_checkpoint_block = True
                                        checkpoint_closed = False
                                        pending_checkpoint_intent = ""
                                        sent_position += len(found_tag)
                                        continue
                                
                                    is_tool_call = ('call:' in found_tag) or is_dirty_xml

                                    native_missing_name = tag_match.groupdict().get("native_missing")
                                    if native_missing_name:
                                        # Hold a line-bounded missing-opener
                                        # candidate until the terminal fence.
                                        # The terminal recovery phase may safely
                                        # reframe it, while ordinary streaming
                                        # text must never leak the candidate as
                                        # delta.content first.
                                        last_end_scan_pos = len(cumulative_buffer)
                                        break

                                    if is_tool_call:
                                        native_block = None
                                        # Native blocks are snapshot-framed, not delta-framed.  A previous
                                        # snapshot may have stopped inside the current block, so searching
                                        # from a sliding look-back window can cut off its `:::tool` opener.
                                        # That makes a later complete block invisible to the parser and the
                                        # EOF flush then returns the whole block as raw content.  Native
                                        # parsing must therefore start at the current opener and never scan
                                        # forward into a later block.
                                        if is_dirty_xml and native_tool_open_marker in tag_match.group(0):
                                            search_start = 0
                                            tail_slice = remaining
                                        else:
                                            search_start = max(0, last_end_scan_pos - sent_position - 50)
                                            tail_slice = remaining[search_start:]
                                
                                        native_end_offset = None
                                        native_direct_name = tag_match.groupdict().get("native_direct")
                                        if is_dirty_xml:
                                            if native_tool_open_marker in tag_match.group(0) or native_direct_name:
                                                native_start = max(0, tag_start_idx - search_start)
                                                native_block = find_native_compat_tool_block(
                                                    tail_slice,
                                                    native_start,
                                                    valid_tool_names,
                                                    profile=native_grammar_profile,
                                                )
                                                if native_block is not None:
                                                    native_end_offset = native_block.end
                                                end_match = None
                                            else:
                                                plain_tag = tag_match.group(1)
                                                end_match = re.search(r'\\?<\/' + re.escape(plain_tag) + r'\s*\\?>', tail_slice)
                                        else:
                                            end_match = standard_end_tag_pattern.search(tail_slice)
                                    
                                        if native_end_offset is None and not end_match:
                                            last_end_scan_pos = len(cumulative_buffer)
                                            break # Wait for more

                                        end_offset = native_end_offset if native_end_offset is not None else end_match.end()
                                        tag_end_idx = search_start + end_offset
                                        raw_tag = remaining[:tag_end_idx]
                                
                                        if is_dirty_xml:
                                            if native_tool_open_marker in tag_match.group(0) or native_direct_name:
                                                native_block = find_native_compat_tool_block(
                                                    raw_tag,
                                                    tag_start_idx,
                                                    valid_tool_names,
                                                    profile=native_grammar_profile,
                                                )
                                                if native_block:
                                                    tool_name = native_block.tool_name
                                                    try:
                                                        tool_args = _parse_tool_block_payload(
                                                            native_block.body.strip(),
                                                            syntax_version=native_grammar_syntax_version,
                                                            allow_batch=use_native_grammar_batch,
                                                        )
                                                    except NativeGrammarError as grammar_error:
                                                        error_text = (
                                                            f"[System Error] {grammar_error}. "
                                                            "The tool was not executed; correct the native block and retry."
                                                        )
                                                        log_to_file(
                                                            f"[Bridge] Rejected native tool block: {grammar_error}; "
                                                            f"{_stream_provenance(job_id)}"
                                                        )
                                                        try:
                                                            if pending_stream_switch is None:
                                                                pending_stream_switch = await enqueue_native_grammar_feedback(
                                                                    stream_client,
                                                                    feedback_tab_id,
                                                                    tool_name,
                                                                    grammar_error,
                                                                    draft_sources=extract_closed_cdata_drafts(
                                                                        native_block.body,
                                                                        syntax_version=native_grammar_syntax_version,
                                                                        include_unframed_unicode=native_cdata_is_unicode,
                                                                        declared_fields=native_tool_fields.get(tool_name, set()),
                                                                    ),
                                                                    parent_tab_id=target_tab_id,
                                                                    grammar_block_body=native_block.body,
                                                                    declared_fields=native_tool_fields.get(tool_name, set()),
                                                                )
                                                                # Keep any valid client tool calls already emitted in this
                                                                # response. The corrected block continues their tool-call
                                                                # index instead of restarting at zero.
                                                                pending_stream_switch_preserve_tool_state = True
                                                                log_to_file(
                                                                    f"[Bridge] Suppressed native grammar error from client response; "
                                                                    f"waiting for corrected continuation {pending_stream_switch}."
                                                                )
                                                            else:
                                                                log_to_file(
                                                                    "[Bridge] Native grammar error occurred while another internal "
                                                                    f"continuation was pending ({pending_stream_switch}); using client-visible fallback."
                                                                )
                                                                chunk = {
                                                                    "id": "chatcmpl-grammar-error",
                                                                    "object": "chat.completion.chunk",
                                                                    "choices": [{
                                                                        "index": 0,
                                                                        "delta": {"content": error_text},
                                                                        "finish_reason": None,
                                                                    }],
                                                                }
                                                                yield f"data: {json.dumps(chunk)}\n\n"
                                                        except NativeGrammarFeedbackLimitExceeded:
                                                            # The terminal stream tail emits one
                                                            # client-visible budget exhaustion error.
                                                            pass
                                                        except Exception as feedback_error:
                                                            log_to_file(
                                                                f"[Bridge] Failed to queue native grammar feedback: "
                                                                f"{feedback_error.__class__.__name__}: {feedback_error!r}; "
                                                                f"{_stream_provenance(job_id)}"
                                                            )
                                                            chunk = {
                                                                "id": "chatcmpl-grammar-error",
                                                                "object": "chat.completion.chunk",
                                                                "choices": [{
                                                                    "index": 0,
                                                                    "delta": {"content": error_text},
                                                                    "finish_reason": None,
                                                                }],
                                                            }
                                                            yield f"data: {json.dumps(chunk)}\n\n"
                                                        processed_tool_positions[sent_position] = tag_end_idx
                                                        sent_position += tag_end_idx
                                                        pending_client_delegation = False
                                                        continue
                                                    except Exception:
                                                        tool_args = "{}"
                                                else:
                                                    tool_name = None
                                                    tool_args = None
                                            else:
                                                plain_tag = tag_match.group(1)
                                                match = re.search(r'\\?<?' + re.escape(plain_tag) + r'[^>]*?>([\s\S]*?)\\?<\/' + re.escape(plain_tag) + r'\s*\\?>', raw_tag)
                                                tool_name = plain_tag
                                                xml_content = match.group(1).strip() if match else ""
                                                args_dict = {}
                                                for arg_match in re.finditer(r'\\?<?([a-zA-Z0-9_]+)[^>]*?>([\s\S]*?)\\?<\/\1\s*\\?>', xml_content):
                                                    args_dict[arg_match.group(1)] = arg_match.group(2).strip()
                                                tool_args = json.dumps(args_dict) if args_dict else "{}"
                                        else:
                                            clean_tag = re.sub(r'\[(<?call:[\s\S]*?)\]\([^)]*\)', r'\1', raw_tag)
                                            clean_tag = re.sub(r'\[call:([\w\-\\]+)\]\([^)]*\)', r'<call:\1>', clean_tag)
                                            clean_tag = re.sub(r'\\([<>:_/])', r'\1', clean_tag)
                                    
                                            match = re.search(r'<?call:([\w\-]+)[^>]*?>([\s\S]*?)<\/call(?:[:\w\-]+)?>', clean_tag) or \
                                                    re.search(r'<?call:([\w\-]+)\s*([\s\S]*?)<\/call(?:[:\w\-]+)?>', clean_tag)
                                            
                                            if match:
                                                tool_name = match.group(1)
                                                tool_args = match.group(2).strip()
                                            else:
                                                tool_name = None
                                                tool_args = None
                                        
                                        if tool_name and use_native_grammar:
                                            normalized_tool_name = _normalize_native_tool_name_for_schema(tool_name)
                                            if normalized_tool_name != tool_name:
                                                log_to_file(
                                                    f"[Bridge] Normalized escaped native tool name {tool_name} "
                                                    f"to declared schema name {normalized_tool_name}; "
                                                    f"{_stream_provenance(job_id)}"
                                                )
                                            tool_name = normalized_tool_name

                                        if (
                                            tool_name
                                            and use_native_grammar
                                            and tools
                                            and tool_name not in valid_tool_names
                                        ):
                                            declared_names = ", ".join(
                                                sorted(str(name) for name in valid_tool_names)
                                            ) or "none"
                                            unknown_tool_error = ToolSchemaError(
                                                "UNKNOWN_TOOL_NAME",
                                                tool_name,
                                                "tool name is not declared by the active schema; "
                                                f"declared tools: {declared_names}",
                                            )
                                            log_to_file(
                                                f"[Bridge] Rejected undeclared native tool {tool_name}; "
                                                f"{_stream_provenance(job_id)}"
                                            )
                                            try:
                                                if pending_stream_switch is None:
                                                    pending_stream_switch = await enqueue_native_grammar_feedback(
                                                        stream_client,
                                                        feedback_tab_id,
                                                        tool_name,
                                                        unknown_tool_error,
                                                        parent_tab_id=target_tab_id,
                                                        error_stage="Schema",
                                                        grammar_block_body=(
                                                            native_block.body
                                                            if native_block is not None
                                                            else None
                                                        ),
                                                        declared_fields=native_tool_fields.get(
                                                            tool_name, set()
                                                        ),
                                                    )
                                                    pending_stream_switch_preserve_tool_state = True
                                                else:
                                                    log_to_file(
                                                        "[Bridge] Undeclared native tool occurred while another "
                                                        f"continuation was pending ({pending_stream_switch})."
                                                    )
                                            except NativeGrammarFeedbackLimitExceeded:
                                                # The terminal stream tail emits one
                                                # client-visible budget exhaustion error.
                                                pass
                                            except Exception as feedback_error:
                                                log_to_file(
                                                    f"[Bridge] Failed to queue unknown-tool feedback: {feedback_error}; "
                                                    f"{_stream_provenance(job_id)}"
                                                )
                                            processed_tool_positions[sent_position] = tag_end_idx
                                            sent_position += tag_end_idx
                                            pending_client_delegation = False
                                            continue

                                        if tool_name:
                                            tool_args = repair_json(tool_args)
                                            draft_preview = None
                                            schema_error = None
                                            if use_native_grammar:
                                                tool_args = coerce_native_tool_arguments(
                                                    validation_tools,
                                                    tool_name,
                                                    tool_args,
                                                )
                                                schema_error = validate_tool_arguments(
                                                    validation_tools,
                                                    tool_name,
                                                    tool_args,
                                                    phase="shape",
                                                )
                                                if schema_error is None:
                                                    try:
                                                        draft_preview = draft_store.preview_json(
                                                            tool_args,
                                                            tool_name=tool_name,
                                                            owner_tab_id=feedback_tab_id,
                                                            parent_tab_id=target_tab_id,
                                                        )
                                                    except DraftRecoveryError:
                                                        # Let the compatibility resolve path below emit
                                                        # the existing scoped draft-recovery feedback.
                                                        draft_preview = None
                                                    if draft_preview is not None:
                                                        schema_error = validate_tool_arguments(
                                                            validation_tools,
                                                            tool_name,
                                                            draft_preview.resolved,
                                                            phase="resolved",
                                                        )
                                            if schema_error is not None:
                                                    error_text = (
                                                        f"[System Error] Tool schema rejected {tool_name}: "
                                                        f"{schema_error}. The tool was not executed; correct the native block and retry."
                                                    )
                                                    log_to_file(
                                                        f"[Bridge] Rejected native tool arguments at schema stage for "
                                                        f"{tool_name}: {schema_error}; {_stream_provenance(job_id)}"
                                                    )
                                                    try:
                                                        if pending_stream_switch is None:
                                                            pending_stream_switch = await enqueue_native_grammar_feedback(
                                                                stream_client,
                                                                feedback_tab_id,
                                                                tool_name,
                                                                schema_error,
                                                                draft_sources=extract_closed_cdata_drafts(
                                                                    native_block.body,
                                                                    syntax_version=native_grammar_syntax_version,
                                                                    include_unframed_unicode=native_cdata_is_unicode,
                                                                    declared_fields=native_tool_fields.get(tool_name, set()),
                                                                ) if native_block is not None else None,
                                                                draft_args=tool_args,
                                                                parent_tab_id=target_tab_id,
                                                                error_stage="Schema",
                                                                grammar_block_body=(
                                                                    native_block.body if native_block is not None else None
                                                                ),
                                                                declared_fields=native_tool_fields.get(tool_name, set()),
                                                            )
                                                            pending_stream_switch_preserve_tool_state = True
                                                        else:
                                                            log_to_file(
                                                                "[Bridge] Schema error occurred while another internal "
                                                                f"continuation was pending ({pending_stream_switch}); using client-visible fallback."
                                                            )
                                                            chunk = {
                                                                "id": "chatcmpl-schema-error",
                                                                "object": "chat.completion.chunk",
                                                                "choices": [{
                                                                    "index": 0,
                                                                    "delta": {"content": error_text},
                                                                    "finish_reason": None,
                                                                }],
                                                            }
                                                            yield f"data: {json.dumps(chunk)}\n\n"
                                                    except NativeGrammarFeedbackLimitExceeded:
                                                        # The terminal stream tail emits one
                                                        # client-visible budget exhaustion error.
                                                        pass
                                                    except Exception as feedback_error:
                                                        log_to_file(
                                                            f"[Bridge] Failed to queue native schema feedback: {feedback_error}; "
                                                            f"{_stream_provenance(job_id)}"
                                                        )
                                                        chunk = {
                                                            "id": "chatcmpl-schema-error",
                                                            "object": "chat.completion.chunk",
                                                            "choices": [{
                                                                "index": 0,
                                                                "delta": {"content": error_text},
                                                                "finish_reason": None,
                                                            }],
                                                        }
                                                        yield f"data: {json.dumps(chunk)}\n\n"
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    pending_client_delegation = False
                                                    continue
                                            try:
                                                if use_native_grammar and draft_preview is not None:
                                                    draft_store.commit_preview(draft_preview)
                                                    tool_args = draft_preview.output()
                                                else:
                                                    tool_args = draft_store.resolve_json(
                                                        tool_args,
                                                        tool_name=tool_name,
                                                        owner_tab_id=feedback_tab_id,
                                                        parent_tab_id=target_tab_id,
                                                    )
                                            except DraftRecoveryError as draft_error:
                                                log_to_file(
                                                    f"[Bridge] Draft recovery failed for {tool_name}: {draft_error}; "
                                                    f"{_stream_provenance(job_id)}"
                                                )
                                                try:
                                                    if pending_stream_switch is None:
                                                        pending_stream_switch = await enqueue_native_grammar_feedback(
                                                            stream_client,
                                                            feedback_tab_id,
                                                            tool_name,
                                                            f"Draft recovery error: {draft_error}",
                                                            parent_tab_id=target_tab_id,
                                                        )
                                                        pending_stream_switch_preserve_tool_state = True
                                                    else:
                                                        chunk = {
                                                            "id": "chatcmpl-draft-error",
                                                            "object": "chat.completion.chunk",
                                                            "choices": [{
                                                                "index": 0,
                                                                "delta": {"content": str(draft_error)},
                                                                "finish_reason": None,
                                                            }],
                                                        }
                                                        yield f"data: {json.dumps(chunk)}\n\n"
                                                except NativeGrammarFeedbackLimitExceeded:
                                                    # The terminal stream tail emits one
                                                    # client-visible budget exhaustion error.
                                                    pass
                                                except Exception as feedback_error:
                                                    log_to_file(
                                                        f"[Bridge] Failed to queue draft recovery feedback: {feedback_error}; "
                                                        f"{_stream_provenance(job_id)}"
                                                    )
                                                    chunk = {
                                                        "id": "chatcmpl-draft-error",
                                                        "object": "chat.completion.chunk",
                                                        "choices": [{
                                                            "index": 0,
                                                            "delta": {"content": str(draft_error)},
                                                            "finish_reason": None,
                                                        }],
                                                    }
                                                    yield f"data: {json.dumps(chunk)}\n\n"
                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                pending_client_delegation = False
                                                continue

                                            if tool_name == "checkpoint":
                                                checkpoint_args = {}
                                                try:
                                                    checkpoint_args = (
                                                        tool_args
                                                        if isinstance(tool_args, dict)
                                                        else json.loads(tool_args or "{}")
                                                    )
                                                except (TypeError, ValueError, json.JSONDecodeError):
                                                    checkpoint_args = {}
                                                intent_text = (
                                                    checkpoint_args.get("intent", "")
                                                    if isinstance(checkpoint_args, dict)
                                                    else ""
                                                )
                                                if not isinstance(intent_text, str) or not intent_text.strip():
                                                    log_to_file(
                                                        "[Bridge] Checkpoint control call missing required intent."
                                                    )
                                                elif not is_qa_worker_tab:
                                                    try:
                                                        schedule_qa_checkpoint(intent_text)
                                                    except Exception as checkpoint_error:
                                                        log_to_file(
                                                            f"[Bridge] Failed to dispatch checkpoint QA task: {checkpoint_error}"
                                                        )
                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                pending_client_delegation = False
                                                continue

                                            if scanner_logical_tool_from_provider_name(tool_name):
                                                pending_stream_switch = await enqueue_scanner_tool_result(
                                                    stream_client,
                                                    tool_name,
                                                    tool_args,
                                                )
                                                pending_stream_switch_tab_id = None
                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                pending_client_delegation = False
                                                continue

                                            if tool_name == "set_as_hub":
                                                bridge_settings = get_bridge_settings()
                                                if not bridge_settings.get("native_hub_agent_enabled", True):
                                                    log_to_file(
                                                        "[Bridge] Rejected set_as_hub because Native Hub-Agent is disabled."
                                                    )
                                                    pending_stream_switch = await reject_disabled_hub_control(
                                                        stream_client
                                                    )
                                                    pending_stream_switch_tab_id = None
                                                    pending_client_delegation = False
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue
                                                log_to_file(f"[Bridge] Intercepted set_as_hub. Upgrading Tab {target_tab_id} to HUB.")
                                                hub_register_response = await stream_client.post(
                                                    "/swarm/register",
                                                    json={"tab_id": target_tab_id, "role": "hub"},
                                                    headers={"Authorization": f"Bearer {get_app_token()}"}
                                                )
                                                hub_register_response.raise_for_status()
                                                pending_client_delegation = True
                                                hub_registered_for_delegation = True
                                                log_to_file(
                                                    f"[Bridge] Armed one-shot client delegation for next tool on Hub {target_tab_id}."
                                                )
                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                continue

                                            if tool_name == COMPACT_TOOL_NAME:
                                                bridge_settings = get_bridge_settings()
                                                if not is_internal_tool_enabled(
                                                    COMPACT_TOOL_NAME,
                                                    bridge_settings,
                                                ):
                                                    release_client_turn_prompt(ctx.conversation_key)
                                                    log_to_file(
                                                        f"[Bridge] Intercepted {COMPACT_TOOL_NAME} but native context compaction is DISABLED."
                                                    )
                                                    compact_error_job_id = f"compact-error-{str(uuid.uuid4())[:8]}"
                                                    await stream_client.post(
                                                        "/swarm/external/enqueue",
                                                        json={
                                                            "text": get_internal_tool_disabled_message(COMPACT_TOOL_NAME),
                                                            "client_job_id": compact_error_job_id,
                                                            "tab_id": target_tab_id,
                                                            "parent_tab_id": None,
                                                            "submit_enabled": False,
                                                        },
                                                        headers={"Authorization": f"Bearer {get_app_token()}"},
                                                        timeout=30.0,
                                                    )
                                                    pending_stream_switch = compact_error_job_id
                                                    pending_stream_switch_tab_id = None
                                                    pending_client_delegation = False
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue

                                                compact_args = {}
                                                try:
                                                    compact_args = (
                                                        tool_args
                                                        if isinstance(tool_args, dict)
                                                        else json.loads(tool_args or "{}")
                                                    )
                                                except (TypeError, ValueError):
                                                    compact_args = {}

                                                summary = compact_args.get("summary") if isinstance(compact_args, dict) else None
                                                reason = compact_args.get("reason", "") if isinstance(compact_args, dict) else ""
                                                if not isinstance(summary, str) or not summary.strip():
                                                    release_client_turn_prompt(ctx.conversation_key)
                                                    compact_error_job_id = f"compact-error-{str(uuid.uuid4())[:8]}"
                                                    await stream_client.post(
                                                        "/swarm/external/enqueue",
                                                        json={
                                                            "text": "[System Error]\nbackendos_compact_context requires a non-empty, detailed `summary`. Recreate the summary and call the native tool again.",
                                                            "client_job_id": compact_error_job_id,
                                                            "tab_id": target_tab_id,
                                                            "parent_tab_id": None,
                                                            "submit_enabled": False,
                                                        },
                                                        headers={"Authorization": f"Bearer {get_app_token()}"},
                                                        timeout=30.0,
                                                    )
                                                    pending_stream_switch = compact_error_job_id
                                                    pending_stream_switch_tab_id = None
                                                    pending_client_delegation = False
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue

                                                try:
                                                    compact_job_id, new_tab_id = await prepare_context_rotation(
                                                        stream_client,
                                                        target_tab_id,
                                                        summary,
                                                        reason,
                                                    )
                                                    pending_stream_switch = compact_job_id
                                                    pending_stream_switch_tab_id = int(new_tab_id)
                                                    pending_client_delegation = False
                                                except Exception as compact_error:
                                                    release_client_turn_prompt(ctx.conversation_key)
                                                    log_to_file(f"[Bridge] Context rotation failed: {compact_error}")
                                                    compact_error_job_id = f"compact-error-{str(uuid.uuid4())[:8]}"
                                                    await stream_client.post(
                                                        "/swarm/external/enqueue",
                                                        json={
                                                            "text": f"[System Error]\nContext rotation failed safely: {compact_error}. Continue in the current tab.",
                                                            "client_job_id": compact_error_job_id,
                                                            "tab_id": target_tab_id,
                                                            "parent_tab_id": None,
                                                            "submit_enabled": False,
                                                        },
                                                        headers={"Authorization": f"Bearer {get_app_token()}"},
                                                        timeout=30.0,
                                                    )
                                                    pending_stream_switch = compact_error_job_id
                                                    pending_stream_switch_tab_id = None
                                                    pending_client_delegation = False

                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                continue
                                        
                                            is_native_worker_call = tool_name == "launch_as_worker"
                                            is_client_delegation = pending_client_delegation and tool_name not in {
                                                "set_as_hub",
                                                "launch_as_worker",
                                                "swarmExternalHarvest",
                                                COMPACT_TOOL_NAME,
                                            }
                                            if is_native_worker_call or is_client_delegation:
                                                pending_client_delegation = False
                                                bridge_settings = get_bridge_settings()
                                                if is_native_worker_call and not bridge_settings.get("native_sub_agent_enabled", False):
                                                    log_to_file(
                                                        f"[Bridge] Intercepted {tool_name} but native delegation is DISABLED in settings."
                                                    )
                                                    hub_error_text = (
                                                        "[System Error]\nNative delegation is currently DISABLED in the Swarm Dashboard. "
                                                        "Do not attempt delegation again."
                                                    )
                                                    hub_return_job_id = f"hub-ret-{str(uuid.uuid4())[:8]}"
                                                    await stream_client.post(
                                                        "/swarm/external/enqueue",
                                                        json={"text": hub_error_text, "client_job_id": hub_return_job_id, "tab_id": target_tab_id, "parent_tab_id": None},
                                                        headers={"Authorization": f"Bearer {get_app_token()}"}
                                                    )
                                                    pending_stream_switch = hub_return_job_id
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue
                                        
                                                sub_job_id = f"sub-{str(uuid.uuid4())[:8]}"
                                                # Native launch_as_worker has structured task/tab_id args.
                                                # A client delegation is identified by the armed ordered pair;
                                                # preserve its opaque name and arguments without hard-coding it.
                                                args_obj = {}
                                                try:
                                                    args_obj = json.loads(tool_args)
                                                except Exception:
                                                    pass
                                                if is_client_delegation:
                                                    task_prompt = _build_client_delegation_task(tool_name, tool_args)
                                                    reuse_tab_id = None
                                                else:
                                                    task_prompt = args_obj.get("task", str(tool_args))
                                                    reuse_tab_id = args_obj.get("tab_id", None)
                                        
                                                # Fallback: Extract tab_id via regex if JSON failed
                                                if reuse_tab_id is None:
                                                    tab_id_match = re.search(r'"tab_id"\s*:\s*(\d+)', str(tool_args))
                                                    if tab_id_match:
                                                        reuse_tab_id = int(tab_id_match.group(1))
                                                        log_to_file(f"[Bridge] Fallback regex extracted reuse_tab_id: {reuse_tab_id}")
                                                
                                                # Native delegation alone may opt into teardown after its
                                                # accepted final harvest. Client delegation remains opaque,
                                                # so it cannot accidentally acquire this BackendOS lifecycle
                                                # capability from an arbitrary tool schema.
                                                close_after_harvest = (
                                                    args_obj.get("close_after_harvest") is True
                                                    if not is_client_delegation and isinstance(args_obj, dict)
                                                    else False
                                                )
                                        
                                                # Validate reuse_tab_id: must be int and registered
                                                if reuse_tab_id is not None:
                                                    try:
                                                        reuse_tab_id = int(reuse_tab_id)
                                                    except (ValueError, TypeError):
                                                        reuse_tab_id = None
                                        
                                                if not is_streaming:
                                                    log_to_file(f"[Bridge] Intercepted launch_as_worker in non-streaming mode. Cannot hijack session. Falling back to async spawn.")
                                            
                                                    async def provision_and_enqueue_async(
                                                        hub_id, _task_prompt, _sub_job_id, _reuse_tab_id, _close_after_harvest,
                                                        _hub_already_registered,
                                                    ):
                                                        try:
                                                            async with httpx.AsyncClient(base_url=base_url) as bg_client:
                                                                if not _hub_already_registered:
                                                                    await bg_client.post(
                                                                        "/swarm/register",
                                                                        json={"tab_id": hub_id, "role": "hub"},
                                                                        headers={"Authorization": f"Bearer {get_app_token()}"}
                                                                    )
                                                        
                                                                bridge_settings = get_bridge_settings()
                                                                host_driver = get_host_driver_for_tab(
                                                                    hub_id,
                                                                    settings=bridge_settings,
                                                                )

                                                                # Reuse only a registered tab owned by the
                                                                # same physical host as the hub.  A caller-
                                                                # supplied tab ID must never bridge Extension
                                                                # and Electron ownership domains.
                                                                if _reuse_tab_id:
                                                                    if not host_driver.owns_registered_tab(_reuse_tab_id):
                                                                        raise RuntimeError(
                                                                            f"cross-host or unregistered worker reuse rejected: "
                                                                            f"hub={hub_id} worker={_reuse_tab_id} "
                                                                            f"host={host_driver.name}"
                                                                        )
                                                                    new_worker_id = _reuse_tab_id
                                                                    log_to_file(f"[Bridge] Reusing existing Worker Tab {new_worker_id} (async)")
                                                                else:
                                                                    new_worker_id = await host_driver.provision_worker(
                                                                        bg_client,
                                                                        role="backend-os-browser",
                                                                        enable_stream_sync=False,
                                                                        provider=bridge_settings.get("preferred_provider", "deepseek")
                                                                    )
                                                        
                                                                if new_worker_id:
                                                                    worker_tool_guidance = build_tool_guidance(
                                                                        tools,
                                                                        include_swarm_tools=False,
                                                                        include_qa_checkpoint=False,
                                                                        settings=grammar_settings,
                                                                    )
                                                                    full_harvest_instruction = build_worker_handoff_instruction(
                                                                        _sub_job_id,
                                                                        use_native_grammar,
                                                                        close_after_harvest=_close_after_harvest,
                                                                        syntax_version=native_grammar_syntax_version,
                                                                    )
                                                            
                                                                    if _reuse_tab_id:
                                                                        augmented_prompt = f"[TURN INPUT]\n{_task_prompt}\n\n{full_harvest_instruction}"
                                                                    else:
                                                                        augmented_prompt = f"{worker_system_context}{worker_tool_guidance}\n\n[TURN INPUT]\n{_task_prompt}\n\n{full_harvest_instruction}"
                                                            
                                                                    enqueue_payload = {
                                                                        "text": augmented_prompt,
                                                                        "client_job_id": _sub_job_id,
                                                                        "tab_id": new_worker_id,
                                                                        "parent_tab_id": hub_id,
                                                                        "mention_connector": True,
                                                                        "connector_name": bridge_settings.get("backendos_connector_display_name", "backend os"),
                                                                        # BackendOS validates the exact terminal handoff from
                                                                        # the worker's done stream. Do not let the Extension
                                                                        # treat an intermediate model turn as a final result.
                                                                        "submit_enabled": True,
                                                                        "one_shot": _close_after_harvest
                                                                    }
                                                                    await bg_client.post(
                                                                        "/swarm/external/enqueue",
                                                                        json=enqueue_payload,
                                                                        headers={"Authorization": f"Bearer {get_app_token()}"},
                                                                        timeout=30.0
                                                                    )
                                                        except Exception as e:
                                                            log_to_file(
                                                                f"[Bridge] Background async worker dispatch failed: {e}"
                                                            )

                                                    asyncio.create_task(
                                                        provision_and_enqueue_async(
                                                            target_tab_id, task_prompt, sub_job_id, reuse_tab_id,
                                                            close_after_harvest, hub_registered_for_delegation,
                                                        )
                                                    )
                                            
                                                    fake_msg = f"\n[SWARM KERNEL: Worker task dispatched successfully. To read the final result later, read the file: .gpt-agent/swarm/handoffs/worker_{sub_job_id}.md]\n"
                                                    chunk = {
                                                        "id": request_id, "object": "chat.completion.chunk", 
                                                        "created": int(time.time()), "model": model,
                                                        "choices": [{"index": 0, "delta": {"content": fake_msg}, "finish_reason": None}]
                                                    }
                                                    yield f"data: {json.dumps(chunk)}\n\n"
                                            
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue

                                                log_to_file(
                                                    f"[Bridge] Intercepted {tool_name}. Hijacking session to Worker Tab. "
                                                    f"sub_job_id={sub_job_id} reuse_tab={reuse_tab_id} "
                                                    f"close_after_harvest={close_after_harvest} "
                                                    f"client_delegation={is_client_delegation}"
                                                )
                                        
                                                # Register current as Hub
                                                if not hub_registered_for_delegation:
                                                    await stream_client.post(
                                                        "/swarm/register",
                                                        json={"tab_id": target_tab_id, "role": "hub"},
                                                        headers={"Authorization": f"Bearer {get_app_token()}"}
                                                    )
                                        
                                                bridge_settings = get_bridge_settings()
                                                host_driver = get_host_driver_for_tab(
                                                    target_tab_id,
                                                    settings=bridge_settings,
                                                )

                                                # Reuse only within the hub's physical host.
                                                if reuse_tab_id:
                                                    if not host_driver.owns_registered_tab(reuse_tab_id):
                                                        raise RuntimeError(
                                                            f"cross-host or unregistered worker reuse rejected: "
                                                            f"hub={target_tab_id} worker={reuse_tab_id} "
                                                            f"host={host_driver.name}"
                                                        )
                                                    new_worker_id = reuse_tab_id
                                                    log_to_file(f"[Bridge] Reusing existing Worker Tab {new_worker_id}")
                                                else:
                                                    new_worker_id = await host_driver.provision_worker(
                                                        stream_client,
                                                        role="backend-os-browser",
                                                        enable_stream_sync=True,  # MUST BE TRUE FOR HIJACKING
                                                        provider=bridge_settings.get("preferred_provider", "deepseek")
                                                    )
                                        
                                                if new_worker_id:
                                                    log_to_file(f"[Bridge] Worker tab {new_worker_id} ready. Hijacking Hub {target_tab_id} -> Worker {new_worker_id}")
                                                    hijacked_sessions[target_tab_id] = (new_worker_id, sub_job_id)
                                                    try:
                                                        from bridge_core.behavior import get_delegation_broker
                                                        broker = get_delegation_broker()
                                                        root = broker.get_root_by_hub_tab(target_tab_id)
                                                        if not root:
                                                            root = broker.create_root_session(
                                                                hub_tab_id=target_tab_id,
                                                                owner_type="client_harness",
                                                                connector_name=bridge_settings.get("backendos_connector_display_name", "backend os"),
                                                            )
                                                        broker.create_worker_lease(
                                                            root_session_id=root.root_session_id,
                                                            job_id=sub_job_id,
                                                            provider=bridge_settings.get("preferred_provider", "deepseek"),
                                                            provider_worker_id=new_worker_id,
                                                        )
                                                    except Exception as broker_err:
                                                        log_to_file(f"[Bridge] Warning creating worker lease in broker: {broker_err}")
                                            
                                                    worker_tool_guidance = build_tool_guidance(
                                                        tools,
                                                        include_swarm_tools=False,
                                                        include_qa_checkpoint=False,
                                                        settings=grammar_settings,
                                                    )
                                                    worker_system_context = f"[USER-DEFINED PERSONA & BEHAVIOR]\n{system_msg}" if system_msg else ""
                                            
                                                    full_harvest_instruction = build_worker_handoff_instruction(
                                                        sub_job_id,
                                                        use_native_grammar,
                                                        close_after_harvest=close_after_harvest,
                                                        syntax_version=native_grammar_syntax_version,
                                                    )
                                            
                                                    if reuse_tab_id:
                                                        augmented_prompt = f"[TURN INPUT]\n{task_prompt}\n\n{full_harvest_instruction}"
                                                    else:
                                                        augmented_prompt = f"{worker_system_context}{worker_tool_guidance}\n\n[TURN INPUT]\n{task_prompt}\n\n{full_harvest_instruction}"
                                            
                                                    enqueue_payload = {
                                                        "text": augmented_prompt,
                                                        "client_job_id": sub_job_id,
                                                        "tab_id": new_worker_id,
                                                        "parent_tab_id": target_tab_id,
                                                        "mention_connector": True,
                                                        "connector_name": bridge_settings.get("backendos_connector_display_name", "backend os"),
                                                        "submit_enabled": True,
                                                        "one_shot": close_after_harvest
                                                    }
                                                    await stream_client.post(
                                                        "/swarm/external/enqueue",
                                                        json=enqueue_payload,
                                                        headers={"Authorization": f"Bearer {get_app_token()}"},
                                                        timeout=30.0
                                                    )
                                                    log_to_file(f"[Bridge] Task enqueued for worker {new_worker_id}.")
                                            
                                                    # DEFER SWITCH STREAM TARGET TO WORKER
                                                    pending_stream_switch = sub_job_id
                                                    log_to_file(f"[Bridge] Deferred polling target switch to {pending_stream_switch} (waiting for Hub stream to finish)")
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue # Skip yielding this tool and keep parsing remaining text
                                                else:
                                                    log_to_file(f"[Bridge] Failed to provision worker tab. Cannot hijack.")
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue
                                        
                                            if is_qa_worker_tab and tool_name in QA_INTERNAL_TOOL_NAMES:
                                                try:
                                                    result_text = await execute_qa_internal_tool(
                                                        tool_name,
                                                        tool_args,
                                                        ctx.request,
                                                        job_id=qa_internal_job_id,
                                                    )
                                                except Exception as internal_error:
                                                    result_text = (
                                                        f"[ERROR] BackendOS internal QA tool "
                                                        f"{tool_name} failed: {internal_error}"
                                                    )

                                                qa_return_job_id = f"qa-tool-{str(uuid.uuid4())[:8]}"
                                                return_text = (
                                                    f"[BackendOS Internal QA Tool Result ({tool_name})]\n"
                                                    f"{result_text}\n\n"
                                                    "Continue the QA review using BackendOS internal tools only."
                                                )
                                                await stream_client.post(
                                                    "/swarm/external/enqueue",
                                                    json={
                                                        "text": return_text,
                                                        "client_job_id": qa_return_job_id,
                                                        "tab_id": target_tab_id,
                                                        "parent_tab_id": None,
                                                        "submit_enabled": False,
                                                    },
                                                    headers={"Authorization": f"Bearer {get_app_token()}"},
                                                    timeout=30.0,
                                                )
                                                pending_stream_switch = qa_return_job_id
                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                continue

                                            if tool_name in plugin_configs:
                                                plugin_cfg = plugin_configs[tool_name]
                                                exec_url = plugin_cfg.get("endpoint", "")
                                                exec_format = plugin_cfg.get("format", "generic")
                                                exec_method = "POST"
                                        
                                                try:
                                                    args_obj = json.loads(tool_args) if isinstance(tool_args, str) else tool_args
                                            
                                                    if plugin_cfg.get("is_omnibus"):
                                                        action = args_obj.get("action")
                                                        if not action:
                                                            raise ValueError("Missing 'action' parameter for Omnibus tool.")
                                                        endpoints = plugin_cfg.get("endpoints", {})
                                                        if action not in endpoints:
                                                            raise ValueError(f"Action '{action}' not found in Omnibus endpoints.")
                                                        ep_config = endpoints[action]
                                                        exec_url = plugin_cfg.get("base_url", "") + ep_config.get("path", "")
                                                        exec_method = ep_config.get("method", "POST").upper()
                                                        exec_format = ep_config.get("format", "generic")
                                                        if "action" in args_obj:
                                                            del args_obj["action"]

                                                    log_to_file(f"[Bridge] Intercepted Plugin Tool: {tool_name}. Executing via {exec_method} {exec_url} (format: {exec_format})...")
                                            
                                                    if not validate_safe_url(exec_url, allow_local=True):
                                                        log_to_file(f"[Bridge] SECURITY WARNING: Blocked SSRF attempt to {exec_url}")
                                                        result_text = f"Error: Security Policy Blocked request to {exec_url}"
                                                    else:
                                                        headers = {"Authorization": f"Bearer {get_app_token()}"}
                                                
                                                        try:
                                                            async with httpx.AsyncClient() as p_client:
                                                                if exec_format == "openai":
                                                                    fallback_model = extract_fallback_model_from_plugin(plugin_cfg)
                                                                    payload = {
                                                                        "model": args_obj.get("model", fallback_model),
                                                                        "messages": [{"role": "user", "content": args_obj.get("prompt", str(args_obj))}],
                                                                        "stream": False
                                                                    }
                                                                    if exec_method in ["GET", "HEAD"]:
                                                                        res = await p_client.request(exec_method, exec_url, headers=headers, timeout=120.0)
                                                                    else:
                                                                        res = await p_client.request(exec_method, exec_url, json=payload, headers=headers, timeout=120.0)
                                                                    if res.status_code == 200:
                                                                        result_text = res.json().get("choices", [{}])[0].get("message", {}).get("content", "")
                                                                        if not result_text: result_text = "No content returned."
                                                                    else:
                                                                        result_text = f"Error: Plugin returned {res.status_code} - {res.text}"
                                                                else:
                                                                    payload = {"tool": tool_name, "args": args_obj} if not plugin_cfg.get("is_omnibus") else args_obj
                                                                    if exec_method in ["GET", "HEAD"]:
                                                                        res = await p_client.request(exec_method, exec_url, headers=headers, timeout=120.0)
                                                                    else:
                                                                        res = await p_client.request(exec_method, exec_url, json=payload, headers=headers, timeout=120.0)
                                                                    if res.status_code == 200:
                                                                        result_text = res.text
                                                                        try:
                                                                            result_text = res.json()
                                                                        except:
                                                                            pass
                                                                    else:
                                                                        result_text = f"Error: Plugin returned {res.status_code} - {res.text}"
                                                        except httpx.RequestError as e:
                                                            result_text = f"Error: Plugin connection failed - {e}"
                                                except Exception as e:
                                                    result_text = f"Error executing plugin tool: {e}"
                                            
                                                hub_return_job_id = f"hub-ret-{str(uuid.uuid4())[:8]}"
                                                return_text = f"[Plugin Tool Result ({tool_name})]\n{result_text}\n\n(System Note: Continue the conversation based on the above result.)"
                                        
                                                await stream_client.post(
                                                    "/swarm/external/enqueue",
                                                    json={
                                                        "text": return_text,
                                                        "client_job_id": hub_return_job_id,
                                                        "tab_id": target_tab_id,
                                                        "parent_tab_id": None,
                                                        "submit_enabled": False
                                                    },
                                                    headers={"Authorization": f"Bearer {get_app_token()}"},
                                                    timeout=30.0
                                                )
                                                pending_stream_switch = hub_return_job_id
                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                continue
                                        
                                            if tool_name == "swarmExternalHarvest":
                                                # Parse before mutating routing state.  A one-shot worker can
                                                # produce an intermediate automatic harvest; BackendOS defers
                                                # that report until the explicit final handoff arrives.
                                                args_obj = _parse_harvest_tool_args(
                                                    raw_tag,
                                                    tool_args,
                                                    syntax_version=native_grammar_syntax_version,
                                                    allow_batch=use_native_grammar_batch,
                                                    profile=native_grammar_profile,
                                                )
                                                requested_job_id = args_obj.get("job_id", "")
                                                if not isinstance(requested_job_id, str):
                                                    requested_job_id = str(requested_job_id or "")
                                                worker_tab_info = _resolve_active_worker_handoff(
                                                    target_tab_id,
                                                    requested_job_id=requested_job_id,
                                                )
                                                worker_tab_id = worker_tab_info[0] if worker_tab_info else None
                                                harvest_content = args_obj.get("content", str(tool_args))
                                                harvest_job_id = args_obj.get("job_id", worker_tab_info[1] if worker_tab_info else "")
                                                close_after_harvest = args_obj.get("close_after_harvest") is True

                                                log_to_file(
                                                    f"[Bridge] Intercepted swarmExternalHarvest for Hub {target_tab_id}: "
                                                    f"worker_tab_id={worker_tab_id} job_id={harvest_job_id} "
                                                    f"close_after_harvest={close_after_harvest} "
                                                    f"arg_keys={sorted(args_obj.keys()) if isinstance(args_obj, dict) else []}"
                                                )

                                                if not harvest_job_id:
                                                    job_id_match = re.search(r'"job_id"\s*:\s*"([^"]+)"', str(tool_args))
                                                    if job_id_match:
                                                        harvest_job_id = job_id_match.group(1)
                                                        log_to_file(f"[Bridge] Fallback regex extracted harvest_job_id: {harvest_job_id}")

                                                worker_killed = False
                                                harvest_accepted = False
                                                harvest_deferred = False
                                                if worker_tab_id and harvest_job_id:
                                                    try:
                                                        harvest_resp = await stream_client.post(
                                                            "/swarm/external/harvest",
                                                            json={
                                                                "tab_id": worker_tab_id,
                                                                "content": harvest_content,
                                                                "job_id": harvest_job_id,
                                                                "close_after_harvest": close_after_harvest,
                                                            },
                                                            headers={"Authorization": f"Bearer {get_app_token()}"},
                                                            timeout=15.0,
                                                        )
                                                        harvest_data = harvest_resp.json()
                                                        harvest_deferred = (
                                                            harvest_data.get("reason")
                                                            == "AWAITING_FINAL_WORKER_HANDOFF"
                                                        )
                                                        harvest_accepted = (
                                                            harvest_resp.status_code < 300
                                                            and not harvest_deferred
                                                        )
                                                        worker_killed = harvest_data.get("action") == "KILL"
                                                        log_to_file(
                                                            f"[Bridge] Engine harvest response: status={harvest_resp.status_code} "
                                                            f"action={harvest_data.get('action')} worker_killed={worker_killed} "
                                                            f"deferred={harvest_deferred}"
                                                        )
                                                    except Exception as e:
                                                        log_to_file(f"[Bridge] Failed to forward harvest to Engine: {e}")

                                                if harvest_deferred:
                                                    # Keep the pair intact.  The automatic Extension harvest is
                                                    # not the terminal worker handoff and must not switch the Hub
                                                    # back early or make the next final handoff lose its tab ID.
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue

                                                # The endpoint accepted the result (active reuse or KILL), so
                                                # this Hub is no longer hijacked.  For KILL the endpoint also
                                                # schedules the durable RETIRE event consumed by the Extension.
                                                if harvest_accepted:
                                                    hijacked_sessions.pop(target_tab_id, None)
                                                    try:
                                                        from bridge_core.behavior import get_delegation_broker
                                                        broker = get_delegation_broker()
                                                        lease = broker.get_worker_lease_by_job_id(harvest_job_id)
                                                        if lease:
                                                            broker.complete_worker_lease(lease.worker_session_id, result_id=harvest_job_id)
                                                    except Exception:
                                                        pass
                                        
                                                # Build dynamic Hub message based on worker lifecycle
                                                if worker_killed:
                                                    hub_result_text = f"[Worker Task Completed (Terminated)]\nResult: {harvest_content}"
                                                else:
                                                    reuse_available = worker_tab_id is not None
                                                    hub_result_text = (
                                                        "[Worker Task Completed (Active)]\n"
                                                        "[Reusable Worker Context]\n"
                                                        f"worker_tab_id={worker_tab_id}\n"
                                                        f"reuse_available={str(reuse_available).lower()}\n"
                                                        f"Result: {harvest_content}"
                                                    )
                                        
                                                # CRITICAL FIX: Generate a FRESH stream ID for the return-to-Hub injection.
                                                # DO NOT reuse `request_id` because the stream file `streams/{request_id}.ndjson`
                                                # already contains ALL old events from the Hub's FIRST response (which included
                                                # <call:launch_as_worker>). If Bridge polls from offset=0 on the same file,
                                                # it re-parses old tool calls and spawns workers in an infinite loop.
                                                hub_return_job_id = f"hub-ret-{str(uuid.uuid4())[:8]}"
                                                hub_return_companion = _build_task_companion_fields(hub_return_job_id)

                                                await stream_client.post(
                                                    "/swarm/external/enqueue",
                                                    json={
                                                        "text": hub_result_text,
                                                        "client_job_id": hub_return_job_id,
                                                        "tab_id": target_tab_id,
                                                        "parent_tab_id": None,
                                                        # CRITICAL FIX: submit_enabled=False prevents the Extension from harvesting
                                                        # the Hub's response and POSTing to /external/harvest. If True, it triggers
                                                        # a feedback loop where 'done' events are repeatedly appended to the stream.
                                                        "submit_enabled": False,
                                                        **hub_return_companion,
                                                    },
                                                    headers={"Authorization": f"Bearer {get_app_token()}"},
                                                    timeout=30.0
                                                )
                                        
                                                # DEFER SWITCH to the FRESH Hub stream (not the old one!)
                                                pending_stream_switch = hub_return_job_id
                                                log_to_file(f"[Bridge] Deferred polling target switch to fresh Hub stream {hub_return_job_id} (waiting for Worker stream to finish)")
                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                continue # Skip yielding this tool and keep parsing remaining text
                                    
                                            if _tool_call_signature(tool_name, tool_args) in structured_tool_signatures:
                                                log_to_file(
                                                    f"[Bridge] Suppressed text/native duplicate for structured "
                                                    f"tool_call {tool_name}; {_stream_provenance(job_id)}"
                                                )
                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                continue

                                            if is_streaming:
                                                emitted_call_id = _register_emitted_client_tool(
                                                    job_id,
                                                    tool_name,
                                                    tool_args,
                                                    direct_tab_id=(
                                                        target_tab_id
                                                        if getattr(ctx, "route_mode", None) == "electron"
                                                        else None
                                                    ),
                                                    standalone_boundary_grace=(
                                                        sent_position in grace_native_tool_positions
                                                    ),
                                                )
                                            else:
                                                # The non-stream wrapper consumes these internal SSE chunks and
                                                # reparses the terminal response below before returning one OpenAI
                                                # message to the client.  Persisting correlation here would create
                                                # a call_id the client never sees, then the final non-stream parser
                                                # would register a second call_id for the same provider tool call.
                                                # Keep an ephemeral id only for the discarded internal chunk; the
                                                # final response construction is the sole non-stream registration
                                                # boundary.
                                                emitted_call_id = f"call_{uuid.uuid4().hex[:12]}"
                                            chunk = {
                                                "id": request_id, "object": "chat.completion.chunk", 
                                                "created": int(time.time()), "model": model,
                                                "choices": [{
                                                    "index": 0,
                                                    "delta": {
                                                        "tool_calls": [{
                                                            "index": current_tool_index, "id": emitted_call_id, "type": "function",
                                                            "function": {"name": tool_name, "arguments": tool_args}
                                                        }]
                                                    },
                                                    "finish_reason": None
                                                }]
                                            }
                                            yield f"data: {json.dumps(chunk)}\n\n"
                                            current_tool_index += 1
                                            emitted_tool_calls = True
                                        else:
                                            log_to_file(f"[Bridge] Tool call match failed for: {raw_tag[:50]}... Flushing as text.")
                                            chunk = {
                                                "id": request_id, "object": "chat.completion.chunk", 
                                                "created": int(time.time()), "model": model,
                                                "choices": [{"index": 0, "delta": {"content": raw_tag}, "finish_reason": None}]
                                            }
                                            yield f"data: {json.dumps(chunk)}\n\n"
                                        processed_tool_positions[sent_position] = tag_end_idx
                                        sent_position += tag_end_idx

                            # Phase 3: Check for done
                            if (
                                not deferred_batch_call_ids
                                and any(e.get("kind") == "done" for e in events)
                                and job_id not in finished_job_ids
                            ):
                                # A schema/parser continuation already owns the
                                # next attempt. The source stream may still carry
                                # a stale partial snapshot before its authoritative
                                # done text; never let that snapshot replace the
                                # first queued correction.
                                if pending_stream_switch:
                                    log_to_file(
                                        f"[Bridge] Skipping unclosed-native detection for {job_id}; "
                                        f"continuation {pending_stream_switch} is already pending; "
                                        f"{_stream_provenance(job_id)}"
                                    )
                                    unclosed_native_tool = None
                                else:
                                    clean_buf_for_parity = re.sub(
                                        r'<think>[\s\S]*?(?:<\/think>|$)',
                                        '',
                                        cumulative_buffer,
                                    )
                                    unclosed_native_tool = (
                                        _find_unclosed_native_tool(
                                            clean_buf_for_parity,
                                            valid_tool_names,
                                            profile=native_grammar_profile,
                                        )
                                        if use_native_grammar
                                        else None
                                    )
                                if unclosed_native_tool:
                                    unclosed_tool_name, unclosed_body = unclosed_native_tool
                                    recovery_applied = False
                                    declared_fields = native_tool_fields.get(unclosed_tool_name, set())
                                    recovered_body, repair_count = normalize_attached_cdata_closes(
                                        unclosed_body,
                                        declared_fields,
                                        close_marker=native_tool_close_marker,
                                    )
                                    if repair_count:
                                        recovered_candidate = (
                                            f"{native_tool_open_marker} {unclosed_tool_name}\n"
                                            + recovered_body
                                        )
                                        recovered_block = find_native_tool_block(
                                            recovered_candidate,
                                            profile=native_grammar_profile,
                                        )
                                        if recovered_block is not None:
                                            try:
                                                _parse_tool_block_payload(
                                                    recovered_block.body.strip(),
                                                    syntax_version=native_grammar_syntax_version,
                                                    allow_batch=use_native_grammar_batch,
                                                )
                                                recovery_applied = True
                                                recovery_note = (
                                                    f"attached multiline close marker(s) {native_cdata_close} "
                                                    "were normalized"
                                                    if native_cdata_is_unicode
                                                    else "attached CDATA terminator(s) were normalized"
                                                )
                                                log_to_file(
                                                    f"[Bridge] Recovered attached multiline close(s) for "
                                                    f"{unclosed_tool_name}: repairs={repair_count}; "
                                                    f"{_stream_provenance(job_id)}"
                                                )
                                                pending_stream_switch = await enqueue_native_grammar_feedback(
                                                    stream_client,
                                                    feedback_tab_id,
                                                    unclosed_tool_name,
                                                    f"{recovery_note}; re-emit the corrected block and reuse any draft tokens",
                                                    draft_sources=extract_closed_cdata_drafts(
                                                        recovered_block.body,
                                                        syntax_version=native_grammar_syntax_version,
                                                        include_unframed_unicode=native_cdata_is_unicode,
                                                        declared_fields=native_tool_fields.get(unclosed_tool_name, set()),
                                                    ),
                                                    parent_tab_id=target_tab_id,
                                                    unclosed_block=False,
                                                    error_stage="Recovery",
                                                )
                                                pending_stream_switch_preserve_tool_state = True
                                            except NativeGrammarFeedbackLimitExceeded:
                                                # The terminal stream tail emits one
                                                # client-visible budget exhaustion error.
                                                pass
                                            except Exception as recovery_error:
                                                log_to_file(
                                                    f"[Bridge] Attached CDATA recovery failed for "
                                                    f"{unclosed_tool_name}: {recovery_error}; "
                                                    f"{_stream_provenance(job_id)}"
                                                )

                                    if not recovery_applied:
                                        log_to_file(
                                            f"[Bridge] Detected unclosed native tool {unclosed_tool_name}; "
                                            f"{_stream_provenance(job_id)}; "
                                            f"queueing correction for Tab {feedback_tab_id}."
                                        )
                                        try:
                                            pending_stream_switch = await enqueue_native_grammar_feedback(
                                                stream_client,
                                                feedback_tab_id,
                                                unclosed_tool_name,
                                                "native tool block missing a standalone "
                                                f"{native_tool_close_marker} closing line; add one standalone "
                                                f"{native_tool_close_marker} line",
                                                draft_sources=extract_closed_cdata_drafts(
                                                    unclosed_body,
                                                    include_incomplete=has_unclosed_native_cdata(
                                                        unclosed_body
                                                    ),
                                                    syntax_version=native_grammar_syntax_version,
                                                    include_unframed_unicode=native_cdata_is_unicode,
                                                    declared_fields=native_tool_fields.get(unclosed_tool_name, set()),
                                                ),
                                                parent_tab_id=target_tab_id,
                                                unclosed_block=True,
                                                unclosed_cdata=has_unclosed_native_cdata(unclosed_body),
                                                unclosed_boundary_kind=classify_unclosed_native_tool_boundary(
                                                    unclosed_body,
                                                    profile=native_grammar_profile,
                                                ),
                                            )
                                            pending_stream_switch_preserve_tool_state = True
                                        except NativeGrammarFeedbackLimitExceeded:
                                            # The terminal stream tail emits one
                                            # client-visible budget exhaustion error.
                                            pass
                                        except Exception as feedback_error:
                                            log_to_file(
                                                f"[Bridge] Failed to queue unclosed native tool feedback: {feedback_error}; "
                                                f"{_stream_provenance(job_id)}"
                                            )

                                if pending_stream_switch:
                                    source_job_id = job_id
                                    source_tab_id = target_tab_id
                                    log_to_file(
                                        f"[Bridge] Stream DONE for {source_job_id}, releasing source before "
                                        f"deferred switch to {pending_stream_switch}"
                                    )
                                    # Deferred continuations are queued through the same worker FIFO.
                                    # The replacement cannot be claimed while the terminal source task
                                    # still owns current_task_payload. ACK the exact source task before
                                    # changing job_id or the routing tab; complete_stream_task() fences
                                    # this against late events clearing a newer assignment.
                                    await _ack_stream_completion(
                                        stream_client,
                                        source_job_id,
                                        source_tab_id,
                                    )
                                    preserve_tool_state = pending_stream_switch_preserve_tool_state
                                    job_id = pending_stream_switch
                                    if pending_stream_switch_tab_id is not None:
                                        # This is a routing/state transition,
                                        # not merely a poll-target change:
                                        # update both owners atomically before
                                        # any replacement parser recovery runs.
                                        target_tab_id = pending_stream_switch_tab_id
                                        # Recovery/grammar feedback after a
                                        # context rotation belongs to the
                                        # replacement tab.  Keeping the
                                        # original feedback_tab_id routes an
                                        # undeclared/native recovery block to
                                        # the retired tab and turns the next
                                        # parser continuation into a 404.
                                        feedback_tab_id = pending_stream_switch_tab_id
                                        log_to_file(f"[Bridge] Context rotation active on replacement Tab {target_tab_id}")
                                    pending_stream_switch_tab_id = None
                                    pending_stream_switch = None
                                    pending_stream_switch_preserve_tool_state = False
                                    offset = 0
                                    cumulative_buffer = ""
                                    sent_position = 0
                                    processed_tool_positions = {}
                                    grace_native_tool_positions = set()
                                    in_think_block = False
                                    in_checkpoint_block = False
                                    pending_checkpoint_intent = ""
                                    checkpoint_closed = False
                                    is_fallback_thinking = False
                                    if not preserve_tool_state:
                                        current_tool_index = 0
                                        emitted_tool_calls = False
                                    last_end_scan_pos = 0
                                    continue # Skip yielding [DONE] and start polling the new stream

                                # Normal chat jobs are enqueued with submit_enabled=False,
                                # so stream sync has no harvest call that would clear the
                                # worker's current_task_payload. A task-id guarded ACK
                                # prevents completed work from stranding the worker while
                                # refusing to clear a newer assignment.
                                await _ack_stream_completion(
                                    stream_client,
                                    job_id,
                                    target_tab_id,
                                )

                                if grammar_feedback_limit_error is not None:
                                    # The provider's rejected tool-shaped text must not
                                    # fall through as assistant prose once the bounded
                                    # correction path has been exhausted.
                                    if sent_position < len(cumulative_buffer):
                                        log_to_file(
                                            "[Bridge] Suppressed remaining native grammar candidate "
                                            "after feedback budget exhaustion; "
                                            f"{_stream_provenance(job_id)}"
                                        )
                                    cumulative_buffer = ""
                                    sent_position = 0
                                    chunk = {
                                        "id": request_id,
                                        "object": "chat.completion.chunk",
                                        "created": int(time.time()),
                                        "model": model,
                                        "choices": [{
                                            "index": 0,
                                            "delta": {
                                                "content": f"\n\n[System Error] {grammar_feedback_limit_error}",
                                            },
                                            "finish_reason": None,
                                        }],
                                    }
                                    yield f"data: {json.dumps(chunk)}\n\n"
                                # Flush any remaining buffered characters (e.g., trailing ':') before closing
                                elif sent_position < len(cumulative_buffer):
                                    leftover = cumulative_buffer[sent_position:]
                                    if leftover:
                                        chunk = {
                                            "id": request_id, "object": "chat.completion.chunk", 
                                            "created": int(time.time()), "model": model,
                                            "choices": [{"index": 0, "delta": {"content": leftover}, "finish_reason": None}]
                                        }
                                        yield f"data: {json.dumps(chunk)}\n\n"
                        
                                if pending_checkpoint_intent.strip():
                                    if not checkpoint_closed:
                                        log_to_file(
                                            f"[Bridge] Unclosed {native_checkpoint_open_marker} detected! "
                                            f"{_stream_provenance(job_id)}; "
                                            "Returning verbatim text."
                                        )
                                        chunk = {
                                            "id": request_id, "object": "chat.completion.chunk", 
                                            "created": int(time.time()), "model": model,
                                            "choices": [{"index": 0, "delta": {"content": pending_checkpoint_intent}, "finish_reason": None}]
                                        }
                                        yield f"data: {json.dumps(chunk)}\n\n"
                                    else:
                                        intent_text = pending_checkpoint_intent.strip()
                                        bridge_settings = get_bridge_settings()
                                        try:
                                            schedule_qa_checkpoint(intent_text)
                                        except Exception as e:
                                            log_to_file(f"[Bridge] Failed to dispatch QA task: {e}")

                                # Executable unclosed tool blocks are detected above and
                                # continued through enqueue_native_grammar_feedback(),
                                # which gives the browser a real task identity.  Do not
                                # create a raw post-DONE injection here: it has no task
                                # lifecycle, and inert example/prose markers must never
                                # become follow-up browser work.
                        
                                finished_job_ids.add(job_id)
                                log_to_file(f"[Bridge] Stream DONE for {job_id}")
                                chunk = {
                                    "id": request_id, "object": "chat.completion.chunk", 
                                    "created": int(time.time()), "model": model,
                                    "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if emitted_tool_calls else "stop"}]
                                }
                                yield f"data: {json.dumps(chunk)}\n\n"
                                yield "data: [DONE]\n\n"
                        
                                # Auto cleanup
                                asyncio.create_task(cleanup_job(job_id))
                                return
                
                        if deferred_batch_call_ids:
                            log_to_file(
                                f"[Bridge] Deferred MCP tool boundary for {job_id}: "
                                f"calls={','.join(deferred_batch_call_ids)} "
                                f"resume_offset={int(next_offset)}"
                            )
                            terminal_chunk = {
                                "id": request_id,
                                "object": "chat.completion.chunk",
                                "created": int(time.time()),
                                "model": model,
                                "choices": [{
                                    "index": 0,
                                    "delta": {},
                                    "finish_reason": "tool_calls",
                                }],
                            }
                            yield f"data: {json.dumps(terminal_chunk)}\n\n"
                            yield "data: [DONE]\n\n"
                            return

                        retry_expiry = retry_lease_expiry_reason(retry_lease, now)
                        if retry_expiry is not None:
                            for terminal_chunk in await terminate_stalled_stream(
                                retry_expiry
                            ):
                                yield terminal_chunk
                            return
                        elif (
                            missing_stream_since is not None
                            and now - missing_stream_since >= STREAM_MISSING_TIMEOUT_SECONDS
                        ):
                            if last_known_job_status in _ACTIVE_JOB_STATUSES:
                                if not missing_stream_warning_logged:
                                    log_to_file(
                                        f"[Bridge] Job {job_id}: stream is still missing, but swarm status is "
                                        f"{last_known_job_status}; preserving the active worker task until the "
                                        "configured provider response deadline."
                                    )
                                    missing_stream_warning_logged = True
                            elif last_known_job_status is None:
                                # Do not turn an unavailable status probe into
                                # destructive cleanup. The next status poll can
                                # distinguish an assigned worker from a missing
                                # job/tab. Keep the original missing-stream
                                # timestamp so the configured provider response
                                # deadline still remains effective.
                                if not missing_stream_warning_logged:
                                    log_to_file(
                                        f"[Bridge] Job {job_id}: stream is still missing, but worker status is "
                                        "not yet authoritative; deferring cleanup until the configured "
                                        "provider response deadline."
                                    )
                                    missing_stream_warning_logged = True
                            else:
                                for terminal_chunk in await terminate_stalled_stream(
                                    "Stream was not created before the worker became unavailable"
                                ):
                                    yield terminal_chunk
                                return

                        # An assigned/queued status can coexist with a browser
                        # submit that has not exposed a stream yet. Do not reset
                        # the missing-stream clock in that state: doing so makes
                        # the configured finite response deadline unreachable
                        # and leaves the client SSE open indefinitely.
                        if (
                            retry_lease is None
                            and missing_stream_since is not None
                            and now - missing_stream_since
                            >= response_wait_timeout_seconds
                        ):
                            for terminal_chunk in await terminate_stalled_stream(
                                "Provider stream was not created before the configured response deadline"
                            ):
                                yield terminal_chunk
                            return
                        if (
                            retry_lease is None
                            and now - last_provider_progress_time
                            > response_wait_timeout_seconds
                        ):
                            for terminal_chunk in await terminate_stalled_stream(
                                "Stream made no progress before the worker became available"
                            ):
                                yield terminal_chunk
                            return

                        # Poll status on a monotonic schedule. The old
                        # int(now) % 5 check could miss the window entirely
                        # and kept a missing stream alive forever.
                        if not events and (
                            time.monotonic() - last_status_check_time
                            >= STREAM_STATUS_POLL_INTERVAL_SECONDS
                        ):
                            last_status_check_time = time.monotonic()
                            try:
                                status_res = await stream_client.get(
                                    f"/swarm/jobs/status?job_id={job_id}",
                                    headers={"Authorization": f"Bearer {get_app_token()}"},
                                    timeout=STREAM_HTTP_TIMEOUT_SECONDS,
                                )
                                if status_res.status_code == 404:
                                    last_known_job_status = "missing"
                                    if not stream_has_progress:
                                        if missing_stream_since is None:
                                            missing_stream_since = now
                                        if (
                                            now - missing_stream_since
                                            >= STREAM_MISSING_TIMEOUT_SECONDS
                                        ):
                                            for terminal_chunk in await terminate_stalled_stream(
                                                "Task was cancelled because its worker tab is no longer available"
                                            ):
                                                yield terminal_chunk
                                            return
                                    else:
                                        log_to_file(
                                            f"[Bridge] Job {job_id}: status=missing after stream progress; "
                                            "deferring cleanup to the no-progress lease."
                                        )
                                else:
                                    try:
                                        status_payload = status_res.json()
                                    except Exception:
                                        status_payload = {}
                                    last_known_job_status = (
                                        status_payload.get("status")
                                        if isinstance(status_payload, dict)
                                        else None
                                    )
                                    if last_known_job_status in _ACTIVE_JOB_STATUSES:
                                        if (
                                            missing_stream_since is not None
                                            and not missing_stream_warning_logged
                                        ):
                                            log_to_file(
                                                f"[Bridge] Job {job_id}: swarm status="
                                                f"{last_known_job_status}; keeping the assigned worker alive "
                                                "until the configured provider response deadline."
                                            )
                                            missing_stream_warning_logged = True
                            except Exception as e:
                                log_to_file(f"[Bridge] Status poll error for {job_id}: {e}")

                            
                        offset = next_offset

                    except Exception as poll_err:
                        log_to_file(f"[Bridge] Job {job_id}: Stream poll error: {poll_err}")
                        if (
                            retry_lease is None
                            and time.monotonic() - last_provider_progress_time
                            > response_wait_timeout_seconds
                        ):
                            for terminal_chunk in await terminate_stalled_stream(
                                "Stream polling failed without progress"
                            ):
                                yield terminal_chunk
                            return
                        next_stream_poll_delay = min(
                            1.0,
                            max(STREAM_IDLE_POLL_INTERVAL_SECONDS, next_stream_poll_delay * 2 or 0.1),
                        )
                
        if stream:
            return StreamingResponse(
                sse_generator(is_streaming=True),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache, no-transform",
                    "X-Accel-Buffering": "no",
                },
            )
        else:
            # THE ULTIMATE HYBRID NON-STREAM WRAPPER
            async def wait_for_harvest():
                error_msg = None
        
                # 1. Probe the Stream Generator (Error and Timeout Propagation)
                async for sse_message in sse_generator(is_streaming=False):
                    if sse_message.strip() == "data: [DONE]":
                        break
                
                    if sse_message.startswith("data: "):
                        try:
                            chunk = json.loads(sse_message[6:])
                            if "error" in chunk:
                                 error_msg = chunk["error"]
                                 break
                        except:
                            pass
        
                # Fail Fast if the stream reported an early error
                if error_msg:
                     log_to_file(f"[Bridge] Non-stream aborted due to early stream error: {error_msg}")
                     return JSONResponse(
                         status_code=500, 
                         content={"error": {"message": f"Browser AI failed: {error_msg}"}}
                     )

                # 2. Collect the Pure Final Harvest via REST
                try:
                    terminal_stream_text = _read_terminal_stream_text(job_id)
                    if terminal_stream_text is not None:
                        # Normal chat completion has a terminal stream but no
                        # external harvest result by design. Reuse the exact
                        # text already consumed by the streaming response.
                        harvest_data = terminal_stream_text
                        result_status = 200
                    else:
                        async with httpx.AsyncClient(base_url=base_url) as rest_client:
                            result_res = await rest_client.get(
                                f"/swarm/external/result?task_id={job_id}",
                                headers={"Authorization": f"Bearer {get_app_token()}"}
                            )
                        result_status = result_res.status_code
                        harvest_data = (
                            result_res.json().get("result", "")
                            if result_status == 200
                            else ""
                        )

                    if result_status == 200:
                    
                            # JSON Repair just in case it's a tool call dump
                            repaired_data = repair_json(harvest_data)
                    
                            # Final output for OpenAI content must be a string
                            if isinstance(repaired_data, dict):
                                # If it's a structured harvest from Swarm, extract just the engine result
                                if "result" in repaired_data:
                                    final_clean_text = str(repaired_data["result"])
                                else:
                                    final_clean_text = json.dumps(repaired_data, ensure_ascii=False)
                            elif isinstance(repaired_data, list):
                                final_clean_text = json.dumps(repaired_data, ensure_ascii=False)
                            else:
                                final_clean_text = str(repaired_data)
                    
                            # Tách tool calls ra khỏi final_clean_text (Non-streaming tool parse)
                            tool_calls = [dict(call) for call in structured_tool_calls_collected]
                            structured_nonstream_signatures = {
                                _tool_call_signature(
                                    call.get("function", {}).get("name", ""),
                                    call.get("function", {}).get("arguments", "{}"),
                                )
                                for call in structured_tool_calls_collected
                            }
                            content_parts = []
                            last_idx = 0
                            current_tool_index = len(tool_calls)
                    
                            bridge_settings = get_bridge_settings()

                            structured_tool_result = None
                            if (
                                not structured_tool_calls_collected
                                and bridge_settings.get("nonstream_tool_call_fallback_enabled", False)
                            ):
                                structured_tool_result = _extract_optional_openai_tool_calls(
                                    final_clean_text,
                                    valid_tool_names=valid_tool_names,
                                )
                                if structured_tool_result is not None:
                                    final_clean_text, tool_calls = structured_tool_result

                            if structured_tool_result is not None:
                                parse_iter = ()
                            elif use_native_grammar:
                                masked_nonstream_text = _mask_closed_think_blocks(
                                    final_clean_text
                                )
                                strict_nonstream_candidate = find_native_compat_tool_block(
                                    masked_nonstream_text,
                                    0,
                                    valid_tool_names,
                                    profile=native_grammar_profile,
                                )
                                standalone_boundary_grace_block = None
                                if strict_nonstream_candidate is not None:
                                    parse_iter = iter_native_tool_blocks(
                                        masked_nonstream_text,
                                        valid_tool_names=valid_tool_names,
                                        profile=native_grammar_profile,
                                    )
                                else:
                                    standalone_boundary_grace_block = (
                                        find_native_standalone_boundary_near_miss_block(
                                            masked_nonstream_text,
                                            valid_tool_names,
                                            profile=native_grammar_profile,
                                        )
                                    )
                                    parse_iter = (
                                        (standalone_boundary_grace_block,)
                                        if standalone_boundary_grace_block is not None
                                        else ()
                                    )
                            else:
                                standalone_boundary_grace_block = None
                                parse_iter = re.finditer(r'<?call:([\w\-]+)[^>]*?>([\s\S]*?)<\/call(?:[:\w\-]+)?>', final_clean_text)
                        
                            pending_client_delegation = False
                            hub_registered_for_delegation = False
                            for match in parse_iter:
                                if use_native_grammar:
                                    match_start = match.start
                                    match_end = match.end
                                else:
                                    match_start = match.start()
                                    match_end = match.end()

                                # Keep the ordered-pair latch across prose in the
                                # non-stream parser as well; the next executable
                                # tool block is the only consumer.
                                interstitial_text = final_clean_text[last_idx:match_start]
                                content_parts.append(interstitial_text)
                                if use_native_grammar:
                                    tool_name = match.tool_name
                                    try:
                                        tool_args = _parse_tool_block_payload(
                                            match.body.strip(),
                                            syntax_version=native_grammar_syntax_version,
                                            allow_batch=use_native_grammar_batch,
                                        )
                                    except NativeGrammarError as grammar_error:
                                        error_text = (
                                            f"[System Error] {grammar_error}. "
                                            "The tool was not executed; correct the native block and retry."
                                        )
                                        log_to_file(
                                            f"[Bridge] Rejected native tool block: {grammar_error}; "
                                            f"{_stream_provenance(job_id)}"
                                        )
                                        # StreamOrchestrator already feeds parser failures back
                                        # through a fresh browser continuation before this final
                                        # non-stream harvest is parsed. Keep this as a defensive
                                        # fallback for a malformed result returned by the engine.
                                        content_parts.append(error_text)
                                        pending_client_delegation = False
                                        last_idx = match_end
                                        continue
                                    except Exception:
                                        tool_args = "{}"
                                else:
                                    tool_name = match.group(1)
                                    tool_args = repair_json(match.group(2).strip())

                                draft_preview = None
                                schema_error = None
                                if use_native_grammar:
                                    tool_args = coerce_native_tool_arguments(
                                        validation_tools,
                                        tool_name,
                                        tool_args,
                                    )
                                    schema_error = validate_tool_arguments(
                                        validation_tools,
                                        tool_name,
                                        tool_args,
                                        phase="shape",
                                    )
                                    if schema_error is None:
                                        try:
                                            draft_preview = draft_store.preview_json(
                                                tool_args,
                                                tool_name=tool_name,
                                                owner_tab_id=feedback_tab_id,
                                                parent_tab_id=target_tab_id,
                                            )
                                        except DraftRecoveryError:
                                            draft_preview = None
                                        if draft_preview is not None:
                                            schema_error = validate_tool_arguments(
                                                validation_tools,
                                                tool_name,
                                                draft_preview.resolved,
                                                phase="resolved",
                                            )
                                if schema_error is not None:
                                    log_to_file(
                                        f"[Bridge] Rejected non-stream native tool arguments at schema stage for "
                                        f"{tool_name}: {schema_error}; {_stream_provenance(job_id)}"
                                    )
                                    content_parts.append(
                                        f"[System Error] Tool schema rejected {tool_name}: {schema_error}."
                                    )
                                    last_idx = match_end
                                    continue

                                try:
                                    if use_native_grammar and draft_preview is not None:
                                        draft_store.commit_preview(draft_preview)
                                        tool_args = draft_preview.output()
                                    else:
                                        tool_args = draft_store.resolve_json(
                                            tool_args,
                                            tool_name=tool_name,
                                            owner_tab_id=feedback_tab_id,
                                            parent_tab_id=target_tab_id,
                                        )
                                except DraftRecoveryError as draft_error:
                                    log_to_file(
                                        f"[Bridge] Non-stream draft recovery failed for {tool_name}: {draft_error}"
                                    )
                                    content_parts.append(
                                        f"[System Error] Draft recovery failed: {draft_error}"
                                    )
                                    last_idx = match_end
                                    continue

                                if _tool_call_signature(tool_name, tool_args) in structured_nonstream_signatures:
                                    log_to_file(
                                        f"[Bridge] Suppressed non-stream text/native duplicate for structured "
                                        f"tool_call {tool_name}; {_stream_provenance(job_id)}"
                                    )
                                    last_idx = match_end
                                    continue

                                if scanner_logical_tool_from_provider_name(tool_name):
                                    pending_stream_switch = await enqueue_scanner_tool_result(
                                        rest_client,
                                        tool_name,
                                        tool_args,
                                    )
                                    pending_stream_switch_tab_id = None
                                    pending_client_delegation = False
                                    last_idx = match_end
                                    continue
                        
                                if tool_name == "set_as_hub":
                                    bridge_settings = get_bridge_settings()
                                    if not bridge_settings.get("native_hub_agent_enabled", True):
                                        log_to_file(
                                            "[Bridge] Rejected set_as_hub because Native Hub-Agent is disabled."
                                        )
                                        pending_stream_switch = await reject_disabled_hub_control(
                                            rest_client
                                        )
                                        pending_stream_switch_tab_id = None
                                        last_idx = match_end
                                        continue
                                    log_to_file(f"[Bridge] Intercepted set_as_hub. Upgrading Tab {target_tab_id} to HUB.")
                                    hub_register_response = await rest_client.post(
                                        "/swarm/register",
                                        json={"tab_id": target_tab_id, "role": "hub"},
                                        headers={"Authorization": f"Bearer {get_app_token()}"}
                                    )
                                    hub_register_response.raise_for_status()
                                    pending_client_delegation = True
                                    hub_registered_for_delegation = True
                                    log_to_file(
                                        f"[Bridge] Armed one-shot client delegation for next tool on Hub {target_tab_id}."
                                    )
                                    last_idx = match_end
                                    continue

                                if tool_name == COMPACT_TOOL_NAME:
                                    bridge_settings = get_bridge_settings()
                                    compact_args = {}
                                    try:
                                        compact_args = json.loads(tool_args or "{}")
                                    except (TypeError, ValueError):
                                        compact_args = {}

                                    summary = compact_args.get("summary") if isinstance(compact_args, dict) else None
                                    reason = compact_args.get("reason", "") if isinstance(compact_args, dict) else ""
                                    if not is_internal_tool_enabled(
                                        COMPACT_TOOL_NAME,
                                        bridge_settings,
                                    ):
                                        release_client_turn_prompt(ctx.conversation_key)
                                        compact_error_text = get_internal_tool_disabled_message(
                                            COMPACT_TOOL_NAME
                                        )
                                        compact_error_job_id = f"compact-error-{str(uuid.uuid4())[:8]}"
                                        compact_error_companion = _build_task_companion_fields(compact_error_job_id)
                                        await rest_client.post(
                                            "/swarm/external/enqueue",
                                            json={
                                                "text": compact_error_text,
                                                "client_job_id": compact_error_job_id,
                                                "tab_id": target_tab_id,
                                                "parent_tab_id": None,
                                                "submit_enabled": False,
                                                **compact_error_companion,
                                            },
                                            headers={"Authorization": f"Bearer {get_app_token()}"},
                                            timeout=30.0,
                                        )
                                        pending_stream_switch = compact_error_job_id
                                        pending_stream_switch_tab_id = None
                                    elif not isinstance(summary, str) or not summary.strip():
                                        release_client_turn_prompt(ctx.conversation_key)
                                        compact_error_text = (
                                            "[System Error]\nbackendos_compact_context requires a non-empty, detailed `summary`. "
                                            "Recreate the summary and call the native tool again."
                                        )
                                        compact_error_job_id = f"compact-error-{str(uuid.uuid4())[:8]}"
                                        compact_error_companion = _build_task_companion_fields(compact_error_job_id)
                                        await rest_client.post(
                                            "/swarm/external/enqueue",
                                            json={
                                                "text": compact_error_text,
                                                "client_job_id": compact_error_job_id,
                                                "tab_id": target_tab_id,
                                                "parent_tab_id": None,
                                                "submit_enabled": False,
                                                **compact_error_companion,
                                            },
                                            headers={"Authorization": f"Bearer {get_app_token()}"},
                                            timeout=30.0,
                                        )
                                        pending_stream_switch = compact_error_job_id
                                        pending_stream_switch_tab_id = None
                                    else:
                                        try:
                                            compact_job_id, new_tab_id = await prepare_context_rotation(
                                                rest_client,
                                                target_tab_id,
                                                summary,
                                                reason,
                                            )
                                            pending_stream_switch = compact_job_id
                                            pending_stream_switch_tab_id = int(new_tab_id)
                                        except Exception as compact_error:
                                            release_client_turn_prompt(ctx.conversation_key)
                                            log_to_file(f"[Bridge] Non-stream context rotation failed: {compact_error}")
                                            compact_error_job_id = f"compact-error-{str(uuid.uuid4())[:8]}"
                                            compact_error_companion = _build_task_companion_fields(compact_error_job_id)
                                            await rest_client.post(
                                                "/swarm/external/enqueue",
                                                json={
                                                    "text": f"[System Error]\nContext rotation failed safely: {compact_error}. Continue in the current tab.",
                                                    "client_job_id": compact_error_job_id,
                                                    "tab_id": target_tab_id,
                                                    "parent_tab_id": None,
                                                    "submit_enabled": False,
                                                    **compact_error_companion,
                                                },
                                                headers={"Authorization": f"Bearer {get_app_token()}"},
                                                timeout=30.0,
                                            )
                                            pending_stream_switch = compact_error_job_id
                                            pending_stream_switch_tab_id = None

                                    last_idx = match_end
                                    continue
                            
                                is_native_worker_call = tool_name == "launch_as_worker"
                                is_client_delegation = pending_client_delegation and tool_name not in {
                                    "set_as_hub",
                                    "launch_as_worker",
                                    "swarmExternalHarvest",
                                }
                                if is_native_worker_call or is_client_delegation:
                                    pending_client_delegation = False
                                    bridge_settings = get_bridge_settings()
                                    if is_native_worker_call and not bridge_settings.get("native_sub_agent_enabled", False):
                                        log_to_file(
                                            f"[Bridge] Intercepted {tool_name} (non-stream) but native delegation is DISABLED in settings."
                                        )
                                        content_parts.append(
                                            "\n\n[System Error]\nNative delegation is currently DISABLED in the Swarm Dashboard. "
                                            "Do not attempt delegation again."
                                        )
                                        last_idx = match_end
                                        continue
                                
                                    # Parse args early
                                    ns_args = {}
                                    try:
                                        ns_args = json.loads(tool_args)
                                    except:
                                        pass
                                    if is_client_delegation:
                                        ns_task_prompt = _build_client_delegation_task(tool_name, tool_args)
                                        ns_reuse_tab_id = None
                                    else:
                                        ns_task_prompt = ns_args.get("task", str(tool_args))
                                        ns_reuse_tab_id = ns_args.get("tab_id", None)
                            
                                    # Fallback: Extract tab_id via regex if JSON failed
                                    if ns_reuse_tab_id is None:
                                        tab_id_match = re.search(r'"tab_id"\s*:\s*(\d+)', str(tool_args))
                                        if tab_id_match:
                                            ns_reuse_tab_id = int(tab_id_match.group(1))
                                            log_to_file(f"[Bridge] Fallback regex extracted ns_reuse_tab_id: {ns_reuse_tab_id}")
                                    
                                    ns_close_after_harvest = (
                                        ns_args.get("close_after_harvest") is True
                                        if not is_client_delegation and isinstance(ns_args, dict)
                                        else False
                                    )
                            
                                    if ns_reuse_tab_id is not None:
                                        try:
                                            ns_reuse_tab_id = int(ns_reuse_tab_id)
                                        except (ValueError, TypeError):
                                            ns_reuse_tab_id = None
                            
                                    log_to_file(
                                        f"[Bridge] Intercepted {tool_name} in non-stream. reuse_tab={ns_reuse_tab_id} "
                                        f"close_after_harvest={ns_close_after_harvest} "
                                        f"client_delegation={is_client_delegation}"
                                    )
                            
                                    async def provision_and_enqueue_ns(
                                        hub_id, _task_prompt, _reuse_tab_id, _close_after_harvest, _sub_job_id,
                                        _hub_already_registered,
                                    ):
                                        try:
                                            async with httpx.AsyncClient(base_url=base_url) as bg_client:
                                                if not _hub_already_registered:
                                                    await bg_client.post(
                                                        "/swarm/register",
                                                        json={"tab_id": hub_id, "role": "hub"},
                                                        headers={"Authorization": f"Bearer {get_app_token()}"}
                                                    )
                                        
                                                bridge_settings = get_bridge_settings()
                                                host_driver = get_host_driver_for_tab(
                                                    hub_id,
                                                    settings=bridge_settings,
                                                )

                                                # Reuse only within the hub's physical host.
                                                if _reuse_tab_id:
                                                    if not host_driver.owns_registered_tab(_reuse_tab_id):
                                                        raise RuntimeError(
                                                            f"cross-host or unregistered worker reuse rejected: "
                                                            f"hub={hub_id} worker={_reuse_tab_id} "
                                                            f"host={host_driver.name}"
                                                        )
                                                    new_worker_id = _reuse_tab_id
                                                    log_to_file(f"[Bridge] Reusing existing Worker Tab {new_worker_id} (non-stream)")
                                                else:
                                                    new_worker_id = await host_driver.provision_worker(
                                                        bg_client,
                                                        role="backend-os-browser",
                                                        enable_stream_sync=False,
                                                        provider=bridge_settings.get("preferred_provider", "deepseek")
                                                    )
                                        
                                                if new_worker_id:
                                                    log_to_file(f"[Bridge] Worker tab {new_worker_id} ready. Enqueueing task...")
                                            
                                                    # Build worker-specific system prompt: same 3rd-party tools but NO set_as_hub/launch_as_worker (prevent recursion)
                                                    worker_tool_guidance = build_tool_guidance(
                                                        tools,
                                                        include_swarm_tools=False,
                                                        include_qa_checkpoint=False,
                                                        settings=grammar_settings,
                                                    )
                                                    worker_system_context = f"[USER-DEFINED PERSONA & BEHAVIOR]\n{system_msg}" if system_msg else ""
                                            
                                                    full_harvest_instruction = build_worker_handoff_instruction(
                                                        _sub_job_id,
                                                        use_native_grammar,
                                                        close_after_harvest=_close_after_harvest,
                                                        syntax_version=native_grammar_syntax_version,
                                                    )
                                            
                                                    if _reuse_tab_id:
                                                        augmented_prompt = f"[TURN INPUT]\n{_task_prompt}\n\n{full_harvest_instruction}"
                                                    else:
                                                        augmented_prompt = f"{worker_system_context}{worker_tool_guidance}\n\n[TURN INPUT]\n{_task_prompt}\n\n{full_harvest_instruction}"
                                            
                                                    enqueue_payload = {
                                                        "text": augmented_prompt,
                                                        "client_job_id": _sub_job_id,
                                                        "tab_id": new_worker_id,
                                                        "parent_tab_id": hub_id,
                                                        "mention_connector": True,
                                                        "connector_name": bridge_settings.get("backendos_connector_display_name", "backend os"),
                                                        # See the stream-mode path: only a validated final
                                                        # swarmExternalHarvest may complete this worker.
                                                        "submit_enabled": True,
                                                        "one_shot": _close_after_harvest
                                                    }
                                                    await bg_client.post(
                                                        "/swarm/external/enqueue",
                                                        json=enqueue_payload,
                                                        headers={"Authorization": f"Bearer {get_app_token()}"},
                                                        timeout=30.0
                                                    )
                                                    log_to_file(f"[Bridge] Task enqueued for worker {new_worker_id}.")
                                                else:
                                                    log_to_file(f"[Bridge] Failed to provision worker tab.")
                                        except Exception as e:
                                            log_to_file(f"[Bridge] Background spawn worker error: {e}")

                                    sub_job_id = f"sub-{str(uuid.uuid4())[:8]}" # generated early so we can respond
                                    asyncio.create_task(
                                        provision_and_enqueue_ns(
                                            target_tab_id, ns_task_prompt, ns_reuse_tab_id, ns_close_after_harvest,
                                            sub_job_id, hub_registered_for_delegation,
                                        )
                                    )
                            
                                    fake_msg = f"\n[SWARM KERNEL: Worker task dispatched successfully. To read the final result later, read the file: .gpt-agent/swarm/handoffs/worker_{sub_job_id}.md]\n"
                                    content_parts.append(fake_msg)
                                    last_idx = match_end
                                    continue
                            
                                emitted_call_id = _register_emitted_client_tool(
                                    job_id,
                                    tool_name,
                                    tool_args,
                                    direct_tab_id=(
                                        target_tab_id
                                        if getattr(ctx, "route_mode", None) == "electron"
                                        else None
                                    ),
                                    standalone_boundary_grace=(
                                        standalone_boundary_grace_block is not None
                                        and match is standalone_boundary_grace_block
                                    ),
                                )
                                tool_calls.append({
                                    "index": current_tool_index,
                                    "id": emitted_call_id,
                                    "type": "function",
                                    "function": {"name": tool_name, "arguments": tool_args}
                                })
                                current_tool_index += 1
                                last_idx = match_end
                    
                            content_parts.append(final_clean_text[last_idx:])
                            cleaned_content = "".join(content_parts).strip() or None
                    
                            log_to_file(f"[Bridge] Non-stream harvest success. Length: {len(final_clean_text)}. Extracted {len(tool_calls)} tools.")
                    
                            message_obj = {"role": "assistant", "content": cleaned_content}
                            if tool_calls:
                                message_obj["tool_calls"] = tool_calls
                                finish_reason = "tool_calls"
                            else:
                                finish_reason = "stop"
                    
                            return {
                                "id": request_id, 
                                "object": "chat.completion", 
                                "created": int(time.time()),
                                "model": model,
                                "choices": [{
                                    "index": 0, 
                                    "message": message_obj, 
                                    "finish_reason": finish_reason
                                }]
                            }
                    else:
                            err_txt = result_res.text
                            log_to_file(f"[Bridge] Non-stream harvest failed: HTTP {result_res.status_code} - {err_txt}")
                            return JSONResponse(
                                status_code=500, 
                                content={"error": {"message": "Harvest Result Sync Failed. Tab might have crashed."}}
                            )
                except Exception as e:
                     log_to_file(f"[Bridge] Non-stream harvest fetch error: {str(e)}")
                     return JSONResponse(
                         status_code=500, 
                         content={"error": {"message": f"Harvest Fetch Error: {str(e)}"}}
                     )

            return await wait_for_harvest()


async def cleanup_job(job_id: str):
            await asyncio.sleep(60)
            finished_job_ids.discard(job_id)
