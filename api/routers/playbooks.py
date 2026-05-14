from fastapi import APIRouter, HTTPException, Depends, Request
from typing import List, Dict, Any, Optional
import logging
from api.deps import auth_dep
from api.models import (
    Status, PlaybookListResponse, PlaybookInfoResponse
)
from device_plane.utils.playbook_loader import get_loader

router = APIRouter(tags=["Playbooks"])

@router.get("/v1/playbooks/list", response_model=PlaybookListResponse, dependencies=[Depends(auth_dep)])
def list_playbooks():
    """List all available playbooks"""
    try:
        loader = get_loader()
        playbooks = loader.list_playbooks()
        return PlaybookListResponse(
            status="OK",
            playbooks=playbooks,
            summary=f"Found {len(playbooks)} playbooks"
        )
    except Exception as e:
        return PlaybookListResponse(
            status="FAILED",
            summary=f"Failed to list playbooks: {e}"
        )

@router.get("/v1/playbooks/{playbook_id}", response_model=PlaybookInfoResponse, dependencies=[Depends(auth_dep)])
def get_playbook(playbook_id: str):
    """Get playbook definition"""
    try:
        loader = get_loader()
        playbook = loader.get_playbook(playbook_id)
        if playbook:
            return PlaybookInfoResponse(
                status="OK",
                playbook=playbook.dict(),
                summary=f"Playbook definition for {playbook_id}"
            )
        else:
            return PlaybookInfoResponse(
                status="FAILED",
                summary=f"Playbook not found: {playbook_id}"
            )
    except Exception as e:
        return PlaybookInfoResponse(
            status="FAILED",
            summary=f"Failed to get playbook: {e}"
        )
