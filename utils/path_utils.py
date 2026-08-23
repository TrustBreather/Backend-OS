import os
import sys
import pathlib
import logging
from typing import Optional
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
    
    # Normalizing "workspace" keyword
    if target_path in ("workspace", "/workspace"):
        target_path = "."
    
    try:
        # Try standard normalization first
        normalized_path = _normalize_unicode_path(target_path)
        p = pathlib.Path(normalized_path)
        if not p.is_absolute():
            if not target_path or target_path == ".":
                return workspace
            p = workspace / p
        
        # resolve(strict=False) works on non-existent paths (common for writes)
        resolved = p.resolve(strict=False)
        return resolved
    except Exception:
        # Fallback to direct path handling if encoding normalization fails
        try:
            p = pathlib.Path(target_path)
            if not p.is_absolute():
                p = workspace / p
            return p.resolve(strict=False)
        except Exception:
            # Last resort
            return workspace / target_path

def resolve_job_path(job_id: str, target_path: str) -> pathlib.Path:
    """Resolve a path for a job, ensuring it stays within the workspace if jail is enabled."""
    from jobs.manager import load_job_meta
    meta = load_job_meta(job_id)
    ws = pathlib.Path(meta["workspace_path"]).resolve(strict=False)
    return _resolve_against_workspace(ws, target_path)

def resolve_job_cwd(job_id: str, cwd: str) -> str:
    """Resolve a CWD for a job, returns string."""
    return str(resolve_job_path(job_id, cwd))

def validate_path_security(job_id: str, target_path: str) -> None:
    """
    Validate that the path is secure:
    1. Checks workspace jail if enabled.
    2. Blocks Windows reserved device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9).
    """
    # 1. Reserved names (Windows)
    if sys.platform == "win32":
        validate_windows_reserved(target_path)

    # 2. Workspace Jail (Fail-closed / Safe-by-default)
    from jobs.manager import load_job_meta
    meta = load_job_meta(job_id)
    policy = meta.get("policy", {})
    
    # Check if escaping jail is explicitly permitted by policy
    workspace_jail_enabled = policy.get("workspace_jail", True)
    
    ws = pathlib.Path(meta["workspace_path"]).resolve(strict=False)
    tp = _resolve_against_workspace(ws, target_path)
    
    try:
        # Check if tp is subpath of ws
        tp.relative_to(ws)
    except (ValueError, TypeError):
        # Escaped jail
        if not workspace_jail_enabled:
            # Policy explicitly allows escaping jail
            return
            
        logger.warning(f"[SECURITY] Path escapes workspace jail: {tp} (workspace: {ws})")
        raise HTTPException(
            status_code=400,
            detail=f"Security Policy Violation: Path '{target_path}' is outside the authorized workspace. Absolute paths or directory traversals are not allowed."
        )

def is_safe_filename(filename: str) -> bool:
    """Check if a filename is safe (no path traversal, no reserved names)."""
    if not filename or filename in (".", "..", "/"):
        return False
    if "/" in filename or "\\" in filename:
        return False
    if sys.platform == "win32":
        try:
            validate_windows_reserved(filename)
        except Exception:  # noqa: BLE001 — broad catch intentional
            return False
    return True

def is_valid_connector_id(cid: str) -> bool:
    """Validate connector ID format (alphanumeric, underscores, hyphens)."""
    import re
    return bool(re.match(r'^[a-zA-Z0-9_\-]+$', cid))

def get_connectors_root() -> pathlib.Path:
    """
    Get connectors root directory, handling frozen executables (PyInstaller)
    
    This function handles different execution contexts:
    - Frozen executable (PyInstaller): Uses _MEIPASS or executable parent
    - Development: Uses __file__ parent
    
    Returns:
        Resolved pathlib.Path to connectors/ directory
    """
    if getattr(sys, 'frozen', False):
        if hasattr(sys, '_MEIPASS'):
            base_dir = pathlib.Path(sys._MEIPASS)
        else:
            base_dir = pathlib.Path(sys.executable).parent
    else:
        # For development: __file__ is utils/path_utils.py, so parent.parent is project root
        base_dir = pathlib.Path(__file__).resolve().parent.parent
    return (base_dir / "connectors").resolve()

def resolve_connector_entrypoint(manifest_id: str, ep_str: str, fail_gracefully: bool = False) -> pathlib.Path:
    """
    Resolve and validate a connector entrypoint path.
    
    Security: 
    1. Rejects path traversal (..) and null bytes.
    2. Enforces jail: resolved path must be within the connector's base directory.
    3. Rejects symlinks.
    """
    # Fix: Instead of broken import, resolve base_dir using get_connectors_root
    connectors_root = get_connectors_root()
    base_dir = (connectors_root / manifest_id).resolve()
    
    if not base_dir.exists() or not base_dir.is_dir():
        if fail_gracefully:
            return None
        raise ValueError(f"Connector base directory not found: {manifest_id} (searched: {base_dir})")
    
    # 1. Basic traversal/null check
    if ".." in ep_str or "\x00" in ep_str:
        logger.warning(f"[SECURITY] Rejected suspicious entrypoint string: {ep_str} (connector: {manifest_id})")
        if fail_gracefully: return None
        raise ValueError(f"Security Violation: Suspicious characters in entrypoint path: {ep_str}")

    ep_path = pathlib.Path(ep_str)
    if ep_path.is_absolute():
        final_path = ep_path.resolve(strict=False)
    else:
        # Resolve against base_dir
        final_path = (base_dir / ep_path).resolve(strict=False)
        
    # 2. Jail Check: Final path must be inside base_dir
    try:
        final_path.relative_to(base_dir)
    except (ValueError, TypeError):
        logger.warning(f"[SECURITY] Entrypoint escapes connector jail: {ep_str} (resolved: {final_path}, base: {base_dir})")
        if fail_gracefully: return None
        raise ValueError(
            f"Entrypoint path resolves outside connectors directory: {ep_str}. "
            f"Resolved to: {final_path}"
        )

    if not final_path.exists():
        if fail_gracefully:
            return None
        raise FileNotFoundError(
            f"Connector entrypoint not found: {ep_str} "
            f"(resolved: {final_path}, connector: {manifest_id})"
        )
    
    # Reject symlinks for security (prevents symlink attacks)
    if final_path.is_symlink():
        logger.warning(
            f"[SECURITY] Rejected symlink entrypoint: {ep_str} "
            f"(resolved: {final_path}, connector: {manifest_id})"
        )
        if fail_gracefully:
            return None
        raise ValueError(
            f"Entrypoint cannot be a symlink: {ep_str}. "
            f"Use actual file path instead."
        )
    
    # Must be a .py file
    if not final_path.suffix == ".py":
        if fail_gracefully:
            logger.warning(
                f"Entrypoint must be a Python file (.py): {ep_str} "
                f"(connector: {manifest_id})"
            )
            return None
        raise ValueError(
            f"Entrypoint must be a Python file (.py): {ep_str}"
        )
    
    return final_path

def validate_connector_path(entrypoint: str, connectors_root: pathlib.Path, manifest_id: str, fail_gracefully: bool = False) -> Optional[pathlib.Path]:
    """
    Backward compatibility wrapper for legacy callers (e.g. DeviceManager).
    Logic is identical to resolve_connector_entrypoint but accepts connectors_root explicitly.
    """
    base_dir = (connectors_root / manifest_id).resolve()
    if not base_dir.exists() or not base_dir.is_dir():
        if fail_gracefully: return None
        raise ValueError(f"Connector base directory not found: {manifest_id}")
        
    if ".." in entrypoint or "\x00" in entrypoint:
        if fail_gracefully: return None
        raise ValueError(f"Security Violation: Path traversal in entrypoint: {entrypoint}")
        
    ep_path = pathlib.Path(entrypoint)
    if ep_path.is_absolute():
        final_path = ep_path.resolve(strict=False)
    else:
        final_path = (base_dir / ep_path).resolve(strict=False)
        
    try:
        final_path.relative_to(base_dir)
    except (ValueError, TypeError):
        if fail_gracefully: return None
        raise ValueError(
            f"Entrypoint path resolves outside connectors directory: {entrypoint}. "
            f"Resolved to: {final_path}"
        )
        
    if not final_path.exists():
        if fail_gracefully: return None
        raise FileNotFoundError(
            f"Connector entrypoint not found: {entrypoint} "
            f"(resolved: {final_path}, connector: {manifest_id})"
        )
        
    if final_path.is_symlink():
        if fail_gracefully: return None
        raise ValueError(
            f"Entrypoint cannot be a symlink: {entrypoint}. "
            f"Use actual file path instead."
        )
        
    if not final_path.suffix == ".py":
        if fail_gracefully: return None
        raise ValueError(
            f"Entrypoint must be a Python file (.py): {entrypoint}"
        )
        
    return final_path
