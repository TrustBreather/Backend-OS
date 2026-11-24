import asyncio
import os
import httpx
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from bridge_core.auth import get_app_token, get_base_url
from bridge_core.logger import log_to_file
from bridge_core.pipeline.context import PipelineContext
from bridge_core.qa_gate import ack_claim, release_claim
from bridge_core.native_grammar_profiles import resolve_native_grammar_profile
from bridge_core.provider_lane_capabilities import (
    MODEL_CONTROL_BROWSER_OPTIONAL,
    resolve_provider_lane_capabilities,
)
from bridge_core.settings_manager import (
    is_gemini_mcp_enabled,
    is_gemini_file_upload_enabled,
    is_gemini_multi_block_tool_enabled,
    is_deepseek_file_upload_enabled,
    is_deepseek_multi_block_tool_enabled,
    is_qwen_file_upload_enabled,
    is_qwen_multi_block_tool_enabled,
)
from openai_bridge import (
    hijacked_sessions,
    clear_tab_routing_state,
)

class KernelDispatcher:
    @staticmethod
    async def _post_enqueue(
        client: httpx.AsyncClient,
        base_url: str,
        payload: dict,
        headers: dict,
        request_id: str,
    ):
        """Post an external job, recovering one stale internal HTTP connection.

        ``/swarm/external/enqueue`` is idempotent for the same client job id and
        request fingerprint.  That makes one fresh-connection retry safe when a
        pooled loopback connection is closed between chat turns or when the
        server accepts the enqueue but the response is lost.
        """

        try:
            return await client.post(
                "/swarm/external/enqueue",
                json=payload,
                headers=headers,
                timeout=30.0,
            )
        except httpx.TransportError as first_error:
            log_to_file(
                f"[Bridge] Internal enqueue transport error for {request_id}; "
                f"type={type(first_error).__name__}; detail={first_error!r}; "
                "retrying with a fresh connection."
            )

            retry_client = httpx.AsyncClient(base_url=base_url)
            try:
                retry_response = await retry_client.post(
                    "/swarm/external/enqueue",
                    json=payload,
                    headers=headers,
                    timeout=30.0,
                )
            except Exception as retry_error:
                log_to_file(
                    f"[Bridge] Internal enqueue retry failed for {request_id}; "
                    f"first_type={type(first_error).__name__}; "
                    f"retry_type={type(retry_error).__name__}; "
                    f"retry_detail={retry_error!r}"
                )
                raise
            finally:
                await retry_client.aclose()

            log_to_file(
                f"[Bridge] Internal enqueue recovered for {request_id}; "
                "fresh-connection retry returned a response."
            )
            return retry_response

    @staticmethod
    def _release_qa_gate(ctx: PipelineContext) -> None:
        if ctx.qa_gate_claim_id:
            release_claim(ctx.qa_gate_claim_id)
            ctx.qa_gate_claim_id = None

    @staticmethod
    def _ack_qa_gate(ctx: PipelineContext) -> None:
        if ctx.qa_gate_claim_id:
            ack_claim(ctx.qa_gate_claim_id)
            ctx.qa_gate_claim_id = None

    @staticmethod
    def _bind_chatgpt_client_tool_registry(
        ctx: PipelineContext,
        tab_id: int | None,
        *,
        root_session_id: str | None = None,
    ):
        """Bind the exact OpenAI request tool contract before Electron ChatGPT can submit it."""
        settings = getattr(ctx, "bridge_settings", None) or {}
        route_mode = str(getattr(ctx, "route_mode", "extension") or "extension").strip().lower()
        host_capabilities = resolve_provider_lane_capabilities(
            route_mode=route_mode,
            provider=None,
        )
        if not host_capabilities.direct_client_tool_continuation:
            return None
        has_client_tools = bool(list(getattr(ctx, "tools", None) or []))
        scanner_context_only = (
            settings.get("mcp_scanner_integration_enabled", True) is not False
            and not settings.get("chatgpt_hub_enabled", False)
        )
        if not has_client_tools and not scanner_context_only:
            return None
        if tab_id is None:
            return None

        from swarm_engine import swarm_engine as engine

        with engine.lock:
            tab = engine.tabs.get(int(tab_id))
            provider = str(getattr(tab, "provider", "") or "").strip().lower() if tab else ""
        if not provider:
            provider = str(settings.get("preferred_provider") or "").strip().lower()
        capabilities = resolve_provider_lane_capabilities(
            route_mode=route_mode,
            provider=provider,
            settings=settings,
        )
        if not capabilities.client_tool_registry:
            return None

        from bridge_core.behavior import get_delegation_broker

        broker = get_delegation_broker()
        try:
            registry = broker.bind_client_tool_registry(
                job_id=ctx.request_id,
                provider_worker_id=int(tab_id),
                tools=list(ctx.tools or []),
                visible_tool_indices=getattr(ctx, "provider_visible_client_tool_indices", None),
                mcp_server_catalog=list(getattr(ctx, "mcp_server_catalog", None) or []),
                root_session_id=root_session_id,
                conversation_key=str(getattr(ctx, "conversation_key", "") or ""),
                connector_name=str(
                    settings.get("backendos_connector_display_name") or "backend os"
                ),
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "TOOL_CONTINUATION_CONFLICT",
                    "message": str(exc),
                },
            ) from exc
        log_to_file(
            f"[Bridge] Bound ChatGPT client tool registry {registry.registry_id} "
            f"root={registry.root_session_id} job={ctx.request_id} tab={int(tab_id)} "
            f"tools={len(registry.tools)}"
        )
        return registry

    @staticmethod
    async def _supersede_abandoned_deferred_client_tool_job(
        ctx: PipelineContext,
        tab_id: int | None,
    ) -> None:
        """Terminalize one exact abandoned deferred turn before a fresh bind.

        ``attach_existing_provider_job`` continuations return from ``enqueue_job``
        before this helper is reached.  This path therefore represents fresh
        client intent only.  The broker query is intentionally strict: browser
        continuations and mixed/ambiguous pending state retain the existing
        bind guard instead of being silently superseded.
        """

        if tab_id is None:
            return
        route_mode = str(getattr(ctx, "route_mode", "extension") or "extension").strip().lower()
        if route_mode != "electron":
            return

        from bridge_core.behavior import get_delegation_broker

        broker = get_delegation_broker()
        try:
            pending = broker.get_pending_deferred_direct_tool_job_for_worker(int(tab_id))
        except ValueError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "TOOL_CONTINUATION_CONFLICT",
                    "message": str(exc),
                },
            ) from exc
        if pending is None or pending["job_id"] == ctx.request_id:
            return

        old_job_id = str(pending["job_id"])
        old_tab_id = int(pending["provider_worker_id"])
        recorded_provider = str(pending.get("provider") or "").strip().lower()

        # Broker records outlive Electron worker registrations. A numeric tab ID
        # can be reused by another provider after a restart/reconfiguration, so
        # the persisted provider is historical metadata, not current ownership.
        # Resolve the owner from the live BackendOS registration before sending
        # a lifecycle command to Electron.
        from swarm_engine import swarm_engine as engine

        with engine.lock:
            old_tab = engine.tabs.get(old_tab_id)
            old_registration_kind = str(
                getattr(old_tab, "registration_kind", "") or ""
            ).strip().lower()
            old_provider = str(
                getattr(old_tab, "provider", "") or ""
            ).strip().lower()

        if old_registration_kind != "electron" or not old_provider:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "TOOL_CONTINUATION_OWNER_UNAVAILABLE",
                    "message": (
                        f"Cannot safely supersede deferred provider job {old_job_id}: "
                        f"Electron Tab {old_tab_id} has no current registered provider owner."
                    ),
                    "tab_id": old_tab_id,
                    "recorded_provider": recorded_provider or None,
                },
            )

        if recorded_provider and recorded_provider != old_provider:
            log_to_file(
                f"[Bridge] Deferred job {old_job_id} records provider={recorded_provider}, "
                f"but Electron Tab {old_tab_id} is currently owned by provider={old_provider}; "
                "using the live worker owner to reconcile the reused tab ID."
            )

        from bridge_core.hosts import get_host_driver_for_tab

        try:
            await get_host_driver_for_tab(
                old_tab_id,
                settings=getattr(ctx, "bridge_settings", None) or {},
            ).cancel_task(
                tab_id=old_tab_id,
                task_id=old_job_id,
                provider=old_provider,
            )
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            # The physical worker is authoritative for whether this exact task
            # still exists.  If it is already absent, the broker state is stale
            # and can be terminalized safely.  Other host failures stay visible.
            if not (
                exc.status_code == 409
                and str(detail.get("code") or "") == "task_not_active"
            ):
                raise
            log_to_file(
                f"[Bridge] Deferred job {old_job_id} is already absent from Electron "
                f"Tab {old_tab_id}; reconciling stale client-tool state."
            )
        except Exception as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "TOOL_CONTINUATION_SUPERSEDE_FAILED",
                    "message": (
                        f"Could not cancel superseded deferred provider job {old_job_id}: "
                        f"{type(exc).__name__}: {exc}"
                    ),
                },
            ) from exc

        try:
            finalized = broker.finalize_direct_tool_job(
                old_job_id,
                reason="superseded_by_fresh_client_turn",
            )
            remaining = broker.get_pending_deferred_direct_tool_job_for_worker(old_tab_id)
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "TOOL_CONTINUATION_CLEANUP_FAILED",
                    "message": (
                        f"Superseded deferred job {old_job_id} was stopped, but its "
                        f"client-tool state could not be finalized: {type(exc).__name__}: {exc}"
                    ),
                },
            ) from exc
        if remaining is not None and remaining.get("job_id") == old_job_id:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "TOOL_CONTINUATION_CLEANUP_FAILED",
                    "message": (
                        f"Superseded deferred job {old_job_id} still owns pending client-tool state"
                    ),
                },
            )

        log_to_file(
            f"[Bridge] Superseded abandoned deferred client-tool job {old_job_id} on "
            f"Tab {old_tab_id} before fresh request {ctx.request_id}; "
            f"cancelled_calls={finalized['cancelled_calls']} "
            f"deactivated_registries={finalized['deactivated_registries']}"
        )

    @staticmethod
    async def enqueue_job(ctx: PipelineContext, client: httpx.AsyncClient) -> PipelineContext:
        base_url = get_base_url(ctx.request.url.port or 3210)
        route_mode = str(getattr(ctx, "route_mode", "extension") or "extension").strip().lower()
        host_capabilities = resolve_provider_lane_capabilities(
            route_mode=route_mode,
            provider=None,
        )

        if bool(getattr(ctx, "attach_existing_provider_job", False)):
            if not host_capabilities.deferred_provider_job_attach:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "DEFERRED_PROVIDER_ATTACH_CONFLICT",
                        "message": "Deferred client-tool continuation can only attach on the Electron route",
                    },
                )
            if not str(getattr(ctx, "job_id", "") or "").strip():
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "DEFERRED_PROVIDER_ATTACH_CONFLICT",
                        "message": "Deferred client-tool continuation is missing its original provider job",
                    },
                )
            if getattr(ctx, "target_tab_id", None) is None:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "DEFERRED_PROVIDER_ATTACH_CONFLICT",
                        "message": "Deferred client-tool continuation is missing its original provider tab",
                    },
                )
            log_to_file(
                f"[Bridge] Reusing existing provider job {ctx.job_id} on Tab {ctx.target_tab_id} "
                f"for deferred client-tool continuation at stream offset "
                f"{int(getattr(ctx, 'stream_resume_offset', 0) or 0)}"
            )
            return ctx

        def effective_grammar_id() -> str:
            settings = getattr(ctx, "bridge_settings", None) or {}
            if not settings.get("use_native_grammar_protocol", False):
                return "standard"
            return resolve_native_grammar_profile(settings.get("native_grammar_syntax_version")).id

        def provider_controls_for_tab(tab_id: int | None) -> tuple[str, str | None, str | None]:
            settings = getattr(ctx, "bridge_settings", None) or {}
            provider_id = ""
            if tab_id is not None:
                from swarm_engine import swarm_engine as engine

                with engine.lock:
                    tab = engine.tabs.get(int(tab_id))
                    if tab is not None:
                        provider_id = str(getattr(tab, "provider", "") or "").strip().lower()

            if not provider_id:
                provider_id = str(settings.get("preferred_provider") or "").strip().lower()

            provider_model = None
            reasoning_effort = None
            provider_model_control_mode = "pinned"
            provider_capabilities = resolve_provider_lane_capabilities(
                route_mode=route_mode,
                provider=provider_id,
                settings=settings,
            )
            if provider_capabilities.model_control_mode == MODEL_CONTROL_BROWSER_OPTIONAL:
                provider_model_control_mode = str(
                    settings.get("chatgpt_model_control_mode") or "auto"
                ).strip().lower()
            if (
                provider_capabilities.model_control_mode != MODEL_CONTROL_BROWSER_OPTIONAL
                or provider_model_control_mode == "pinned"
            ):
                provider_model = str(
                    settings.get(f"{provider_id}_model") or ""
                ).strip() or None
                reasoning_effort = str(
                    settings.get(f"{provider_id}_reasoning_effort") or ""
                ).strip().lower() or None

            return provider_id, provider_model, reasoning_effort

        _, provider_model, reasoning_effort = provider_controls_for_tab(
            ctx.actual_enqueue_tab_id
        )
        
        provider_tools = list(getattr(ctx, "provider_tools", None) or ctx.tools or [])
        enqueue_payload = {
            "text": ctx.final_prompt,
            "tools": provider_tools,
            "tool_choice": ctx.body.get("tool_choice"),
            "parallel_tool_calls": ctx.body.get("parallel_tool_calls"),
            "native_grammar_syntax_version": effective_grammar_id(),
            "client_job_id": ctx.request_id,
            "tab_id": ctx.actual_enqueue_tab_id,
            "parent_tab_id": ctx.target_tab_id if ctx.is_hijacked else None,
            "submit_enabled": False,
            "client_pacing_mode": str(
                getattr(ctx, "client_pacing_mode", "paced") or "paced"
            ),
            "is_new_tab": bool(getattr(ctx, "is_new_tab", False)),
            "mention_connector": True,
            "connector_name": ctx.bridge_settings.get("backendos_connector_display_name", "backend os"),
            "gemini_mcp_enabled": is_gemini_mcp_enabled(ctx.bridge_settings),
            "gemini_file_upload_enabled": is_gemini_file_upload_enabled(ctx.bridge_settings),
            "gemini_multi_block_tool_enabled": is_gemini_multi_block_tool_enabled(ctx.bridge_settings),
            "deepseek_file_upload_enabled": is_deepseek_file_upload_enabled(ctx.bridge_settings),
            "deepseek_multi_block_tool_enabled": is_deepseek_multi_block_tool_enabled(ctx.bridge_settings),
            "qwen_file_upload_enabled": is_qwen_file_upload_enabled(ctx.bridge_settings),
            "qwen_multi_block_tool_enabled": is_qwen_multi_block_tool_enabled(ctx.bridge_settings),
        }
        if (
            is_gemini_file_upload_enabled(ctx.bridge_settings)
            or is_deepseek_file_upload_enabled(ctx.bridge_settings)
            or is_qwen_file_upload_enabled(ctx.bridge_settings)
        ):
            from bridge_core.prompt_formatter import build_companion_artifacts

            companion_tools, companion_grammar = build_companion_artifacts(
                provider_tools,
                settings=ctx.bridge_settings,
                request_id=ctx.request_id,
            )
            enqueue_payload["companion_tools_content"] = companion_tools
            enqueue_payload["companion_grammar_content"] = companion_grammar
        if provider_model is not None:
            enqueue_payload["provider_model"] = provider_model
        if reasoning_effort is not None:
            enqueue_payload["reasoning_effort"] = reasoning_effort
        
        log_to_file(f"[Bridge] Pushing payload to Swarm Backend: {ctx.request_id} for Tab {ctx.actual_enqueue_tab_id} (Hub: {ctx.target_tab_id})")
        
        enqueue_headers = {"Authorization": f"Bearer {get_app_token()}"}
        client_tool_registry = None

        def deactivate_client_tool_registry() -> None:
            nonlocal client_tool_registry
            if client_tool_registry is None:
                return
            try:
                from bridge_core.behavior import get_delegation_broker

                get_delegation_broker().deactivate_client_tool_registry(
                    client_tool_registry.registry_id
                )
            except Exception as cleanup_error:
                log_to_file(
                    f"[Bridge] Failed to deactivate client tool registry after enqueue failure: "
                    f"{cleanup_error}"
                )
            client_tool_registry = None

        try:
            await KernelDispatcher._supersede_abandoned_deferred_client_tool_job(
                ctx,
                ctx.actual_enqueue_tab_id,
            )
            client_tool_registry = KernelDispatcher._bind_chatgpt_client_tool_registry(
                ctx,
                ctx.actual_enqueue_tab_id,
            )
            enqueue_payload["client_tool_mcp_lane"] = client_tool_registry is not None
            configured_result_mode = str(
                ctx.bridge_settings.get("chatgpt_client_tool_result_mode")
                or "browser_continuation"
            ).strip().lower()
            enqueue_payload["client_tool_result_mode"] = (
                "mcp_deferred_result"
                if client_tool_registry is not None
                and configured_result_mode == "mcp_deferred_result"
                else "browser_continuation"
            )
            # The OpenAI route and SwarmEngine share this BackendOS process.
            # Avoid a loopback HTTP enqueue on the hot local path where a local
            # control-plane client can otherwise wait behind the same engine
            # lock. Keep HTTP for custom/fake clients and explicit non-local use.
            use_direct_local_enqueue = (
                isinstance(client, httpx.AsyncClient)
                and str(getattr(ctx.request.url, "hostname", "") or "") in {"127.0.0.1", "localhost"}
                and int(ctx.request.url.port or 3210) == 3210
                and os.getenv("BACKENDOS_DIRECT_LOCAL_ENQUEUE", "1").strip().lower()
                not in {"0", "false", "no", "off"}
            )
            if use_direct_local_enqueue:
                from swarm_engine import swarm_engine as engine

                direct_result = await asyncio.to_thread(
                    engine.enqueue_external_task,
                    tab_id=enqueue_payload["tab_id"],
                    text=enqueue_payload["text"],
                    tools=enqueue_payload["tools"],
                    tool_choice=enqueue_payload["tool_choice"],
                    parallel_tool_calls=enqueue_payload["parallel_tool_calls"],
                    native_grammar_syntax_version=enqueue_payload["native_grammar_syntax_version"],
                    client_job_id=enqueue_payload["client_job_id"],
                    submit_enabled=enqueue_payload["submit_enabled"],
                    client_pacing_mode=enqueue_payload["client_pacing_mode"],
                    parent_tab_id=enqueue_payload["parent_tab_id"],
                    is_new_tab=enqueue_payload["is_new_tab"],
                    mention_connector=enqueue_payload["mention_connector"],
                    connector_name=enqueue_payload["connector_name"],
                    client_tool_mcp_lane=enqueue_payload["client_tool_mcp_lane"],
                    client_tool_result_mode=enqueue_payload["client_tool_result_mode"],
                    provider_model=enqueue_payload.get("provider_model"),
                    reasoning_effort=enqueue_payload.get("reasoning_effort"),
                    gemini_mcp_enabled=enqueue_payload.get("gemini_mcp_enabled"),
                    gemini_file_upload_enabled=enqueue_payload.get("gemini_file_upload_enabled"),
                    gemini_multi_block_tool_enabled=enqueue_payload.get("gemini_multi_block_tool_enabled"),
                    deepseek_file_upload_enabled=enqueue_payload.get("deepseek_file_upload_enabled"),
                    deepseek_multi_block_tool_enabled=enqueue_payload.get("deepseek_multi_block_tool_enabled"),
                    qwen_file_upload_enabled=enqueue_payload.get("qwen_file_upload_enabled"),
                    qwen_multi_block_tool_enabled=enqueue_payload.get("qwen_multi_block_tool_enabled"),
                    companion_tools_content=enqueue_payload.get("companion_tools_content"),
                    companion_grammar_content=enqueue_payload.get("companion_grammar_content"),
                )
                if direct_result.get("status") == "error":
                    enqueue_res = httpx.Response(
                        int(direct_result.get("http_status", 409)),
                        json={"detail": direct_result.get("message", "External enqueue failed")},
                        request=httpx.Request("POST", f"{base_url}/swarm/external/enqueue"),
                    )
                else:
                    enqueue_res = httpx.Response(
                        200,
                        json=direct_result,
                        request=httpx.Request("POST", f"{base_url}/swarm/external/enqueue"),
                    )
            else:
                enqueue_res = await KernelDispatcher._post_enqueue(
                    client,
                    base_url,
                    enqueue_payload,
                    enqueue_headers,
                    ctx.request_id,
                )
            
            if enqueue_res.status_code == 404:
                # The exact parent tab disappeared. Never carry its QA report
                # into an auto-provisioned replacement Main LLM.
                KernelDispatcher._release_qa_gate(ctx)
                ctx.qa_gate_prompt = ""
                if ctx.is_hijacked:
                    log_to_file(f"[Bridge] Worker Tab {ctx.actual_enqueue_tab_id} is dead (404). Un-hijacking Hub Tab {ctx.target_tab_id}.")
                    if ctx.target_tab_id in hijacked_sessions:
                        del hijacked_sessions[ctx.target_tab_id]
                
                replacement_source = None
                new_tab_id = None
                if not ctx.is_hijacked:
                    from bridge_core.hosts import get_host_driver

                    host_driver = get_host_driver(
                        route_mode,
                        settings=ctx.bridge_settings,
                    )
                    try:
                        new_tab_id = await host_driver.recover_missing_target(
                            client,
                            failed_tab_id=ctx.actual_enqueue_tab_id,
                            require_stream_sync=ctx.stream,
                            preferred_provider=(
                                getattr(ctx, "requested_provider", None)
                                or ctx.bridge_settings.get("preferred_provider")
                            ),
                            preferred_worker_tab_id=(
                                None
                                if getattr(ctx, "requested_profile_id", None)
                                else ctx.bridge_settings.get("preferred_provider_worker_tab_id")
                            ),
                            requested_profile_id=getattr(ctx, "requested_profile_id", None),
                        )
                        if new_tab_id is not None:
                            replacement_source = f"{host_driver.name}_host"
                            log_to_file(
                                f"[Bridge] Recovered missing route on host={host_driver.name}: "
                                f"{ctx.actual_enqueue_tab_id}->{new_tab_id}."
                            )
                    except HTTPException as exc:
                        deactivate_client_tool_registry()
                        detail = exc.detail if isinstance(exc.detail, dict) else {}
                        code = detail.get("code", "provider_host_route_unavailable")
                        if code == "MANUAL_CLIENT_QUARANTINED":
                            code = "manual_client_quarantined"
                        error = {
                            "message": detail.get("message", str(exc.detail)),
                            "type": "api_error",
                            "code": code,
                        }
                        for key in ("tab_id", "recovery", "provider"):
                            if key in detail:
                                error[key] = detail[key]
                        return JSONResponse(
                            status_code=exc.status_code,
                            content={"error": error},
                        )

                if new_tab_id:
                    if ctx.is_hijacked:
                        worker_tab_info = hijacked_sessions.get(ctx.target_tab_id)
                        worker_job_id = worker_tab_info[1] if worker_tab_info else "unknown"
                        hijacked_sessions[ctx.target_tab_id] = (new_tab_id, worker_job_id)
                        log_to_file(f"[Bridge] Re-hijacked Hub Tab {ctx.target_tab_id} to new Worker Tab {new_tab_id}.")
                    else:
                        ctx.target_tab_id = new_tab_id

                        # The replacement can be a newly provisioned browser
                        # or a manual Client that registered while the old tab
                        # disappeared. Rebuild against the authoritative
                        # selected tab so its prompt policy and tool contract
                        # are applied to that tab, not the dead route.
                        from bridge_core.pipeline.prompt_builder import PromptBuilder
                        request_id = ctx.request_id
                        ctx.image_payloads = []
                        ctx = await PromptBuilder.build_final_payload(ctx, client)
                        ctx.request_id = request_id

                    enqueue_payload["tab_id"] = new_tab_id
                    enqueue_payload["text"] = ctx.final_prompt
                    enqueue_payload["tools"] = list(
                        getattr(ctx, "provider_tools", None) or ctx.tools or []
                    )
                    enqueue_payload["tool_choice"] = ctx.body.get("tool_choice")
                    enqueue_payload["parallel_tool_calls"] = ctx.body.get("parallel_tool_calls")
                    enqueue_payload["native_grammar_syntax_version"] = effective_grammar_id()
                    if (
                        is_gemini_file_upload_enabled(ctx.bridge_settings)
                        or is_deepseek_file_upload_enabled(ctx.bridge_settings)
                        or is_qwen_file_upload_enabled(ctx.bridge_settings)
                    ):
                        from bridge_core.prompt_formatter import build_companion_artifacts

                        companion_tools, companion_grammar = build_companion_artifacts(
                            enqueue_payload["tools"],
                            settings=ctx.bridge_settings,
                            request_id=ctx.request_id,
                        )
                        enqueue_payload["companion_tools_content"] = companion_tools
                        enqueue_payload["companion_grammar_content"] = companion_grammar
                    _, provider_model, reasoning_effort = provider_controls_for_tab(new_tab_id)
                    enqueue_payload.pop("provider_model", None)
                    enqueue_payload.pop("reasoning_effort", None)
                    if provider_model is not None:
                        enqueue_payload["provider_model"] = provider_model
                    if reasoning_effort is not None:
                        enqueue_payload["reasoning_effort"] = reasoning_effort
                    client_tool_registry = KernelDispatcher._bind_chatgpt_client_tool_registry(
                        ctx,
                        new_tab_id,
                        root_session_id=(
                            client_tool_registry.root_session_id
                            if client_tool_registry is not None
                            else None
                        ),
                    )
                    enqueue_res = await KernelDispatcher._post_enqueue(
                        client,
                        base_url,
                        enqueue_payload,
                        enqueue_headers,
                        ctx.request_id,
                    )
                    if enqueue_res.status_code == 200:
                        log_to_file(
                            f"[Bridge] Re-enqueue after {replacement_source or 'replacement'} "
                            f"succeeded. Tab: {new_tab_id}"
                        )
                        ctx.job_id = enqueue_res.json().get("job_id")
                        log_to_file(
                            f"[Bridge] Job created after {replacement_source or 'replacement'}: "
                            f"{ctx.job_id}"
                        )
                        return ctx

                    err_detail = enqueue_res.text[:100]
                    log_to_file(
                        f"[Bridge] Re-enqueue after {replacement_source or 'replacement'} "
                        f"failed: {err_detail}"
                    )
                    deactivate_client_tool_registry()
                    return JSONResponse(
                        status_code=503,
                        content={
                            "error": {
                                "message": (
                                    "Replacement route was selected but enqueue failed: "
                                    f"{err_detail}"
                                ),
                                "type": "api_error",
                            }
                        },
                    )

                err_detail = enqueue_res.json().get("detail", "Tab not found or closed")
                if ctx.is_hijacked:
                    log_to_file(f"[Bridge] Worker Tab {ctx.actual_enqueue_tab_id} is dead. Propagating 404 to Hub {ctx.target_tab_id} without cleaning Hub state.")
                else:
                    log_to_file(f"[Bridge] Hub Tab {ctx.target_tab_id} is dead. Propagating 404. Cleaning routing state.")
                    clear_tab_routing_state(ctx.target_tab_id)
                KernelDispatcher._release_qa_gate(ctx)
                deactivate_client_tool_registry()
                return JSONResponse(status_code=404, content={"error": {"message": err_detail, "type": "invalid_request_error", "code": "model_not_found"}})
                    
            enqueue_res.raise_for_status()
            ctx.job_id = enqueue_res.json().get("job_id")
            log_to_file(f"[Bridge] Job created in Swarm Backend: {ctx.job_id}")
            KernelDispatcher._ack_qa_gate(ctx)
            return ctx
            
        except HTTPException as e:
            KernelDispatcher._release_qa_gate(ctx)
            deactivate_client_tool_registry()
            detail = e.detail if isinstance(e.detail, dict) else {}
            message = str(detail.get("message") or e.detail or "Request lifecycle conflict")
            code = str(detail.get("code") or "TOOL_CONTINUATION_CONFLICT")
            log_to_file(
                f"[Bridge] Request lifecycle error for {ctx.request_id}; "
                f"status={e.status_code}; code={code}; detail={message}"
            )
            return JSONResponse(
                status_code=e.status_code,
                content={
                    "error": {
                        "message": message,
                        "type": (
                            "invalid_request_error"
                            if 400 <= int(e.status_code) < 500
                            else "api_error"
                        ),
                        "code": code,
                    }
                },
            )
        except httpx.HTTPStatusError as e:
            KernelDispatcher._release_qa_gate(ctx)
            deactivate_client_tool_registry()
            err_text = e.response.text
            log_to_file(f"[Bridge] Error calling Swarm Backend HTTP Status: {e.response.status_code} - {err_text}")
            return JSONResponse(status_code=500, content={"error": {"message": f"Backend Error: {err_text}", "type": "api_error"}})
        except Exception as e:
            KernelDispatcher._release_qa_gate(ctx)
            deactivate_client_tool_registry()
            cause = e.__cause__ or e.__context__
            cause_detail = (
                f" cause={type(cause).__name__}:{cause!r}"
                if cause is not None
                else ""
            )
            log_to_file(
                f"[Bridge] Error calling Swarm Backend for {ctx.request_id}; "
                f"type={type(e).__name__}; detail={e!r}{cause_detail}"
            )
            return JSONResponse(status_code=500, content={"error": {"message": "Failed to connect to internal Swarm Backend", "type": "api_error"}})
