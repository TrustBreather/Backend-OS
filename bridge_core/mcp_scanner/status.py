"""Read-only health projection for the independent MCP-Scanner service."""

from __future__ import annotations

from typing import Any, Mapping

from .catalog import scanner_integration_enabled
from .client import MCPScannerClient, MCPScannerError


async def get_scanner_status(
    settings: Mapping[str, Any] | None,
    *,
    client: MCPScannerClient | None = None,
) -> dict[str, Any]:
    """Return settings state and runtime health without mutating integration state."""

    enabled = scanner_integration_enabled(settings)
    if not enabled:
        return {
            "enabled": False,
            "ready": False,
            "healthy": False,
            "status": "disabled",
            "error": None,
        }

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
