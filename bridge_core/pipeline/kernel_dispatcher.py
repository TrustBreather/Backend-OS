import httpx
from fastapi.responses import JSONResponse
from bridge_core.auth import get_app_token, get_base_url
from bridge_core.logger import log_to_file
from bridge_core.pipeline.context import PipelineContext
from bridge_core.qa_gate import ack_claim, release_claim
from openai_bridge import (
    hijacked_sessions,
    _provision_new_tab,
    find_registered_manual_client_tab_id,
    ManualClientQuarantined,
    manual_client_quarantined_detail,
    set_cached_tab_id,
    clear_tab_routing_state,
    BRIDGE_WORKER_ROLE,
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
        
        enqueue_payload = {
            "text": ctx.final_prompt,
            "client_job_id": ctx.request_id,
            "tab_id": ctx.actual_enqueue_tab_id,
            "parent_tab_id": ctx.target_tab_id if ctx.is_hijacked else None,
            "submit_enabled": False
        }
        
        log_to_file(f"[Bridge] Pushing payload to Swarm Backend: {ctx.request_id} for Tab {ctx.actual_enqueue_tab_id} (Hub: {ctx.target_tab_id})")
        
        enqueue_headers = {"Authorization": f"Bearer {get_app_token()}"}

        try:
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
                if not ctx.is_hijacked:
                    # The enqueue endpoint is authoritative. Drop an invalid
                    # optimistic cache before recovery or error propagation so
                    # the next request can discover a replacement worker.
                    set_cached_tab_id(None)

                if ctx.is_hijacked:
                    log_to_file(f"[Bridge] Worker Tab {ctx.actual_enqueue_tab_id} is dead (404). Un-hijacking Hub Tab {ctx.target_tab_id}.")
                    if ctx.target_tab_id in hijacked_sessions:
                        del hijacked_sessions[ctx.target_tab_id]
                
                replacement_source = None
                new_tab_id = None
                if not ctx.is_hijacked:
                    # A popup Client can reconnect between target selection and
                    # this authoritative enqueue check. Reuse that explicit
                    # primary session before considering the legacy missing-
                    # worker fallback, regardless of its current task state.
                    try:
                        new_tab_id = await find_registered_manual_client_tab_id(client)
                    except ManualClientQuarantined as exc:
                        detail = manual_client_quarantined_detail(exc.tab_id)
                        log_to_file(
                            f"[Bridge] Replacement route blocked: manual Client "
                            f"Tab {exc.tab_id} is quarantined after stream timeout."
                        )
                        return JSONResponse(
                            status_code=503,
                            content={
                                "error": {
                                    "message": detail["message"],
                                    "type": "api_error",
                                    "code": "manual_client_quarantined",
                                    "tab_id": detail["tab_id"],
                                    "recovery": detail["recovery"],
                                }
                            },
                        )
                    if new_tab_id is not None:
                        replacement_source = "manual_client"
                        log_to_file(
                            f"[Bridge] Recovered primary route after 404 via "
                            f"registered manual Client Tab {new_tab_id}."
                        )

                if new_tab_id is None and ctx.bridge_settings.get("auto_provision_on_missing", False):
                    log_to_file(
                        "[Bridge] Tab is dead (404). No replacement manual "
                        "Client found; auto_provision_on_missing=ON -> "
                        "Re-provisioning..."
                    )
                    new_tab_id = await _provision_new_tab(
                        client,
                        role=BRIDGE_WORKER_ROLE,
                        # This is a replacement primary bridge tab. Keep its
                        # stream capability independent of the failed turn so
                        # future streaming turns can reuse it.
                        enable_stream_sync=True,
                        provider=ctx.bridge_settings.get("preferred_provider", "deepseek"),
                    )
                    if new_tab_id:
                        replacement_source = "auto_provision"

                if new_tab_id:
                    if ctx.is_hijacked:
                        worker_tab_info = hijacked_sessions.get(ctx.target_tab_id)
                        worker_job_id = worker_tab_info[1] if worker_tab_info else "unknown"
                        hijacked_sessions[ctx.target_tab_id] = (new_tab_id, worker_job_id)
                        log_to_file(f"[Bridge] Re-hijacked Hub Tab {ctx.target_tab_id} to new Worker Tab {new_tab_id}.")
                    else:
                        ctx.target_tab_id = new_tab_id
                        set_cached_tab_id(new_tab_id)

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
                    enqueue_res = await KernelDispatcher._post_enqueue(
                        client,
                        base_url,
                        enqueue_payload,
                        enqueue_headers,
                        ctx.request_id,
                    )
                    if enqueue_res.status_code == 200:
                        if not ctx.is_hijacked:
                            set_cached_tab_id(new_tab_id)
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

                if ctx.bridge_settings.get("auto_provision_on_missing", False):
                    log_to_file("[Bridge] Auto-provision failed (Extension offline?). Returning 503.")
                    return JSONResponse(status_code=503, content={"error": {"message": "No worker available and auto-provision failed. Is Extension connected?", "type": "api_error", "code": "no_worker"}})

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
