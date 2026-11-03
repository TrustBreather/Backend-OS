import os
import re
import uuid
import asyncio
import time
import threading
import httpx
from typing import Any, Optional
from bridge_core.auth import get_app_token, get_base_url
from bridge_core.logger import log_to_file
from bridge_core.pipeline.worker_handoff import build_worker_handoff_instruction
from bridge_core.pipeline.worker_handoff import extract_terminal_harvest
from bridge_core.prompt_formatter import build_tool_guidance
from bridge_core.native_grammar_profiles import resolve_native_grammar_profile
from bridge_core.settings_manager import get_bridge_settings
from bridge_core.qa_tools import (
    ensure_qa_job_context,
    execute_qa_internal_tool,
    extract_qa_tool_calls,
    get_qa_internal_tools,
)
from bridge_core.qa_gate import (
    bind_qa_job,
    cancel_checkpoint,
    cancel_unbound_checkpoint,
    complete_qa_job,
    parse_qa_verdict,
)
from bridge_core.utils import extract_fallback_model_from_plugin, validate_safe_url

HANDOFFS_DIR = os.path.join(".gpt-agent", "swarm", "handoffs")
os.makedirs(HANDOFFS_DIR, exist_ok=True)

# Browser-backed QA has no /v1/chat/completions request of its own. Keep one
# backend-owned monitor per root QA job so its external stream can round-trip
# internal tool calls without involving the client or MCP transport.
_qa_stream_monitors: dict[str, asyncio.Task] = {}
_qa_dispatch_claims: dict[int, str] = {}
_qa_dispatch_claim_lock = threading.RLock()
QA_RESULT_MAX_BYTES = 1024 * 1024


def _configured_checkpoint_marker() -> str:
    """Return the active native checkpoint opener for QA feedback text."""

    try:
        settings = get_bridge_settings()
        if not settings.get("use_native_grammar_protocol", False):
            return ":::checkpoint"
        return resolve_native_grammar_profile(
            settings.get("native_grammar_syntax_version")
        ).checkpoint_open_marker
    except Exception:
        # Feedback must remain available if settings are temporarily unreadable.
        return ":::checkpoint"
QA_CONTINUATION_MAX_BYTES = 3_500_000
QA_STREAM_NO_PROGRESS_TIMEOUT_SECONDS = 120.0
QA_STREAM_MISSING_TIMEOUT_SECONDS = 30.0


def _build_qa_continuation_prompt(
    result_sections: list[str],
    close_after_harvest: bool,
) -> str:
    """Build a neutral continuation anchored to the tab's original intent."""

    close_literal = "true" if close_after_harvest else "false"
    final_handoff = (
        "After verification, submit exactly one final swarmExternalHarvest "
        f"with the original job_id and close_after_harvest={close_literal}."
    )
    if not result_sections:
        return (
            "[CHECKPOINT CONTINUATION]\n"
            "The response contained no valid work-tool call or final handoff. "
            "Continue from the original checkpoint intent.\n"
            + final_handoff
        )

    return (
        "\n\n".join(result_sections)
        + "\n\n"
        + final_handoff
    )


def _default_backend_port() -> int:
    try:
        return int(os.getenv("PORT", "3210"))
    except (TypeError, ValueError):
        return 3210


def _active_persisted_qa_job(parent_tab_id: int) -> Optional[str]:
    """Return an unfinished root QA job for a parent tab, if one exists."""

    from swarm_engine import swarm_engine as engine

    parent_tab_id = int(parent_tab_id)
    with engine.lock:
        for raw_job_id, metadata in getattr(engine, "external_job_metadata", {}).items():
            if not isinstance(metadata, dict):
                continue
            job_id = str(raw_job_id)
            if not job_id.startswith("qa_tab_"):
                continue
            if metadata.get("qa_root_job_id", job_id) != job_id:
                continue
            # A failed stream is already reported to the parent and its worker
            # is being retired. It must not block a later checkpoint forever.
            if metadata.get("qa_stream_failed"):
                continue
            if job_id in getattr(engine, "external_results", {}):
                continue
            raw_parent = engine.external_parent_tabs.get(job_id)
            if raw_parent is None:
                raw_parent = metadata.get("qa_parent_tab_id")
            try:
                if int(raw_parent) == parent_tab_id:
                    return job_id
            except (TypeError, ValueError):
                continue
    return None


def _find_reusable_qa_worker(
    provider: str,
    route_mode: str = "extension",
    host_driver: Any = None,
) -> Optional[int]:
    """Return an idle QA worker for explicit reuse policy, if one exists."""

    from bridge_core.hosts import get_host_driver
    from swarm_engine import swarm_engine as engine

    provider = str(provider or "").strip().lower()
    route_mode = str(route_mode or "extension").strip().lower()
    if host_driver is None:
        host_driver = get_host_driver(route_mode)
    with engine.lock:
        candidates = []
        for tab in engine.tabs.values():
            if tab.role != "qa_worker" or tab.status != "idle":
                continue
            if tab.current_task_payload is not None:
                continue
            if time.time() - float(tab.last_seen or 0) > 120.0:
                continue
            tab_provider = str(getattr(tab, "provider", "") or "").strip().lower()
            if provider and tab_provider and tab_provider != provider:
                continue
            registration_kind = str(getattr(tab, "registration_kind", "") or "").strip().lower()
            if not host_driver.owns_registration_kind(registration_kind):
                continue
            candidates.append(tab)
        if not candidates:
            return None
        return int(min(candidates, key=lambda item: item.last_seen).tab_id)


def _claim_qa_dispatch(parent_tab_id: int) -> tuple[Optional[str], Optional[str]]:
    """Atomically claim one QA dispatch for a parent tab.

    The claim is taken before the first await in ``_dispatch_qa_task``. This
    closes the race where several client turns emit checkpoint tasks before
    the first provisioned worker has registered or persisted its metadata.
    """

    parent_tab_id = int(parent_tab_id)
    with _qa_dispatch_claim_lock:
        claimed = _qa_dispatch_claims.get(parent_tab_id)
        if claimed:
            return None, claimed

        persisted = _active_persisted_qa_job(parent_tab_id)
        if persisted:
            return None, persisted

        job_id = f"qa_tab_{parent_tab_id}_{str(uuid.uuid4())[:8]}"
        _qa_dispatch_claims[parent_tab_id] = job_id
        return job_id, None


def _release_qa_dispatch_claim(job_id: str) -> None:
    """Release the in-flight claim associated with a QA root job."""

    if not job_id:
        return
    with _qa_dispatch_claim_lock:
        for parent_tab_id, claimed_job_id in list(_qa_dispatch_claims.items()):
            if claimed_job_id == str(job_id):
                _qa_dispatch_claims.pop(parent_tab_id, None)


def _forget_qa_job_metadata(root_job_id: str) -> None:
    """Remove failed QA root/continuation transport metadata."""

    from swarm_engine import swarm_engine as engine

    with engine.lock:
        for raw_job_id, metadata in list(
            getattr(engine, "external_job_metadata", {}).items()
        ):
            if raw_job_id == root_job_id or (
                isinstance(metadata, dict)
                and metadata.get("qa_root_job_id") == root_job_id
            ):
                engine.external_job_metadata.pop(raw_job_id, None)
                engine.external_parent_tabs.pop(raw_job_id, None)
                engine.external_callbacks.pop(raw_job_id, None)
                engine.external_webhook_secrets.pop(raw_job_id, None)
        engine.save_state()


def _qa_report_is_pass(report_content: str) -> bool:
    """Compatibility fallback: use the backend parser, never prompt text hints."""

    return parse_qa_verdict(report_content) == "PASS"


def _bound_utf8_text(value: str, max_bytes: int) -> str:
    """Bound UTF-8 payload size while preserving both context edges."""

    if not isinstance(value, str):
        value = str(value)
    encoded = value.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return value

    marker = (
        "\n\n[BackendOS QA RESULT COMPACTED: content exceeded the continuation "
        "payload budget; use fs_read start_line/end_line to inspect another range.]\n\n"
    ).encode("utf-8")
    available = max(1, max_bytes - len(marker))
    head_bytes = int(available * 0.72)
    tail_bytes = available - head_bytes
    head = encoded[:head_bytes].decode("utf-8", errors="ignore")
    tail = encoded[-tail_bytes:].decode("utf-8", errors="ignore")
    return head + marker.decode("utf-8") + tail


QA_SYSTEM_PROMPT = """[QA REVIEW — BACKENDOS CONTROL]

[MAIN LLM CHECKPOINT INTENT — AUTHORITATIVE SCOPE]
{intent}
[END MAIN LLM CHECKPOINT INTENT]

Scope rules:
- BackendOS safety, tool, syntax, evidence, and handoff rules are immutable.
- Obey every explicit intent limit (tool, file, count, or scope); do not broaden it.
- If no limit is given, use the smallest listed-tool set that proves the intent.

Work rules:
- Use only BackendOS tools: run_command, fs_list, fs_read, fs_search.
- Make one work call, wait for its result, then decide the next call. Batch only when the intent permits it.
- Every call must serve the intent. Do not use client tools, delegation, or subagents.

Review and report:
- Explore, investigate only relevant dependencies, and review supported bugs/security/edge cases.
- Final report must match the intent and start with exactly [PASS], [FAIL], or [BLOCKED].
- Never emit bare [PASS]. A PASS report must contain these labels: Intent checked:, Evidence:, Findings:, Conclusion:.
- [FAIL] needs concrete bug, cause, and affected file. Missing evidence/tool failure is [BLOCKED], never [PASS].
"""

QA_REUSE_PROMPT = """[QA CONTINUATION — EXISTING QA TAB]
This tab already has the BackendOS QA contract and internal tool schema. Start a new independent review; do not reuse prior task facts or results.

[MAIN LLM CHECKPOINT INTENT — AUTHORITATIVE SCOPE]
{intent}
[END MAIN LLM CHECKPOINT INTENT]

Use only the existing BackendOS tools. Obey explicit intent limits, make one work call and wait for its result, and report only evidence for this intent. Final output starts with exactly [PASS], [FAIL], or [BLOCKED]; PASS is never bare and must include Intent checked, Evidence, Findings, Conclusion. Missing evidence is [BLOCKED].
"""

def build_qa_worker_prompt(
    intent_text: str,
    job_id: str,
    tools: Optional[list[dict[str, Any]]] = None,
    use_native_grammar: Optional[bool] = None,
    include_handoff: bool = True,
    close_after_harvest: bool = True,
    reuse_context: bool = False,
) -> str:
    """Build a QA prompt; reuse an existing tab's contract when requested."""
    from bridge_core.settings_manager import get_bridge_settings

    # Keep QA guidance and its handoff marker on one settings snapshot.  A
    # Dashboard write between two independent reads must not produce a prompt
    # for one grammar profile and a handoff for another.
    bridge_settings = get_bridge_settings()
    native_grammar_syntax_version = bridge_settings.get(
        "native_grammar_syntax_version"
    )
    if use_native_grammar is None:
        use_native_grammar = bool(bridge_settings.get("use_native_grammar_protocol", False))

    tool_guidance = ""
    if not reuse_context:
        tool_guidance = build_tool_guidance(
            get_qa_internal_tools(),
            include_swarm_tools=False,
            # The exact job-scoped handoff is appended below. Do not prepend the
            # generic placeholder handoff from tool guidance.
            include_worker_handoff=False,
            include_qa_checkpoint=False,
            settings=bridge_settings,
        )

    handoff = (
        build_worker_handoff_instruction(
            job_id,
            use_native_grammar,
            close_after_harvest=close_after_harvest,
            syntax_version=native_grammar_syntax_version,
        )
        if include_handoff
        else ""
    )
    system_prompt = (
        QA_REUSE_PROMPT if reuse_context else QA_SYSTEM_PROMPT
    ).format(intent=intent_text)
    return (
        system_prompt
        + tool_guidance
        + ("\n\n" + handoff if handoff else "")
    )


async def _wait_for_worker_registration(
    client: httpx.AsyncClient,
    tab_id: int,
    app_token: str,
    timeout_seconds: float = 30.0,
) -> bool:
    """Wait until the Extension has registered a newly provisioned tab."""

    deadline = time.monotonic() + max(0.1, float(timeout_seconds))
    while time.monotonic() < deadline:
        try:
            response = await client.get(
                f"/swarm/pending_tasks?tab_id={int(tab_id)}",
                headers={"Authorization": f"Bearer {app_token}"},
                timeout=5.0,
            )
            if response.status_code == 200:
                data = response.json()
                if isinstance(data, dict) and data.get("registered") is True:
                    return True
        except Exception as exc:
            log_to_file(
                f"[Watchdog] QA worker {tab_id} registration probe failed: {exc}"
            )
        await asyncio.sleep(0.25)
    return False


def _qa_stream_text(events: list[dict[str, Any]]) -> str:
    """Reconstruct the latest complete browser-provider snapshot."""

    text = ""
    for event in events:
        if not isinstance(event, dict):
            continue
        kind = event.get("kind")
        if kind in {"snapshot", "done"} and event.get("text"):
            text = str(event["text"])
        elif kind == "delta" and event.get("delta"):
            text += str(event["delta"])
    return text


async def _enqueue_qa_continuation(
    client: httpx.AsyncClient,
    root_job_id: str,
    worker_tab_id: int,
    parent_tab_id: int,
    prompt: str,
    app_token: str,
    close_after_harvest: bool = True,
) -> str:
    """Queue one internal QA continuation and persist its stream identity."""

    from swarm_engine import swarm_engine as engine

    continuation_job_id = f"qa_turn_{uuid.uuid4().hex[:12]}"
    bounded_prompt = _bound_utf8_text(prompt, QA_CONTINUATION_MAX_BYTES)
    payload = {
        "text": bounded_prompt,
        "client_job_id": continuation_job_id,
        "tab_id": int(worker_tab_id),
        "parent_tab_id": int(parent_tab_id),
        # Keep automatic browser HARVEST deferred. The runner owns the
        # terminal root handoff and supplies the original QA job id.
        "one_shot": True,
        "submit_enabled": True,
    }
    response = await client.post(
        "/swarm/external/enqueue",
        json=payload,
        headers={"Authorization": f"Bearer {app_token}"},
        timeout=30.0,
    )
    if response.status_code == 413:
        # Leave additional margin for JSON/header overhead and retry once.
        payload["text"] = _bound_utf8_text(bounded_prompt, 2_000_000)
        log_to_file(
            f"[Watchdog] QA continuation payload was rejected as 413; "
            f"retrying compacted payload bytes={len(payload['text'].encode('utf-8'))}."
        )
        response = await client.post(
            "/swarm/external/enqueue",
            json=payload,
            headers={"Authorization": f"Bearer {app_token}"},
            timeout=30.0,
        )
    response.raise_for_status()

    with engine.lock:
        root_meta = engine.external_job_metadata.get(root_job_id)
        if not isinstance(root_meta, dict):
            raise RuntimeError(f"QA root metadata disappeared for {root_job_id}")
        root_meta.update(
            {
                "qa_root_job_id": root_job_id,
                "qa_stream_job_id": continuation_job_id,
                "qa_worker_tab_id": int(worker_tab_id),
                "qa_parent_tab_id": int(parent_tab_id),
                "qa_close_after_harvest": bool(close_after_harvest),
            }
        )
        engine.external_job_metadata[continuation_job_id] = {
            "one_shot": True,
            "tab_id": int(worker_tab_id),
            "qa_root_job_id": root_job_id,
            "qa_close_after_harvest": bool(close_after_harvest),
        }
        engine.external_parent_tabs[continuation_job_id] = int(parent_tab_id)
        engine.save_state()

    return continuation_job_id


async def _complete_browser_qa_handoff(
    root_job_id: str,
    worker_tab_id: int,
    report: str,
    close_after_harvest: bool,
) -> bool:
    """Commit a browser QA report through the same external-job contract."""

    from swarm_engine import swarm_engine as engine

    with engine.lock:
        result = engine.submit_external_result(
            tab_id=int(worker_tab_id),
            result_text=report,
            job_id=root_job_id,
            allow_close=bool(close_after_harvest),
            terminal_handoff=True,
        )
        should_retire = isinstance(result, tuple) and "KILL" in result

        # Continuation task metadata is only transport state. The root job is
        # the durable QA identity and is the only one sent to the watchdog.
        for raw_job_id, metadata in list(engine.external_job_metadata.items()):
            if raw_job_id == root_job_id or not isinstance(metadata, dict):
                continue
            if metadata.get("qa_root_job_id") == root_job_id:
                engine.external_job_metadata.pop(raw_job_id, None)
                engine.external_parent_tabs.pop(raw_job_id, None)
        engine.save_state()

    retirement = None
    if should_retire:
        try:
            from bridge_core.hosts import get_host_driver_for_tab

            retirement = await get_host_driver_for_tab(
                int(worker_tab_id),
                settings=get_bridge_settings(),
            ).retire_worker(
                tab_id=int(worker_tab_id),
                replacement_tab_id=None,
                reason="qa_harvest",
            )
        except Exception as exc:
            log_to_file(
                f"[Watchdog] QA report accepted but worker retirement failed "
                f"for tab {worker_tab_id}: {exc}"
            )
    if should_retire or retirement is not None:
        with engine.lock:
            result_record = engine.external_results.get(root_job_id)
            if isinstance(result_record, dict):
                if should_retire:
                    result_record["terminal_action"] = "KILL"
                if retirement is not None:
                    result_record["retirement"] = retirement
                engine.save_state()
    return bool(result)


async def _monitor_browser_qa_stream(
    root_job_id: str,
    stream_job_id: str,
    worker_tab_id: int,
    parent_tab_id: int,
    req_port: int,
    request: Any = None,
    close_after_harvest: bool = True,
) -> None:
    """Run the backend-owned tool loop for a browser QA worker.

    This is intentionally separate from ``StreamOrchestrator``. That class
    serves the client-facing ``/v1/chat/completions`` stream, while this loop
    consumes an external worker's side-car stream and writes continuations to
    the exact same worker tab.
    """

    app_token = get_app_token()
    from bridge_core.settings_manager import get_bridge_settings

    native_grammar_syntax_version = get_bridge_settings().get(
        "native_grammar_syntax_version"
    )
    try:
        base_url = get_base_url(int(req_port))
        async with httpx.AsyncClient(base_url=base_url) as client:
            while True:
                offset = 0
                deadline = time.monotonic() + 300.0
                last_progress_time = time.monotonic()
                missing_stream_since = None
                last_status_check_time = 0.0
                terminal_text = ""

                while time.monotonic() < deadline:
                    response = await client.get(
                        f"/swarm/streams/{stream_job_id}?offset={offset}",
                        headers={"Authorization": f"Bearer {app_token}"},
                        timeout=15.0,
                    )
                    response.raise_for_status()
                    data = response.json()
                    events = data.get("events", []) if isinstance(data, dict) else []
                    next_offset = data.get("next_offset", offset) if isinstance(data, dict) else offset
                    stream_summary = data.get("summary") if isinstance(data, dict) else None
                    now = time.monotonic()
                    if events or next_offset != offset:
                        last_progress_time = now
                        missing_stream_since = None
                    elif stream_summary == "Stream not found":
                        if missing_stream_since is None:
                            missing_stream_since = now
                    else:
                        missing_stream_since = None
                    if events:
                        terminal_event = next(
                            (event for event in reversed(events) if event.get("kind") == "done"),
                            None,
                        )
                        if terminal_event is not None:
                            terminal_text = _qa_stream_text(events)
                            break
                    if (
                        missing_stream_since is not None
                        and now - missing_stream_since >= QA_STREAM_MISSING_TIMEOUT_SECONDS
                    ):
                        raise TimeoutError(
                            f"QA stream {stream_job_id} was not created; worker may have disappeared"
                        )
                    if now - last_progress_time >= QA_STREAM_NO_PROGRESS_TIMEOUT_SECONDS:
                        raise TimeoutError(
                            f"QA stream {stream_job_id} made no progress; worker may have disappeared"
                        )
                    if (
                        not events
                        and time.monotonic() - last_status_check_time >= 5.0
                    ):
                        last_status_check_time = time.monotonic()
                        status_response = await client.get(
                            f"/swarm/jobs/status?job_id={stream_job_id}",
                            headers={"Authorization": f"Bearer {app_token}"},
                            timeout=15.0,
                        )
                        if status_response.status_code == 404:
                            raise RuntimeError(
                                f"QA stream {stream_job_id} disappeared from the backend"
                            )
                    offset = next_offset
                    await asyncio.sleep(0.25)

                if not terminal_text:
                    raise TimeoutError(
                        f"QA stream {stream_job_id} did not produce a terminal event"
                    )

                handoff = extract_terminal_harvest(
                    terminal_text,
                    root_job_id,
                    syntax_version=native_grammar_syntax_version,
                )
                if handoff is not None:
                    await _complete_browser_qa_handoff(
                        root_job_id,
                        worker_tab_id,
                        handoff.content,
                        close_after_harvest,
                    )
                    log_to_file(
                        f"[Watchdog] Browser QA job {root_job_id} completed "
                        f"after stream {stream_job_id}."
                    )
                    return

                calls = extract_qa_tool_calls(
                    terminal_text,
                    syntax_version=native_grammar_syntax_version,
                )
                if not calls:
                    continuation_prompt = _build_qa_continuation_prompt(
                        [],
                        close_after_harvest,
                    )
                else:
                    result_sections: list[str] = []
                    for call in calls:
                        tool_name = call.get("name", "")
                        if call.get("error"):
                            result_text = f"[ERROR] {call['error']}"
                        else:
                            try:
                                result_text = await execute_qa_internal_tool(
                                    tool_name,
                                    call.get("args", {}),
                                    request,
                                    job_id=root_job_id,
                                )
                            except Exception as exc:
                                result_text = f"[ERROR] BackendOS internal QA tool failed: {exc}"
                        result_sections.append(
                            f"[Tool result: {tool_name}]\n"
                            f"{_bound_utf8_text(result_text, QA_RESULT_MAX_BYTES)}"
                        )

                    continuation_prompt = _build_qa_continuation_prompt(
                        result_sections,
                        close_after_harvest,
                    )

                if close_after_harvest:
                    stream_job_id = await _enqueue_qa_continuation(
                        client,
                        root_job_id,
                        worker_tab_id,
                        parent_tab_id,
                        continuation_prompt,
                        app_token,
                    )
                else:
                    stream_job_id = await _enqueue_qa_continuation(
                        client,
                        root_job_id,
                        worker_tab_id,
                        parent_tab_id,
                        continuation_prompt,
                        app_token,
                        close_after_harvest=False,
                    )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log_to_file(f"[Watchdog] Browser QA stream {root_job_id} failed: {exc}")
        from swarm_engine import swarm_engine as engine

        _forget_qa_job_metadata(root_job_id)
        _release_qa_dispatch_claim(root_job_id)
        with engine.lock:
            metadata = getattr(engine, "external_job_metadata", {}).get(root_job_id)
            if isinstance(metadata, dict):
                metadata["qa_stream_failed"] = True
                engine.save_state()
            engine.qa_handoffs.append(
                {
                    "job_id": root_job_id,
                    "content": f"[BLOCKED] QA stream did not complete: {exc}",
                }
            )
        if close_after_harvest:
            try:
                from bridge_core.hosts import get_host_driver_for_tab

                await get_host_driver_for_tab(
                    int(worker_tab_id),
                    settings=get_bridge_settings(),
                ).retire_worker(
                    tab_id=int(worker_tab_id),
                    replacement_tab_id=None,
                    reason="qa_stream_failed",
                )
            except Exception as retire_error:
                log_to_file(
                    f"[Watchdog] Failed to retire blocked QA worker tab "
                    f"{worker_tab_id}: {retire_error}"
                )
        else:
            # Reuse mode owns the worker beyond one failed QA turn. Cancel the
            # stranded continuation, leave the tab registered, and let the
            # next checkpoint reuse it instead of silently killing it.
            try:
                from swarm_engine import swarm_engine as engine

                recovery = engine.recover_tab_task(
                    int(worker_tab_id),
                    action="cancel",
                )
                log_to_file(
                    f"[Watchdog] QA stream failed in reuse mode; kept worker "
                    f"{worker_tab_id} alive after recovery={recovery}."
                )
            except Exception as recovery_error:
                log_to_file(
                    f"[Watchdog] Failed to recover reusable QA worker "
                    f"{worker_tab_id}: {recovery_error}"
                )


def _start_qa_stream_monitor(
    root_job_id: str,
    stream_job_id: str,
    worker_tab_id: int,
    parent_tab_id: int,
    req_port: int,
    request: Any = None,
    close_after_harvest: bool = True,
) -> None:
    """Start one monitor and make it restart-safe through persisted metadata."""

    existing = _qa_stream_monitors.get(root_job_id)
    if existing is not None and not existing.done():
        return
    task = asyncio.create_task(
        _monitor_browser_qa_stream(
            root_job_id,
            stream_job_id,
            worker_tab_id,
            parent_tab_id,
            req_port,
            request,
            close_after_harvest,
        )
    )
    _qa_stream_monitors[root_job_id] = task

    def forget_finished_monitor(done_task: asyncio.Task) -> None:
        if _qa_stream_monitors.get(root_job_id) is done_task:
            _qa_stream_monitors.pop(root_job_id, None)

    task.add_done_callback(forget_finished_monitor)


async def _resume_persisted_qa_stream_monitors(req_port: int) -> None:
    """Recover browser QA monitors after BackendOS/watchdog restart."""

    from swarm_engine import swarm_engine as engine

    with engine.lock:
        jobs = []
        for root_job_id, metadata in getattr(engine, "external_job_metadata", {}).items():
            if not str(root_job_id).startswith("qa_tab_") or not isinstance(metadata, dict):
                continue
            if metadata.get("qa_root_job_id", root_job_id) != root_job_id:
                continue
            if metadata.get("qa_stream_failed"):
                continue
            try:
                worker_tab_id = int(metadata.get("qa_worker_tab_id", metadata.get("tab_id")))
                parent_tab_id = int(metadata.get("qa_parent_tab_id", engine.external_parent_tabs.get(root_job_id)))
            except (TypeError, ValueError):
                continue
            stream_job_id = str(metadata.get("qa_stream_job_id", root_job_id))
            jobs.append(
                (
                    str(root_job_id),
                    stream_job_id,
                    worker_tab_id,
                    parent_tab_id,
                    bool(metadata.get("qa_close_after_harvest", True)),
                )
            )

    for (
        root_job_id,
        stream_job_id,
        worker_tab_id,
        parent_tab_id,
        close_after_harvest,
    ) in jobs:
        _start_qa_stream_monitor(
            root_job_id,
            stream_job_id,
            worker_tab_id,
            parent_tab_id,
            req_port,
            close_after_harvest=close_after_harvest,
        )
async def _dispatch_qa_task(
    target_tab_id: int,
    hub_job_id: str,
    intent_text: str,
    tools: Optional[list[dict[str, Any]]] = None,
    req_port: int = 3210,
    request: Any = None,
):
    """
    Called by openai_bridge when the active native checkpoint marker is intercepted.
    Spawns an autonomous QA worker via Swarm API.
    """
    qa_job_id, active_job_id = _claim_qa_dispatch(target_tab_id)
    if qa_job_id is None:
        # A second dispatch may have registered a fresh parent gate before
        # discovering the tab-level QA claim. Remove only that unbound gate;
        # never cancel the already-bound gate for the active QA job.
        cancel_unbound_checkpoint(hub_job_id)
        log_to_file(
            f"[Watchdog] Skipping duplicate QA checkpoint for parent tab "
            f"{target_tab_id}; active job={active_job_id}"
        )
        return

    qa_gate_bound = bind_qa_job(qa_job_id, hub_job_id)
    if not qa_gate_bound:
        # Keep direct/legacy callers functional. The production checkpoint
        # path registers a gate before dispatch; only that path is eligible
        # for next-turn routing. Without a gate, the watchdog's existing
        # pending-injection fallback remains the compatibility behavior.
        log_to_file(
            f"[Watchdog] No exact QA gate for parent job {hub_job_id}; "
            f"dispatching {qa_job_id} with legacy fallback routing."
        )

    new_worker_id: Optional[int] = None
    reused_worker = False
    qa_claim_committed = False
    try:
        from openai_bridge import get_bridge_settings

        app_token = get_app_token()
        ensure_qa_job_context(qa_job_id)
        bridge_settings = get_bridge_settings()
        qa_provider = bridge_settings.get("qa_daemon_provider", "deepseek")
        qa_action = bridge_settings.get("qa_daemon_provider_action", "")
        qa_worker_reuse_enabled = bridge_settings.get("qa_worker_reuse_enabled", False) is True
        close_after_harvest = not qa_worker_reuse_enabled
        
        # Check if this is an API Plugin (Direct execution)
        api_plugin = next((p for p in bridge_settings.get("plugins", []) if p.get("id") == qa_provider), None)
        direct_api = bool(api_plugin and (api_plugin.get("endpoints") or api_plugin.get("execute_endpoint")))
        
        if direct_api:
            log_to_file(f"[Watchdog] Provider '{qa_provider}' is an API Plugin. Using Direct API Call for QA Task {qa_job_id}...")
            augmented_prompt = build_qa_worker_prompt(
                intent_text,
                qa_job_id,
                tools=tools,
                use_native_grammar=bool(bridge_settings.get("use_native_grammar_protocol", False)),
                # Direct API providers receive the report through this function;
                # they must not be instructed to emit a browser-worker harvest call.
                include_handoff=False,
                close_after_harvest=close_after_harvest,
            )
            
            target_url = api_plugin.get("execute_endpoint")
            exec_format = api_plugin.get("execute_format", "generic")
            exec_method = "POST"
            
            if not target_url and "endpoints" in api_plugin:
                if not qa_action or qa_action not in api_plugin["endpoints"]:
                    qa_action = next(iter(api_plugin["endpoints"].keys()), "")
                
                if qa_action in api_plugin["endpoints"]:
                    ep_config = api_plugin["endpoints"][qa_action]
                    target_url = f"{api_plugin.get('base_url', '')}{ep_config.get('path', '')}"
                    exec_format = ep_config.get("format", "generic")
                    exec_method = ep_config.get("method", "POST").upper()
                
            if not target_url:
                log_to_file(f"[Watchdog] Could not resolve endpoint for plugin {qa_provider} action {qa_action}")
                return
            
            fallback_model = extract_fallback_model_from_plugin(api_plugin)
                
            if exec_format == "openai":
                payload = {
                    "model": api_plugin.get("model", fallback_model),
                    "messages": [{"role": "user", "content": augmented_prompt}],
                    "stream": False
                }
            else:
                payload = {"prompt": augmented_prompt}
            
            headers = {"Authorization": f"Bearer {app_token}"}
            
            if not validate_safe_url(target_url, allow_local=True):
                log_to_file(f"[Watchdog] SECURITY WARNING: Blocked SSRF attempt to {target_url}")
                return
            
            async with httpx.AsyncClient() as direct_client:
                try:
                    if exec_format == "openai" and exec_method not in ["GET", "HEAD"]:
                        messages = [{"role": "user", "content": augmented_prompt}]
                        content = ""
                        while True:
                            openai_payload = {
                                "model": api_plugin.get("model", fallback_model),
                                "messages": messages,
                                "tools": get_qa_internal_tools(),
                                "tool_choice": "auto",
                                "stream": False,
                            }
                            res = await direct_client.request(
                                exec_method,
                                target_url,
                                json=openai_payload,
                                headers=headers,
                                timeout=120.0,
                            )
                            if res.status_code != 200:
                                log_to_file(
                                    f"[Watchdog] Direct API Call failed with status "
                                    f"{res.status_code}: {res.text}"
                                )
                                break

                            data = res.json()
                            message = data.get("choices", [{}])[0].get("message", {})
                            if not isinstance(message, dict):
                                content = str(message)
                                break
                            messages.append(message)
                            tool_calls = message.get("tool_calls") or []
                            if not tool_calls:
                                content = str(message.get("content") or "")
                                break

                            for tool_call in tool_calls:
                                function = tool_call.get("function", {})
                                tool_name = function.get("name", "")
                                tool_args = function.get("arguments", "{}")
                                try:
                                    tool_result = await execute_qa_internal_tool(
                                        tool_name,
                                        tool_args,
                                        request,
                                        job_id=qa_job_id,
                                    )
                                except Exception as tool_error:
                                    tool_result = f"[ERROR] {tool_error}"
                                messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": tool_call.get("id", ""),
                                        "content": tool_result,
                                    }
                                )
                    else:
                        if exec_method in ["GET", "HEAD"]:
                            res = await direct_client.request(
                                exec_method,
                                target_url,
                                headers=headers,
                                timeout=120.0,
                            )
                        else:
                            res = await direct_client.request(
                                exec_method,
                                target_url,
                                json=payload,
                                headers=headers,
                                timeout=120.0,
                            )
                        if res.status_code == 200:
                            content = res.text
                        else:
                            content = f"[ERROR] QA provider returned {res.status_code}: {res.text}"

                    from swarm_engine import swarm_engine as engine
                    with engine.lock:
                        engine.qa_handoffs.append({"job_id": qa_job_id, "content": content})
                    qa_claim_committed = True
                    log_to_file(f"[Watchdog] Direct API Call finished. QA report passed to memory.")
                except Exception as ex:
                    log_to_file(f"[Watchdog] Direct API Request error: {ex}")
            return

        # Only browser-backed QA has a physical provider host. Resolve it after
        # the direct-API branch so API plugins remain independent of the tab
        # registry, browser base URL, Electron feature flags, and provisioning.
        from bridge_core.hosts import get_host_driver_for_tab

        host_driver = get_host_driver_for_tab(
            target_tab_id,
            settings=bridge_settings,
        )

        # Browser-backed QA is the only branch that needs the local bridge
        # base URL. Direct API QA must remain independent of request routing.
        base_url = get_base_url(int(req_port))
        async with httpx.AsyncClient(base_url=base_url) as client:
            # 1. Provision a Swarm Worker tab for QA
            if qa_worker_reuse_enabled:
                new_worker_id = _find_reusable_qa_worker(
                    qa_provider,
                    host_driver=host_driver,
                )
                reused_worker = new_worker_id is not None
                if reused_worker:
                    log_to_file(
                        f"[Watchdog] Reusing idle QA worker tab {new_worker_id} "
                        f"for provider {qa_provider}."
                    )
            if new_worker_id is None:
                new_worker_id = await host_driver.provision_worker(
                    client,
                    role="qa_worker",
                    # QA tool calls must round-trip through BackendOS before the
                    # final harvest. This stream is side-car/internal; it is not
                    # exposed as the main client's UI response.
                    enable_stream_sync=True,
                    provider=qa_provider
                )

            if reused_worker:
                # The browser tab already retains the QA contract and internal
                # tool schema from its previous task. Send only the new scope
                # plus the exact terminal handoff to avoid replaying the full
                # tool grammar on every reused QA turn.
                augmented_prompt = build_qa_worker_prompt(
                    intent_text,
                    qa_job_id,
                    tools=tools,
                    use_native_grammar=bool(bridge_settings.get("use_native_grammar_protocol", False)),
                    include_handoff=True,
                    close_after_harvest=close_after_harvest,
                    reuse_context=True,
                )
            else:
                augmented_prompt = build_qa_worker_prompt(
                    intent_text,
                    qa_job_id,
                    tools=tools,
                    use_native_grammar=bool(bridge_settings.get("use_native_grammar_protocol", False)),
                    include_handoff=True,
                    close_after_harvest=close_after_harvest,
                )
            
            if not new_worker_id:
                log_to_file(f"[Watchdog] Failed to provision QA Worker for tab {target_tab_id}")
                return

            if not reused_worker and not await _wait_for_worker_registration(
                client,
                int(new_worker_id),
                app_token,
            ):
                raise RuntimeError(
                    f"QA worker tab {new_worker_id} did not register before enqueue"
                )
            
            # 2. Enqueue the autonomous prompt
            enqueue_payload = {
                "text": augmented_prompt,
                "client_job_id": qa_job_id,
                "tab_id": new_worker_id,
                "parent_tab_id": target_tab_id,
                "submit_enabled": True,
                "one_shot": True
            }
            
            enqueue_response = await client.post(
                "/swarm/external/enqueue",
                json=enqueue_payload,
                headers={"Authorization": f"Bearer {app_token}"},
                timeout=30.0
            )
            enqueue_response.raise_for_status()
            from swarm_engine import swarm_engine as engine

            # The browser worker's side-car stream is not a client-facing
            # /v1/chat/completions stream. Persist the stream identity before
            # starting the monitor so a process restart can resume it.
            with engine.lock:
                qa_meta = engine.external_job_metadata.get(qa_job_id)
                if isinstance(qa_meta, dict):
                    qa_meta.update(
                        {
                            "qa_root_job_id": qa_job_id,
                            "qa_stream_job_id": qa_job_id,
                            "qa_worker_tab_id": int(new_worker_id),
                            "qa_parent_tab_id": int(target_tab_id),
                            "qa_close_after_harvest": close_after_harvest,
                        }
                    )
                    engine.save_state()
            qa_claim_committed = isinstance(qa_meta, dict)

            _start_qa_stream_monitor(
                qa_job_id,
                qa_job_id,
                int(new_worker_id),
                int(target_tab_id),
                int(req_port),
                request,
                close_after_harvest,
            )
            log_to_file(
                f"[Watchdog] Dispatched QA Task {qa_job_id} to registered "
                f"worker tab {new_worker_id}"
            )
            
    except Exception as e:
        log_to_file(f"[Watchdog] Error dispatching QA: {e}")
        if new_worker_id is not None and not reused_worker:
            try:
                # Do not strand a provisioned QA tab when enqueue fails.
                from bridge_core.hosts import get_host_driver_for_tab

                await get_host_driver_for_tab(
                    int(new_worker_id),
                    settings=bridge_settings,
                ).retire_worker(
                    tab_id=int(new_worker_id),
                    replacement_tab_id=None,
                    reason="qa_dispatch_failed",
                )
                log_to_file(
                    f"[Watchdog] Retired unqueued QA worker tab {new_worker_id}."
                )
            except Exception as cleanup_error:
                log_to_file(
                    f"[Watchdog] Failed to retire unqueued QA worker tab "
                    f"{new_worker_id}: {cleanup_error}"
                )
    finally:
        if not qa_claim_committed:
            cancel_checkpoint(hub_job_id)
            _release_qa_dispatch_claim(qa_job_id)


async def start_qa_watchdog():
    """
    Background loop that converts QA handoffs into exact-parent gates.
    Legacy callers without a registered gate retain pending-injection fallback.
    """
    log_to_file("[Watchdog] QA Watchdog Daemon started.")
    
    # Local import to prevent circular dependency
    from swarm_engine import swarm_engine as engine
    
    qa_file_pattern = re.compile(r'worker_qa_tab_(\d+)_(.*)\.md')
    
    while True:
        await asyncio.sleep(2.0)
        
        try:
            await _resume_persisted_qa_stream_monitors(
                req_port=_default_backend_port()
            )

            # Safely get all pending reports
            with engine.lock:
                reports = list(engine.qa_handoffs)
                engine.qa_handoffs.clear()
                
            for report in reports:
                qa_job_id = report.get("job_id", "")
                report_content = report.get("content", "").strip()
                
                # Extract tab_id from job_id: qa_tab_<target_tab_id>_...
                match = re.search(r'qa_tab_(\d+)_', qa_job_id)
                if not match:
                    _release_qa_dispatch_claim(qa_job_id)
                    continue
                    
                target_tab_id = int(match.group(1))
                
                # Check if the tab is idle
                tab = engine.tabs.get(target_tab_id)
                if not tab:
                    # Tab doesn't exist anymore, just drop the orphan report
                    _release_qa_dispatch_claim(qa_job_id)
                    continue
                    
                # We consider the tab idle if it's not busy generating a response
                if tab.status == "busy":
                    # Put it back to be processed later, but with a retry count to prevent memory leaks
                    retry_count = report.get("retry_count", 0) + 1
                    if retry_count > 150:
                        log_to_file(f"[Watchdog] QA report for tab {target_tab_id} dropped after 150 retries (Tab permanently busy).")
                        continue
                    report["retry_count"] = retry_count
                    with engine.lock:
                        engine.qa_handoffs.append(report)
                    continue # Wait for it to finish its current turn

                if complete_qa_job(qa_job_id, report_content):
                    log_to_file(
                        f"[Watchdog] Stored QA gate for next client turn: "
                        f"job={qa_job_id} tab={target_tab_id}."
                    )
                    _release_qa_dispatch_claim(qa_job_id)
                    continue

                # The completed report is now being applied to the parent tab;
                # a later checkpoint may legitimately start a fresh review.
                _release_qa_dispatch_claim(qa_job_id)

                # Process the verdict
                if _qa_report_is_pass(report_content):
                    log_to_file(f"[Watchdog] QA Passed for tab {target_tab_id}. Waking up Main LLM.")
                    injection_msg = "[SYSTEM: Checkpoint QA Passed. Auto-continue with your next tasks.]"
                else:
                    log_to_file(f"[Watchdog] QA Failed for tab {target_tab_id}. Injecting report.")
                    # Inject Bug Report and instruct it to re-checkpoint
                    checkpoint_marker = _configured_checkpoint_marker()
                    injection_msg = (
                        f"[QA SYSTEM NOTIFICATION]\nBugs were found in your recent checkpoint:\n\n{report_content}\n\n"
                        f"Vui lòng sửa các lỗi trên và gọi lại thẻ {checkpoint_marker} để tôi kiểm tra lại. Nếu tôi không phản hồi hoặc báo PASS, nghĩa là code đã an toàn để bạn tiếp tục công việc."
                    )
                engine.queue_injection(target_tab_id, injection_msg)
                
        except Exception as loop_err:
            log_to_file(f"[Watchdog] Loop error: {loop_err}")
