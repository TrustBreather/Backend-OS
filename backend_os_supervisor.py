"""Fail-safe local supervisor for BackendOS and its local sidecars.

The supervisor owns only processes that it can identify by an exact listener
and a BackendOS workspace command marker. It never kills all Python/Node/
Electron processes, and it refuses to replace an unknown process that owns a
configured port. Runtime traces contain lifecycle metadata and CDP target
inventory only; prompt text, cookies and bearer tokens are never persisted.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import urllib.parse
from typing import Any, Iterable

try:
    import psutil
except ImportError as exc:  # pragma: no cover - deployment preflight
    raise SystemExit("backend_os_supervisor.py requires psutil") from exc


_SOURCE_ROOT = pathlib.Path(__file__).resolve().parent
# A frozen BackendOS process imports this module from the one-file extraction
# directory, while managed runtime state and the materialized Electron bundle
# live beside gpt_agent.exe.  Source launches retain the repository root.
ROOT = (
    pathlib.Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else _SOURCE_ROOT
)
ENV_FILE = ROOT / ".env"
STATE_DIR = ROOT / ".gpt-agent" / "supervisor"
TRACE_DIR = ROOT / ".gpt-agent" / "supervisor-traces"
BACKEND_MARKERS = ("launcher.py", "gpt_agent.exe")
ELECTRON_MARKER = "external_electron"
RUNTIME_MARKER = "codex-chatgpt-web"
WATCH_MARKER = "backend_os_supervisor.py"


def _read_dotenv() -> dict[str, str]:
    values: dict[str, str] = {}
    if not ENV_FILE.exists():
        return values
    for raw in ENV_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'\"")
        if key:
            values[key] = value
    return values


def env_value(name: str, default: str = "") -> str:
    return str(os.environ.get(name) or _read_dotenv().get(name) or default).strip()


def _packaged_electron_user_data_dir() -> pathlib.Path:
    """Return the Electron state root isolated to this packaged installation.

    Source/dev launches intentionally retain their existing shared developer
    profile. Frozen releases must not reuse that path, or a test/fresh EXE on
    the same Windows account would inherit the developer's profile store and
    Electron partitions. Hashing the canonical install directory gives copied
    installations separate roots while allowing an upgrade in the same folder
    to retain that installation's own user state.
    """

    local_appdata = pathlib.Path(
        os.environ.get("LOCALAPPDATA", pathlib.Path.home())
    ).expanduser().resolve()
    install_root = ROOT.resolve()
    fingerprint = hashlib.sha256(
        str(install_root).casefold().encode("utf-8")
    ).hexdigest()[:16]
    return local_appdata / "BackendOS" / "Electron" / f"install-{fingerprint}"


def bool_value(name: str, default: bool = False) -> bool:
    raw = env_value(name, "true" if default else "false").lower()
    return raw in {"1", "true", "yes", "on"}


def port_value(name: str, default: int) -> int:
    try:
        port = int(env_value(name, str(default)))
    except ValueError as exc:
        raise SystemExit(f"invalid {name}: {env_value(name)!r}") from exc
    if not 1 <= port <= 65535:
        raise SystemExit(f"invalid {name}: {port}")
    return port


def configured() -> dict[str, Any]:
    default_electron_root = (
        ROOT / "external_electron"
        if getattr(sys, "frozen", False)
        else ROOT.parent.parent / "tools" / "BackendOS_Contract_Parts" / "external_electron"
    )
    default_scanner_root = (
        ROOT / "MCP-Scanner"
        if getattr(sys, "frozen", False)
        else ROOT.parent / "MCP-Scanner"
    )
    default_node_runtime = default_scanner_root / "runtime" / "node.exe"
    scanner_port = port_value("MCP_SCANNER_PORT", 38450)
    scanner_base_url = env_value(
        "MCP_SCANNER_BASE_URL",
        f"http://127.0.0.1:{scanner_port}/api/v1",
    ).rstrip("/")
    return {
        "backend_host": env_value("HOST", "127.0.0.1"),
        "backend_port": port_value("PORT", 3210),
        "backend_url": f"http://127.0.0.1:{port_value('PORT', 3210)}",
        # Packaged mode must use the verified scanner tree extracted beside
        # the EXE; a stale source-workspace override is not a valid release
        # dependency.
        "scanner_root": (
            str(default_scanner_root)
            if getattr(sys, "frozen", False)
            else env_value("MCP_SCANNER_ROOT", str(default_scanner_root))
        ),
        "scanner_port": scanner_port,
        "scanner_base_url": scanner_base_url,
        "scanner_health_url": f"{scanner_base_url}/health",
        "scanner_auth_token": env_value("MCP_SCANNER_AUTH_TOKEN") or env_value("MCP_AUTH_TOKEN"),
        "auto_start_scanner": bool_value("MCP_SCANNER_AUTO_START", False),
        "node_runtime": str(default_node_runtime) if getattr(sys, "frozen", False) else "",
        "electron_host": env_value("BACKENDOS_ELECTRON_HOST", "127.0.0.1"),
        "electron_port": port_value("BACKENDOS_ELECTRON_HOST_PORT", 3220),
        "electron_url": f"http://{env_value('BACKENDOS_ELECTRON_HOST', '127.0.0.1')}:{port_value('BACKENDOS_ELECTRON_HOST_PORT', 3220)}",
        # Packaged mode must use the verified managed bundle extracted beside
        # the EXE.  A stale source-workspace override must not silently route
        # the production launcher to a different Electron tree.
        "electron_root": (
            str(default_electron_root)
            if getattr(sys, "frozen", False)
            else env_value("BACKENDOS_ELECTRON_DIR", str(default_electron_root))
        ),
        "runtime_port": port_value("BACKENDOS_CODEX_CHATGPT_PORT", 17842),
        "cdp_port": port_value("BACKENDOS_CODEX_CHATGPT_EMBEDDED_CDP_PORT", 65355),
        "host_token": env_value("BACKENDOS_ELECTRON_HOST_TOKEN"),
        "auto_start_electron": bool_value("BACKENDOS_ELECTRON_AUTO_START", False),
        "watch_enabled": bool_value("BACKENDOS_SUPERVISOR_WATCH", False),
        "watch_interval": max(2.0, float(env_value("BACKENDOS_SUPERVISOR_INTERVAL", "5"))),
        "root": str(ROOT),
    }


def command_line(pid: int) -> str:
    try:
        process = psutil.Process(pid)
        return " ".join(process.cmdline())
    except (psutil.Error, OSError):
        return ""


def listener_pids(port: int) -> list[int]:
    pids = {
        int(connection.pid)
        for connection in psutil.net_connections(kind="tcp")
        if connection.status == psutil.CONN_LISTEN
        and connection.laddr
        and int(connection.laddr.port) == port
        and connection.pid
    }
    return sorted(pids)


def _marker_matches(pid: int, markers: Iterable[str]) -> bool:
    text = command_line(pid).lower()
    try:
        name = psutil.Process(pid).name().lower()
    except (psutil.Error, OSError):
        return False
    if not any(str(marker).lower() in text for marker in markers):
        return False
    marker_text = " ".join(str(marker).lower() for marker in markers)
    if "launcher.py" in marker_text and name not in {"python.exe", "python", "gpt_agent.exe", "gpt_agent"}:
        return False
    if "external_electron" in marker_text and name not in {"electron.exe", "backendos-electron.exe", "node.exe", "cmd.exe", "npm.exe", "npm.cmd"}:
        return False
    if "codex-chatgpt-web" in marker_text and name not in {"bun.exe", "node.exe", "cmd.exe", "electron.exe"}:
        return False
    if "mcp-scanner" in marker_text and name not in {"mcp-scanner.exe", "node.exe", "node"}:
        return False
    return True


def scanner_markers(config: dict[str, Any]) -> tuple[str, ...]:
    scanner_root = pathlib.Path(config["scanner_root"]).resolve()
    executable = scanner_root / "MCP-Scanner.exe"
    marker = executable if executable.is_file() else scanner_root / "dist" / "cli" / "index.js"
    port_arg = f"--port {config['scanner_port']}"
    return (
        f"{marker} serve {port_arg}",
        f'"{marker}" serve {port_arg}',
        f"mcp-scanner.exe serve {port_arg}",
        f'mcp-scanner.exe" serve {port_arg}',
        f"dist/cli/index.js serve {port_arg}",
        f'dist/cli/index.js" serve {port_arg}',
        f"dist\\cli\\index.js serve {port_arg}",
        f'dist\\cli\\index.js" serve {port_arg}',
    )


def _matching_process_pids(markers: Iterable[str]) -> list[int]:
    matches: list[int] = []
    for process in psutil.process_iter(["pid"]):
        try:
            pid = int(process.info["pid"])
        except (KeyError, TypeError, ValueError, psutil.Error):
            continue
        if _marker_matches(pid, markers):
            matches.append(pid)
    return sorted(set(matches))


def _pid_record(name: str, pid: int | None, markers: Iterable[str]) -> dict[str, Any]:
    if not pid:
        return {"name": name, "pid": None, "alive": False, "owned": False}
    alive = psutil.pid_exists(pid)
    return {
        "name": name,
        "pid": pid,
        "alive": alive,
        "owned": alive and _marker_matches(pid, markers),
        "command": command_line(pid)[:500] if alive else "",
    }


def http_json(url: str, *, token: str = "", method: str = "GET", payload: dict[str, Any] | None = None, timeout: float = 5.0) -> tuple[int, Any]:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
            try:
                return int(response.status), json.loads(body) if body else None
            except json.JSONDecodeError:
                return int(response.status), body[:2000]
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return int(exc.code), body[:2000]
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 0, {"error": type(exc).__name__, "message": str(exc)}


def service_status(config: dict[str, Any]) -> dict[str, Any]:
    backend_pids = listener_pids(config["backend_port"])
    scanner_pids = listener_pids(config["scanner_port"])
    scanner_state_pid = _pid_from_file("scanner")
    scanner_process_pids = sorted(
        set(scanner_pids + ([scanner_state_pid] if scanner_state_pid else []))
    )
    electron_pids = listener_pids(config["electron_port"])
    runtime_pids = listener_pids(config["runtime_port"])
    backend_health_status, backend_health = http_json(f"{config['backend_url']}/health")
    scanner_health_status, scanner_health = http_json(
        config["scanner_health_url"], token=config["scanner_auth_token"]
    )
    host_health_status, host_health = http_json(
        f"{config['electron_url']}/healthz", token=config["host_token"]
    )
    return {
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
        "workspace": config["root"],
        "backend": {
            "port": config["backend_port"],
            "listener_pids": backend_pids,
            "processes": [_pid_record("backend", pid, BACKEND_MARKERS) for pid in backend_pids],
            "health_http": backend_health_status,
            "health": backend_health,
        },
        "scanner": {
            "port": config["scanner_port"],
            "base_url": config["scanner_base_url"],
            "listener_pids": scanner_pids,
            "processes": [
                _pid_record("scanner", pid, scanner_markers(config))
                for pid in scanner_process_pids
            ],
            "health_http": scanner_health_status,
            "health": scanner_health,
        },
        "electron": {
            "port": config["electron_port"],
            "listener_pids": electron_pids,
            "processes": [_pid_record("electron", pid, (ELECTRON_MARKER,)) for pid in electron_pids],
            "health_http": host_health_status,
            "health": host_health,
        },
        "runtime": {
            "port": config["runtime_port"],
            "listener_pids": runtime_pids,
            "processes": [_pid_record("runtime", pid, (RUNTIME_MARKER,)) for pid in runtime_pids],
        },
        "configuration": {
            "scanner_root": config["scanner_root"],
            "auto_start_scanner": config["auto_start_scanner"],
            "scanner_auth_configured": bool(config["scanner_auth_token"]),
            "electron_root": config["electron_root"],
            "auto_start_electron": config["auto_start_electron"],
            "watch_enabled": config["watch_enabled"],
            "watch_pid": _watch_pid(),
            "watch_interval": config["watch_interval"],
            "cdp_port": config["cdp_port"],
            "host_token_configured": bool(config["host_token"]),
        },
    }


def _ensure_owned_or_empty(name: str, port: int, markers: Iterable[str]) -> None:
    pids = listener_pids(port)
    if not pids:
        return
    foreign = [pid for pid in pids if not _marker_matches(pid, markers)]
    if foreign:
        details = "; ".join(f"pid={pid} cmd={command_line(pid)[:180]!r}" for pid in foreign)
        raise RuntimeError(f"{name} port {port} is owned by an unrelated process: {details}")


def _owned_roots(port: int, markers: Iterable[str]) -> list[int]:
    """Return the highest owned process in each listener's process chain."""

    candidates: set[int] = set(listener_pids(port))
    for listener_pid in list(candidates):
        try:
            candidates.update(
                ancestor.pid
                for ancestor in psutil.Process(listener_pid).parents()
                if _marker_matches(ancestor.pid, markers)
            )
        except (psutil.Error, OSError):
            continue
    roots = []
    for pid in sorted(candidates):
        try:
            parent = psutil.Process(pid).parent()
            if parent is None or parent.pid not in candidates:
                roots.append(pid)
        except (psutil.Error, OSError):
            continue
    return roots


def _assert_listeners_owned(port: int, markers: Iterable[str]) -> list[int]:
    listeners = listener_pids(port)
    foreign = [pid for pid in listeners if not _marker_matches(pid, markers)]
    if foreign:
        details = "; ".join(f"pid={pid} cmd={command_line(pid)[:180]!r}" for pid in foreign)
        raise RuntimeError(f"refusing to stop port {port}; unrelated listener: {details}")
    return listeners


def _write_pid_file(name: str, process: subprocess.Popen[Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / f"{name}.json").write_text(
        json.dumps({"pid": process.pid, "started_at": dt.datetime.now(dt.timezone.utc).isoformat()}, indent=2) + "\n",
        encoding="utf-8",
    )


def _pid_from_file(name: str) -> int | None:
    """Read the supervisor-owned root PID without trusting a stale port scan."""

    try:
        value = json.loads((STATE_DIR / f"{name}.json").read_text(encoding="utf-8")).get("pid")
        pid = int(value)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return None
    return pid if psutil.pid_exists(pid) else None


def _watch_pid() -> int | None:
    path = STATE_DIR / "watch.json"
    try:
        pid = int(json.loads(path.read_text(encoding="utf-8")).get("pid"))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return None
    if not psutil.pid_exists(pid):
        return None
    text = command_line(pid).lower()
    return pid if WATCH_MARKER.lower() in text and " watch" in text else None


def ensure_watch(config: dict[str, Any]) -> dict[str, Any]:
    existing = _watch_pid()
    if existing:
        return {"action": "reuse", "service": "watch", "pid": existing}
    python = ROOT / ".venv" / "Scripts" / "python.exe"
    if not python.exists():
        python = ROOT / "venv" / "Scripts" / "python.exe"
    executable = str(python if python.exists() else (shutil.which("python") or sys.executable))
    env = {**os.environ, **_read_dotenv(), "BACKENDOS_SUPERVISOR_WATCH": "0"}
    process = _spawn([executable, str(ROOT / "backend_os_supervisor.py"), "watch"], name="watch", env=env)
    return {"action": "started", "service": "watch", "pid": process.pid, "interval": config["watch_interval"]}


def stop_watch() -> dict[str, Any]:
    pid = _watch_pid()
    if not pid:
        return {"service": "watch", "action": "already_stopped"}
    result = _terminate_tree(pid, name="watch", markers=(WATCH_MARKER, " watch"))
    try:
        (STATE_DIR / "watch.json").unlink(missing_ok=True)
    except OSError:
        pass
    return {"service": "watch", **result}


def _spawn(
    command: list[str],
    *,
    name: str,
    env: dict[str, str],
    cwd: pathlib.Path | None = None,
) -> subprocess.Popen[Any]:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    stdout = (STATE_DIR / f"{name}.stdout.log").open("a", encoding="utf-8")
    stderr = (STATE_DIR / f"{name}.stderr.log").open("a", encoding="utf-8")
    creationflags = 0
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    try:
        process = subprocess.Popen(
            command,
            cwd=str(cwd or ROOT),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            creationflags=creationflags,
        )
    except Exception:
        stdout.close()
        stderr.close()
        raise
    _write_pid_file(name, process)
    return process


def wait_until(check, timeout: float = 60.0) -> Any:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = check()
        if last:
            return last
        time.sleep(0.5)
    return last


def start_backend(config: dict[str, Any]) -> dict[str, Any]:
    status = service_status(config)
    if status["backend"]["health_http"] == 200:
        return {"action": "reuse", "service": "backend", "status": status["backend"]}
    try:
        stop_service(config, "backend")
    except Exception:
        pass
    try:
        from backend_instance_guard import cleanup_orphans
        cleanup_orphans(config["backend_port"])
    except Exception:
        pass
    _ensure_owned_or_empty("BackendOS", config["backend_port"], BACKEND_MARKERS)
    python = ROOT / ".venv" / "Scripts" / "python.exe"
    if not python.exists():
        python = ROOT / "venv" / "Scripts" / "python.exe"
    executable = str(python if python.exists() else (shutil.which("python") or sys.executable))
    _spawn([executable, "launcher.py"], name="backend", env={**os.environ, **_read_dotenv()})
    healthy = wait_until(lambda: service_status(config)["backend"]["health_http"] == 200)
    if not healthy:
        raise RuntimeError("BackendOS did not become healthy; inspect .gpt-agent/supervisor/backend.*.log")
    return {"action": "started", "service": "backend", "status": service_status(config)["backend"]}


def scanner_launch_command(config: dict[str, Any]) -> list[str]:
    scanner_root = pathlib.Path(config["scanner_root"]).resolve()
    executable = scanner_root / "MCP-Scanner.exe"
    if executable.is_file():
        return [str(executable), "serve", "--port", str(config["scanner_port"])]
    cli = scanner_root / "dist" / "cli" / "index.js"
    if not (scanner_root / "package.json").is_file():
        raise RuntimeError(f"MCP-Scanner repository is missing: {scanner_root}")
    if not cli.is_file():
        raise RuntimeError(
            f"MCP-Scanner build is missing: {cli}. Run npm run build in {scanner_root}"
        )
    configured_node = str(config.get("node_runtime") or "").strip()
    node = configured_node if configured_node and pathlib.Path(configured_node).is_file() else (
        shutil.which("node.exe" if os.name == "nt" else "node") or shutil.which("node")
    )
    if not node:
        raise RuntimeError("Node.js is required to start MCP-Scanner")
    return [node, str(cli), "serve", "--port", str(config["scanner_port"])]


def scanner_environment(config: dict[str, Any]) -> dict[str, str]:
    values = {**os.environ, **_read_dotenv()}
    values["MCP_SCANNER_PORT"] = str(config["scanner_port"])
    scanner_root = pathlib.Path(config["scanner_root"]).resolve()
    dependency_root = scanner_root / "resources" / "node_modules"
    if dependency_root.is_dir():
        values["MCP_SCANNER_RUNTIME_ROOT"] = str(scanner_root / "resources")
        values["NODE_PATH"] = os.pathsep.join(
            item for item in (str(dependency_root), values.get("NODE_PATH", "")) if item
        )
    if config["scanner_auth_token"]:
        # Scanner's public contract reads MCP_AUTH_TOKEN. Keep the secret in
        # the child environment instead of exposing it in argv/state/logs.
        values["MCP_AUTH_TOKEN"] = config["scanner_auth_token"]
    return values


def _verify_sidecar_file_integrity(file_path: pathlib.Path, manifest_path: pathlib.Path) -> None:
    """Pre-execution integrity verification to prevent binary/archive TOCTOU replacement."""
    if not manifest_path.is_file() or not file_path.is_file():
        return
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            return
        files = manifest.get("files")
        if not isinstance(files, list):
            return
        rel = file_path.relative_to(manifest_path.parent).as_posix()
        expected_sha = None
        expected_bytes = None
        for item in files:
            if isinstance(item, dict) and item.get("path") == rel:
                expected_sha = str(item.get("sha256", "") or "").lower()
                expected_bytes = item.get("bytes")
                break
        if not expected_sha:
            return
        if expected_bytes is not None and file_path.stat().st_size != expected_bytes:
            raise RuntimeError(f"Pre-exec integrity check failed: {file_path.name} size mismatch with bundle manifest")
        digest = hashlib.sha256()
        with file_path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest().lower() != expected_sha:
            raise RuntimeError(f"Pre-exec integrity check failed: {file_path.name} SHA-256 mismatch with bundle manifest")
    except Exception as exc:
        if isinstance(exc, RuntimeError):
            raise


def start_scanner(config: dict[str, Any]) -> dict[str, Any]:
    markers = scanner_markers(config)
    status = service_status(config)["scanner"]
    if status["health_http"] == 200:
        owned_pids = _matching_process_pids(markers)
        if not owned_pids:
            raise RuntimeError(
                "MCP-Scanner health endpoint is responding, but no process matches "
                "the configured Scanner CLI/port ownership marker"
            )
        _ensure_owned_or_empty("MCP-Scanner", config["scanner_port"], markers)
        return {"action": "reuse", "service": "scanner", "status": status}

    if listener_pids(config["scanner_port"]) or _pid_from_file("scanner"):
        stop_service(config, "scanner")
    _ensure_owned_or_empty("MCP-Scanner", config["scanner_port"], markers)

    scanner_root = pathlib.Path(config["scanner_root"]).resolve()
    scanner_exe = scanner_root / "MCP-Scanner.exe"
    manifest_path = scanner_root / "bundle_manifest.json"
    if scanner_exe.is_file():
        _verify_sidecar_file_integrity(scanner_exe, manifest_path)
    _spawn(
        scanner_launch_command(config),
        name="scanner",
        env=scanner_environment(config),
        cwd=scanner_root,
    )
    healthy = wait_until(
        lambda: http_json(
            config["scanner_health_url"], token=config["scanner_auth_token"]
        )[0] == 200,
        timeout=30.0,
    )
    if not healthy:
        raise RuntimeError(
            "MCP-Scanner did not become healthy; inspect "
            ".gpt-agent/supervisor/scanner.*.log"
        )
    return {
        "action": "started",
        "service": "scanner",
        "status": service_status(config)["scanner"],
    }


def electron_environment(config: dict[str, Any]) -> dict[str, str]:
    values = {**os.environ, **_read_dotenv()}
    if not config["host_token"]:
        raise RuntimeError("BACKENDOS_ELECTRON_HOST_TOKEN is required for supervisor-managed Electron")
    default_user_data_dir = (
        _packaged_electron_user_data_dir()
        if getattr(sys, "frozen", False)
        else pathlib.Path(os.environ.get("LOCALAPPDATA", pathlib.Path.home()))
        / "BackendOS"
        / "Electron"
        / "live-chatgpt-2026-10-29"
    )
    values.update({
        "BACKENDOS_ELECTRON_HOST_TOKEN": config["host_token"],
        "BACKENDOS_BASE_URL": config["backend_url"],
        "BACKENDOS_ELECTRON_HOST": config["electron_host"],
        "BACKENDOS_ELECTRON_HOST_PORT": str(config["electron_port"]),
        "BACKENDOS_ROOT": str(ROOT),
        "BACKENDOS_ELECTRON_DIR": str(pathlib.Path(config["electron_root"]).resolve()),
        "BACKENDOS_ELECTRON_PROVIDERS": env_value("BACKENDOS_ELECTRON_PROVIDERS", "chatgpt,gemini,deepseek,qwen"),
        "BACKENDOS_ELECTRON_SHOW_UI": env_value("BACKENDOS_ELECTRON_SHOW_UI", "1"),
        "BACKENDOS_ELECTRON_SHOW_PROVIDER_WINDOWS": env_value("BACKENDOS_ELECTRON_SHOW_PROVIDER_WINDOWS", "0"),
        "BACKENDOS_ELECTRON_UPSTREAM_BROWSER_HOST": env_value("BACKENDOS_ELECTRON_UPSTREAM_BROWSER_HOST", "1"),
        "BACKENDOS_ELECTRON_USER_DATA_DIR": env_value(
            "BACKENDOS_ELECTRON_USER_DATA_DIR",
            str(default_user_data_dir),
        ),
        "BACKENDOS_CODEX_CHATGPT_MANAGED": "1",
        "BACKENDOS_CODEX_CHATGPT_PORT": str(config["runtime_port"]),
        "BACKENDOS_CODEX_CHATGPT_EMBEDDED_CDP_PORT": str(config["cdp_port"]),
    })
    electron_root = pathlib.Path(config["electron_root"]).resolve()
    unpacked_vendor_root = (
        electron_root
        / "resources"
        / "app.asar.unpacked"
        / "third_party"
        / "codex-chatgpt-web"
        / "6.1.17"
        / "full"
    )
    if unpacked_vendor_root.is_dir():
        values["BACKENDOS_CODEX_CHATGPT_VENDOR_ROOT"] = str(unpacked_vendor_root)
    return values


def show_electron_ui_if_configured(config: dict[str, Any]) -> None:
    if not bool_value("BACKENDOS_ELECTRON_SHOW_UI", True) or not config.get("host_token"):
        return
    try:
        http_json(
            f"{config['electron_url']}/v1/ui/show",
            token=config["host_token"],
            method="POST",
        )
    except Exception:
        pass


def electron_launch_command(electron_root: pathlib.Path) -> list[str]:
    """Prefer the installed Electron binary so npm/cmd/node wrappers are absent."""

    packaged_executable = electron_root / "BackendOS-Electron.exe"
    if packaged_executable.is_file():
        return [str(packaged_executable)]

    electron_package = electron_root / "node_modules" / "electron"
    path_file = electron_package / "path.txt"
    if path_file.is_file():
        relative_executable = path_file.read_text(encoding="utf-8", errors="replace").strip()
        if relative_executable:
            executable = (electron_package / "dist" / relative_executable).resolve()
            if executable.is_file():
                # Pass the absolute app directory instead of "." so the command
                # line retains the external_electron ownership marker.
                return [str(executable), str(electron_root)]

    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm") or shutil.which("npm")
    if not npm:
        raise RuntimeError(
            "Electron executable and npm were not found for Electron host startup"
        )
    return [npm, "--prefix", str(electron_root), "start"]


def start_electron(config: dict[str, Any]) -> dict[str, Any]:
    status = service_status(config)
    if status["electron"]["health_http"] == 200:
        show_electron_ui_if_configured(config)
        return {"action": "reuse", "service": "electron", "status": status["electron"]}
    electron_root = pathlib.Path(config["electron_root"]).resolve()
    manifest_path = electron_root / "bundle_manifest.json"
    packaged_executable = electron_root / "BackendOS-Electron.exe"
    if packaged_executable.is_file():
        _verify_sidecar_file_integrity(packaged_executable, manifest_path)
    asar_path = electron_root / "resources" / "app.asar"
    if asar_path.is_file():
        _verify_sidecar_file_integrity(asar_path, manifest_path)
    if not (electron_root / "BackendOS-Electron.exe").is_file() and not (electron_root / "package.json").is_file():
        raise RuntimeError(f"Electron module is missing: {electron_root}")
    _ensure_owned_or_empty("Electron host", config["electron_port"], (ELECTRON_MARKER,))
    _spawn(
        electron_launch_command(electron_root),
        name="electron",
        env=electron_environment(config),
        cwd=electron_root,
    )
    healthy = wait_until(lambda: service_status(config)["electron"]["health_http"] == 200)
    if not healthy:
        raise RuntimeError("Electron host did not become healthy; inspect .gpt-agent/supervisor/electron.*.log")
    return {"action": "started", "service": "electron", "status": service_status(config)["electron"]}


def repair_electron(config: dict[str, Any]) -> dict[str, Any]:
    """Restart a quarantined, idle host; never interrupt an active task."""

    status = service_status(config)
    if status["electron"]["health_http"] != 200:
        return {"action": "started_missing_host", "start": start_electron(config)}
    health = status["electron"].get("health") or {}
    providers = health.get("providers") or {}
    quarantined = [provider for provider, item in providers.items() if item.get("state") == "quarantined"]
    active = [provider for provider, item in providers.items() if item.get("active_task_id")]
    if quarantined and not active:
        stopped = stop_service(config, "electron")
        started = start_electron(config)
        return {"action": "restarted_quarantined_host", "quarantined": quarantined, "stop": stopped, "start": started}
    if quarantined and active:
        return {"action": "skipped_active_task", "quarantined": quarantined, "active": active}
    show_electron_ui_if_configured(config)
    return {"action": "healthy_or_not_quarantined", "status": status["electron"]}


def reconcile(config: dict[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if config["auto_start_scanner"]:
        result.append(start_scanner(config))
    result.append(start_backend(config))
    if config["auto_start_electron"]:
        result.append(start_electron(config))
    return result


def watch_loop(config: dict[str, Any]) -> int:
    """Keep the configured services healthy without interrupting active work."""

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    log_path = STATE_DIR / "watch.events.ndjson"
    while True:
        try:
            status = service_status(config)
            actions: list[dict[str, Any]] = []
            if status["backend"]["health_http"] != 200:
                time.sleep(2.0)
                recheck_status = service_status(config)
                if recheck_status["backend"]["health_http"] != 200:
                    actions.append(start_backend(config))
                    status = service_status(config)
                else:
                    status = recheck_status
            if config["auto_start_electron"]:
                if status["electron"]["health_http"] != 200:
                    actions.append(start_electron(config))
                else:
                    repaired = repair_electron(config)
                    if repaired.get("action") not in {"healthy_or_not_quarantined"}:
                        actions.append(repaired)
            if config["auto_start_scanner"]:
                scanner_status = service_status(config)["scanner"]
                if scanner_status["health_http"] != 200:
                    try:
                        actions.append(start_scanner(config))
                    except Exception as exc:
                        actions.append({
                            "service": "scanner",
                            "action": "error",
                            "error": type(exc).__name__,
                            "message": str(exc)[:300],
                        })
            event = {
                "ts": dt.datetime.now(dt.timezone.utc).isoformat(),
                "backend_health": status["backend"]["health_http"],
                "scanner_health": service_status(config)["scanner"]["health_http"],
                "electron_health": status["electron"]["health_http"],
                "actions": actions,
            }
        except Exception as exc:  # keep the watchdog alive; next pass retries
            event = {
                "ts": dt.datetime.now(dt.timezone.utc).isoformat(),
                "error": type(exc).__name__,
                "message": str(exc)[:300],
            }
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=True) + "\n")
        time.sleep(config["watch_interval"])


def _terminate_tree(pid: int, *, name: str, markers: Iterable[str]) -> dict[str, Any]:
    if not psutil.pid_exists(pid):
        return {"pid": pid, "action": "already_stopped"}
    if not _marker_matches(pid, markers):
        raise RuntimeError(f"refusing to stop {name} pid={pid}: command marker mismatch")
    process = psutil.Process(pid)
    children = process.children(recursive=True)
    for child in children:
        try:
            child.terminate()
        except (psutil.Error, OSError):
            pass
    try:
        process.terminate()
    except (psutil.Error, OSError):
        pass
    _, alive = psutil.wait_procs([process, *children], timeout=8)
    for item in alive:
        try:
            item.kill()
        except (psutil.Error, OSError):
            pass
    return {"pid": pid, "action": "stopped", "children": [child.pid for child in children]}


def stop_service(config: dict[str, Any], service: str) -> dict[str, Any]:
    if service == "scanner":
        markers = scanner_markers(config)
        _assert_listeners_owned(config["scanner_port"], markers)
        roots = _owned_roots(config["scanner_port"], markers)
        state_pid = _pid_from_file("scanner")
        if state_pid and state_pid not in roots and _marker_matches(state_pid, markers):
            roots.append(state_pid)
        results = [
            _terminate_tree(pid, name=service, markers=markers)
            for pid in roots
        ]
        wait_until(lambda: not listener_pids(config["scanner_port"]), timeout=20)
        return {"service": service, "action": "stopped", "results": results}
    if service == "electron":
        status = service_status(config)["electron"]
        if status["health_http"]:
            code, _ = http_json(f"{config['electron_url']}/v1/lifecycle/shutdown", token=config["host_token"], method="POST", payload={"reason": "supervisor_stop"})
            if code in {200, 202}:
                wait_until(lambda: not listener_pids(config["electron_port"]), timeout=20)
        remaining = _assert_listeners_owned(config["electron_port"], (ELECTRON_MARKER,))
        roots = _owned_roots(config["electron_port"], (ELECTRON_MARKER,))
        state_pid = _pid_from_file("electron")
        if state_pid and state_pid not in roots and _marker_matches(state_pid, (ELECTRON_MARKER,)):
            roots.append(state_pid)
        return {"service": service, "action": "stopped", "fallback": [_terminate_tree(pid, name=service, markers=(ELECTRON_MARKER,)) for pid in roots]}
    if service == "backend":
        remaining = _assert_listeners_owned(config["backend_port"], BACKEND_MARKERS)
        roots = _owned_roots(config["backend_port"], BACKEND_MARKERS)
        state_pid = _pid_from_file("backend")
        if state_pid and state_pid not in roots and _marker_matches(state_pid, BACKEND_MARKERS):
            roots.append(state_pid)
        results = [_terminate_tree(pid, name=service, markers=BACKEND_MARKERS) for pid in roots]
        wait_until(lambda: not listener_pids(config["backend_port"]), timeout=20)
        return {"service": service, "action": "stopped", "results": results}
    raise ValueError(f"unsupported service: {service}")


def lifecycle_trace(config: dict[str, Any]) -> pathlib.Path:
    status = service_status(config)
    workers = None
    if config["host_token"]:
        _, workers = http_json(f"{config['backend_url']}/v1/swarm/workers", token=env_value("GPT_AGENT_TOKEN"))
    _, diagnostics = http_json(f"{config['electron_url']}/v1/ui/diagnostics", token=config["host_token"])
    _, cdp_targets = http_json(f"http://127.0.0.1:{config['cdp_port']}/json/list")
    safe_workers = []
    for worker in (workers.get("workers", []) if isinstance(workers, dict) else []):
        if not isinstance(worker, dict):
            continue
        safe_workers.append({
            key: worker.get(key)
            for key in (
                "tab_id", "role", "status", "provider", "registration_kind",
                "registration_id", "last_seen", "stream_external_enabled",
                "include_system_prompt",
            )
        })
    safe_targets = []
    for target in (cdp_targets if isinstance(cdp_targets, list) else []):
        if not isinstance(target, dict):
            continue
        raw_url = str(target.get("url") or "")
        parsed = urllib.parse.urlsplit(raw_url)
        safe_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
        safe_targets.append({
            key: target.get(key)
            for key in ("id", "type", "title")
        } | {"url": safe_url})
    payload = {
        "schema_version": 1,
        "captured_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "status": status,
        "backend_workers": {"status": workers.get("status"), "workers": safe_workers} if isinstance(workers, dict) else None,
        "electron_diagnostics": diagnostics,
        "cdp_targets": safe_targets,
    }
    TRACE_DIR.mkdir(parents=True, exist_ok=True)
    path = TRACE_DIR / f"lifecycle-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    temporary.replace(path)
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="BackendOS local lifecycle supervisor")
    parser.add_argument("command", choices=("status", "start", "stop", "restart", "repair", "trace", "watch"))
    parser.add_argument("--backend-only", action="store_true")
    parser.add_argument("--electron-only", action="store_true")
    parser.add_argument("--scanner-only", action="store_true")
    parser.add_argument(
        "--wait-for-backend",
        action="store_true",
        help="wait for BackendOS health before starting/repairing an Electron-only lifecycle",
    )
    args = parser.parse_args()
    if sum(bool(value) for value in (args.backend_only, args.electron_only, args.scanner_only)) > 1:
        parser.error("--backend-only, --electron-only and --scanner-only are mutually exclusive")
    if args.wait_for_backend and (
        not args.electron_only or args.command not in {"start", "repair"}
    ):
        parser.error("--wait-for-backend requires start/repair --electron-only")
    config = configured()
    if args.command == "watch":
        return watch_loop(config)
    if args.command == "status":
        print(json.dumps(service_status(config), indent=2, ensure_ascii=True))
        return 0
    if args.command == "trace":
        path = lifecycle_trace(config)
        print(json.dumps({"status": "ok", "trace": str(path.relative_to(ROOT))}, indent=2))
        return 0
    if args.wait_for_backend:
        healthy = wait_until(
            lambda: service_status(config)["backend"]["health_http"] == 200
        )
        if not healthy:
            raise RuntimeError(
                "BackendOS did not become healthy before Electron startup; "
                "inspect the foreground start_backend.bat console"
            )
    services = ["backend", "electron"]
    if config["auto_start_scanner"]:
        services.insert(0, "scanner")
    if args.backend_only:
        services = ["backend"]
    elif args.electron_only:
        services = ["electron"]
    elif args.scanner_only:
        services = ["scanner"]
    if args.command in {"stop", "restart"}:
        result = [stop_watch()]
        result.extend(stop_service(config, service) for service in reversed(services))
        if args.command == "stop":
            print(json.dumps(result, indent=2))
            return 0
    if args.command in {"start", "restart", "repair"}:
        result = []
        for service in services:
            if service == "scanner":
                result.append(start_scanner(config))
            elif service == "backend":
                result.append(start_backend(config))
            elif service == "electron" and (config["auto_start_electron"] or args.electron_only or args.command == "repair"):
                result.append(repair_electron(config) if args.command == "repair" else start_electron(config))
        if config["watch_enabled"] and not any(
            (args.backend_only, args.electron_only, args.scanner_only)
        ):
            result.append(ensure_watch(config))
        print(json.dumps(result, indent=2, ensure_ascii=True))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
