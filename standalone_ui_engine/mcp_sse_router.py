from __future__ import annotations

import asyncio
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Request

from api.deps import auth_dep
from api.routers import ui as ui_router
from ui_computer_use_contract.engine_models import (
    UIEngineBudget,
    UIEngineContextRequest,
    UIEngineDebugTraceRequest,
    UIEngineDiagnoseRequest,
    UIEngineGoal,
    UIEngineResetContextRequest,
    UIEngineRunRequest,
    UIEngineStepRequest,
)
from ui_computer_use_contract.ui_models import (
    UIActionChainRequest,
    UIClickElementRequest,
    UIDragWithinRequest,
    UIDrawLineRequest,
    UIFindElementRequest,
    UIFocusWindowRequest,
    UIHealRequest,
    UIListWindowsRequest,
    UIObserveRequest,
    UIScrollRequest,
    UISeekRequest,
    UITypeTextRequest,
    UIVerifyRequest,
    UIWaitConditionRequest,
)


router = APIRouter(prefix="/mcp", tags=["mcp"])


def _schema(properties: Dict[str, Any], required: List[str] | None = None) -> Dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
    }


def get_mcp_tools_list() -> List[Dict[str, Any]]:
    """UI-only MCP discovery surface for standalone engine development."""

    return [
        {
            "name": "ui.engine.step",
            "description": "Run one UI control step: observe/context/plan/act/verify/recover/trace.",
            "inputSchema": _schema({
                "objective": {"type": "string"},
                "target_text": {"type": "string"},
                "expected_result": {"type": "string"},
                "max_actions": {"type": "integer", "default": 1},
                "return_context": {"type": "boolean", "default": True},
            }, ["objective"]),
        },
        {
            "name": "ui.engine.run",
            "description": "Run multiple UI engine steps until done, blocked, or budget exhausted.",
            "inputSchema": _schema({
                "objective": {"type": "string"},
                "target_text": {"type": "string"},
                "expected_result": {"type": "string"},
                "max_actions": {"type": "integer", "default": 5},
            }, ["objective"]),
        },
        {
            "name": "ui.engine.context",
            "description": "Return compact UI engine context and working memory.",
            "inputSchema": _schema({
                "snapshot_id": {"type": "string"},
                "max_elements": {"type": "integer", "default": 30},
            }),
        },
        {
            "name": "ui.engine.debug_trace",
            "description": "Return UI engine trace details.",
            "inputSchema": _schema({
                "trace_id": {"type": "string"},
                "run_id": {"type": "string"},
                "limit": {"type": "integer", "default": 5},
            }),
        },
        {
            "name": "ui.engine.diagnose",
            "description": "Diagnose UI control failure and recommend a safe next action.",
            "inputSchema": _schema({
                "snapshot_id": {"type": "string"},
                "trace_id": {"type": "string"},
            }),
        },
        {
            "name": "ui.engine.reset_context",
            "description": "Reset UI engine context for a job.",
            "inputSchema": _schema({}),
        },
        {
            "name": "ui.observe",
            "description": "Observe current UI and return U-DOM elements with snapshot_id/ref_id.",
            "inputSchema": _schema({
                "mode": {"type": "string", "default": "active_window"},
                "include_ocr": {"type": "boolean", "default": True},
                "include_ui_tree": {"type": "boolean", "default": True},
                "include_geometry": {"type": "boolean", "default": True},
                "include_browser_dom": {"type": "boolean", "default": True},
                "focus_ref_id": {"type": "string"},
                "detail_level": {"type": "string", "default": "normal"},
                "token_budget": {"type": "integer"},
                "max_elements": {"type": "integer", "default": 180},
                "min_confidence": {"type": "number", "default": 0.15},
            }),
        },
        {
            "name": "ui.find_element",
            "description": "Find an element inside a snapshot by text, role, or action.",
            "inputSchema": _schema({
                "snapshot_id": {"type": "string"},
                "text": {"type": "string"},
                "role": {"type": "string"},
                "action": {"type": "string"},
            }, ["snapshot_id"]),
        },
        {
            "name": "ui.click_element",
            "description": "Click a UI element by snapshot_id + ref_id.",
            "inputSchema": _schema({
                "snapshot_id": {"type": "string"},
                "ref_id": {"type": "string"},
                "button": {"type": "string", "default": "left"},
                "click_type": {"type": "string", "default": "single"},
                "dry_run": {"type": "boolean", "default": False},
                "rx": {"type": "number"},
                "ry": {"type": "number"},
            }, ["snapshot_id", "ref_id"]),
        },
        {
            "name": "ui.drag_within",
            "description": "Drag within a resolved element/surface using relative coordinates.",
            "inputSchema": _schema({
                "snapshot_id": {"type": "string"},
                "ref_id": {"type": "string"},
                "from_rx": {"type": "number"},
                "from_ry": {"type": "number"},
                "to_rx": {"type": "number"},
                "to_ry": {"type": "number"},
                "dry_run": {"type": "boolean", "default": False},
            }, ["snapshot_id", "ref_id", "from_rx", "from_ry", "to_rx", "to_ry"]),
        },
        {
            "name": "ui.draw_line",
            "description": "Draw a line within a resolved surface/canvas using relative coordinates.",
            "inputSchema": _schema({
                "snapshot_id": {"type": "string"},
                "ref_id": {"type": "string"},
                "from_rx": {"type": "number"},
                "from_ry": {"type": "number"},
                "to_rx": {"type": "number"},
                "to_ry": {"type": "number"},
                "dry_run": {"type": "boolean", "default": False},
            }, ["snapshot_id", "ref_id", "from_rx", "from_ry", "to_rx", "to_ry"]),
        },
        {
            "name": "ui.action_chain",
            "description": "Run an atomic chain of UI actions with preflight and trace.",
            "inputSchema": _schema({
                "snapshot_id": {"type": "string"},
                "steps": {"type": "array", "items": {"type": "object"}},
                "dry_run": {"type": "boolean", "default": False},
                "verify": {"type": "boolean", "default": True},
                "timeout_ms": {"type": "integer", "default": 30000},
            }, ["snapshot_id", "steps"]),
        },
        {
            "name": "ui.type_text",
            "description": "Type text, optionally into a textbox ref_id from a snapshot.",
            "inputSchema": _schema({
                "text": {"type": "string"},
                "snapshot_id": {"type": "string"},
                "ref_id": {"type": "string"},
                "strategy": {"type": "string", "default": "clipboard_paste"},
                "clear_before_type": {"type": "boolean", "default": False},
                "press_enter_after": {"type": "boolean", "default": False},
                "is_sensitive": {"type": "boolean", "default": False},
            }, ["text"]),
        },
        {
            "name": "ui.wait_condition",
            "description": "Wait for a UI condition such as text, stability, or active window.",
            "inputSchema": _schema({
                "condition": {"type": "string", "default": "text_appears"},
                "text": {"type": "string"},
                "timeout_ms": {"type": "integer", "default": 5000},
            }),
        },
        {
            "name": "ui.verify",
            "description": "Verify UI state after an action.",
            "inputSchema": _schema({
                "mode": {"type": "string", "default": "text_present"},
                "text": {"type": "string"},
                "snapshot_id": {"type": "string"},
                "ref_id": {"type": "string"},
            }),
        },
        {
            "name": "ui.scroll",
            "description": "Scroll the active window or a resolved element.",
            "inputSchema": _schema({
                "snapshot_id": {"type": "string"},
                "ref_id": {"type": "string"},
                "direction": {"type": "string", "default": "down"},
                "amount": {"type": "integer", "default": 5},
            }),
        },
        {
            "name": "ui.focus_window",
            "description": "Focus a window by title, process name, or hwnd.",
            "inputSchema": _schema({
                "window_title": {"type": "string"},
                "process_name": {"type": "string"},
                "hwnd": {"type": "string"},
            }),
        },
        {
            "name": "ui.list_windows",
            "description": "List desktop windows.",
            "inputSchema": _schema({
                "include_hidden": {"type": "boolean", "default": False},
                "include_minimized": {"type": "boolean", "default": True},
            }),
        },
        {
            "name": "ui.policy.check",
            "description": "Check high-risk UI action policy.",
            "inputSchema": _schema({
                "snapshot_id": {"type": "string"},
                "ref_id": {"type": "string"},
                "action": {"type": "string"},
            }, ["snapshot_id", "ref_id", "action"]),
        },
        {
            "name": "ui.policy.confirm",
            "description": "Confirm a high-risk UI action token.",
            "inputSchema": _schema({
                "token": {"type": "string"},
                "snapshot_id": {"type": "string"},
                "ref_id": {"type": "string"},
                "action": {"type": "string"},
            }, ["token", "snapshot_id", "ref_id", "action"]),
        },
        {
            "name": "ui.seek",
            "description": "Navigate safely through UI menus to find target text.",
            "inputSchema": _schema({
                "target_text": {"type": "string"},
                "max_actions": {"type": "integer", "default": 5},
                "mode": {"type": "string", "default": "entropy"},
            }, ["target_text"]),
        },
        {
            "name": "ui.heal",
            "description": "Detect and close safe blocking UI popups/dialogs.",
            "inputSchema": _schema({
                "snapshot_id": {"type": "string"},
                "max_attempts": {"type": "integer", "default": 3},
                "auto_close": {"type": "boolean", "default": True},
            }, ["snapshot_id"]),
        },
    ]


def _job_id(args: Dict[str, Any]) -> str:
    return str(args.get("job_id") or "mcp_default_session")


def _request_args(args: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in args.items() if key != "job_id"}


async def execute_mcp_tool(tool_name: str, args: Dict[str, Any], request: Request | None = None) -> tuple[List[Dict[str, Any]], bool]:
    """Dispatch UI-only MCP calls to the standalone REST handlers."""

    job_id = _job_id(args)
    model_args = _request_args(args)
    try:
        if tool_name == "ui.observe":
            resp = await asyncio.to_thread(ui_router.ui_observe, UIObserveRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.find_element":
            resp = await asyncio.to_thread(ui_router.ui_find_element, UIFindElementRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.click_element":
            resp = await asyncio.to_thread(ui_router.ui_click_element, UIClickElementRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.drag_within":
            resp = await asyncio.to_thread(ui_router.ui_drag_within, UIDragWithinRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.draw_line":
            resp = await asyncio.to_thread(ui_router.ui_draw_line, UIDrawLineRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.action_chain":
            resp = await asyncio.to_thread(ui_router.ui_action_chain, UIActionChainRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.type_text":
            resp = await asyncio.to_thread(ui_router.ui_type_text, UITypeTextRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.wait_condition":
            resp = await asyncio.to_thread(ui_router.ui_wait_condition, UIWaitConditionRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.verify":
            resp = await asyncio.to_thread(ui_router.ui_verify, UIVerifyRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.scroll":
            resp = await asyncio.to_thread(ui_router.ui_scroll, UIScrollRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.focus_window":
            resp = await asyncio.to_thread(ui_router.ui_focus_window, UIFocusWindowRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.list_windows":
            resp = await asyncio.to_thread(ui_router.ui_list_windows, UIListWindowsRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.policy.check":
            req = ui_router.UIPolicyCheckRequest(**model_args)
            resp = await asyncio.to_thread(ui_router.ui_policy_check, req)
        elif tool_name == "ui.policy.confirm":
            req = ui_router.UIPolicyConfirmRequest(**model_args)
            resp = await asyncio.to_thread(ui_router.ui_policy_confirm, req)
        elif tool_name == "ui.seek":
            resp = await asyncio.to_thread(ui_router.ui_seek, UISeekRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.heal":
            resp = await asyncio.to_thread(ui_router.ui_heal, UIHealRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.engine.step":
            goal = UIEngineGoal(
                objective=args.get("objective", ""),
                target_text=args.get("target_text"),
                expected_result=args.get("expected_result"),
            )
            req = UIEngineStepRequest(
                job_id=job_id,
                goal=goal,
                budget=UIEngineBudget(max_actions=args.get("max_actions", 1)),
                return_context=args.get("return_context", True),
            )
            resp = await asyncio.to_thread(ui_router.ui_engine_step, req)
        elif tool_name == "ui.engine.run":
            goal = UIEngineGoal(
                objective=args.get("objective", ""),
                target_text=args.get("target_text"),
                expected_result=args.get("expected_result"),
            )
            req = UIEngineRunRequest(
                job_id=job_id,
                goal=goal,
                budget=UIEngineBudget(max_actions=args.get("max_actions", 5)),
            )
            resp = await asyncio.to_thread(ui_router.ui_engine_run, req)
        elif tool_name == "ui.engine.context":
            resp = await asyncio.to_thread(ui_router.ui_engine_context, UIEngineContextRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.engine.debug_trace":
            resp = await asyncio.to_thread(ui_router.ui_engine_debug_trace, UIEngineDebugTraceRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.engine.diagnose":
            resp = await asyncio.to_thread(ui_router.ui_engine_diagnose, UIEngineDiagnoseRequest(job_id=job_id, **model_args))
        elif tool_name == "ui.engine.reset_context":
            resp = await asyncio.to_thread(ui_router.ui_engine_reset_context, UIEngineResetContextRequest(job_id=job_id))
        else:
            return [{"type": "text", "text": f"Unknown UI MCP tool: {tool_name}"}], True
        return [{"type": "text", "text": resp.model_dump_json(indent=2)}], False
    except Exception as exc:
        return [{"type": "text", "text": f"{tool_name} failed: {exc}"}], True


@router.post("/sse", dependencies=[Depends(auth_dep)])
async def mcp_stateless(request: Request) -> Dict[str, Any]:
    payload = await request.json()
    method = payload.get("method")
    req_id = payload.get("id")
    response: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id}
    if method == "initialize":
        response["result"] = {"protocolVersion": "2024-11-05", "serverInfo": {"name": "ui-engine-standalone", "version": "1.0.0"}}
    elif method == "ping":
        response["result"] = {}
    elif method == "tools/list":
        response["result"] = {"tools": get_mcp_tools_list()}
    elif method == "tools/call":
        params = payload.get("params") or {}
        blocks, is_error = await execute_mcp_tool(params.get("name", ""), params.get("arguments") or {}, request)
        response["result"] = {"content": blocks, "isError": is_error}
    else:
        response["error"] = {"code": -32601, "message": f"Method not found: {method}"}
    return response
