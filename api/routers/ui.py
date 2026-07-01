import os
import httpx
from typing import Type, Any, Dict
from pydantic import BaseModel

# Import all models from api.models and ui_computer_use.models
from api.models import (
    UISnapshotRequest, UISnapshotResponse,
    UIFindTextRequest, UIFindTextResponse,
    UIClickRequest, UIClickResponse,
    UITypeRequest, UITypeResponse,
    UIKeyRequest, UIKeyResponse,
    UIWaitTextRequest, UIWaitTextResponse,
    UIClickTextRequest, UIClickTextResponse,
    UIActiveWindowResponse,
)

from ui_computer_use_contract.ui_models import (
    UIObserveRequest, UIObserveResponse,
    UIFindElementRequest, UIFindElementResponse,
    UIClickElementRequest, UIClickElementResponse,
    UIDragWithinRequest, UIDrawLineRequest, UISurfaceActionResponse,
    UIActionChainRequest, UIActionChainResponse,
    UITypeTextRequest, UITypeTextResponse,
    UIWaitConditionRequest, UIWaitConditionResponse,
    UISeekRequest, UISeekResponse,
    UIHealRequest, UIHealResponse,
    UIVerifyRequest, UIVerifyResponse,
    UIScrollRequest, UIBaseResponse,
    UIFocusWindowRequest, UIFocusWindowResponse,
    UIListWindowsRequest, UIListWindowsResponse,
)

from ui_computer_use_contract.engine_models import (
    UIEngineStepRequest, UIEngineStepResponse,
    UIEngineRunRequest, UIEngineRunResponse,
    UIEngineContextRequest, UIEngineContextResponse,
    UIEngineDebugTraceRequest, UIEngineDebugTraceResponse,
    UIEngineDiagnoseRequest, UIEngineDiagnoseResponse,
    UIEngineResetContextRequest,
)

class UIPolicyCheckRequest(BaseModel):
    snapshot_id: str
    ref_id: str
    action: str

class UIPolicyConfirmRequest(BaseModel):
    token: str
    snapshot_id: str
    ref_id: str
    action: str

# Helper for synchronous requests
def _sync_proxy(method: str, path: str, req: BaseModel, resp_model: Type[BaseModel]) -> BaseModel:
    base_url = os.getenv('COMPUTER_USE_SERVICE_URL', 'http://127.0.0.1:32101')
    token = os.getenv('GPT_AGENT_TOKEN', '')
    url = f"{base_url}{path}"
    
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
        
    payload = req.model_dump() if hasattr(req, "model_dump") else req.dict()
    
    with httpx.Client(timeout=120.0) as client:
        if method.upper() == "POST":
            r = client.post(url, json=payload, headers=headers)
        elif method.upper() == "GET":
            r = client.get(url, params=payload, headers=headers)
        else:
            raise ValueError(f"Unsupported method {method}")
            
    r.raise_for_status()
    data = r.json()
    return resp_model(**data)

# Helper for asynchronous requests
async def _async_proxy(method: str, path: str, req: BaseModel, resp_model: Type[BaseModel]) -> BaseModel:
    base_url = os.getenv('COMPUTER_USE_SERVICE_URL', 'http://127.0.0.1:32101')
    token = os.getenv('GPT_AGENT_TOKEN', '')
    url = f"{base_url}{path}"
    
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
        
    payload = req.model_dump() if hasattr(req, "model_dump") else req.dict()
    
    async with httpx.AsyncClient(timeout=120.0) as client:
        if method.upper() == "POST":
            r = await client.post(url, json=payload, headers=headers)
        elif method.upper() == "GET":
            r = await client.get(url, params=payload, headers=headers)
        else:
            raise ValueError(f"Unsupported method {method}")
            
    r.raise_for_status()
    data = r.json()
    return resp_model(**data)


# ---------------------------------------------------------------------------
# Stub Implementations
# ---------------------------------------------------------------------------

def ui_snapshot(req: UISnapshotRequest) -> UISnapshotResponse:
    return _sync_proxy("POST", "/v1/ui/snapshot", req, UISnapshotResponse)

def ui_find_text(req: UIFindTextRequest) -> UIFindTextResponse:
    return _sync_proxy("POST", "/v1/ui/find_text", req, UIFindTextResponse)

def ui_click(req: UIClickRequest) -> UIClickResponse:
    return _sync_proxy("POST", "/v1/ui/click", req, UIClickResponse)

def ui_type(req: UITypeRequest) -> UITypeResponse:
    return _sync_proxy("POST", "/v1/ui/type", req, UITypeResponse)

def ui_key(req: UIKeyRequest) -> UIKeyResponse:
    return _sync_proxy("POST", "/v1/ui/key", req, UIKeyResponse)

def ui_active_window(job_id: str) -> UIActiveWindowResponse:
    class DummyReq(BaseModel):
        job_id: str
    return _sync_proxy("GET", "/v1/ui/active_window", DummyReq(job_id=job_id), UIActiveWindowResponse)

async def ui_wait_text(req: UIWaitTextRequest) -> UIWaitTextResponse:
    return await _async_proxy("POST", "/v1/ui/wait_text", req, UIWaitTextResponse)

def ui_click_text(req: UIClickTextRequest) -> UIClickTextResponse:
    return _sync_proxy("POST", "/v1/ui/click_text", req, UIClickTextResponse)

def ui_observe(req: UIObserveRequest) -> UIObserveResponse:
    return _sync_proxy("POST", "/v1/ui/observe", req, UIObserveResponse)

def ui_find_element(req: UIFindElementRequest) -> UIFindElementResponse:
    return _sync_proxy("POST", "/v1/ui/find_element", req, UIFindElementResponse)

def ui_click_element(req: UIClickElementRequest) -> UIClickElementResponse:
    return _sync_proxy("POST", "/v1/ui/click_element", req, UIClickElementResponse)

def ui_drag_within(req: UIDragWithinRequest) -> UISurfaceActionResponse:
    return _sync_proxy("POST", "/v1/ui/drag_within", req, UISurfaceActionResponse)

def ui_draw_line(req: UIDrawLineRequest) -> UISurfaceActionResponse:
    return _sync_proxy("POST", "/v1/ui/draw_line", req, UISurfaceActionResponse)

def ui_action_chain(req: UIActionChainRequest) -> UIActionChainResponse:
    return _sync_proxy("POST", "/v1/ui/action_chain", req, UIActionChainResponse)

def ui_type_text(req: UITypeTextRequest) -> UITypeTextResponse:
    return _sync_proxy("POST", "/v1/ui/type_text", req, UITypeTextResponse)

def ui_wait_condition(req: UIWaitConditionRequest) -> UIWaitConditionResponse:
    return _sync_proxy("POST", "/v1/ui/wait_condition", req, UIWaitConditionResponse)

def ui_seek(req: UISeekRequest) -> UISeekResponse:
    return _sync_proxy("POST", "/v1/ui/seek", req, UISeekResponse)

def ui_heal(req: UIHealRequest) -> UIHealResponse:
    return _sync_proxy("POST", "/v1/ui/heal", req, UIHealResponse)

def ui_verify(req: UIVerifyRequest) -> UIVerifyResponse:
    return _sync_proxy("POST", "/v1/ui/verify", req, UIVerifyResponse)

def ui_policy_check(req: UIPolicyCheckRequest) -> UIBaseResponse:
    return _sync_proxy("POST", "/v1/ui/policy/check", req, UIBaseResponse)

def ui_policy_confirm(req: UIPolicyConfirmRequest) -> UIBaseResponse:
    return _sync_proxy("POST", "/v1/ui/policy/confirm", req, UIBaseResponse)

def ui_scroll(req: UIScrollRequest) -> UIBaseResponse:
    return _sync_proxy("POST", "/v1/ui/scroll", req, UIBaseResponse)

def ui_focus_window(req: UIFocusWindowRequest) -> UIFocusWindowResponse:
    return _sync_proxy("POST", "/v1/ui/focus_window", req, UIFocusWindowResponse)

def ui_list_windows(req: UIListWindowsRequest) -> UIListWindowsResponse:
    return _sync_proxy("POST", "/v1/ui/list_windows", req, UIListWindowsResponse)

def ui_engine_step(req: UIEngineStepRequest) -> UIEngineStepResponse:
    return _sync_proxy("POST", "/v1/ui/engine/step", req, UIEngineStepResponse)

def ui_engine_run(req: UIEngineRunRequest) -> UIEngineRunResponse:
    return _sync_proxy("POST", "/v1/ui/engine/run", req, UIEngineRunResponse)

def ui_engine_context(req: UIEngineContextRequest) -> UIEngineContextResponse:
    return _sync_proxy("POST", "/v1/ui/engine/context", req, UIEngineContextResponse)

def ui_engine_debug_trace(req: UIEngineDebugTraceRequest) -> UIEngineDebugTraceResponse:
    return _sync_proxy("POST", "/v1/ui/engine/debug_trace", req, UIEngineDebugTraceResponse)

def ui_engine_diagnose(req: UIEngineDiagnoseRequest) -> UIEngineDiagnoseResponse:
    return _sync_proxy("POST", "/v1/ui/engine/diagnose", req, UIEngineDiagnoseResponse)

def ui_engine_reset_context(req: UIEngineResetContextRequest) -> UIBaseResponse:
    return _sync_proxy("POST", "/v1/ui/engine/reset_context", req, UIBaseResponse)
