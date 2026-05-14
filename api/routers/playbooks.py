from fastapi import APIRouter, HTTPException, Depends, Request
from typing import List, Dict, Any, Optional
import logging
from api.deps import auth_dep
from api.models import Status

router = APIRouter(tags=["Playbooks"])

@router.get("/v1/playbooks/list", dependencies=[Depends(auth_dep)])
def list_playbooks():
    return {"status": "OK", "playbooks": []}

@router.get("/v1/playbooks/{playbook_id}", dependencies=[Depends(auth_dep)])
def get_playbook(playbook_id: str):
    return {"status": "OK", "playbook_id": playbook_id}
