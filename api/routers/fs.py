from fastapi import APIRouter, HTTPException, Depends, Request
from typing import Optional, List, Dict, Any
import os
import uuid
import logging
import pathlib

from api.models import (
    FsListRequest, FsListResponse,
    FsReadRequest, FsReadResponse,
    FsWriteRequest, FsWriteResponse,
    FsReplaceRequest, FsReplaceResponse, FsSearchRequest, FsSearchResponse,
    ChangedInfo
)
from api.deps import auth_dep
from jobs.manager import append_event, load_job_meta
from jobs.artifacts import artifacts_dir, save_artifact
import utils.file_actions_helpers as file_helpers
from utils.path_utils import resolve_job_path, validate_path_security
from utils.encoding_utils import infer_encoding_from_path
from utils.error_utils import get_user_friendly_error
from utils.ticket_utils import create_public_ticket
from api.error_contract import ErrorCode, error_response

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Filesystem"])

@router.post("/v1/fs/list", response_model=FsListResponse, dependencies=[Depends(auth_dep)])
def fs_list(req: FsListRequest, request: Request):
    """List files and directories"""
    try:
        p = resolve_job_path(req.job_id, req.path)
        validate_path_security(req.job_id, str(p))
        
        if not p.exists():
            return FsListResponse(
                status="FAILED",
                entries=[],
                returned_count=0,
                truncated=False,
                summary=get_user_friendly_error("FILE_NOT_FOUND", {
                    "path": req.path,
                    "suggestions": ["Check spelling", "Verify path exists", "Check permissions"]
                }),
                error_code="FILE_NOT_FOUND"
            )

        pattern = req.pattern or "*"
        max_entries = int(req.max_entries or 2000)
        
        # Try to access the path first
        try:
            if p.is_dir():
                _ = list(p.iterdir())[:1]
            elif p.is_file():
                _ = p.stat()
        except PermissionError as pe:
            logger.warning(f"Permission denied accessing path {req.path}: {pe}")
            return FsListResponse(
                status="FAILED",
                entries=[],
                returned_count=0,
                truncated=False,
                summary=get_user_friendly_error("PERMISSION_DENIED", {
                    "path": req.path,
                    "suggestions": ["Run as administrator", "Check file permissions", "Verify path is accessible"]
                }),
                error_code="PERMISSION_DENIED"
            )
        
        if req.recursive:
            it = p.rglob(pattern)
        else:
            it = p.glob(pattern)

        all_entries = []
        for x in it:
            if req.directories_only and not x.is_dir():
                continue
            all_entries.append(str(x))
            if len(all_entries) >= 20000: # Hard cap
                break

        truncated = len(all_entries) > max_entries
        entries = all_entries[:max_entries]

        summary = f"Found {len(all_entries)} entries matching {pattern}."
        if truncated:
            summary += f" Truncated to first {max_entries} entries in preview; use download for full list."

            try:
                aid = f"fs_list_{uuid.uuid4().hex[:8]}"
                full_list_text = "\n".join(all_entries)
                save_path = artifacts_dir(req.job_id) / f"{aid}.txt"
                save_path.write_text(full_list_text, encoding="utf-8")
                
                # Create a public ticket for the result artifact
                ticket = create_public_ticket(save_path, f"{aid}.txt", "text/plain", ttl_sec=3600)
                
                if request:
                    base_url = str(request.base_url).rstrip("/")
                    summary += f" Download link: {base_url}/v1/public/files/{ticket}"
                else:
                    summary += f" [Public ticket created: {ticket}]"
            except Exception as e:
                logger.warning(f"Failed to create public ticket for fs_list: {e}")

        append_event(req.job_id, {
            "level": "info",
            "type": "fs_list",
            "path": req.path,
            "pattern": pattern,
            "returned_count": len(entries),
            "truncated": truncated
        })

        return FsListResponse(
            status="DONE",
            entries=entries,
            returned_count=len(entries),
            truncated=truncated,
            summary=summary,
            suggested_next="continue",
        )
    except PermissionError:
        return FsListResponse(
            status="FAILED",
            entries=[],
            summary=get_user_friendly_error("PERMISSION_DENIED", {"path": req.path}),
            error_code="PERMISSION_DENIED"
        )
    except OSError as e:
        return FsListResponse(
            status="FAILED",
            entries=[],
            summary=get_user_friendly_error("IO_ERROR", {"error": str(e), "path": req.path}),
            error_code="IO_ERROR",
            suggested_next="retry"
        )
    except Exception as e:
        logger.error(f"Unexpected error in fs_list: {e}", exc_info=True)
        return FsListResponse(
            status="FAILED",
            entries=[],
            summary=get_user_friendly_error("UNKNOWN", {"error": str(e)}),
        )

@router.post("/v1/fs/read", response_model=FsReadResponse, dependencies=[Depends(auth_dep)])
def fs_read(req: FsReadRequest, request: Request):
    """Read file content"""
    try:
        load_job_meta(req.job_id)  # Verify job exists first - will raise HTTPException if not found
    except HTTPException:
        raise  # Re-raise HTTPException (will be handled by exception handler to add error_code/suggested_next)
    
    p = resolve_job_path(req.job_id, req.path)
    validate_path_security(req.job_id, str(p))
    if not p.exists():
        suggestions = ["Check file path", "Verify file exists"]
        try:
            if p.parent.exists() and p.parent.is_dir():
                available_files = [f.name for f in p.parent.iterdir()][:5]
                if available_files:
                    suggestions.append(f"Available items in directory: {', '.join(available_files)}")
        except Exception:
            pass
            
        return error_response(
            status_code=404,
            error_code=ErrorCode.FILE_NOT_FOUND,
            summary=get_user_friendly_error("FILE_NOT_FOUND", {
                "path": req.path,
                "suggestions": suggestions
            }),
            suggested_next="ask_user",
        )

    # Stream read to avoid loading large files into RAM
    try:
        # Cap max_bytes to 100MB to prevent MemoryError attacks
        safe_max_bytes = min(req.max_bytes, 100 * 1024 * 1024)
        
        with p.open("rb") as f:
            data = f.read(safe_max_bytes + 1)  # Read max_bytes + 1 to detect truncation
        truncated = len(data) > safe_max_bytes
        slice_bytes = data[:safe_max_bytes]
    except (MemoryError, OverflowError):
        return FsReadResponse(
            status="FAILED",
            content="",
            truncated=False,
            summary="Requested read size too large (max 100MB)",
            error_code="MEMORY_LIMIT_EXCEEDED",
            suggested_next="ask_user"
        )
    except PermissionError as e:
        logger.warning(f"Permission denied reading file {req.path}: {e}")
        return FsReadResponse(
            status="FAILED",
            content="",
            truncated=False,
            summary=get_user_friendly_error("PERMISSION_DENIED", {"path": req.path}),
            error_code="PERMISSION_DENIED"
        )
    except FileNotFoundError:
        suggestions = ["Check file path", "Verify file exists"]
        try:
            if p.parent.exists() and p.parent.is_dir():
                available_files = [f.name for f in p.parent.iterdir()][:5]
                if available_files:
                    suggestions.append(f"Available items in directory: {', '.join(available_files)}")
        except Exception:
            pass

        return FsReadResponse(
            status="FAILED",
            content="",
            truncated=False,
            summary=get_user_friendly_error("FILE_NOT_FOUND", {
                "path": req.path,
                "suggestions": suggestions
            }),
            error_code="FILE_NOT_FOUND",
            suggested_next="ask_user"  # File not found, ask user
        )
    except OSError as e:
        logger.error(f"I/O error reading file {req.path}: {e}")
        return FsReadResponse(
            status="FAILED",
            content="",
            truncated=False,
            summary=get_user_friendly_error("IO_ERROR", {"error": str(e), "path": req.path}),
            error_code="IO_ERROR",
            suggested_next="retry"  # IO error, suggest retry
        )
    except Exception as e:
        logger.error(f"Unexpected error in fs_read: {e}", exc_info=True)
        return FsReadResponse(
            status="FAILED",
            content="",
            truncated=False,
            summary=get_user_friendly_error("UNKNOWN", {"error": str(e)}),
            error_code="READ_ERROR",
            suggested_next="retry"  # Read error, suggest retry
        )
    
    # Best-effort decode (handle BOM + common Windows encodings)
    import codecs
    try:
        if slice_bytes.startswith(codecs.BOM_UTF8):
            text = slice_bytes.decode("utf-8-sig", errors="replace")
        elif slice_bytes.startswith(codecs.BOM_UTF16_LE) or slice_bytes.startswith(codecs.BOM_UTF16_BE):
            text = slice_bytes.decode("utf-16", errors="replace")
        else:
            try:
                text = slice_bytes.decode("utf-8")
            except UnicodeDecodeError:
                # Vietnamese Windows default is often Windows-1258
                try:
                    text = slice_bytes.decode("cp1258")
                except Exception:
                    text = slice_bytes.decode("utf-8", errors="replace")
    except Exception:
        text = slice_bytes.decode("utf-8", errors="replace")
    
    # FIX: Normalize newlines for consistency (Windows \r\n -> \n)
    # This ensures write/read consistency: if we write \n, we read \n
    text = text.replace('\r\n', '\n').replace('\r', '\n')

    file_urls = None
    if truncated:
        try:
            # Generate a public ticket for the full file
            # Default TTL 10 mins is fine for a quick read
            # Detect mime type from extension
            ext = p.suffix.lower().lstrip(".")
            import mimetypes
            mime = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
            
            ticket = create_public_ticket(p, p.name, mime, ttl_sec=600)
            base_url = str(request.base_url).rstrip("/")
            file_urls = [f"{base_url}/v1/public/files/{ticket}"]
        except Exception as e:
            logger.warning(f"Failed to create public ticket for truncated fs_read: {e}")

    if req.start_line is not None or req.end_line is not None:
        lines = text.splitlines(keepends=True)
        start = max(0, (req.start_line or 1) - 1)
        end = len(lines) if req.end_line is None else min(len(lines), req.end_line)
        sliced_lines = lines[start:end]
        if req.include_line_numbers:
            sliced_lines = [f"{start + i + 1:4d} | {line}" for i, line in enumerate(sliced_lines)]
        text = "".join(sliced_lines)
        if end < len(lines):
            truncated = True
            
    elif req.include_line_numbers:
        lines = text.splitlines(keepends=True)
        sliced_lines = [f"{i + 1:4d} | {line}" for i, line in enumerate(lines)]
        text = "".join(sliced_lines)
        
    return FsReadResponse(
        status="DONE",
        content=text,
        truncated=truncated,
        summary=f"Read {min(len(data), req.max_bytes)} bytes" + (" (truncated)." if truncated else "."),
        suggested_next="continue",
        openaiFileResponse=file_urls or None,
    )

@router.post("/v1/fs/write", response_model=FsWriteResponse, dependencies=[Depends(auth_dep)])
def fs_write(req: FsWriteRequest):
    """Write content to file"""
    try:
        p = resolve_job_path(req.job_id, req.path)
        validate_path_security(req.job_id, str(p))
        
        # FIX WARN-004 + BUG-002: Track file existence BEFORE write for accurate ChangedInfo
        file_existed_before = p.exists()
        
        if file_existed_before and not req.overwrite:
            return error_response(
                status_code=409,
                error_code=ErrorCode.POLICY_VIOLATION,
                summary="File already exists and overwrite is set to False",
                suggested_next="ask_user",
                detail={"path": req.path},
            )
        
        # Ensure parent directory exists
        p.parent.mkdir(parents=True, exist_ok=True)
        
        encoding = req.encoding
        if encoding == "auto":
            encoding = infer_encoding_from_path(req.path)
            
        try:
            encoded_content = req.content.encode(encoding)
        except Exception:
            # Fallback to utf-8 if specified encoding fails
            encoded_content = req.content.encode("utf-8", errors="replace")

        if req.atomic:
            # Atomic write via temp file
            temp_file = p.parent / (p.name + f".{uuid.uuid4().hex[:8]}.tmp")
            try:
                temp_file.write_bytes(encoded_content)
                if p.exists():
                    try:
                        p.unlink() # Windows replace fallback
                    except Exception:  # noqa: BLE001 — broad catch intentional
                        pass
                temp_file.replace(p)
            except Exception as e:
                if temp_file.exists():
                    try: temp_file.unlink()
                    except: pass
                raise e
        else:
            p.write_bytes(encoded_content)
                
        append_event(req.job_id, {
            "level": "info",
            "type": "fs_write",
            "path": req.path,
            "encoding": encoding,
            "atomic": req.atomic,
            "size_bytes": len(encoded_content)
        })

        # FIX BUG-002: Use "DONE" instead of "OK" for consistency with plan executor
        # FIX WARN-004: Use pre-write existence flag for correct files_created vs files_modified
        return FsWriteResponse(
            status="DONE",
            summary=f"Successfully wrote to {req.path}",
            changed=ChangedInfo(
                files_modified=[req.path] if file_existed_before else [],
                files_created=[req.path] if not file_existed_before else []
            )
        )
    except HTTPException:
        raise  # Re-raise — do not swallow HTTPException from job/path validation
    except PermissionError:
        return error_response(
            status_code=403,
            error_code=ErrorCode.PERMISSION_DENIED,
            summary=f"Permission denied writing to {req.path}",
            suggested_next="ask_user",
            detail={"path": req.path},
        )
    except Exception as e:
        logger.error(f"Unexpected error in fs_write: {e}", exc_info=True)
        return error_response(
            status_code=500,
            error_code=ErrorCode.INTERNAL_ERROR,
            summary=f"Unexpected error writing to {req.path}",
            suggested_next="retry",
            detail={"error": str(e)},
        )


@router.post("/v1/fs/replace", response_model=FsReplaceResponse, dependencies=[Depends(auth_dep)])
def fs_replace(req: FsReplaceRequest, request: Request):
    try:
        p = resolve_job_path(req.job_id, req.path)
        validate_path_security(req.job_id, str(p))
        
        success, message = file_helpers.apply_multi_replace(str(p), req.replacements)
        
        return FsReplaceResponse(
            status="DONE" if success else "FAILED",
            summary=message,
            changed={"files_modified": [req.path] if success else []},
            error_code=None if success else "EXECUTION_ERROR",
            suggested_next="continue" if success else "retry",
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Unexpected error in fs_replace: {e}", exc_info=True)
        return error_response(
            status_code=500,
            error_code=ErrorCode.INTERNAL_ERROR,
            summary=f"Unexpected error replacing content in {req.path}",
            suggested_next="retry",
            detail={"error": str(e)},
        )

@router.post("/v1/fs/search", response_model=FsSearchResponse, dependencies=[Depends(auth_dep)])
def fs_search(req: FsSearchRequest, request: Request):
    try:
        load_job_meta(req.job_id)
    except HTTPException:
        raise
        
    p = resolve_job_path(req.job_id, req.path)
    validate_path_security(req.job_id, str(p))
    
    if not p.exists():
        return FsSearchResponse(status="FAILED", summary="Path not found", error_code="FILE_NOT_FOUND")
        
    import re
    flags = 0 if req.case_sensitive else re.IGNORECASE
    
    try:
        pattern = re.compile(req.query if req.is_regex else re.escape(req.query), flags)
    except re.error as e:
        return FsSearchResponse(status="FAILED", summary=f"Invalid regex: {e}", error_code="INVALID_REGEX")
        
    matches = []
    
    def search_file(file_path):
        try:
            with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                for i, line in enumerate(f):
                    if pattern.search(line):
                        matches.append({
                            "file": str(file_path.relative_to(p if p.is_dir() else p.parent)),
                            "line_number": i + 1,
                            "content": line.rstrip()
                        })
                        if len(matches) >= 500:
                            return True
        except Exception:
            pass
        return False
        
    if p.is_file():
        search_file(p)
    else:
        import fnmatch
        for root, dirs, files in os.walk(p):
            for file in files:
                if fnmatch.fnmatch(file, req.file_pattern):
                    if search_file(pathlib.Path(root) / file):
                        break
            if len(matches) >= 500:
                break
                
    return FsSearchResponse(
        status="DONE",
        summary=f"Found {len(matches)} matches",
        matches=matches
    )
