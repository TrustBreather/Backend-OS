import os
import sys
import time
import json
import pathlib
import logging
from datetime import datetime
from collections import deque
from typing import Dict, Any

# Ensure parent root is reachable for sibling imports
root_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if root_path not in sys.path:
    sys.path.append(root_path)

from jobs.artifacts import job_dir, artifacts_dir

logger = logging.getLogger("backendos.context")

# Configurable preview limits for JOB_CONTEXT.md
JOB_CONTEXT_PREVIEW_CHARS = int(os.getenv("JOB_CONTEXT_PREVIEW_CHARS", "2000"))

def _infer_job_status(prev_status: str, event: Dict[str, Any]) -> str:
    """Infer persisted job status from an event (best-effort)."""
    prev = (prev_status or "OK").upper()
    
    et = str(event.get("type", "")).lower()
    level = str(event.get("level", "")).lower()

    if et == "timeout":
        return "RETRYABLE_ERROR"
    
    if level == "error":
        return "FAILED"
    
    if et == "approval_required":
        return "NEED_APPROVAL"
    if et in {"approval_granted", "approval_used"}:
        return "OK"
    
    if et == "plan_completed":
        final_status = event.get("final_status", "").upper()
        if final_status:
            if final_status in {"DONE", "FAILED", "RETRYABLE_ERROR", "NEED_APPROVAL"}:
                return final_status
        if prev == "RETRYABLE_ERROR":
            return "RETRYABLE_ERROR"
        return "DONE"
    if et == "job_completed":
        return "DONE"
    
    if et == "device_exec_completed":
        event_status = event.get("status", "").upper()
        if event_status == "FAILED":
            return "FAILED"
        elif event_status == "RETRYABLE_ERROR":
            return "RETRYABLE_ERROR"
        return prev
    
    if et == "command_end":
        exit_code = event.get("exit_code", -1)
        if exit_code != 0:
            return "FAILED"
        return "OK"
    
    if prev == "FAILED":
        return "FAILED"
    
    if prev == "RETRYABLE_ERROR" and et not in {"command_end", "approval_granted", "approval_used"}:
        return "RETRYABLE_ERROR"

    return prev if prev in {"OK", "DONE", "NEED_APPROVAL", "RETRYABLE_ERROR"} else "OK"

def update_job_context(job_id: str) -> None:
    """Update JOB_CONTEXT.md in workspace with current job state (mini context for GPT Action)."""
    try:
        from jobs.manager import load_job_meta, events_path
        meta = load_job_meta(job_id)
        workspace_path = pathlib.Path(meta.get("workspace_path", ""))
        if not workspace_path or not workspace_path.exists():
            return
        
        context_file = workspace_path / "JOB_CONTEXT.md"
        
        events_p = events_path(job_id)
        events = []
        if events_p.exists():
            max_events_to_read = int(os.getenv("JOB_CONTEXT_MAX_EVENTS", "5000"))
            event_deque = deque(maxlen=max_events_to_read)
            
            try:
                with events_p.open("r", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        line = line.strip()
                        if line:
                            try:
                                event_deque.append(json.loads(line))
                            except Exception:  # noqa: BLE001 — broad catch intentional
                                pass
                events = list(event_deque)
            except Exception:
                pass
        
        goal = meta.get("goal", "N/A")
        status = meta.get("status", "OK")
        created_at = meta.get("created_at", 0)
        updated_at = meta.get("updated_at", 0)
        
        commands_run = []
        files_created = []
        files_read = []
        files_listed = []
        terminal_sessions = []
        terminal_operations = []
        ui_snapshots = []
        screenshots = []
        approvals = []
        devices_found = []
        device_verbs_executed = []
        plans_executed = []
        api_requests = []
        api_responses = []
        errors = []
        
        command_starts = {}
        command_ends = []
        
        for event in events:
            event_type = event.get("type", "")
            
            if event_type in ("api_request", "api_request_full"):
                method = event.get("method", "")
                path = event.get("path", "")
                if path and path != "/health":
                    req_data = {
                        "method": method,
                        "path": path,
                        "ts": event.get("ts", ""),
                        "request_body": event.get("request_body") if event_type == "api_request_full" else None
                    }
                    api_requests.append(req_data)
            
            elif event_type in ("api_response", "api_response_full"):
                method = event.get("method", "")
                path = event.get("path", "")
                status_code = event.get("status_code", 0)
                if path and path != "/health":
                    resp_data = {
                        "method": method,
                        "path": path,
                        "status_code": status_code,
                        "process_time_ms": event.get("process_time_ms", 0),
                        "ts": event.get("ts", ""),
                        "response_body": event.get("response_body") if event_type == "api_response_full" else None
                    }
                    api_responses.append(resp_data)
            
            elif event_type == "command_start":
                cmd = event.get("cmd", event.get("command", ""))
                shell = event.get("shell", "")
                ts = event.get("ts", "")
                if cmd:
                    command_starts[ts] = {
                        "cmd": cmd,
                        "shell": shell,
                        "cwd": event.get("cwd", ""),
                        "ts": ts
                    }
            
            elif event_type == "command_end":
                exit_code = event.get("exit_code", 0)
                artifact_id = event.get("artifact_id")
                stdout_preview = event.get("stdout_preview", "")
                stderr_preview = event.get("stderr_preview", "")
                ts = event.get("ts", "")
                
                cmd_info = None
                for start_ts, start_data in command_starts.items():
                    def _ts_to_epoch(ts_str: str) -> float:
                        if not ts_str:
                            return 0.0
                        try:
                            dt = datetime.strptime(ts_str, "%Y-%m-%dT%H:%M:%S")
                            return dt.timestamp()
                        except Exception:
                            try:
                                ts_iso = ts_str.replace("Z", "+00:00")
                                return datetime.fromisoformat(ts_iso).timestamp()
                            except Exception:
                                return 0.0
                    
                    if start_ts == ts or abs(_ts_to_epoch(start_ts) - _ts_to_epoch(ts)) < 60:
                        cmd_info = start_data
                        break
                
                command_ends.append({
                    "cmd": cmd_info["cmd"] if cmd_info else "unknown",
                    "shell": cmd_info["shell"] if cmd_info else "unknown",
                    "cwd": cmd_info.get("cwd", "") if cmd_info else "",
                    "exit_code": exit_code,
                    "artifact_id": artifact_id,
                    "stdout_preview": stdout_preview,
                    "stderr_preview": stderr_preview,
                    "ts": ts
                })
                
                if exit_code != 0:
                    errors.append({"type": "command_failed", "exit_code": exit_code, "ts": ts})
            
            elif event_type == "fs_write":
                path = event.get("path", "")
                if path:
                    files_created.append({"path": path, "bytes": event.get("bytes", 0), "ts": event.get("ts", "")})
            
            elif event_type == "fs_read":
                path = event.get("path", "")
                if path:
                    files_read.append({"path": path, "bytes": event.get("bytes", 0), "truncated": event.get("truncated", False), "ts": event.get("ts", "")})
            
            elif event_type == "fs_list":
                path = event.get("path", "")
                if path:
                    entries_count = len(event.get("entries", []))
                    files_listed.append({"path": path, "entries_count": entries_count, "ts": event.get("ts", "")})
            
            elif event_type == "term_start":
                session_id = event.get("session_id", "")
                if session_id:
                    terminal_sessions.append({"session_id": session_id, "shell": event.get("shell", ""), "command": event.get("command", "")[:100], "ts": event.get("ts", "")})
            
            elif event_type in ("term_send", "term_read", "term_stop"):
                session_id = event.get("session_id", "")
                if session_id:
                    terminal_operations.append({"type": event_type, "session_id": session_id, "ts": event.get("ts", "")})
            
            elif event_type == "ui_snapshot":
                artifact_id = event.get("artifact_id", "")
                if artifact_id:
                    ui_snapshots.append({"artifact_id": artifact_id, "ts": event.get("ts", "")})
            
            elif event_type == "screenshot_capture":
                artifact_id = event.get("artifact_id", "")
                if artifact_id:
                    screenshots.append({"artifact_id": artifact_id, "ts": event.get("ts", "")})
            
            elif event_type in ("approval_required", "approval_granted", "approval_used"):
                command = event.get("command", "")
                approval_token = event.get("approval_token", "")
                approvals.append({"type": event_type, "command": command[:100] if command else "", "approval_token": approval_token, "ts": event.get("ts", "")})
            
            elif event_type == "device_found":
                device_id = event.get("device_id", "")
                if device_id:
                    devices_found.append({"device_id": device_id, "connector_id": event.get("connector_id", ""), "ts": event.get("ts", "")})
            
            elif event_type == "device_exec_completed":
                device_id = event.get("device_id", "")
                verb_id = event.get("verb_id", "")
                if device_id and verb_id:
                    device_verbs_executed.append({"device_id": device_id, "verb_id": verb_id, "status": event.get("status", ""), "ts": event.get("ts", "")})
            
            elif event_type == "plan_completed":
                total_steps = event.get("total_steps", 0)
                successful_steps = event.get("successful_steps", 0)
                plans_executed.append({"total_steps": total_steps, "successful_steps": successful_steps, "ts": event.get("ts", "")})
            
            elif event.get("level") == "error":
                errors.append({"type": event_type, "error": str(event.get("error", ""))[:200], "ts": event.get("ts", "")})
        
        context_lines = [
            "# Job Context",
            "",
            f"**Job ID:** `{job_id}`",
            f"**Goal:** {goal}",
            f"**Status:** {status}",
            f"**Created:** {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(created_at)) if created_at else 'N/A'}",
            f"**Last Updated:** {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(updated_at)) if updated_at else 'N/A'}",
            "",
            "---",
            "",
            "## Summary",
            "",
            f"- **API Requests:** {len(api_requests)}",
            f"- **API Responses:** {len(api_responses)}",
            f"- **Commands Executed:** {len(command_ends)}",
            f"- **Files Created/Modified:** {len(files_created)}",
            f"- **Files Read:** {len(files_read)}",
            f"- **Files Listed:** {len(files_listed)}",
            f"- **Terminal Sessions:** {len(terminal_sessions)}",
            f"- **Terminal Operations:** {len(terminal_operations)}",
            f"- **UI Snapshots:** {len(ui_snapshots)}",
            f"- **Screenshots:** {len(screenshots)}",
            f"- **Approvals:** {len(approvals)}",
            f"- **Devices Found:** {len(devices_found)}",
            f"- **Device Verbs Executed:** {len(device_verbs_executed)}",
            f"- **Plans Executed:** {len(plans_executed)}",
            f"- **Errors:** {len(errors)}",
            "",
            "---",
            "",
        ]
        
        if api_requests:
            context_lines.extend([
                "## API Requests (GPT Action → BackendOS) - Full Log",
                "",
            ])
            for req in api_requests[-15:]:
                context_lines.append(f"### {req['method']} {req['path']} - {req['ts']}")
                if req.get('request_body'):
                    context_lines.append("**Request Body:**")
                    context_lines.append("```json")
                    context_lines.append(json.dumps(req['request_body'], indent=2, ensure_ascii=False))
                    context_lines.append("```")
                context_lines.append("")
        
        if api_responses:
            context_lines.extend([
                "## API Responses (BackendOS → GPT Action) - Full Log",
                "",
            ])
            for resp in api_responses[-15:]:
                status_emoji = "✅" if resp['status_code'] < 400 else "❌"
                context_lines.append(f"### {status_emoji} {resp['method']} {resp['path']} → {resp['status_code']} ({resp['process_time_ms']}ms) - {resp['ts']}")
                if resp.get('response_body'):
                    context_lines.append("**Response Body:**")
                    context_lines.append("```json")
                    resp_body = resp['response_body']
                    if isinstance(resp_body, dict):
                        display_body = {}
                        for k, v in resp_body.items():
                            if isinstance(v, str) and len(v) > 1000:
                                display_body[k] = v[:1000] + f"... [truncated, {len(v)} chars total]"
                            else:
                                display_body[k] = v
                        context_lines.append(json.dumps(display_body, indent=2, ensure_ascii=False))
                    else:
                        context_lines.append(json.dumps(resp_body, indent=2, ensure_ascii=False))
                    context_lines.append("```")
                context_lines.append("")
                context_lines.append("---")
                context_lines.append("")
        
        artifacts_path = artifacts_dir(job_id)
        
        if command_ends:
            context_lines.extend([
                "## Commands Executed (Full Log)",
                "",
            ])
            for cmd in command_ends[-10:]:
                context_lines.append(f"### Command: `{cmd['cmd']}` ({cmd['shell']}) - {cmd['ts']}")
                context_lines.append(f"- **CWD:** `{cmd['cwd']}`")
                context_lines.append(f"- **Exit Code:** {cmd['exit_code']}")
                
                if cmd.get('artifact_id') and artifacts_path.exists():
                    artifact_file = artifacts_path / f"{cmd['artifact_id']}.txt"
                    if artifact_file.exists():
                        try:
                            full_output = artifact_file.read_text(encoding="utf-8", errors="replace")
                            if "---STDERR---" in full_output:
                                parts = full_output.split("---STDERR---", 1)
                                stdout_full = parts[0].rstrip() if len(parts) > 0 else ""
                                stderr_full = parts[1].lstrip() if len(parts) > 1 else ""
                            else:
                                stdout_full = full_output
                                stderr_full = ""
                            
                            context_lines.append("")
                            context_lines.append("**STDOUT:**")
                            context_lines.append("```")
                            stdout_display = stdout_full[-2000:] if len(stdout_full) > 2000 else stdout_full
                            if len(stdout_full) > 2000:
                                stdout_display = f"... [truncated, showing last 2000 chars of {len(stdout_full)} total]\n{stdout_display}"
                            context_lines.append(stdout_display)
                            context_lines.append("```")
                            
                            if stderr_full:
                                context_lines.append("")
                                context_lines.append("**STDERR:**")
                                context_lines.append("```")
                                stderr_display = stderr_full[-2000:] if len(stderr_full) > 2000 else stderr_full
                                if len(stderr_full) > 2000:
                                    stderr_display = f"... [truncated, showing last 2000 chars of {len(stderr_full)} total]\n{stderr_display}"
                                context_lines.append(stderr_display)
                                context_lines.append("```")
                        except Exception as e:
                            context_lines.append(f"- **Artifact Error:** {str(e)}")
                            if cmd.get('stdout_preview'):
                                context_lines.append(f"- **STDOUT Preview:** {cmd['stdout_preview'][:JOB_CONTEXT_PREVIEW_CHARS]}")
                            if cmd.get('stderr_preview'):
                                context_lines.append(f"- **STDERR Preview:** {cmd['stderr_preview'][:JOB_CONTEXT_PREVIEW_CHARS]}")
                    else:
                        if cmd.get('stdout_preview'):
                            context_lines.append(f"- **STDOUT Preview:** {cmd['stdout_preview'][:JOB_CONTEXT_PREVIEW_CHARS]}")
                        if cmd.get('stderr_preview'):
                            context_lines.append(f"- **STDERR Preview:** {cmd['stderr_preview'][:JOB_CONTEXT_PREVIEW_CHARS]}")
                else:
                    if cmd.get('stdout_preview'):
                        context_lines.append(f"- **STDOUT Preview:** {cmd['stdout_preview'][:JOB_CONTEXT_PREVIEW_CHARS]}")
                    if cmd.get('stderr_preview'):
                        context_lines.append(f"- **STDERR Preview:** {cmd['stderr_preview'][:JOB_CONTEXT_PREVIEW_CHARS]}")
                
                context_lines.append("")
                context_lines.append("---")
                context_lines.append("")
        
        if files_created:
            context_lines.extend([
                "## Files Created/Modified",
                "",
            ])
            for f in files_created[-10:]:
                context_lines.append(f"- `{f['path']}` ({f['bytes']} bytes) - {f['ts']}")
            context_lines.append("")
        
        if files_read:
            context_lines.extend([
                "## Files Read",
                "",
            ])
            for f in files_read[-10:]:
                truncated_str = " (truncated)" if f.get('truncated') else ""
                context_lines.append(f"- `{f['path']}` ({f['bytes']} bytes{truncated_str}) - {f['ts']}")
            context_lines.append("")
        
        if files_listed:
            context_lines.extend([
                "## Directories Listed",
                "",
            ])
            for f in files_listed[-10:]:
                context_lines.append(f"- `{f['path']}` ({f['entries_count']} entries) - {f['ts']}")
            context_lines.append("")
        
        if terminal_sessions:
            context_lines.extend([
                "## Terminal Sessions Started",
                "",
            ])
            for term in terminal_sessions[-10:]:
                context_lines.append(f"- Session `{term['session_id']}` ({term['shell']}) - Command: `{term['command']}` - {term['ts']}")
            context_lines.append("")
        
        if terminal_operations:
            context_lines.extend([
                "## Terminal Operations",
                "",
            ])
            for op in terminal_operations[-15:]:
                context_lines.append(f"- `{op['type']}` on session `{op['session_id']}` - {op['ts']}")
            context_lines.append("")
        
        if ui_snapshots:
            context_lines.extend([
                "## UI Snapshots",
                "",
            ])
            for snap in ui_snapshots[-10:]:
                context_lines.append(f"- Artifact `{snap['artifact_id']}` - {snap['ts']}")
            context_lines.append("")
        
        if screenshots:
            context_lines.extend([
                "## Screenshots Captured",
                "",
            ])
            for shot in screenshots[-10:]:
                context_lines.append(f"- Artifact `{shot['artifact_id']}` - {shot['ts']}")
            context_lines.append("")
        
        if approvals:
            context_lines.extend([
                "## Approvals",
                "",
            ])
            for appr in approvals[-10:]:
                status_emoji = "⏳" if appr['type'] == "approval_required" else "✅" if appr['type'] == "approval_granted" else "✓"
                context_lines.append(f"- {status_emoji} **{appr['type']}**: `{appr['command']}` - Token: `{appr['approval_token']}` - {appr['ts']}")
            context_lines.append("")
        
        if devices_found:
            context_lines.extend([
                "## Devices Found",
                "",
            ])
            for d in devices_found:
                context_lines.append(f"- `{d['device_id']}` ({d['connector_id']}) - {d['ts']}")
            context_lines.append("")
        
        if device_verbs_executed:
            context_lines.extend([
                "## Device Verbs Executed",
                "",
            ])
            for v in device_verbs_executed[-10:]:
                context_lines.append(f"- `{v['verb_id']}` on `{v['device_id']}` - Status: {v['status']} - {v['ts']}")
            context_lines.append("")
        
        if plans_executed:
            context_lines.extend([
                "## Plans Executed",
                "",
            ])
            for p in plans_executed:
                context_lines.append(f"- {p['successful_steps']}/{p['total_steps']} steps successful - {p['ts']}")
            context_lines.append("")
        
        if errors:
            context_lines.extend([
                "## Errors",
                "",
            ])
            for e in errors[-5:]:
                context_lines.append(f"- **{e['type']}:** {e.get('error', 'N/A')} - {e.get('ts', '')}")
            context_lines.append("")
        
        context_lines.extend([
            "---",
            "",
            "## Notes",
            "",
            "- This file is automatically generated and updated by the BackendOS system.",
            "- For detailed events, see `~/.gpt-agent/jobs/{job_id}/events.ndjson`",
            "- For artifacts (logs, screenshots), see `~/.gpt-agent/jobs/{job_id}/artifacts/`",
            "",
            f"*Last updated: {time.strftime('%Y-%m-%d %H:%M:%S')}*",
        ])
        
        with context_file.open("w", encoding="utf-8") as f:
            f.write("\n".join(context_lines))
            
    except Exception as e:
        logger.debug(f"Failed to update job context for {job_id}: {e}")
