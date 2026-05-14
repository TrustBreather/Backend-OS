"""
Serial Generic Connector Support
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
    """
    Custom discovery: enumerate all serial ports via pyserial.
    Returns DeviceInfo-like dicts with metadata.port, vid/pid, description, hwid, etc.
    Fail-closed: returns [] if dependency missing.
    """
    cfg = config or {}
    prefix = cfg.get("device_prefix", "serial:")
    try:
        from serial.tools import list_ports
        devices: List[Dict[str, Any]] = []
        for p in list_ports.comports():
            port = getattr(p, "device", None) or getattr(p, "name", None)
            if not port:
                continue
            vid = getattr(p, "vid", None)
            pid = getattr(p, "pid", None)
            serial_number = getattr(p, "serial_number", None)
            manufacturer = getattr(p, "manufacturer", None)
            product = getattr(p, "product", None)
            description = getattr(p, "description", None)
            hwid = getattr(p, "hwid", None)

            device_id = f"{prefix}{port}"
            devices.append({
                "device_id": device_id,
                "device_type": "serial",
                "connection_type": "local",
                "name": description or product or f"Serial Port {port}",
                "manufacturer": manufacturer,
                "model": product,
                "serial": serial_number,
                "metadata": {
                    "port": port,
                    "vid": vid,
                    "pid": pid,
                    "description": description,
                    "hwid": hwid,
                }
            })
        return devices
    except Exception:
        return []

def action(ctx: Dict[str, Any], req: Dict[str, Any]) -> Dict[str, Any]:
    """
    PCP v1 entrypoint. Build plan only.
    Expects req = {verb_id: str, parameters: dict, job_id: str, device_ctx: dict?}
    """
    verb_id = req.get("verb_id") or req.get("capability_id") or ""
    params = req.get("parameters") or req.get("params") or req.get("arguments") or {}
    workspace = (ctx or {}).get("workspace_path") or (req.get("device_ctx") or {}).get("workspace_path") or "."

    if verb_id == "serial.self_check":
        script = r"""
import sys
try:
    import serial  # noqa
    print("OK: pyserial available")
    sys.exit(0)
except Exception as e:
    print("MISSING: pyserial not available:", repr(e))
    sys.exit(2)
"""
        return {
            "plan": [{
                "id": "serial_self_check",
                "kind": "cmd_run",
                "spec": {"shell": "python", "command": script, "timeout_sec": 10, "cwd": workspace}
            }],
            "output": {"ok": True, "note": "See stdout for dependency check result."},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "serial.scan":
        script = r"""
import json, sys
try:
    from serial.tools import list_ports
except Exception as e:
    print(json.dumps({"ok": False, "error": "DEPENDENCY_MISSING", "detail": repr(e)}))
    sys.exit(2)

out = []
for p in list_ports.comports():
    out.append({
        "port": getattr(p, "device", None) or getattr(p, "name", None),
        "vid": getattr(p, "vid", None),
        "pid": getattr(p, "pid", None),
        "serial_number": getattr(p, "serial_number", None),
        "manufacturer": getattr(p, "manufacturer", None),
        "product": getattr(p, "product", None),
        "description": getattr(p, "description", None),
        "hwid": getattr(p, "hwid", None),
    })
print(json.dumps({"ok": True, "ports": out}))
"""
        return {
            "plan": [{
                "id": "serial_scan",
                "kind": "cmd_run",
                "spec": {"shell": "python", "command": script, "timeout_sec": 15, "cwd": workspace}
            }],
            "output": {"note": "stdout is JSON: {ok, ports[]}"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "serial.monitor":
        _require(params, ["port"])
        port = _p(params, "port")
        baud = int(_p(params, "baud", 115200))
        seconds = int(_p(params, "seconds", 10))
        outfile = str(_p(params, "outfile", "serial_log.txt"))
        script = rf"""
import os, sys, time
from pathlib import Path
try:
    import serial
except Exception as e:
    print("DEPENDENCY_MISSING:", repr(e))
    sys.exit(2)

workspace = r"{workspace}"
# enforce relative outfile (no traversal)
out = Path(workspace) / Path(r"{outfile}").name
out.parent.mkdir(parents=True, exist_ok=True)

ser = serial.Serial(r"{port}", {baud}, timeout=0.2)
end = time.time() + {seconds}
lines = 0
with open(out, "w", encoding="utf-8", errors="replace") as f:
    while time.time() < end:
        b = ser.readline()
        if b:
            try:
                s = b.decode("utf-8", errors="replace")
            except Exception:
                s = str(b)
            f.write(s)
            lines += 1
ser.close()
print(str(out))
print("LINES", lines)
"""
        return {
            "plan": [{
                "id": "serial_monitor",
                "kind": "cmd_run",
                "spec": {"shell": "python", "command": script, "timeout_sec": max(20, seconds + 10), "cwd": workspace}
            }],
            "output": {"outfile": outfile, "note": "stdout first line is artifact path"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "serial.write":
        _require(params, ["port", "data"])
        port = _p(params, "port")
        baud = int(_p(params, "baud", 115200))
        data = str(_p(params, "data"))
        read_ms = int(_p(params, "read_ms", 0))
        script = rf"""
import sys, time
try:
    import serial
except Exception as e:
    print("DEPENDENCY_MISSING:", repr(e))
    sys.exit(2)

ser = serial.Serial(r"{port}", {baud}, timeout=0.5)
payload = {data!r}.encode("utf-8")
ser.write(payload)
ser.flush()
print("WROTE_BYTES", len(payload))
if {read_ms} > 0:
    time.sleep({read_ms}/1000.0)
    rb = ser.read(4096)
    try:
        print("READ_BACK", rb.decode("utf-8", errors="replace"))
    except Exception:
        print("READ_BACK_RAW", rb)
ser.close()
"""
        return {
            "plan": [{
                "id": "serial_write",
                "kind": "cmd_run",
                "spec": {"shell": "python", "command": script, "timeout_sec": 20, "cwd": workspace}
            }],
            "output": {"note": "See stdout for WROTE_BYTES and optional READ_BACK"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "serial.toggle_dtr_rts":
        _require(params, ["port"])
        port = _p(params, "port")
        dtr = bool(_p(params, "dtr", False))
        rts = bool(_p(params, "rts", False))
        pulse_ms = int(_p(params, "pulse_ms", 200))
        script = rf"""
import sys, time
try:
    import serial
except Exception as e:
    print("DEPENDENCY_MISSING:", repr(e))
    sys.exit(2)

ser = serial.Serial(r"{port}", 115200, timeout=0.2)
ser.dtr = {str(dtr)}
ser.rts = {str(rts)}
time.sleep({pulse_ms}/1000.0)
ser.dtr = False
ser.rts = False
ser.close()
print("OK")
"""
        return {
            "plan": [{
                "id": "serial_toggle_dtr_rts",
                "kind": "cmd_run",
                "spec": {"shell": "python", "command": script, "timeout_sec": 10, "cwd": workspace}
            }],
            "output": {"ok": True},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    raise ValueError(f"unsupported_verb: {verb_id}")
