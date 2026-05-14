"""
USB Generic Connector Support
Thin connector pattern: returns plan steps for kernel to execute
"""
from __future__ import annotations
from typing import Any, Dict, List, Optional

def _p(params: Dict[str, Any], k: str, default: Any = None) -> Any:
    return params.get(k, default)

def discover(config: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    # For USB, returning a single logical device is fine; details come from usb.scan.
    cfg = config or {}
    prefix = cfg.get("device_prefix", "usb:")
    return [{
        "device_id": f"{prefix}bus",
        "device_type": "usb",
        "connection_type": "usb",  # Changed from "local" to "usb" for proper filtering
        "name": "USB Bus (Generic)",
        "manufacturer": None,
        "model": None,
        "serial": None,
        "metadata": {"kind": "usb_bus"}
    }]

def action(ctx: Dict[str, Any], req: Dict[str, Any]) -> Dict[str, Any]:
    verb_id = req.get("verb_id") or ""
    params = req.get("parameters") or req.get("params") or req.get("arguments") or {}
    workspace = (ctx or {}).get("workspace_path") or (req.get("device_ctx") or {}).get("workspace_path") or "."

    if verb_id == "usb.self_check":
        script = r"""
import sys, platform, shutil, json
osname = platform.system().lower()
checks = {"os": osname, "ok": True, "tools": {}}
if osname == "windows":
    checks["tools"]["powershell"] = True
elif osname == "linux":
    checks["tools"]["lsusb"] = bool(shutil.which("lsusb"))
elif osname == "darwin":
    checks["tools"]["system_profiler"] = bool(shutil.which("system_profiler"))
print(json.dumps(checks))
"""
        return {
            "plan": [{"id": "usb_self_check", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": 10, "cwd": workspace}}],
            "output": {"note": "stdout JSON {os, ok, tools}"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "usb.scan":
        script = r"""
import json, platform, subprocess, sys, re

osname = platform.system().lower()
def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=20)

out = {"ok": True, "os": osname, "devices": []}

try:
    if osname == "windows":
        # Get-PnpDevice returns instance id + status; properties for hardware ids contain VID/PID.
        ps = r'''
$devs = Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -like "USB*" } |
Select-Object InstanceId, FriendlyName, Status, Class
$props = @()
foreach ($d in $devs) {
  $hw = (Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName "DEVPKEY_Device_HardwareIds" -ErrorAction SilentlyContinue).Data
  $props += [PSCustomObject]@{
    InstanceId = $d.InstanceId
    FriendlyName = $d.FriendlyName
    Status = $d.Status
    Class = $d.Class
    HardwareIds = $hw
  }
}
$props | ConvertTo-Json -Depth 4
'''
        p = run(["powershell", "-NoProfile", "-Command", ps])
        if p.returncode != 0:
            raise RuntimeError(p.stderr or p.stdout)
        data = json.loads(p.stdout) if p.stdout.strip() else []
        if isinstance(data, dict):
            data = [data]
        for d in data:
            hwids = d.get("HardwareIds") or []
            if isinstance(hwids, str):
                hwids = [hwids]
            vid = pid = None
            for h in hwids:
                m = re.search(r"VID_([0-9A-Fa-f]{4}).*PID_([0-9A-Fa-f]{4})", h)
                if m:
                    vid, pid = m.group(1).lower(), m.group(2).lower()
                    break
            out["devices"].append({
                "device_instance_id": d.get("InstanceId"),
                "friendly_name": d.get("FriendlyName"),
                "status": d.get("Status"),
                "class": d.get("Class"),
                "vid": vid, "pid": pid
            })

    elif osname == "linux":
        p = run(["bash", "-lc", "lsusb"])
        if p.returncode != 0:
            raise RuntimeError(p.stderr or p.stdout)
        # parse: Bus 001 Device 002: ID 8087:8000 Intel Corp.
        for line in p.stdout.splitlines():
            m = re.search(r"ID\s+([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\s+(.*)$", line)
            if m:
                out["devices"].append({"vid": m.group(1).lower(), "pid": m.group(2).lower(), "friendly_name": m.group(3).strip(), "status": "OK"})
    elif osname == "darwin":
        p = run(["system_profiler", "SPUSBDataType", "-detailLevel", "mini"])
        if p.returncode != 0:
            raise RuntimeError(p.stderr or p.stdout)
        # minimal parse: look for "Product ID:" and "Vendor ID:"
        current = {}
        for line in p.stdout.splitlines():
            s = line.strip()
            if s.endswith(":") and not s.startswith(("Product ID", "Vendor ID")):
                if current.get("vid") or current.get("pid") or current.get("friendly_name"):
                    out["devices"].append(current)
                current = {"friendly_name": s[:-1], "status": "OK"}
            if s.lower().startswith("product id:"):
                current["pid"] = s.split(":", 1)[1].strip().split()[0].replace("0x", "").lower()
            if s.lower().startswith("vendor id:"):
                current["vid"] = s.split(":", 1)[1].strip().split()[0].replace("0x", "").lower()
        if current.get("vid") or current.get("pid") or current.get("friendly_name"):
            out["devices"].append(current)
    print(json.dumps(out))
except Exception as e:
    print(json.dumps({"ok": False, "error": "USB_SCAN_FAILED", "detail": repr(e), "os": osname}))
    sys.exit(2)
"""
        return {
            "plan": [{"id": "usb_scan", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": 30, "cwd": workspace}}],
            "output": {"note": "stdout JSON {ok, devices[]}"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "usb.driver_status":
        device_instance_id = _p(params, "device_instance_id")
        vid = _p(params, "vid")
        pid = _p(params, "pid")
        script = rf"""
import json, platform, subprocess, sys, re
osname = platform.system().lower()
def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=20)

try:
    if osname != "windows":
        print(json.dumps({{"ok": False, "error": "UNSUPPORTED", "detail": "driver_status is Windows-focused. Use usb.scan on this OS.", "os": osname}}))
        sys.exit(0)

    inst = r"{device_instance_id or ''}"
    if not inst:
        print(json.dumps({{"ok": False, "error": "INVALID_INPUT", "detail": "device_instance_id required on Windows for driver_status"}}))
        sys.exit(2)

    ps = f'''
$d = Get-PnpDevice -InstanceId "{inst}" -ErrorAction SilentlyContinue
if ($null -eq $d) {{ Write-Output "{{\\"ok\\":false,\\"error\\":\\"NOT_FOUND\\"}}"; exit 0 }}
$drv = (Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName "DEVPKEY_Device_DriverVersion" -ErrorAction SilentlyContinue).Data
$pn  = (Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName "DEVPKEY_Device_ProblemCode" -ErrorAction SilentlyContinue).Data
@{{ ok=$true; instance_id=$d.InstanceId; status=$d.Status; class=$d.Class; driver_version=$drv; problem_code=$pn }} | ConvertTo-Json -Depth 3
'''
    p = run(["powershell", "-NoProfile", "-Command", ps])
    if p.returncode != 0:
        raise RuntimeError(p.stderr or p.stdout)
    print(p.stdout.strip())
except Exception as e:
    print(json.dumps({{"ok": False, "error": "DRIVER_STATUS_FAILED", "detail": repr(e), "os": osname}}))
    sys.exit(2)
"""
        return {
            "plan": [{"id": "usb_driver_status", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": 25, "cwd": workspace}}],
            "output": {"note": "stdout JSON status on Windows"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    raise ValueError(f"unsupported_verb: {verb_id}")
