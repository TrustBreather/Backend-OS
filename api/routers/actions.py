from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import FileResponse
from typing import List, Dict, Any, Optional, Literal
import pathlib
import uuid
import time
import logging
import base64

from api.deps import auth_dep
from api.models import (
    Status, ArtifactRef, 
    IngestOpenAIFilesRequest, IngestOpenAIFilesResponse,
    CreateJobRequest
)
from api.routers.jobs import create_job
from jobs.manager import load_job_meta
from jobs.artifacts import artifacts_dir, save_artifact
import utils.file_actions_helpers as file_helpers

router = APIRouter(tags=["GPT Actions"])

from utils.ticket_utils import create_public_ticket

logger = logging.getLogger(__name__)

@router.post("/v1/actions/ingest_files", response_model=IngestOpenAIFilesResponse, dependencies=[Depends(auth_dep)])
def ingest_conversation_files(req: IngestOpenAIFilesRequest, request: Request):
    """Download up to 10 conversation files, store them in the job workspace, and return a consolidated dump."""
    if req.job_id:
        job_id = req.job_id
        meta = load_job_meta(job_id)
    else:
        created = create_job(CreateJobRequest(goal=req.goal or "ingest conversation files"))
        job_id = created.job_id
        meta = load_job_meta(job_id)

    ws = pathlib.Path(meta["workspace_path"])
    inputs_dir = ws / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)

    saved_paths: List[str] = []
    
    try:
        downloaded = file_helpers.download_openai_file_id_refs(
            openaiFileIdRefs=req.openaiFileIdRefs or [],
            dest_dir=str(inputs_dir),
            timeout_seconds=15
        )
    except Exception as e:
        logger.error(f"Failed to download files: {e}")
        raise HTTPException(status_code=400, detail=f"Failed to download files: {str(e)}")

    for df in downloaded:
        saved_paths.append(df.local_path)
        try:
            with open(df.local_path, "rb") as f:
                content = f.read()
            ext = df.original_name.split(".")[-1] if "." in df.original_name else "bin"
            save_artifact(job_id, f"openai_upload_{df.file_id}", content, ext, df.mime_type)
        except Exception as e:
            logger.warning(f"Failed to save artifact for {df.original_name}: {e}")

    if not downloaded:
         raise HTTPException(status_code=400, detail="No files were successfully downloaded from openaiFileIdRefs.")

    dump_name = file_helpers.sanitize_filename(req.output_name.replace(".zip", ".md") or "ingested_files.md")
    if not dump_name.lower().endswith(".md"):
        dump_name += ".md"

    temp_dump_path = artifacts_dir(job_id) / f"temp_{uuid.uuid4().hex}_{dump_name}"
    dump_input = [(df.local_path, df.original_name, df.mime_type) for df in downloaded]
    
    success, msg = file_helpers.create_markdown_dump(dump_input, str(temp_dump_path))
    if not success:
        return IngestOpenAIFilesResponse(status="FAILED", job_id=job_id, summary=f"Failed to create dump: {msg}")

    dump_bytes = temp_dump_path.read_bytes()
    SAFE_LIMIT = file_helpers.MAX_FILE_BYTES_DEFAULT
    all_artifacts: List[ArtifactRef] = []
    
    summary_extra = ""
    openai_file_response: Optional[List[Any]] = None

    if len(dump_bytes) <= SAFE_LIMIT:
        dump_art = save_artifact(job_id, "openai_dump", dump_bytes, "md", "text/markdown")
        all_artifacts.append(dump_art)
        dump_final_path = artifacts_dir(job_id) / f"{dump_art.id}.md"
        
        return_mode = req.return_mode
        # Fallback to URL if > 2MB even if inline was requested
        if return_mode == "inline" and len(dump_bytes) > 2 * 1024 * 1024:
            return_mode = "url"

        if return_mode == "inline":
            b64 = base64.b64encode(dump_bytes).decode("ascii")
            openai_file_response = [{
                "name": dump_name,
                "mime_type": "text/markdown",
                "content": b64,
            }]
            # Still create a ticket for local reference
            create_public_ticket(dump_final_path, dump_name, "text/markdown", ttl_sec=1200)
        else:
            ticket = create_public_ticket(dump_final_path, dump_name, "text/markdown", ttl_sec=1200)
            base_url = str(request.base_url).rstrip("/")
            summary_extra = f" Download link: {base_url}/v1/public/files/{ticket}"
            openai_file_response = [f"{base_url}/v1/public/files/{ticket}"]
    else:
        try:
            chunks = file_helpers.chunk_file(str(temp_dump_path), chunk_size_bytes=SAFE_LIMIT)
            tickets = []
            openai_file_response = []
            base_url = str(request.base_url).rstrip("/")
            
            for i, chunk_path_str in enumerate(chunks):
                chunk_path = pathlib.Path(chunk_path_str)
                c_bytes = chunk_path.read_bytes()
                c_art = save_artifact(job_id, f"openai_dump_part{i+1}", c_bytes, "md", "text/markdown")
                all_artifacts.append(c_art)
                c_final_path = artifacts_dir(job_id) / f"{c_art.id}.md"
                t = create_public_ticket(c_final_path, chunk_path.name, "text/markdown", ttl_sec=1200)
                tickets.append(t)
                openai_file_response.append(f"{base_url}/v1/public/files/{t}")
            
            summary_extra = " Files too large, split into parts: " + " ".join([f"{base_url}/v1/public/files/{t}" for t in tickets])
        except Exception as e:
            logger.error(f"Chunking failed: {e}")
            raise HTTPException(status_code=500, detail=f"Chunking failed: {str(e)}")

    return IngestOpenAIFilesResponse(
        status="OK",
        job_id=job_id,
        summary=f"Ingested {len(downloaded)} file(s) and combined into {dump_name}.{summary_extra}",
        saved_paths=saved_paths,
        artifacts=all_artifacts,
        openai_file_response=openai_file_response
    )


