"""Read-only health projection for the independent MCP-Scanner service."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import time
from typing import Any, Mapping

from .catalog import scanner_integration_enabled
from .client import MCPScannerClient, MCPScannerError


# The dashboard polls this diagnostic endpoint more frequently than the
# Scanner needs to be health-checked.  A short cache keeps a slow BackendOS
# event loop or a temporarily busy Scanner from turning a healthy integration
# into a dashboard request timeout.  Tool discovery/call paths do not use this
# cache and therefore retain their existing freshness semantics.
_STATUS_CACHE_TTL_SECONDS = 5.0
_status_cache: tuple[str, float, dict[str, Any]] | None = None
_status_cache_lock = asyncio.Lock()


def _status_cache_key(settings: Mapping[str, Any] | None) -> str:
    settings = settings or {}
    return str(settings.get("mcp_scanner_base_url") or "default").strip().rstrip("/").lower()


def _cached_status(key: str) -> dict[str, Any] | None:
    global _status_cache
    if _status_cache is None:
        return None
    cached_key, stored_at, status = _status_cache
    if cached_key != key or time.monotonic() - stored_at >= _STATUS_CACHE_TTL_SECONDS:
        _status_cache = None
        return None
    return deepcopy(status)


async def _probe_scanner_status(
    settings: Mapping[str, Any] | None,
    *,
    client: MCPScannerClient | None = None,
) -> dict[str, Any]:
    """Perform one authoritative Scanner health probe."""
    scanner = client or MCPScannerClient.from_settings(settings)
    try:
        health = await scanner.health()
    except MCPScannerError as exc:
        return {
            "enabled": True,
            "ready": False,
            "healthy": False,
            "status": "unavailable" if exc.code == "SCANNER_UNAVAILABLE" else "error",
            "error": exc.public_dict(),
        }
    except Exception as exc:
        return {
            "enabled": True,
            "ready": False,
            "healthy": False,
            "status": "error",
            "error": {
                "code": "SCANNER_HEALTH_ERROR",
                "message": f"MCP-Scanner health probe failed: {exc.__class__.__name__}",
            },
        }

    return {
        "enabled": True,
        "ready": True,
        "healthy": True,
        "status": "ready",
        "error": None,
        "health": health,
    }


async def get_scanner_status(
    settings: Mapping[str, Any] | None,
    *,
    client: MCPScannerClient | None = None,
) -> dict[str, Any]:
    """Return settings state and runtime health without mutating integration state."""
    global _status_cache

    enabled = scanner_integration_enabled(settings)
    if not enabled:
        return {
            "enabled": False,
            "ready": False,
            "healthy": False,
            "status": "disabled",
            "error": None,
        }

    # Explicit clients are dependency-injected test/runtime clients.  Keep
    # their calls authoritative and uncached so callers can observe each
    # supplied response independently.
    if client is not None:
        return await _probe_scanner_status(settings, client=client)

    cache_key = _status_cache_key(settings)
    cached = _cached_status(cache_key)
    if cached is not None:
        return cached

    # Serialize cold/expired probes.  Concurrent dashboard requests should
    # share one health check rather than multiplying the slow boundary.
    async with _status_cache_lock:
        cached = _cached_status(cache_key)
        if cached is not None:
            return cached
        status = await _probe_scanner_status(settings)
        _status_cache = (cache_key, time.monotonic(), deepcopy(status))
        return status
