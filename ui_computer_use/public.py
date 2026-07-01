"""Public contract surface for the UI Computer Use runtime.

Routers and MCP adapters should import from this module instead of reaching
into planner, executor, verifier, or adapter internals directly. The runtime
module still owns the behavior; this file only names the supported boundary.
"""
from __future__ import annotations

from browser_bridge.dom_snapshot import scroll_browser_page

from .action_chain import run_action_chain
from .action_executor import (
    clear_field,
    click_at,
    drag_to,
    move_mouse,
    scroll_at,
    send_key,
    type_via_clipboard,
    type_via_keystrokes,
)
from .element_resolver import element_click_point, resolve_element, validate_target
from .engine.context import build_engine_context_response, reset_engine_context
from .engine.diagnostics import diagnose_engine
from .engine.models import (
    UIEngineContextRequest,
    UIEngineContextResponse,
    UIEngineDebugTraceRequest,
    UIEngineDebugTraceResponse,
    UIEngineDiagnoseRequest,
    UIEngineDiagnoseResponse,
    UIEngineResetContextRequest,
    UIEngineRunRequest,
    UIEngineRunResponse,
    UIEngineStepRequest,
    UIEngineStepResponse,
)
from .engine.orchestrator import engine_run, engine_step
from .engine.trace import get_debug_trace_response
from .errors import UIError
from .events import append_ui_error_event, append_ui_event
from .healing import run_heal
from .models import (
    UIActionChainRequest,
    UIActionChainResponse,
    UIBaseResponse,
    UIClickElementRequest,
    UIClickElementResponse,
    UIDragWithinRequest,
    UIDrawLineRequest,
    UIFindElementRequest,
    UIFindElementResponse,
    UIFocusWindowRequest,
    UIFocusWindowResponse,
    UIHealRequest,
    UIHealResponse,
    UIListWindowsRequest,
    UIListWindowsResponse,
    UIObserveRequest,
    UIObserveResponse,
    UIScrollRequest,
    UISeekRequest,
    UISeekResponse,
    UISurfaceActionResponse,
    UITypeTextRequest,
    UITypeTextResponse,
    UIVerifyRequest,
    UIVerifyResponse,
    UIWaitConditionRequest,
    UIWaitConditionResponse,
    WindowIdentityCU,
    WindowLeaseCU,
)
from .perception import build_light_observation, build_observation
from .policy_token import POLICY_TOKENS
from .replay_logger import ReplayLogger
from .safety import check_element_policy
from .seeker import run_seek
from .snapshot_store import SNAPSHOT_STORE
from .surface_engine import element_relative_point
from .validation import validate_click_request, validate_window_target
from .verification import (
    verify_after_click,
    verify_screen_changed,
    verify_text_absent,
    verify_text_present,
)
from .wait_conditions import wait_condition
from .window_adapter import (
    create_window_lease,
    focus_window,
    get_active_window,
    get_window_lease,
    list_windows,
    verify_window_lease,
    window_identity,
    window_matches_identity,
    window_matches_request,
)

__all__ = [
    "POLICY_TOKENS",
    "ReplayLogger",
    "SNAPSHOT_STORE",
    "UIActionChainRequest",
    "UIActionChainResponse",
    "UIBaseResponse",
    "UIClickElementRequest",
    "UIClickElementResponse",
    "UIDragWithinRequest",
    "UIDrawLineRequest",
    "UIEngineContextRequest",
    "UIEngineContextResponse",
    "UIEngineDebugTraceRequest",
    "UIEngineDebugTraceResponse",
    "UIEngineDiagnoseRequest",
    "UIEngineDiagnoseResponse",
    "UIEngineResetContextRequest",
    "UIEngineRunRequest",
    "UIEngineRunResponse",
    "UIEngineStepRequest",
    "UIEngineStepResponse",
    "UIError",
    "UIFindElementRequest",
    "UIFindElementResponse",
    "UIFocusWindowRequest",
    "UIFocusWindowResponse",
    "UIHealRequest",
    "UIHealResponse",
    "UIListWindowsRequest",
    "UIListWindowsResponse",
    "UIObserveRequest",
    "UIObserveResponse",
    "UIScrollRequest",
    "UISeekRequest",
    "UISeekResponse",
    "UISurfaceActionResponse",
    "UITypeTextRequest",
    "UITypeTextResponse",
    "UIVerifyRequest",
    "UIVerifyResponse",
    "UIWaitConditionRequest",
    "UIWaitConditionResponse",
    "WindowIdentityCU",
    "WindowLeaseCU",
    "append_ui_error_event",
    "append_ui_event",
    "build_engine_context_response",
    "build_light_observation",
    "build_observation",
    "check_element_policy",
    "clear_field",
    "click_at",
    "create_window_lease",
    "diagnose_engine",
    "drag_to",
    "element_click_point",
    "element_relative_point",
    "engine_run",
    "engine_step",
    "focus_window",
    "get_active_window",
    "get_debug_trace_response",
    "get_window_lease",
    "list_windows",
    "move_mouse",
    "reset_engine_context",
    "resolve_element",
    "run_action_chain",
    "run_heal",
    "run_seek",
    "scroll_at",
    "scroll_browser_page",
    "send_key",
    "type_via_clipboard",
    "type_via_keystrokes",
    "validate_click_request",
    "validate_target",
    "validate_window_target",
    "verify_window_lease",
    "verify_after_click",
    "verify_screen_changed",
    "verify_text_absent",
    "verify_text_present",
    "wait_condition",
    "window_identity",
    "window_matches_identity",
    "window_matches_request",
]
