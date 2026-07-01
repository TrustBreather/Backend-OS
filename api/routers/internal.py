import base64
from fastapi import APIRouter, Request, Depends
from api.deps import auth_dep
from jobs.manager import append_event
from jobs.artifacts import save_artifact

router = APIRouter(tags=["Internal"])

@router.post("/v1/internal/events/{job_id}")
async def internal_add_event(job_id: str, event: dict, request: Request, auth=Depends(auth_dep)):
    """Nhận event từ các service con"""
    append_event(job_id, event)
    return {"status": "OK"}

@router.post("/v1/internal/artifacts")
async def internal_save_artifact(data: dict, request: Request, auth=Depends(auth_dep)):
    content = base64.b64decode(data["content"])
    art = save_artifact(data["job_id"], data["kind"], content, data["ext"], data["mime"])
    return {"artifact_id": art.id}
