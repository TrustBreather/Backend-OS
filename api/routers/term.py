import os
import httpx
from typing import Type
from pydantic import BaseModel

from api.models import (
    TermStartRequest, TermStartResponse,
    TermSendRequest, TermSendResponse,
    TermReadRequest, TermReadResponse,
    TermStopRequest, TermStopResponse,
)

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

def term_start(req: TermStartRequest) -> TermStartResponse:
    return _sync_proxy("POST", "/v1/term/start", req, TermStartResponse)

def term_send(req: TermSendRequest) -> TermSendResponse:
    return _sync_proxy("POST", "/v1/term/send", req, TermSendResponse)

def term_read(req: TermReadRequest) -> TermReadResponse:
    return _sync_proxy("POST", "/v1/term/read", req, TermReadResponse)

def term_stop(req: TermStopRequest) -> TermStopResponse:
    return _sync_proxy("POST", "/v1/term/stop", req, TermStopResponse)
