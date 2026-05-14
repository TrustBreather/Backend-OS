import os
import sys
import pathlib
import logging
from fastapi import HTTPException

# Ensure parent root is reachable for sibling imports
root_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if root_path not in sys.path:
    sys.path.append(root_path)

from utils.encoding_utils import _normalize_unicode_path
from utils.validation import validate_windows_reserved

logger = logging.getLogger("backendos.path_utils")

def _resolve_against_workspace(workspace: pathlib.Path, target_path: str) -> pathlib.Path:
    """
    Resolve a path for a job:
    - If relative, treat it as relative to workspace (NOT server CWD).
    - If absolute, keep it.
    - Normalizes Unicode paths for Windows compatibility.
    - Backward compatibility: "workspace" or "/workspace" → workspace root (.)
    """
    target_path = target_path.strip()
    
    if target_path in ("workspace", "/workspace"):
        target_path = "."
    
    try:
        normalized_path = _normalize_unicode_path(target_path)
        p = pathlib.Path(normalized_path)
        if not p.is_absolute():
            if not target_path or target_path == ".":
                return workspace
            p = workspace / p
        resolved = p.resolve(strict=False)
        return resolved
    except Exception:
        try:
            p = pathlib.Path(target_path)
            if not p.is_absolute():
                p = workspace / p
            return p.resolve(strict=False)
        except Exception:
            return workspace / target_path

def resolve_job_path(job_id: str, target_path: str) -> pathlib.Path:
    from jobs.manager import load_job_meta
    meta = load_job_meta(job_id)
    ws = pathlib.Path(meta["workspace_path"]).resolve(strict=False)
    return _resolve_against_workspace(ws, target_path)

def resolve_job_cwd(job_id: str, cwd: str) -> str:
    return str(resolve_job_path(job_id, cwd))

def validate_path_security(job_id: str, target_path: str) -> None:
    """
    Validate that the path is secure:
    1. Checks workspace jail if enabled.
    2. Blocks Windows reserved device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9).
    """
    try:
        if sys.platform == "win32":
            validate_windows_reserved(target_path)

        from jobs.manager import load_job_meta
        meta = load_job_meta(job_id)
        policy = meta.get("policy", {})
        
        if not policy.get("workspace_jail", False):
            return
        
        strict_mode = os.getenv("WORKSPACE_JAIL_STRICT", "1").lower() in ("1", "true", "yes")
        ws = pathlib.Path(meta["workspace_path"]).resolve(strict=False)
        tp = _resolve_against_workspace(ws, target_path)
        
        try:
            tp.relative_to(ws)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail=f"Path escapes workspace jail: {tp} not under {ws}")
        except Exception as e:
            if strict_mode:
                logger.error(
                    f"Workspace jail check failed (strict mode): job_id={job_id}, "
                    f"path={target_path}, error={type(e).__name__}: {e}",
                    exc_info=True
                )
                raise HTTPException(
                    status_code=400,
                    detail=f"Workspace jail check failed: {type(e).__name__}: {e}. "
                           f"Path may contain invalid characters or be unresolvable."
                )
            else:
                logger.warning(
                    f"Workspace jail check failed (non-strict mode, allowing): "
                    f"job_id={job_id}, path={target_path}, error={type(e).__name__}: {e}"
                )
    except HTTPException:
        raise
    except Exception as e:
        strict_mode = os.getenv("WORKSPACE_JAIL_STRICT", "1").lower() in ("1", "true", "yes")
        if strict_mode:
            logger.error(
                f"Workspace jail check failed (outer exception, strict mode): "
                f"job_id={job_id}, path={target_path}, error={type(e).__name__}: {e}",
                exc_info=True
            )
            raise HTTPException(
                status_code=400,
                detail=f"Workspace jail check failed: {type(e).__name__}: {e}. "
                       f"Cannot validate path (job may not exist or metadata invalid)."
            )
        else:
            logger.warning(
                f"Workspace jail check failed silently (non-strict mode): "
                f"job_id={job_id}, path={target_path}, error={type(e).__name__}: {e}"
            )
