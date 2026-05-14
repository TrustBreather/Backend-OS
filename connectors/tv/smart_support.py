"""
Smart TV Connector Support
Provides capabilities for Smart TVs via network
"""

from typing import Dict, Any, Optional
import logging

logger = logging.getLogger(__name__)


def get_info(device_id: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """
    Get Smart TV information.
    
    Returns plan with network requests to query TV info.
    """
    # Extract IP from device_id (format: tv.smart:IP or tv.smart:001)
    device_identifier = device_id.split(":")[-1] if ":" in device_id else device_id
    
    return {
        "plan": {
            "steps": [
                {
                    "id": "get_tv_info",
                    "kind": "cmd_run",
                    "spec": {
                        "command": f'curl -s http://{device_identifier}:8008/ssdp/device-desc.xml || echo "TV info query"',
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


def get_status(device_id: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """
    Get TV status (power, volume, current app).
    
    Returns plan with network requests.
    """
    device_identifier = device_id.split(":")[-1] if ":" in device_id else device_id
    
    return {
        "plan": {
            "steps": [
                {
                    "id": "get_tv_status",
                    "kind": "cmd_run",
                    "spec": {
                        "command": f'curl -s http://{device_identifier}:8008/apps || echo "TV status query"',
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


def change_channel(device_id: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """
    Change TV channel.
    
    Returns plan with network request.
    """
    device_identifier = device_id.split(":")[-1] if ":" in device_id else device_id
    channel = params.get("channel", 1)
    
    return {
        "plan": {
            "steps": [
                {
                    "id": "change_channel",
                    "kind": "cmd_run",
                    "spec": {
                        "command": f'curl -X POST http://{device_identifier}:8008/channel -d "channel={channel}" || echo "Channel change"',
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
