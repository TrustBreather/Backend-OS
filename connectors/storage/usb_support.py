"""
Storage USB Connector - skeleton (fail-closed)

Entrypoint required by manifest:
  entrypoint: connectors.storage.usb_support

Use storage.generic for now; this module prevents runtime import errors.
"""
from __future__ import annotations
from typing import Any, Dict, List


def discover(config: dict | None = None) -> List[Dict[str, Any]]:
    # USB mass-storage specific discovery could live here later.
    return []


def action(ctx: dict, req: dict) -> dict:
    verb_id = req.get("verb_id")
    return {
        "status": "FAILED",
        "summary": f"storage.usb is not implemented yet (verb_id={verb_id})",
        "error_code": "CONNECTOR_NOT_IMPLEMENTED",
        "suggested_next": "use_storage_generic",
        "plan": [],
        "output": {"hint": "Use storage.generic.list_volumes / copy_from_volume until storage.usb is implemented."},
        "artifacts": [],
        "evidence": {},
        "requires_network": False,
    }
