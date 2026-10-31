# bridge_core/behavior/delegation_broker.py
"""Thread-safe Delegation Broker and state manager for Root Sessions and Worker Leases."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from bridge_core.logger import log_to_file
from .session_models import (
    RootInteractionSession,
    WorkerLease,
    ToolCallEnvelope,
    ToolResultEnvelope,
)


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
        self._hub_tab_to_root: Dict[int, str] = {}

        if persistence_path:
            self._persistence_path = Path(persistence_path)
        else:
            base_dir = Path(".gpt-agent") / "swarm"
            self._persistence_path = base_dir / "behavior_sessions.json"

        self._load_from_disk()

    # -------------------------------------------------------------------------
    # Persistence
    # -------------------------------------------------------------------------

    def _save_to_disk(self) -> None:
        try:
            self._persistence_path.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "version": 1,
                "roots": {k: v.model_dump() for k, v in self._roots.items()},
                "worker_leases": {k: v.model_dump() for k, v in self._worker_leases.items()},
                "call_to_lease": self._call_to_lease,
                "tool_calls": {k: v.model_dump() for k, v in self._tool_calls.items()},
                "tool_results": {k: v.model_dump() for k, v in self._tool_results.items()},
                "hub_tab_to_root": {str(k): v for k, v in self._hub_tab_to_root.items()},
            }
            tmp_path = self._persistence_path.with_suffix(".tmp")
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            tmp_path.replace(self._persistence_path)
        except Exception as e:
            log_to_file(f"[DelegationBroker] Failed to persist state: {e}")

    def _load_from_disk(self) -> None:
        if not self._persistence_path.exists():
            return
        try:
            with open(self._persistence_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            with self._lock:
                for k, v in data.get("roots", {}).items():
                    self._roots[k] = RootInteractionSession.model_validate(v)
                for k, v in data.get("worker_leases", {}).items():
                    lease = WorkerLease.model_validate(v)
                    self._worker_leases[k] = lease
                    self._job_to_lease[lease.job_id] = k
                self._call_to_lease = data.get("call_to_lease", {})
                for k, v in data.get("tool_calls", {}).items():
                    self._tool_calls[k] = ToolCallEnvelope.model_validate(v)
                for k, v in data.get("tool_results", {}).items():
                    self._tool_results[k] = ToolResultEnvelope.model_validate(v)
                for k, v in data.get("hub_tab_to_root", {}).items():
                    self._hub_tab_to_root[int(k)] = v
        except Exception as e:
            log_to_file(f"[DelegationBroker] Failed to load persisted state: {e}")
            try:
                corrupted_backup = self._persistence_path.with_name(
                    f"{self._persistence_path.name}.corrupted.{int(time.time())}"
                )
                self._persistence_path.rename(corrupted_backup)
                log_to_file(f"[DelegationBroker] Quarantined corrupted state to {corrupted_backup}")
            except Exception:
                pass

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
        connector_name: str = "Codex Native2",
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
            if envelope.call_id in self._call_to_lease or envelope.call_id in self._tool_calls:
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
                Path(".gpt-agent/swarm/behavior_sessions.json").unlink(missing_ok=True)
            except Exception:
                pass
        _BROKER_INSTANCE = None
