#!/usr/bin/env python3
"""Synchronize BackendOS public OAuth configuration from Tailscale Funnel."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from update_tunnel_config import update_oauth_env


def get_setup_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent.resolve()
    return Path(__file__).parent.resolve()


def get_tailscale_command() -> str:
    configured = os.getenv("TAILSCALE_BIN", "").strip()
    if configured:
        return configured
    installed = Path(r"C:\Program Files\Tailscale\tailscale.exe")
    if installed.exists():
        return str(installed)
    discovered = shutil.which("tailscale")
    if discovered:
        return discovered
    raise RuntimeError("tailscale.exe was not found")


def get_funnel_url() -> str:
    result = subprocess.run(
        [get_tailscale_command(), "funnel", "status", "--json"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "Tailscale Funnel status failed")

    payload = json.loads(result.stdout)
    web = payload.get("Web") or {}
    for endpoint, config in web.items():
        if not isinstance(endpoint, str) or not isinstance(config, dict):
            continue
        host, separator, port = endpoint.rpartition(":")
        if not separator or port != "443":
            continue
        if not re.fullmatch(r"[A-Za-z0-9.-]+\.ts\.net", host):
            continue
        handlers = config.get("Handlers") or {}
        root = handlers.get("/") or {}
        if root.get("Proxy"):
            return f"https://{host}"
    raise RuntimeError("No HTTPS Tailscale Funnel endpoint is configured")


def main() -> int:
    setup_dir = get_setup_dir()
    url = get_funnel_url()
    print(f"[OK] Tailscale Funnel URL: {url}")
    if not update_oauth_env(url, setup_dir):
        return 1
    # Keep ngrok as the legacy MCP/OpenAPI tunnel. Tailscale owns only the
    # OAuth public origin selected by MCP_OAUTH_TUNNEL_PROVIDER.
    print("[OK] BackendOS Gemini OAuth origin synchronized")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001 - launcher must report a clear failure
        print(f"[FAIL] Tailscale OAuth update failed: {exc}")
        raise SystemExit(1)
