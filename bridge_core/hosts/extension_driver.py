"""Extension-backed provider-host routing policy."""

import json
import os
import time
from typing import Any, Mapping, Optional

from fastapi import HTTPException

from bridge_core.auth import get_app_token
from bridge_core.hosts.base_driver import BaseProviderHostDriver
from bridge_core.logger import log_to_file


async def _provision_via_extension_sse(
    client: Any,
    *,
    role: str,
    enable_stream_sync: bool,
    provider: Optional[str],
) -> Optional[int]:
    """Request one physical Extension tab through the historical SSE contract.

    This transport primitive intentionally lives in the Extension driver. Core
    callers select a HostDriver first; they do not know the Extension endpoint
    or its timeout/error contract.
    """

    try:
        payload = {"role": role, "enable_stream_sync": enable_stream_sync}
        if provider:
            payload["provider"] = provider

        response = await client.post(
            "/swarm/tabs/provision",
            json=payload,
            headers={"Authorization": f"Bearer {get_app_token()}"},
            timeout=35.0,
        )
        if response.status_code == 200:
            tab_id = response.json().get("tab_id")
            log_to_file(
                f"[Bridge] Auto-provisioned new Extension tab: {tab_id} "
                f"(role={role}, stream_sync={bool(enable_stream_sync)})"
            )
            return tab_id

        log_to_file(
            f"[Bridge] Extension provision failed: HTTP {response.status_code} - "
            f"{response.text[:100]}"
        )
        raise HTTPException(
            status_code=response.status_code,
            detail=(
                f"Provision failed: HTTP {response.status_code} - "
                f"{response.text[:100]}"
            ),
        )
    except HTTPException:
        raise
    except Exception as exc:
        log_to_file(f"[Bridge] Extension provision error: {exc}")
        raise HTTPException(
            status_code=500,
            detail=f"Provision error: {exc}",
        ) from exc


class ExtensionHostDriver(BaseProviderHostDriver):
    """Preserve the historical Client/Extension route and auto-provision policy."""

    name = "extension"

    def __init__(self, *, settings: Optional[Mapping[str, Any]] = None) -> None:
        self._settings = dict(settings or {})

    def _settings_snapshot(self) -> Mapping[str, Any]:
        if self._settings:
            return self._settings
        import openai_bridge as bridge

        return bridge.get_bridge_settings()

    def owns_registration_kind(self, registration_kind: Optional[str]) -> bool:
        """Extension owns every historical registration except Electron-managed tabs."""

        return str(registration_kind or "").strip().lower() != "electron"

    async def provision_worker(
        self,
        client: Any,
        *,
        role: str,
        enable_stream_sync: bool,
        provider: Optional[str],
        tab_id: Optional[int] = None,
    ) -> Optional[int]:
        """Provision through the Extension-owned SSE transport."""

        if tab_id is not None:
            raise HTTPException(
                status_code=400,
                detail="Extension provisioning does not accept caller-assigned tab IDs.",
            )

        return await _provision_via_extension_sse(
            client,
            role=role,
            enable_stream_sync=enable_stream_sync,
            provider=provider,
        )

    def invalidate_route(
        self,
        *,
        tab_id: int,
        provider: Optional[str] = None,
    ) -> None:
        """Invalidate only the historical Extension primary-route cache."""

        del provider
        import openai_bridge as bridge

        normalized_tab_id = int(tab_id)
        if bridge.cached_tab_id == normalized_tab_id:
            bridge.set_cached_tab_id(None)

    def activate_replacement_route(
        self,
        *,
        old_tab_id: int,
        new_tab_id: int,
        provider: Optional[str] = None,
    ) -> None:
        """Promote only the historical Extension blind-route cache."""

        del provider
        import openai_bridge as bridge

        bridge.activate_tab_rotation(old_tab_id, new_tab_id)

    async def recover_missing_target(
        self,
        client: Any,
        *,
        failed_tab_id: int,
        require_stream_sync: bool = False,
        preferred_provider: Optional[str] = None,
    ) -> Optional[int]:
        """Preserve the legacy Extension 404 recovery contract behind the driver.

        A manual Client that reconnects between route selection and enqueue wins
        even when auto-provision is disabled.  A quarantined Client fails
        closed.  Auto-provision remains the final Extension-only fallback.
        """

        del require_stream_sync
        import openai_bridge as bridge

        settings = self._settings_snapshot()
        self.invalidate_route(tab_id=failed_tab_id, provider=preferred_provider)
        try:
            manual_tab_id = await bridge.find_registered_manual_client_tab_id(client)
        except bridge.ManualClientQuarantined as exc:
            raise HTTPException(
                status_code=503,
                detail=bridge.manual_client_quarantined_detail(exc.tab_id),
            ) from exc

        if manual_tab_id is not None:
            bridge.set_cached_tab_id(manual_tab_id)
            return int(manual_tab_id)

        if not settings.get("auto_provision_on_missing", False):
            return None

        new_tab_id = await self.provision_worker(
            client,
            role=bridge.BRIDGE_WORKER_ROLE,
            enable_stream_sync=True,
            provider=preferred_provider or settings.get("preferred_provider", "deepseek"),
        )
        if new_tab_id:
            bridge.set_cached_tab_id(new_tab_id)
            return int(new_tab_id)

        raise HTTPException(
            status_code=503,
            detail={
                "code": "no_worker",
                "message": "No worker available and auto-provision failed. Is Extension connected?",
            },
        )

    async def retire_worker(
        self,
        *,
        tab_id: int,
        replacement_tab_id: Optional[int] = None,
        reason: str,
    ) -> dict[str, Any]:
        """Persist and deliver the historical durable Extension RETIRE command."""

        import swarm_engine
        from swarm import endpoints

        old_tab_id = int(tab_id)
        replacement = (
            int(replacement_tab_id) if replacement_tab_id is not None else None
        )
        if replacement is not None and replacement == old_tab_id:
            raise HTTPException(
                status_code=400,
                detail="Old and replacement tab IDs must differ.",
            )

        message = swarm_engine.swarm_engine.schedule_tab_retirement(
            old_tab_id=old_tab_id,
            replacement_tab_id=replacement,
            reason=reason,
        )
        delivered = 0
        for queue in list(endpoints.provisioning_queues.values()):
            await queue.put({"event": "RETIRE", "data": json.dumps(message)})
            delivered += 1

        endpoints.logger.info(
            "SWARM: RETIRE command queued old_tab=%s replacement_tab=%s connections=%s",
            old_tab_id,
            replacement,
            delivered,
        )
        return {"status": "queued", "delivered": delivered, **message}

    async def resolve_target_tab(
        self,
        client: Any,
        *,
        require_stream_sync: bool = False,
        preferred_provider: Optional[str] = None,
    ) -> int:
        # Imported lazily to share the existing routing state without creating
        # an import cycle while openai_bridge exposes the compatibility wrapper.
        import openai_bridge as bridge

        settings = self._settings_snapshot()

        if bridge.cached_tab_id is None:
            restored_hub_tab_id = bridge._restore_active_hijacks_from_engine()
            if restored_hub_tab_id is not None:
                bridge.set_cached_tab_id(restored_hub_tab_id)

        async def get_cached_if_registered() -> Optional[int]:
            if bridge.cached_tab_id is None:
                return None
            if bridge.cached_tab_id in bridge.retiring_tab_ids:
                return None
            try:
                from swarm_engine import swarm_engine as engine

                with engine.lock:
                    cached_owner = engine.tabs.get(int(bridge.cached_tab_id))
                    if cached_owner is not None and not self.owns_registration_kind(
                        getattr(cached_owner, "registration_kind", None)
                    ):
                        bridge.set_cached_tab_id(None)
                        return None
            except Exception as err:
                bridge.log_to_file(
                    f"[Bridge] Cached Extension route ownership check failed for Tab "
                    f"{bridge.cached_tab_id}: {err}"
                )
            if not require_stream_sync:
                return bridge.cached_tab_id

            try:
                from swarm_engine import swarm_engine as engine

                perf_trace = os.getenv("BRIDGE_PERF_TRACE", "").strip().lower() in {
                    "1", "true", "yes", "on",
                }
                route_lock_started = time.perf_counter() if perf_trace else 0.0
                with engine.lock:
                    cached_worker = engine.tabs.get(int(bridge.cached_tab_id))
                    cached_role = (
                        str(cached_worker.role).strip().lower()
                        if cached_worker
                        else ""
                    )
                    if cached_worker and (
                        cached_role in bridge.PRIMARY_BRIDGE_ROLES
                        or bridge.get_active_hijacked_session(bridge.cached_tab_id) is not None
                    ):
                        if route_lock_started:
                            bridge.log_to_file(
                                f"[Bridge][PERF] cached route tab={bridge.cached_tab_id} "
                                f"lock_ms={(time.perf_counter() - route_lock_started) * 1000:.1f}"
                            )
                        return bridge.cached_tab_id
                if route_lock_started:
                    bridge.log_to_file(
                        f"[Bridge][PERF] cached route tab={bridge.cached_tab_id} "
                        f"lock_ms={(time.perf_counter() - route_lock_started) * 1000:.1f} "
                        "result=invalid"
                    )
            except Exception as err:
                bridge.log_to_file(
                    f"[Bridge] Cached worker registration check failed for Tab "
                    f"{bridge.cached_tab_id}: {err}"
                )

            bridge.set_cached_tab_id(None)
            return None

        async def find_primary_route() -> tuple[Optional[dict], list]:
            res = await client.get(
                "/swarm/workers",
                headers={"Authorization": f"Bearer {bridge.get_app_token()}"},
            )
            res.raise_for_status()
            workers = res.json().get("workers", [])
            owned_workers = [
                worker
                for worker in workers
                if self.owns_registration_kind(worker.get("registration_kind"))
            ]
            manual_client = next(
                (
                    worker
                    for worker in owned_workers
                    if bridge.is_registered_manual_client(worker)
                ),
                None,
            )
            if manual_client:
                return manual_client, owned_workers
            quarantined_tab_id = bridge._quarantined_manual_client_tab_id(
                owned_workers
            )
            if quarantined_tab_id is not None:
                raise bridge.ManualClientQuarantined(quarantined_tab_id)
            bridge_worker = next(
                (
                    worker for worker in owned_workers
                    if bridge.is_idle_bridge_worker(worker)
                ),
                None,
            )
            return bridge_worker, owned_workers

        cached = await get_cached_if_registered()
        if cached is not None:
            return cached

        try:
            bridge_worker, workers = await find_primary_route()
            if bridge_worker:
                tab_id = bridge_worker.get("tab_id")
                role = bridge_worker.get("role")
                registration_kind = bridge_worker.get("registration_kind")
                if registration_kind == "client":
                    bridge.log_to_file(
                        f"[Bridge] Found registered manual Client Tab: {tab_id} "
                        f"(Role: {role})"
                    )
                else:
                    bridge.log_to_file(
                        f"[Bridge] Found new idle bridge Tab: {tab_id} (Role: {role})"
                    )
                bridge.set_cached_tab_id(tab_id)
                return tab_id

            bridge_settings = settings
            if bridge_settings.get("auto_provision_on_missing", False):
                async with bridge._get_auto_provision_lock():
                    cached = await get_cached_if_registered()
                    if cached is not None:
                        return cached

                    bridge_worker, workers = await find_primary_route()
                    if bridge_worker:
                        tab_id = bridge_worker.get("tab_id")
                        role = bridge_worker.get("role")
                        bridge.log_to_file(
                            f"[Bridge] Reusing bridge Tab {tab_id} after "
                            f"auto-provision lock (Role: {role})"
                        )
                        bridge.set_cached_tab_id(tab_id)
                        return tab_id

                    if workers:
                        bridge.log_to_file(
                            "[Bridge] No idle bridge worker. auto_provision_on_missing=ON; provisioning bridge tab."
                        )
                    else:
                        bridge.log_to_file(
                            "[Bridge] No workers registered. auto_provision_on_missing=ON; provisioning bridge tab."
                        )

                    new_tab_id = await self.provision_worker(
                        client,
                        role=bridge.BRIDGE_WORKER_ROLE,
                        enable_stream_sync=True,
                        provider=bridge_settings.get("preferred_provider", "deepseek"),
                    )
                    if new_tab_id:
                        bridge.set_cached_tab_id(new_tab_id)
                        return new_tab_id
                    bridge.log_to_file("[Bridge] Auto-provision failed (Extension offline?).")
                    raise HTTPException(
                        status_code=500,
                        detail="Auto-provision failed. Extension offline?",
                    )

        except bridge.ManualClientQuarantined as exc:
            raise HTTPException(
                status_code=503,
                detail=bridge.manual_client_quarantined_detail(exc.tab_id),
            ) from exc
        except HTTPException:
            raise
        except Exception as err:
            bridge.log_to_file(
                f"[Bridge] Failed to fetch workers: {err}. Using cached Tab ID: {bridge.cached_tab_id}"
            )

        if bridge.cached_tab_id is None:
            raise HTTPException(
                status_code=503,
                detail="No bridge worker available and auto-provision is disabled/failed.",
            )
        return bridge.cached_tab_id
