"""Electron managed-provider host routing policy."""

import asyncio
import os
import re
import time
from typing import Any, Mapping, Optional
from urllib.parse import quote, urlparse

import httpx
from fastapi import HTTPException

from bridge_core.auth import get_app_token
from bridge_core.hosts.base_driver import BaseProviderHostDriver
from bridge_core.hosts.services import HostServices, get_default_host_services
from bridge_core.logger import log_to_file
from bridge_core.profile_routing import DEFAULT_PROFILE_ID, normalize_profile_id


_ELECTRON_ROUTE_CACHE: dict[str, int] = {}


def reset_electron_route_cache(
    *,
    provider: Optional[str] = None,
    tab_id: Optional[int] = None,
) -> None:
    """Clear only Electron-owned optimistic routes.

    The legacy Extension route keeps using ``openai_bridge.cached_tab_id``.
    Keeping this cache private prevents a runtime host toggle from leaking an
    Electron worker into the historical Extension fast path.
    """

    if provider is not None:
        _ELECTRON_ROUTE_CACHE.pop(str(provider).strip().lower(), None)
        return
    if tab_id is not None:
        normalized_tab_id = int(tab_id)
        for cached_provider, cached_tab_id in list(_ELECTRON_ROUTE_CACHE.items()):
            if cached_tab_id == normalized_tab_id:
                _ELECTRON_ROUTE_CACHE.pop(cached_provider, None)
        return
    _ELECTRON_ROUTE_CACHE.clear()


class ElectronHostDriver(BaseProviderHostDriver):
    """Resolve Electron provider workers without crossing provider lifecycles.

    An explicitly selected, live worker with an active task remains a valid
    FIFO queue target.  Other discovery paths stay idle-only so an ordinary
    request is never silently assigned to an unrelated busy provider tab.
    """

    name = "electron"

    def __init__(
        self,
        *,
        settings: Optional[Mapping[str, Any]] = None,
        services: Optional[HostServices] = None,
    ) -> None:
        self._settings = dict(settings or {})
        self._services = services or get_default_host_services()

    def _settings_snapshot(self) -> Mapping[str, Any]:
        if self._settings:
            return self._settings
        from bridge_core.settings_manager import get_bridge_settings

        return get_bridge_settings()

    def _reconcile_preferred_worker_state(
        self,
        *,
        provider: str,
        stale_tab_id: Optional[int],
        replacement_tab_id: int,
        requested_profile_id: Optional[str],
    ) -> None:
        """Persist a replacement only for the global/default Electron route.

        A provider tab can be recreated with a new numeric ID after the user
        closes its browser view. The old preferred ID is then stale state, not
        a request to fail forever. Profile-scoped requests keep their own
        route and must not overwrite the global/default preference.
        """

        if requested_profile_id is not None:
            return
        settings = self._settings_snapshot()

        def is_live_provider_tab(tab_id: Optional[int]) -> bool:
            if tab_id is None:
                return False
            try:
                from swarm_engine import swarm_engine as engine

                with engine.lock:
                    tab = engine.tabs.get(int(tab_id))
                    return bool(
                        tab is not None
                        and getattr(tab, "registration_kind", None) == "electron"
                        and str(getattr(tab, "provider", "") or "").strip().lower() == provider
                        and str(getattr(tab, "status", "unknown") or "unknown").lower() == "idle"
                        and not getattr(tab, "current_task_payload", None)
                        and not self._services.is_tab_retiring(int(tab_id))
                    )
            except Exception:
                return False

        try:
            preferred_id = int(settings.get("preferred_provider_worker_tab_id"))
        except (TypeError, ValueError):
            preferred_id = None
        worker_ids = dict(settings.get("electron_provider_worker_ids") or {})
        changed = False
        settings_patch: dict[str, Any] = {}
        preferred_provider = str(settings.get("preferred_provider") or "").strip().lower()
        if (
            preferred_provider == provider
            and preferred_id != int(replacement_tab_id)
            and (
                preferred_id is None
                or preferred_id == stale_tab_id
                or not is_live_provider_tab(preferred_id)
            )
        ):
            settings_patch["preferred_provider_worker_tab_id"] = int(replacement_tab_id)
            changed = True
        mapped_id = worker_ids.get(provider)
        if (
            mapped_id != int(replacement_tab_id)
            and (
                mapped_id is None
                or mapped_id == stale_tab_id
                or not is_live_provider_tab(mapped_id)
            )
        ):
            worker_ids[provider] = int(replacement_tab_id)
            settings_patch["electron_provider_worker_ids"] = worker_ids
            changed = True
        if not changed:
            return

        try:
            from bridge_core.settings_manager import save_bridge_settings

            save_bridge_settings(settings_patch)
            log_to_file(
                f"[Bridge] Reconciled stale Electron preferred route "
                f"provider={provider} {stale_tab_id}->{replacement_tab_id}."
            )
        except Exception as exc:
            # Route recovery remains valid for this request even if persistence
            # is temporarily unavailable. The next registration/request can
            # retry reconciliation.
            log_to_file(
                f"[Bridge] Failed to persist Electron route reconciliation "
                f"provider={provider} replacement={replacement_tab_id}: {exc}"
            )

    @staticmethod
    def _normalize_provider_id(provider: Optional[str]) -> str:
        """Validate provider identity without owning Electron's provider catalog."""

        selected_provider = str(provider or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9_-]{1,32}", selected_provider):
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "unsupported_electron_provider",
                    "message": "Electron provider id must match [a-z0-9_-]{1,32}.",
                    "provider": selected_provider or None,
                },
            )
        return selected_provider

    def _host_base_url(self) -> str:
        settings = self._settings_snapshot()
        base_url = str(
            settings.get("electron_browser_host_url") or "http://127.0.0.1:3220"
        ).strip().rstrip("/")
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or parsed.hostname not in {
            "127.0.0.1",
            "localhost",
            "::1",
        }:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "electron_host_url_not_loopback",
                    "message": "Electron host control API must use a loopback URL.",
                },
            )
        return base_url

    @staticmethod
    def _host_token() -> str:
        token = str(os.getenv("BACKENDOS_ELECTRON_HOST_TOKEN") or "").strip()
        if not token:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "electron_host_token_missing",
                    "message": "BACKENDOS_ELECTRON_HOST_TOKEN is required for Electron lifecycle control.",
                },
            )
        return token

    async def _control_request(
        self,
        method: str,
        path: str,
        *,
        payload: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._host_token()}"}
        try:
            async with httpx.AsyncClient(
                base_url=self._host_base_url(),
                headers=headers,
                timeout=15.0,
            ) as client:
                response = await client.request(method, path, json=payload)
        except HTTPException:
            raise
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "electron_host_unavailable",
                    "message": f"Electron host lifecycle API is unavailable: {type(exc).__name__}",
                },
            ) from exc

        try:
            body = response.json()
        except ValueError:
            body = {"error": "invalid_host_response"}
        if response.status_code >= 400:
            code = body.get("error") if isinstance(body, dict) else None
            raise HTTPException(
                status_code=response.status_code,
                detail={
                    "code": str(code or "electron_host_control_failed"),
                    "message": (
                        str(body.get("message") or code or "Electron host control failed")
                        if isinstance(body, dict)
                        else "Electron host control failed"
                    ),
                },
            )
        if not isinstance(body, dict):
            raise HTTPException(
                status_code=502,
                detail={
                    "code": "invalid_electron_host_response",
                    "message": "Electron host returned a non-object lifecycle response.",
                },
            )
        return body

    def owns_registration_kind(self, registration_kind: Optional[str]) -> bool:
        """Electron owns only registrations explicitly created by its host."""

        return str(registration_kind or "").strip().lower() == "electron"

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
        selected_provider = str(provider or "").strip().lower()
        normalized_profile_id = normalize_profile_id(profile_id)
        if (
            registration_kind == "electron"
            and selected_provider
            and normalized_profile_id in {None, DEFAULT_PROFILE_ID}
        ):
            self._reconcile_preferred_worker_state(
                provider=selected_provider,
                stale_tab_id=None,
                replacement_tab_id=int(tab_id),
                requested_profile_id=None,
            )
        if (
            registration_kind != "electron"
            or previous_registration_kind != "electron"
            or not previous_registration_id
            or not registration_id
            or str(previous_registration_id) == str(registration_id)
        ):
            return

        from swarm_engine import swarm_engine as engine

        # Registration hooks run after register_tab returns. Another request
        # may have replaced this incarnation before its hook is invoked, so
        # every cleanup and prompt-cache reset must share the ownership lock.
        with engine.lock:
            tab = engine.tabs.get(int(tab_id))
            if (
                tab is None
                or getattr(tab, "registration_kind", None) != "electron"
                or getattr(tab, "registration_id", None) != str(registration_id)
            ):
                return

            self._services.reset_tab_prompt_contract_state(tab_id)
            log_to_file(
                f"[Bridge] Reset prompt contract cache for Electron Tab {int(tab_id)} new incarnation."
            )

            try:
                tab = engine.tabs.get(int(tab_id))
                if tab and getattr(tab, "current_task_payload", None) is not None:
                    stuck_task_id = tab.current_task_payload.get("task_id")
                    tab.current_task_payload = None
                    if hasattr(engine, "_forget_external_job_no_lock"):
                        engine._forget_external_job_no_lock(stuck_task_id)
                    log_to_file(
                        f"[Bridge] Cleared orphaned task {stuck_task_id} on Electron Tab {int(tab_id)} new incarnation."
                    )
                if hasattr(engine, "pending_injections") and int(tab_id) in engine.pending_injections:
                    pending = engine.pending_injections[int(tab_id)]
                    orphans = [
                        t for t in pending
                        if isinstance(t, dict) and not t.get("submit_enabled", True)
                    ]
                    if orphans:
                        engine.pending_injections[int(tab_id)] = [
                            t for t in pending if t not in orphans
                        ]
                        for t in orphans:
                            if hasattr(engine, "_forget_external_job_no_lock"):
                                engine._forget_external_job_no_lock(t.get("task_id"))
                        log_to_file(
                            f"[Bridge] Cleared {len(orphans)} orphaned pending task(s) on Electron Tab {int(tab_id)} new incarnation."
                        )
                if hasattr(engine, "save_state"):
                    engine.save_state()
            except Exception as exc:
                log_to_file(
                    f"[Bridge] Failed to clean orphaned tasks on Electron Tab {int(tab_id)} new incarnation: {exc}"
                )

            if self._services.release_replaced_electron_stream_timeout_fence(
                int(tab_id), str(registration_id)
            ):
                log_to_file(
                    f"[Bridge] Released stream-timeout fence for Electron Tab {int(tab_id)} "
                    "after verified new registration incarnation."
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
        del registration_id
        selected_provider = str(provider or "").strip().lower()
        normalized_profile_id = normalize_profile_id(profile_id)
        if (
            registration_kind != "electron"
            or not selected_provider
            or normalized_profile_id not in {None, DEFAULT_PROFILE_ID}
        ):
            return

        replacement_tab_id: Optional[int] = None
        try:
            from swarm_engine import swarm_engine as engine

            with engine.lock:
                for candidate_id, candidate in engine.tabs.items():
                    if (
                        int(candidate_id) == int(tab_id)
                        or getattr(candidate, "registration_kind", None) != "electron"
                        or str(getattr(candidate, "provider", "") or "").strip().lower() != selected_provider
                        or str(getattr(candidate, "status", "unknown") or "unknown").lower() != "idle"
                        or getattr(candidate, "current_task_payload", None)
                        or self._services.is_tab_retiring(int(candidate_id))
                    ):
                        continue
                    replacement_tab_id = int(candidate_id)
                    break
        except Exception as exc:
            log_to_file(
                f"[Bridge] Electron unregister route lookup failed provider={selected_provider}: {exc}"
            )

        if replacement_tab_id is not None:
            self._reconcile_preferred_worker_state(
                provider=selected_provider,
                stale_tab_id=int(tab_id),
                replacement_tab_id=replacement_tab_id,
                requested_profile_id=None,
            )
            return

        settings = self._settings_snapshot()
        if (
            str(settings.get("preferred_provider") or "").strip().lower() != selected_provider
            or int(settings.get("preferred_provider_worker_tab_id") or 0) != int(tab_id)
        ):
            return
        try:
            from bridge_core.settings_manager import save_bridge_settings

            save_bridge_settings({"preferred_provider_worker_tab_id": None})
            log_to_file(
                f"[Bridge] Cleared preferred Electron Tab {int(tab_id)} after "
                f"provider={selected_provider} unregistration with no replacement."
            )
        except Exception as exc:
            log_to_file(
                f"[Bridge] Failed to clear preferred Electron Tab {int(tab_id)} "
                f"after unregistration: {exc}"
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
        del client, enable_stream_sync
        selected_provider = self._normalize_provider_id(provider)
        payload: dict[str, Any] = {
            "provider": selected_provider,
            "role": str(role or f"electron_{selected_provider}"),
        }
        if tab_id is not None:
            payload["tab_id"] = int(tab_id)
        result = await self._control_request(
            "POST",
            "/v1/lifecycle/workers/provision",
            payload=payload,
        )
        resolved_tab_id = result.get("tab_id")
        if resolved_tab_id is None:
            raise HTTPException(
                status_code=502,
                detail={
                    "code": "electron_provision_missing_tab_id",
                    "message": "Electron host provision response did not include tab_id.",
                },
            )
        return int(resolved_tab_id)

    def invalidate_route(
        self,
        *,
        tab_id: int,
        provider: Optional[str] = None,
    ) -> None:
        """Invalidate Electron-only optimistic routing without touching Extension."""

        reset_electron_route_cache(tab_id=int(tab_id))
        if provider:
            reset_electron_route_cache(provider=str(provider).strip().lower())

    def activate_replacement_route(
        self,
        *,
        old_tab_id: int,
        new_tab_id: int,
        provider: Optional[str] = None,
    ) -> None:
        """Promote only the Electron provider-local route cache."""

        selected_provider = str(provider or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9_-]{1,32}", selected_provider):
            try:
                from swarm_engine import swarm_engine as engine

                with engine.lock:
                    new_tab = engine.tabs.get(int(new_tab_id))
                    selected_provider = str(
                        getattr(new_tab, "provider", "") or ""
                    ).strip().lower()
            except Exception:
                selected_provider = ""
        if not re.fullmatch(r"[a-z0-9_-]{1,32}", selected_provider):
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "electron_rotation_provider_required",
                    "message": "Electron context rotation requires a supported provider identity.",
                },
            )

        self._services.fence_tab_rotation(old_tab_id, new_tab_id)
        _ELECTRON_ROUTE_CACHE[selected_provider] = int(new_tab_id)

    async def retire_worker(
        self,
        *,
        tab_id: int,
        replacement_tab_id: Optional[int] = None,
        reason: str,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"reason": str(reason or "retire_worker")}
        if replacement_tab_id is not None:
            payload["replacement_tab_id"] = int(replacement_tab_id)
        result = await self._control_request(
            "POST",
            f"/v1/lifecycle/workers/{int(tab_id)}/retire",
            payload=payload,
        )
        reset_electron_route_cache(tab_id=int(tab_id))
        return result

    async def cancel_task(
        self,
        *,
        tab_id: int,
        task_id: str,
        provider: Optional[str] = None,
    ) -> dict[str, Any]:
        payload = {"task_id": str(task_id)}
        if provider:
            payload["provider"] = str(provider).strip().lower()
        return await self._control_request(
            "POST",
            f"/v1/lifecycle/workers/{int(tab_id)}/cancel",
            payload=payload,
        )

    async def reset_session(
        self,
        *,
        tab_id: int,
        provider: Optional[str] = None,
        reason: str = "reset_session",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"reason": str(reason or "reset_session")}
        if provider:
            payload["provider"] = str(provider).strip().lower()
        result = await self._control_request(
            "POST",
            f"/v1/lifecycle/workers/{int(tab_id)}/reset",
            payload=payload,
        )
        reset_electron_route_cache(tab_id=int(tab_id))
        return result

    async def get_models(
        self,
        *,
        tab_id: Optional[int] = None,
        provider: Optional[str] = None,
    ) -> Any:
        resolved_tab_id = tab_id
        if resolved_tab_id is None and provider:
            selected_provider = self._normalize_provider_id(provider)
            settings = self._settings_snapshot()
            configured_ids = settings.get("electron_provider_worker_ids") or {}
            resolved_tab_id = configured_ids.get(selected_provider)
            if resolved_tab_id is None:
                try:
                    from swarm_engine import swarm_engine as engine

                    with engine.lock:
                        for candidate_tab_id, tab in engine.tabs.items():
                            if (
                                getattr(tab, "registration_kind", None) == "electron"
                                and str(getattr(tab, "provider", "") or "").strip().lower()
                                == selected_provider
                            ):
                                resolved_tab_id = int(candidate_tab_id)
                                break
                except Exception:
                    resolved_tab_id = None
        if resolved_tab_id is None:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "electron_models_tab_required",
                    "message": "tab_id or a configured provider is required for Electron model discovery.",
                },
            )
        result = await self._control_request(
            "GET",
            f"/v1/lifecycle/workers/{int(resolved_tab_id)}/models",
        )
        return result.get("models", [])

    async def resolve_target_tab(
        self,
        client: Any,
        *,
        require_stream_sync: bool = False,
        preferred_provider: Optional[str] = None,
        preferred_worker_tab_id: Optional[int] = None,
        requested_profile_id: Optional[str] = None,
    ) -> int:
        del require_stream_sync  # Electron registration owns its stream plane.

        profile_id = normalize_profile_id(requested_profile_id)

        if profile_id is not None and not preferred_provider:
            profile = await self._profile_route(profile_id)
            preferred_provider = profile.get("preferred_provider")
        selected_provider = self._normalize_provider_id(preferred_provider)

        if profile_id is not None:
            return await self._resolve_profile_worker(
                client,
                profile_id=profile_id,
                provider=selected_provider,
            )

        is_test = bool(os.getenv("PYTEST_CURRENT_TEST"))
        poll_timeout = 0.0 if is_test else float(os.getenv("BACKENDOS_ELECTRON_RESOLVE_WAIT_SEC", "15.0"))
        poll_interval = 0.3
        poll_deadline = time.time() + poll_timeout

        def _preferred_worker_dispatch_state(tab_id: int) -> Optional[str]:
            """Classify one explicit provider worker at the queue boundary.

            ``busy`` is deliberately narrow: the authoritative SwarmEngine
            must still hold a current task for the same live Electron worker.
            A non-idle status without that ownership is not enough to queue a
            new request, because it can represent startup, auth, or recovery
            state rather than a worker that will safely resume FIFO polling.
            """
            try:
                from swarm_engine import swarm_engine as engine

                with engine.lock:
                    w = engine.tabs.get(int(tab_id))
                    if (
                        w is None
                        or getattr(w, "registration_kind", None) != "electron"
                        or str(getattr(w, "provider", "") or "").strip().lower() != selected_provider
                        or self._services.is_tab_retiring(int(tab_id))
                    ):
                        return None

                    current_task_payload = getattr(w, "current_task_payload", None)
                    status = str(getattr(w, "status", "unknown") or "unknown").lower()
                    if status == "idle" and not current_task_payload:
                        return "idle"
                    if current_task_payload:
                        return "busy"
            except Exception:
                pass
            return None

        stale_preferred_tab_id: Optional[int] = None
        preferred_route_error: Optional[dict[str, Any]] = None
        if preferred_worker_tab_id is not None:
            try:
                requested_tab_id = int(preferred_worker_tab_id)
            except (TypeError, ValueError):
                requested_tab_id = 0
            if requested_tab_id <= 0:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "code": "invalid_preferred_electron_worker_tab",
                        "message": "preferred_provider_worker_tab_id must be a positive integer.",
                    },
                )
            while True:
                dispatch_state = _preferred_worker_dispatch_state(requested_tab_id)
                if dispatch_state == "idle":
                    _ELECTRON_ROUTE_CACHE[selected_provider] = requested_tab_id
                    log_to_file(
                        f"[Bridge] Using explicit preferred Electron Tab {requested_tab_id} "
                        f"for provider {selected_provider}."
                    )
                    return requested_tab_id
                if dispatch_state == "busy":
                    # ``enqueue_external_task`` appends under the same engine
                    # lock and the Electron host polls only after its active
                    # lease completes.  Preserve the explicit provider route
                    # and let the authoritative FIFO queue serialize this new
                    # request instead of treating a healthy active worker as
                    # stale after the resolver timeout.
                    _ELECTRON_ROUTE_CACHE[selected_provider] = requested_tab_id
                    log_to_file(
                        f"[Bridge] Using busy explicit preferred Electron Tab {requested_tab_id} "
                        f"for provider {selected_provider}; queueing behind its active task."
                    )
                    return requested_tab_id
                if time.time() >= poll_deadline:
                    break
                await asyncio.sleep(poll_interval)

            stale_preferred_tab_id = requested_tab_id
            reset_electron_route_cache(
                provider=selected_provider,
                tab_id=requested_tab_id,
            )
            preferred_route_error = {
                "code": "preferred_electron_worker_unavailable",
                "message": (
                    f"Preferred Electron Tab {requested_tab_id} is missing, busy, retiring, "
                    f"or does not belong to provider {selected_provider}."
                ),
                "provider": selected_provider,
                "tab_id": requested_tab_id,
            }
            log_to_file(
                f"[Bridge] Stale preferred Electron Tab {requested_tab_id} for provider "
                f"{selected_provider}; falling back to the live provider registry."
            )

        async def get_cached_if_registered() -> Optional[int]:
            cached_tab_id = _ELECTRON_ROUTE_CACHE.get(selected_provider)
            if cached_tab_id is None:
                return None
            if self._services.is_tab_retiring(cached_tab_id):
                reset_electron_route_cache(provider=selected_provider)
                return None
            try:
                from swarm_engine import swarm_engine as engine

                with engine.lock:
                    cached_worker = engine.tabs.get(int(cached_tab_id))
                    if not cached_worker or (
                        getattr(cached_worker, "registration_kind", None) != "electron"
                        or str(getattr(cached_worker, "provider", "") or "").lower()
                        != selected_provider
                        or str(getattr(cached_worker, "status", "unknown") or "unknown").lower()
                        != "idle"
                        or bool(getattr(cached_worker, "current_task_payload", None))
                        or self._services.is_tab_retiring(int(cached_tab_id))
                    ):
                        reset_electron_route_cache(provider=selected_provider)
                        return None
            except Exception:
                reset_electron_route_cache(provider=selected_provider)
                return None
            return cached_tab_id

        async def find_primary_route() -> tuple[Optional[dict], list]:
            try:
                from swarm_engine import swarm_engine as engine

                local_started = time.perf_counter()
                with engine.lock:
                    for tab_id, tab in engine.tabs.items():
                        provider = str(
                            getattr(tab, "provider", "") or ""
                        ).strip().lower()
                        registration_kind = getattr(tab, "registration_kind", None)
                        status = str(
                            getattr(tab, "status", "idle") or "idle"
                        ).lower()
                        if (
                            registration_kind == "electron"
                            and provider == selected_provider
                            and status == "idle"
                            and not getattr(tab, "current_task_payload", None)
                            and not self._services.is_tab_retiring(int(tab_id))
                        ):
                            if os.getenv("BRIDGE_PERF_TRACE", "").strip().lower() in {
                                "1", "true", "yes", "on",
                            }:
                                log_to_file(
                                    f"[Bridge][PERF] local electron route tab={tab_id} "
                                    f"provider={selected_provider} "
                                    f"lookup_ms={(time.perf_counter() - local_started) * 1000:.1f}"
                                )
                            return {
                                "tab_id": int(tab_id),
                                "role": getattr(tab, "role", None),
                                "provider": provider,
                                "registration_kind": registration_kind,
                                "status": status,
                                "current_task_payload": None,
                            }, []
            except Exception as local_route_error:
                log_to_file(
                    "[Bridge] Local Electron route lookup failed; falling back to worker discovery: "
                    f"{type(local_route_error).__name__}: {local_route_error}"
                )

            res = await client.get(
                "/swarm/workers",
                headers={"Authorization": f"Bearer {get_app_token()}"},
            )
            res.raise_for_status()
            workers = res.json().get("workers", [])
            electron_worker = next(
                (
                    worker for worker in workers
                    if worker.get("registration_kind") == "electron"
                    and str(worker.get("provider") or "").strip().lower()
                    == selected_provider
                    and str(worker.get("status", "idle")).lower() == "idle"
                    and not worker.get("current_task_payload")
                    and worker.get("tab_id") is not None
                    and not self._services.is_tab_retiring(int(worker.get("tab_id")))
                ),
                None,
            )
            return electron_worker, workers

        cached = await get_cached_if_registered()
        if cached is not None:
            return cached

        try:
            while True:
                bridge_worker, _workers = await find_primary_route()
                if bridge_worker:
                    tab_id = bridge_worker.get("tab_id")
                    role = bridge_worker.get("role")
                    log_to_file(
                        f"[Bridge] Found new idle bridge Tab: {tab_id} (Role: {role})"
                    )
                    _ELECTRON_ROUTE_CACHE[selected_provider] = int(tab_id)
                    self._reconcile_preferred_worker_state(
                        provider=selected_provider,
                        stale_tab_id=stale_preferred_tab_id,
                        replacement_tab_id=int(tab_id),
                        requested_profile_id=profile_id,
                    )
                    return tab_id

                if time.time() >= poll_deadline:
                    break
                await asyncio.sleep(poll_interval)

            log_to_file(
                f"[Bridge] No idle Electron worker registered for provider {selected_provider}. "
                f"Active workers: {[w.get('provider') for w in _workers]}"
            )
            if preferred_route_error is not None:
                raise HTTPException(status_code=503, detail=preferred_route_error)
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "electron_provider_unavailable",
                    "message": f"No idle Electron worker is registered for provider {selected_provider}.",
                    "provider": selected_provider,
                },
            )
        except HTTPException:
            raise
        except Exception as err:
            log_to_file(
                f"[Bridge] Failed to fetch workers: {err}. "
                f"Using cached Electron Tab ID: {_ELECTRON_ROUTE_CACHE.get(selected_provider)}"
            )

        if preferred_route_error is not None:
            raise HTTPException(status_code=503, detail=preferred_route_error)
        cached_tab_id = _ELECTRON_ROUTE_CACHE.get(selected_provider)
        if cached_tab_id is None:
            raise HTTPException(
                status_code=503,
                detail="No bridge worker available and auto-provision is disabled/failed.",
            )
        return cached_tab_id

    @staticmethod
    def _profile_worker(profile_id: str, provider: str) -> Optional[dict[str, Any]]:
        from swarm_engine import swarm_engine as engine

        with engine.lock:
            for tab_id, tab in engine.tabs.items():
                tab_profile_id = str(
                    getattr(tab, "profile_id", None) or DEFAULT_PROFILE_ID
                ).strip().lower()
                tab_provider = str(getattr(tab, "provider", "") or "").strip().lower()
                if (
                    getattr(tab, "registration_kind", None) == "electron"
                    and tab_profile_id == profile_id
                    and tab_provider == provider
                ):
                    return {
                        "tab_id": int(tab_id),
                        "status": str(getattr(tab, "status", "unknown") or "unknown").lower(),
                        "busy": bool(getattr(tab, "current_task_payload", None)),
                    }
        return None

    async def _ensure_profile_worker(self, profile_id: str, provider: str) -> dict[str, Any]:
        path = f"/v1/lifecycle/profiles/{quote(profile_id, safe='')}/workers/ensure"
        return await self._control_request(
            "POST",
            path,
            payload={"provider": provider},
        )

    async def _profile_route(self, profile_id: str) -> dict[str, Any]:
        path = f"/v1/lifecycle/profiles/{quote(profile_id, safe='')}"
        result = await self._control_request("GET", path)
        profile = result.get("profile")
        if not isinstance(profile, dict):
            raise HTTPException(
                status_code=502,
                detail={
                    "code": "electron_profile_route_missing",
                    "message": "Electron host did not return profile routing metadata.",
                    "profile_id": profile_id,
                },
            )
        return profile

    async def _resolve_profile_worker(
        self,
        client: Any,
        *,
        profile_id: str,
        provider: str,
    ) -> int:
        del client  # Profile lifecycle is owned by the authenticated host API.

        worker = self._profile_worker(profile_id, provider)
        if worker is None:
            await self._ensure_profile_worker(profile_id, provider)
            worker = self._profile_worker(profile_id, provider)

        if worker is None:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "profile_provider_worker_unavailable",
                    "message": f"Profile {profile_id} has no Electron worker for provider {provider}.",
                    "profile_id": profile_id,
                    "provider": provider,
                },
            )
        if (
            worker["status"] != "idle"
            or worker["busy"]
            or self._services.is_tab_retiring(worker["tab_id"])
        ):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "profile_provider_worker_busy",
                    "message": f"Profile {profile_id} provider {provider} is busy.",
                    "profile_id": profile_id,
                    "provider": provider,
                    "tab_id": worker["tab_id"],
                },
            )
        log_to_file(
            f"[Bridge] Using request-scoped Electron profile {profile_id} "
            f"provider {provider} on Tab {worker['tab_id']}."
        )
        return worker["tab_id"]
