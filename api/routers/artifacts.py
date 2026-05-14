from fastapi import APIRouter, HTTPException, Depends
from fastapi.responses import FileResponse
from typing import List, Dict, Any
import logging
import pathlib

from api.deps import auth_dep
from jobs.manager import load_job_meta
from jobs.artifacts import artifacts_dir

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Artifacts"])

@router.get("/v1/artifacts/{job_id}/{artifact_id}/meta", dependencies=[Depends(auth_dep)])
def artifact_meta(job_id: str, artifact_id: str):
    ad = artifacts_dir(job_id)
    matches = list(ad.glob(f"{artifact_id}.*"))
    if not matches:
        raise HTTPException(status_code=404, detail="Artifact not found")
    f = matches[0]
    return {"artifact_id": artifact_id, "filename": f.name, "path": str(f), "size": f.stat().st_size}

@router.get("/v1/artifacts/{job_id}/{artifact_id}/download", dependencies=[Depends(auth_dep)])
def artifact_download(job_id: str, artifact_id: str):
    ad = artifacts_dir(job_id)
    matches = list(ad.glob(f"{artifact_id}.*"))
    if not matches:
        raise HTTPException(status_code=404, detail="Artifact not found")
    f = matches[0]
    return FileResponse(path=str(f), filename=f.name)

@router.get("/v1/jobs/{job_id}/artifacts", dependencies=[Depends(auth_dep)])
def list_job_artifacts(job_id: str):
    """List all artifacts for a job"""
    try:
        load_job_meta(job_id)
        artifacts_path = artifacts_dir(job_id)
        artifacts_list = []
        if artifacts_path.exists():
            for f in artifacts_path.glob("*"):
                if f.is_file():
                    stem = f.stem
                    kind = stem.split("_")[0] if "_" in stem else "unknown"
                    artifacts_list.append({
                        "id": stem,
                        "kind": kind,
                        "filename": f.name,
                        "size": f.stat().st_size,
                        "mtime": f.stat().st_mtime
                    })
        artifacts_list.sort(key=lambda x: x.get("mtime", 0), reverse=True)
        return {
            "job_id": job_id,
            "status": "OK",
            "artifacts": artifacts_list,
            "count": len(artifacts_list),
            "summary": f"Found {len(artifacts_list)} artifact(s)"
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
