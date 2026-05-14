"""
HTTP Generic Connector - thin connector entrypoint
Builds cmd_run plan steps that perform HTTP requests using Python stdlib (urllib),
so it works cross-platform without extra deps.
"""
from __future__ import annotations

import json
import pathlib
from typing import Any, Dict, List, Optional


def _ok(summary: str, plan=None, output=None, evidence=None, requires_network: bool = True) -> Dict[str, Any]:
    return {
        "status": "OK",
        "summary": summary,
        "error_code": None,
        "suggested_next": "continue",
        "plan": plan or [],
        "output": output or {},
        "artifacts": [],
        "evidence": evidence or {},
        "requires_network": requires_network,
    }


def _fail(error_code: str, summary: str, suggested_next: str = "ask_user", plan=None, output=None, evidence=None) -> Dict[str, Any]:
    return {
        "status": "FAILED",
        "summary": summary,
        "error_code": error_code,
        "suggested_next": suggested_next,
        "plan": plan or [],
        "output": output or {},
        "artifacts": [],
        "evidence": evidence or {},
        "requires_network": True,
    }


def discover(config: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """
    Discover HTTP endpoints from inventory file.
    
    Config:
        inventory_file: Path to inventory file (default: workspace/inventory/http_endpoints.json)
    """
    cfg = config or {}
    inventory_file = cfg.get("inventory_file", "workspace/inventory/http_endpoints.json")
    
    # Resolve inventory file path
    inventory_path = pathlib.Path(inventory_file)
    if not inventory_path.is_absolute():
        # Relative to workspace root - but avoid double "workspace/" prefix
        if str(inventory_file).startswith("workspace/"):
            # Already has workspace/ prefix, use as-is
            inventory_path = pathlib.Path(inventory_file)
        else:
            # No workspace/ prefix, add it
            inventory_path = pathlib.Path("workspace") / inventory_path
    
    devices = []
    
    if not inventory_path.exists():
        # Return empty list if inventory doesn't exist (not an error)
        return devices
    
    try:
        with open(inventory_path, "r", encoding="utf-8") as f:
            inventory_data = json.load(f)
        
        # Support both array of devices and object with "devices" key
        if isinstance(inventory_data, list):
            endpoints = inventory_data
        elif isinstance(inventory_data, dict):
            endpoints = inventory_data.get("devices", inventory_data.get("endpoints", []))
        else:
            return devices
        
        # Convert inventory entries to device format
        for idx, endpoint in enumerate(endpoints):
            if isinstance(endpoint, dict):
                device_id = endpoint.get("device_id") or f"http.generic:{idx+1:03d}"
                url = endpoint.get("url") or endpoint.get("endpoint") or ""
                name = endpoint.get("name") or endpoint.get("display_name") or f"HTTP Endpoint {idx+1}"
                
                devices.append({
                    "device_id": device_id,
                    "device_type": "other",  # HTTP devices are "other" type
                    "connection_type": "network",
                    "name": name,
                    "manufacturer": endpoint.get("manufacturer"),
                    "model": endpoint.get("model"),
                    "serial": endpoint.get("serial"),
                    "metadata": {
                        "url": url,
                        "method": endpoint.get("method", "GET"),
                        **endpoint.get("metadata", {})
                    }
                })
    except Exception as e:
        # Log error but don't fail - return empty list
        import logging
        logger = logging.getLogger(__name__)
        logger.warning(f"Failed to load HTTP inventory from {inventory_path}: {e}")
    
    return devices


def action(ctx: dict, req: dict) -> dict:
    """
    Expected req:
      - verb_id
      - parameters (dict)
    """
    verb_id = req.get("verb_id")
    params = req.get("parameters", {}) or {}
    workspace = (ctx or {}).get("workspace_path", ".")

    if verb_id in ("http.self_check", "http.ping"):
        # self-check: stdlib only, always OK.
        plan = [{
            "id": "http_self_check",
            "kind": "cmd_run",
            "spec": {
                "shell": "python",
                "cwd": workspace,
                "timeout_sec": 10,
                "command": "import json; print(json.dumps({'ok': True, 'note': 'urllib available'}))",
            }
        }]
        return _ok("HTTP stdlib available", plan=plan, output={"note": "stdout is JSON"})

    if verb_id in ("http.request", "http.fetch"):
        url = params.get("url")
        if not url:
            return _fail("INVALID_INPUT", "Missing required parameter: url", "ask_user")

        method = (params.get("method") or "GET").upper()
        headers = params.get("headers") or {}
        body = params.get("body")  # str or None
        timeout = int(params.get("timeout_seconds") or params.get("timeout_sec") or 20)
        max_bytes = int(params.get("max_bytes") or 200000)  # cap response body

        # Build a python script so we can return structured JSON (status_code, headers, body_preview, etc)
        script = f"""
import json, sys
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

url = {json.dumps(url)}
method = {json.dumps(method)}
headers = {json.dumps(headers)}
body = {json.dumps(body)}  # may be null
timeout = {timeout}
max_bytes = {max_bytes}

data = None
if body is not None:
    if isinstance(body, str):
        data = body.encode('utf-8')
    else:
        data = json.dumps(body).encode('utf-8')

req = Request(url=url, data=data, method=method, headers=headers)
try:
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read(max_bytes)
        try:
            text = raw.decode('utf-8', errors='replace')
        except Exception:
            text = str(raw)
        out = {{
            "ok": True,
            "status_code": getattr(resp, "status", None),
            "reason": getattr(resp, "reason", None),
            "headers": dict(resp.headers.items()) if getattr(resp, "headers", None) else {{}},
            "body_preview": text,
            "truncated": len(raw) >= max_bytes,
        }}
        print(json.dumps(out))
except HTTPError as e:
    out = {{"ok": False, "error": "HTTP_ERROR", "status_code": e.code, "detail": str(e)}}
    print(json.dumps(out))
    sys.exit(2)
except URLError as e:
    out = {{"ok": False, "error": "NETWORK_ERROR", "detail": str(e)}}
    print(json.dumps(out))
    sys.exit(2)
except Exception as e:
    out = {{"ok": False, "error": "RUNTIME_ERROR", "detail": repr(e)}}
    print(json.dumps(out))
    sys.exit(2)
"""

        plan = [{
            "id": "http_request",
            "kind": "cmd_run",
            "spec": {"shell": "python", "cwd": workspace, "timeout_sec": timeout + 10, "command": script}
        }]
        return _ok("HTTP request planned", plan=plan, output={"note": "stdout JSON {ok,status_code,headers,body_preview}"},
                   requires_network=True)

    return _fail("UNSUPPORTED_VERB", f"Unsupported verb_id: {verb_id}", "ask_user")
