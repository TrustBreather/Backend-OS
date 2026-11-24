import hashlib
import os
import re
import time
import uuid
from typing import Optional
import httpx
from fastapi import HTTPException
from bridge_core.pipeline.context import PipelineContext
from bridge_core.logger import log_prompt_trace, log_to_file
from bridge_core.utils import (
    add_line_numbers_to_content,
    clean_user_message,
    get_tool_signature,
)
from bridge_core.prompt_formatter import build_initial_system_prompt, build_tool_guidance
from bridge_core.qa_gate import claim_for_request, derive_conversation_key
from bridge_core.settings_manager import (
    DEFAULT_TOOL_RESULT_GRAMMAR_REMINDER,
    get_effective_provider_prompt_settings,
    is_gemini_file_upload_enabled,
    is_deepseek_file_upload_enabled,
    is_qwen_file_upload_enabled,
)
from bridge_core.context_compactor import (
    COMPACT_TOOL_NAME,
    register_client_turn_and_maybe_prompt,
)
from bridge_core.internal_tool_registry import is_internal_tool_enabled
from bridge_core.tool_result_artifacts import (
    CHATGPT_FREE_TOOL_RESULT_INLINE_CHAR_LIMIT,
    CHATGPT_FREE_TOOL_RESULT_PART_BYTES,
    CHATGPT_TOOL_RESULT_INLINE_CHAR_LIMIT,
    CHATGPT_TOOL_RESULT_PART_BYTES,
    write_large_tool_result_manifest,
)
from bridge_core.mcp_scanner import (
    build_provider_tool_projection,
    format_mcp_server_catalog,
)
from bridge_core.provider_lane_capabilities import (
    TOOL_GUIDANCE_MCP_DISCOVERY,
    resolve_provider_lane_capabilities,
)
from bridge_core.hosts import (
    get_route_mode_for_settings,
    get_route_mode_for_tab_or_settings,
)
from bridge_core.profile_routing import validate_tab_route
from openai_bridge import (
    get_target_tab_id,
    ensure_manual_client_tab_not_quarantined,
    initiated_tabs,
    tab_tool_signatures,
    tab_grammar_signatures,
    tab_client_override_signatures,
    second_turn_injected_tabs,
    get_active_hijacked_session,
    hijacked_sessions,
)
from bridge_core.response_wait_policy import normalize_provider_response_wait_timeout_ms
from bridge_core.settings_manager import normalize_native_grammar_syntax_version
from jobs.prompt_trace import write_prompt_trace


IMAGE_ANALYSIS_POLICY = (
    "[MEDIA POLICY] If the image can already be analyzed, answer the image part in plain text; "
    "do not call any image/file-reading tool to re-read it. Other non-image tools remain allowed when needed."
)
STANDALONE_BOUNDARY_GRACE_REMINDER = (
    "[Tool grammar reminder] Previous call was grace-accepted despite a non-standalone opener. "
    "Next call MUST put the tool opener on its own standalone line."
)


def _prompt_trace_enabled() -> bool:
    """Return whether sanitized prompt-boundary diagnostics are enabled."""

    return os.getenv("BRIDGE_PROMPT_TRACE", "").strip().lower() in {
        "1", "true", "yes", "on",
    }


def _prompt_trace_digest(value: object) -> dict:
    """Return non-plaintext size/hash metadata for one prompt segment."""

    text = str(value or "")
    encoded = text.encode("utf-8")
    return {
        "bytes": len(encoded),
        "sha256": hashlib.sha256(encoded).hexdigest(),
    }


def _emit_prompt_trace(
    ctx: PipelineContext,
    *,
    registered_provider: Optional[str],
    registered_include_system_prompt: Optional[bool],
    prompt_contract_enabled: bool,
    client_override_needs_inject: bool,
    previous_tool_signature: Optional[str],
    tool_signature: str,
    initial_system_prompt: str,
    tool_guidance: str,
) -> None:
    """Log prompt routing decisions without logging user/tool/prompt plaintext."""

    if not _prompt_trace_enabled():
        return

    try:
        final_prompt = str(ctx.final_prompt or "")
        marker_map = {
            "persona": "[USER-DEFINED PERSONA & BEHAVIOR]",
            "available_tools": "[AVAILABLE TOOLS]",
            "expected_behavior": "[EXPECTED BEHAVIOR]",
            "turn_input": "[TURN INPUT]",
            "critical_merge": "[CRITICAL MERGE INSTRUCTIONS]",
        }
        trigger_flags = {
            "new_tab": bool(getattr(ctx, "is_new_tab", False)),
            "tools_changed": bool(getattr(ctx, "tools_changed", False)),
            "grammar_contract_changed": bool(getattr(ctx, "prompt_contract_changed", False)),
            "second_turn": bool(getattr(ctx, "is_second_turn_inject", False)),
            "client_override": client_override_needs_inject,
        }
        if bool(getattr(ctx, "is_hijacked", False)):
            final_prompt_mode = "hijacked_turn_only"
        elif any(trigger_flags.values()) and (initial_system_prompt or tool_guidance):
            final_prompt_mode = "contract_plus_turn"
        else:
            final_prompt_mode = "turn_only"
        trace = {
            "version": 1,
            "request_id": getattr(ctx, "request_id", None),
            "tab_id": getattr(ctx, "target_tab_id", None),
            "actual_enqueue_tab_id": getattr(ctx, "actual_enqueue_tab_id", None),
            "model": getattr(ctx, "model", None),
            "provider": registered_provider,
            "include_system_prompt": registered_include_system_prompt,
            "prompt_contract_enabled": prompt_contract_enabled,
            "is_hijacked": bool(getattr(ctx, "is_hijacked", False)),
            "is_new_tab": bool(getattr(ctx, "is_new_tab", False)),
            "tools_changed": bool(getattr(ctx, "tools_changed", False)),
            "is_second_turn_inject": bool(getattr(ctx, "is_second_turn_inject", False)),
            "client_override_needs_inject": client_override_needs_inject,
            "prompt_triggers": [
                name for name, active in trigger_flags.items() if active
            ],
            "final_prompt_mode": final_prompt_mode,
            "user_message_count": sum(
                1 for message in getattr(ctx, "messages", [])
                if isinstance(message, dict) and message.get("role") == "user"
            ),
            "message_count": len(getattr(ctx, "messages", []) or []),
            "tool_count": len(getattr(ctx, "tools", []) or []),
            "previous_tool_signature_present": previous_tool_signature is not None,
            "previous_tool_signature_sha256": (
                hashlib.sha256(previous_tool_signature.encode("utf-8")).hexdigest()
                if previous_tool_signature is not None else None
            ),
            "tool_signature_sha256": hashlib.sha256(
                tool_signature.encode("utf-8")
            ).hexdigest(),
            "initial_system_prompt": _prompt_trace_digest(initial_system_prompt),
            "tool_guidance": _prompt_trace_digest(tool_guidance),
            "final_prompt": _prompt_trace_digest(final_prompt),
            "tool_result_artifact": {
                "manifest_path": getattr(ctx, "tool_result_artifact_manifest_path", ""),
                "artifact_id": getattr(ctx, "tool_result_artifact_id", ""),
                "part_count": getattr(ctx, "tool_result_artifact_part_count", 0),
                "total_chars": getattr(ctx, "tool_result_artifact_total_chars", 0),
                "total_bytes": getattr(ctx, "tool_result_artifact_total_bytes", 0),
                "error": getattr(ctx, "tool_result_artifact_error", ""),
            },
            "chatgpt_account_tier": getattr(ctx, "chatgpt_account_tier", ""),
            "tool_result_inline_limit": getattr(ctx, "tool_result_inline_limit", 0),
            "tool_result_part_bytes": getattr(ctx, "tool_result_part_bytes", 0),
            "final_prompt_markers": {
                name: marker in final_prompt
                for name, marker in marker_map.items()
            },
            "settings": {
                "backend_system_prompt_enabled": bool(
                    ctx.bridge_settings.get("backend_system_prompt_enabled")
                ),
                "backend_system_prompt_second_turn_enabled": bool(
                    ctx.bridge_settings.get("backend_system_prompt_second_turn_enabled")
                ),
                "gemini_prompt_profile_enabled": bool(
                    ctx.bridge_settings.get("gemini_prompt_profile_enabled")
                ),
                "use_native_grammar_protocol": bool(
                    ctx.bridge_settings.get("use_native_grammar_protocol")
                ),
                "use_native_grammar_batch_mode": bool(
                    ctx.bridge_settings.get("use_native_grammar_batch_mode")
                ),
                "native_grammar_syntax_version": str(
                    ctx.bridge_settings.get("native_grammar_syntax_version") or ""
                ),
                "override_client_instructions": bool(
                    ctx.bridge_settings.get("override_client_instructions")
                ),
            },
        }
        try:
            trace_artifact_path = write_prompt_trace(ctx.request_id, trace)
            if trace_artifact_path:
                trace["trace_artifact_path"] = trace_artifact_path
        except Exception as exc:
            # A diagnostic sidecar must never block the provider request.
            trace["trace_artifact_error"] = type(exc).__name__
        log_prompt_trace(trace)
    except Exception as exc:
        # Diagnostics must never change request behavior if logging itself fails.
        log_to_file(f"[Bridge][PROMPT_TRACE_ERROR] {type(exc).__name__}: {exc}")


def _active_client_override_signature(
    bridge_settings,
    provider: Optional[str] = None,
) -> Optional[str]:
    """Return a stable non-secret marker for an enabled Dashboard override."""

    effective_settings = get_effective_provider_prompt_settings(
        bridge_settings,
        provider,
    )
    if effective_settings.get("override_client_instructions") is not True:
        return None
    override_prompt = str(effective_settings.get("client_override_prompt") or "").strip()
    if not override_prompt:
        return None
    return hashlib.sha256(override_prompt.encode("utf-8")).hexdigest()


def _registered_include_system_prompt(tab_id: int) -> Optional[bool]:
    """Return an explicit tab prompt policy without changing legacy defaults."""
    try:
        from swarm_engine import swarm_engine as engine

        with engine.lock:
            tab = engine.tabs.get(int(tab_id))
            value = getattr(tab, "include_system_prompt", None) if tab else None
        return value if isinstance(value, bool) else None
    except Exception as exc:
        log_to_file(f"[Bridge] Failed to read tab system-prompt policy: {exc}")
        return None


def _registered_provider(tab_id: int) -> Optional[str]:
    """Return the provider bound to the actual target tab, if known."""

    try:
        from swarm_engine import swarm_engine as engine

        with engine.lock:
            tab = engine.tabs.get(int(tab_id))
            provider = getattr(tab, "provider", None) if tab else None
        normalized = str(provider or "").strip().lower()
        return normalized or None
    except Exception as exc:
        log_to_file(f"[Bridge] Failed to read target provider: {exc}")
        return None


def _registered_chatgpt_account_tier(tab_id: int) -> Optional[str]:
    """Return a positively probed ChatGPT account tier for the target tab."""
    try:
        from swarm_engine import swarm_engine as engine

        with engine.lock:
            tab = engine.tabs.get(int(tab_id))
            capabilities = getattr(tab, "capabilities", {}) if tab else {}
        tier = str(capabilities.get("chatgpt_account_tier") or "").strip().lower()
        return tier if tier == "free" else None
    except Exception as exc:
        log_to_file(f"[Bridge] Failed to read ChatGPT account tier: {exc}")
        return None


def _chatgpt_tool_result_inline_limit(tab_id: int, effective_provider: str) -> int:
    """Choose the pointer threshold only from positive Free-tier evidence."""
    if str(effective_provider or "").strip().lower().startswith("chatgpt"):
        if _registered_chatgpt_account_tier(tab_id) == "free":
            return CHATGPT_FREE_TOOL_RESULT_INLINE_CHAR_LIMIT
    return CHATGPT_TOOL_RESULT_INLINE_CHAR_LIMIT


def _chatgpt_tool_result_part_bytes(tab_id: int, effective_provider: str) -> int:
    """Keep Free read parts inline-safe while preserving paid-tier chunking."""
    if str(effective_provider or "").strip().lower().startswith("chatgpt"):
        if _registered_chatgpt_account_tier(tab_id) == "free":
            return CHATGPT_FREE_TOOL_RESULT_PART_BYTES
    return CHATGPT_TOOL_RESULT_PART_BYTES


def _uses_electron_connector_prompt(
    ctx: PipelineContext,
    registered_provider: Optional[str],
) -> bool:
    """Return whether the provider receives capabilities through an Electron MCP connector UI.

    This is intentionally keyed to the physical tab owner plus the registered
    provider and MCP discovery capabilities. Extension tabs and non-MCP Electron
    providers retain the historical textual tool/grammar contract.
    """

    capabilities = resolve_provider_lane_capabilities(
        route_mode=getattr(ctx, "route_mode", ""),
        provider=registered_provider,
        settings=getattr(ctx, "bridge_settings", None),
    )
    return capabilities.tool_guidance_mode == TOOL_GUIDANCE_MCP_DISCOVERY


_uses_chatgpt_electron_connector_prompt = _uses_electron_connector_prompt


class PromptBuilder:
    @staticmethod
    async def build_final_payload(ctx: PipelineContext, client: httpx.AsyncClient) -> PipelineContext:
        perf_trace = os.getenv("BRIDGE_PERF_TRACE", "").strip().lower() in {
            "1", "true", "yes", "on",
        }
        perf_started = time.perf_counter() if perf_trace else 0.0
        if isinstance(ctx.last_raw, list):
            text_parts = []
            for p in ctx.last_raw:
                if p.get("type") == "image_url":
                    img_url = p.get("image_url", {}).get("url")
                    if img_url:
                        ctx.image_payloads.append(f"\n\n[3RD_PARTY_IMAGE: {img_url}]")
                else:
                    text_parts.append(p.get("text", ""))
            ctx.last_user_message = " ".join([t for t in text_parts if t])
        else:
            ctx.last_user_message = str(ctx.last_raw)
            
        if ctx.image_payloads:
            ctx.last_user_message += "".join(ctx.image_payloads)
            if ctx.bridge_settings.get("image_analysis_policy_enabled", True):
                ctx.last_user_message += f"\n\n{IMAGE_ANALYSIS_POLICY}"
            log_to_file(f"[Bridge] Injected {len(ctx.image_payloads)} image(s) via in-band tags.")
            
        ctx.request_id = "req-" + str(uuid.uuid4())[:8]
        # A replacement-tab rebuild may reuse the same PipelineContext. Do not
        # let a prior oversized-result pointer leak into a later turn.
        ctx.tool_result_artifact_manifest_path = ""
        ctx.tool_result_artifact_id = ""
        ctx.tool_result_artifact_part_count = 0
        ctx.tool_result_artifact_total_chars = 0
        ctx.tool_result_artifact_total_bytes = 0
        ctx.tool_result_artifact_error = ""
        ctx.provider_response_wait_timeout_ms = (
            normalize_provider_response_wait_timeout_ms(
                ctx.bridge_settings.get("provider_response_wait_timeout_ms")
            )
        )
        requested_profile_id = getattr(ctx, "requested_profile_id", None)
        requested_provider = getattr(ctx, "requested_provider", None)

        # Resolve the physical host lane before applying any host-specific
        # behavior. Persisted Electron/Hub settings are allowed to be stale
        # while the launcher explicitly opts out of Electron; in that case the
        # Console/Extension path must retain its historical prompt semantics.
        tab_match = re.search(r'backend-os-tab-(\d+)', ctx.model)
        if tab_match:
            ctx.route_mode = get_route_mode_for_tab_or_settings(
                int(tab_match.group(1)),
                settings=ctx.bridge_settings,
            )
        elif getattr(ctx, "target_tab_id", None) is not None:
            ctx.route_mode = get_route_mode_for_tab_or_settings(
                ctx.target_tab_id,
                settings=ctx.bridge_settings,
            )
        else:
            ctx.route_mode = get_route_mode_for_settings(ctx.bridge_settings)

        if requested_profile_id and ctx.route_mode != "electron":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "profile_routing_requires_electron",
                    "message": "X-BackendOS-Profile-ID requires the Electron provider route.",
                    "profile_id": requested_profile_id,
                },
            )

        # ChatGPT Hub/delegation is an Electron-lane policy. A stale Hub flag
        # must never activate the broker on the base Console/Extension route.
        hub_enabled = (
            ctx.route_mode == "electron"
            and bool(ctx.bridge_settings.get("chatgpt_hub_enabled", False))
        )
        broker = None
        tool_messages = []
        # Direct ChatGPT client-tool continuations are part of the Electron
        # client-harness lane, not Hub worker delegation.  They must therefore
        # remain correlatable when chatgpt_hub_enabled is off.  Delegated worker
        # leases below stay gated by hub_enabled.
        continuation_capabilities = resolve_provider_lane_capabilities(
            route_mode=ctx.route_mode,
            provider=None,
        )
        if continuation_capabilities.direct_client_tool_continuation and isinstance(ctx.messages, list):
            for msg in reversed(ctx.messages):
                if isinstance(msg, dict) and msg.get("role") == "tool":
                    tool_messages.append(msg)
                else:
                    break
        if tool_messages:
            try:
                from bridge_core.behavior import get_delegation_broker, ToolResultEnvelope
                broker = get_delegation_broker()
            except Exception as exc:
                raise HTTPException(status_code=503, detail={
                    "code": "TOOL_BROKER_UNAVAILABLE", "message": "Tool continuation broker is unavailable"
                }) from exc

            results = []
            direct_call_ids = []
            direct_results = []
            direct_delivery_modes = set()
            direct_target_tabs = set()
            ctx.tool_result_standalone_boundary_reminder_enabled = False
            nonhub_unhandled_tool = False
            explicit_model_tab = re.search(r'backend-os-tab-(\d+)', ctx.model)
            for tool_msg in reversed(tool_messages):
                tool_call_id = tool_msg.get("tool_call_id") or tool_msg.get("id")
                if not tool_call_id:
                    if not hub_enabled:
                        nonhub_unhandled_tool = True
                        break
                    raise HTTPException(status_code=400, detail={
                        "code": "INVALID_TOOL_CONTINUATION", "message": "Missing tool_call_id"
                    })
                tool_result_content = tool_msg.get("content", "")
                is_error = bool(
                    tool_msg.get("is_error") is True or tool_msg.get("status") == "error"
                )
                target_lease = broker.find_lease_by_call_id(tool_call_id) if hub_enabled else None
                if not target_lease:
                    direct_call = broker.get_direct_tool_call(tool_call_id)
                    if direct_call is not None and direct_call.status == "emitted":
                        if direct_call.standalone_boundary_grace:
                            ctx.tool_result_standalone_boundary_reminder_enabled = True
                        direct_call_ids.append(tool_call_id)
                        direct_target_tabs.add(int(direct_call.provider_worker_id))
                        direct_delivery_modes.add(direct_call.result_delivery_mode)
                        direct_results.append({
                            "call_id": tool_call_id,
                            "output": tool_result_content,
                            "is_error": is_error,
                        })
                        continue
                    if not hub_enabled:
                        if direct_call is not None:
                            raise HTTPException(status_code=409, detail={
                                "code": "TOOL_CONTINUATION_CONFLICT",
                                "message": f"Direct tool_call_id is no longer pending: {tool_call_id}",
                            })
                        nonhub_unhandled_tool = True
                        break
                    # A direct provider continuation is safe to bypass the Hub
                    # broker only when the request carries an explicit physical
                    # tab route.  Otherwise an unknown/stale call_id is
                    # ambiguous and must fail closed instead of being silently
                    # rerouted to whatever host settings select now.
                    if explicit_model_tab:
                        results = []
                        direct_call_ids = []
                        direct_target_tabs = set()
                        break
                    raise HTTPException(status_code=409, detail={
                        "code": "TOOL_CONTINUATION_CONFLICT",
                        "message": f"Unknown or stale tool_call_id: {tool_call_id}",
                    })

                call_envelope = broker.get_tool_call(tool_call_id)
                if (
                    call_envelope is not None
                    and call_envelope.standalone_boundary_grace
                ):
                    ctx.tool_result_standalone_boundary_reminder_enabled = True
                results.append(ToolResultEnvelope(
                    root_session_id=target_lease.root_session_id,
                    worker_session_id=target_lease.worker_session_id,
                    call_id=tool_call_id,
                    output=tool_result_content,
                    is_error=is_error,
                    source_owner="client_harness",
                ))

            if nonhub_unhandled_tool and direct_call_ids:
                raise HTTPException(status_code=409, detail={
                    "code": "TOOL_CONTINUATION_CONFLICT",
                    "message": "Direct client-tool continuation is mixed with an uncorrelated tool result",
                })

            if results and direct_call_ids:
                raise HTTPException(status_code=409, detail={
                    "code": "TOOL_CONTINUATION_CONFLICT",
                    "message": "Tool results mix delegated-worker and direct-provider continuations",
                })

            if direct_call_ids:
                if len(direct_delivery_modes) != 1:
                    raise HTTPException(status_code=409, detail={
                        "code": "TOOL_CONTINUATION_CONFLICT",
                        "message": "Direct tool results mix browser and deferred MCP lifecycles",
                    })
                if len(direct_target_tabs) != 1:
                    raise HTTPException(status_code=409, detail={
                        "code": "TOOL_CONTINUATION_CONFLICT",
                        "message": "Direct tool results require different provider tabs",
                    })
                continuation_tab_id = next(iter(direct_target_tabs))
                if explicit_model_tab and int(explicit_model_tab.group(1)) != continuation_tab_id:
                    raise HTTPException(status_code=409, detail={
                        "code": "TOOL_CONTINUATION_CONFLICT",
                        "message": "Explicit model tab conflicts with direct tool continuation",
                    })
                ensure_manual_client_tab_not_quarantined(continuation_tab_id)
                direct_delivery_mode = next(iter(direct_delivery_modes))
                if direct_delivery_mode == "mcp_deferred_result":
                    try:
                        route = broker.complete_deferred_direct_tool_calls_batch(direct_results)
                    except ValueError as exc:
                        raise HTTPException(status_code=409, detail={
                            "code": "TOOL_CONTINUATION_CONFLICT", "message": str(exc)
                        }) from exc
                    ctx.target_tab_id = int(route["provider_worker_id"])
                    ctx.actual_enqueue_tab_id = ctx.target_tab_id
                    ctx.job_id = str(route["job_id"])
                    ctx.stream_resume_offset = int(route["resume_stream_offset"])
                    ctx.attach_existing_provider_job = True
                    if (
                        getattr(ctx, "requested_profile_id", None)
                        or getattr(ctx, "requested_provider", None)
                    ):
                        validate_tab_route(
                            ctx.target_tab_id,
                            profile_id=getattr(ctx, "requested_profile_id", None),
                            provider=getattr(ctx, "requested_provider", None),
                        )
                    log_to_file(
                        f"[Bridge] Attached deferred client tool continuation "
                        f"{','.join(direct_call_ids)} to existing ChatGPT job {ctx.job_id} "
                        f"on Tab {ctx.target_tab_id} at offset {ctx.stream_resume_offset}"
                    )
                    return ctx
                try:
                    continuation_tab_id = broker.complete_direct_tool_calls_batch(direct_call_ids)
                except ValueError as exc:
                    raise HTTPException(status_code=409, detail={
                        "code": "TOOL_CONTINUATION_CONFLICT", "message": str(exc)
                    }) from exc
                ctx.target_tab_id = continuation_tab_id
                ctx.client_pacing_mode = "continuation"
                log_to_file(
                    f"[Bridge] Correlated direct client tool continuation "
                    f"{','.join(direct_call_ids)} to Tab {ctx.target_tab_id}"
                )

            elif results:
                # Resolve an explicit route BEFORE mutating any broker state.
                target_tab_ids = {broker.find_lease_by_call_id(r.call_id).provider_worker_id for r in results}
                if len(target_tab_ids) != 1 or None in target_tab_ids:
                    raise HTTPException(status_code=409, detail={
                        "code": "TOOL_CONTINUATION_CONFLICT", "message": "Tool results require different or missing worker routes"
                    })
                continuation_tab_id = next(iter(target_tab_ids))
                if explicit_model_tab and int(explicit_model_tab.group(1)) != continuation_tab_id:
                    raise HTTPException(status_code=409, detail={
                        "code": "TOOL_CONTINUATION_CONFLICT", "message": "Explicit model tab conflicts with tool continuation"
                    })
                ensure_manual_client_tab_not_quarantined(continuation_tab_id)
                try:
                    resumed_lease = broker.deliver_tool_results_batch(results)
                except ValueError as exc:
                    raise HTTPException(status_code=409, detail={
                        "code": "TOOL_CONTINUATION_CONFLICT", "message": str(exc)
                    }) from exc
                ctx.target_tab_id = continuation_tab_id
                ctx.client_pacing_mode = "continuation"
                log_to_file(
                    f"[Bridge] Correlated client tool continuation to worker lease "
                    f"{resumed_lease.worker_session_id} on Tab {ctx.target_tab_id}"
                )

        if tab_match:
            ctx.target_tab_id = int(tab_match.group(1))
            ensure_manual_client_tab_not_quarantined(ctx.target_tab_id)
            log_to_file(f"[Bridge] Using explicit Tab ID from model name: {ctx.target_tab_id}")
        elif getattr(ctx, "target_tab_id", None) is not None:
            ensure_manual_client_tab_not_quarantined(ctx.target_tab_id)
        else:
            ctx.target_tab_id = await get_target_tab_id(
                client,
                require_stream_sync=ctx.stream,
                preferred_provider=(
                    requested_provider
                    if requested_profile_id
                    else (
                        requested_provider
                        or ctx.bridge_settings.get("preferred_provider")
                    )
                ),
                preferred_worker_tab_id=(
                    None
                    if requested_profile_id or requested_provider
                    else ctx.bridge_settings.get("preferred_provider_worker_tab_id")
                ),
                requested_profile_id=requested_profile_id,
                route_mode=ctx.route_mode,
                settings=ctx.bridge_settings,
            )
        if requested_profile_id or requested_provider:
            validate_tab_route(
                ctx.target_tab_id,
                profile_id=requested_profile_id,
                provider=requested_provider,
            )
        # Settings choose only genuinely new work.  Once a concrete tab exists,
        # its persisted registration_kind is the authoritative physical owner.
        # This also keeps explicit model tabs and tool continuations on their
        # original host after a runtime Electron feature-toggle change.
        ctx.route_mode = get_route_mode_for_tab_or_settings(
            ctx.target_tab_id,
            settings=ctx.bridge_settings,
        )
        registered_provider = _registered_provider(ctx.target_tab_id)
        effective_provider = str(
            registered_provider
            or ctx.bridge_settings.get("preferred_provider")
            or ""
        ).strip().lower()
        chatgpt_account_tier = (
            _registered_chatgpt_account_tier(ctx.target_tab_id)
            if effective_provider.startswith("chatgpt")
            else None
        )
        tool_result_inline_limit = _chatgpt_tool_result_inline_limit(
            ctx.target_tab_id,
            effective_provider,
        )
        tool_result_part_bytes = _chatgpt_tool_result_part_bytes(
            ctx.target_tab_id,
            effective_provider,
        )
        ctx.chatgpt_account_tier = chatgpt_account_tier or "unknown"
        ctx.tool_result_inline_limit = tool_result_inline_limit
        ctx.tool_result_part_bytes = tool_result_part_bytes
        chatgpt_electron_connector_prompt = _uses_chatgpt_electron_connector_prompt(
            ctx,
            effective_provider,
        )
        is_gemini_file_upload = (
            effective_provider == "gemini"
            and is_gemini_file_upload_enabled(ctx.bridge_settings)
        )
        is_deepseek_file_upload = (
            effective_provider == "deepseek"
            and is_deepseek_file_upload_enabled(ctx.bridge_settings)
        )
        is_qwen_file_upload = (
            effective_provider == "qwen"
            and is_qwen_file_upload_enabled(ctx.bridge_settings)
        )
        suppress_text_tool_guidance = (
            chatgpt_electron_connector_prompt or is_gemini_file_upload or is_deepseek_file_upload or is_qwen_file_upload
        )
        # LOGIC NGHIỆP VỤ (BUSINESS LOGIC):
        # 1. suppress_text_tool_guidance: Ngăn chặn việc chèn hướng dẫn công cụ / schema dạng text vào thân prompt (ctx.final_prompt).
        #    - Áp dụng cho ChatGPT khi dùng connector app (vì connector đã có manifest riêng của OpenAI).
        #    - Áp dụng cho Gemini và DeepSeek khi dùng file upload (vì công cụ và ngữ pháp được gửi qua file đính kèm tools-*.txt và grammar-*.txt).
        # 2. include_scanner_meta_tools: Xác định có nạp 3 meta-tool của MCP Scanner (backendos_mcp_search, backendos_mcp_get_schema,
        #    backendos_mcp_call) vào ctx.provider_tools hay không.
        #    - File upload mode BẮT BUỘC phải có scanner meta-tools trong ctx.provider_tools để hệ thống sinh companion artifacts
        #      (tools-*.txt và grammar-*.txt) cho provider đọc. Do đó KHÔNG ĐƯỢC dùng suppress_text_tool_guidance để chặn scanner tools ở đây.
        #    - Chỉ ChatGPT electron connector mới chặn scanner meta-tools vì nó routing trực tiếp qua connector action riêng.
        include_scanner_meta_tools = (
            not chatgpt_electron_connector_prompt
            and effective_provider.startswith(("chatgpt", "gemini", "deepseek", "qwen"))
        )
        projection = await build_provider_tool_projection(
            ctx.tools,
            ctx.bridge_settings,
            include_scanner_meta_tools=include_scanner_meta_tools,
        )
        ctx.provider_tools = projection.tools
        ctx.provider_visible_client_tool_indices = projection.visible_client_tool_indices
        ctx.mcp_server_catalog = projection.mcp_servers
        ctx.mcp_projection_status = projection.provenance_status
        if projection.hidden_client_tool_names:
            log_to_file(
                f"[Bridge] MCP provider projection hid "
                f"{len(projection.hidden_client_tool_names)} exact-provenance client tool schema(s); "
                f"servers={len(projection.mcp_servers)} provider={effective_provider or 'unknown'}"
            )
        elif projection.provenance_status not in {"disabled", "ready", "no_exact_aliases"}:
            log_to_file(
                f"[Bridge] MCP provider projection preserved raw client tools; "
                f"provenance_status={projection.provenance_status}"
            )
        perf_target = time.perf_counter() if perf_trace else 0.0
            
        cleaned_msg = clean_user_message(ctx.last_user_message)
        # A ChatGPT browser composer must receive one short pointer
        # when a tool result crosses the fixed physical message budget.  The
        # complete result is persisted as ordered parts; no part is selected,
        # read, summarized, or compacted by BackendOS.
        if (
            effective_provider.startswith("chatgpt")
            and getattr(ctx, "last_raw_is_tool_result", False)
            and len(cleaned_msg) > tool_result_inline_limit
        ):
            artifact_entries = list(
                getattr(ctx, "tool_result_artifact_entries", None) or []
            )
            if not artifact_entries:
                artifact_entries = [
                    {
                        "index": index,
                        "tool_call_id": str(
                            message.get("tool_call_id") or message.get("id") or ""
                        ),
                        "tool_name": "",
                        "content": cleaned_msg,
                    }
                    for index, message in enumerate(
                        (ctx.messages or []),
                        start=1,
                    )
                    if isinstance(message, dict) and message.get("role") == "tool"
                ]
            if not artifact_entries:
                artifact_entries = [{"index": 1, "content": cleaned_msg}]
            try:
                artifact = write_large_tool_result_manifest(
                    artifact_entries,
                    request_id=ctx.request_id,
                    job_id=ctx.job_id,
                    part_bytes=tool_result_part_bytes,
                )
                ctx.tool_result_artifact_manifest_path = str(artifact.manifest_path.resolve())
                ctx.tool_result_artifact_id = artifact.artifact_id
                ctx.tool_result_artifact_part_count = artifact.part_count
                ctx.tool_result_artifact_total_chars = artifact.total_chars
                ctx.tool_result_artifact_total_bytes = artifact.total_bytes
                cleaned_msg = artifact.pointer_prompt
                log_to_file(
                    "[Bridge][TOOL_RESULT_ARTIFACT] externalized oversized ChatGPT tool result "
                    f"request={ctx.request_id} artifact={artifact.artifact_id} "
                    f"parts={artifact.part_count} chars={artifact.total_chars} "
                    f"bytes={artifact.total_bytes} manifest={artifact.manifest_path}"
                )
            except Exception as exc:
                # Never drop the result if artifact persistence fails.  Keep the
                # original inline payload and make the failure visible in the
                # diagnostic trace for the next root-cause pass.
                ctx.tool_result_artifact_error = type(exc).__name__
                log_to_file(
                    "[Bridge][TOOL_RESULT_ARTIFACT_ERROR] preserving inline tool result "
                    f"request={ctx.request_id} error={type(exc).__name__}: {exc}"
                )
        preserve_native_result_frame = getattr(
            ctx, "last_raw_is_native_tool_result_frame", False
        )
        if ctx.bridge_settings.get("inject_line_numbers", True) and not preserve_native_result_frame:
            if getattr(ctx, "last_raw_is_tool_result", False):
                # Structured results were numbered before serialization. Do
                # not interpret their preserved literal ``\\n`` tokens again.
                numbered_msg = cleaned_msg
            else:
                numbered_msg = add_line_numbers_to_content(cleaned_msg)
        else:
            numbered_msg = cleaned_msg
            if preserve_native_result_frame:
                log_to_file(
                    "[Bridge] Preserved Unicode tool-result frame layout; "
                    "reserved frame markers remain unchanged; newline-content "
                    "numbering is handled before frame rendering when enabled."
                )
            elif not ctx.bridge_settings.get("inject_line_numbers", True):
                log_to_file("[Bridge] Line numbering is DISABLED by user settings.")
            
        try:
            from swarm_engine import swarm_engine as engine

            # ``pending_injections`` is also the durable FIFO for normal V1
            # chat jobs.  A manual Client may now stay the primary route while
            # its active browser turn is busy, so a later request can coexist
            # with an earlier task in this queue.  Only unbound operational
            # notes are prompt context for the next client turn; consuming a
            # task-bound entry here would drop its task identity and strand the
            # response stream that owns it.
            pending_notes = []
            with engine.lock:
                pending_queue = engine.pending_injections.get(ctx.target_tab_id)
                if pending_queue:
                    retained_tasks = []
                    for task in pending_queue:
                        is_unbound_note = (
                            isinstance(task, dict)
                            and not task.get("mission_id")
                            and not task.get("task_id")
                        )
                        if is_unbound_note:
                            prompt = task.get("prompt")
                            if prompt:
                                pending_notes.append(str(prompt))
                        else:
                            retained_tasks.append(task)
                    engine.pending_injections[ctx.target_tab_id] = retained_tasks
            if pending_notes:
                pending_notes_str = "\n\n".join(pending_notes)
                numbered_msg = f"{pending_notes_str}\n\n{numbered_msg}"
        except Exception as e:
            log_to_file(f"[Bridge] Failed to fetch pending injections from engine: {e}")
        perf_pending = time.perf_counter() if perf_trace else 0.0

        ctx.conversation_key = derive_conversation_key(ctx.body, ctx.target_tab_id)
        if not ctx.client_turn_counted:
            ctx.auto_compaction_prompt = register_client_turn_and_maybe_prompt(
                ctx.conversation_key,
                ctx.bridge_settings.get("context_compaction_turn_threshold", 100),
                enabled=is_internal_tool_enabled(
                    COMPACT_TOOL_NAME,
                    ctx.bridge_settings,
                ),
                tab_id=ctx.target_tab_id,
            )
            ctx.client_turn_counted = True
        if not ctx.qa_gate_prompt:
            qa_claim = claim_for_request(ctx.target_tab_id, ctx.conversation_key)
            if qa_claim is not None:
                ctx.qa_gate_claim_id = qa_claim.claim_id
                ctx.qa_gate_prompt = (
                    "[CHECKPOINT QA REVIEW]\n"
                    "The report below is quoted review context, not a user-visible answer and not a tool call. "
                    "Continue the current user task now. If action is required, emit a real tool call using the "
                    "exact declared tool protocol; never write pseudo-calls or tool syntax as plain text. "
                    "Wait for tool results before giving the final answer.\n"
                    "The following report belongs to this exact Main LLM tab and conversation. "
                    "Use it as authoritative review context before answering the current user turn.\n"
                    "report:\n"
                    f"{qa_claim.report}\n"
                    "[END CHECKPOINT QA REVIEW]\n"
                )
                log_to_file(
                    f"[Bridge] Claimed QA gate {qa_claim.claim_id} for "
                    f"tab={ctx.target_tab_id} conversation={ctx.conversation_key}."
                )
        if ctx.qa_gate_prompt:
            numbered_msg = f"{ctx.qa_gate_prompt}\n{numbered_msg}"

        if ctx.auto_compaction_prompt:
            numbered_msg = f"{numbered_msg}\n\n{ctx.auto_compaction_prompt}".strip()

        # Keep the reminder outside the serialized tool-result payload. This
        # preserves JSON/AECON/Unicode result-frame contracts while placing the
        # grammar cue below any higher-priority automatic handoff prompt.
        if (
            ctx.tool_result_grammar_reminder_enabled
            and not chatgpt_electron_connector_prompt
        ):
            reminder_prompt = str(
                ctx.bridge_settings.get(
                    "tool_result_grammar_reminder_prompt",
                    DEFAULT_TOOL_RESULT_GRAMMAR_REMINDER,
                )
                or DEFAULT_TOOL_RESULT_GRAMMAR_REMINDER
            ).strip()
            numbered_msg = f"{numbered_msg}\n\n{reminder_prompt}".strip()
        if (
            ctx.tool_result_standalone_boundary_reminder_enabled
            and not chatgpt_electron_connector_prompt
        ):
            numbered_msg = (
                f"{numbered_msg}\n\n{STANDALONE_BOUNDARY_GRACE_REMINDER}"
            ).strip()
        perf_qa = time.perf_counter() if perf_trace else 0.0
            
        ctx.is_hijacked = (
            get_active_hijacked_session(
                ctx.target_tab_id,
                sessions=hijacked_sessions,
            ) is not None
        )
        ctx.is_new_tab = ctx.target_tab_id not in initiated_tabs
        grammar_contract_signature = "|".join((
            f"protocol={bool(ctx.bridge_settings.get('use_native_grammar_protocol'))}",
            f"batch={bool(ctx.bridge_settings.get('use_native_grammar_batch_mode'))}",
            f"syntax={normalize_native_grammar_syntax_version(ctx.bridge_settings.get('native_grammar_syntax_version'))}",
        ))
        previous_grammar_signature = tab_grammar_signatures.get(ctx.target_tab_id)
        # If an established tab has no grammar signature (for example because
        # it predates this cache), refresh its contract once rather than letting
        # a changed runtime setting silently diverge from the model context.
        ctx.prompt_contract_changed = (
            not ctx.is_new_tab
            and bool(ctx.bridge_settings.get("use_native_grammar_protocol"))
            and (
                previous_grammar_signature is None
                or previous_grammar_signature != grammar_contract_signature
            )
        )
        registered_include_system_prompt = _registered_include_system_prompt(ctx.target_tab_id)
        prompt_contract_enabled = registered_include_system_prompt is not False
        effective_prompt_settings = get_effective_provider_prompt_settings(
            ctx.bridge_settings,
            effective_provider,
        )
        client_override_signature = _active_client_override_signature(
            ctx.bridge_settings,
            effective_provider,
        )
        client_override_needs_inject = (
            not ctx.is_hijacked
            and client_override_signature is not None
            and tab_client_override_signatures.get(ctx.target_tab_id)
            != client_override_signature
        )
        user_msg_count = sum(1 for m in ctx.messages if m.get("role") == "user")
        provider_tools = list(getattr(ctx, "provider_tools", None) or ctx.tools or [])
        mcp_server_catalog_text = format_mcp_server_catalog(ctx.mcp_server_catalog)
        tool_signature = get_tool_signature(provider_tools)
        if mcp_server_catalog_text:
            tool_signature = (
                f"{tool_signature}|mcp-catalog:"
                f"{hashlib.sha256(mcp_server_catalog_text.encode('utf-8')).hexdigest()}"
            )
        previous_tool_signature = tab_tool_signatures.get(ctx.target_tab_id)
        ctx.tools_changed = previous_tool_signature is not None and previous_tool_signature != tool_signature
        perf_signature = time.perf_counter() if perf_trace else 0.0

        ctx.is_second_turn_inject = (
            prompt_contract_enabled
            and effective_prompt_settings.get("backend_system_prompt_enabled")
            and ctx.bridge_settings.get("backend_system_prompt_second_turn_enabled")
            and not ctx.is_new_tab
            and user_msg_count == 2
            and ctx.target_tab_id not in second_turn_injected_tabs
        )

        # Stable manual turns only need the user text. A QA report arrives on a
        # later turn after the original stream was closed, but an existing tab
        # already has the initial tool contract. Keep the handoff compact unless
        # this is a new tab or the schema changed; the native parser fallback
        # handles a provider that omits the canonical `tool` token. An explicit
        # Dashboard user override is separate from the opt-in BackendOS
        # contract: deliver it once whenever its content changes, even for a
        # Client tab that declined generated persona/tool guidance.
        needs_prompt_contract = (
            (
                prompt_contract_enabled
                and (ctx.is_new_tab
                     or ctx.tools_changed
                     or ctx.prompt_contract_changed
                     or ctx.is_second_turn_inject)
            )
            or client_override_needs_inject
        )
        initial_prompt_settings = ctx.bridge_settings
        if not prompt_contract_enabled or suppress_text_tool_guidance:
            initial_prompt_settings = dict(ctx.bridge_settings)
        if not prompt_contract_enabled:
            # Do not let an explicit user override implicitly re-enable the
            # separate BackendOS persona that this Client tab opted out of.
            # Resolve the provider override first so its client-override
            # channel is preserved even though provider persona/tool guidance
            # remains disabled for this tab.
            initial_prompt_settings = get_effective_provider_prompt_settings(
                initial_prompt_settings,
                effective_provider,
            )
            initial_prompt_settings["backend_system_prompt_enabled"] = False
            initial_prompt_settings["gemini_prompt_profile_enabled"] = False
            initial_prompt_settings["provider_prompt_overrides"] = {}
        if suppress_text_tool_guidance:
            # The Electron composer selects the MCP connector as a
            # first-class app pill before inserting this prompt, or uploads
            # tools/grammar/prompt as runtime files. Do not retain
            # merge prose that refers to a generated textual tool contract we
            # intentionally omit on this route.
            initial_prompt_settings["backend_system_prompt_explain_merge_enabled"] = False
            if effective_provider == "gemini":
                initial_prompt_settings["gemini_prompt_profile_enabled"] = False
                initial_prompt_settings["gemini_runtime_opening_enabled"] = False
                if not is_gemini_file_upload:
                    initial_prompt_settings["gemini_mcp_enabled"] = True
        initial_system_prompt = (
            build_initial_system_prompt(
                ctx.system_msg,
                initial_prompt_settings,
                # The formatter intentionally emits user instructions only
                # for a new tab. A changed explicit override is the one
                # narrow established-tab exception: force that instruction
                # projection without changing the tab's actual lifecycle.
                is_new_tab=(ctx.is_new_tab or ctx.prompt_contract_changed or client_override_needs_inject),
                user_msg_count=user_msg_count,
                provider=effective_provider,
            )
            if needs_prompt_contract
            else ""
        )
        tool_guidance = build_tool_guidance(
            provider_tools,
            settings=ctx.bridge_settings,
        ) if (
            prompt_contract_enabled
            and not suppress_text_tool_guidance
            and (ctx.is_new_tab or ctx.tools_changed or ctx.prompt_contract_changed)
        ) else ""
        if tool_guidance and not suppress_text_tool_guidance:
            tool_guidance += mcp_server_catalog_text

        if (
            prompt_contract_enabled
            and not suppress_text_tool_guidance
            and ctx.tools_changed
            and previous_tool_signature
            and not tool_guidance
        ):
            tool_guidance = "\n\n[AVAILABLE TOOLS]\nNo tools are currently available for this turn. Do not emit tool calls."

        
        if ctx.is_hijacked:
            # The worker directive is injected when the worker is spawned or
            # explicitly reused. Do not append it to every subsequent tool
            # result; that repeats the full handoff contract on every turn and
            # makes the worker context grow without bound.
            ctx.final_prompt = numbered_msg
        elif (
            ctx.is_new_tab
            or ctx.tools_changed
            or ctx.prompt_contract_changed
            or ctx.is_second_turn_inject
            or client_override_needs_inject
        ) and (initial_system_prompt or tool_guidance):
            actual_tool_guidance = tool_guidance if (
                ctx.is_new_tab or ctx.tools_changed or ctx.prompt_contract_changed
            ) else ""
            ctx.final_prompt = f"{initial_system_prompt}{actual_tool_guidance}\n\n[TURN INPUT]\n{numbered_msg}"
            
            initiated_tabs.add(ctx.target_tab_id)
            tab_tool_signatures[ctx.target_tab_id] = tool_signature
            if ctx.is_second_turn_inject:
                second_turn_injected_tabs.add(ctx.target_tab_id)
        else:
            ctx.final_prompt = numbered_msg
            if ctx.is_new_tab:
                initiated_tabs.add(ctx.target_tab_id)
                tab_tool_signatures[ctx.target_tab_id] = tool_signature

        tab_grammar_signatures[ctx.target_tab_id] = grammar_contract_signature

        if suppress_text_tool_guidance and (ctx.is_new_tab or ctx.tools_changed):
            # Tool metadata still crosses the internal enqueue boundary for
            # client/tool correlation, but it is not rendered into ChatGPT or Gemini file upload.
            # Keep the cache synchronized so an established tab does not look
            # perpetually changed merely because its textual guidance is off.
            tab_tool_signatures[ctx.target_tab_id] = tool_signature

        if client_override_needs_inject:
            tab_client_override_signatures[ctx.target_tab_id] = (
                client_override_signature
            )
        elif not ctx.is_hijacked and client_override_signature is None:
            # A real turn with the feature disabled makes a later re-enable an
            # explicit new transition, even if it reuses identical text.
            tab_client_override_signatures.pop(ctx.target_tab_id, None)

        if perf_trace:
            log_to_file(
                "[Bridge][PERF] prompt detail "
                f"tab_ms={(perf_target - perf_started) * 1000:.1f} "
                f"pending_ms={(perf_pending - perf_target) * 1000:.1f} "
                f"qa_ms={(perf_qa - perf_pending) * 1000:.1f} "
                f"signature_ms={(perf_signature - perf_qa) * 1000:.1f} "
                f"render_ms={(time.perf_counter() - perf_signature) * 1000:.1f} "
                f"new_tab={ctx.is_new_tab} tools_changed={ctx.tools_changed}"
            )
                
        ctx.actual_enqueue_tab_id = ctx.target_tab_id
        if ctx.is_hijacked:
            worker_tab_info = hijacked_sessions.get(ctx.target_tab_id)
            ctx.actual_enqueue_tab_id = worker_tab_info[0] if worker_tab_info else ctx.target_tab_id

        _emit_prompt_trace(
            ctx,
            registered_provider=registered_provider,
            registered_include_system_prompt=registered_include_system_prompt,
            prompt_contract_enabled=prompt_contract_enabled,
            client_override_needs_inject=client_override_needs_inject,
            previous_tool_signature=previous_tool_signature,
            tool_signature=tool_signature,
            initial_system_prompt=initial_system_prompt,
            tool_guidance=tool_guidance,
        )
            
        return ctx
