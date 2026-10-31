# tests/test_behavior_interaction_owner.py
"""Test Phase G4: InteractionOwner adapters for Client Harness and Codex App gates."""

import json
import pytest
from bridge_core.behavior import (
    ToolCallEnvelope,
    ToolResultEnvelope,
    ClientHarnessOwner,
    CodexAppOwner,
    resolve_interaction_owner,
)


def test_client_harness_owner_wire_format():
    owner = resolve_interaction_owner("client_harness", "client_harness_1")
    assert isinstance(owner, ClientHarnessOwner)

    call_env = ToolCallEnvelope(
        root_session_id="root-100",
        worker_session_id="w-200",
        call_id="call-oai-999",
        tool_name="get_weather",
        arguments={"city": "London"},
    )

    oai_call = owner.adapt_tool_call_to_gate(call_env)
    assert oai_call["id"] == "call-oai-999"
    assert oai_call["type"] == "function"
    assert oai_call["function"]["name"] == "get_weather"
    assert json.loads(oai_call["function"]["arguments"]) == {"city": "London"}

    result_env = owner.adapt_gate_result_to_envelope(
        {"role": "tool", "tool_call_id": "call-oai-999", "content": "Rainy, 14C"},
        root_session_id="root-100",
        worker_session_id="w-200",
    )
    assert result_env.call_id == "call-oai-999"
    assert result_env.output == "Rainy, 14C"
    assert result_env.source_owner == "client_harness"
    assert result_env.status == "completed"


def test_codex_app_owner_wire_format():
    owner = resolve_interaction_owner("codex_app", "codex_app_1")
    assert isinstance(owner, CodexAppOwner)

    call_env = ToolCallEnvelope(
        root_session_id="root-100",
        worker_session_id="w-200",
        call_id="call-codex-888",
        tool_name="execute_command",
        arguments={"cmd": "git status"},
    )

    codex_call = owner.adapt_tool_call_to_gate(call_env)
    assert codex_call["type"] == "function_call"
    assert codex_call["call_id"] == "call-codex-888"
    assert codex_call["name"] == "execute_command"
    assert json.loads(codex_call["arguments"]) == {"cmd": "git status"}

    result_env = owner.adapt_gate_result_to_envelope(
        {"type": "function_call_output", "call_id": "call-codex-888", "output": "clean worktree"},
        root_session_id="root-100",
        worker_session_id="w-200",
    )
    assert result_env.call_id == "call-codex-888"
    assert result_env.output == "clean worktree"
    assert result_env.source_owner == "codex_app"


def test_missing_call_id_rejection():
    client_owner = ClientHarnessOwner()
    with pytest.raises(ValueError, match="must include tool_call_id"):
        client_owner.adapt_gate_result_to_envelope(
            {"role": "tool", "content": "no id"},
            root_session_id="r",
            worker_session_id="w",
        )

    codex_owner = CodexAppOwner()
    with pytest.raises(ValueError, match="must include call_id"):
        codex_owner.adapt_gate_result_to_envelope(
            {"type": "function_call_output", "output": "no id"},
            root_session_id="r",
            worker_session_id="w",
        )
