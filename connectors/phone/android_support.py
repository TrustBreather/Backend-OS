"""
Android Phone Connector Support
Provides capabilities for Android phones via ADB
"""

from typing import Dict, Any, Optional
import sys
import subprocess
import json
import logging

logger = logging.getLogger(__name__)


def get_info(device_id: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """
    Get Android device information via ADB.
    
    Returns plan with run_command steps to query device info.
    """
    # Extract serial from device_id (format: phone.android:SERIAL)
    serial = device_id.split(":")[-1] if ":" in device_id else device_id
    
    return {
        "plan": {
            "steps": [
                {
                    "id": "get_model",
                    "kind": "cmd_run",
                    "spec": {
                        "command": f'adb -s {serial} shell getprop ro.product.model',
                        "shell": "bash",
                        "timeout_sec": 10
                    }
                },
                {
                    "id": "get_android_version",
                    "kind": "cmd_run",
                    "spec": {
                        "command": f'adb -s {serial} shell getprop ro.build.version.release',
                        "shell": "bash",
                        "timeout_sec": 10
                    }
                },
                {
                    "id": "get_serial",
                    "kind": "cmd_run",
                    "spec": {
                        "command": f'adb -s {serial} shell getprop ro.serialno',
                        "shell": "bash",
                        "timeout_sec": 10
                    }
                }
            ]
        },
        "evidence_contract": {
            "schema": "pcp.evidence_contract.v1",
            "requirements": [],
            "checks": []
        }
    }


def list_apps(device_id: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """
    List installed applications on Android device.
    
    Returns plan with run_command to list apps.
    """
    serial = device_id.split(":")[-1] if ":" in device_id else device_id
    
    return {
        "plan": {
            "steps": [
                {
                    "id": "list_apps",
                    "kind": "cmd_run",
                    "spec": {
                        "command": f'adb -s {serial} shell pm list packages -3',
                        "shell": "bash",
                        "timeout_sec": 30
                    }
                }
            ]
        },
        "evidence_contract": {
            "schema": "pcp.evidence_contract.v1",
            "requirements": [],
            "checks": []
        }
    }


def get_status(device_id: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """
    Get phone status (battery, network, storage).
    
    Returns plan with run_command steps.
    """
    serial = device_id.split(":")[-1] if ":" in device_id else device_id
    
    return {
        "plan": {
            "steps": [
                {
                    "id": "get_battery",
                    "kind": "cmd_run",
                    "spec": {
                        "command": f'{sys.executable} -c "import re,subprocess,sys;out=subprocess.check_output([\'adb\',\'-s\',\'{serial}\',\'shell\',\'dumpsys\',\'battery\'],text=True,stderr=subprocess.STDOUT,timeout=10);m=re.search(r\'\\blevel:\\s*(\\d+)\',out);print(m.group(1) if m else \'\')"',
                        "shell": "bash",
                        "timeout_sec": 15
                    }
                },
                {
                    "id": "get_network",
                    "kind": "cmd_run",
                    "spec": {
                        "command": f'adb -s {serial} shell getprop gsm.network.type',
                        "shell": "bash",
                        "timeout_sec": 10
                    }
                },
                {
                    "id": "get_storage",
                    "kind": "cmd_run",
                    "spec": {
                        "command": f'adb -s {serial} shell df /data',
                        "shell": "bash",
                        "timeout_sec": 10
                    }
                }
            ]
        },
        "evidence_contract": {
            "schema": "pcp.evidence_contract.v1",
            "requirements": [],
            "checks": []
        }
    }
