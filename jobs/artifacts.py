import os
import sys
import uuid
import pathlib
import logging
from typing import Optional

# Ensure parent root is reachable for sibling imports
root_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if root_path not in sys.path:
    sys.path.append(root_path)

from core.config import JOBS_DIR
from api.models import ArtifactRef

logger = logging.getLogger("backendos.artifacts")

def job_dir(job_id: str) -> pathlib.Path:
    return JOBS_DIR / job_id

def artifacts_dir(job_id: str) -> pathlib.Path:
    d = job_dir(job_id) / "artifacts"
    d.mkdir(parents=True, exist_ok=True)
    return d

def _prune_artifacts(job_id: str) -> None:
    """Best-effort retention to prevent disk blow-up under stress."""
    try:
        max_files = int(os.getenv("MAX_ARTIFACT_FILES", "300"))
        if max_files <= 0:
            return
        ad = artifacts_dir(job_id)
        files = [p for p in ad.glob("*") if p.is_file()]
        if len(files) <= max_files:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        for p in files[: max(0, len(files) - max_files)]:
            try:
                p.unlink()
            except Exception as e:
                logger.warning(
                    f"Failed to prune artifact file (best-effort, continuing): "
                    f"job_id={job_id}, file={p}, error={type(e).__name__}: {e}"
                )
    except Exception as e:
        logger.warning(
            f"Failed to prune artifacts (best-effort, continuing): "
            f"job_id={job_id}, error={type(e).__name__}: {e}",
            exc_info=True
        )

def save_artifact(job_id: str, kind: str, content: bytes, ext: str, mime: Optional[str] = None) -> ArtifactRef:
    """Save artifact securely with log truncation boundaries."""
    aid = f"{kind}_{uuid.uuid4().hex[:8]}"
    path = artifacts_dir(job_id) / f"{aid}.{ext}"
    
    if kind == "log":
        max_bytes = int(os.getenv("MAX_LOG_ARTIFACT_BYTES", "1048576"))
        if max_bytes > 0 and len(content) > max_bytes:
            marker = f"\n...[log truncated: {len(content)} bytes -> {max_bytes} bytes]...\n".encode("utf-8")
            keep = max_bytes - len(marker)
            if keep <= 0:
                content = content[-max_bytes:]
            else:
                content = marker + content[-keep:]
                
    path.write_bytes(content)
    _prune_artifacts(job_id)
    return ArtifactRef(id=aid, kind=kind, mime=mime)
