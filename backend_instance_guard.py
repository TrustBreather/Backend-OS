"""Fail-safe cleanup for orphaned BackendOS launcher processes."""

from __future__ import annotations

import argparse
import os
import tempfile
from pathlib import Path

try:
    import psutil
except ImportError:  # pragma: no cover - launcher remains usable without optional psutil
    psutil = None


BACKEND_MARKERS = ("launcher.py", "gpt_agent.exe")


def _is_backend_process(process) -> bool:
    try:
        command_line = " ".join(process.info.get("cmdline") or []).lower()
        name = str(process.info.get("name") or "").lower()
        return any(marker in command_line or marker in name for marker in BACKEND_MARKERS)
    except (psutil.Error, OSError):
        return False


def _listener_pids(port: int) -> set[int]:
    listeners: set[int] = set()
    for connection in psutil.net_connections(kind="tcp"):
        if connection.status != psutil.CONN_LISTEN:
            continue
        if not connection.laddr or connection.laddr.port != port:
            continue
        if connection.pid:
            listeners.add(connection.pid)
    return listeners


def _protect_ancestors(pids: set[int]) -> set[int]:
    protected = set(pids)
    for pid in list(pids):
        try:
            process = psutil.Process(pid)
            protected.update(parent.pid for parent in process.parents())
        except (psutil.Error, OSError):
            continue
    return protected


def _remove_stale_lock(port: int, protected: set[int]) -> None:
    if protected:
        return
    lock_path = Path(tempfile.gettempdir()) / f"backend_os_port_{port}.lock"
    try:
        lock_path.unlink(missing_ok=True)
        if lock_path.exists():
            print(f"[WARN] Backend lock remains: {lock_path}")
        else:
            print(f"[OK] Removed stale backend lock: {lock_path}")
    except OSError as exc:
        print(f"[WARN] Could not remove stale backend lock {lock_path}: {exc}")


def cleanup_orphans(port: int) -> int:
    if psutil is None:
        print("[WARN] psutil is unavailable; skipping orphan cleanup")
        return 0

    listeners = _listener_pids(port)
    protected = _protect_ancestors(listeners)
    current_pid = os.getpid()
    backend_processes = [
        process
        for process in psutil.process_iter(["pid", "name", "cmdline"])
        if process.pid != current_pid and _is_backend_process(process)
    ]

    if listeners:
        print(f"[OK] Active BackendOS listener(s) on port {port}: {sorted(listeners)}")

    orphaned = [process for process in backend_processes if process.pid not in protected]
    for process in orphaned:
        try:
            print(f"[WARN] Terminating orphaned BackendOS process pid={process.pid}")
            process.terminate()
        except (psutil.Error, OSError) as exc:
            print(f"[WARN] Could not terminate pid={process.pid}: {exc}")

    if orphaned:
        _, still_alive = psutil.wait_procs(orphaned, timeout=5)
        for process in still_alive:
            try:
                print(f"[WARN] Force terminating orphaned BackendOS process pid={process.pid}")
                process.kill()
            except (psutil.Error, OSError) as exc:
                print(f"[WARN] Could not force terminate pid={process.pid}: {exc}")

    _remove_stale_lock(port, protected)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--cleanup-orphans", action="store_true")
    args = parser.parse_args()
    if args.cleanup_orphans:
        return cleanup_orphans(args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
