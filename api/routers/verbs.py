from fastapi import APIRouter, Depends, Request
from typing import Any, Dict
from api.deps import auth_dep
from api.models import (
    VerbListResponse, VerbInfoResponse, VerbExecuteRequest, VerbExecuteResponse
)
from core.device_service_client import device_client

router = APIRouter(tags=["Verbs"])

@router.get("/v1/verbs/list", response_model=VerbListResponse, dependencies=[Depends(auth_dep)])
async def list_verbs():
    res = await device_client.forward_request("GET", "/v1/verbs/list")
    return VerbListResponse(**res)

@router.get("/v1/verbs/{verb_id}", response_model=VerbInfoResponse, dependencies=[Depends(auth_dep)])
async def get_verb_info(verb_id: str):
    res = await device_client.forward_request("GET", f"/v1/verbs/{verb_id}")
    return VerbInfoResponse(**res)

@router.post("/v1/verbs/{verb_id}/execute", response_model=VerbExecuteResponse, dependencies=[Depends(auth_dep)])
async def execute_verb(verb_id: str, req: VerbExecuteRequest):
    res = await device_client.forward_request("POST", f"/v1/verbs/{verb_id}/execute", json_data=req.model_dump())
    return VerbExecuteResponse(**res)
