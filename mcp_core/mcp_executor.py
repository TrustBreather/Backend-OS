import asyncio
import base64
import json
import logging
import os
from typing import Any, Dict, List
from fastapi import HTTPException, Request

from jobs import artifacts_dir

logger = logging.getLogger('mcp_sse_router')

from mcp_core.mcp_shared import ensure_default_job, os_heavy_semaphore
from bridge_core.backend_tool_registry import backend_tool_registry

from api.models import (
    Policy,
    FsWriteRequest,
    TermStartRequest,
    TermSendRequest,
    TermReadRequest,
    UISnapshotRequest,
    UIClickRequest,
    UITypeRequest,
    UIFindTextRequest,
    UIKeyRequest,
    UIWaitTextRequest,
    UIClickTextRequest,
)
from api.deps import auth_dep
from jobs import (
    job_dir,
    artifacts_dir,
    append_event,
)

# Tool implementations are now in their respective routers
from api.routers.fs import fs_write, fs_replace
from api.routers.term import term_start, term_send, term_read, term_stop
from api.routers.ui import ui_snapshot, ui_click, ui_type, ui_find_text, ui_key, ui_wait_text, ui_click_text
from api.routers.jobs import execute_plan

# UI Computer Use V2 — import new tool handlers (graceful degradation if not available)
try:
    from api.routers.ui import (
        ui_observe, ui_click_element, ui_type_text,
        ui_wait_condition, ui_verify, ui_scroll,
        ui_focus_window, ui_list_windows,
        ui_seek, ui_heal,
        ui_drag_within, ui_draw_line, ui_action_chain,
        ui_engine_step, ui_engine_run, ui_engine_context,
        ui_engine_debug_trace, ui_engine_diagnose, ui_engine_reset_context,
    )
    _CU_MCP_AVAILABLE = True
except ImportError:
    _CU_MCP_AVAILABLE = False


async def execute_mcp_tool(
    tool_name: str, args: Dict[str, Any], request: Request
) -> tuple[List[Dict[str, Any]], bool]:
    """
    Executes the specified tool by bridging to internal BackendOS functions.
    Runs blocking operations in an executor thread to prevent SSE loop starvation.
    """
    # Resolve job context with persistent smart default
    job_id = args.get("job_id")
    if not job_id:
        job_id = "mcp_default_session"

    ensure_default_job()
    blocks: List[Dict[str, Any]] = []

    try:
        # The Core Tool Registry owns the backend-native QA-safe tools. MCP
        # remains a transport/compatibility adapter for those capabilities.
        if backend_tool_registry.has(tool_name):
            return await backend_tool_registry.execute(tool_name, args, request)

        import json

        if tool_name == "launch_as_worker":
            from bridge_core.behavior.delegation_broker import get_delegation_broker
            from bridge_core.hosts import (
                get_host_driver_for_settings,
                get_host_driver_for_tab,
            )
            from bridge_core.settings_manager import get_bridge_settings
            import uuid
            broker = get_delegation_broker()

            task_desc = str(args.get("task") or "").strip()
            if not task_desc:
                blocks.append({"type": "text", "text": json.dumps({"status": "error", "message": "Missing required 'task' argument"}, ensure_ascii=False)})
                return blocks, True

            provider = str(args.get("provider") or "gemini").strip().lower()
            if provider not in ("gemini", "deepseek"):
                blocks.append({"type": "text", "text": json.dumps({"status": "error", "code": "INVALID_PROVIDER", "message": "Unsupported worker provider"})})
                return blocks, True

            requested_tab_id = args.get("tab_id")
            close_after_harvest = bool(args.get("close_after_harvest", False))
            target_job_id = args.get("job_id") or f"job_worker_{uuid.uuid4().hex[:8]}"
            bridge_settings = get_bridge_settings()
            root_id = args.get("root_session_id") or (request.headers.get("x-root-session-id") if request and hasattr(request, "headers") else None)
            root = broker.get_root_session(root_id) if root_id else None
            if root_id and root is None:
                blocks.append({"type": "text", "text": json.dumps({
                    "status": "error",
                    "code": "WORKER_DISPATCH_FAILED",
                    "message": "Requested root_session_id does not exist",
                }, ensure_ascii=False)})
                return blocks, True
            try:
                if root is not None and root.hub_tab_id is not None:
                    # A delegated child stays on the physical host that owns
                    # its existing root/hub tab even if settings later change.
                    host_driver = get_host_driver_for_tab(
                        root.hub_tab_id,
                        settings=bridge_settings,
                    )
                else:
                    # A standalone launch is a new session. Current settings
                    # choose its host; an explicit tab_id is only a candidate
                    # within that host and cannot override the active route.
                    host_driver = get_host_driver_for_settings(bridge_settings)
            except HTTPException as exc:
                detail = exc.detail if isinstance(exc.detail, dict) else {}
                blocks.append({"type": "text", "text": json.dumps({
                    "status": "error",
                    "code": detail.get("code", "UNSUPPORTED_HOST_ROUTE"),
                    "message": detail.get(
                        "message",
                        "Worker delegation is not available for the selected host route",
                    ),
                }, ensure_ascii=False)})
                return blocks, True

            if broker.get_worker_lease_by_job_id(target_job_id):
                blocks.append({"type": "text", "text": json.dumps({"status": "error", "code": "DUPLICATE_JOB_ID", "message": "Worker job_id is already leased"})})
                return blocks, True

            # Select, enqueue and create the lease while the tab registry is locked,
            # so a stale/busy/mismatched tab cannot produce a phantom success.
            from swarm_engine import swarm_engine as engine, WORKER_STALE_TTL_SECONDS
            import time
            target_worker_tab_id = None
            lease = None
            try:
                with engine.lock:
                    if target_job_id in engine.external_job_metadata or target_job_id in engine.external_results:
                        raise ValueError("Worker job_id already exists in external job state")
                    if requested_tab_id is not None:
                        target_worker_tab_id = int(requested_tab_id)
                        candidates = [(target_worker_tab_id, engine.tabs.get(target_worker_tab_id))]
                    else:
                        candidates = list(engine.tabs.items())
                    selected = next((int(t_id) for t_id, tab in candidates
                        if tab is not None
                        and str(getattr(tab, "provider", "") or "").lower() == provider
                        and host_driver.owns_registration_kind(
                            getattr(tab, "registration_kind", None)
                        )
                        and str(getattr(tab, "status", "") or "").lower() == "idle"
                        and (time.time() - tab.last_seen) < WORKER_STALE_TTL_SECONDS
                        and tab.current_task_payload is None
                        and not engine.pending_injections.get(int(t_id))), None)
                    if selected is not None:
                        target_worker_tab_id = selected
                        prior_queue_size = len(engine.pending_injections.get(selected, []))
                        try:
                            # The queue is authoritative for actual dispatch; create
                            # a lease only once the enqueue operation succeeds.
                            engine._queue_injection_no_lock(
                                tab_id=selected,
                                prompt=task_desc,
                                mission_id=f"mcp_{uuid.uuid4().hex[:6]}",
                                step_id="mcp_step",
                                task_id=target_job_id,
                                submit_enabled=True,
                            )
                            if root is None:
                                root = broker.create_root_session(
                                    owner_type="client_harness",
                                    hub_provider="chatgpt",
                                    connector_profile="backendos_hub"
                                )
                            lease = broker.create_worker_lease(
                                root_session_id=root.root_session_id,
                                job_id=target_job_id,
                                provider=provider,
                                provider_worker_id=selected,
                            )
                        except Exception:
                            # Undo only entries from this attempt, preserving the
                            # existing FIFO and other clients' pending jobs.
                            del engine.pending_injections.get(selected, [])[prior_queue_size:]
                            raise
                        if root.hub_tab_id is not None:
                            engine.external_parent_tabs[target_job_id] = root.hub_tab_id
                        engine.external_job_metadata[target_job_id] = {
                            "one_shot": close_after_harvest,
                            "tab_id": selected,
                        }
                        engine.save_state()
            except Exception as dispatch_err:
                logger.warning(f"[MCP Executor] Worker dispatch rejected: {dispatch_err}")
                blocks.append({"type": "text", "text": json.dumps({"status": "error", "code": "WORKER_DISPATCH_FAILED", "message": str(dispatch_err)}, ensure_ascii=False)})
                return blocks, True

            if lease is None:
                blocks.append({"type": "text", "text": json.dumps({"status": "error", "code": "NO_IDLE_WORKER", "message": f"No idle {provider} worker tab available"})})
                return blocks, True

            res = {
                "status": "success",
                "lease_id": lease.worker_session_id,
                "provider": lease.provider,
                "job_id": lease.job_id,
                "tab_id": target_worker_tab_id,
                "root_session_id": lease.root_session_id,
                "dispatched": True,
                "message": f"Worker leased for {provider} on task: {task_desc[:60]}"
            }
            blocks.append({"type": "text", "text": json.dumps(res, ensure_ascii=False)})

        elif tool_name == "close_worker":
            from bridge_core.behavior.delegation_broker import get_delegation_broker
            broker = get_delegation_broker()
            lease_id = args.get("lease_id") or args.get("worker_session_id") or ""
            tab_id = args.get("tab_id")
            reason = str(args.get("reason") or "closed_by_hub")

            existing_lease = (
                broker.get_worker_lease(lease_id)
                or broker.get_worker_lease_by_job_id(lease_id)
            )
            worker_tab_id = (
                existing_lease.provider_worker_id
                if existing_lease is not None
                else (int(tab_id) if tab_id is not None else None)
            )
            lease = broker.close_worker_lease(lease_id, reason=reason)
            retirement = None
            retirement_error = None
            if worker_tab_id is not None:
                # Shared task state remains authoritative in SwarmEngine, while
                # the physical provider surface is owned by the tab's HostDriver.
                try:
                    from swarm_engine import swarm_engine as engine
                    engine.recover_tab_task(worker_tab_id, "cancel")
                except Exception as exc:
                    logger.warning(
                        "[MCP Executor] close_worker task cancellation failed for tab %s: %s",
                        worker_tab_id,
                        exc,
                    )

                try:
                    from bridge_core.hosts import get_host_driver_for_tab
                    from bridge_core.settings_manager import get_bridge_settings

                    retirement = await get_host_driver_for_tab(
                        worker_tab_id,
                        settings=get_bridge_settings(),
                    ).retire_worker(
                        tab_id=worker_tab_id,
                        replacement_tab_id=None,
                        reason=reason,
                    )
                except HTTPException as exc:
                    detail = exc.detail if isinstance(exc.detail, dict) else {}
                    retirement_error = {
                        "code": detail.get("code", "WORKER_RETIRE_FAILED"),
                        "message": detail.get("message", str(exc.detail)),
                    }
                except Exception as exc:
                    retirement_error = {
                        "code": "WORKER_RETIRE_FAILED",
                        "message": str(exc),
                    }

            if retirement_error is not None:
                res = {
                    "status": "error",
                    "code": "WORKER_RETIRE_FAILED",
                    "message": retirement_error["message"],
                    "retirement_error": retirement_error,
                    "lease_id": lease.worker_session_id if lease else lease_id,
                    "tab_id": worker_tab_id,
                    "state": lease.state if lease else "not_found",
                    "reason": reason,
                }
                blocks.append({"type": "text", "text": json.dumps(res, ensure_ascii=False)})
                return blocks, True

            if lease:
                res = {
                    "status": "closed",
                    "lease_id": lease.worker_session_id,
                    "provider": lease.provider,
                    "tab_id": lease.provider_worker_id,
                    "state": lease.state,
                    "reason": reason
                }
                if retirement is not None:
                    res["retirement"] = retirement
            else:
                res = {
                    "status": "not_found",
                    "lease_id": lease_id,
                    "message": f"Worker lease '{lease_id}' not found"
                }
                if retirement is not None:
                    res["retirement"] = retirement
            blocks.append({"type": "text", "text": json.dumps(res, ensure_ascii=False)})

        elif tool_name == "fs_write":
            w_req = FsWriteRequest(
                job_id=job_id,
                path=args.get("path", ""),
                content=args.get("content", ""),
                encoding=args.get("encoding", "utf-8"),
                overwrite=args.get("overwrite", True),
            )
            w_resp = await asyncio.to_thread(fs_write, w_req)

            if type(w_resp).__name__ == "JSONResponse":
                import json
                body = json.loads(w_resp.body.decode('utf-8'))
                out_text = f"Status: FAILED\nSummary: {body.get('summary', 'Unknown error')}"
            else:
                out_text = f"Status: {w_resp.status}\nSummary: {w_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "fs_replace":
            from api.models import FsReplaceRequest
            r_req = FsReplaceRequest(
                job_id=job_id,
                path=args.get("path", ""),
                replacements=args.get("replacements", [])
            )
            r_resp = await asyncio.to_thread(fs_replace, r_req, request)
            if type(r_resp).__name__ == "JSONResponse":
                import json
                body = json.loads(r_resp.body.decode('utf-8'))
                out_text = f"Status: FAILED\nSummary: {body.get('summary', 'Unknown error')}"
            else:
                out_text = f"Status: {r_resp.status}\nSummary: {r_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "term_start":
            ts_req = TermStartRequest(
                job_id=job_id,
                command=args.get("command", ""),
                cwd=args.get("cwd", "."),
                shell=args.get("shell", "powershell"),
                timeout_sec=args.get("timeout_sec", 900),
            )
            async with os_heavy_semaphore:
                ts_resp = await asyncio.to_thread(term_start, ts_req)

            out_text = f"Status: {ts_resp.status}\nSession ID: {ts_resp.session_id}\nSummary: {ts_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "term_send":
            tse_req = TermSendRequest(
                job_id=job_id,
                session_id=args.get("session_id", ""),
                input_data=args.get("input_data"),
                append_newline=args.get("append_newline", True),
                expect_regex=args.get("expect_regex"),
                expect_timeout_ms=args.get("expect_timeout_ms", 5000),
                auto_reply=args.get("auto_reply"),
            )
            tse_resp = await asyncio.to_thread(term_send, tse_req)

            out_text = f"Status: {tse_resp.status}\nSummary: {tse_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "term_read":
            tr_req = TermReadRequest(
                job_id=job_id,
                session_id=args.get("session_id", ""),
                max_bytes=args.get("max_bytes", 65536),
                wait_ms=args.get("wait_ms", 0),
                offset=args.get("offset", 0),
                stdout_offset=args.get("stdout_offset"),
                stderr_offset=args.get("stderr_offset"),
            )
            tr_resp = await asyncio.to_thread(term_read, tr_req)

            out_text = f"Status: {tr_resp.status}\nComplete: {tr_resp.is_complete}\nOutput:\n{tr_resp.output}"
            if tr_resp.stderr:
                out_text += f"\nStderr:\n{tr_resp.stderr}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "term_stop":
            from api.models import TermStopRequest
            ts_req = TermStopRequest(job_id=job_id, session_id=args.get("session_id", ""))
            ts_resp = await asyncio.to_thread(term_stop, ts_req)
            blocks.append({"type": "text", "text": f"Status: {ts_resp.status}\nSummary: {ts_resp.summary}"})

        elif tool_name == "ui_snapshot":
            # include_image=False by default — avoids embedding large base64 into JSON-RPC
            include_image = bool(args.get("include_image", False))
            # Always save artifact so artifact_id URL is available; skip only if explicitly off
            save_artifact_flag = bool(args.get("save_artifact", True))

            us_req = UISnapshotRequest(
                job_id=job_id,
                mode=args.get("mode", "desktop"),
                x=args.get("x"),
                y=args.get("y"),
                width=args.get("width"),
                height=args.get("height"),
                ocr_enabled=args.get("ocr_enabled", True),
                ui_tree_enabled=args.get("ui_tree_enabled", True),
                ocr_lang=args.get("ocr_lang", "eng+vie"),
                max_ocr_blocks=args.get("max_ocr_blocks", 500),
                save_artifact=save_artifact_flag,
            )
            us_resp = await asyncio.to_thread(ui_snapshot, us_req)

            obs = {
                "llm_observation": {
                    "screen_summary": us_resp.summary,
                    "origin": us_resp.origin,
                    "active_window": us_resp.active_window,
                    "visible_text_lines": [
                        {"text": b.text, "rect": b.rect, "conf": b.conf} for b in us_resp.ocr_blocks[:us_req.max_ocr_blocks]
                    ],
                    "clickable_candidates": [
                        {"label": el.text or "", "source": "uia", "rect": el.rect, "control_id": el.control_id}
                        for el in us_resp.ui_elements[:200]
                    ]
                }
            }

            out_text = f"Status: {us_resp.status}\n"
            if us_resp.artifact and us_resp.artifact.id:
                out_text += f"Artifact ID: {us_resp.artifact.id}\n"
                out_text += f"NOTE: Use artifact_id to reference screenshot. Call ui_find_text with artifact_id to search without re-capturing.\n"

            out_text += json.dumps(obs, ensure_ascii=False, indent=2)
            blocks.append({"type": "text", "text": out_text.strip()})

            # Only embed raw PNG base64 if client explicitly requests it
            if include_image and us_resp.artifact and us_resp.artifact.id:
                try:
                    img_path = artifacts_dir(job_id) / f"{us_resp.artifact.id}.png"
                    if img_path.exists():
                        img_bytes = img_path.read_bytes()
                        b64_str = base64.b64encode(img_bytes).decode("utf-8")
                        blocks.append(
                            {"type": "image", "data": b64_str, "mimeType": "image/png"}
                        )
                except Exception as img_err:
                    logger.warning(f"[MCP] Could not embed image block: {img_err}")

        elif tool_name == "ui_find_text":
            uf_req = UIFindTextRequest(
                job_id=job_id,
                text=args.get("text"),
                case_sensitive=args.get("case_sensitive", False),
                artifact_id=args.get("artifact_id"),
                mode=args.get("mode", "desktop"),
                x=args.get("x"),
                y=args.get("y"),
                width=args.get("width"),
                height=args.get("height"),
                ocr_lang=args.get("ocr_lang", "eng+vie"),
            )
            uf_resp = await asyncio.to_thread(ui_find_text, uf_req)

            ox, oy = uf_resp.origin or [0, 0]
            out_text = f"Status: {uf_resp.status}\nSummary: {uf_resp.summary}\n"
            out_text += f"Origin (screen offset): x={ox}, y={oy}\n"
            if uf_resp.matches:
                out_text += "Matches:\n"
                for m in uf_resp.matches[:10]:
                    out_text += f"- Text: '{m.text}' | Rect: {m.rect} | Conf: {m.conf}\n"
                    if m.rect and len(m.rect) == 4:
                        # Absolute screen coordinates = origin + local rect center
                        cx = ox + m.rect[0] + m.rect[2] // 2
                        cy = oy + m.rect[1] + m.rect[3] // 2
                        out_text += f"  Suggested absolute click: x={cx}, y={cy}\n"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "ui_click":
            uc_req = UIClickRequest(
                job_id=job_id,
                x=args.get("x"),
                y=args.get("y"),
                control_id=args.get("control_id"),
                button=args.get("button", "left"),
                window_title=args.get("window_title"),
            )
            uc_resp = await asyncio.to_thread(ui_click, uc_req)

            out_text = f"Status: {uc_resp.status}\nSummary: {uc_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "ui_type":
            ut_req = UITypeRequest(
                job_id=job_id,
                text=args.get("text", ""),
                delay_ms=args.get("delay_ms", 50),
                window_title=args.get("window_title"),
            )
            ut_resp = await asyncio.to_thread(ui_type, ut_req)

            out_text = f"Status: {ut_resp.status}\nSummary: {ut_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "ui_key":
            uk_req = UIKeyRequest(
                job_id=job_id,
                key=args.get("key", ""),
                window_title=args.get("window_title"),
            )
            uk_resp = await asyncio.to_thread(ui_key, uk_req)

            out_text = f"Status: {uk_resp.status}\nSummary: {uk_resp.summary}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "ui_wait_text":
            uw_req = UIWaitTextRequest(
                job_id=job_id,
                expect_text=args.get("expect_text", ""),
                timeout_ms=args.get("timeout_ms", 10000),
                mode=args.get("mode", "desktop"),
                x=args.get("x"),
                y=args.get("y"),
                width=args.get("width"),
                height=args.get("height"),
                window_title=args.get("window_title"),
                ocr_lang=args.get("ocr_lang", "eng+vie"),
                max_ocr_blocks=args.get("max_ocr_blocks", 800),
                poll_interval_ms=args.get("poll_interval_ms", 500),
            )
            uw_resp = await ui_wait_text(uw_req)

            out_text = f"Status: {uw_resp.status}\nMatched: {uw_resp.matched}\nSummary: {uw_resp.summary}"
            if uw_resp.matched_text:
                out_text += f"\nMatched Text: {uw_resp.matched_text}"
            if uw_resp.snapshot_artifact_id:
                out_text += f"\nArtifact ID: {uw_resp.snapshot_artifact_id}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "ui_click_text":
            uct_req = UIClickTextRequest(
                job_id=job_id,
                text=args.get("text", ""),
                button=args.get("button", "left"),
                case_sensitive=args.get("case_sensitive", False),
                mode=args.get("mode", "desktop"),
                x=args.get("x"),
                y=args.get("y"),
                width=args.get("width"),
                height=args.get("height"),
                ocr_lang=args.get("ocr_lang", "eng+vie"),
                max_ocr_blocks=args.get("max_ocr_blocks", 800),
            )
            uct_resp = await asyncio.to_thread(ui_click_text, uct_req)

            out_text = f"Status: {uct_resp.status}\nClicked: {uct_resp.clicked}\nSummary: {uct_resp.summary}"
            if uct_resp.clicked:
                out_text += f"\nAt: x={uct_resp.x}, y={uct_resp.y}"
            blocks.append({"type": "text", "text": out_text.strip()})

        elif tool_name == "plan_execute":
            from api.models import PlanExecuteRequest
            
            def _normalize_mcp_plan(raw_plan: Any) -> List[Dict[str, Any]]:
                normalized = []
                for i, step in enumerate(raw_plan or [], 1):
                    if not isinstance(step, dict):
                        normalized.append(step)
                        continue
                    if "type" in step:
                        normalized.append(step)
                        continue
                    tool = step.get("tool") or step.get("name")
                    step_args = step.get("arguments") or step.get("args") or {}
                    if tool:
                        normalized.append({
                            "id": step.get("id") or f"step_{i}",
                            "type": tool,
                            **step_args,
                        })
                    else:
                        normalized.append(step)
                return normalized

            pe_req = PlanExecuteRequest(
                job_id=job_id,
                plan=_normalize_mcp_plan(args.get("plan", []))
            )
            pe_resp = await asyncio.to_thread(execute_plan, pe_req, request)
            
            out_text = f"Status: {pe_resp.status}\nSummary: {pe_resp.summary}"
            if pe_resp.failed_step_id:
                out_text += f"\nFailed Step: {pe_resp.failed_step_id}"
                
            if getattr(pe_resp, "steps", None):
                out_text += "\n\nStep Breakdown:"
                for s in pe_resp.steps:
                    icon = "[✓]" if getattr(s, "status", "") in ("DONE", "OK") else ("[✗]" if getattr(s, "status", "") == "FAILED" else "[!]")
                    s_id = getattr(s, "id", "unknown")
                    s_status = getattr(s, "status", "UNKNOWN")
                    s_summary = getattr(s, "summary", "")
                    out_text += f"\n{icon} {s_id} - {s_status}"
                    if s_status not in ("DONE", "OK") and s_summary:
                        out_text += f" (Reason: {s_summary})"
                        
            blocks.append({"type": "text", "text": out_text.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.engine.step":
            from ui_computer_use_contract.engine_models import UIEngineBudget, UIEngineGoal, UIEngineStepRequest
            step_req = UIEngineStepRequest(
                job_id=job_id,
                goal=UIEngineGoal(
                    objective=args.get("objective", ""),
                    target_text=args.get("target_text"),
                    target_role=args.get("target_role"),
                    expected_result=args.get("expected_result"),
                ),
                mode=args.get("mode", "autonomous"),
                budget=UIEngineBudget(
                    max_steps=args.get("max_steps", 5),
                    max_actions=args.get("max_actions", 3),
                ),
                return_context=args.get("return_context", True),
                return_trace=args.get("return_trace", False),
            )
            step_resp = await asyncio.to_thread(ui_engine_step, step_req)
            out = f"Status: {step_resp.status}\nDone: {step_resp.done}\nSummary: {step_resp.summary}\nTrace ID: {step_resp.trace_id}"
            if step_resp.action_taken:
                out += f"\nAction: {step_resp.action_taken.action_type} ref={step_resp.action_taken.ref_id} confidence={step_resp.action_taken.confidence:.2f}"
            if step_resp.needs_llm_decision:
                out += f"\nNeeds LLM decision: true\nSuggested next action: {step_resp.suggested_next_action}"
            if step_resp.candidates:
                compact = [c.model_dump() for c in step_resp.candidates[:5]]
                out += f"\nTop candidates: {json.dumps(compact, ensure_ascii=False)}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.engine.run":
            from ui_computer_use_contract.engine_models import UIEngineBudget, UIEngineGoal, UIEngineRunRequest
            run_req = UIEngineRunRequest(
                job_id=job_id,
                goal=UIEngineGoal(
                    objective=args.get("objective", ""),
                    target_text=args.get("target_text"),
                    target_role=args.get("target_role"),
                    expected_result=args.get("expected_result"),
                ),
                mode=args.get("mode", "autonomous"),
                budget=UIEngineBudget(
                    max_steps=args.get("max_steps", 8),
                    max_actions=args.get("max_actions", 5),
                ),
                return_trace=args.get("return_trace", True),
            )
            run_resp = await asyncio.to_thread(ui_engine_run, run_req)
            out = f"Status: {run_resp.status}\nDone: {run_resp.done}\nSteps: {run_resp.steps_performed}\nActions: {run_resp.actions_performed}\nSummary: {run_resp.summary}"
            if run_resp.final_snapshot_id:
                out += f"\nFinal snapshot_id: {run_resp.final_snapshot_id}"
            if run_resp.trace_ids:
                out += f"\nTrace IDs: {', '.join(run_resp.trace_ids[-10:])}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.engine.context":
            from ui_computer_use_contract.engine_models import UIEngineContextRequest
            ctx_req = UIEngineContextRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id"),
                max_elements=args.get("max_elements", 30),
            )
            ctx_resp = await asyncio.to_thread(ui_engine_context, ctx_req)
            out = f"Status: {ctx_resp.status}\nSummary: {ctx_resp.summary}\nContext: {json.dumps(ctx_resp.context_frame.model_dump(), ensure_ascii=False)}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.engine.debug_trace":
            from ui_computer_use_contract.engine_models import UIEngineDebugTraceRequest
            trace_req = UIEngineDebugTraceRequest(
                job_id=job_id,
                trace_id=args.get("trace_id"),
                run_id=args.get("run_id"),
                limit=args.get("limit", 10),
            )
            trace_resp = await asyncio.to_thread(ui_engine_debug_trace, trace_req)
            out = f"Status: {trace_resp.status}\nSummary: {trace_resp.summary}\nTraces: {json.dumps([t.model_dump() for t in trace_resp.traces], ensure_ascii=False)}"
            if trace_resp.diagnosis:
                out += f"\nDiagnosis: {json.dumps(trace_resp.diagnosis, ensure_ascii=False)}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.engine.diagnose":
            from ui_computer_use_contract.engine_models import UIEngineDiagnoseRequest
            diag_req = UIEngineDiagnoseRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id"),
                trace_id=args.get("trace_id"),
                symptom=args.get("symptom"),
            )
            diag_resp = await asyncio.to_thread(ui_engine_diagnose, diag_req)
            out = f"Status: {diag_resp.status}\nRoot cause: {diag_resp.root_cause}\nSummary: {diag_resp.summary}\nEvidence: {diag_resp.evidence}\nRecommended fix: {diag_resp.recommended_fix}\nSafe next tool: {diag_resp.safe_next_tool}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.engine.reset_context":
            from ui_computer_use_contract.engine_models import UIEngineResetContextRequest
            reset_resp = await asyncio.to_thread(ui_engine_reset_context, UIEngineResetContextRequest(job_id=job_id))
            blocks.append({"type": "text", "text": f"Status: {reset_resp.status}\nSummary: {reset_resp.summary}"})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.observe":
            from ui_computer_use_contract.ui_models import UIObserveRequest
            obs_req = UIObserveRequest(
                job_id=job_id,
                mode=args.get("mode", "active_window"),
                include_ocr=args.get("include_ocr", True),
                include_ui_tree=args.get("include_ui_tree", True),
                include_geometry=args.get("include_geometry", True),
                interactive_only=args.get("interactive_only", True),
                max_elements=args.get("max_elements", 120),
                focus_ref_id=args.get("focus_ref_id"),
                detail_level=args.get("detail_level", "normal"),
                token_budget=args.get("token_budget"),
                ocr_lang=args.get("ocr_lang", "eng+vie"),
                min_confidence=args.get("min_confidence", 0.15),
            )
            obs_resp = await asyncio.to_thread(ui_observe, obs_req)
            out = f"Status: {obs_resp.status}\nSnapshot ID: {obs_resp.snapshot_id}\nSummary: {obs_resp.summary}\n"
            if obs_resp.screen_summary:
                out += f"Screen: {obs_resp.screen_summary}\n"
            out += f"\nElements ({obs_resp.element_count}):\n"
            for e in obs_resp.elements[:obs_req.max_elements]:
                rect_str = f" rect={e.rect.as_list}" if e.rect else ""
                out += f"  {e.ref_id}: [{e.role}] {e.name or e.text or ''}  conf={e.confidence:.2f}{rect_str}\n"
            if obs_resp.warnings:
                out += f"Warnings: {obs_resp.warnings}\n"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.find_element":
            from ui_computer_use_contract.ui_models import UIFindElementRequest
            from api.routers.ui import ui_find_element
            find_req = UIFindElementRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id", ""),
                text=args.get("text"),
                role=args.get("role"),
                name=args.get("name"),
            )
            find_resp = await asyncio.to_thread(ui_find_element, find_req)
            out = f"Status: {find_resp.status}\nMatches: {find_resp.matches_count}\nSummary: {find_resp.summary}"
            if find_resp.target:
                out += f"\nTarget ref_id: {find_resp.target.ref_id}"
            if find_resp.candidates:
                out += f"\nCandidates: {json.dumps(find_resp.candidates)}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.click_element":
            from ui_computer_use_contract.ui_models import UIClickElementRequest
            click_req = UIClickElementRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id", ""),
                ref_id=args.get("ref_id", ""),
                button=args.get("button", "left"),
                click_type=args.get("click_type", "single"),
                dry_run=args.get("dry_run", False),
                verify=args.get("verify", True),
                rx=args.get("rx"),
                ry=args.get("ry"),
                motion_profile=args.get("motion_profile", "smooth"),
                move_duration_ms=args.get("move_duration_ms", 120),
                settle_ms=args.get("settle_ms", 60),
                wait_after_ms=args.get("wait_after_ms", 250),
                confirmation_token=args.get("confirmation_token"),
            )
            click_resp = await asyncio.to_thread(ui_click_element, click_req)
            out = f"Status: {click_resp.status}\nClicked: {click_resp.clicked}\nSummary: {click_resp.summary}"
            if click_resp.x is not None:
                out += f"\nAt: ({click_resp.x}, {click_resp.y})"
            if click_resp.next_snapshot_id:
                out += f"\nNext snapshot_id: {click_resp.next_snapshot_id}"
            if click_resp.verification:
                out += f"\nVerification: {click_resp.verification}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.drag_within":
            from ui_computer_use_contract.ui_models import UIDragWithinRequest
            drag_req = UIDragWithinRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id", ""),
                ref_id=args.get("ref_id", ""),
                from_rx=args.get("from_rx", 0.5),
                from_ry=args.get("from_ry", 0.5),
                to_rx=args.get("to_rx", 0.5),
                to_ry=args.get("to_ry", 0.5),
                duration_ms=args.get("duration_ms", 250),
                motion_profile=args.get("motion_profile", "smooth"),
                move_duration_ms=args.get("move_duration_ms", 140),
                settle_ms=args.get("settle_ms", 60),
                dry_run=args.get("dry_run", False),
                confirmation_token=args.get("confirmation_token"),
            )
            drag_resp = await asyncio.to_thread(ui_drag_within, drag_req)
            out = f"Status: {drag_resp.status}\nExecuted: {drag_resp.executed}\nSummary: {drag_resp.summary}"
            if drag_resp.from_xy and drag_resp.to_xy:
                out += f"\nFrom: {drag_resp.from_xy}\nTo: {drag_resp.to_xy}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.draw_line":
            from ui_computer_use_contract.ui_models import UIDrawLineRequest
            draw_req = UIDrawLineRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id", ""),
                ref_id=args.get("ref_id", ""),
                from_rx=args.get("from_rx", 0.5),
                from_ry=args.get("from_ry", 0.5),
                to_rx=args.get("to_rx", 0.5),
                to_ry=args.get("to_ry", 0.5),
                duration_ms=args.get("duration_ms", 250),
                motion_profile=args.get("motion_profile", "smooth"),
                move_duration_ms=args.get("move_duration_ms", 140),
                settle_ms=args.get("settle_ms", 60),
                dry_run=args.get("dry_run", False),
                confirmation_token=args.get("confirmation_token"),
            )
            draw_resp = await asyncio.to_thread(ui_draw_line, draw_req)
            out = f"Status: {draw_resp.status}\nExecuted: {draw_resp.executed}\nSummary: {draw_resp.summary}"
            if draw_resp.from_xy and draw_resp.to_xy:
                out += f"\nFrom: {draw_resp.from_xy}\nTo: {draw_resp.to_xy}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.action_chain":
            from ui_computer_use_contract.ui_models import UIActionChainRequest
            chain_req = UIActionChainRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id", ""),
                steps=args.get("steps", []),
                dry_run=args.get("dry_run", False),
                verify=args.get("verify", True),
                timeout_ms=args.get("timeout_ms", 30000),
                motion_profile=args.get("motion_profile", "smooth"),
                default_move_duration_ms=args.get("default_move_duration_ms", 140),
                settle_ms=args.get("settle_ms", 60),
                confirmation_token=args.get("confirmation_token"),
            )
            chain_resp = await asyncio.to_thread(ui_action_chain, chain_req)
            out = (
                f"Status: {chain_resp.status}\nExecuted: {chain_resp.executed}\n"
                f"Steps: {chain_resp.steps_executed}/{chain_resp.steps_total}\nSummary: {chain_resp.summary}"
            )
            if chain_resp.next_snapshot_id:
                out += f"\nNext snapshot_id: {chain_resp.next_snapshot_id}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.type_text":
            from ui_computer_use_contract.ui_models import UITypeTextRequest
            type_req = UITypeTextRequest(
                job_id=job_id,
                text=args.get("text", ""),
                snapshot_id=args.get("snapshot_id"),
                ref_id=args.get("ref_id"),
                strategy=args.get("strategy", "clipboard_paste"),
                clear_before_type=args.get("clear_before_type", False),
                press_enter_after=args.get("press_enter_after", False),
                is_sensitive=args.get("is_sensitive", False),
            )
            type_resp = await asyncio.to_thread(ui_type_text, type_req)
            out = f"Status: {type_resp.status}\nTyped: {type_resp.typed}\nChars: {type_resp.chars_count}\nSummary: {type_resp.summary}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.wait_condition":
            from ui_computer_use_contract.ui_models import UIWaitConditionRequest
            wait_req = UIWaitConditionRequest(
                job_id=job_id,
                condition=args.get("condition", "text_appears"),
                text=args.get("text"),
                window_title=args.get("window_title"),
                timeout_ms=args.get("timeout_ms", 10000),
                poll_interval_ms=args.get("poll_interval_ms", 500),
                mode=args.get("mode", "active_window"),
            )
            wait_resp = await asyncio.to_thread(ui_wait_condition, wait_req)
            out = f"Status: {wait_resp.status}\nMatched: {wait_resp.matched}\nElapsed: {wait_resp.elapsed_ms}ms ({wait_resp.attempts} attempts)\nSummary: {wait_resp.summary}"
            if wait_resp.snapshot_id:
                out += f"\nSnapshot ID: {wait_resp.snapshot_id}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.verify":
            from ui_computer_use_contract.ui_models import UIVerifyRequest
            ver_req = UIVerifyRequest(
                job_id=job_id,
                mode=args.get("mode", "text_present"),
                text=args.get("text"),
                window_title=args.get("window_title"),
                snapshot_id_before=args.get("snapshot_id_before"),
                create_new_snapshot=args.get("create_new_snapshot", True),
            )
            ver_resp = await asyncio.to_thread(ui_verify, ver_req)
            out = f"Status: {ver_resp.status}\nPassed: {ver_resp.passed}\nConfidence: {ver_resp.confidence:.2f}\nSummary: {ver_resp.summary}"
            if ver_resp.evidence:
                out += f"\nEvidence: {ver_resp.evidence}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.scroll":
            from ui_computer_use_contract.ui_models import UIScrollRequest
            scroll_req = UIScrollRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id"),
                ref_id=args.get("ref_id"),
                direction=args.get("direction", "down"),
                amount=args.get("amount", 5),
                x=args.get("x"),
                y=args.get("y"),
                motion_profile=args.get("motion_profile", "smooth"),
                move_duration_ms=args.get("move_duration_ms", 100),
                settle_ms=args.get("settle_ms", 40),
            )
            scroll_resp = await asyncio.to_thread(ui_scroll, scroll_req)
            blocks.append({"type": "text", "text": f"Status: {scroll_resp.status}\nSummary: {scroll_resp.summary}"})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.focus_window":
            from ui_computer_use_contract.ui_models import UIFocusWindowRequest
            fw_req = UIFocusWindowRequest(
                job_id=job_id,
                window_title=args.get("window_title"),
                process_name=args.get("process_name"),
                hwnd=args.get("hwnd"),
            )
            fw_resp = await asyncio.to_thread(ui_focus_window, fw_req)
            blocks.append({"type": "text", "text": f"Status: {fw_resp.status}\nSummary: {fw_resp.summary}"})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.list_windows":
            from ui_computer_use_contract.ui_models import UIListWindowsRequest
            lw_req = UIListWindowsRequest(
                job_id=job_id,
                include_hidden=args.get("include_hidden", False),
                include_minimized=args.get("include_minimized", True),
            )
            lw_resp = await asyncio.to_thread(ui_list_windows, lw_req)
            out = f"Status: {lw_resp.status}\nWindows ({lw_resp.count}):\n"
            for w in lw_resp.windows[:50]:
                out += f"  - {w.title!r}  pid={w.pid}  hwnd={w.hwnd}\n"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.policy.check":
            from api.routers.ui import ui_policy_check, UIPolicyCheckRequest
            chk_req = UIPolicyCheckRequest(
                snapshot_id=args.get("snapshot_id", ""),
                ref_id=args.get("ref_id", ""),
                action=args.get("action", ""),
            )
            chk_resp = await asyncio.to_thread(ui_policy_check, chk_req)
            out = f"Status: {chk_resp.status}\nToken: {chk_resp.token}\nSummary: {chk_resp.summary}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.policy.confirm":
            from api.routers.ui import ui_policy_confirm, UIPolicyConfirmRequest
            conf_req = UIPolicyConfirmRequest(
                token=args.get("token", ""),
                snapshot_id=args.get("snapshot_id", ""),
                ref_id=args.get("ref_id", ""),
                action=args.get("action", ""),
            )
            conf_resp = await asyncio.to_thread(ui_policy_confirm, conf_req)
            out = f"Status: {conf_resp.status}\nSummary: {conf_resp.summary}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.seek":
            from ui_computer_use_contract.ui_models import UISeekRequest
            seek_req = UISeekRequest(
                job_id=job_id,
                target_text=args.get("target_text", ""),
                max_actions=args.get("max_actions", 5),
                mode=args.get("mode", "entropy"),
                temperature=args.get("temperature", 1.0),
            )
            seek_resp = await asyncio.to_thread(ui_seek, seek_req)
            out = f"Status: {seek_resp.status}\nFound: {seek_resp.target_found}\nActions: {seek_resp.actions_performed}\nSummary: {seek_resp.summary}"
            if seek_resp.target_ref_id:
                out += f"\nTarget ref_id: {seek_resp.target_ref_id}"
            blocks.append({"type": "text", "text": out.strip()})

        elif _CU_MCP_AVAILABLE and tool_name == "ui.heal":
            from ui_computer_use_contract.ui_models import UIHealRequest
            heal_req = UIHealRequest(
                job_id=job_id,
                snapshot_id=args.get("snapshot_id", ""),
                auto_close=args.get("auto_close", True),
                max_attempts=args.get("max_attempts", 3),
            )
            heal_resp = await asyncio.to_thread(ui_heal, heal_req)
            out = f"Status: {heal_resp.status}\nHealed: {heal_resp.healed}\nAnomaly Type: {heal_resp.anomaly_type}\nSummary: {heal_resp.summary}"
            if heal_resp.action_taken:
                out += f"\nAction taken: {heal_resp.action_taken}"
            blocks.append({"type": "text", "text": out.strip()})

        else:
            blocks.append({"type": "text", "text": f"Tool '{tool_name}' is not supported."})
            return blocks, True

        return blocks, False

    except HTTPException as http_exc:
        blocks.append(
            {
                "type": "text",
                "text": f"Execution failed (HTTP {http_exc.status_code}): {http_exc.detail}",
            }
        )
        return blocks, True
    except Exception as exc:
        if exc.__class__.__name__ == "ValidationError":
            friendly_errors = []
            if hasattr(exc, "errors") and callable(exc.errors):
                for err in exc.errors():
                    loc = ".".join(str(l) for l in err.get("loc", []))
                    msg = err.get("msg", "")
                    friendly_errors.append(f"- Field '{loc}': {msg}")
            friendly_text = "Validation Error: You provided invalid arguments.\n" + "\n".join(friendly_errors)
            blocks.append({"type": "text", "text": friendly_text})
            return blocks, True

        logger.error(f"[MCP] Tool execution error for {tool_name}: {exc}", exc_info=True)
        blocks.append({"type": "text", "text": f"Execution failed with error: {str(exc)}"})
        return blocks, True
