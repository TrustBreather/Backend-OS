"""
BLE Generic Connector Support
Thin connector pattern: returns plan steps for kernel to execute
"""
from __future__ import annotations
from typing import Any, Dict, List, Optional

def _p(params: Dict[str, Any], k: str, default: Any = None) -> Any:
    return params.get(k, default)

def _require(params: Dict[str, Any], keys: List[str]) -> None:
    missing = [k for k in keys if not params.get(k)]
    if missing:
        raise ValueError(f"missing_required_params: {', '.join(missing)}")

def discover(config: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    # Logical device representing BLE radio. Actual devices come from ble.scan.
    cfg = config or {}
    prefix = cfg.get("device_prefix", "ble:")
    return [{
        "device_id": f"{prefix}radio",
        "device_type": "ble",
        "connection_type": "local",
        "name": "BLE Radio (Generic)",
        "manufacturer": None,
        "model": None,
        "serial": None,
        "metadata": {"kind": "ble_radio"}
    }]

def action(ctx: Dict[str, Any], req: Dict[str, Any]) -> Dict[str, Any]:
    verb_id = req.get("verb_id") or ""
    params = req.get("parameters") or req.get("params") or req.get("arguments") or {}
    workspace = (ctx or {}).get("workspace_path") or (req.get("device_ctx") or {}).get("workspace_path") or "."

    if verb_id == "ble.self_check":
        script = r"""
import sys
try:
    import bleak  # noqa
    print("OK: bleak available")
    sys.exit(0)
except Exception as e:
    print("MISSING: bleak not available:", repr(e))
    sys.exit(2)
"""
        return {
            "plan": [{"id": "ble_self_check", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": 10, "cwd": workspace}}],
            "output": {"note": "See stdout."},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "ble.scan":
        seconds = int(_p(params, "seconds", 5))
        script = rf"""
import asyncio, json, sys
try:
    from bleak import BleakScanner
except Exception as e:
    print(json.dumps({{"ok": False, "error": "DEPENDENCY_MISSING", "detail": repr(e)}}))
    sys.exit(2)

async def main():
    devs = await BleakScanner.discover(timeout={seconds})
    out = []
    for d in devs:
        out.append({{
            "address": getattr(d, "address", None),
            "name": getattr(d, "name", None),
            "rssi": getattr(d, "rssi", None),
            "metadata": getattr(d, "metadata", None),
        }})
    print(json.dumps({{"ok": True, "devices": out}}))

asyncio.run(main())
"""
        return {
            "plan": [{"id": "ble_scan", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": max(20, seconds + 10), "cwd": workspace}}],
            "output": {"note": "stdout JSON {ok, devices[]}"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "ble.read_gatt":
        _require(params, ["address", "characteristic_uuid"])
        address = params["address"]
        cuuid = params["characteristic_uuid"]
        script = rf"""
import asyncio, base64, json, sys
try:
    from bleak import BleakClient
except Exception as e:
    print(json.dumps({{"ok": False, "error": "DEPENDENCY_MISSING", "detail": repr(e)}}))
    sys.exit(2)

async def main():
    async with BleakClient(r"{address}") as client:
        data = await client.read_gatt_char(r"{cuuid}")
        b64 = base64.b64encode(bytes(data)).decode("ascii")
        print(json.dumps({{"ok": True, "value_base64": b64}}))

asyncio.run(main())
"""
        return {
            "plan": [{"id": "ble_read_gatt", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": 25, "cwd": workspace}}],
            "output": {"note": "stdout JSON {ok, value_base64}"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "ble.write_gatt":
        _require(params, ["address", "characteristic_uuid", "value_base64"])
        address = params["address"]
        cuuid = params["characteristic_uuid"]
        value_b64 = params["value_base64"]
        script = rf"""
import asyncio, base64, json, sys
try:
    from bleak import BleakClient
except Exception as e:
    print(json.dumps({{"ok": False, "error": "DEPENDENCY_MISSING", "detail": repr(e)}}))
    sys.exit(2)

payload = base64.b64decode(r"{value_b64}")

async def main():
    async with BleakClient(r"{address}") as client:
        await client.write_gatt_char(r"{cuuid}", payload, response=True)
        print(json.dumps({{"ok": True}}))

asyncio.run(main())
"""
        return {
            "plan": [{"id": "ble_write_gatt", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": 25, "cwd": workspace}}],
            "output": {"note": "stdout JSON {ok}"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    raise ValueError(f"unsupported_verb: {verb_id}")
