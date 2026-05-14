"""
Storage Generic Connector Support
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
    cfg = config or {}
    prefix = cfg.get("device_prefix", "storage:")
    return [{
        "device_id": f"{prefix}local",
        "device_type": "storage",
        "connection_type": "local",
        "name": "Local Storage (Generic)",
        "manufacturer": None,
        "model": None,
        "serial": None,
        "metadata": {"kind": "storage_local"}
    }]

def action(ctx: Dict[str, Any], req: Dict[str, Any]) -> Dict[str, Any]:
    verb_id = req.get("verb_id") or ""
    params = req.get("parameters") or req.get("params") or req.get("arguments") or {}
    workspace = (ctx or {}).get("workspace_path") or (req.get("device_ctx") or {}).get("workspace_path") or "."

    if verb_id == "storage.list_volumes":
        script = r"""
import json, platform, subprocess, sys
osname = platform.system().lower()

def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=20)

try:
    if osname == "windows":
        ps = r'''
Get-Volume | Select-Object DriveLetter, FileSystemLabel, FileSystem, Size, SizeRemaining, HealthStatus, OperationalStatus |
ConvertTo-Json -Depth 3
'''
        p = run(["powershell", "-NoProfile", "-Command", ps])
        if p.returncode != 0:
            raise RuntimeError(p.stderr or p.stdout)
        data = json.loads(p.stdout) if p.stdout.strip() else []
        if isinstance(data, dict):
            data = [data]
        vols = []
        for v in data:
            dl = v.get("DriveLetter")
            vols.append({
                "name": v.get("FileSystemLabel"),
                "mountpoint": f"{dl}:\\" if dl else None,
                "filesystem": v.get("FileSystem"),
                "size_bytes": v.get("Size"),
                "free_bytes": v.get("SizeRemaining"),
                "status": v.get("HealthStatus"),
            })
        print(json.dumps({"ok": True, "volumes": vols}))
    elif osname == "linux":
        p = run(["bash", "-lc", "lsblk -J -o NAME,MOUNTPOINT,FSTYPE,SIZE,FSAVAIL"])
        if p.returncode != 0:
            raise RuntimeError(p.stderr or p.stdout)
        print(json.dumps({"ok": True, "raw_lsblk_json": json.loads(p.stdout)}))
    elif osname == "darwin":
        p = run(["diskutil", "list"])
        if p.returncode != 0:
            raise RuntimeError(p.stderr or p.stdout)
        print(json.dumps({"ok": True, "raw": p.stdout}))
    else:
        print(json.dumps({"ok": False, "error": "UNSUPPORTED_OS", "os": osname}))
except Exception as e:
    print(json.dumps({"ok": False, "error": "LIST_VOLUMES_FAILED", "detail": repr(e), "os": osname}))
    sys.exit(2)
"""
        return {
            "plan": [{"id": "storage_list_volumes", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": 25, "cwd": workspace}}],
            "output": {"note": "stdout JSON {ok, volumes} (Win) or raw outputs (Linux/macOS)"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "storage.copy_from_volume":
        _require(params, ["src"])
        src = params["src"]
        dst_rel = str(_p(params, "dst_workspace_rel", "copied"))
        script = rf"""
import os, sys, shutil
from pathlib import Path

workspace = Path(r"{workspace}")
src = Path(r"{src}")
dst = workspace / Path(r"{dst_rel}").name
dst.parent.mkdir(parents=True, exist_ok=True)

if not src.exists():
    print("NOT_FOUND", str(src))
    sys.exit(2)

if src.is_dir():
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
else:
    shutil.copy2(src, dst)

print(str(dst))
"""
        return {
            "plan": [{"id": "storage_copy", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": 60, "cwd": workspace}}],
            "output": {"dst_workspace_rel": dst_rel, "note": "stdout first line is copied path"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "storage.safely_eject":
        _require(params, ["target"])
        target = params["target"]
        script = rf"""
import json, platform, subprocess, sys
osname = platform.system().lower()
def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=30)

try:
    if osname == "windows":
        # target could be "E:" or "E:\"
        dl = r"{target}".replace("\\", "").replace(":", "")
        ps = f'''
$dl = "{dl}"
$vol = Get-Volume -DriveLetter $dl -ErrorAction SilentlyContinue
if ($null -eq $vol) {{ Write-Output "{{\\"ok\\":false,\\"error\\":\\"NOT_FOUND\\"}}"; exit 0 }}
# best-effort: dismount using mountvol
mountvol ($dl + ":\\") /p
Write-Output "{{\\"ok\\":true}}"
'''
        p = run(["powershell", "-NoProfile", "-Command", ps])
        if p.returncode != 0:
            raise RuntimeError(p.stderr or p.stdout)
        print(p.stdout.strip())
    elif osname == "linux":
        p = run(["bash", "-lc", f"umount '{target}'"])
        if p.returncode != 0:
            raise RuntimeError(p.stderr or p.stdout)
        print(json.dumps({"ok": True}))
    elif osname == "darwin":
        p = run(["diskutil", "unmount", target])
        if p.returncode != 0:
            raise RuntimeError(p.stderr or p.stdout)
        print(json.dumps({"ok": True}))
    else:
        print(json.dumps({"ok": False, "error": "UNSUPPORTED_OS", "os": osname}))
except Exception as e:
    print(json.dumps({"ok": False, "error": "EJECT_FAILED", "detail": repr(e), "os": osname}))
    sys.exit(2)
"""
        return {
            "plan": [{"id": "storage_eject", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": 45, "cwd": workspace}}],
            "output": {"note": "stdout JSON {ok,...}"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    raise ValueError(f"unsupported_verb: {verb_id}")
