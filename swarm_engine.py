import time
import uuid
import logging
import json
import hashlib
import os
import pathlib
import copy
import tempfile
import asyncio
import threading
import subprocess
from typing import Dict, List, Optional, Any, Union
from dataclasses import dataclass, field, asdict
from bridge_core.console_ribbon import RuntimeLogFormatter, print_section_banner
from bridge_core.profile_routing import DEFAULT_PROFILE_ID, normalize_profile_id

# Setup logger
logger = logging.getLogger("backendos.swarm")
harvest_logger = logging.getLogger("backendos.harvest")

WORKER_HEARTBEAT_INTERVAL_SECONDS = 30
WORKER_STALE_TTL_SECONDS = 120
WORKER_REAPER_INTERVAL_SECONDS = 30
MANUAL_CLIENT_REGISTRATION_KIND = "client"
VALID_REGISTRATION_KINDS = frozenset({"client", "worker", "hub", "electron"})


class ClientRegistrationConflict(RuntimeError):
    """Raised when a second manual Client tries to claim the primary route."""

    def __init__(self, active_tab_id: int, provider: Optional[str] = None):
        self.active_tab_id = int(active_tab_id)
        self.provider = provider
        super().__init__(
            f"Manual Client already registered on tab {self.active_tab_id}"
        )


def _normalize_registration_kind(value: Optional[str]) -> Optional[str]:
    """Normalize an explicit registration kind without changing legacy callers."""
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if not normalized:
        return None
    if normalized not in VALID_REGISTRATION_KINDS:
        raise ValueError(f"Unsupported registration kind: {value!r}")
    return normalized

if not logger.handlers:
    c_handler = logging.StreamHandler()
    c_handler.setFormatter(RuntimeLogFormatter())
    logger.addHandler(c_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

if not harvest_logger.handlers:
    try:
        base = pathlib.Path(__file__).parent / ".gpt-agent" / "swarm"
        base.mkdir(parents=True, exist_ok=True)
        h_handler = logging.FileHandler(base / "harvest.log", encoding="utf-8")
        h_handler.setFormatter(logging.Formatter('[%(asctime)s] %(message)s', datefmt="%Y-%m-%d %H:%M:%S"))
        harvest_logger.addHandler(h_handler)
        harvest_logger.setLevel(logging.INFO)
    except Exception as e:
        logger.error(f"Failed to setup harvest logger: {e}")

def get_swarm_persistence_path() -> pathlib.Path:
    base = pathlib.Path(__file__).parent / ".gpt-agent" / "swarm"
    base.mkdir(parents=True, exist_ok=True)
    return base / "swarm_state.json"

def log_harvest(tab_id: int, role: str, text: str):
    """Log raw harvested text to a file for diagnostics, similar to old host.log"""
    harvest_logger.info(f"HARVEST (Tab {tab_id}, Role {role}): {repr(text)}")

@dataclass
class SwarmTab:
    tab_id: int
    role: str
    last_seen: float
    status: str = "idle"  # idle, busy, locked
    external_webhook: Optional[str] = None
    webhook_secret: Optional[str] = None
    webhook_header: Optional[str] = "X-BackendOSSwarm-Signature"
    current_task_payload: Optional[Dict] = None
    current_mission: Optional[str] = None
    connection_id: Optional[int] = None
    stream_external_enabled: bool = False
    provider: Optional[str] = None
    # None preserves the legacy initial system/tool prompt behavior. Client
    # registration may explicitly opt out for an already-active provider tab.
    include_system_prompt: Optional[bool] = None
    # A manual Client is the singleton primary browser session selected from
    # the popup. Provisioned workers deliberately omit this marker so they
    # retain the existing multi-tab lifecycle.
    registration_kind: Optional[str] = None
    registration_id: Optional[str] = None
    # Electron-owned browser session identity.  None keeps legacy Extension
    # registrations backward-compatible; Electron defaults to "default".
    profile_id: Optional[str] = None
    profile_name: Optional[str] = None
    capabilities: Dict[str, Any] = field(default_factory=dict)
    supports_vision: bool = False

    
@dataclass
class SwarmTask:
    task_id: str
    mission_id: str
    tab_id: int
    role: str
    instruction: str
    submit_enabled: bool = True
    status: str = "pending"  # pending, assigned, completed
    result: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    # Dependency Injection Fields
    depends_on: List[int] = field(default_factory=list)
    template: Optional[str] = None
    inject_policy: str = "append"  # "append" or "replace"
    context_max_chars: int = 12000
    injected: bool = False

@dataclass
class SwarmMission:
    mission_id: str
    step_id: str
    required_tabs: List[int]
    tasks: Dict[int, SwarmTask] = field(default_factory=dict)  # tab_id -> task
    results: Dict[int, str] = field(default_factory=dict)      # tab_id -> result text
    created_at: float = field(default_factory=time.time)
    status: str = "active"

class SwarmEngine:
    def __init__(self, persistence_path: Optional[Any] = None):
        self.lock = threading.RLock()
        # Electron workers keep one bounded long-poll open while idle.  Use the
        # same lock that owns ``pending_injections`` so a queue write cannot be
        # missed between its state check and the wait.  The public Extension
        # endpoints remain non-blocking unless they explicitly opt into the
        # bounded wait path.
        self._pending_task_condition = threading.Condition(self.lock)
        self.tabs: Dict[int, SwarmTab] = {}
        self.role_map: Dict[str, int] = {}
        
        self.active_mission: Optional[SwarmMission] = None
        
        self.pending_injections: Dict[int, List[Dict[str, Any]]] = {}
        # Physical browser retirement is asynchronous at the extension
        # boundary. Keep each command until the source tab unregisters so a
        # service-worker restart or missed SSE frame cannot strand the old tab.
        self.pending_tab_retirements: Dict[int, Dict[str, Any]] = {}
        self.mission_queue: List[Dict[str, Any]] = []
        
        self.hub_tab_id: Optional[int] = None
        
        # In-memory queues for specific systems
        self.qa_handoffs: List[Dict[str, str]] = [] # For watchdog IPC
        
        self.persistence_path = pathlib.Path(persistence_path) if persistence_path is not None else get_swarm_persistence_path()
        self.external_results: Dict[str, Any] = {} # job_id -> result data
        self.external_callbacks: Dict[str, str] = {} # job_id -> callback_url
        self.external_webhook_secrets: Dict[str, str] = {} # job_id -> webhook_secret
        self.external_parent_tabs: Dict[str, int] = {} # job_id -> parent_tab_id
        self.external_job_metadata: Dict[str, Dict[str, Any]] = {} # job_id -> {one_shot, ...}
        self._state_writer_condition = threading.Condition()
        self._pending_state = None
        self._state_writer_stop = False
        self._state_writer_thread = None
        self._state_writer_started = False
        self.load_state()

        self._state_writer_started = True
        self._state_writer_thread = threading.Thread(
            target=self._state_writer_loop,
            name="swarm-state-writer",
            daemon=True,
        )
        self._state_writer_thread.start()

        # Do not trust persisted tabs after a restart; apply the same lease
        # cleanup used by the live reaper before accepting new work.
        with self.lock:
            stale_ids = self._cleanup_stale_tabs_no_lock()
            state_changed = bool(stale_ids)
            for tab in self.tabs.values():
                if tab.current_task_payload:
                    orphaned_task_id = tab.current_task_payload.get("task_id")
                    logger.warning(
                        "SWARM: Clearing orphaned in-flight task %s from tab %s on engine startup",
                        orphaned_task_id,
                        tab.tab_id,
                    )
                    tab.current_task_payload = None
                    self._forget_external_job_no_lock(orphaned_task_id)
                    state_changed = True
            for tid, queue in list(self.pending_injections.items()):
                valid_queue = []
                for task in queue:
                    if isinstance(task, dict) and not task.get("submit_enabled", True):
                        logger.warning(
                            "SWARM: Dropping orphaned pending stream task %s from tab %s on engine startup",
                            task.get("task_id"),
                            tid,
                        )
                        self._forget_external_job_no_lock(task.get("task_id"))
                        state_changed = True
                    else:
                        valid_queue.append(task)
                self.pending_injections[tid] = valid_queue
        if state_changed:
            self.save_state()
        
        print_section_banner("Starting Swarm Engine")
        logger.info("Swarm Engine Initialized v1.1+Ext (Thread-Safe & Persistent)")

    def _snapshot_state_no_lock(self) -> Dict[str, Any]:
        return {
            "active_mission": asdict(self.active_mission) if self.active_mission else None,
            "hub_tab_id": self.hub_tab_id,
            "role_map": copy.deepcopy(self.role_map),
            "tabs": {tid: asdict(tab) for tid, tab in self.tabs.items()},
            "pending_injections": copy.deepcopy(self.pending_injections),
            "pending_tab_retirements": copy.deepcopy(self.pending_tab_retirements),
            "mission_queue": copy.deepcopy(self.mission_queue),
            "external_results": copy.deepcopy(self.external_results),
            "external_callbacks": copy.deepcopy(self.external_callbacks),
            "external_webhook_secrets": copy.deepcopy(self.external_webhook_secrets),
            "external_parent_tabs": copy.deepcopy(self.external_parent_tabs),
            "external_job_metadata": copy.deepcopy(self.external_job_metadata),
        }

    def save_state(self):
        """Queue the latest state for one ordered, atomic persistence writer."""
        try:
            with self.lock:
                state = self._snapshot_state_no_lock()
            with self._state_writer_condition:
                self._pending_state = state
                self._state_writer_condition.notify()
        except Exception as e:
            logger.error(f"SWARM: Failed to prepare state for saving: {e}")

    def _state_writer_loop(self):
        while True:
            with self._state_writer_condition:
                while self._pending_state is None and not self._state_writer_stop:
                    self._state_writer_condition.wait()

                if self._pending_state is None and self._state_writer_stop:
                    return

                state = self._pending_state
                self._pending_state = None

            self._write_state_to_disk(state)

    def stop_state_writer(self):
        with self._state_writer_condition:
            self._state_writer_stop = True
            self._state_writer_condition.notify()

        if self._state_writer_thread and self._state_writer_thread.is_alive():
            self._state_writer_thread.join(timeout=2.0)

    def _write_state_to_disk(self, state):
        temp_path = None
        try:
            self.persistence_path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_path = tempfile.mkstemp(
                prefix=f".{self.persistence_path.name}.",
                suffix=".tmp",
                dir=str(self.persistence_path.parent),
            )
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_path, self.persistence_path)
            temp_path = None
        except Exception as e:
            logger.error(f"SWARM: Failed to write state to disk: {e}")
        finally:
            if temp_path:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass

    def load_state(self):
        """Load engine state from disk"""
        if not self.persistence_path.exists():
            return
        try:
            with open(self.persistence_path, 'r', encoding='utf-8') as f:
                state = json.load(f)
            
            self.hub_tab_id = state.get("hub_tab_id")
            self.role_map = state.get("role_map", {})
            # role label -> tab_id (NOT used for dispatch routing)
            self.pending_injections = state.get("pending_injections", {})
            raw_retirements = state.get("pending_tab_retirements", {})
            self.pending_tab_retirements = {}
            if isinstance(raw_retirements, dict):
                for raw_old_tab_id, raw_command in raw_retirements.items():
                    try:
                        old_tab_id = int(raw_old_tab_id)
                        command = raw_command if isinstance(raw_command, dict) else {}
                    except (TypeError, ValueError):
                        continue
                    raw_replacement_tab_id = command.get("replacement_tab_id")
                    try:
                        replacement_tab_id = (
                            int(raw_replacement_tab_id)
                            if raw_replacement_tab_id is not None
                            else None
                        )
                    except (TypeError, ValueError):
                        continue
                    if replacement_tab_id is not None and old_tab_id == replacement_tab_id:
                        continue
                    self.pending_tab_retirements[old_tab_id] = {
                        "old_tab_id": old_tab_id,
                        "replacement_tab_id": replacement_tab_id,
                        "reason": str(command.get("reason") or "context_compaction"),
                        "created_at": float(command.get("created_at") or time.time()),
                    }
            self.mission_queue = state.get("mission_queue", [])
            self.external_results = state.get("external_results", {})
            self.external_callbacks = state.get("external_callbacks", {})
            self.external_webhook_secrets = state.get("external_webhook_secrets", {})
            self.external_parent_tabs = state.get("external_parent_tabs", {})
            self.external_job_metadata = state.get("external_job_metadata", {})
            
            # Reconstruct Dataclasses
            mission_data = state.get("active_mission")
            if mission_data:
                # ---- Backward compat: old save had role-keyed tasks/results/required_roles
                if "required_tabs" not in mission_data and "required_roles" in mission_data:
                    # best-effort convert required_roles -> required_tabs using role_map
                    required_tabs = []
                    for r in mission_data.get("required_roles", []):
                        tid = state.get("role_map", {}).get(r)
                        if tid is not None:
                            required_tabs.append(int(tid))
                    mission_data["required_tabs"] = required_tabs

                # tasks may have string keys after JSON; normalize to int keys
                raw_tasks = mission_data.get("tasks", {})
                tasks = {}
                for k, t in raw_tasks.items():
                    try:
                        tab_id = int(k)
                        # if older task lacked tab_id, inject from key
                        if "tab_id" not in t:
                            t["tab_id"] = tab_id
                        tasks[tab_id] = SwarmTask(**t)
                    except Exception:
                        # ignore any non-tab keys from older state
                        continue

                # results normalize int keys
                raw_results = mission_data.get("results", {})
                results = {}
                for k, v in raw_results.items():
                    try:
                        results[int(k)] = v
                    except Exception:
                        continue

                self.active_mission = SwarmMission(
                    mission_id=mission_data["mission_id"],
                    step_id=mission_data["step_id"],
                    required_tabs=[int(x) for x in mission_data.get("required_tabs", [])],
                    tasks=tasks,
                    results=results,
                    created_at=mission_data.get("created_at", time.time()),
                    status=mission_data.get("status", "active")
                )
            
            tabs_data = state.get("tabs", {})
            self.tabs = {}
            for tid, tdata in tabs_data.items():
                self.tabs[int(tid)] = SwarmTab(
                    tab_id=tdata.get("tab_id"),
                    role=tdata.get("role"),
                    last_seen=tdata.get("last_seen"),
                    status=tdata.get("status", "idle"),
                    current_mission=tdata.get("current_mission"),
                    external_webhook=tdata.get("external_webhook"),
                    webhook_secret=tdata.get("webhook_secret"),
                     webhook_header=tdata.get("webhook_header", "X-BackendOSSwarm-Signature"),
                       current_task_payload=tdata.get("current_task_payload"),
                     stream_external_enabled=bool(tdata.get("stream_external_enabled", False)),
                     provider=tdata.get("provider"),
                     include_system_prompt=tdata.get("include_system_prompt"),
                     registration_kind=_normalize_registration_kind(
                         tdata.get("registration_kind")
                     ),
                      registration_id=tdata.get("registration_id"),
                      profile_id=tdata.get("profile_id"),
                      profile_name=tdata.get("profile_name"),
                 )

            
            # CRITICAL FIX: Convert pending_injections keys to int as JSON makes them strings
            pi_data = state.get("pending_injections", {})
            self.pending_injections = {int(tid): queue for tid, queue in pi_data.items()}
            
            logger.info("SWARM: State restored from disk.")
        except Exception as e:
            logger.error(f"SWARM: Failed to load state: {e}")
            import traceback
            traceback.print_exc()

    def register_tab(self, tab_id: int, role: str, connection_id: Optional[int] = None, external_webhook: Optional[str] = None, webhook_secret: Optional[str] = None, webhook_header: Optional[str] = "X-BackendOSSwarm-Signature", stream_external_enabled: Optional[bool] = None, provider: Optional[str] = None, include_system_prompt: Optional[bool] = None, registration_kind: Optional[str] = None, registration_id: Optional[str] = None, profile_id: Optional[str] = None, profile_name: Optional[str] = None) -> bool:
        """Register a worker tab with a role and optional connection_id (for multi-user isolation)"""
        with self.lock:
            # Parse role - if it starts with "role:", strip it
            clean_role = role.replace("role:", "").strip()
            tab_id = int(tab_id) # Force int
            previous_tab = self.tabs.get(tab_id)
            normalized_registration_kind = _normalize_registration_kind(registration_kind)
            normalized_profile_id = normalize_profile_id(profile_id)
            if normalized_profile_id is None and previous_tab is not None:
                normalized_profile_id = previous_tab.profile_id
            if normalized_registration_kind == "electron" and normalized_profile_id is None:
                normalized_profile_id = DEFAULT_PROFILE_ID
            normalized_profile_name = str(profile_name or "").strip()[:80] or None
            if normalized_profile_name is None and previous_tab is not None:
                normalized_profile_name = previous_tab.profile_name
            if normalized_profile_id == DEFAULT_PROFILE_ID and normalized_profile_name is None:
                normalized_profile_name = "Default"

            # Compatibility re-registration (for example Client -> Hub during
            # delegation) does not send a kind. Preserve the ownership marker
            # on the same physical tab instead of accidentally freeing the
            # manual-client slot.
            if normalized_registration_kind is None and previous_tab is not None:
                normalized_registration_kind = _normalize_registration_kind(
                    previous_tab.registration_kind
                )
            if (
                registration_id is None
                and previous_tab is not None
                and normalized_registration_kind
                == _normalize_registration_kind(previous_tab.registration_kind)
            ):
                # Role-only compatibility re-registration (for example a
                # provider tab becoming a Hub) must not erase the physical-host
                # incarnation marker used to reject stale unregisters.
                registration_id = previous_tab.registration_id

            # A stale Client must not block a newly opened manual Client. Do
            # this before the singleton check, while retaining the normal
            # heartbeat lease contract for every other registration type.
            stale_ids = self._cleanup_stale_tabs_no_lock()
            if stale_ids:
                self.save_state()
                previous_tab = self.tabs.get(tab_id)

            if normalized_registration_kind == MANUAL_CLIENT_REGISTRATION_KIND:
                active_client = next(
                    (
                        tab
                        for existing_tab_id, tab in self.tabs.items()
                        if existing_tab_id != tab_id
                        and tab.registration_kind == MANUAL_CLIENT_REGISTRATION_KIND
                    ),
                    None,
                )
                if active_client is not None:
                    raise ClientRegistrationConflict(
                        active_tab_id=active_client.tab_id,
                        provider=active_client.provider,
                    )
            
            # P3 Fix: Also scrub by connection_id to ensure clean state per session
            # (Though tab_id is globally unique, connection tracking helps lookup)
            
            # CLEANUP: Remove this tab from any previous roles
            roles_to_remove = [r for r, tid in self.role_map.items() if tid == tab_id]
            for r in roles_to_remove:
                del self.role_map[r]
                logger.info(f"SWARM: Tab {tab_id} removed from role '{r}' (Switching to '{clean_role}')")
            
            if clean_role == "swarm_hub" or clean_role == "hub":
                self.hub_tab_id = tab_id
                logger.info(f"SWARM: HUB registered at Tab {tab_id}")
            
            if stream_external_enabled is None:
                stream_external_enabled = bool(
                    previous_tab.stream_external_enabled
                    if previous_tab is not None
                    else False
                )
            if provider is None and previous_tab is not None:
                provider = previous_tab.provider
            if (
                include_system_prompt is None
                and previous_tab is not None
                and clean_role == previous_tab.role
            ):
                include_system_prompt = previous_tab.include_system_prompt
            same_incarnation = bool(
                previous_tab is not None
                and normalized_registration_kind
                == _normalize_registration_kind(previous_tab.registration_kind)
                and registration_id == previous_tab.registration_id
            )
            self.tabs[tab_id] = SwarmTab(
                tab_id=tab_id, 
                role=clean_role, 
                last_seen=time.time(),
                # Registration is also used as an idempotent host refresh.  A
                # same-incarnation refresh must not erase the exact task
                # ownership needed by /swarm/streams/complete; otherwise the
                # terminal ACK becomes indistinguishable from a stale ACK and
                # the next client turn can strand behind inconsistent host
                # state.  A genuinely new incarnation still starts clean and
                # host lifecycle hooks retain authority to clean old state.
                status=previous_tab.status if same_incarnation else "idle",
                current_task_payload=(
                    previous_tab.current_task_payload if same_incarnation else None
                ),
                current_mission=(
                    previous_tab.current_mission if same_incarnation else None
                ),
                connection_id=connection_id,
                external_webhook=external_webhook,
                webhook_secret=webhook_secret,
                webhook_header=webhook_header,
                stream_external_enabled=bool(stream_external_enabled),
                provider=provider,
                include_system_prompt=include_system_prompt,
                registration_kind=normalized_registration_kind,
                registration_id=registration_id,
                profile_id=normalized_profile_id,
                profile_name=normalized_profile_name,
            )
            self.role_map[clean_role] = tab_id
            
            # Init pending queue ONLY if not exists to avoid wiping tasks on re-register
            if tab_id not in self.pending_injections:
                self.pending_injections[tab_id] = []
                
            self.save_state()
            logger.info(f"SWARM: Worker '{clean_role}' registered at Tab {tab_id}")
            return True

    def _forget_external_job_no_lock(self, job_id: Optional[str]) -> None:
        if not job_id:
            return
        self.external_callbacks.pop(job_id, None)
        self.external_webhook_secrets.pop(job_id, None)
        self.external_parent_tabs.pop(job_id, None)
        self.external_job_metadata.pop(job_id, None)

    def _remove_tab_no_lock(self, tab_id: int) -> bool:
        """Remove a tab and all queue/lock state owned by it."""
        tab_id = int(tab_id)
        tab = self.tabs.pop(tab_id, None)
        queued_tasks = self.pending_injections.pop(tab_id, [])
        cleared_retirement = self.pending_tab_retirements.pop(tab_id, None)

        for role, mapped_tab_id in list(self.role_map.items()):
            if mapped_tab_id == tab_id:
                del self.role_map[role]

        if self.hub_tab_id == tab_id:
            self.hub_tab_id = None

        if tab:
            current_task = tab.current_task_payload or {}
            current_task_id = current_task.get("task_id")
            self._forget_external_job_no_lock(current_task_id)
            if self.active_mission and tab_id in self.active_mission.tasks:
                mission_task = self.active_mission.tasks[tab_id]
                if mission_task.status not in {"completed", "cancelled"}:
                    mission_task.status = "cancelled"
                    mission_task.result = "[CANCELLED: worker tab unavailable]"
                    self.active_mission.results[tab_id] = mission_task.result
        for task in queued_tasks:
            if isinstance(task, dict):
                self._forget_external_job_no_lock(task.get("task_id"))

        # Do not leave an active mission waiting forever for a worker that was
        # explicitly closed or expired. The cancellation above becomes the
        # worker's terminal result and may complete aggregation immediately.
        if self.active_mission:
            self._check_aggregation_no_lock()

        return tab is not None or bool(queued_tasks) or cleared_retirement is not None

    def _cleanup_stale_tabs_no_lock(self, now: Optional[float] = None) -> List[int]:
        now = time.time() if now is None else now
        stale_ids = [
            tab_id
            for tab_id, tab in self.tabs.items()
            if now - tab.last_seen >= WORKER_STALE_TTL_SECONDS
        ]
        for tab_id in stale_ids:
            logger.warning("SWARM: Removing stale worker tab %s after %ss without heartbeat", tab_id, WORKER_STALE_TTL_SECONDS)
            self._remove_tab_no_lock(tab_id)
        return stale_ids

    def reap_stale_tabs(self) -> List[int]:
        """Remove all tabs whose lease expired and persist the cleanup."""
        with self.lock:
            stale_ids = self._cleanup_stale_tabs_no_lock()
            if stale_ids:
                self.save_state()
            return stale_ids

    def unregister_tab(self, tab_id: int, registration_id: Optional[str] = None) -> bool:
        """Unregister a worker tab, guarded by its optional incarnation token."""
        tab_id = int(tab_id)
        with self.lock:
            current_tab = self.tabs.get(tab_id)
            if current_tab is not None and registration_id:
                current_registration_id = current_tab.registration_id
                if current_registration_id and current_registration_id != registration_id:
                    logger.warning(
                        "SWARM: Ignoring stale unregister for tab %s; "
                        "registration_id does not match the active incarnation",
                        tab_id,
                    )
                    return False
            existed = self._remove_tab_no_lock(tab_id)
            if existed:
                logger.info(f"SWARM: Tab {tab_id} unregistered")
                self.save_state()
                return True
            return False

    def schedule_tab_retirement(
        self,
        old_tab_id: int,
        replacement_tab_id: Optional[int],
        reason: str = "context_compaction",
    ) -> Dict[str, Any]:
        """Persist a source-tab close command until that tab unregisters."""
        old_tab_id = int(old_tab_id)
        replacement_tab_id = int(replacement_tab_id) if replacement_tab_id is not None else None
        if replacement_tab_id is not None and old_tab_id == replacement_tab_id:
            raise ValueError("old and replacement tab IDs must differ")

        with self.lock:
            command = {
                "old_tab_id": old_tab_id,
                "replacement_tab_id": replacement_tab_id,
                "reason": str(reason or "context_compaction"),
                "created_at": time.time(),
            }
            self.pending_tab_retirements[old_tab_id] = command
            self.save_state()
            return copy.deepcopy(command)

    def get_pending_tab_retirements(self) -> List[Dict[str, Any]]:
        """Return a stable snapshot for delivery on every SSE reconnect."""
        with self.lock:
            return [
                copy.deepcopy(command)
                for _, command in sorted(self.pending_tab_retirements.items())
            ]

    def dispatch_mission(self, mission_id: str, step_id: str, assignments: Dict[int, Any], mode: str = "overwrite", reject_if_busy: bool = True, max_queue: int = 50) -> Dict[str, Any]:
        """
        Hub calls this to assign tasks to workers with Flow Control.
        modes:
         - overwrite: (default) Always replaces active mission.
         - strict: specific check if busy -> reject.
         - queue: if busy -> enqueue.
        
        [STRICT TAB_ID MODE] assignments may be:
          - Dict[int, str]  (tab_id -> instruction)  [backward compatible]
          - Dict[int, dict] (tab_id -> {instruction, submit_enabled})
        Role-based dispatch is invalid.
        """
        with self.lock:
            # Check if busy (Active Mission exists AND not aggregated yet)
            is_busy = (self.active_mission is not None and self.active_mission.status == "active")

            if mode == "strict":
                if is_busy and reject_if_busy:
                    logger.warning(f"SWARM: Dispatch REJECTED (Strict Mode). Mission {self.active_mission.mission_id} is active.")
                    return {
                        "status": "error",
                        "error": "BUSY",
                        "active_mission_id": self.active_mission.mission_id
                    }
                # else fallback to overwrite logic if busy=False or reject_if_busy=False

            elif mode == "queue":
                if is_busy:
                    if len(self.mission_queue) >= max_queue:
                        return {"status": "error", "error": "QUEUE_FULL", "max_queue": max_queue}
                    
                    self.mission_queue.append({
                        "mission_id": mission_id,
                        "step_id": step_id,
                        # IMPORTANT: JSON turns int keys into strings. Store as list for stability.
                        "assignments": [
                            (
                                {
                                    "tab_id": int(tid), 
                                    "instruction": instr.get("instruction", ""), 
                                    "submit_enabled": bool(instr.get("submit_enabled", True)),
                                    "depends_on": instr.get("depends_on", []),
                                    "template": instr.get("template"),
                                    "inject_policy": instr.get("inject_policy", "append"),
                                    "context_max_chars": instr.get("context_max_chars", 12000)
                                }
                                if isinstance(instr, dict)
                                else {"tab_id": int(tid), "instruction": str(instr), "submit_enabled": True}
                            )
                            for tid, instr in assignments.items()
                        ],
                        "created_at": time.time()
                    })
                    self.save_state()
                    logger.info(f"SWARM: Mission {mission_id}/{step_id} QUEUED (Pos: {len(self.mission_queue)})")
                    return {
                        "status": "queued",
                        "position": len(self.mission_queue),
                        "mission_id": mission_id
                    }
                # else fallback to start immediately

            # DEFAULT / OVERWRITE / START IMMEDIATELY
            return self._start_mission_no_lock(mission_id, step_id, assignments)

    def _start_mission_no_lock(self, mission_id: str, step_id: str, assignments: Dict[int, Any]) -> Dict[str, Any]:
        """Helper to actually start a mission (create tasks, inject)"""
        # Only tabs with submit_enabled=True are required for aggregation.
        required_tabs: List[int] = []
        parsed_assignments = {} # tab_id -> {instruction, submit_enabled, depends_on, ...}
        
        # 1. Parse and validate structure
        for t, v in assignments.items():
            tab_id = int(t)
            if isinstance(v, dict):
                instruction = str(v.get("instruction", ""))
                submit_enabled = bool(v.get("submit_enabled", True))
                depends_on = [int(x) for x in v.get("depends_on", [])]
                template = v.get("template")
                inject_policy = v.get("inject_policy", "append")
                context_max_chars = int(v.get("context_max_chars", 12000))
            else:
                instruction = str(v)
                submit_enabled = True
                depends_on = []
                template = None
                inject_policy = "append"
                context_max_chars = 12000
                
            if submit_enabled:
                required_tabs.append(tab_id)
                
            parsed_assignments[tab_id] = {
                "instruction": instruction,
                "submit_enabled": submit_enabled,
                "depends_on": depends_on,
                "template": template,
                "inject_policy": inject_policy,
                "context_max_chars": context_max_chars
            }

        # 2. Validation (Fail Fast)
        all_tabs = set(parsed_assignments.keys())
        for tab_id, data in parsed_assignments.items():
            for dep_id in data["depends_on"]:
                if dep_id == tab_id:
                     return {"status": "error", "error": f"Tab {tab_id} depends on itself"}
                if dep_id not in all_tabs:
                    return {"status": "error", "error": f"Tab {tab_id} depends on unknown tab {dep_id}"}
                # Check if dependency is submit_enabled (otherwise it never finishes)
                if not parsed_assignments[dep_id]["submit_enabled"]:
                    return {"status": "error", "error": f"Tab {tab_id} depends on tab {dep_id} which has submit_enabled=False"}

        # TODO: Cycle detection if needed (for now assume DAG)

        self.active_mission = SwarmMission(
            mission_id=mission_id,
            step_id=step_id,
            required_tabs=required_tabs
        )
        
        tasks_created = 0
        tasks_blocked = 0
        missing_tabs = []
        blocked_tasks_info = []
        
        for tab_id, data in parsed_assignments.items():
            if tab_id not in self.tabs:
                missing_tabs.append(tab_id)
                continue
                
            role = self.tabs[tab_id].role
            task_id = f"{mission_id}_{step_id}_tab{tab_id}"
            
            depends_on = data["depends_on"]
            is_blocked = len(depends_on) > 0
            initial_status = "blocked" if is_blocked else "pending"
            
            # Create task object
            task = SwarmTask(
                task_id=task_id, 
                mission_id=mission_id, 
                tab_id=tab_id, 
                role=role, 
                instruction=data["instruction"],
                submit_enabled=data["submit_enabled"],
                depends_on=depends_on,
                template=data["template"],
                inject_policy=data["inject_policy"],
                context_max_chars=data["context_max_chars"],
                status=initial_status,
                injected=not is_blocked
            )
            self.active_mission.tasks[tab_id] = task
            
            if is_blocked:
                tasks_blocked += 1
                blocked_tasks_info.append({"tab_id": tab_id, "depends_on": depends_on})
                # DO NOT queue injection yet
                logger.info(f"SWARM: Tab {tab_id} BLOCKED waiting for {depends_on}")
            else:
                # --- HISTORICAL LOGIC GAP (Template ignored for non-blocked tasks) ---
                # Future Devs: If you want to strictly disable templates for the FIRST step of a mission
                # (meaning tasks with no 'depends_on' only get the raw instruction and ignore their templates),
                # comment out the "Build Final Prompt" block below, and use this instead:
                # final_prompt = data["instruction"] # <--- ORIGINAL LOGIC
                # ---------------------------------------------------------------------

                # 1. Build Final Prompt (Honor template even for non-blocked tasks)
                if data["template"]:
                    # No results yet, but template might have static parts or role placeholders
                    # (Note: app.py already resolved direct Role -> ID in template strings)
                    context = self._render_template(data["template"], [], instruction=data["instruction"])
                    if data["inject_policy"] == "replace":
                        final_prompt = context
                    else:
                        final_prompt = f"{data['instruction']}\n\n{context}"
                else:
                    final_prompt = data["instruction"]

                # 2. Queue injection immediately
                self._queue_injection_no_lock(
                    tab_id=tab_id,
                    prompt=final_prompt,
                    mission_id=mission_id,
                    step_id=step_id,
                    role=role,
                    task_id=task_id,
                    submit_enabled=data["submit_enabled"],
                )
                tasks_created += 1
            
        self.save_state()
        logger.info(f"SWARM: Mission STARTED. Created: {tasks_created}, Blocked: {tasks_blocked}")
        
        return {
            "status": "ok",
            "mission_id": mission_id,
            "tasks_queued_immediate": tasks_created,
            "tasks_blocked": tasks_blocked,
            "blocked_tasks": blocked_tasks_info,
            "missing_tabs": missing_tabs
        }

    def _render_template(self, template: str, dep_tabs: List[int], instruction: Optional[str] = None) -> str:
        """Render template with results from dependent tabs and optional instruction"""
        text = template
        if instruction is not None:
            text = text.replace("{{instruction}}", instruction)
            text = text.replace("{{INSTRUCTION}}", instruction)

        for dep_id in dep_tabs:
            result = self.active_mission.results.get(dep_id, "")
            # Canonical placeholders
            text = text.replace(f"{{{{TAB_{dep_id}}}}}", result)
            text = text.replace(f"{{{{RESULT_{dep_id}}}}}", result)

            # XML / Tag style (Proactive Defense)
            text = text.replace(f"<TAB_{dep_id}/>", result)
            text = text.replace(f"<TAB_{dep_id}>", result)
            text = text.replace(f"</TAB_{dep_id}>", "") # Cleanup if GPT uses closing tag
            text = text.replace(f"<RESULT_{dep_id}/>", result)
            text = text.replace(f"<RES_{dep_id}/>", result)
            
            # Bracket / Delimiter style - Specific before General
            text = text.replace(f"[[TAB_{dep_id}]]", result)
            text = text.replace(f"[TAB_{dep_id}]", result)
            
            # AI Hallucination Compatibility Layer (Auto-fix common mistakes)
            # GPT often invents {{output_123}} or {{result_123}} despite spec.
            text = text.replace(f"{{{{output_{dep_id}}}}}", result)
            text = text.replace(f"{{{{OUTPUT_{dep_id}}}}}", result)
            text = text.replace(f"{{{{result_{dep_id}}}}}", result)
            text = text.replace(f"{{{{TASK_OUTPUT_{dep_id}}}}}", result) # NEW VARIANT
            
            # Another common hallucination: Python dict/list syntax
            text = text.replace(f"{{{{tabs[{dep_id}].output}}}}", result)
            text = text.replace(f"{{{{tabs[{dep_id}].result}}}}", result)

        # Advanced Hallucination: Index-based access {{depends_on[0].result}}
        for i, dep_id in enumerate(dep_tabs):
            result = self.active_mission.results.get(dep_id, "")
            text = text.replace(f"{{{{depends_on[{i}].result}}}}", result)
            text = text.replace(f"{{{{depends_on[{i}].output}}}}", result)

            # Another singular variant (task_ID.output)
            text = text.replace(f"{{{{task_{dep_id}.output}}}}", result)
            text = text.replace(f"{{{{task_{dep_id}.result}}}}", result)
            
        return text

    def _build_dependency_context(self, dep_tabs: List[int]) -> str:
        """Build default context if no template provided"""
        parts = ["## UPSTREAM RESULTS ##"]
        for dep_id in dep_tabs:
            role = self.tabs[dep_id].role if dep_id in self.tabs else "unknown"
            result = self.active_mission.results.get(dep_id, "")
            
            # Robust Delimiters
            block = f"<<<TAB_BEGIN id=\"TAB_{dep_id}\" role=\"{role}\">>>\n"
            block += f"{result}\n"
            block += f"<<<TAB_END id=\"TAB_{dep_id}\">>>"
            parts.append(block)
            
        return "\n\n".join(parts)

    def _unblock_ready_tasks_no_lock(self, changed_tab_id: Optional[int] = None):
        """Check all blocked tasks and unblock if dependencies are met"""
        if not self.active_mission:
            return

        completed_tabs = set(self.active_mission.results.keys())
        
        for tab_id, task in self.active_mission.tasks.items():
            if not task.injected and task.status == "blocked":
                # Check dependencies
                deps = set(task.depends_on)
                if deps.issubset(completed_tabs):
                    # UNBLOCK!
                    logger.info(f"SWARM: Unblocking Tab {tab_id} (Deps {task.depends_on} met)")
                    
                    # 1. Render Context
                    if task.template:
                        context = self._render_template(task.template, task.depends_on, instruction=task.instruction)
                    else:
                        context = self._build_dependency_context(task.depends_on)
                    
                    # Trimming (simple char limit)
                    if len(context) > task.context_max_chars:
                        context = context[:task.context_max_chars] + "...[TRUNCATED]"

                    # 2. Build Final Prompt
                    if task.inject_policy == "replace":
                        final_prompt = context
                    else:
                        final_prompt = f"{task.instruction}\n\n{context}"
                    
                    # 3. Inject
                    self._queue_injection_no_lock(
                        tab_id=tab_id,
                        prompt=final_prompt,
                        mission_id=task.mission_id,
                        step_id=self.active_mission.step_id,
                        role=task.role,
                        task_id=task.task_id,
                        submit_enabled=task.submit_enabled
                    )
                    
                    # 4. Update Status
                    task.injected = True
                    task.status = "pending"
                    
                    self.save_state()

    def queue_injection(self, tab_id: int, prompt: str):
        """Queue a prompt injection for a specific tab"""
        with self.lock:
            # Manual injections have no mission_id
            self._queue_injection_no_lock(tab_id, prompt)
        self.save_state()

    def enqueue_external_task(
        self,
        *,
        tab_id: int,
        text: str,
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Any = None,
        parallel_tool_calls: Optional[bool] = None,
        native_grammar_syntax_version: Optional[str] = None,
        client_job_id: Optional[str] = None,
        grammar_feedback_root_job_id: Optional[str] = None,
        grammar_feedback_attempt: Optional[int] = None,
        callback_url: Optional[str] = None,
        webhook_secret: Optional[str] = None,
        submit_enabled: bool = True,
        client_pacing_mode: str = "paced",
        parent_tab_id: Optional[int] = None,
        one_shot: bool = False,
        retire_tab_id: Optional[int] = None,
        is_new_tab: Optional[bool] = None,
        mention_connector: bool = True,
        connector_name: Optional[str] = None,
        client_tool_mcp_lane: bool = False,
        client_tool_result_mode: str = "browser_continuation",
        provider_model: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        gemini_mcp_enabled: Optional[bool] = None,
        gemini_file_upload_enabled: Optional[bool] = None,
        gemini_multi_block_tool_enabled: Optional[bool] = None,
        deepseek_file_upload_enabled: Optional[bool] = None,
        deepseek_multi_block_tool_enabled: Optional[bool] = None,
        qwen_file_upload_enabled: Optional[bool] = None,
        qwen_multi_block_tool_enabled: Optional[bool] = None,
        companion_tools_content: Optional[str] = None,
        companion_grammar_content: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Queue an external task without a loopback HTTP hop.

        The OpenAI request and SwarmEngine share one BackendOS process. Keeping
        this transaction at the authoritative owner avoids a self-HTTP request
        waiting on the same engine lock during local provider-host startup.
        The public endpoint uses the same method, so validation/idempotency
        semantics remain identical for external callers.
        """
        from bridge_core.native_grammar_profiles import resolve_native_grammar_profile, NativeGrammarProfileError
        try:
            grammar_id = (resolve_native_grammar_profile(native_grammar_syntax_version, strict=True).id
                          if native_grammar_syntax_version is not None else None)
        except NativeGrammarProfileError as exc:
            return {"status": "error", "code": "unsupported_native_grammar_profile",
                    "message": str(exc), "http_status": 400}
        tab_id = int(tab_id)
        job_id = client_job_id or f"ext_{uuid.uuid4().hex[:8]}"
        normalized_connector_name = str(connector_name or "").strip() or "backend os"
        normalized_client_tool_result_mode = (
            "mcp_deferred_result"
            if str(client_tool_result_mode or "").strip().lower() == "mcp_deferred_result"
            else "browser_continuation"
        )
        normalized_provider_model = str(provider_model or "").strip() or None
        normalized_reasoning_effort = str(reasoning_effort or "").strip().lower() or None
        normalized_client_pacing_mode = str(client_pacing_mode or "").strip().lower()
        if normalized_client_pacing_mode not in {"paced", "continuation", "feedback"}:
            normalized_client_pacing_mode = "paced"
        normalized_grammar_feedback_root_job_id = None
        normalized_grammar_feedback_attempt = None
        if grammar_feedback_root_job_id is not None or grammar_feedback_attempt is not None:
            normalized_grammar_feedback_root_job_id = str(
                grammar_feedback_root_job_id or ""
            ).strip()
            if (
                not normalized_grammar_feedback_root_job_id
                or len(normalized_grammar_feedback_root_job_id) > 256
            ):
                return {
                    "status": "error",
                    "code": "invalid_grammar_feedback_lineage",
                    "message": "grammar_feedback_root_job_id must be a non-empty value up to 256 characters",
                    "http_status": 400,
                }
            try:
                normalized_grammar_feedback_attempt = int(grammar_feedback_attempt)
            except (TypeError, ValueError):
                return {
                    "status": "error",
                    "code": "invalid_grammar_feedback_lineage",
                    "message": "grammar_feedback_attempt must be a positive integer",
                    "http_status": 400,
                }
            if not 1 <= normalized_grammar_feedback_attempt <= 64:
                return {
                    "status": "error",
                    "code": "invalid_grammar_feedback_lineage",
                    "message": "grammar_feedback_attempt must be between 1 and 64",
                    "http_status": 400,
                }
        request_fingerprint = hashlib.sha256(
            json.dumps(
                {
                    "tab_id": tab_id,
                    "text": text,
                    "tools": tools,
                    "tool_choice": tool_choice,
                    "parallel_tool_calls": parallel_tool_calls,
                    "native_grammar_syntax_version": grammar_id,
                    "grammar_feedback_root_job_id": normalized_grammar_feedback_root_job_id,
                    "grammar_feedback_attempt": normalized_grammar_feedback_attempt,
                    "callback_url": callback_url,
                    "webhook_secret": webhook_secret,
                    "submit_enabled": submit_enabled,
                    "client_pacing_mode": normalized_client_pacing_mode,
                    "parent_tab_id": parent_tab_id,
                    "one_shot": one_shot,
                    "retire_tab_id": retire_tab_id,
                    "mention_connector": bool(mention_connector),
                    "connector_name": normalized_connector_name,
                    "client_tool_mcp_lane": bool(client_tool_mcp_lane),
                    "client_tool_result_mode": normalized_client_tool_result_mode,
                    "provider_model": normalized_provider_model,
                    "reasoning_effort": normalized_reasoning_effort,
                },
                sort_keys=True,
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()

        with self.lock:
            if tab_id not in self.tabs:
                return {
                    "status": "error",
                    "code": "target_worker_not_registered",
                    "message": f"Target Worker Tab ID {tab_id} is not registered or has been closed.",
                    "http_status": 404,
                }

            # A duplicate bridge/parser stream can observe the same malformed
            # response concurrently.  A grammar-feedback attempt is logical
            # chain state, not merely a client-generated UUID: retain the first
            # enqueue as the authoritative correction and let later observers
            # join it instead of appending sibling feedback prompts.
            if normalized_grammar_feedback_root_job_id is not None:
                for existing_job_id, existing_metadata in self.external_job_metadata.items():
                    if not isinstance(existing_metadata, dict):
                        continue
                    if (
                        existing_metadata.get("grammar_feedback_root_job_id")
                        != normalized_grammar_feedback_root_job_id
                        or existing_metadata.get("grammar_feedback_attempt")
                        != normalized_grammar_feedback_attempt
                    ):
                        continue
                    if existing_metadata.get("tab_id") != tab_id:
                        return {
                            "status": "error",
                            "code": "grammar_feedback_lineage_owner_mismatch",
                            "message": "grammar feedback lineage is already active for a different worker",
                            "http_status": 409,
                        }
                    return {
                        "status": "ok",
                        "job_id": str(existing_job_id),
                        "tab_id": tab_id,
                        "idempotent": True,
                        "grammar_feedback_deduplicated": True,
                    }

            if job_id in self.external_results:
                return {
                    "status": "error",
                    "code": "external_job_completed",
                    "message": "External job_id has already completed",
                    "http_status": 409,
                }

            existing_metadata = self.external_job_metadata.get(job_id)
            if existing_metadata is not None:
                if (
                    existing_metadata.get("tab_id") == tab_id
                    and existing_metadata.get("request_fingerprint") == request_fingerprint
                ):
                    return {
                        "status": "ok",
                        "job_id": job_id,
                        "tab_id": tab_id,
                        "idempotent": True,
                    }
                return {
                    "status": "error",
                    "code": "external_job_in_progress",
                    "message": "client_job_id is already in progress",
                    "http_status": 409,
                }

            self._queue_injection_no_lock(
                tab_id=tab_id,
                prompt=text,
                mission_id=f"ext:{uuid.uuid4().hex[:6]}",
                step_id="external_step",
                task_id=job_id,
                submit_enabled=submit_enabled,
                client_pacing_mode=normalized_client_pacing_mode,
                retire_tab_id=retire_tab_id,
                tools=tools,
                tool_choice=tool_choice,
                parallel_tool_calls=parallel_tool_calls,
                native_grammar_syntax_version=grammar_id,
                is_new_tab=is_new_tab,
                mention_connector=mention_connector,
                connector_name=normalized_connector_name,
                client_tool_mcp_lane=client_tool_mcp_lane,
                client_tool_result_mode=normalized_client_tool_result_mode,
                provider_model=normalized_provider_model,
                reasoning_effort=normalized_reasoning_effort,
                gemini_mcp_enabled=gemini_mcp_enabled,
                gemini_file_upload_enabled=gemini_file_upload_enabled,
                gemini_multi_block_tool_enabled=gemini_multi_block_tool_enabled,
                deepseek_file_upload_enabled=deepseek_file_upload_enabled,
                deepseek_multi_block_tool_enabled=deepseek_multi_block_tool_enabled,
                qwen_file_upload_enabled=qwen_file_upload_enabled,
                qwen_multi_block_tool_enabled=qwen_multi_block_tool_enabled,
                companion_tools_content=companion_tools_content,
                companion_grammar_content=companion_grammar_content,
            )
            if callback_url:
                self.external_callbacks[job_id] = callback_url
            if webhook_secret:
                self.external_webhook_secrets[job_id] = webhook_secret
            if parent_tab_id:
                self.external_parent_tabs[job_id] = int(parent_tab_id)
            metadata = {
                "one_shot": bool(one_shot),
                "tab_id": tab_id,
                # Snapshot the physical host at enqueue. Timeout cleanup must
                # not quarantine a new incarnation that reused this tab ID.
                "registration_kind": getattr(self.tabs[tab_id], "registration_kind", "chrome_extension"),
                "registration_id": getattr(self.tabs[tab_id], "registration_id", ""),
                "client_pacing_mode": normalized_client_pacing_mode,
                "request_fingerprint": request_fingerprint,
            }
            if normalized_grammar_feedback_root_job_id is not None:
                metadata.update(
                    {
                        "grammar_feedback_root_job_id": normalized_grammar_feedback_root_job_id,
                        "grammar_feedback_attempt": normalized_grammar_feedback_attempt,
                    }
                )
            self.external_job_metadata[job_id] = metadata

        # Persist after releasing the engine lock. The state writer snapshots
        # the authoritative queue once, without holding the lock during fsync.
        self.save_state()
        return {"status": "ok", "job_id": job_id, "tab_id": tab_id}

    def _queue_injection_no_lock(
        self,
        tab_id: int,
        prompt: str,
        mission_id: Optional[str] = None,
        step_id: Optional[str] = None,
        role: Optional[str] = None,
        task_id: Optional[str] = None,
        submit_enabled: bool = True,
        client_pacing_mode: str = "paced",
        retire_tab_id: Optional[int] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Any = None,
        parallel_tool_calls: Optional[bool] = None,
        native_grammar_syntax_version: Optional[str] = None,
        is_new_tab: Optional[bool] = None,
        mention_connector: bool = True,
        connector_name: Optional[str] = None,
        client_tool_mcp_lane: bool = False,
        client_tool_result_mode: str = "browser_continuation",
        provider_model: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        gemini_mcp_enabled: Optional[bool] = None,
        gemini_file_upload_enabled: Optional[bool] = None,
        gemini_multi_block_tool_enabled: Optional[bool] = None,
        deepseek_file_upload_enabled: Optional[bool] = None,
        deepseek_multi_block_tool_enabled: Optional[bool] = None,
        qwen_file_upload_enabled: Optional[bool] = None,
        qwen_multi_block_tool_enabled: Optional[bool] = None,
        companion_tools_content: Optional[str] = None,
        companion_grammar_content: Optional[str] = None,
    ):
        """Internal helper without lock: enqueue a task for a tab (extension polls FIFO)."""
        tab_id = int(tab_id) # Force int
        if tab_id not in self.pending_injections:
            self.pending_injections[tab_id] = []
            
        payload = {
            "prompt": prompt,
            "humanLike": True,
            "pressEnter": True,
            "ts": time.time(),
            # NEW metadata:
            "mission_id": mission_id,  # Guard: Allows extension/harvest to know context
            "step_id": step_id,
            "role": role,
            "task_id": task_id,
            "submit_enabled": bool(submit_enabled),
            # Persist an explicit dispatch classification.  Older persisted
            # queue entries have no field and remain paced on read.
            "client_pacing_mode": (
                str(client_pacing_mode or "").strip().lower()
                if str(client_pacing_mode or "").strip().lower()
                in {"paced", "continuation", "feedback"}
                else "paced"
            ),
            # Keep structured tools separate from the rendered prompt. Older
            # queue entries omit these fields and remain backward compatible.
            "tools": list(tools) if isinstance(tools, list) else [],
            "tool_choice": tool_choice,
            "parallel_tool_calls": parallel_tool_calls,
            "native_grammar_syntax_version": native_grammar_syntax_version,
            "is_new_tab": is_new_tab,
            "mention_connector": bool(mention_connector),
            "connector_name": connector_name,
            "client_tool_mcp_lane": bool(client_tool_mcp_lane),
            "client_tool_result_mode": (
                "mcp_deferred_result"
                if str(client_tool_result_mode or "").strip().lower() == "mcp_deferred_result"
                else "browser_continuation"
            ),
        }
        if provider_model is not None:
            payload["provider_model"] = str(provider_model)
        if reasoning_effort is not None:
            payload["reasoning_effort"] = str(reasoning_effort)
        if gemini_mcp_enabled is not None:
            payload["gemini_mcp_enabled"] = bool(gemini_mcp_enabled)
        if gemini_file_upload_enabled is not None:
            payload["gemini_file_upload_enabled"] = bool(gemini_file_upload_enabled)
        if gemini_multi_block_tool_enabled is not None:
            payload["gemini_multi_block_tool_enabled"] = bool(gemini_multi_block_tool_enabled)
        if deepseek_file_upload_enabled is not None:
            payload["deepseek_file_upload_enabled"] = bool(deepseek_file_upload_enabled)
        if deepseek_multi_block_tool_enabled is not None:
            payload["deepseek_multi_block_tool_enabled"] = bool(deepseek_multi_block_tool_enabled)
        if qwen_file_upload_enabled is not None:
            payload["qwen_file_upload_enabled"] = bool(qwen_file_upload_enabled)
        if qwen_multi_block_tool_enabled is not None:
            payload["qwen_multi_block_tool_enabled"] = bool(qwen_multi_block_tool_enabled)
        if companion_tools_content is not None:
            payload["companion_tools_content"] = str(companion_tools_content)
        if companion_grammar_content is not None:
            payload["companion_grammar_content"] = str(companion_grammar_content)
        # ``retire_tab_id`` predates the HostDriver boundary and is consumed
        # only by the legacy Chrome Extension replacement flow. Keep accepting
        # and persisting it for backward compatibility, but do not project a
        # null host-specific field into every shared task payload.
        if retire_tab_id is not None:
            payload["retire_tab_id"] = int(retire_tab_id)
        self.pending_injections[tab_id].append(payload)
        # Every task producer reaches this shared helper while holding
        # ``self.lock``.  Wake all affected long-poll readers immediately;
        # each reader still atomically claims only its own FIFO head below.
        self._pending_task_condition.notify_all()

    def _claim_pending_task(
        self,
        tab_id: int,
        *,
        allowed_pacing_modes: Optional[set[str]] = None,
    ) -> Optional[Dict]:
        """Atomically claim the FIFO head, optionally filtered by pacing mode."""
        tab_id = int(tab_id) # Force int
        with self.lock:
            # Check if tab is registered
            if tab_id not in self.tabs:
                # Return response indicating not registered
                logger.warning(f"SWARM: Tab {tab_id} not registered, returning registered=false")
                return {"registered": False, "error": "NOT_REGISTERED"}

            if time.time() - self.tabs[tab_id].last_seen >= WORKER_STALE_TTL_SECONDS:
                self._remove_tab_no_lock(tab_id)
                self.save_state()
                logger.warning("SWARM: Tab %s expired before its next poll", tab_id)
                return {"registered": False, "error": "STALE_WORKER"}
            
            # Update heartbeat
            self.tabs[tab_id].last_seen = time.time()
            
            queue = self.pending_injections.get(tab_id) or []
            if queue:
                head_pacing_mode = str(
                    queue[0].get("client_pacing_mode", "paced") or "paced"
                ).strip().lower()
                # Pacing-bypass endpoints may claim only the FIFO head and only
                # when that head explicitly belongs to an allowed same-turn
                # mode. A paced fresh user turn is never skipped or reordered.
                if (
                    allowed_pacing_modes is not None
                    and head_pacing_mode not in allowed_pacing_modes
                ):
                    return {"registered": True, "prompt": None}

                # FIFO: Get first pending task.
                task = queue.pop(0)

                # IMPORTANT: Track this task as the currently assigned task for recovery purposes
                self.tabs[tab_id].current_task_payload = task

                self.save_state()
                logger.info(
                    "SWARM: Tab %s picked up %stask (task_id: %s).",
                    tab_id,
                    (
                        f"{head_pacing_mode} "
                        if allowed_pacing_modes is not None
                        else ""
                    ),
                    task.get("task_id"),
                )
                return {"registered": True, **task}

            # No tasks, but tab is registered
            return {"registered": True, "prompt": None}

    def get_pending_tasks(self, tab_id: int) -> Optional[Dict]:
        """Extension polls this to atomically claim its next FIFO task."""
        return self._claim_pending_task(tab_id)

    def _wait_for_pending_task(
        self,
        tab_id: int,
        *,
        wait_seconds: float,
        allowed_pacing_modes: Optional[set[str]] = None,
    ) -> Optional[Dict]:
        """Atomically claim now or wait for a matching FIFO task.

        This is deliberately a bounded, in-process condition wait rather than
        a second queue or a polling loop.  It keeps idle Electron workers from
        waking every few hundred milliseconds while preserving the existing
        claim ordering, stale-worker handling, and Extension-compatible
        immediate polling semantics.
        """

        try:
            bounded_wait = max(0.0, min(25.0, float(wait_seconds)))
        except (TypeError, ValueError):
            bounded_wait = 0.0
        deadline = time.monotonic() + bounded_wait

        with self._pending_task_condition:
            while True:
                task = self._claim_pending_task(
                    tab_id,
                    allowed_pacing_modes=allowed_pacing_modes,
                )
                if task is None or task.get("registered") is False or task.get("prompt"):
                    return task

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return task
                self._pending_task_condition.wait(timeout=remaining)

    def get_pending_tasks_wait(self, tab_id: int, wait_seconds: float) -> Optional[Dict]:
        """Bounded long-poll variant for Electron's idle task pickup."""

        return self._wait_for_pending_task(tab_id, wait_seconds=wait_seconds)

    def get_pending_feedback_task(self, tab_id: int) -> Optional[Dict]:
        """Claim only a current-turn feedback task at the FIFO head.

        A paced task is deliberately left queued.  The Extension calls this
        only while its local pacing gate is closed, so this method is the
        narrow exception that preserves normal client prompt pacing.
        """
        return self._claim_pending_task(tab_id, allowed_pacing_modes={"feedback"})

    def get_pending_feedback_task_wait(
        self, tab_id: int, wait_seconds: float
    ) -> Optional[Dict]:
        """Bounded wait for a feedback task without bypassing FIFO pacing."""

        return self._wait_for_pending_task(
            tab_id,
            wait_seconds=wait_seconds,
            allowed_pacing_modes={"feedback"},
        )

    def get_pending_pacing_bypass_task(self, tab_id: int) -> Optional[Dict]:
        """Claim a same-logical-turn task while fresh-turn pacing is closed.

        Only the FIFO head may be claimed, and only when it is an explicit
        ``continuation`` or ``feedback`` task. This keeps fresh user turns
        rate-limited without stranding tool/grammar continuations behind that
        local browser pacing gate.
        """
        return self._claim_pending_task(
            tab_id,
            allowed_pacing_modes={"continuation", "feedback"},
        )

    def get_pending_pacing_bypass_task_wait(
        self, tab_id: int, wait_seconds: float
    ) -> Optional[Dict]:
        """Bounded wait for same-turn work while preserving the paced head."""

        return self._wait_for_pending_task(
            tab_id,
            wait_seconds=wait_seconds,
            allowed_pacing_modes={"continuation", "feedback"},
        )

    def heartbeat_tab(self, tab_id: int) -> Dict[str, Any]:
        """Refresh a tab lease without consuming or changing its task queue."""
        tab_id = int(tab_id)
        with self.lock:
            tab = self.tabs.get(tab_id)
            if not tab:
                return {"registered": False, "error": "NOT_REGISTERED"}

            now = time.time()
            if now - tab.last_seen >= WORKER_STALE_TTL_SECONDS:
                self._remove_tab_no_lock(tab_id)
                self.save_state()
                logger.warning("SWARM: Tab %s expired before heartbeat", tab_id)
                return {"registered": False, "error": "STALE_WORKER"}

            tab.last_seen = now
            return {
                "registered": True,
                "tab_id": tab_id,
                "role": tab.role,
                "status": tab.status,
            }

    def submit_result(
        self,
        tab_id: int,
        result_text: str,
        mission_id: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> bool:
        """Worker submits harvest result (with optional mission/task guard)."""
        with self.lock:
            tab_id = int(tab_id) # Force int
            if tab_id not in self.tabs:
                logger.warning(f"SWARM: Result from unknown tab {tab_id}.")
                return False
                
            role = self.tabs[tab_id].role
            logger.info(f"SWARM: Harvested result from '{role}' (Tab {tab_id})")
            
            # [USER REQUEST] Log raw harvest to dedicated log file
            log_harvest(tab_id, role, result_text)
            
            if not self.active_mission:
                logger.warning("SWARM: No active mission to accept result.")
                return False

            # [GUARD] Check Mission ID mismatch
            if mission_id and self.active_mission.mission_id != mission_id:
                logger.warning(
                    f"SWARM: Stale harvest ignored. tab={tab_id} role={role} "
                    f"mission_id={mission_id} active={self.active_mission.mission_id}"
                )
                return False

            # [GUARD] Check Task ID mismatch (Main fix for Stale Harvest Bug)
            if task_id:
                # Tab-based guard (prevents stale harvest from previous task on same tab)
                if tab_id in self.active_mission.tasks:
                    current_task = self.active_mission.tasks.get(tab_id)
                    if current_task and current_task.task_id != task_id:
                        logger.warning(
                            f"SWARM: Stale harvest ignored (Task ID mismatch). "
                            f"tab={tab_id} role={role} sent={task_id} expected={current_task.task_id}"
                        )
                        return False

            # If submit is disabled for this tab/task, ignore harvest but return True (so clients don't retry/spam).
            current_task = self.active_mission.tasks.get(tab_id)
            if current_task and getattr(current_task, "submit_enabled", True) is False:
                logger.info(f"SWARM: submit disabled for tab={tab_id} role={role}; harvest ignored.")
                return True

            # Store result and mark the task complete. The mission result map is
            # enough for aggregation, but task.status backs jobs/status and
            # prevents completed dispatch work from looking permanently pending.
            self.active_mission.results[tab_id] = result_text
            if current_task:
                current_task.status = "completed"
                current_task.result = result_text
            
            # Clear the tracked current task since it's now completed
            if self.tabs[tab_id].current_task_payload and self.tabs[tab_id].current_task_payload.get("task_id") == task_id:
                self.tabs[tab_id].current_task_payload = None
            
            self.save_state()

            
            # CHECK UNBLOCKING (Dependency Flow)
            self._unblock_ready_tasks_no_lock(changed_tab_id=tab_id)
            
            # Check aggregation
            self._check_aggregation_no_lock()
            return True

    def submit_external_result(
        self,
        tab_id: int,
        result_text: str,
        job_id: str,
        mission_id: str = "external",
        allow_close: bool = False,
        terminal_handoff: bool = False,
    ) -> bool:
        """Submit harvest from an external tool worker (bypasses hub aggregation).

        ``allow_close`` is an internal, default-deny terminal capability.  The
        HTTP boundary sets it only after validating the native worker's exact
        ``close_after_harvest=true`` request against its queued metadata.
        """
        with self.lock:
            tab_id = int(tab_id)
            if tab_id not in self.tabs:
                logger.warning(f"SWARM_EXT: Result from unknown tab {tab_id}.")
                return False

            # External harvest is bound to the job/tab pair created by
            # /external/enqueue. Do not let a stale worker response write a
            # different job's handoff file or clear unrelated task state.
            existing_result = self.external_results.get(job_id)
            if existing_result:
                if int(existing_result.get("tab_id", -1)) == tab_id:
                    logger.info(f"SWARM_EXT: Duplicate harvest ignored for Job {job_id}.")
                    return True
                logger.warning(
                    f"SWARM_EXT: Harvest rejected for Job {job_id}; "
                    f"tab={tab_id} does not own completed result."
                )
                return False

            job_meta = self.external_job_metadata.get(job_id)
            if not job_meta:
                logger.warning(f"SWARM_EXT: Harvest rejected for unknown Job {job_id}.")
                return False

            expected_tab_id = job_meta.get("tab_id")
            if expected_tab_id is not None and int(expected_tab_id) != tab_id:
                logger.warning(
                    f"SWARM_EXT: Harvest rejected for Job {job_id}; "
                    f"tab={tab_id} expected_tab={expected_tab_id}."
                )
                return False

            current_task = self.tabs[tab_id].current_task_payload
            current_task_id = current_task.get("task_id") if current_task else None
            terminal_one_shot_handoff = bool(
                (terminal_handoff or allow_close) and job_meta.get("one_shot", False)
            )
            if current_task and current_task_id != job_id:
                # A native one-shot worker may make several ordinary client
                # turns while completing its assignment.  Those continuation
                # turns replace ``current_task_payload`` with request IDs, but
                # the final swarmExternalHarvest still belongs to the original
                # one-shot job.  The endpoint only sets ``allow_close`` after
                # validating close_after_harvest=true against this exact job's
                # metadata, so accepting this terminal handoff cannot grant a
                # reusable/client-delegation worker authority to retire itself.
                if terminal_one_shot_handoff:
                    logger.info(
                        "SWARM_EXT: Accepting authorized terminal one-shot harvest "
                        "for tab=%s; sent=%s current_continuation=%s",
                        tab_id,
                        job_id,
                        current_task_id,
                    )
                else:
                    logger.warning(
                        f"SWARM_EXT: Stale harvest rejected for tab={tab_id}; "
                        f"sent={job_id} expected={current_task_id}"
                    )
                    return False
            
            role = self.tabs[tab_id].role
            logger.info(f"SWARM_EXT: Harvested result from '{role}' (Tab {tab_id}) for Job {job_id}")
            
            # Log raw harvest
            log_harvest(tab_id, role, result_text)
            
            # --- MEMORY HANDOFF FOR QA WATCHDOG ---
            if job_id.startswith("qa_tab_"):
                self.qa_handoffs.append({"job_id": job_id, "content": result_text})
                handoff_result = f"[MEMORY_HANDOFF] QA Task completed. Result passed to Watchdog."
            else:
                # --- FILE HANDOFF ---
                logs_dir = os.path.join(os.path.dirname(__file__), ".gpt-agent", "swarm", "handoffs")
                os.makedirs(logs_dir, exist_ok=True)
                filename = f"worker_{job_id}.md"
                filepath = os.path.join(logs_dir, filename)
                
                with open(filepath, "w", encoding="utf-8") as f:
                    f.write(result_text)
                    
                handoff_result = f"[FILE_HANDOFF] Worker task completed. Full result saved to local file: {filepath}"
            
            self.external_results[job_id] = {
                "tab_id": tab_id,
                "role": role,
                "result": handoff_result,
                "mission_id": mission_id,
                "ts": time.time()
            }
            
            # --- AUTO INJECT INTO HUB TAB (DISABLED) ---
            # Bridge is now handling the proxying and interception of swarmExternalHarvest
            # to inject a clean result. Injecting the raw text here would cause double-delivery and context bloat.
            pass
            
            # --- AUTO TEARDOWN (one_shot aware) ---
            # Prefer the parent recorded for this exact job.  Falling back to
            # the global Hub preserves compatibility with legacy callers that
            # predate external_parent_tabs.
            parent_tab_id = self.external_parent_tabs.get(job_id)
            job_meta = self.external_job_metadata.pop(job_id, {})
            # Missing metadata keeps the worker alive for compatibility and
            # safety. Native `close_after_harvest` is mapped here by the
            # orchestrator for an explicit one-shot delegation.
            one_shot = job_meta.get("one_shot", False)
            
            is_worker = False
            worker_hub_tab_id = parent_tab_id if parent_tab_id is not None else self.hub_tab_id
            if worker_hub_tab_id and worker_hub_tab_id in self.tabs and worker_hub_tab_id != tab_id:
                is_worker = True
                self.tabs[worker_hub_tab_id].role = "backend-os-browser"
                logger.info(f"SWARM: Reverted Hub (Tab {worker_hub_tab_id}) back to backend-os-browser")
                if self.hub_tab_id == worker_hub_tab_id:
                    self.hub_tab_id = None

            # Clear stranded active task tracking
            current_task_payload = self.tabs[tab_id].current_task_payload
            current_task_meta = (
                self.external_job_metadata.get(current_task_id)
                if current_task_id
                else None
            )
            current_task_belongs_to_root = (
                isinstance(current_task_meta, dict)
                and current_task_meta.get("qa_root_job_id") == job_id
            )
            if current_task_payload and (
                current_task_id == job_id or current_task_belongs_to_root
            ):
                self.tabs[tab_id].current_task_payload = None
            self.external_parent_tabs.pop(job_id, None)
            
            # Cleanup callback and secret after they are used
            callback_url = self.external_callbacks.pop(job_id, None)
            job_secret = self.external_webhook_secrets.pop(job_id, None)
            
            # If no explicit callback for the job, use the tab's default webhook
            if not callback_url:
                callback_url = self.tabs[tab_id].external_webhook

            # Get worker secret: prioritize job-specific, fallback to tab default
            secret = job_secret if job_secret else self.tabs[tab_id].webhook_secret
            header_name = self.tabs[tab_id].webhook_header or "X-BackendOSSwarm-Signature"

            self.save_state()
            
            ret = [callback_url, secret, header_name] if callback_url else [True]
            # Only KILL if one_shot is True (default). Persistent workers stay alive.
            if is_worker and one_shot and allow_close:
                ret.append("KILL")
                logger.info(f"SWARM_EXT: Worker Tab {tab_id} marked for KILL (one_shot=True)")
            elif is_worker and one_shot:
                logger.info(
                    "SWARM_EXT: Worker Tab %s kept alive; final handoff did not authorize close.",
                    tab_id,
                )
            elif is_worker and not one_shot:
                logger.info(f"SWARM_EXT: Worker Tab {tab_id} kept alive (one_shot=False)")
                
            return tuple(ret) if len(ret) > 1 else ret[0]

    def recover_tab_task(self, tab_id: int, action: str = "requeue") -> Dict[str, Any]:
        """
        Force a tab to drop its current task tracking.
        If action="requeue", the lost payload is pushed back to the FRONT of pending_injections.
        If action="cancel", the payload is discarded.
        """
        tab_id = int(tab_id)
        with self.lock:
            if tab_id not in self.tabs:
                return {"status": "error", "error": f"Tab {tab_id} not registered."}
            
            tab = self.tabs[tab_id]
            stuck_task = tab.current_task_payload
            
            if not stuck_task:
                return {"status": "ok", "message": "No active task payload to recover for this tab."}

            logger.info(f"SWARM: Recovering task {stuck_task.get('task_id')} from tab {tab_id}. Action: {action}")
            
            # 1. Always untrack from the tab
            tab.current_task_payload = None
            
            # 2. Requeue if requested
            if action == "requeue":
                if tab_id not in self.pending_injections:
                    self.pending_injections[tab_id] = []
                # PUSH TO FRONT (LIFO for recovery so it gets picked up first)
                self.pending_injections[tab_id].insert(0, stuck_task)
                self._pending_task_condition.notify_all()
            elif action == "cancel":
                # Garbage collect all external lifecycle metadata owned by the
                # cancelled task. Without this, timeout recovery leaves the
                # job, secret, and parent mappings resident forever.
                task_id = stuck_task.get("task_id")
                self._forget_external_job_no_lock(task_id)
                
                # --- [CLEAN FIX: UNBLOCK MISSION] ---
                # If this task was part of the active mission, mark it as cancelled
                # so that _check_aggregation_no_lock can proceed.
                if self.active_mission and tab_id in self.active_mission.tasks:
                    self.active_mission.results[tab_id] = "[CANCELLED]"
                    logger.info(f"SWARM: Task {task_id} on tab {tab_id} marked as [CANCELLED] in mission state.")
                    # Trigger aggregation check immediately
                    self._check_aggregation_no_lock()

            self.save_state()
            
            return {
                "status": "ok", 
                "message": f"Task {stuck_task.get('task_id')} was {action}d successfully.",
                "action": action,
                "task_id": stuck_task.get("task_id")
            }

    def complete_stream_task(self, task_id: str, tab_id: Optional[int] = None) -> Dict[str, Any]:
        """Clear a stream-backed task after a terminal stream event.

        Chat completion jobs use ``submit_enabled=False`` and therefore never call
        the external harvest endpoint. Match the exact task id before clearing so a
        late stream event cannot release a newer assignment on the same worker.
        """
        if not task_id or not str(task_id).strip():
            return {"status": "error", "error": "task_id is required"}

        with self.lock:
            metadata = self.external_job_metadata.get(task_id)
            if tab_id is not None and isinstance(metadata, dict):
                expected_tab_id = metadata.get("tab_id")
                if expected_tab_id is not None and int(expected_tab_id) != int(tab_id):
                    return {
                        "status": "error",
                        "error": "task_id is not owned by the requested tab",
                    }

            candidate_tabs = [int(tab_id)] if tab_id is not None else list(self.tabs)
            for candidate_tab_id in candidate_tabs:
                tab = self.tabs.get(candidate_tab_id)
                if not tab:
                    continue
                payload = tab.current_task_payload
                if not payload:
                    continue
                current_task_id = payload.get("task_id")
                if current_task_id != task_id:
                    continue
                if payload.get("submit_enabled", True):
                    return {
                        "status": "ok",
                        "task_id": task_id,
                        "cleared": False,
                        "message": "Task requires explicit harvest; left tracked.",
                    }

                tab.current_task_payload = None
                # Normal chat stream jobs deliberately do not harvest through
                # the extension. Their external metadata must therefore be
                # released at the guarded completion ACK.
                self._forget_external_job_no_lock(task_id)
                self.save_state()
                logger.info(
                    "SWARM: Cleared stream-completed task %s from tab %s",
                    task_id,
                    candidate_tab_id,
                )
                return {"status": "ok", "task_id": task_id, "cleared": True}

            # A browser tab can disappear between the stream terminal event and
            # this ACK. In that case there is no current_task_payload left to
            # match, but the exact external metadata still pins the job to one
            # tab. Release only that task's metadata; never scan or clear a
            # different active task on the same worker.
            if isinstance(metadata, dict):
                expected_tab_id = metadata.get("tab_id")
                if expected_tab_id is None or tab_id is None or int(expected_tab_id) == int(tab_id):
                    target_tab = self.tabs.get(int(expected_tab_id)) if expected_tab_id is not None else None
                    if target_tab is None or not target_tab.current_task_payload:
                        self._forget_external_job_no_lock(task_id)
                        self.save_state()
                        logger.info(
                            "SWARM: Released orphaned stream task %s after tab %s disappeared",
                            task_id,
                            expected_tab_id,
                        )
                        return {
                            "status": "ok",
                            "task_id": task_id,
                            "cleared": True,
                            "orphaned": True,
                        }

            return {"status": "ok", "task_id": task_id, "cleared": False}


    def list_workers(self) -> List[Dict[str, Any]]:
        """List all registered worker tabs and their roles"""
        with self.lock:
            stale_ids = self._cleanup_stale_tabs_no_lock()
            if stale_ids:
                self.save_state()

            active_workers = []
            for tid, tab in self.tabs.items():
                active_workers.append(asdict(tab))
            return active_workers
        
    def check_aggregation(self):
        """Public version with lock"""
        with self.lock:
            self._check_aggregation_no_lock()

    def _check_aggregation_no_lock(self):
        """Check if all roles have reported, if so, inject to Hub"""
        if not self.active_mission:
            return

        # ✅ FIX: Don't re-aggregate after mission already aggregated/closed
        if getattr(self.active_mission, "status", "active") != "active":
            logger.info(f"SWARM: Skip aggregation (mission status={self.active_mission.status})")
            return

            
        required = set(self.active_mission.required_tabs)
        completed = set(self.active_mission.results.keys())
        
        # Filter completed by required (since some roles might be extraneous)
        completed_required = completed.intersection(required)
        
        if required.issubset(completed_required):
            logger.info("SWARM: All tabs reported! Aggregating...")
            self._aggregate_and_dispatch_hub_no_lock()
        else:
            remaining = required - completed_required
            logger.info(f"SWARM: Waiting for tabs: {remaining}")

    def aggregate_and_dispatch_hub(self):
        """Public version with lock"""
        with self.lock:
            self._aggregate_and_dispatch_hub_no_lock()

    def _aggregate_and_dispatch_hub_no_lock(self):
        """Build Global Context and inject to Hub"""
        if self.hub_tab_id:
            report = "## SWARM HARVESTED RESULTS ##\n\n"

            for tab_id in self.active_mission.required_tabs:
                tab_id = int(tab_id)
                content = self.active_mission.results.get(tab_id, "[NO_CONTENT]")
                role = self.tabs.get(tab_id).role if tab_id in self.tabs else "unknown"

                # Robust Delimiters to prevent Prompt Injection/Confusion
                report += f"<<<TAB_BEGIN id=\"TAB_{tab_id}\" role=\"{role}\">>>\n"
                report += f"{content}\n"
                report += f"<<<TAB_END id=\"TAB_{tab_id}\">>>\n\n"

            logger.info(f"SWARM: Dispatching Global Context to Hub (Tab {self.hub_tab_id})")
            self._queue_injection_no_lock(self.hub_tab_id, report)
        else:
            logger.warning(
                "SWARM: Hub Tab ID not found; closing mission without hub dispatch."
            )

        # Complete mission (ready for next step)
        self.active_mission.status = "aggregated"
        self.save_state()
        
        # AUTO-ADVANCE QUEUE
        # If there are queued missions, pop the next one and start it IMMEDIATELY.
        if self.mission_queue:
            next_mission = self.mission_queue.pop(0)
            logger.info(f"SWARM: Auto-starting Queued Mission: {next_mission['mission_id']}")
            
            # Reset active mission/overwrite is implicit in _start_mission_no_lock
            # queued assignments are stored as list[{tab_id,instruction}]
            # Queued assignments are stored as list of dicts with ALL fields preserved
            assignments = {}
            for a in next_mission.get("assignments", []):
                assignments[int(a["tab_id"])] = {
                    "instruction": a.get("instruction", ""),
                    "submit_enabled": bool(a.get("submit_enabled", True)),
                    "depends_on": a.get("depends_on", []),
                    "template": a.get("template"),
                    "inject_policy": a.get("inject_policy", "append"),
                    "context_max_chars": a.get("context_max_chars", 12000)
                }
            self._start_mission_no_lock(
                next_mission["mission_id"],
                next_mission["step_id"],
                assignments
            )

# Singleton instance
swarm_engine = SwarmEngine()


async def run_worker_reaper(interval: float = WORKER_REAPER_INTERVAL_SECONDS):
    """Backend-owned lease reaper; Chrome unregister is only a fast path."""
    while True:
        try:
            stale_ids = swarm_engine.reap_stale_tabs()
            if stale_ids:
                try:
                    from openai_bridge import clear_tab_routing_state
                    for tab_id in stale_ids:
                        clear_tab_routing_state(tab_id)
                except Exception as exc:
                    logger.warning("SWARM: Failed to clear stale bridge routing state: %s", exc)
                logger.warning("SWARM: Reaper removed stale tabs: %s", stale_ids)
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("SWARM: Worker reaper error: %s", exc)
            await asyncio.sleep(interval)
