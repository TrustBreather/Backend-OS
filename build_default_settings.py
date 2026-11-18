"""Build a sanitized global-settings snapshot for fresh packaged clients."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bridge_core.settings_manager import DEFAULT_BRIDGE_SETTINGS, _normalize_bridge_settings


_SENSITIVE_SETTING_KEYS = {
    "access_token",
    "api_key",
    "authorization",
    "client_secret",
    "cookie",
    "electron_browser_host_token",
    "password",
    "private_key",
    "refresh_token",
    "secret",
    "vision_fallback_api_key",
}


def _is_sensitive_key(key: str) -> bool:
    normalized = str(key).strip().lower().replace("-", "_")
    return normalized in _SENSITIVE_SETTING_KEYS or normalized.endswith(
        ("_api_key", "_client_secret", "_password", "_secret", "_token")
    )


def _strip_sensitive_values(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_sensitive_values(item)
            for key, item in value.items()
            if not _is_sensitive_key(key)
        }
    if isinstance(value, list):
        return [_strip_sensitive_values(item) for item in value]
    return value


def write_packaged_settings_default(
    source_path: str | Path,
    destination_path: str | Path,
) -> dict[str, Any]:
    """Snapshot current global settings without carrying credentials or profiles."""

    source = Path(source_path)
    destination = Path(destination_path)
    raw_settings: dict[str, Any] = {}
    if source.is_file():
        try:
            loaded = json.loads(source.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw_settings = loaded
        except (OSError, ValueError):
            raw_settings = {}

    normalized = _normalize_bridge_settings(raw_settings or DEFAULT_BRIDGE_SETTINGS)
    snapshot = _strip_sensitive_values(normalized)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=4) + "\n",
        encoding="utf-8",
    )
    return snapshot


__all__ = ["write_packaged_settings_default"]
