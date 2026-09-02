from fastapi import APIRouter, Depends, Request
from typing import Any, Dict
from api.deps import auth_dep
from api.models import PlaybookListResponse, PlaybookInfoResponse
from core.device_service_client import device_client

router = APIRouter(tags=["Playbooks"])

@router.get("/v1/playbooks/list", response_model=PlaybookListResponse, dependencies=[Depends(auth_dep)])
async def list_playbooks():
    res = await device_client.forward_request("GET", "/v1/playbooks/list")
    return PlaybookListResponse(**res)

@router.get("/v1/playbooks/{playbook_id}", response_model=PlaybookInfoResponse, dependencies=[Depends(auth_dep)])
async def get_playbook(playbook_id: str):
    res = await device_client.forward_request("GET", f"/v1/playbooks/{playbook_id}")
    return PlaybookInfoResponse(**res)
