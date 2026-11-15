"""Request-scoped Electron profile routing helpers.

The OpenAI bridge keeps the profile selector on the request context and
resolves it to a registered Electron worker.  This module owns only the
stable identity/validation boundary; browser lifecycle remains in the host
driver and Electron process.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any, Optional

from fastapi import HTTPException, Request


DEFAULT_PROFILE_ID = "default"
PROFILE_HEADER = "X-BackendOS-Profile-ID"
PROVIDER_HEADER = "X-BackendOS-Provider"
PROFILE_TOKEN_PREFIX = "bop_profile_v1"
_PROFILE_TOKEN_PATTERN = re.compile(
    rf"^{re.escape(PROFILE_TOKEN_PREFIX)}\.([a-z0-9][a-z0-9_-]{{0,47}})\.([0-9a-f]{{64}})$"
)
_PROFILE_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_PROVIDER_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def normalize_profile_id(value: Any, *, allow_none: bool = True) -> Optional[str]:
    raw = str(value or "").strip().lower()
    if not raw and allow_none:
        return None
    if not _PROFILE_ID_PATTERN.fullmatch(raw):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "invalid_electron_profile_id",
                "message": "X-BackendOS-Profile-ID must match [a-z0-9][a-z0-9_-]{0,47}.",
                "profile_id": raw or None,
            },
        )
    return raw


def normalize_provider_id(value: Any, *, allow_none: bool = True) -> Optional[str]:
    raw = str(value or "").strip().lower()
    if not raw and allow_none:
        return None
    if not _PROVIDER_ID_PATTERN.fullmatch(raw):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "invalid_electron_provider_id",
                "message": "X-BackendOS-Provider must match [a-z0-9][a-z0-9_-]{0,31}.",
                "provider": raw or None,
            },
        )
    return raw


def derive_profile_token(profile_id: Any, root_token: Any) -> str:
    """Derive one stable, profile-scoped key without persisting another secret."""

    normalized_profile_id = normalize_profile_id(profile_id, allow_none=False)
    secret = str(root_token or "").strip()
    if not secret:
        raise ValueError("root token is required to derive a profile token")
    digest = hmac.new(
        secret.encode("utf-8"),
        f"{PROFILE_TOKEN_PREFIX}:{normalized_profile_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{PROFILE_TOKEN_PREFIX}.{normalized_profile_id}.{digest}"


def profile_id_from_token(value: Any, root_token: Any) -> Optional[str]:
    """Return the profile encoded by a valid derived key, otherwise ``None``."""

    candidate = str(value or "").strip()
    match = _PROFILE_TOKEN_PATTERN.fullmatch(candidate)
    if not match:
        return None
    profile_id, supplied_digest = match.groups()
    try:
        expected = derive_profile_token(profile_id, root_token).rsplit(".", 1)[1]
    except (TypeError, ValueError):
        return None
    if not hmac.compare_digest(supplied_digest, expected):
        return None
    return profile_id


def request_route_selector(request: Request) -> tuple[Optional[str], Optional[str]]:
    """Read and validate the optional request-scoped profile/provider headers."""

    return (
        normalize_profile_id(request.headers.get(PROFILE_HEADER)),
        normalize_provider_id(request.headers.get(PROVIDER_HEADER)),
    )


def registered_tab_route(tab_id: int) -> Optional[dict[str, Any]]:
    """Return normalized ownership metadata for a registered tab."""

    from swarm_engine import swarm_engine as engine

    with engine.lock:
        tab = engine.tabs.get(int(tab_id))
        if tab is None:
            return None
        return {
            "tab_id": int(tab_id),
            "provider": str(getattr(tab, "provider", "") or "").strip().lower() or None,
            "registration_kind": getattr(tab, "registration_kind", None),
            "profile_id": str(
                getattr(tab, "profile_id", None) or DEFAULT_PROFILE_ID
            ).strip().lower(),
            "profile_name": getattr(tab, "profile_name", None),
            "status": str(getattr(tab, "status", "unknown") or "unknown").lower(),
            "busy": bool(getattr(tab, "current_task_payload", None)),
        }


def validate_tab_route(
    tab_id: int,
    *,
    profile_id: Optional[str] = None,
    provider: Optional[str] = None,
) -> dict[str, Any]:
    """Fail closed if an explicit request selector does not own ``tab_id``."""

    route = registered_tab_route(tab_id)
    if route is None:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "profile_route_tab_missing",
                "message": f"Requested worker tab {int(tab_id)} is not registered.",
                "tab_id": int(tab_id),
            },
        )
    if profile_id is not None and (
        route["registration_kind"] != "electron"
        or route["profile_id"] != profile_id
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "profile_route_conflict",
                "message": f"Worker tab {int(tab_id)} does not belong to Electron profile {profile_id}.",
                "profile_id": profile_id,
                "tab_id": int(tab_id),
                "actual_profile_id": route["profile_id"],
            },
        )
    if provider is not None and route["provider"] != provider:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "profile_provider_route_conflict",
                "message": f"Worker tab {int(tab_id)} does not belong to provider {provider}.",
                "provider": provider,
                "tab_id": int(tab_id),
                "actual_provider": route["provider"],
            },
        )
    return route


__all__ = [
    "DEFAULT_PROFILE_ID",
    "PROFILE_HEADER",
    "PROVIDER_HEADER",
    "PROFILE_TOKEN_PREFIX",
    "derive_profile_token",
    "profile_id_from_token",
    "normalize_profile_id",
    "normalize_provider_id",
    "request_route_selector",
    "registered_tab_route",
    "validate_tab_route",
]
