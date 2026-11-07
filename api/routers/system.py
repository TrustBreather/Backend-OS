from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import JSONResponse
import json
import threading
import urllib.request
from typing import List, Dict, Any
import logging
import os
import time
import socket
import shutil
import sys

from api.deps import auth_dep
from api.models import (
    Status, SystemHealthResponse, SystemDiagnoseResponse, ArtifactRef,
    SystemRecoverRequest, SystemRecoverResponse
)
from core.config import BASE_DIR
from utils.system_utils import _is_safe_mode, _check_ngrok_active, get_system_uptime
from utils.error_utils import get_user_friendly_error
from jobs.manager import load_job_meta, append_event

logger = logging.getLogger(__name__)
router = APIRouter(tags=["System"])

@router.get("/v1/system/health", response_model=SystemHealthResponse, dependencies=[Depends(auth_dep)])
def get_system_health():
    """Get system health status"""
    try:
        # Check if service is running (port is listening)
        port = int(os.getenv("PORT", "3210"))
        service_running = False
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(1)
            result = sock.connect_ex(('127.0.0.1', port))
            service_running = result == 0
            sock.close()
        except Exception:  # noqa: BLE001 — broad catch intentional
            pass
        
        safe_mode = _is_safe_mode()
        
        # Check network
        network_available = True
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(2)
            sock.connect(("8.8.8.8", 53))
            sock.close()
        except Exception:  # noqa: BLE001 — broad catch intentional
            network_available = False
        
        ngrok_active = _check_ngrok_active()
        uptime_sec = get_system_uptime()
        
        summary = f"Service: {'Running' if service_running else 'Stopped'}, Safe Mode: {safe_mode}, Network: {'OK' if network_available else 'Offline'}, ngrok: {'Active' if ngrok_active else 'Inactive'}"
        
        return SystemHealthResponse(
            status="OK",
            service_running=service_running,
            safe_mode=safe_mode,
            network_available=network_available,
            ngrok_active=ngrok_active,
            port=port,
            uptime_sec=uptime_sec,
            summary=summary
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/v1/system/diagnose", response_model=SystemDiagnoseResponse, dependencies=[Depends(auth_dep)])
def system_diagnose(job_id: str):
    """Run system diagnostics"""
    try:
        load_job_meta(job_id)
        
        checks = {}
        issues = []
        recommendations = []
        
        # Check 1: Service status
        port = int(os.getenv("PORT", "3210"))
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(1)
            result = sock.connect_ex(('127.0.0.1', port))
            checks["service_listening"] = result == 0
            sock.close()
            if result != 0:
                issues.append(f"Service not listening on port {port}")
                recommendations.append("Check if service is running and firewall rules")
        except Exception as e:
            checks["service_listening"] = False
            issues.append(f"Failed to check service: {e}")
        
        # Check 2: Network connectivity
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(2)
            sock.connect(("8.8.8.8", 53))
            checks["network_connectivity"] = True
            sock.close()
        except Exception:  # noqa: BLE001 — broad catch intentional
            checks["network_connectivity"] = False
            issues.append("No network connectivity")
            recommendations.append("Check network connection and DNS settings")
        
        # Check 3: ngrok status
        ngrok_active = _check_ngrok_active()
        checks["ngrok_active"] = ngrok_active
        if not ngrok_active:
            issues.append("ngrok not active")
            recommendations.append("Start ngrok tunnel if external access is needed")
        
        # Check 4: Safe Mode
        safe_mode = _is_safe_mode()
        checks["safe_mode"] = safe_mode
        if safe_mode:
            recommendations.append("Running in Safe Mode - performance and drivers may be limited")
        
        # Check 5: Disk space
        try:
            total, used, free = shutil.disk_usage(BASE_DIR)
            checks["disk_space_mb"] = free // (1024 * 1024)
            if free < 100 * 1024 * 1024:
                issues.append("Low disk space")
                recommendations.append("Free up disk space on the drive containing BASE_DIR")
        except Exception as e:
            checks["disk_space_mb"] = None
            issues.append(f"Failed to check disk space: {e}")
            
        summary = f"Diagnosis complete. Found {len(issues)} issues."
        
        append_event(job_id, {
            "level": "info",
            "type": "system_diagnose",
            "issues_found": len(issues)
        })

        return SystemDiagnoseResponse(
            status="OK",
            checks=checks,
            issues=issues,
            recommendations=recommendations,
            artifacts=[],
            summary=summary
        )
    except HTTPException: raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/v1/system/recover", response_model=SystemRecoverResponse, dependencies=[Depends(auth_dep)])
def system_recover(req: SystemRecoverRequest):
    """Trigger system recovery"""
    try:
        load_job_meta(req.job_id)
        
        action_taken = ""
        recommendations = []
        
        if req.recovery_type == "restart_service":
            action_taken = "Service restart requested (manual action required)"
            recommendations.append("Run: net stop GPTAgentService && net start GPTAgentService")
        
        elif req.recovery_type == "reconnect_ngrok":
            try:
                import subprocess
                # Kill existing ngrok
                if sys.platform == "win32":
                    subprocess.run(['taskkill', '/F', '/IM', 'ngrok.exe'], capture_output=True)
                else:
                    subprocess.run(['pkill', 'ngrok'], capture_output=True)
                time.sleep(1)
                
                # Start new ngrok (non-blocking)
                port = int(os.getenv("PORT", "3210"))
                subprocess.Popen(['ngrok', 'http', str(port)], shell=(sys.platform == "win32"))
                action_taken = "ngrok process restarted"
            except Exception as e:
                action_taken = f"Failed to restart ngrok: {e}"
        
        elif req.recovery_type == "clear_logs":
            # Clear logs in BASE_DIR/.gpt-agent/logs
            log_dir = BASE_DIR / ".gpt-agent" / "logs"
            if log_dir.exists():
                archive_dir = BASE_DIR / ".gpt-agent" / "logs_archive" / str(int(time.time()))
                archive_dir.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(log_dir), str(archive_dir))
                log_dir.mkdir(parents=True)
                action_taken = f"Internal log directory archived to {archive_dir.name}"
            else:
                action_taken = "No log directory found"
                
        elif req.recovery_type == "reset_workspace":
            action_taken = "Workspace reset requested (manual action required for safety)"
            recommendations.append(f"Manually clear contents of workspace path if needed.")
            
        summary = f"Recovery action '{req.recovery_type}' processed: {action_taken}"
        
        append_event(req.job_id, {
            "level": "info",
            "type": "system_recover",
            "recovery_type": req.recovery_type,
            "action_taken": action_taken
        })

        return SystemRecoverResponse(
            status="OK",
            action_taken=action_taken,
            recommendations=recommendations,
            summary=summary
        )
    except HTTPException: raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/v1/test/large_payload", include_in_schema=False)
def test_large_payload(size_kb: int = 150):
    """Debug endpoint to verify SmartPayloadMiddleware."""
    data = "A" * (size_kb * 1024)
    return {
        "status": "OK",
        "job_id": "test_job",
        "summary": "This is a very large response dummy data.",
        "data": data
    }


@router.post("/v1/lifecycle/shutdown", dependencies=[Depends(auth_dep)])
@router.post("/v1/system/shutdown", dependencies=[Depends(auth_dep)])
async def system_shutdown(request: Request):
    """Gracefully terminate BackendOS process and notify Electron host if active."""
    try:
        body = await request.json();
    except Exception:
        body = {};
    reason = str(body.get("reason", "control_api") if isinstance(body, dict) else "control_api").strip()[:120];
    logger.info("Lifecycle shutdown requested: reason=%s (pid=%s)", reason, os.getpid());

    def _terminate():
        try:
            if not reason.startswith("electron_"):
                electron_port = int(os.getenv("BACKENDOS_ELECTRON_HOST_PORT", "3220"))
                electron_token = os.getenv("BACKENDOS_ELECTRON_HOST_TOKEN", "")
                req = urllib.request.Request(
                    f"http://127.0.0.1:{electron_port}/v1/lifecycle/shutdown",
                    data=json.dumps({"reason": f"backend_{reason}"}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {electron_token}",
                    },
                    method="POST",
                )
                urllib.request.urlopen(req, timeout=0.6)
        except Exception:
            pass
        time.sleep(0.15)
        os._exit(0)

    threading.Thread(target=_terminate, daemon=True).start();
    return JSONResponse(
        status_code=202,
        content={"status": "shutting_down", "pid": os.getpid(), "reason": reason},
    );
