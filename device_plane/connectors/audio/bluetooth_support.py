"""
Audio Bluetooth Connector - skeleton (fail-closed)

This module exists to satisfy manifest entrypoint:
  entrypoint: connectors.audio.bluetooth_support

Until implemented, it returns CONNECTOR_NOT_IMPLEMENTED in a contract-stable way.
"""
from __future__ import annotations
from typing import Any, Dict, List


def discover(config: dict | None = None) -> List[Dict[str, Any]]:
    # Conservative: don't invent devices. Let scan verbs do real discovery later.
    return []


def action(ctx: dict, req: dict) -> dict:
    verb_id = req.get("verb_id")
    # Keep response contract stable for GPT Actions
    return {
        "status": "FAILED",
        "summary": f"audio.bluetooth is not implemented yet (verb_id={verb_id})",
        "error_code": "CONNECTOR_NOT_IMPLEMENTED",
        "suggested_next": "use_kernel_or_other_connector",
        "plan": [],
        "output": {},
        "artifacts": [],
        "evidence": {},
        "requires_network": False,
    }
