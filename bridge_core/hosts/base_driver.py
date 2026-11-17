"""Stable provider-host boundary for BackendOS routing and physical lifecycle."""

from abc import ABC, abstractmethod
from typing import Any, Optional


class HostDriverOperationUnsupported(RuntimeError):
    """Raised when a host control has no normalized cross-host contract yet."""


class BaseProviderHostDriver(ABC):
    """Minimal host-driver contract.

    Queue persistence, idempotency, and external task lifecycle remain
    authoritative in ``SwarmEngine`` and ``KernelDispatcher``. Host drivers own
    only host-specific routing and physical browser/worker lifecycle.
    """

    name = "base"

    @abstractmethod
    async def resolve_target_tab(
        self,
        client: Any,
        *,
        require_stream_sync: bool = False,
        preferred_provider: Optional[str] = None,
        preferred_worker_tab_id: Optional[int] = None,
        requested_profile_id: Optional[str] = None,
    ) -> int:
        """Resolve the authoritative browser/worker tab for one request."""

    @abstractmethod
    def owns_registration_kind(self, registration_kind: Optional[str]) -> bool:
        """Return whether one registered tab belongs to this host driver."""

    def owns_registered_tab(self, tab_id: int) -> bool:
        """Return whether an existing registry entry is physically owned here."""

        from swarm_engine import swarm_engine as engine

        normalized_tab_id = int(tab_id)
        with engine.lock:
            tab = engine.tabs.get(normalized_tab_id)
            if tab is None:
                return False
            return self.owns_registration_kind(
                getattr(tab, "registration_kind", None)
            )

    def on_registration_transition(
        self,
        *,
        tab_id: int,
        registration_kind: Optional[str],
        registration_id: Optional[str],
        previous_registration_kind: Optional[str],
        previous_registration_id: Optional[str],
        provider: Optional[str] = None,
        profile_id: Optional[str] = None,
    ) -> None:
        """Handle host-specific registration lifecycle without changing base state."""

        del (
            tab_id,
            registration_kind,
            registration_id,
            previous_registration_kind,
            previous_registration_id,
            provider,
            profile_id,
        )

    def on_unregistration(
        self,
        *,
        tab_id: int,
        registration_kind: Optional[str],
        registration_id: Optional[str],
        provider: Optional[str] = None,
        profile_id: Optional[str] = None,
    ) -> None:
        """Handle host-specific state after a registered tab is removed."""

        del tab_id, registration_kind, registration_id, provider, profile_id

    async def enqueue_task(self, **_kwargs: Any) -> Any:
        raise HostDriverOperationUnsupported(
            "enqueue_task remains owned by KernelDispatcher/SwarmEngine"
        )

    async def provision_worker(
        self,
        client: Any,
        *,
        role: str,
        enable_stream_sync: bool,
        provider: Optional[str],
        tab_id: Optional[int] = None,
    ) -> Optional[int]:
        del client, role, enable_stream_sync, provider, tab_id
        raise HostDriverOperationUnsupported(
            f"worker provisioning is not normalized for host driver {self.name}"
        )

    def invalidate_route(
        self,
        *,
        tab_id: int,
        provider: Optional[str] = None,
    ) -> None:
        """Forget host-local optimistic routing state for a missing tab."""

        del tab_id, provider

    @abstractmethod
    def activate_replacement_route(
        self,
        *,
        old_tab_id: int,
        new_tab_id: int,
        provider: Optional[str] = None,
    ) -> None:
        """Promote a context-rotation replacement inside this host only."""

    async def recover_missing_target(
        self,
        client: Any,
        *,
        failed_tab_id: int,
        require_stream_sync: bool = False,
        preferred_provider: Optional[str] = None,
        preferred_worker_tab_id: Optional[int] = None,
        requested_profile_id: Optional[str] = None,
    ) -> Optional[int]:
        """Resolve a replacement after an authoritative enqueue reports 404.

        New independent route selection and replacement selection share the
        host's policy, but the host gets a chance to invalidate any optimistic
        cache first.  Extension overrides this method to preserve its legacy
        manual-Client/auto-provision fallback semantics exactly.
        """

        self.invalidate_route(tab_id=failed_tab_id, provider=preferred_provider)
        return await self.resolve_target_tab(
            client,
            require_stream_sync=require_stream_sync,
            preferred_provider=preferred_provider,
            preferred_worker_tab_id=preferred_worker_tab_id,
            requested_profile_id=requested_profile_id,
        )

    async def retire_worker(
        self,
        *,
        tab_id: int,
        replacement_tab_id: Optional[int] = None,
        reason: str,
    ) -> Any:
        del tab_id, replacement_tab_id, reason
        raise HostDriverOperationUnsupported(
            f"worker retirement is not normalized for host driver {self.name}"
        )

    async def cancel_task(
        self,
        *,
        tab_id: int,
        task_id: str,
        provider: Optional[str] = None,
    ) -> Any:
        del tab_id, task_id, provider
        raise HostDriverOperationUnsupported(
            f"cancel_task is not normalized for host driver {self.name}"
        )

    async def get_models(
        self,
        *,
        tab_id: Optional[int] = None,
        provider: Optional[str] = None,
    ) -> Any:
        del tab_id, provider
        raise HostDriverOperationUnsupported(
            f"get_models is not normalized for host driver {self.name}"
        )

    async def reset_session(
        self,
        *,
        tab_id: int,
        provider: Optional[str] = None,
        reason: str = "reset_session",
    ) -> Any:
        del tab_id, provider, reason
        raise HostDriverOperationUnsupported(
            f"reset_session is not normalized for host driver {self.name}"
        )
