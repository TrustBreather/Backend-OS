# bridge_core/behavior/session_models.py
"""Canonical envelope and session models for the Electron Behavior Layer."""

from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Literal, Optional, Union
from pydantic import BaseModel, Field, field_validator


class RootInteractionSession(BaseModel):
    """Authoritative root interaction session owning one outer conversation / turn."""

    root_session_id: str = Field(default_factory=lambda: f"root-{uuid.uuid4().hex[:12]}")
    owner_type: Literal["client_harness", "codex_app"] = "client_harness"
    owner_id: str = "default_owner"
    conversation_key: str = ""
    entry_protocol: Literal["openai_chat_completions", "codex_responses"] = "openai_chat_completions"
    hub_provider: Literal["chatgpt"] = "chatgpt"
    gate_id: str = "default_gate"
    connector_profile: Literal["backendos_hub", "codex_app_custom"] = "backendos_hub"
    connector_name: str = "Codex Native2"
    mcp_endpoint_ref: str = ""
    tool_registry_id: str = ""
    execution_policy: Literal["client_owned", "backendos_managed", "hybrid"] = "client_owned"
    hub_tab_id: Optional[int] = None
    status: Literal["active", "waiting_tool", "waiting_worker", "completed", "failed", "cancelled"] = "active"
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)

    def touch(self) -> None:
        self.updated_at = time.time()


class WorkerLease(BaseModel):
    """Independent lease for a delegated provider worker under a root session."""

    worker_session_id: str = Field(default_factory=lambda: f"wsession-{uuid.uuid4().hex[:10]}")
    root_session_id: str
    job_id: str
    provider: Literal["gemini", "deepseek"]
    provider_worker_id: Optional[int] = None  # Browser tab ID / worker ID
    state: Literal["queued", "running", "waiting_client_tool", "completed", "failed", "cancelled"] = "queued"
    tool_registry_id: str = ""
    pending_call_ids: List[str] = Field(default_factory=list)
    result_id: Optional[str] = None
    cancel_token: Optional[str] = None
    error: Optional[str] = None
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)

    def touch(self) -> None:
        self.updated_at = time.time()


class ClientToolRegistrySnapshot(BaseModel):
    """Request-scoped client tool registry exposed through ChatGPT MCP."""

    registry_id: str = Field(default_factory=lambda: f"toolreg-{uuid.uuid4().hex[:12]}")
    root_session_id: str
    job_id: str
    provider_worker_id: int
    provider: str = "chatgpt"
    tools: List[Dict[str, Any]] = Field(default_factory=list)
    visible_tool_indices: Optional[List[int]] = None
    mcp_server_catalog: List[Dict[str, Any]] = Field(default_factory=list)
    mcp_name_to_client_name: Dict[str, str] = Field(default_factory=dict)
    status: Literal["active", "superseded", "cancelled"] = "active"
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)

    def touch(self) -> None:
        self.updated_at = time.time()


class ToolCallEnvelope(BaseModel):
    """Canonical representation of a structured tool call before protocol adaptation."""

    root_session_id: str
    worker_session_id: str
    call_id: str
    tool_name: str
    arguments: Any = Field(default_factory=dict)
    schema_hash: Optional[str] = None
    source: Literal["worker", "hub", "client"] = "worker"
    return_owner: Literal["client_harness", "codex_app", "backendos"] = "client_harness"
    execution_policy: Literal["client_owned", "backendos_managed", "hybrid"] = "client_owned"
    standalone_boundary_grace: bool = False
    status: Literal["created", "emitted", "awaiting_result", "completed", "failed", "cancelled"] = "created"
    created_at: float = Field(default_factory=time.time)

    @field_validator("call_id")
    @classmethod
    def validate_call_id(cls, v: str) -> str:
        s = str(v or "").strip()
        if not s:
            raise ValueError("call_id must not be empty")
        return s


class ToolResultEnvelope(BaseModel):
    """Canonical representation of a tool execution result returned by an owner."""

    root_session_id: str
    worker_session_id: str
    call_id: str
    status: Literal["completed", "failed", "cancelled"] = "completed"
    output: Any = ""
    is_error: bool = False
    source_owner: Literal["client_harness", "codex_app", "backendos"] = "client_harness"
    created_at: float = Field(default_factory=time.time)

    @field_validator("call_id")
    @classmethod
    def validate_call_id(cls, v: str) -> str:
        s = str(v or "").strip()
        if not s:
            raise ValueError("call_id must not be empty")
        return s


class DirectToolContinuation(BaseModel):
    """Persisted correlation for a client-owned tool emitted by a direct provider turn.

    Direct Electron provider requests do not necessarily run under a delegated
    ``WorkerLease``.  The OpenAI client still needs a stable call-id -> physical
    tab route when it returns the tool result on the next request, so keep that
    correlation separate from delegated worker lifecycle state.
    """

    call_id: str
    job_id: str
    provider_worker_id: int
    provider: str = ""
    root_session_id: str = ""
    tool_registry_id: str = ""
    tool_name: str
    arguments: Any = Field(default_factory=dict)
    standalone_boundary_grace: bool = False
    result_delivery_mode: Literal[
        "browser_continuation",
        "mcp_deferred_result",
    ] = "browser_continuation"
    result_output: Any = None
    result_is_error: bool = False
    result_error: str = ""
    resume_stream_offset: int = 0
    status: Literal["emitted", "completed", "cancelled", "timed_out"] = "emitted"
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)

    @field_validator("call_id")
    @classmethod
    def validate_direct_call_id(cls, v: str) -> str:
        s = str(v or "").strip()
        if not s:
            raise ValueError("call_id must not be empty")
        return s

    def touch(self) -> None:
        self.updated_at = time.time()
