from fastapi import APIRouter, HTTPException, Depends, Request
from typing import Optional, List, Dict, Any
import os
import sys
import time
import subprocess
import pathlib
import uuid
import logging
import json

from api.deps import auth_dep
from api.models import RunCommandRequest, RunCommandResponse, ArtifactRef, ChangedInfo
from jobs.manager import load_job_meta, append_event
from jobs.artifacts import artifacts_dir, save_artifact
from jobs.approvals import (
    _job_lock, _approval_locks, _approvals_file, _read_json, _write_json_atomic, 
    _command_digest, _upsert_pending_approval
)
from utils.path_utils import resolve_job_path, validate_path_security
from utils.security_utils import check_network_allowed, detect_risky
from utils.error_utils import get_user_friendly_error, map_exception_to_error_code, map_error_code
from utils.validation import validate_windows_reserved
from utils.ticket_utils import create_public_ticket

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Command Execution"])

# Re-define constants from old app.py if needed
JOB_CONTEXT_PREVIEW_CHARS = 2000

@router.post("/v1/commands/run", response_model=RunCommandResponse, dependencies=[Depends(auth_dep)])
def run_command(req: RunCommandRequest, request: Request):
    """Execute a shell command with gating, retries, and artifact capture."""
    try:
        # Load meta to check policy
        meta = load_job_meta(req.job_id)
        policy = meta.get("policy", {})
        workspace_path = pathlib.Path(meta.get("workspace_path", "."))

        # Hardening: Block Windows reserved names in command or cwd
        if sys.platform == "win32":
            validate_windows_reserved(req.command)
            if req.cwd:
                validate_windows_reserved(req.cwd)
        
        # Stability: Block "naked" interactive shells that would hang run_command
        forbidden_naked_shells = ["cmd", "cmd.exe", "powershell", "powershell.exe", "python", "python.exe", "node", "bash", "zsh"]
        cmd_stripped = req.command.strip().lower()
        if cmd_stripped in forbidden_naked_shells:
            raise HTTPException(
                status_code=400,
                detail=get_user_friendly_error("INVALID_INPUT", {
                    "error": f"Launching interactive shell '{req.command}' directly via run_command is blocked as it causes DoS (hangs).",
                    "suggestions": ["Add a command argument (e.g. 'cmd /c whoami')", "Use /v1/term/start for interactive sessions"]
                })
            )

        # Workspace isolation
        if req.cwd:
            cwd_path = pathlib.Path(req.cwd)
            if cwd_path.is_absolute():
                if not policy.get("allow_external_cwd", False):
                    resolved_cwd = str(workspace_path)
                else:
                    resolved_cwd = str(cwd_path)
            else:
                resolved_cwd = str(workspace_path / cwd_path)
        else:
            resolved_cwd = str(workspace_path)

        # Jail
        validate_path_security(req.job_id, resolved_cwd)

        # Network policy enforcement
        check_network_allowed(req.job_id, req.command)
    except HTTPException:
        raise
    except Exception as e:
        error_code = map_exception_to_error_code(e)
        return RunCommandResponse(
            status="FAILED",
            summary=f"Command setup failed: {str(e)}",
            error_code=error_code,
            suggested_next="retry"
        )
    
    try:
        # Approval gate
        if detect_risky(req.command, policy.get("require_approval_patterns", [])):
            digest = _command_digest(req.command)
            expected_token = f"appr_{req.job_id[:8]}_{digest[:12]}"

            approved = False
            if req.approval_token:
                approvals = _read_json(_approvals_file(req.job_id), {})
                if isinstance(approvals, dict) and approvals.get(digest) == req.approval_token:
                    approved = True
                    append_event(req.job_id, {
                        "level": "info",
                        "type": "approval_used",
                        "command": req.command,
                        "approval_token": req.approval_token,
                        "digest": digest
                    })

            if not approved:
                _upsert_pending_approval(req.job_id, expected_token, digest, req.command)
                append_event(req.job_id, {
                    "level": "warn",
                    "type": "approval_required",
                    "command": req.command,
                    "approval_token": expected_token,
                    "digest": digest
                })
                return RunCommandResponse(
                    status="NEED_APPROVAL",
                    summary=f"Command requires approval. Use /v1/approve with token: {expected_token}",
                    suggested_next="approve_required"
                )

        # Retry logic
        max_attempts = max(1, (req.max_retries or 0) + 1)
        attempt = 1
        
        while attempt <= max_attempts:
            if attempt > 1:
                delay_sec = (req.retry_backoff_ms * (2 ** (attempt - 2))) / 1000.0
                time.sleep(delay_sec)
            
            append_event(req.job_id, {
                "level": "info",
                "type": "command_start",
                "shell": req.shell,
                "cwd": resolved_cwd,
                "cmd": req.command,
                "attempt": attempt
            })

            command = req.command
            if req.shell == "cmd" and any(ord(c) > 127 for c in command):
                command = f"chcp 65001>nul & {command}"

            admin_temp_stdout_path = None
            admin_temp_stderr_path = None
            admin_batch_file_path = None
            
            # Check if server is already running with admin privileges
            is_server_admin = False
            if sys.platform == "win32":
                try:
                    import ctypes
                    is_server_admin = ctypes.windll.shell32.IsUserAnAdmin() != 0
                except: pass
            
            if req.shell == "cmd":
                if req.requires_admin and sys.platform == "win32" and not is_server_admin:
                    import tempfile
                    t_stdout = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                    t_stderr = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                    t_batch = tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.bat', encoding='utf-8')
                    t_stdout.close(); t_stderr.close()
                    admin_temp_stdout_path = t_stdout.name
                    admin_temp_stderr_path = t_stderr.name
                    batch_content = f'@echo off\nchcp 65001 >nul\n{command} > "{t_stdout.name}" 2> "{t_stderr.name}"\nexit /b %ERRORLEVEL%'
                    t_batch.write(batch_content); t_batch.close()
                    admin_batch_file_path = t_batch.name
                    ps_elevate_cmd = f'$proc = Start-Process -FilePath "{t_batch.name}" -Verb RunAs -Wait -PassThru -WindowStyle Hidden; if ($proc) {{ exit $proc.ExitCode }} else {{ exit 1 }}'
                    cmdline = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
                else:
                    cmdline = ["cmd.exe", "/c", command]
            elif req.shell == "powershell":
                ps_prefix = "$OutputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::UTF8; [Console]::InputEncoding=[Text.UTF8Encoding]::UTF8; "
                full_command = ps_prefix + command
                if req.requires_admin and sys.platform == "win32" and not is_server_admin:
                    import tempfile
                    t_stdout = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                    t_stderr = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                    t_batch = tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.bat', encoding='utf-8')
                    t_stdout.close(); t_stderr.close()
                    admin_temp_stdout_path = t_stdout.name
                    admin_temp_stderr_path = t_stderr.name
                    ps_escaped = full_command.replace('"', '""')
                    batch_content = f'@echo off\npowershell.exe -NoProfile -Command "{ps_escaped}" > "{t_stdout.name}" 2> "{t_stderr.name}"\nexit /b %ERRORLEVEL%'
                    t_batch.write(batch_content); t_batch.close()
                    admin_batch_file_path = t_batch.name
                    ps_elevate_cmd = f'$proc = Start-Process -FilePath "{t_batch.name}" -Verb RunAs -Wait -PassThru -WindowStyle Hidden; if ($proc) {{ exit $proc.ExitCode }} else {{ exit 1 }}'
                    cmdline = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
                else:
                    cmdline = ["powershell.exe", "-NoProfile", "-Command", full_command]
            else:
                cmdline = ["bash", "-c", command] if req.shell == "bash" else ["sh", "-c", command]

            # Interactive detection
            interactive_keywords = ["winfr", "diskpart", "ssh", "ftp", "python", "node", "npm", "pip install", "read-host", "password", "pause", "choice"]
            detected_interactive = any(kw in command.lower() for kw in interactive_keywords)

            try:
                # Execution
                run_kwargs = {
                    "args": cmdline,
                    "cwd": resolved_cwd,
                    "capture_output": True,
                    "text": True,
                    "encoding": 'utf-8',
                    "errors": 'replace',
                    "timeout": req.timeout_sec,
                }
                proc = subprocess.run(**run_kwargs)
                
                stdout = proc.stdout or ""
                stderr = proc.stderr or ""
                exit_code = int(proc.returncode)
                
                # Admin output reading
                if admin_temp_stdout_path and os.path.exists(admin_temp_stdout_path):
                    with open(admin_temp_stdout_path, 'r', encoding='utf-8', errors='replace') as f:
                        stdout = f.read()
                    try: os.unlink(admin_temp_stdout_path)
                    except: pass
                if admin_temp_stderr_path and os.path.exists(admin_temp_stderr_path):
                    with open(admin_temp_stderr_path, 'r', encoding='utf-8', errors='replace') as f:
                        stderr = f.read()
                    try: os.unlink(admin_temp_stderr_path)
                    except: pass
                if admin_batch_file_path and os.path.exists(admin_batch_file_path):
                    try: os.unlink(admin_batch_file_path)
                    except: pass

                # Enhanced interactive detection
                output_combined = (stdout + " " + stderr).lower()
                if not detected_interactive:
                    detected_interactive = any(kw in output_combined for kw in ["y/n", "press any key", "enter password"])

                # Artifacts
                stdout_raw = stdout[: req.capture.stdout_max_chars]
                stderr_raw = stderr[: req.capture.stderr_max_chars]
                log_content = f"{stdout}\n---STDERR---\n{stderr}" if stderr else stdout
                log_ref = save_artifact(req.job_id, "log", log_content.encode("utf-8", errors="ignore"), "txt", "text/plain")

                append_event(req.job_id, {
                    "level": "info", "type": "command_end", "exit_code": exit_code, "artifact_id": log_ref.id,
                    "stdout_preview": stdout[:JOB_CONTEXT_PREVIEW_CHARS], "stderr_preview": stderr[:JOB_CONTEXT_PREVIEW_CHARS]
                })

                # Public tickets for truncated logs
                log_urls = None
                if (len(stdout) > req.capture.stdout_max_chars) or (len(stderr) > req.capture.stderr_max_chars):
                    try:
                        log_path = artifacts_dir(req.job_id) / f"{log_ref.id}.txt"
                        if log_path.exists():
                            ticket = create_public_ticket(log_path, f"run_{req.job_id[:8]}.log", "text/plain")
                            base_url = str(request.base_url).rstrip("/")
                            log_urls = [f"{base_url}/v1/public/files/{ticket}"]
                    except Exception as e:
                        logger.warning(f"Failed to create public ticket: {e}")

                error_code = map_error_code(exit_code, stderr)
                
                if exit_code == 0:
                    status = "DONE"
                    suggested_next = "continue"
                else:
                    status = "FAILED"
                    if error_code == "TIMEOUT" and attempt < max_attempts:
                        attempt += 1
                        continue
                    suggested_next = "use_terminal" if detected_interactive else "change_command"

                return RunCommandResponse(
                    status=status, exit_code=exit_code, stdout_raw=stdout_raw, stderr_raw=stderr_raw,
                    summary=f"Finished with exit {exit_code}", error_code=error_code, artifacts=[log_ref],
                    suggested_next=suggested_next, detected_interactive=detected_interactive
                )

            except subprocess.TimeoutExpired as e:
                # Handle timeout with partial output
                st = (e.stdout or b"").decode("utf-8", errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
                se = (e.stderr or b"").decode("utf-8", errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
                append_event(req.job_id, {"level": "warn", "type": "timeout", "command": req.command})
                if attempt < max_attempts:
                    attempt += 1
                    continue
                return RunCommandResponse(status="RETRYABLE_ERROR", summary="Timeout expired", error_code="TIMEOUT", suggested_next="retry")
            except Exception as e:
                append_event(req.job_id, {"level": "error", "type": "command_error", "error": str(e)})
                return RunCommandResponse(status="FAILED", summary=str(e), error_code="EXECUTION_ERROR", suggested_next="retry")

    except Exception as e:
        return RunCommandResponse(status="FAILED", summary=str(e), error_code="UNKNOWN")
