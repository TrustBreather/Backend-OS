"""
Dev Mock Connector - gated test-only entrypoint

Used by manifests:
  - printer.usb.mock.yaml
  - speaker.bluetooth.mock.yaml
Entrypoint:
  connectors.dev.mock.mock_support

Gate: only enabled when PCP_ENABLE_TEST_CONNECTORS=1
Fail-closed otherwise (to avoid leaking mock devices into production runtime).
"""
from __future__ import annotations

import os
from typing import Any, Dict, List


def _enabled() -> bool:
    return os.environ.get("PCP_ENABLE_TEST_CONNECTORS", "").strip() == "1"


def discover(config: dict | None = None) -> List[Dict[str, Any]]:
    if not _enabled():
        return []
    cfg = config or {}
    device_id = cfg.get("device_id", "dev.mock:local")
    name = cfg.get("name", "Mock Device (Dev)")
    device_type = cfg.get("device_type", "mock")
    return [{
        "device_id": device_id,
        "device_type": device_type,
        "connection_type": "local",
        "name": name,
        "manufacturer": "dev",
        "model": "mock",
        "serial": "MOCK-0001",
        "metadata": {"mock": True}
    }]


def action(ctx: dict, req: dict) -> dict:
    verb_id = req.get("verb_id")
    params = req.get("parameters", {}) or {}
    workspace = (ctx or {}).get("workspace_path", ".")

    if not _enabled():
        return {
            "status": "FAILED",
            "summary": "Mock connectors are disabled. Set PCP_ENABLE_TEST_CONNECTORS=1 to enable.",
            "error_code": "CONNECTOR_DISABLED",
            "suggested_next": "ask_user",
            "plan": [],
            "output": {},
            "artifacts": [],
            "evidence": {"env": {"PCP_ENABLE_TEST_CONNECTORS": os.environ.get("PCP_ENABLE_TEST_CONNECTORS")}},
            "requires_network": False,
        }

    # Provide a couple of harmless mock verbs that manifests can bind to.
    if verb_id in ("mock.ping", "printer.mock_status", "speaker.mock_status"):
        plan = [{
            "id": "mock_ping",
            "kind": "cmd_run",
            "spec": {"shell": "python", "cwd": workspace, "timeout_sec": 5, "command": "print('OK')"},
        }]
        return {
            "status": "OK",
            "summary": f"Mock verb executed: {verb_id}",
            "error_code": None,
            "suggested_next": "continue",
            "plan": plan,
            "output": {"ok": True, "verb_id": verb_id, "params": params},
            "artifacts": [],
            "evidence": {},
            "requires_network": False,
        }

    # Default: still fail-closed to avoid pretending support.
    return {
        "status": "FAILED",
        "summary": f"Unsupported mock verb: {verb_id}",
        "error_code": "UNSUPPORTED_VERB",
        "suggested_next": "ask_user",
        "plan": [],
        "output": {"supported": ["mock.ping", "printer.mock_status", "speaker.mock_status"]},
        "artifacts": [],
        "evidence": {"params": params},
        "requires_network": False,
    }
