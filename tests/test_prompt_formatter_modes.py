import bridge_core.prompt_formatter as prompt_formatter


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_files",
            "description": "Read files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "files": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "content": {"type": "string"},
                },
                "required": ["files"],
            },
        },
    }
]


def _settings(batch_mode):
    return {
        "use_native_grammar_protocol": True,
        "use_native_grammar_batch_mode": batch_mode,
        "native_hub_agent_enabled": False,
        "native_sub_agent_enabled": False,
        "qa_daemon_enabled": False,
    }


def test_native_and_batch_toggle_matrix(monkeypatch):
    cases = [
        (False, False, "Params (JSON)", "<call:tool_name>", False),
        (False, True, "Params (JSON)", "<call:tool_name>", False),
        (True, False, "Params (Flat Grammar)", ":::tool <tool_name>", False),
        (True, True, "Params (Flat Grammar)", ":::tool <tool_name>", True),
    ]

    for native, batch, params_marker, protocol_marker, has_batch_syntax in cases:
        settings = _settings(batch)
        settings["use_native_grammar_protocol"] = native
        monkeypatch.setattr(prompt_formatter, "get_bridge_settings", lambda settings=settings: settings)
        prompt = prompt_formatter.build_tool_guidance(TOOLS)

        assert params_marker in prompt
        assert protocol_marker in prompt
        assert ("@@" in prompt) is has_batch_syntax
        if native:
            assert "Statement*" in prompt
        else:
            assert "Statement*" not in prompt


def test_merge_instruction_does_not_conflict_with_native_protocol():
    settings = _settings(False)
    settings.update(
        {
            "backend_system_prompt_enabled": True,
            "backend_system_prompt": "Be concise.",
            "backend_system_prompt_explain_merge_enabled": True,
        }
    )
    settings["use_native_grammar_protocol"] = True

    prompt = prompt_formatter.build_initial_system_prompt("Third-party tools", settings)

    assert "XML syntax" not in prompt
    assert "exact tool syntax" in prompt


def test_non_batch_prompt_uses_explicit_statement_repetition_without_batch_syntax(monkeypatch):
    monkeypatch.setattr(
        prompt_formatter,
        "get_bridge_settings",
        lambda: _settings(False),
    )
    prompt = prompt_formatter.build_tool_guidance(TOOLS)

    assert 'Statement* "\\n:::"' in prompt
    assert "StatementList" not in prompt
    assert "ObjectBatch" not in prompt
    assert "ScalarBatch" not in prompt
    assert "@@" not in prompt
    assert "files[]" in prompt
    assert "=<![CDATA[" in prompt


def test_batch_prompt_keeps_batch_grammar_separate(monkeypatch):
    monkeypatch.setattr(
        prompt_formatter,
        "get_bridge_settings",
        lambda: _settings(True),
    )
    prompt = prompt_formatter.build_tool_guidance(TOOLS)

    assert "Statement*" in prompt
    assert "ScalarBatch" in prompt
    assert "@@ " in prompt
    assert "files[]" not in prompt


def test_native_worker_schema_exposes_close_after_harvest(monkeypatch):
    settings = _settings(False)
    settings["native_sub_agent_enabled"] = True
    monkeypatch.setattr(prompt_formatter, "get_bridge_settings", lambda: settings)

    prompt = prompt_formatter.build_tool_guidance(TOOLS)

    assert "launch_as_worker" in prompt
    assert "close_after_harvest" in prompt
    assert "after BackendOS accepts its final swarmExternalHarvest" in prompt
    assert "true closes this worker only" in prompt
