"""
Vehicle OBD Connector - skeleton (fail-closed)

Entrypoint required by manifest:
  entrypoint: connectors.vehicle.obd_support

OBD usually needs hardware + python-obd or serial ELM327.
Until implemented, fail closed with stable contract.
"""
from __future__ import annotations
from typing import Any, Dict, List


def discover(config: dict | None = None) -> List[Dict[str, Any]]:
    return []


def action(ctx: dict, req: dict) -> dict:
    verb_id = req.get("verb_id")
    return {
        "status": "FAILED",
        "summary": f"vehicle.obd is not implemented yet (verb_id={verb_id})",
        "error_code": "CONNECTOR_NOT_IMPLEMENTED",
        "suggested_next": "use_serial_generic",
        "plan": [],
        "output": {"hint": "If you have an ELM327 serial device, use serial.generic to talk raw AT commands."},
        "artifacts": [],
        "evidence": {},
        "requires_network": False,
    }
