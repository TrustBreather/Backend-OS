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
    async def enqueue_job(ctx: PipelineContext, client: httpx.AsyncClient) -> PipelineContext:
        base_url = get_base_url(ctx.request.url.port or 3210)
        route_mode = str(getattr(ctx, "route_mode", "extension") or "extension").strip().lower()

        def effective_grammar_id() -> str:
            settings = getattr(ctx, "bridge_settings", None) or {}
            if not settings.get("use_native_grammar_protocol", False):
                return "standard"
            return resolve_native_grammar_profile(settings.get("native_grammar_syntax_version")).id
        
        enqueue_payload = {
            "text": ctx.final_prompt,
            "tools": ctx.tools,
            "tool_choice": ctx.body.get("tool_choice"),
            "parallel_tool_calls": ctx.body.get("parallel_tool_calls"),
            "native_grammar_syntax_version": effective_grammar_id(),
            "client_job_id": ctx.request_id,
            "tab_id": ctx.actual_enqueue_tab_id,
            "parent_tab_id": ctx.target_tab_id if ctx.is_hijacked else None,
            "submit_enabled": False,
            "is_new_tab": bool(getattr(ctx, "is_new_tab", False))
        }
        
        log_to_file(f"[Bridge] Pushing payload to Swarm Backend: {ctx.request_id} for Tab {ctx.actual_enqueue_tab_id} (Hub: {ctx.target_tab_id})")
        
        enqueue_headers = {"Authorization": f"Bearer {get_app_token()}"}

        try:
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
                    parent_tab_id=enqueue_payload["parent_tab_id"],
                    is_new_tab=enqueue_payload["is_new_tab"],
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
                            preferred_provider=ctx.bridge_settings.get("preferred_provider"),
                        )
                        if new_tab_id is not None:
                            replacement_source = f"{host_driver.name}_host"
                            log_to_file(
                                f"[Bridge] Recovered missing route on host={host_driver.name}: "
                                f"{ctx.actual_enqueue_tab_id}->{new_tab_id}."
                            )
                    except HTTPException as exc:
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
                    enqueue_payload["tools"] = ctx.tools
                    enqueue_payload["tool_choice"] = ctx.body.get("tool_choice")
                    enqueue_payload["parallel_tool_calls"] = ctx.body.get("parallel_tool_calls")
                    enqueue_payload["native_grammar_syntax_version"] = effective_grammar_id()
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
                return JSONResponse(status_code=404, content={"error": {"message": err_detail, "type": "invalid_request_error", "code": "model_not_found"}})
                    
            enqueue_res.raise_for_status()
            ctx.job_id = enqueue_res.json().get("job_id")
            log_to_file(f"[Bridge] Job created in Swarm Backend: {ctx.job_id}")
            KernelDispatcher._ack_qa_gate(ctx)
            return ctx
            
        except httpx.HTTPStatusError as e:
            KernelDispatcher._release_qa_gate(ctx)
            err_text = e.response.text
            log_to_file(f"[Bridge] Error calling Swarm Backend HTTP Status: {e.response.status_code} - {err_text}")
            return JSONResponse(status_code=500, content={"error": {"message": f"Backend Error: {err_text}", "type": "api_error"}})
        except Exception as e:
            KernelDispatcher._release_qa_gate(ctx)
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
