"""
Shared path utilities for connector plane
Refactored from duplicate code in device_manager.py and connector_runtime/executor.py
"""
import sys
import pathlib
import logging
from typing import Optional

logger = logging.getLogger(__name__)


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


def validate_connector_path(
    entrypoint: str,
    connectors_root: pathlib.Path,
    manifest_id: str,
    fail_gracefully: bool = False
) -> Optional[pathlib.Path]:
    """
    Validate and resolve connector entrypoint path.
    
    Security: Enforces path must be within connectors_root directory.
    Rejects path traversal (..), absolute paths outside connectors_root,
    and symlinks.
    
    Args:
        entrypoint: Entrypoint path from manifest (relative or absolute)
        connectors_root: Connectors root directory
        manifest_id: Connector manifest ID for logging
        fail_gracefully: If True, return None on error; if False, raise ValueError
    
    Returns:
        Resolved pathlib.Path if valid, None if invalid (when fail_gracefully=True)
    
    Raises:
        ValueError: If path is invalid (when fail_gracefully=False)
        FileNotFoundError: If path doesn't exist (when fail_gracefully=False)
    """
    ep_str = str(entrypoint)
    
    # Reject explicit path traversal segments ('.' or '..') and embedded NUL.
    if "\x00" in ep_str:
        logger.warning(
            f"[SECURITY] Rejected entrypoint with invalid characters: {ep_str} "
            f"(connector: {manifest_id})"
        )
        if fail_gracefully:
            return None
        raise ValueError(
            f"Entrypoint path contains invalid characters: {ep_str}. "
            f"Path must be relative to connectors directory."
        )
    
    norm = ep_str.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if any(p in (".", "..") for p in parts):
        logger.warning(
            f"[SECURITY] Rejected entrypoint with path traversal segments: {ep_str} "
            f"(connector: {manifest_id})"
        )
        if fail_gracefully:
            return None
        raise ValueError(
            f"Entrypoint path contains traversal segments ('.' or '..'): {ep_str}. "
            f"Path must be within connectors directory."
        )
    
    # Parse path
    path = pathlib.Path(ep_str)
    
    # Handle absolute paths: only allow if within connectors_root
    if path.is_absolute():
        resolved_path = path.resolve(strict=False)
        try:
            resolved_path.relative_to(connectors_root)
        except ValueError:
            logger.warning(
                f"[SECURITY] Rejected absolute entrypoint outside connectors_root: {ep_str} "
                f"(resolved: {resolved_path}, connectors_root: {connectors_root}, "
                f"connector: {manifest_id})"
            )
            if fail_gracefully:
                return None
            raise ValueError(
                f"Absolute entrypoint path outside connectors directory: {ep_str}. "
                f"Path must be within {connectors_root}"
            )
        # Absolute path is within connectors_root, use it
        final_path = resolved_path
    else:
        # Relative path: resolve against connectors_root
        final_path = (connectors_root / path).resolve(strict=False)
        
        # Verify resolved path is still within connectors_root (protect against symlinks)
        try:
            final_path.relative_to(connectors_root)
        except ValueError:
            logger.warning(
                f"[SECURITY] Rejected entrypoint that resolves outside connectors_root: {ep_str} "
                f"(resolved: {final_path}, connectors_root: {connectors_root}, "
                f"connector: {manifest_id})"
            )
            if fail_gracefully:
                return None
            raise ValueError(
                f"Entrypoint path resolves outside connectors directory: {ep_str}. "
                f"Resolved to: {final_path}"
            )
    
    # Check if path exists
    if not final_path.exists():
        if fail_gracefully:
            logger.debug(
                f"Entrypoint not found: {ep_str} "
                f"(resolved: {final_path}, connector: {manifest_id})"
            )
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
