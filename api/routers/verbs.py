from fastapi import APIRouter, HTTPException, Depends, Request
from typing import List, Dict, Any, Optional
import logging
from api.deps import auth_dep
from api.models import Status

router = APIRouter(tags=["Verbs"])

from api.models import (
    VerbExecuteRequest, VerbExecuteResponse, 
    VerbListResponse, VerbInfoResponse, ChangedInfo
)
from jobs.manager import load_job_meta

logger = logging.getLogger(__name__)

@router.get("/v1/verbs/list", response_model=VerbListResponse, dependencies=[Depends(auth_dep)])
def list_verbs():
    """List all available verbs"""
    try:
        from device_plane.utils.verb_registry import get_registry
        registry = get_registry()
        verbs = registry.list_verbs()
        return VerbListResponse(
            status="OK",
            verbs=verbs,
            summary=f"Found {len(verbs)} verbs"
        )
    except Exception as e:
        logger.error(f"Failed to list verbs: {e}")
        return VerbListResponse(
            status="FAILED",
            summary=f"Failed to list verbs: {e}"
        )

@router.get("/v1/verbs/{verb_id}", response_model=VerbInfoResponse, dependencies=[Depends(auth_dep)])
def get_verb_info(verb_id: str):
    """Get verb definition and schema"""
    try:
        from device_plane.utils.verb_registry import get_registry
        registry = get_registry()
        verb_def = registry.get_verb(verb_id)
        if verb_def:
            return VerbInfoResponse(
                status="OK",
                verb=verb_def.dict(),
                summary=f"Verb definition for {verb_id}"
            )
        else:
            return VerbInfoResponse(
                status="FAILED",
                summary=f"Verb not found: {verb_id}"
            )
    except Exception as e:
        logger.error(f"Failed to get verb info for {verb_id}: {e}")
        return VerbInfoResponse(
            status="FAILED",
            summary=f"Failed to get verb info: {e}"
        )

@router.post("/v1/verbs/{verb_id}/execute", response_model=VerbExecuteResponse, dependencies=[Depends(auth_dep)])
def execute_verb(verb_id: str, req: VerbExecuteRequest):
    """Execute a verb"""
    try:
        load_job_meta(req.job_id)  # Verify job exists
        
        from device_plane.utils.verb_executor import VerbExecutor
        executor = VerbExecutor()
        approval_token = getattr(req, 'approval_token', None)
        result = executor.execute_verb(verb_id, req.job_id, req.parameters, approval_token=approval_token)
        
        artifacts = getattr(result, 'artifacts', [])
        if not artifacts and isinstance(result.evidence, dict):
            artifacts = result.evidence.get("artifacts", [])
        
        changed = ChangedInfo()
        if hasattr(result, 'changed'):
            changed = result.changed
        elif isinstance(result.output, dict):
            if 'files_created' in result.output:
                changed.files_created = result.output['files_created']
            if 'files_modified' in result.output:
                changed.files_modified = result.output['files_modified']
        
        suggested_next = "continue"
        if result.status == "FAILED":
            suggested_next = "retry"
        elif result.status == "NEED_APPROVAL":
            suggested_next = "approve_required"
        
        return VerbExecuteResponse(
            status=result.status,
            verb_id=verb_id,
            output=result.output,
            evidence=result.evidence,
            artifacts=artifacts,
            summary=result.error or f"Verb {verb_id} executed",
            suggested_next=suggested_next,
            changed=changed
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Execution failed for verb {verb_id}: {e}")
        return VerbExecuteResponse(
            status="FAILED",
            verb_id=verb_id,
            summary=f"Execution failed: {e}",
            suggested_next="retry",
            changed=ChangedInfo()
        )

