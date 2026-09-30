import pytest

import openai_bridge
from bridge_core import prompt_formatter
from bridge_core.native_protocol import find_native_tool_block
from bridge_core.watchdog import _dispatch_qa_task, build_qa_worker_prompt


def test_qa_worker_prompt_contains_protocol_specific_final_handoff():
    prompt = build_qa_worker_prompt(
        "Review the latest change",
        "qa_tab_7_test",
        use_native_grammar=True,
    )

    block = find_native_tool_block(prompt)
    assert block is not None
    assert block.tool_name == "swarmExternalHarvest"
    assert "qa_tab_7_test" in block.body
    assert "close_after_harvest=true" in block.body
    assert "NEVER call or request multiple tools in parallel" in prompt


def test_direct_api_qa_prompt_does_not_emit_browser_handoff():
    prompt = build_qa_worker_prompt(
        "Review the latest change",
        "qa_tab_7_test",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "run_command",
                    "description": "Run a command",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ],
        use_native_grammar=True,
        include_handoff=False,
    )

    assert "swarmExternalHarvest" not in prompt
    assert "run_command" in prompt


@pytest.mark.parametrize("use_native_grammar", [False, True])
def test_qa_worker_prompt_never_instructs_reviewer_to_emit_checkpoint(
    monkeypatch,
    use_native_grammar,
):
    settings = {
        "qa_daemon_enabled": True,
        "use_native_grammar_protocol": use_native_grammar,
        "use_native_grammar_batch_mode": False,
        "native_hub_agent_enabled": True,
        "native_sub_agent_enabled": False,
        "native_context_compaction_enabled": True,
    }
    tools = [{
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a command",
            "parameters": {"type": "object", "properties": {}},
        },
    }]
    monkeypatch.setattr(prompt_formatter, "get_bridge_settings", lambda: settings)

    ordinary_prompt = prompt_formatter.build_tool_guidance(tools)
    qa_prompt = build_qa_worker_prompt(
        "Review the latest change",
        "qa_tab_7_test",
        tools=tools,
        use_native_grammar=use_native_grammar,
    )

    assert ":::checkpoint" in ordinary_prompt
    assert ":::checkpoint" not in qa_prompt
    assert "CheckpointCall" not in qa_prompt
    assert "swarmExternalHarvest" in qa_prompt


@pytest.mark.asyncio
async def test_qa_dispatch_enables_external_harvest(monkeypatch):
    captured = []

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, path, json=None, headers=None, timeout=None):
            captured.append((path, json))
            return type("Response", (), {"status_code": 200})()

    async def provision(*args, **kwargs):
        return 99

    monkeypatch.setattr("bridge_core.watchdog.httpx.AsyncClient", lambda **kwargs: FakeClient())
    monkeypatch.setattr("bridge_core.watchdog.get_base_url", lambda: "http://127.0.0.1:3210")
    monkeypatch.setattr("bridge_core.watchdog.get_app_token", lambda: "token")
    monkeypatch.setattr(openai_bridge, "_provision_new_tab", provision)
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {
            "qa_daemon_provider": "deepseek",
            "plugins": [],
            "use_native_grammar_protocol": True,
        },
    )

    await _dispatch_qa_task(7, "hub-job", "Review this", tools=[])

    assert len(captured) == 1
    path, payload = captured[0]
    assert path == "/v1/swarm/external/enqueue"
    assert payload["tab_id"] == 99
    assert payload["submit_enabled"] is True
    assert payload["one_shot"] is True
    assert ":::tool swarmExternalHarvest" in payload["text"]
    assert "qa_tab_7_" in payload["text"]
    assert "close_after_harvest=true" in payload["text"]
