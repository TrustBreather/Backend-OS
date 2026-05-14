"""
Router Network Connector - skeleton (fail-closed)

Entrypoint required by manifest:
  entrypoint: connectors.router.network_support
"""
from __future__ import annotations
from typing import Any, Dict, List


def discover(config: dict | None = None) -> List[Dict[str, Any]]:
    # Real router discovery (ARP scan / DHCP leases / mDNS) should be implemented later.
    return []


def action(ctx: dict, req: dict) -> dict:
    verb_id = req.get("verb_id")
    params = req.get("parameters", {}) or {}
    return {
        "status": "FAILED",
        "summary": f"router.network is not implemented yet (verb_id={verb_id})",
        "error_code": "CONNECTOR_NOT_IMPLEMENTED",
        "suggested_next": "use_http_generic_or_ssh_generic",
        "plan": [],
        "output": {"hint": "Use ssh.exec or http.request to talk to router until native router.network is implemented."},
        "artifacts": [],
        "evidence": {"params": params},
        "requires_network": True,
    }
