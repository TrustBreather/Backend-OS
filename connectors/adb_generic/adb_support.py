"""
ADB Generic Connector Support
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
    # Logical device representing "ADB bus". Real devices are enumerated by adb.scan.
    cfg = config or {}
    prefix = cfg.get("device_prefix", "adb:")
    return [{
        "device_id": f"{prefix}bus",
        "device_type": "adb",
        "connection_type": "local",
        "name": "ADB (Generic)",
        "manufacturer": None,
        "model": None,
        "serial": None,
        "metadata": {"kind": "adb_bus"}
    }]

def action(ctx: Dict[str, Any], req: Dict[str, Any]) -> Dict[str, Any]:
    verb_id = req.get("verb_id") or ""
    params = req.get("parameters") or req.get("params") or req.get("arguments") or {}
    workspace = (ctx or {}).get("workspace_path") or (req.get("device_ctx") or {}).get("workspace_path") or "."

    if verb_id == "adb.self_check":
        script = r"""
import json, shutil
ok = bool(shutil.which("adb"))
print(json.dumps({"ok": ok, "tool": "adb"}))
"""
        return {
            "plan": [{"id": "adb_self_check", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": 10, "cwd": workspace}}],
            "output": {"note": "stdout JSON {ok, tool}"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "adb.scan":
        script = r"""
import json, subprocess, sys, re
p = subprocess.run(["adb", "devices", "-l"], capture_output=True, text=True)
if p.returncode != 0:
    print(json.dumps({"ok": False, "error": "ADB_FAILED", "detail": p.stderr or p.stdout}))
    sys.exit(2)

lines = p.stdout.splitlines()
devs = []
for line in lines:
    line = line.strip()
    if not line or line.startswith("List of devices"):
        continue
    parts = line.split()
    serial = parts[0]
    state = parts[1] if len(parts) > 1 else None
    rest = " ".join(parts[2:]) if len(parts) > 2 else ""
    model = None
    m = re.search(r"model:(\S+)", rest)
    if m:
        model = m.group(1)
    devs.append({"serial": serial, "state": state, "model": model, "raw": rest})
print(json.dumps({"ok": True, "devices": devs}))
"""
        return {
            "plan": [{"id": "adb_scan", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": 15, "cwd": workspace}}],
            "output": {"note": "stdout JSON {ok, devices[]}"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "adb.get_props":
        _require(params, ["serial"])
        serial = params["serial"]
        script = rf"""
import json, subprocess, sys
cmd = ["adb", "-s", r"{serial}", "shell", "getprop"]
p = subprocess.run(cmd, capture_output=True, text=True)
if p.returncode != 0:
    print(json.dumps({{"ok": False, "error": "ADB_FAILED", "detail": p.stderr or p.stdout}}))
    sys.exit(2)

props = {{}}
for line in p.stdout.splitlines():
    line = line.strip()
    if not line.startswith("[") or "]: [" not in line:
        continue
    k = line.split("]: [", 1)[0][1:]
    v = line.split("]: [", 1)[1][:-1]
    props[k] = v

out = {{
  "ok": True,
  "sdk": props.get("ro.build.version.sdk"),
  "manufacturer": props.get("ro.product.manufacturer"),
  "model": props.get("ro.product.model"),
  "build_fingerprint": props.get("ro.build.fingerprint")
}}
print(json.dumps(out))
"""
        return {
            "plan": [{"id": "adb_get_props", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": 25, "cwd": workspace}}],
            "output": {"note": "stdout JSON {ok, sdk, manufacturer, model, build_fingerprint}"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "adb.logcat_capture":
        _require(params, ["serial"])
        serial = params["serial"]
        seconds = int(_p(params, "seconds", 10))
        outfile = str(_p(params, "outfile", "logcat.txt"))
        script = rf"""
import os, sys, time, subprocess
from pathlib import Path

workspace = Path(r"{workspace}")
out = workspace / Path(r"{outfile}").name
out.parent.mkdir(parents=True, exist_ok=True)

p = subprocess.Popen(["adb","-s",r"{serial}","logcat"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
end = time.time() + {seconds}
lines = 0
with open(out, "w", encoding="utf-8", errors="replace") as f:
    while time.time() < end:
        line = p.stdout.readline()
        if not line:
            time.sleep(0.05)
            continue
        f.write(line)
        lines += 1
p.terminate()
print(str(out))
print("LINES", lines)
"""
        return {
            "plan": [{"id": "adb_logcat_capture", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": max(25, seconds + 15), "cwd": workspace}}],
            "output": {"outfile": outfile, "note": "stdout first line is artifact path"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "adb.pull_file":
        _require(params, ["serial", "remote_path"])
        serial = params["serial"]
        remote_path = params["remote_path"]
        local_rel = str(_p(params, "local_workspace_rel", "pulled.bin"))
        script = rf"""
import json, subprocess, sys
from pathlib import Path
workspace = Path(r"{workspace}")
dst = workspace / Path(r"{local_rel}").name
dst.parent.mkdir(parents=True, exist_ok=True)

p = subprocess.run(["adb","-s",r"{serial}","pull",r"{remote_path}", str(dst)], capture_output=True, text=True)
if p.returncode != 0:
    print(json.dumps({{"ok": False, "error": "ADB_FAILED", "detail": p.stderr or p.stdout}}))
    sys.exit(2)
print(json.dumps({{"ok": True, "local_path": str(dst)}}))
"""
        return {
            "plan": [{"id": "adb_pull_file", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": 60, "cwd": workspace}}],
            "output": {"note": "stdout JSON {ok, local_path}"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    if verb_id == "adb.reboot":
        _require(params, ["serial"])
        serial = params["serial"]
        script = rf"""
import json, subprocess, sys
p = subprocess.run(["adb","-s",r"{serial}","reboot"], capture_output=True, text=True)
if p.returncode != 0:
    print(json.dumps({{"ok": False, "error": "ADB_FAILED", "detail": p.stderr or p.stdout}}))
    sys.exit(2)
print(json.dumps({{"ok": True}}))
"""
        return {
            "plan": [{"id": "adb_reboot", "kind": "cmd_run",
                      "spec": {"shell": "python", "command": script, "timeout_sec": 30, "cwd": workspace}}],
            "output": {"note": "stdout JSON {ok}"},
            "evidence": {},
            "requires_network": False,
            "suggested_next": "continue",
        }

    raise ValueError(f"unsupported_verb: {verb_id}")
