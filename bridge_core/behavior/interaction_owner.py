# bridge_core/behavior/interaction_owner.py
"""InteractionOwner adapters for Client Harness (OpenAI gate) and Codex App (Responses gate)."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

from .session_models import ToolCallEnvelope, ToolResultEnvelope


class InteractionOwner(ABC):
    """Abstract base class for outer entrypoint interaction owners."""

    def __init__(self, owner_type: str, owner_id: str):
        self.owner_type = owner_type
        self.owner_id = owner_id

    @abstractmethod
    def adapt_tool_call_to_gate(self, envelope: ToolCallEnvelope) -> Dict[str, Any]:
        """Convert a canonical ToolCallEnvelope into entrypoint-specific wire format."""
        raise NotImplementedError

    @abstractmethod
    def adapt_gate_result_to_envelope(
        self,
        gate_result: Dict[str, Any],
        root_session_id: str,
        worker_session_id: str,
    ) -> ToolResultEnvelope:
        """Convert entrypoint-specific tool result message into canonical ToolResultEnvelope."""
        raise NotImplementedError


class ClientHarnessOwner(InteractionOwner):
    """Adapter for standard OpenAI Chat Completions clients (e.g. Cline, Cursor, Aider)."""

    def __init__(self, owner_id: str = "client_harness_default"):
        super().__init__("client_harness", owner_id)
        self.entry_protocol = "openai_chat_completions"

    def adapt_tool_call_to_gate(self, envelope: ToolCallEnvelope) -> Dict[str, Any]:
        raw_args = envelope.arguments
        args_str = raw_args if isinstance(raw_args, str) else json.dumps(raw_args or {}, ensure_ascii=False)
        return {
            "id": envelope.call_id,
            "type": "function",
            "function": {
                "name": envelope.tool_name,
                "arguments": args_str,
            },
        }

    def adapt_gate_result_to_envelope(
        self,
        gate_result: Dict[str, Any],
        root_session_id: str,
        worker_session_id: str,
    ) -> ToolResultEnvelope:
        call_id = gate_result.get("tool_call_id") or gate_result.get("id")
        if not call_id:
            raise ValueError("Client tool result message must include tool_call_id")

        return ToolResultEnvelope(
            root_session_id=root_session_id,
            worker_session_id=worker_session_id,
            call_id=str(call_id).strip(),
            status="completed",
            output=gate_result.get("content", ""),
            is_error=False,
            source_owner="client_harness",
        )


class CodexAppOwner(InteractionOwner):
    """Adapter for native Codex App (Responses API / function_call wire format)."""

    def __init__(self, owner_id: str = "codex_app_default"):
        super().__init__("codex_app", owner_id)
        self.entry_protocol = "codex_responses"

    def adapt_tool_call_to_gate(self, envelope: ToolCallEnvelope) -> Dict[str, Any]:
        raw_args = envelope.arguments
        args_str = raw_args if isinstance(raw_args, str) else json.dumps(raw_args or {}, ensure_ascii=False)
        return {
            "type": "function_call",
            "call_id": envelope.call_id,
            "name": envelope.tool_name,
            "arguments": args_str,
        }

    def adapt_gate_result_to_envelope(
        self,
        gate_result: Dict[str, Any],
        root_session_id: str,
        worker_session_id: str,
    ) -> ToolResultEnvelope:
        call_id = gate_result.get("call_id") or gate_result.get("id")
        if not call_id:
            raise ValueError("Codex output item must include call_id")

        return ToolResultEnvelope(
            root_session_id=root_session_id,
            worker_session_id=worker_session_id,
            call_id=str(call_id).strip(),
            status="completed",
            output=gate_result.get("output", ""),
            is_error=False,
            source_owner="codex_app",
        )


def resolve_interaction_owner(owner_type: str, owner_id: str = "default") -> InteractionOwner:
    if owner_type == "codex_app":
        return CodexAppOwner(owner_id)
    return ClientHarnessOwner(owner_id)
