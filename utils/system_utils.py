import os
import sys
import time
import socket
import pathlib
import logging
import subprocess
from typing import Dict, Any, List, Optional

logger = logging.getLogger("backendos.system_utils")

def _is_safe_mode() -> bool:
    """Detect if running in Safe Mode"""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\SafeBoot\Option"
        )
        try:
            value, _ = winreg.QueryValueEx(key, "OptionValue")
            return value == 1  # Safe Mode
        finally:
            winreg.CloseKey(key)
    except Exception:  # noqa: BLE001 — broad catch intentional
        return False

def _check_ngrok_active() -> bool:
    """Check if ngrok is running"""
    try:
        import requests
        response = requests.get("http://127.0.0.1:4040/api/tunnels", timeout=2)
        return response.status_code == 200
    except Exception:  # noqa: BLE001 — broad catch intentional
        return False

def get_system_uptime() -> float:
    """Get system uptime since boot or process start"""
    # For now, relative to a global start time if possible, or just 0
    # In app.py it was time.time() - _service_start_time
    # We can use psutil if available or just return time.time() - os.getpid()'s start time
    try:
        import psutil
        p = psutil.Process(os.getpid())
        return time.time() - p.create_time()
    except Exception:  # noqa: BLE001 — broad catch intentional
        return 0.0

def get_public_url() -> Dict[str, Any]:
    """Get current public URL (ngrok tunnel)"""
    try:
        import requests
        response = requests.get("http://127.0.0.1:4040/api/tunnels", timeout=2)
        if response.status_code == 200:
            tunnels = response.json().get("tunnels", [])
            if tunnels:
                public_url = tunnels[0].get("public_url", "")
                config = tunnels[0].get("config", {})
                addr = config.get("addr", "")
                
                return {
                    "public_url": public_url,
                    "local_addr": addr,
                    "tunnel_state": "active",
                    "last_changed_at": None  # Would track this in production
                }
        
        return {
            "public_url": None,
            "tunnel_state": "inactive",
            "last_changed_at": None
        }
    except Exception as e:
        return {
            "public_url": None,
            "tunnel_state": "error",
            "error": str(e)
        }

