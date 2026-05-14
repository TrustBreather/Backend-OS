from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import FileResponse
from typing import List, Dict, Any, Optional, Literal
import pathlib
import uuid
import time
import logging
import base64

from api.deps import auth_dep
from api.models import Status, ArtifactRef
from jobs.manager import load_job_meta, save_artifact
from jobs.artifacts import artifacts_dir
import file_actions_helpers as file_helpers
from utils.ticket_utils import create_public_ticket, get_public_ticket

router = APIRouter(tags=["GPT Actions"])

@router.get("/v1/public/files/{ticket}", include_in_schema=True)
def public_file_download(ticket: str):
    """Public (no-auth) file download used by openaiFileResponse URL mode."""
    entry = get_public_ticket(ticket)
    if not entry:
        raise HTTPException(status_code=404, detail="Ticket not found or expired")

    path = pathlib.Path(entry["path"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="File not found")

    return FileResponse(
        path=str(path),
        filename=entry.get("filename") or path.name,
        media_type=entry.get("mime_type") or "application/octet-stream",
    )

@router.post("/v1/actions/ingest_files", dependencies=[Depends(auth_dep)])
def ingest_conversation_files(req: Any, request: Request):
    # Placeholder for logic from app.py
    return {"status": "OK", "summary": "Action logic moved"}
