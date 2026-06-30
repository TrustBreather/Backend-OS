from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict

from dotenv import load_dotenv
from fastapi import Depends, FastAPI
from fastapi.responses import StreamingResponse

from api.deps import auth_dep
from api.models import CreateJobRequest, CreateJobResponse
from api.routers import ui
from core.config import JOBS_DIR
from jobs.artifacts import job_dir
from mcp_sse_router import router as mcp_router


load_dotenv(Path(__file__).resolve().parent / ".env")

app = FastAPI(title="Backend-OS UI Engine Standalone", version="1.0.0")
app.include_router(ui.router)
app.include_router(mcp_router)


@app.get("/health")
@app.get("/v1/health")
def health() -> Dict[str, Any]:
    return {"status": "OK", "standalone": True, "mcp_enabled": True}


@app.post("/v1/jobs", response_model=CreateJobResponse, dependencies=[Depends(auth_dep)])
def create_job(req: CreateJobRequest) -> CreateJobResponse:
    job_id = f"j_{uuid.uuid4().hex}"
    workspace_path = Path(req.workspace_root).expanduser() / job_id
    workspace_path.mkdir(parents=True, exist_ok=True)
    jd = job_dir(job_id)
    jd.mkdir(parents=True, exist_ok=True)
    (jd / "artifacts").mkdir(parents=True, exist_ok=True)
    meta = {
        "job_id": job_id,
        "goal": req.goal,
        "workspace_path": str(workspace_path),
        "policy": req.policy.model_dump(),
        "status": "OK",
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    (jd / "job.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (jd / "events.ndjson").write_text("", encoding="utf-8")
    return CreateJobResponse(job_id=job_id, status="OK", workspace_path=str(workspace_path), goal=req.goal)


@app.get("/v1/swarm/ping", dependencies=[Depends(auth_dep)])
def swarm_ping() -> Dict[str, str]:
    return {"status": "OK"}


@app.get("/v1/swarm/sse/events", dependencies=[Depends(auth_dep)])
def swarm_sse_events() -> StreamingResponse:
    def events():
        yield "event: ping\ndata: {\"status\":\"OK\"}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("PORT", "3210")))
