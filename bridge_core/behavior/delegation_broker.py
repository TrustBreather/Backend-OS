# bridge_core/behavior/delegation_broker.py
"""Thread-safe Delegation Broker and state manager for Root Sessions and Worker Leases."""

from __future__ import annotations

import json
import hashlib
import os
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from bridge_core.logger import log_to_file
from .session_models import (
    RootInteractionSession,
    WorkerLease,
    ClientToolRegistrySnapshot,
    ToolCallEnvelope,
    ToolResultEnvelope,
    DirectToolContinuation,
)


def _default_persistence_path() -> Path:
    """Return one broker snapshot path shared by all processes of an install."""

    if getattr(sys, "frozen", False):
        return (
            Path(sys.executable).resolve().parent
            / ".gpt-agent"
            / "swarm"
            / "behavior_sessions.json"
        )
    return Path(".gpt-agent") / "swarm" / "behavior_sessions.json"


class DelegationBroker:
    """Manages root interaction sessions, multi-worker leases, and client tool correlation."""

    def __init__(self, persistence_path: Optional[str] = None):
        self._lock = threading.RLock()
        self._roots: Dict[str, RootInteractionSession] = {}
        self._worker_leases: Dict[str, WorkerLease] = {}
        self._job_to_lease: Dict[str, str] = {}
        self._call_to_lease: Dict[str, str] = {}
        self._tool_calls: Dict[str, ToolCallEnvelope] = {}
        self._tool_results: Dict[str, ToolResultEnvelope] = {}
        self._direct_tool_calls: Dict[str, DirectToolContinuation] = {}
        self._tool_registries: Dict[str, ClientToolRegistrySnapshot] = {}
        self._hub_tab_to_root: Dict[int, str] = {}

        if persistence_path:
            self._persistence_path = Path(persistence_path)
        else:
            self._persistence_path = _default_persistence_path()
        self._persistence_lock_path = self._persistence_path.with_name(
            f".{self._persistence_path.name}.lock"
        )

        self._last_load_succeeded = self._load_from_disk()

    # -------------------------------------------------------------------------
    # Persistence
    # -------------------------------------------------------------------------

    @contextmanager
    def _windows_persistence_mutex(self) -> Iterator[None]:
        """Serialize broker access with a named kernel mutex on Windows."""
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_wchar_p,
        ]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.ReleaseMutex.argtypes = [ctypes.c_void_p]
        kernel32.ReleaseMutex.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        mutex_name = (
            "BackendOS-DelegationBroker-"
            + hashlib.sha256(
                str(self._persistence_path.absolute()).casefold().encode("utf-8")
            ).hexdigest()[:32]
        )
        handle = kernel32.CreateMutexW(None, 0, mutex_name)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())

        wait_object = 0x00000000
        wait_abandoned = 0x00000080
        wait_timeout = 0x00000102
        wait_failed = 0xFFFFFFFF
        acquired = False
        deadline = time.monotonic() + 5.0
        try:
            while not acquired:
                remaining_ms = max(
                    1,
                    min(200, int((deadline - time.monotonic()) * 1000)),
                )
                status = kernel32.WaitForSingleObject(handle, remaining_ms)
                if status in (wait_object, wait_abandoned):
                    acquired = True
                    break
                if status == wait_timeout:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"Timed out acquiring broker persistence mutex for "
                            f"{self._persistence_path}"
                        )
                    continue
                if status == wait_failed:
                    raise ctypes.WinError(ctypes.get_last_error())
                raise OSError(f"Unexpected broker persistence wait status: {status}")

            yield
        finally:
            if acquired and not kernel32.ReleaseMutex(handle):
                raise ctypes.WinError(ctypes.get_last_error())
            kernel32.CloseHandle(handle)

    @contextmanager
    def _persistence_lock(self) -> Iterator[None]:
        """Serialize shared broker-file readers and writers across processes.

        The API host and MCP stdio process each own a DelegationBroker instance,
        so the instance RLock cannot protect the shared JSON snapshot. Windows
        uses a named kernel mutex because file-sharing locks do not reliably
        coordinate os.replace handles on that platform. Unix uses a sidecar
        flock file and both paths keep the snapshot replacement itself atomic.
        """
        if os.name == "nt":
            with self._windows_persistence_mutex():
                yield
            return

        self._persistence_lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._persistence_lock_path, "a+b") as lock_file:
            deadline = time.monotonic() + 5.0
            acquired = False
            while not acquired:
                try:
                    import fcntl

                    fcntl.flock(
                        lock_file.fileno(),
                        fcntl.LOCK_EX | fcntl.LOCK_NB,
                    )
                    acquired = True
                except (BlockingIOError, OSError):
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"Timed out acquiring broker persistence lock at "
                            f"{self._persistence_lock_path}"
                        )
                    time.sleep(0.02)

            try:
                yield
            finally:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _save_to_disk(self, *, require_success: bool = False) -> bool:
        try:
            with self._persistence_lock():
                return self._save_to_disk_unlocked(require_success=require_success)
        except RuntimeError:
            raise
        except Exception as e:
            log_to_file(f"[DelegationBroker] Failed to persist state: {e}")
            if require_success:
                raise RuntimeError(
                    f"Failed to persist delegation broker state to {self._persistence_path}"
                ) from e
            return False

    def _save_to_disk_unlocked(self, *, require_success: bool = False) -> bool:
        tmp_path: Optional[Path] = None
        try:
            self._persistence_path.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "version": 3,
                "roots": {k: v.model_dump() for k, v in self._roots.items()},
                "worker_leases": {k: v.model_dump() for k, v in self._worker_leases.items()},
                "call_to_lease": self._call_to_lease,
                "tool_calls": {k: v.model_dump() for k, v in self._tool_calls.items()},
                "tool_results": {k: v.model_dump() for k, v in self._tool_results.items()},
                "direct_tool_calls": {k: v.model_dump() for k, v in self._direct_tool_calls.items()},
                "tool_registries": {k: v.model_dump() for k, v in self._tool_registries.items()},
                "hub_tab_to_root": {str(k): v for k, v in self._hub_tab_to_root.items()},
            }
            # Multiple BackendOS/MCP processes may persist the shared broker file.
            # A fixed behavior_sessions.tmp lets one Windows writer rename/delete a
            # temp file another writer still owns.  Keep each writer's temp file
            # unique while preserving same-directory atomic replacement.
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self._persistence_path.parent,
                prefix=f".{self._persistence_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as f:
                tmp_path = Path(f.name)
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())

            # Antivirus/indexers and another process replacing the destination can
            # transiently deny os.replace on Windows. Retry only that transient
            # permission failure; correctness-critical callers can require success.
            replace_delays = (0.02, 0.05, 0.1, 0.2, 0.4, 0.8)
            for attempt, delay in enumerate(replace_delays):
                try:
                    os.replace(tmp_path, self._persistence_path)
                    tmp_path = None
                    return True
                except PermissionError:
                    if attempt >= len(replace_delays) - 1:
                        raise
                    time.sleep(delay)
        except Exception as e:
            log_to_file(f"[DelegationBroker] Failed to persist state: {e}")
            if require_success:
                raise RuntimeError(
                    f"Failed to persist delegation broker state to {self._persistence_path}"
                ) from e
            return False
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass

    def _quarantine_invalid_state(self, reason: Exception) -> None:
        log_to_file(f"[DelegationBroker] Failed to load persisted state: {reason}")
        try:
            corrupted_backup = self._persistence_path.with_name(
                f"{self._persistence_path.name}.corrupted.{int(time.time())}.{os.getpid()}"
            )
            self._persistence_path.rename(corrupted_backup)
            log_to_file(f"[DelegationBroker] Quarantined corrupted state to {corrupted_backup}")
        except Exception as quarantine_error:
            log_to_file(
                f"[DelegationBroker] Failed to quarantine invalid state "
                f"{self._persistence_path}: {quarantine_error}"
            )

    def _load_from_disk(self) -> bool:
        try:
            with self._persistence_lock():
                return self._load_from_disk_unlocked()
        except OSError as e:
            log_to_file(
                f"[DelegationBroker] Persisted state lock failed; "
                f"keeping in-memory state: {e}"
            )
            return False

    def _load_from_disk_unlocked(self) -> bool:
        if not self._persistence_path.exists():
            return False

        data: Optional[Dict[str, Any]] = None
        for attempt in range(4):
            try:
                with open(self._persistence_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                break
            except PermissionError as e:
                # The API host and MCP stdio process share this snapshot. On Windows,
                # another process replacing the file (or an indexer scanning it) can
                # briefly deny a read. This is transport contention, not corruption:
                # never rename a valid live snapshot just because one read lost the
                # sharing race.
                if attempt >= 3:
                    log_to_file(
                        f"[DelegationBroker] Persisted state temporarily unreadable; "
                        f"keeping in-memory state: {e}"
                    )
                    return False
                time.sleep(0.02 * (2 ** attempt))
            except FileNotFoundError:
                # A concurrent replacement can make an existence check stale. Retry
                # briefly, but preserve the caller's current state if the snapshot is
                # still unavailable.
                if attempt >= 3:
                    return False
                time.sleep(0.02 * (2 ** attempt))
            except json.JSONDecodeError as e:
                self._quarantine_invalid_state(e)
                return False
            except OSError as e:
                log_to_file(
                    f"[DelegationBroker] Persisted state read failed; keeping in-memory state: {e}"
                )
                return False

        if data is None:
            return False

        try:
            roots = {
                k: RootInteractionSession.model_validate(v)
                for k, v in data.get("roots", {}).items()
            }
            worker_leases = {
                k: WorkerLease.model_validate(v)
                for k, v in data.get("worker_leases", {}).items()
            }
            job_to_lease = {lease.job_id: key for key, lease in worker_leases.items()}
            call_to_lease = dict(data.get("call_to_lease", {}))
            tool_calls = {
                k: ToolCallEnvelope.model_validate(v)
                for k, v in data.get("tool_calls", {}).items()
            }
            tool_results = {
                k: ToolResultEnvelope.model_validate(v)
                for k, v in data.get("tool_results", {}).items()
            }
            direct_tool_calls = {
                k: DirectToolContinuation.model_validate(v)
                for k, v in data.get("direct_tool_calls", {}).items()
            }
            tool_registries = {
                k: ClientToolRegistrySnapshot.model_validate(v)
                for k, v in data.get("tool_registries", {}).items()
            }
            hub_tab_to_root = {
                int(k): v for k, v in data.get("hub_tab_to_root", {}).items()
            }
        except (TypeError, ValueError, KeyError) as e:
            self._quarantine_invalid_state(e)
            return False

        with self._lock:
            self._roots = roots
            self._worker_leases = worker_leases
            self._job_to_lease = job_to_lease
            self._call_to_lease = call_to_lease
            self._tool_calls = tool_calls
            self._tool_results = tool_results
            self._direct_tool_calls = direct_tool_calls
            self._tool_registries = tool_registries
            self._hub_tab_to_root = hub_tab_to_root
        return True

    def refresh_from_disk(self) -> bool:
        """Reload the shared broker snapshot after another process updates it."""
        if not self._persistence_path.exists():
            return False
        fresh = DelegationBroker(str(self._persistence_path))
        if not fresh._last_load_succeeded:
            return False
        with self._lock:
            self._roots = fresh._roots
            self._worker_leases = fresh._worker_leases
            self._job_to_lease = fresh._job_to_lease
            self._call_to_lease = fresh._call_to_lease
            self._tool_calls = fresh._tool_calls
            self._tool_results = fresh._tool_results
            self._direct_tool_calls = fresh._direct_tool_calls
            self._tool_registries = fresh._tool_registries
            self._hub_tab_to_root = fresh._hub_tab_to_root
        return True

    # -------------------------------------------------------------------------
    # Root Interaction Sessions
    # -------------------------------------------------------------------------

    def create_root_session(
        self,
        owner_type: str = "client_harness",
        owner_id: str = "default_owner",
        conversation_key: str = "",
        entry_protocol: str = "openai_chat_completions",
        hub_provider: str = "chatgpt",
        connector_profile: str = "backendos_hub",
        connector_name: str = "backend os",
        execution_policy: str = "client_owned",
        hub_tab_id: Optional[int] = None,
        root_session_id: Optional[str] = None,
    ) -> RootInteractionSession:
        with self._lock:
            session = RootInteractionSession(
                root_session_id=root_session_id or f"root-{int(time.time()*1000)}-{os.urandom(4).hex()}",
                owner_type=owner_type,  # type: ignore[arg-type]
                owner_id=owner_id,
                conversation_key=conversation_key,
                entry_protocol=entry_protocol,  # type: ignore[arg-type]
                hub_provider=hub_provider,  # type: ignore[arg-type]
                connector_profile=connector_profile,  # type: ignore[arg-type]
                connector_name=connector_name,
                execution_policy=execution_policy,  # type: ignore[arg-type]
                hub_tab_id=hub_tab_id,
            )
            self._roots[session.root_session_id] = session
            if hub_tab_id is not None:
                self._hub_tab_to_root[int(hub_tab_id)] = session.root_session_id
            self._save_to_disk()
            return session

    def get_root_session(self, root_session_id: str) -> Optional[RootInteractionSession]:
        with self._lock:
            return self._roots.get(root_session_id)

    def get_root_by_hub_tab(self, hub_tab_id: int) -> Optional[RootInteractionSession]:
        with self._lock:
            root_id = self._hub_tab_to_root.get(int(hub_tab_id))
            return self._roots.get(root_id) if root_id else None

    # -------------------------------------------------------------------------
    # Request-scoped client tool registries
    # -------------------------------------------------------------------------

    @staticmethod
    def _client_tool_name(tool: Any) -> str:
        if not isinstance(tool, dict):
            return ""
        fn = tool.get("function")
        if tool.get("type") == "function" and isinstance(fn, dict):
            return str(fn.get("name") or "").strip()
        return ""

    def get_client_tool_registry(self, registry_id: str) -> Optional[ClientToolRegistrySnapshot]:
        with self._lock:
            return self._tool_registries.get(registry_id)

    def get_client_tool_registry_for_root(
        self, root_session_id: str
    ) -> Optional[ClientToolRegistrySnapshot]:
        with self._lock:
            root = self._roots.get(root_session_id)
            if not root or not root.tool_registry_id:
                return None
            registry = self._tool_registries.get(root.tool_registry_id)
            return registry if registry and registry.status == "active" else None

    def list_active_client_tool_registries(self) -> List[ClientToolRegistrySnapshot]:
        with self._lock:
            return [
                registry
                for registry in self._tool_registries.values()
                if registry.status == "active"
            ]

    def get_pending_deferred_direct_tool_job_for_worker(
        self,
        provider_worker_id: int,
    ) -> Optional[Dict[str, Any]]:
        """Return the exact abandoned-deferred candidate pinned to one worker.

        Fresh client intent may supersede an MCP-deferred client-tool turn, but it
        must never infer that ownership from a registry alone.  Only an active
        registry whose currently emitted direct calls all belong to the same
        deferred job/root/tab is safe to cancel before rebinding.
        """

        self.refresh_from_disk()
        worker_id = int(provider_worker_id)
        with self._lock:
            root_id = self._hub_tab_to_root.get(worker_id)
            root = self._roots.get(root_id) if root_id else None
            if root is None or not root.tool_registry_id:
                return None

            registry = self._tool_registries.get(root.tool_registry_id)
            if (
                registry is None
                or registry.status != "active"
                or int(registry.provider_worker_id) != worker_id
            ):
                return None

            pending = [
                record
                for record in self._direct_tool_calls.values()
                if record.tool_registry_id == registry.registry_id
                and record.status == "emitted"
            ]
            if not pending:
                return None
            if any(
                record.result_delivery_mode != "mcp_deferred_result"
                for record in pending
            ):
                return None

            job_ids = {record.job_id for record in pending}
            root_ids = {record.root_session_id for record in pending}
            worker_ids = {int(record.provider_worker_id) for record in pending}
            if (
                job_ids != {registry.job_id}
                or root_ids != {root.root_session_id}
                or worker_ids != {worker_id}
            ):
                raise ValueError(
                    "Pending deferred client-tool state does not match its active registry owner"
                )

            return {
                "job_id": registry.job_id,
                "root_session_id": root.root_session_id,
                "registry_id": registry.registry_id,
                "provider_worker_id": worker_id,
                "provider": str(pending[0].provider or "").strip().lower() if pending and pending[0].provider else "",
                "call_ids": sorted(record.call_id for record in pending),
            }

    def bind_client_tool_registry(
        self,
        *,
        job_id: str,
        provider_worker_id: int,
        tools: List[Dict[str, Any]],
        visible_tool_indices: Optional[List[int]] = None,
        mcp_server_catalog: Optional[List[Dict[str, Any]]] = None,
        root_session_id: Optional[str] = None,
        conversation_key: str = "",
        connector_name: str = "backend os",
    ) -> ClientToolRegistrySnapshot:
        """Bind one OpenAI request's tool schemas to a ChatGPT root/job."""

        # MCP stdio may have added a deferred direct call since this API-host
        # broker last touched the shared snapshot. Refresh before deciding that
        # an active registry has no pending calls; otherwise a stale API process
        # can supersede the registry and overwrite the MCP correlation on disk.
        self.refresh_from_disk()
        with self._lock:
            root = self._roots.get(root_session_id) if root_session_id else None
            if root is None:
                mapped_root_id = self._hub_tab_to_root.get(int(provider_worker_id))
                root = self._roots.get(mapped_root_id) if mapped_root_id else None
            if root is None or root.status in ("completed", "failed", "cancelled"):
                root = self.create_root_session(
                    owner_type="client_harness",
                    owner_id="openai_chat_completions",
                    conversation_key=conversation_key,
                    connector_profile="backendos_hub",
                    connector_name=connector_name,
                    execution_policy="client_owned",
                    hub_tab_id=int(provider_worker_id),
                )

            registry_id = f"toolreg-{job_id}"
            normalized_tools = [dict(t) for t in tools if isinstance(t, dict)]
            normalized_visible_indices = None
            if visible_tool_indices is not None:
                normalized_visible_indices = sorted({
                    int(index)
                    for index in visible_tool_indices
                    if isinstance(index, int) and 0 <= int(index) < len(normalized_tools)
                })
            normalized_mcp_server_catalog = [
                dict(item)
                for item in (mcp_server_catalog or [])
                if isinstance(item, dict)
            ]
            existing = self._tool_registries.get(registry_id)
            if existing is not None:
                if (
                    existing.root_session_id == root.root_session_id
                    and existing.job_id == job_id
                    and existing.tools == normalized_tools
                ):
                    new_worker_id = int(provider_worker_id)
                    if existing.provider_worker_id != new_worker_id:
                        pending_for_registry = any(
                            call.tool_registry_id == existing.registry_id
                            and call.status == "emitted"
                            for call in self._direct_tool_calls.values()
                        )
                        if pending_for_registry:
                            raise ValueError(
                                f"Cannot move client tool registry '{registry_id}' while calls are pending"
                            )
                        old_worker_id = existing.provider_worker_id
                        if self._hub_tab_to_root.get(old_worker_id) == root.root_session_id:
                            self._hub_tab_to_root.pop(old_worker_id, None)
                        existing.provider_worker_id = new_worker_id
                    existing.status = "active"
                    existing.touch()
                    root.tool_registry_id = existing.registry_id
                    root.hub_tab_id = new_worker_id
                    self._hub_tab_to_root[new_worker_id] = root.root_session_id
                    root.touch()
                    self._save_to_disk()
                    return existing
                raise ValueError(f"Conflicting client tool registry id '{registry_id}'")

            for registry in self._tool_registries.values():
                if registry.root_session_id == root.root_session_id and registry.status == "active":
                    pending_for_registry = any(
                        call.tool_registry_id == registry.registry_id
                        and call.status == "emitted"
                        for call in self._direct_tool_calls.values()
                    )
                    if pending_for_registry:
                        raise ValueError(
                            f"Root '{root.root_session_id}' still has pending client tool calls "
                            f"for registry '{registry.registry_id}'"
                        )
                    registry.status = "superseded"
                    registry.touch()

            reserved_names = {"launch_as_worker", "close_worker"}
            mcp_name_to_client_name: Dict[str, str] = {}
            for tool in normalized_tools:
                client_name = self._client_tool_name(tool)
                if not client_name:
                    continue
                mcp_name = client_name
                if mcp_name in reserved_names or mcp_name in mcp_name_to_client_name:
                    digest = hashlib.sha256(
                        f"{registry_id}:{client_name}".encode("utf-8")
                    ).hexdigest()[:10]
                    mcp_name = f"client_{digest}_{client_name}"
                mcp_name_to_client_name[mcp_name] = client_name

            snapshot = ClientToolRegistrySnapshot(
                registry_id=registry_id,
                root_session_id=root.root_session_id,
                job_id=job_id,
                provider_worker_id=int(provider_worker_id),
                provider="chatgpt",
                tools=normalized_tools,
                visible_tool_indices=normalized_visible_indices,
                mcp_server_catalog=normalized_mcp_server_catalog,
                mcp_name_to_client_name=mcp_name_to_client_name,
            )
            self._tool_registries[registry_id] = snapshot
            root.tool_registry_id = registry_id
            root.hub_tab_id = int(provider_worker_id)
            self._hub_tab_to_root[int(provider_worker_id)] = root.root_session_id
            root.touch()
            self._save_to_disk()
            return snapshot

    def deactivate_client_tool_registry(self, registry_id: str) -> None:
        with self._lock:
            registry = self._tool_registries.get(registry_id)
            if registry is None or registry.status != "active":
                return
            pending_for_registry = any(
                call.tool_registry_id == registry.registry_id
                and call.status == "emitted"
                for call in self._direct_tool_calls.values()
            )
            if pending_for_registry:
                raise ValueError(
                    f"Cannot deactivate client tool registry '{registry_id}' while calls are pending"
                )
            registry.status = "cancelled"
            registry.touch()
            root = self._roots.get(registry.root_session_id)
            if root and root.tool_registry_id == registry_id:
                root.tool_registry_id = ""
                root.touch()
            self._save_to_disk()

    # -------------------------------------------------------------------------
    # Worker Leases
    # -------------------------------------------------------------------------

    def create_worker_lease(
        self,
        root_session_id: str,
        job_id: str,
        provider: str,
        provider_worker_id: Optional[int] = None,
        tool_registry_id: str = "",
    ) -> WorkerLease:
        with self._lock:
            root = self._roots.get(root_session_id)
            if not root:
                raise ValueError(f"Root session '{root_session_id}' not found")
            if root.status in ("completed", "failed", "cancelled"):
                raise ValueError(f"Cannot lease worker under settled root '{root_session_id}' ({root.status})")
            if job_id in self._job_to_lease:
                raise ValueError(f"Worker job_id '{job_id}' already leased")

            lease = WorkerLease(
                root_session_id=root_session_id,
                job_id=job_id,
                provider=provider,  # type: ignore[arg-type]
                provider_worker_id=provider_worker_id,
                state="running",
                tool_registry_id=tool_registry_id,
            )
            self._worker_leases[lease.worker_session_id] = lease
            self._job_to_lease[job_id] = lease.worker_session_id

            # Keep legacy hijacked_sessions synchronized if Hub tab is mapped
            for hub_tab, r_id in self._hub_tab_to_root.items():
                if r_id == root_session_id and provider_worker_id is not None:
                    try:
                        from openai_bridge import hijacked_sessions
                        hijacked_sessions[hub_tab] = (provider_worker_id, job_id)
                    except Exception:
                        pass

            root.status = "waiting_worker"
            root.touch()
            self._save_to_disk()
            return lease

    def close_worker_lease(
        self,
        worker_session_id: str,
        reason: str = "closed_by_hub",
    ) -> Optional[WorkerLease]:
        with self._lock:
            lease = self._worker_leases.get(worker_session_id)
            if not lease:
                lease_id = self._job_to_lease.get(worker_session_id)
                if lease_id:
                    lease = self._worker_leases.get(lease_id)
            if not lease:
                return None
            lease.state = "cancelled"
            lease.error = reason

            # Cancel any pending client tool calls on this lease
            for pending_id in list(lease.pending_call_ids):
                call = self._tool_calls.get(pending_id)
                if call:
                    call.status = "cancelled"
            lease.pending_call_ids.clear()

            # Clean legacy hijacked_sessions edge if active
            root_id = lease.root_session_id
            for hub_tab, r_id in list(self._hub_tab_to_root.items()):
                if r_id == root_id:
                    try:
                        from openai_bridge import hijacked_sessions
                        if hub_tab in hijacked_sessions and hijacked_sessions[hub_tab][1] == lease.job_id:
                            hijacked_sessions.pop(hub_tab, None)
                    except Exception:
                        pass

            # Update root status if all leases settled
            root = self._roots.get(root_id)
            if root:
                active_leases = [
                    l for l in self._worker_leases.values()
                    if l.root_session_id == root_id and l.state in ("queued", "running", "waiting_client_tool")
                ]
                if not active_leases and root.status in ("waiting_worker", "waiting_tool"):
                    root.status = "active"
                    root.touch()

            lease.touch()
            self._save_to_disk()
            return lease

    def get_worker_lease(self, worker_session_id: str) -> Optional[WorkerLease]:
        with self._lock:
            return self._worker_leases.get(worker_session_id)

    def get_worker_lease_by_job_id(self, job_id: str) -> Optional[WorkerLease]:
        with self._lock:
            w_id = self._job_to_lease.get(job_id)
            return self._worker_leases.get(w_id) if w_id else None

    def get_worker_leases_for_root(self, root_session_id: str) -> List[WorkerLease]:
        with self._lock:
            return [l for l in self._worker_leases.values() if l.root_session_id == root_session_id]

    def complete_worker_lease(
        self,
        worker_session_id: str,
        result_id: Optional[str] = None,
    ) -> WorkerLease:
        with self._lock:
            lease = self._worker_leases.get(worker_session_id)
            if not lease:
                raise ValueError(f"Worker lease '{worker_session_id}' not found")
            lease.state = "completed"
            lease.result_id = result_id

            # Cancel any leftover pending client tool calls to prevent dangling states
            for pending_id in list(lease.pending_call_ids):
                call = self._tool_calls.get(pending_id)
                if call:
                    call.status = "cancelled"
            lease.pending_call_ids.clear()
            lease.touch()

            # Clean legacy hijacked_sessions edge if active
            root_id = lease.root_session_id
            for hub_tab, r_id in list(self._hub_tab_to_root.items()):
                if r_id == root_id:
                    try:
                        from openai_bridge import hijacked_sessions
                        if hub_tab in hijacked_sessions and hijacked_sessions[hub_tab][1] == lease.job_id:
                            hijacked_sessions.pop(hub_tab, None)
                    except Exception:
                        pass

            root = self._roots.get(root_id)
            if root:
                # If all leases for this root are settled, root can return to active or completed
                active_leases = [
                    l for l in self._worker_leases.values()
                    if l.root_session_id == root_id and l.state in ("queued", "running", "waiting_client_tool")
                ]
                if not active_leases and root.status == "waiting_worker":
                    root.status = "active"
                    root.touch()

            self._save_to_disk()
            return lease

    # -------------------------------------------------------------------------
    # Tool Call & Result Correlation
    # -------------------------------------------------------------------------

    def register_tool_call(self, envelope: ToolCallEnvelope) -> ToolCallEnvelope:
        with self._lock:
            root = self._roots.get(envelope.root_session_id)
            if not root:
                raise ValueError(f"Root session '{envelope.root_session_id}' not found")

            lease = self._worker_leases.get(envelope.worker_session_id)
            if not lease:
                raise ValueError(f"Worker lease '{envelope.worker_session_id}' not found")

            # Invariant: call_id must be globally unique across all active leases and roots
            if (
                envelope.call_id in self._call_to_lease
                or envelope.call_id in self._tool_calls
                or envelope.call_id in self._direct_tool_calls
            ):
                raise ValueError(f"Duplicate call_id '{envelope.call_id}' already registered")

            envelope.status = "emitted"
            self._tool_calls[envelope.call_id] = envelope
            self._call_to_lease[envelope.call_id] = envelope.worker_session_id

            if envelope.call_id not in lease.pending_call_ids:
                lease.pending_call_ids.append(envelope.call_id)
            lease.state = "waiting_client_tool"
            lease.touch()

            root.status = "waiting_tool"
            root.touch()

            self._save_to_disk()
            return envelope

    def register_direct_tool_call(
        self,
        *,
        call_id: str,
        job_id: str,
        provider_worker_id: int,
        provider: str,
        tool_name: str,
        arguments: Any,
        standalone_boundary_grace: bool = False,
        root_session_id: str = "",
        tool_registry_id: str = "",
        result_delivery_mode: str = "browser_continuation",
    ) -> DirectToolContinuation:
        """Persist call-id correlation for a direct provider turn without a worker lease."""

        self.refresh_from_disk()
        with self._lock:
            if (
                call_id in self._call_to_lease
                or call_id in self._tool_calls
                or call_id in self._direct_tool_calls
            ):
                raise ValueError(f"Duplicate call_id '{call_id}' already registered")
            record = DirectToolContinuation(
                call_id=call_id,
                job_id=job_id,
                provider_worker_id=int(provider_worker_id),
                provider=str(provider or "").strip().lower(),
                root_session_id=str(root_session_id or "").strip(),
                tool_registry_id=str(tool_registry_id or "").strip(),
                tool_name=tool_name,
                arguments=arguments,
                standalone_boundary_grace=bool(standalone_boundary_grace),
                result_delivery_mode=result_delivery_mode,
            )
            self._direct_tool_calls[call_id] = record
            if record.root_session_id:
                root = self._roots.get(record.root_session_id)
                if root is not None:
                    root.status = "waiting_tool"
                    root.touch()
            try:
                self._save_to_disk(require_success=(result_delivery_mode == "mcp_deferred_result"))
            except RuntimeError:
                # Deferred mode must never expose a client tool call whose routing
                # record only exists in this process. Reload the durable snapshot so
                # subsequent requests cannot observe a false in-memory success.
                self.refresh_from_disk()
                raise
            return record

    def get_direct_tool_call(self, call_id: str) -> Optional[DirectToolContinuation]:
        self.refresh_from_disk()
        with self._lock:
            return self._direct_tool_calls.get(call_id)

    def get_direct_tool_job_progress(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Return a payload-free progress marker for one deferred provider job.

        The MCP stdio ingress can complete client tool calls in a different
        process from the Electron HTTP host.  Refreshing the durable broker
        snapshot here gives the Electron terminal watchdog authoritative
        evidence that a deferred job made progress without exposing tool
        arguments or result contents through the status endpoint.
        """

        target_job_id = str(job_id or "").strip()
        if not target_job_id:
            return None
        self.refresh_from_disk()
        with self._lock:
            records = sorted(
                (
                    record
                    for record in self._direct_tool_calls.values()
                    if record.job_id == target_job_id
                    and record.result_delivery_mode == "mcp_deferred_result"
                ),
                key=lambda record: record.call_id,
            )
            if not records:
                return None
            pending_count = sum(record.status == "emitted" for record in records)
            completed_count = sum(record.status == "completed" for record in records)
            revision = ";".join(
                f"{record.call_id}:{record.status}:{int(record.resume_stream_offset or 0)}:{record.updated_at:.9f}"
                for record in records
            )
            return {
                "mode": "mcp_deferred_result",
                "revision": revision,
                "updated_at": max(record.updated_at for record in records),
                "pending_count": pending_count,
                "completed_count": completed_count,
                "call_count": len(records),
            }

    def cancel_direct_tool_call(
        self,
        call_id: str,
        *,
        reason: str = "",
        timed_out: bool = False,
    ) -> Optional[DirectToolContinuation]:
        """Cancel one pending direct call after a failed client-visible emission."""
        self.refresh_from_disk()
        with self._lock:
            record = self._direct_tool_calls.get(call_id)
            if record is None:
                return None
            if record.status == "completed":
                return record
            record.status = "timed_out" if timed_out else "cancelled"
            record.result_error = str(reason or "").strip()
            record.touch()
            if record.root_session_id:
                root = self._roots.get(record.root_session_id)
                if root is not None and root.status == "waiting_tool":
                    has_pending = any(
                        other.call_id != call_id
                        and other.root_session_id == record.root_session_id
                        and other.status == "emitted"
                        for other in self._direct_tool_calls.values()
                    )
                    if not has_pending:
                        root.status = "active"
                        root.touch()
            self._save_to_disk()
            return record

    def finalize_direct_tool_job(
        self,
        job_id: str,
        *,
        reason: str = "",
        preserve_browser_continuations: bool = False,
    ) -> Dict[str, int]:
        """Close request-scoped direct tool state after the provider job terminates.

        A deferred MCP call intentionally keeps its registry active while the
        provider job is waiting for role=tool. Once the Swarm lifecycle
        authoritatively clears or cancels that exact job, however, no pending
        deferred call or active registry may survive to block the next request
        on the same root session.

        Browser continuations are different: a normal provider stream completion
        is the boundary at which the client receives finish_reason=tool_calls.
        The emitted call-id must survive that job cleanup so the client's next
        role=tool request can correlate back to the same physical tab.
        Explicit cancellation/recovery callers leave
        preserve_browser_continuations false and still retire every pending
        direct call.
        """

        target_job_id = str(job_id or "").strip()
        if not target_job_id:
            return {"cancelled_calls": 0, "deactivated_registries": 0}

        self.refresh_from_disk()
        with self._lock:
            cancelled_calls = 0
            deactivated_registries = 0
            affected_root_ids: set[str] = set()
            changed = False

            for record in self._direct_tool_calls.values():
                if record.job_id != target_job_id:
                    continue
                if record.root_session_id:
                    affected_root_ids.add(record.root_session_id)
                if record.status != "emitted":
                    continue
                if (
                    preserve_browser_continuations
                    and record.result_delivery_mode == "browser_continuation"
                ):
                    continue
                record.status = "cancelled"
                record.result_error = str(reason or "").strip()
                record.touch()
                cancelled_calls += 1
                changed = True

            for registry in self._tool_registries.values():
                if registry.job_id != target_job_id or registry.status != "active":
                    continue
                registry.status = "cancelled"
                registry.touch()
                affected_root_ids.add(registry.root_session_id)
                root = self._roots.get(registry.root_session_id)
                if root is not None and root.tool_registry_id == registry.registry_id:
                    root.tool_registry_id = ""
                    root.touch()
                deactivated_registries += 1
                changed = True

            for root_id in affected_root_ids:
                root = self._roots.get(root_id)
                if root is None or root.status != "waiting_tool":
                    continue
                has_pending = any(
                    other.root_session_id == root_id and other.status == "emitted"
                    for other in self._direct_tool_calls.values()
                )
                if not has_pending:
                    root.status = "active"
                    root.touch()
                    changed = True

            if changed:
                self._save_to_disk()

            return {
                "cancelled_calls": cancelled_calls,
                "deactivated_registries": deactivated_registries,
            }

    def set_direct_tool_resume_offset_batch(
        self,
        call_ids: List[str],
        resume_stream_offset: int,
    ) -> None:
        """Pin the durable provider-stream cursor for a deferred tool boundary."""

        if not call_ids:
            raise ValueError("Empty direct tool-call cursor batch")
        offset = int(resume_stream_offset)
        if offset <= 0:
            raise ValueError("Deferred direct tool-call cursor must be positive")
        self.refresh_from_disk()
        with self._lock:
            seen: set[str] = set()
            records: List[DirectToolContinuation] = []
            for call_id in call_ids:
                if call_id in seen:
                    raise ValueError(f"Repeated call_id '{call_id}' in cursor batch")
                seen.add(call_id)
                record = self._direct_tool_calls.get(call_id)
                if record is None:
                    raise ValueError(f"No direct tool call found for call_id '{call_id}'")
                if record.status != "emitted":
                    raise ValueError(f"Direct tool call '{call_id}' is no longer pending")
                if record.result_delivery_mode != "mcp_deferred_result":
                    raise ValueError(
                        f"Direct tool call '{call_id}' does not use deferred MCP result delivery"
                    )
                records.append(record)

            job_ids = {record.job_id for record in records}
            target_tabs = {record.provider_worker_id for record in records}
            if len(job_ids) != 1 or len(target_tabs) != 1:
                raise ValueError("Deferred direct tool calls do not share one provider job/tab")

            for record in records:
                if record.resume_stream_offset not in (0, offset):
                    raise ValueError(
                        f"Direct tool call '{record.call_id}' already has a different resume cursor"
                    )
                record.resume_stream_offset = offset
                record.touch()
            try:
                self._save_to_disk(require_success=True)
            except RuntimeError:
                # The first HTTP response must not return finish_reason=tool_calls
                # unless a fresh broker can recover the exact provider cursor.
                self.refresh_from_disk()
                raise

    def complete_deferred_direct_tool_calls_batch(
        self,
        results: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Persist real client results for one deferred provider/MCP lifecycle.

        The returned route is the original provider job/tab plus the durable
        stream cursor captured when the first HTTP response stopped at
        ``finish_reason=tool_calls``.
        """

        if not results:
            raise ValueError("Empty deferred direct tool result continuation")
        self.refresh_from_disk()
        with self._lock:
            seen: set[str] = set()
            records: List[DirectToolContinuation] = []
            normalized_results: List[Tuple[DirectToolContinuation, Dict[str, Any]]] = []
            for item in results:
                call_id = str(item.get("call_id") or "").strip()
                if not call_id:
                    raise ValueError("Deferred direct tool result is missing call_id")
                if call_id in seen:
                    raise ValueError(f"Repeated call_id '{call_id}' in continuation")
                seen.add(call_id)
                record = self._direct_tool_calls.get(call_id)
                if record is None:
                    raise ValueError(f"No direct tool call found for call_id '{call_id}'")
                if record.status != "emitted":
                    raise ValueError(f"Direct tool call '{call_id}' is no longer pending")
                if record.result_delivery_mode != "mcp_deferred_result":
                    raise ValueError(
                        f"Direct tool call '{call_id}' does not use deferred MCP result delivery"
                    )
                if int(record.resume_stream_offset or 0) <= 0:
                    raise ValueError(
                        f"Direct tool call '{call_id}' has no provider stream resume cursor"
                    )
                records.append(record)
                normalized_results.append((record, item))

            target_tabs = {record.provider_worker_id for record in records}
            job_ids = {record.job_id for record in records}
            resume_offsets = {record.resume_stream_offset for record in records}
            root_ids = {record.root_session_id for record in records if record.root_session_id}
            if len(target_tabs) != 1:
                raise ValueError("Deferred direct tool results require different provider tabs")
            if len(job_ids) != 1:
                raise ValueError("Deferred direct tool results belong to different provider jobs")
            if len(resume_offsets) != 1:
                raise ValueError("Deferred direct tool results have different stream cursors")
            if len(root_ids) > 1:
                raise ValueError("Deferred direct tool results belong to different root sessions")

            for record, item in normalized_results:
                record.result_output = item.get("output", "")
                record.result_is_error = bool(item.get("is_error") is True)
                record.result_error = str(item.get("error") or "").strip()
                record.status = "completed"
                record.touch()

            for root_id in root_ids:
                root = self._roots.get(root_id)
                if root is None or root.status != "waiting_tool":
                    continue
                has_pending = any(
                    call.root_session_id == root_id and call.status == "emitted"
                    for call in self._direct_tool_calls.values()
                )
                if not has_pending:
                    root.status = "active"
                    root.touch()

            try:
                self._save_to_disk(require_success=True)
            except RuntimeError:
                # Keep durable disk state authoritative if final client results could
                # not be committed; callers must see the failure and retry safely.
                self.refresh_from_disk()
                raise
            return {
                "provider_worker_id": next(iter(target_tabs)),
                "job_id": next(iter(job_ids)),
                "resume_stream_offset": next(iter(resume_offsets)),
            }

    def complete_direct_tool_calls_batch(self, call_ids: List[str]) -> int:
        """Atomically consume direct-provider call IDs and return their physical tab."""

        if not call_ids:
            raise ValueError("Empty direct tool result continuation")
        self.refresh_from_disk()
        with self._lock:
            seen: set[str] = set()
            records: List[DirectToolContinuation] = []
            for call_id in call_ids:
                if call_id in seen:
                    raise ValueError(f"Repeated call_id '{call_id}' in continuation")
                seen.add(call_id)
                record = self._direct_tool_calls.get(call_id)
                if record is None:
                    raise ValueError(f"No direct tool call found for call_id '{call_id}'")
                if record.status != "emitted":
                    raise ValueError(f"Direct tool call '{call_id}' is no longer pending")
                if record.result_delivery_mode != "browser_continuation":
                    raise ValueError(
                        f"Direct tool call '{call_id}' requires deferred MCP result delivery"
                    )
                records.append(record)

            target_tabs = {record.provider_worker_id for record in records}
            if len(target_tabs) != 1:
                raise ValueError("Direct tool results require different provider tabs")
            root_ids = {record.root_session_id for record in records if record.root_session_id}
            if len(root_ids) > 1:
                raise ValueError("Direct tool results belong to different root sessions")

            for record in records:
                record.status = "completed"
                record.touch()
            for root_id in root_ids:
                root = self._roots.get(root_id)
                if root is None or root.status != "waiting_tool":
                    continue
                has_pending = any(
                    call.root_session_id == root_id and call.status == "emitted"
                    for call in self._direct_tool_calls.values()
                )
                if not has_pending:
                    root.status = "active"
                    root.touch()
            self._save_to_disk()
            return next(iter(target_tabs))

    def deliver_tool_result(self, result: ToolResultEnvelope) -> WorkerLease:
        with self._lock:
            lease = self._validate_tool_result_locked(result)

            # An identical replay has no side effects.
            if result.call_id in self._tool_results:
                return lease
            self._apply_tool_result_locked(result, lease)
            self._save_to_disk()
            return lease

    def _apply_tool_result_locked(self, result: ToolResultEnvelope, lease: WorkerLease) -> None:
        """Apply a prevalidated result with no I/O; caller holds _lock."""
        result.status = "completed"
        self._tool_results[result.call_id] = result
        lease.pending_call_ids.remove(result.call_id)
        if not lease.pending_call_ids:
            lease.state = "running"
        lease.touch()

        root = self._roots.get(lease.root_session_id)
        if root:
            has_pending = any(
                l.pending_call_ids for l in self._worker_leases.values()
                if l.root_session_id == root.root_session_id
            )
            if not has_pending and root.status == "waiting_tool":
                root.status = "active"
                root.touch()

    def _validate_tool_result_locked(self, result: ToolResultEnvelope) -> WorkerLease:
        """Validate one result without changing state; caller holds _lock."""
        lease_id = self._call_to_lease.get(result.call_id)
        if not lease_id:
            raise ValueError(f"No pending tool call found for call_id '{result.call_id}'")

        lease = self._worker_leases.get(lease_id)
        if not lease:
            raise ValueError(f"Worker lease '{lease_id}' associated with call_id '{result.call_id}' not found")

        call_env = self._tool_calls.get(result.call_id)
        if not call_env:
            raise ValueError(f"Tool call '{result.call_id}' has no registered envelope")
        if call_env.root_session_id != result.root_session_id:
            raise ValueError(f"Root session mismatch for call_id '{result.call_id}'")
        if call_env.worker_session_id != result.worker_session_id:
            raise ValueError(f"Worker session mismatch for call_id '{result.call_id}'")

        root = self._roots.get(result.root_session_id)
        if root and root.owner_type and result.source_owner and root.owner_type != result.source_owner:
            raise ValueError(f"Source owner mismatch for call_id '{result.call_id}': expected '{root.owner_type}', got '{result.source_owner}'")

        existing_result = self._tool_results.get(result.call_id)
        if existing_result is not None:
            if existing_result.output == result.output and existing_result.is_error == result.is_error:
                return lease
            raise ValueError(f"Conflicting duplicate result for call_id '{result.call_id}'")

        if lease.state != "waiting_client_tool" or result.call_id not in lease.pending_call_ids or call_env.status != "emitted":
            raise ValueError(f"Tool call '{result.call_id}' is no longer pending")
        return lease

    def deliver_tool_results_batch(self, results: List[ToolResultEnvelope]) -> WorkerLease:
        """Preflight a single-worker continuation before making any changes."""
        if not results:
            raise ValueError("Empty tool result continuation")
        with self._lock:
            seen: set[str] = set()
            lease_ids: set[str] = set()
            for result in results:
                if result.call_id in seen:
                    raise ValueError(f"Repeated call_id '{result.call_id}' in continuation")
                seen.add(result.call_id)
                lease = self._validate_tool_result_locked(result)
                lease_ids.add(lease.worker_session_id)
            if len(lease_ids) != 1:
                raise ValueError("Tool results span multiple worker leases; separate continuations are required")
            lease = self._worker_leases[next(iter(lease_ids))]
            if lease.provider_worker_id is None:
                raise ValueError("Worker lease has no dispatch target tab")
            for result in results:
                if result.call_id not in self._tool_results:
                    self._apply_tool_result_locked(result, lease)
            self._save_to_disk()
            return lease

    def get_tool_call(self, call_id: str) -> Optional[ToolCallEnvelope]:
        with self._lock:
            return self._tool_calls.get(call_id)

    def get_tool_result(self, call_id: str) -> Optional[ToolResultEnvelope]:
        with self._lock:
            return self._tool_results.get(call_id)

    def find_lease_by_call_id(self, call_id: str) -> Optional[WorkerLease]:
        with self._lock:
            w_id = self._call_to_lease.get(call_id)
            return self._worker_leases.get(w_id) if w_id else None

    # -------------------------------------------------------------------------
    # Cancellation Cascade
    # -------------------------------------------------------------------------

    def cancel_root_session(self, root_session_id: str) -> None:
        with self._lock:
            root = self._roots.get(root_session_id)
            if not root:
                return
            root.status = "cancelled"
            root.touch()

            for lease in self._worker_leases.values():
                if lease.root_session_id == root_session_id and lease.state not in ("completed", "failed", "cancelled"):
                    lease.state = "cancelled"
                    lease.touch()

            # Clean legacy edge
            for hub_tab, r_id in list(self._hub_tab_to_root.items()):
                if r_id == root_session_id:
                    try:
                        from openai_bridge import hijacked_sessions
                        hijacked_sessions.pop(hub_tab, None)
                    except Exception:
                        pass

            self._save_to_disk()


# Singleton management
_BROKER_INSTANCE: Optional[DelegationBroker] = None
_BROKER_LOCK = threading.Lock()


def get_delegation_broker() -> DelegationBroker:
    global _BROKER_INSTANCE
    with _BROKER_LOCK:
        if _BROKER_INSTANCE is None:
            _BROKER_INSTANCE = DelegationBroker()
        return _BROKER_INSTANCE


def reset_delegation_broker(clear_disk: bool = True) -> None:
    global _BROKER_INSTANCE
    with _BROKER_LOCK:
        if clear_disk and _BROKER_INSTANCE is not None:
            try:
                _BROKER_INSTANCE._persistence_path.unlink(missing_ok=True)
            except Exception:
                pass
        elif clear_disk:
            try:
                _default_persistence_path().unlink(missing_ok=True)
            except Exception:
                pass
        _BROKER_INSTANCE = None
