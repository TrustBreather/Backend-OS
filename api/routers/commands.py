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
from api.error_contract import ErrorCode, error_response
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


def _contains_shell_operators(command: str) -> bool:
    """Detect command separators/redirection outside quoted literals."""

    single_quote = False
    double_quote = False
    escaped = False
    for char in command or "":
        if escaped:
            escaped = False
            continue
        if char == "\\" and not sys.platform == "win32":
            escaped = True
            continue
        if char == "'" and not double_quote:
            single_quote = not single_quote
            continue
        if char == '"' and not single_quote:
            double_quote = not double_quote
            continue
        if not single_quote and not double_quote and char in ";|&<>\r\n":
            return True

    # Shell subexpressions execute even when embedded in a double-quoted
    # string in PowerShell/POSIX shells.
    return "$((" in (command or "") or "$(" in (command or "")

@router.post("/v1/commands/run", response_model=RunCommandResponse, dependencies=[Depends(auth_dep)])
def run_command(req: RunCommandRequest, request: Request):
    """Run a shell command with gating, retry logic and artifact management."""
    # 1. Setup workspace and policy
    try:
        meta = load_job_meta(req.job_id)
        workspace_path = pathlib.Path(meta["workspace_path"])
        policy = meta.get("policy", {})

        # Hardening: Block "naked" interactive shells that would hang run_command
        forbidden_naked_shells = ["cmd", "cmd.exe", "powershell", "powershell.exe", "python", "python.exe", "node", "bash", "zsh"]
        cmd_stripped = req.command.strip().lower()
        if cmd_stripped in forbidden_naked_shells:
            raise HTTPException(
                status_code=400,
                detail=get_user_friendly_error("INVALID_INPUT", {
                    "error": f"Launching interactive shell '{req.command}' directly via run_command is blocked.",
                    "suggestions": ["Add a command argument", "Use /v1/term/start for interactive sessions"]
                })
            )

        if (
            not req.allow_shell
            and str(req.shell) in {"cmd", "powershell", "bash", "zsh"}
            and _contains_shell_operators(req.command)
        ):
            raise HTTPException(
                status_code=403,
                detail=get_user_friendly_error("POLICY_VIOLATION", {
                    "error": "Shell operators require allow_shell=true.",
                    "suggestions": ["Set allow_shell=true after explicit approval", "Use a single argv-safe command"],
                }),
            )

        if req.cwd:
            resolved_cwd = str(resolve_job_path(req.job_id, req.cwd))
        else:
            resolved_cwd = str(workspace_path)

        # Jail
        validate_path_security(req.job_id, resolved_cwd)

        # Network policy enforcement — use allow_network from request if provided, else fall back to job policy
        check_network_allowed(req.job_id, req.command, allow_override=getattr(req, 'allow_network', False))
        
        # Hardening
        if sys.platform == "win32":
            validate_windows_reserved(req.command)
            if req.cwd:
                validate_windows_reserved(req.cwd)
                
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

        # 2. Retry logic
        max_attempts = max(1, (req.max_retries or 0) + 1)
        attempt = 1
        
        while attempt <= max_attempts:
            if attempt > 1:
                delay_sec = (req.retry_backoff_ms * (2 ** (attempt - 2))) / 1000.0
                append_event(req.job_id, {
                    "level": "info",
                    "type": "retry_attempt",
                    "attempt": attempt,
                    "max_attempts": max_attempts,
                    "delay_sec": delay_sec
                })
                time.sleep(delay_sec)
            
            append_event(req.job_id, {
                "level": "info", "type": "command_start",
                "shell": req.shell, "cwd": resolved_cwd,
                "cmd": req.command, "attempt": attempt
            })

            command = req.command
            if req.shell == "cmd" and any(ord(c) > 127 for c in command):
                command = f"chcp 65001>nul & {command}"

            admin_temp_stdout_path = None
            admin_temp_stderr_path = None
            admin_batch_file_path = None
            
            is_server_admin = False
            if sys.platform == "win32":
                try:
                    import ctypes
                    is_server_admin = ctypes.windll.shell32.IsUserAnAdmin() != 0
                except Exception:  # noqa: BLE001 — broad catch intentional
                    is_server_admin = False
            elif sys.platform.startswith("linux") or sys.platform == "darwin":
                is_server_admin = os.geteuid() == 0

            import shlex
            cmd_list = shlex.split(command, posix=(sys.platform != "win32"))
            if not cmd_list:
                cmd_list = [""]

            # Shell selection
            if req.shell == "cmd":
                if req.requires_admin and sys.platform == "win32" and not is_server_admin:
                    import tempfile
                    t_stdout = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                    t_stderr = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                    t_batch = tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.bat', encoding='utf-8')
                    t_stdout.close(); t_stderr.close()
                    admin_temp_stdout_path = t_stdout.name
                    admin_temp_stderr_path = t_stderr.name
                    batch_content = f'@echo off\nchcp 65001 >nul\ncd /d "{resolved_cwd}"\n{command} > "{t_stdout.name}" 2> "{t_stderr.name}"\nexit /b %ERRORLEVEL%'
                    t_batch.write(batch_content); t_batch.close()
                    admin_batch_file_path = t_batch.name
                    style = "Normal" if req.show_console else "Hidden"
                    ps_elevate_cmd = f'$proc = Start-Process -FilePath "{t_batch.name}" -Verb RunAs -Wait -PassThru -WindowStyle {style}; if ($proc) {{ exit $proc.ExitCode }} else {{ exit 1 }}'
                    cmdline = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
                else:
                    # Wrap in cmd.exe so shell builtins work
                    cmdline = ["cmd.exe", "/c", command] if sys.platform == "win32" else ["sh", "-c", command]
            elif req.shell == "powershell":
                if req.requires_admin and sys.platform == "win32" and not is_server_admin:
                    import tempfile
                    t_stdout = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                    t_stderr = tempfile.NamedTemporaryFile(mode='w+', delete=False, suffix='.txt', encoding='utf-8')
                    t_batch = tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.bat', encoding='utf-8')
                    t_stdout.close(); t_stderr.close()
                    admin_temp_stdout_path = t_stdout.name
                    admin_temp_stderr_path = t_stderr.name
                    ps_prefix = "$OutputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::UTF8; [Console]::InputEncoding=[Text.UTF8Encoding]::UTF8; "
                    ps_escaped = (ps_prefix + command).replace('"', '""')
                    batch_content = f'@echo off\npowershell.exe -NoProfile -Command "{ps_escaped}" > "{t_stdout.name}" 2> "{t_stderr.name}"\nexit /b %ERRORLEVEL%'
                    t_batch.write(batch_content); t_batch.close()
                    admin_batch_file_path = t_batch.name
                    style = "Normal" if req.show_console else "Hidden"
                    ps_elevate_cmd = f'$proc = Start-Process -FilePath "{t_batch.name}" -Verb RunAs -Wait -PassThru -WindowStyle {style}; if ($proc) {{ exit $proc.ExitCode }} else {{ exit 1 }}'
                    cmdline = ["powershell.exe", "-NoProfile", "-Command", ps_elevate_cmd]
                elif req.requires_admin and (sys.platform.startswith("linux") or sys.platform == "darwin"):
                    if is_server_admin:
                        cmdline = ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command]
                    else:
                        cmdline = ["sudo", "pwsh", "-NoProfile", "-NonInteractive", "-Command", command]
                else:
                    if sys.platform == "win32":
                        cmdline = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]
                    else:
                        cmdline = ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command]
            elif req.shell == "zsh":
                cmdline = ["zsh", "-c", command]
            elif req.shell == "bash":
                if req.requires_admin and (sys.platform.startswith("linux") or sys.platform == "darwin"):
                    if is_server_admin:
                        cmdline = ["bash", "-c", command]
                    else:
                        cmdline = ["sudo", "bash", "-c", command]
                else:
                    cmdline = ["bash", "-c", command]
            elif req.shell == "python":
                cmdline = [sys.executable, "-c", command]
            else:
                cmdline = cmd_list

            # 3. Handle show_console (Non-Elevated)
            if req.show_console and not req.requires_admin:
                creationflags = 0
                if sys.platform == "win32":
                    creationflags = subprocess.CREATE_NEW_CONSOLE
                
                proc = subprocess.Popen(
                    cmdline,
                    cwd=resolved_cwd,
                    creationflags=creationflags
                )
                
                append_event(req.job_id, {
                    "level": "info", "type": "command_started_console", 
                    "pid": proc.pid, "shell": req.shell, "command": command
                })
                
                return RunCommandResponse(
                    status="OK",
                    summary=f"Started in new console (PID: {proc.pid})",
                    pid=proc.pid,
                    suggested_next="continue"
                )

            # Execution
            try:
                interactive_keywords = ["winfr", "diskpart", "ssh", "ftp", "python", "node", "npm", "pip install", "read-host", "password", "pause", "choice"]
                detected_interactive = any(kw in command.lower() for kw in interactive_keywords)

                proc = subprocess.Popen(
                    cmdline,
                    cwd=resolved_cwd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    encoding='utf-8',
                    errors='replace'
                )
                try:
                    stdout, stderr = proc.communicate(timeout=req.timeout_sec)
                except subprocess.TimeoutExpired:
                    if sys.platform == "win32":
                        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
                    else:
                        proc.kill()
                    stdout, stderr = proc.communicate()
                    raise subprocess.TimeoutExpired(proc.args, req.timeout_sec, output=stdout, stderr=stderr)
                
                stdout = stdout or ""
                stderr = stderr or ""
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

                # Enhanced interactive detection from output
                output_combined = (stdout + " " + stderr).lower()
                if not detected_interactive:
                    detected_interactive = any(kw in output_combined for kw in ["y/n", "press any key", "enter password"])

                # Artifacts
                stdout_raw = stdout[: req.capture.stdout_max_chars]
                if len(stdout) > req.capture.stdout_max_chars:
                    stdout_raw += f"\n\n... [Output truncated from {len(stdout)} to {req.capture.stdout_max_chars} chars. Read artifact to see full log] ..."
                    
                stderr_raw = stderr[: req.capture.stderr_max_chars]
                if len(stderr) > req.capture.stderr_max_chars:
                    stderr_raw += f"\n\n... [Output truncated from {len(stderr)} to {req.capture.stderr_max_chars} chars] ..."
                log_content = f"{stdout}\n---STDERR---\n{stderr}" if stderr else stdout
                log_ref = save_artifact(req.job_id, "log", log_content.encode("utf-8", errors="ignore"), "txt", "text/plain")

                append_event(req.job_id, {
                    "level": "info", "type": "command_end", "exit_code": exit_code, "artifact_id": log_ref.id,
                    "stdout_preview": stdout[:JOB_CONTEXT_PREVIEW_CHARS], "stderr_preview": stderr[:JOB_CONTEXT_PREVIEW_CHARS]
                })

                error_code = map_error_code(exit_code, stderr)
                
                if exit_code == 0:
                    status = "DONE"
                    suggested_next = "continue"
                else:
                    status = "FAILED"
                    if error_code == "TIMEOUT" and attempt < max_attempts:
                        attempt += 1
                        continue
                        
                    # Auto-Correction logic
                    if exit_code != 0:
                        lower_err = stderr.lower()
                        if "not recognized as an internal or external command" in lower_err or "command not found" in lower_err:
                            stderr_raw += f"\n\n[Hint: Command not found. Are you using the correct shell ({req.shell})? Or check spelling.]"
                            
                    suggested_next = "use_terminal" if detected_interactive else "change_command"

                return RunCommandResponse(
                    status=status, exit_code=exit_code, stdout_raw=stdout_raw, stderr_raw=stderr_raw,
                    summary=f"Finished with exit {exit_code}", error_code=error_code, artifacts=[log_ref],
                    suggested_next=suggested_next, detected_interactive=detected_interactive,
                    attempt=attempt, max_attempts=max_attempts
                )

            except subprocess.TimeoutExpired as e:
                append_event(req.job_id, {"level": "warn", "type": "timeout", "command": req.command})
                if attempt < max_attempts:
                    attempt += 1
                    continue
                return RunCommandResponse(status="RETRYABLE_ERROR", summary="Timeout expired", error_code="TIMEOUT", suggested_next="retry")
            except Exception as e:
                append_event(req.job_id, {"level": "error", "type": "command_error", "error": str(e)})
                return RunCommandResponse(status="FAILED", summary=str(e), error_code="EXECUTION_ERROR", suggested_next="retry")

    except Exception as e:
        if isinstance(e, HTTPException):
            raise
        logger.error("Unhandled error in run_command: %s", e, exc_info=True)
        return RunCommandResponse(
            status="FAILED",
            summary=str(e),
            error_code="INTERNAL_ERROR",
            suggested_next="retry"
        )
