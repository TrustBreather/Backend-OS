"""Injected services used by provider-host drivers.

Host drivers own physical browser/worker routing and lifecycle.  They should
not import the legacy ``openai_bridge`` compatibility module directly because
that reverses the intended dependency direction.  This module defines the
narrow host-facing contract and keeps the legacy adapter at the composition
boundary while BackendOS state is migrated behind stable services over time.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Protocol, Sequence


class ManualClientQuarantined(RuntimeError):
    """A manually attached Extension Client is fenced after stream failure."""

    def __init__(self, tab_id: int):
        self.tab_id = int(tab_id)
        super().__init__(f"Manual Client tab {self.tab_id} is quarantined")


class HostServices(Protocol):
    """State/lifecycle capabilities consumed by host implementations."""

    def get_settings(self) -> Mapping[str, Any]: ...

    @property
    def bridge_worker_role(self) -> str: ...

    def get_extension_cached_tab_id(self) -> Optional[int]: ...

    def set_extension_cached_tab_id(self, tab_id: Optional[int]) -> None: ...

    def is_tab_retiring(self, tab_id: int) -> bool: ...

    def activate_extension_rotation(self, old_tab_id: int, new_tab_id: int) -> None: ...

    def fence_tab_rotation(self, old_tab_id: int, new_tab_id: int) -> None: ...

    def reset_tab_prompt_contract_state(self, tab_id: int) -> None: ...

    def release_replaced_electron_stream_timeout_fence(
        self, tab_id: int, registration_id: str
    ) -> bool: ...

    async def find_registered_manual_client_tab_id(self, client: Any) -> Optional[int]: ...

    def manual_client_quarantined_detail(self, tab_id: int) -> dict[str, Any]: ...

    def restore_active_delegation_route(self) -> Optional[int]: ...

    def is_primary_bridge_role(self, role: Any) -> bool: ...

    def has_active_hijacked_session(self, tab_id: int) -> bool: ...

    def is_registered_manual_client(self, worker: dict[str, Any]) -> bool: ...

    def quarantined_manual_client_tab_id(
        self, workers: Sequence[dict[str, Any]]
    ) -> Optional[int]: ...

    def is_idle_bridge_worker(self, worker: dict[str, Any]) -> bool: ...

    def auto_provision_lock(self) -> Any: ...


class OpenAIBridgeHostServices:
    """Compatibility adapter for state still owned by ``openai_bridge``.

    Imports are intentionally lazy: ``openai_bridge`` itself exposes host
    compatibility entrypoints and can therefore participate in the application
    composition without creating a module-import cycle.
    """

    @staticmethod
    def _bridge() -> Any:
        import openai_bridge

        return openai_bridge

    def get_settings(self) -> Mapping[str, Any]:
        return self._bridge().get_bridge_settings()

    @property
    def bridge_worker_role(self) -> str:
        return str(self._bridge().BRIDGE_WORKER_ROLE)

    def get_extension_cached_tab_id(self) -> Optional[int]:
        value = self._bridge().cached_tab_id
        return int(value) if value is not None else None

    def set_extension_cached_tab_id(self, tab_id: Optional[int]) -> None:
        self._bridge().set_cached_tab_id(tab_id)

    def is_tab_retiring(self, tab_id: int) -> bool:
        return int(tab_id) in self._bridge().retiring_tab_ids

    def activate_extension_rotation(self, old_tab_id: int, new_tab_id: int) -> None:
        self._bridge().activate_tab_rotation(old_tab_id, new_tab_id)

    def fence_tab_rotation(self, old_tab_id: int, new_tab_id: int) -> None:
        self._bridge().fence_tab_rotation(old_tab_id, new_tab_id)

    def reset_tab_prompt_contract_state(self, tab_id: int) -> None:
        self._bridge().reset_tab_prompt_contract_state(tab_id)

    def release_replaced_electron_stream_timeout_fence(
        self, tab_id: int, registration_id: str
    ) -> bool:
        return self._bridge().release_replaced_electron_stream_timeout_fence(
            tab_id, registration_id
        )

    async def find_registered_manual_client_tab_id(self, client: Any) -> Optional[int]:
        bridge = self._bridge()
        try:
            return await bridge.find_registered_manual_client_tab_id(client)
        except bridge.ManualClientQuarantined as exc:
            raise ManualClientQuarantined(exc.tab_id) from exc

    def manual_client_quarantined_detail(self, tab_id: int) -> dict[str, Any]:
        return dict(self._bridge().manual_client_quarantined_detail(tab_id))

    def restore_active_delegation_route(self) -> Optional[int]:
        return self._bridge()._restore_active_hijacks_from_engine()

    def is_primary_bridge_role(self, role: Any) -> bool:
        return str(role or "").strip().lower() in self._bridge().PRIMARY_BRIDGE_ROLES

    def has_active_hijacked_session(self, tab_id: int) -> bool:
        return self._bridge().get_active_hijacked_session(tab_id) is not None

    def is_registered_manual_client(self, worker: dict[str, Any]) -> bool:
        return bool(self._bridge().is_registered_manual_client(worker))

    def quarantined_manual_client_tab_id(
        self, workers: Sequence[dict[str, Any]]
    ) -> Optional[int]:
        return self._bridge()._quarantined_manual_client_tab_id(list(workers))

    def is_idle_bridge_worker(self, worker: dict[str, Any]) -> bool:
        return bool(self._bridge().is_idle_bridge_worker(worker))

    def auto_provision_lock(self) -> Any:
        return self._bridge()._get_auto_provision_lock()


_DEFAULT_HOST_SERVICES = OpenAIBridgeHostServices()


def get_default_host_services() -> HostServices:
    """Return the process-wide compatibility implementation for host drivers."""

    return _DEFAULT_HOST_SERVICES


__all__ = [
    "HostServices",
    "ManualClientQuarantined",
    "OpenAIBridgeHostServices",
    "get_default_host_services",
]
