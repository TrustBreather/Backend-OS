"""Provider-host driver selection with lazy Electron loading."""

import os
from typing import Any, Mapping, Optional

from fastapi import HTTPException

from bridge_core.hosts.services import HostServices, get_default_host_services


_TRUE_ENV_VALUES = {"1", "true", "yes", "on"}


def _electron_runtime_route_allowed() -> bool:
    """Return whether this BackendOS launch opted into the Electron runtime.

    The standard launchers always export BACKENDOS_ELECTRON_AUTO_START.
    When they explicitly opt out, stale persisted dashboard settings must not
    route new work into an Electron host that the launcher intentionally did
    not start. Direct/internal callers that do not define the environment
    variable preserve the historical settings-only contract.
    """

    raw = os.getenv("BACKENDOS_ELECTRON_AUTO_START")
    if raw is None:
        return True
    return raw.strip().lower() in _TRUE_ENV_VALUES


def get_host_driver(
    route_mode: str = "extension",
    *,
    settings: Optional[Mapping[str, Any]] = None,
    services: Optional[HostServices] = None,
):
    """Return the route driver without importing Electron code on Extension mode."""

    normalized = str(route_mode or "extension").strip().lower()
    host_services = services or get_default_host_services()
    if normalized == "dual_shadow":
        raise HTTPException(
            status_code=400,
            detail={
                "code": "electron_dual_shadow_unsupported",
                "message": "dual_shadow is reserved and is not implemented; choose extension or electron.",
            },
        )
    if normalized == "electron":
        from bridge_core.hosts.electron_driver import ElectronHostDriver

        return ElectronHostDriver(settings=settings, services=host_services)

    # Preserve the historical contract: every non-Electron route value falls
    # back to the Extension path. Settings normalization already constrains
    # persisted values, while this keeps direct/internal callers compatible.
    from bridge_core.hosts.extension_driver import ExtensionHostDriver

    return ExtensionHostDriver(settings=settings, services=host_services)


def get_route_mode_for_settings(settings: Mapping[str, Any]) -> str:
    """Return the effective route mode without importing a host implementation."""

    if not _electron_runtime_route_allowed():
        return "extension"
    electron_enabled = bool(settings.get("electron_browser_host_enabled", False))
    configured_route_mode = str(
        settings.get("electron_provider_mode", "extension")
    ).strip().lower()
    return configured_route_mode if electron_enabled else "extension"


def get_host_driver_for_settings(
    settings: Mapping[str, Any],
    *,
    services: Optional[HostServices] = None,
):
    """Resolve the active host driver from normalized bridge settings."""

    return get_host_driver(
        get_route_mode_for_settings(settings),
        settings=settings,
        services=services,
    )


def get_route_mode_for_registration_kind(registration_kind: Any) -> str:
    """Map persisted tab ownership to the stable host route name."""

    normalized = str(registration_kind or "").strip().lower()
    return "electron" if normalized == "electron" else "extension"


def get_host_driver_for_registration_kind(
    registration_kind: Any,
    *,
    settings: Optional[Mapping[str, Any]] = None,
    services: Optional[HostServices] = None,
):
    """Map a tab registration kind to its owning host driver."""

    return get_host_driver(
        get_route_mode_for_registration_kind(registration_kind),
        settings=settings,
        services=services,
    )


def get_route_mode_for_tab_or_settings(
    tab_id: Optional[int],
    *,
    settings: Mapping[str, Any],
) -> str:
    """Prefer an existing tab's persisted owner; use settings only for new work."""

    if tab_id is not None:
        from swarm_engine import swarm_engine as engine

        normalized_tab_id = int(tab_id)
        with engine.lock:
            tab = engine.tabs.get(normalized_tab_id)
            if tab is not None:
                return get_route_mode_for_registration_kind(
                    getattr(tab, "registration_kind", None)
                )
    return get_route_mode_for_settings(settings)


def get_host_driver_for_tab(
    tab_id: int,
    *,
    settings: Optional[Mapping[str, Any]] = None,
    services: Optional[HostServices] = None,
):
    """Resolve physical lifecycle ownership from the registered tab itself."""

    from swarm_engine import swarm_engine as engine

    normalized_tab_id = int(tab_id)
    with engine.lock:
        tab = engine.tabs.get(normalized_tab_id)
        if tab is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "code": "host_tab_not_registered",
                    "message": f"Tab {normalized_tab_id} is not registered.",
                    "tab_id": normalized_tab_id,
                },
            )
        registration_kind = getattr(tab, "registration_kind", None)
    return get_host_driver_for_registration_kind(
        registration_kind,
        settings=settings,
        services=services,
    )


__all__ = [
    "get_host_driver",
    "get_host_driver_for_settings",
    "get_host_driver_for_registration_kind",
    "get_host_driver_for_tab",
    "get_route_mode_for_registration_kind",
    "get_route_mode_for_tab_or_settings",
    "get_route_mode_for_settings",
]
