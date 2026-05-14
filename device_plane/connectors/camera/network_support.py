"""
Camera Network Connector - skeleton (fail-closed)

Entrypoint required by manifest:
  entrypoint: connectors.camera.network_support

Provides stable contract responses even before full implementation.
"""
from __future__ import annotations
from typing import Any, Dict, List


def discover(config: dict | None = None) -> List[Dict[str, Any]]:
    # Don't auto-discover cameras without a real implementation.
    return []


def action(ctx: dict, req: dict) -> dict:
    verb_id = req.get("verb_id")
    params = req.get("parameters", {}) or {}
    # Typical future verbs might be camera.snapshot / camera.status / camera.stream_probe
    return {
        "status": "FAILED",
        "summary": f"camera.network is not implemented yet (verb_id={verb_id})",
        "error_code": "CONNECTOR_NOT_IMPLEMENTED",
        "suggested_next": "use_http_generic_or_kernel",
        "plan": [],
        "output": {"hint": "Use http.request against camera API/RTSP probe via kernel cmd_run until implemented."},
        "artifacts": [],
        "evidence": {"params": params},
        "requires_network": True,
    }
