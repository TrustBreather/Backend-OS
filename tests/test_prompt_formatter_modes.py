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


def _settings(batch_mode, syntax_version="standard"):
    return {
        "use_native_grammar_protocol": True,
        "use_native_grammar_batch_mode": batch_mode,
        "native_grammar_syntax_version": syntax_version,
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
        if native and batch:
            assert "@@+" in prompt
            assert "BATCH ARRAY/SCOPE GRAMMAR: OFF" not in prompt
        elif native:
            assert "BATCH ARRAY/SCOPE GRAMMAR: OFF" not in prompt
        if native:
            assert "Statement*" in prompt
        else:
            assert "Statement*" not in prompt


def test_native_frame_toggle_transitions_do_not_leak_prompt_state(monkeypatch):
    settings = _settings(True, "unicode_frame_v1")
    settings["qa_daemon_enabled"] = True
    monkeypatch.setattr(
        prompt_formatter,
        "get_bridge_settings",
        lambda: settings,
    )

    native_batch_prompt = prompt_formatter.build_tool_guidance(TOOLS)
    assert "Params (Flat Grammar)" in native_batch_prompt
    assert "⟶tool " in native_batch_prompt
    assert "⟶#" in native_batch_prompt
    assert "⟶tool checkpoint" in native_batch_prompt
    assert "⟶checkpoint" not in native_batch_prompt
    assert "NativeOpen" in native_batch_prompt
    assert "<array_field>=＠" in native_batch_prompt
    assert "＋<item>" in native_batch_prompt
    assert ":::tool" not in native_batch_prompt
    assert ":::checkpoint" not in native_batch_prompt
    assert ":::#" not in native_batch_prompt

    settings["qa_daemon_enabled"] = False
    checkpoint_off_prompt = prompt_formatter.build_tool_guidance(TOOLS)
    assert "⟶checkpoint" not in checkpoint_off_prompt
    assert 'NativeOpen ::= "⟶tool " ToolName | "⟶checkpoint"' not in checkpoint_off_prompt
    assert "The ⟶checkpoint alternative is the declared checkpoint control tool" not in checkpoint_off_prompt
    assert "- checkpoint:" not in checkpoint_off_prompt

    settings["qa_daemon_enabled"] = True
    restored_checkpoint_prompt = prompt_formatter.build_tool_guidance(TOOLS)
    assert restored_checkpoint_prompt == native_batch_prompt

    checkpoint_excluded_prompt = prompt_formatter.build_tool_guidance(
        TOOLS,
        include_qa_checkpoint=False,
    )
    assert "⟶checkpoint" not in checkpoint_excluded_prompt
    assert "- checkpoint:" not in checkpoint_excluded_prompt

    settings["use_native_grammar_protocol"] = False
    native_off_prompt = prompt_formatter.build_tool_guidance(TOOLS)
    assert "Params (JSON)" in native_off_prompt
    assert "<call:tool_name>" in native_off_prompt
    assert "Params (Flat Grammar)" not in native_off_prompt
    assert "⟶tool" not in native_off_prompt
    assert "⟶checkpoint" not in native_off_prompt
    assert "⟶#" not in native_off_prompt
    assert "NativeOpen" not in native_off_prompt
    assert "items=＠" not in native_off_prompt

    settings["use_native_grammar_protocol"] = True
    restored_native_batch_prompt = prompt_formatter.build_tool_guidance(TOOLS)
    assert restored_native_batch_prompt == native_batch_prompt

    settings["use_native_grammar_batch_mode"] = False
    native_direct_prompt = prompt_formatter.build_tool_guidance(TOOLS)
    assert "Params (Flat Grammar)" in native_direct_prompt
    assert "⟶tool " in native_direct_prompt
    assert "⟶#" in native_direct_prompt
    assert "⟶tool checkpoint" in native_direct_prompt
    assert "⟶checkpoint" not in native_direct_prompt
    assert "direct path=value assignments" in native_direct_prompt
    assert "<array_field>=＠" not in native_direct_prompt
    assert "＋<item>" not in native_direct_prompt
    assert "StandaloneClose ::= －" not in native_direct_prompt

    settings["use_native_grammar_batch_mode"] = True
    restored_batch_prompt = prompt_formatter.build_tool_guidance(TOOLS)
    assert restored_batch_prompt == native_batch_prompt


def test_native_profiles_share_representation_semantic_rule(monkeypatch):
    rule = (
        "CRITICAL: Follow the active grammar/EBNF exactly: representation is syntax, not formatting; "
        "each value must use the production and delimiters declared for its type. "
        "Inside executable tool blocks, never emit bare continuation lines or text that matches no production."
    )
    for syntax_version in ("standard", "beta", "unicode_batch_v1"):
        for batch_mode in (False, True):
            settings = _settings(batch_mode, syntax_version)
            monkeypatch.setattr(
                prompt_formatter,
                "get_bridge_settings",
                lambda settings=settings: settings,
            )
            prompt = prompt_formatter.build_tool_guidance(TOOLS)
            assert rule in prompt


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


def test_generic_third_party_system_prompt_is_not_rewritten():
    prompt = prompt_formatter.build_initial_system_prompt(
        "Third-party system prompt",
        _settings(False),
    )

    assert prompt == (
        "[USER-DEFINED PERSONA & BEHAVIOR]\nThird-party system prompt"
    )


def test_client_override_prompt_replaces_system_developer_content():
    settings = _settings(False)
    settings.update(
        {
            "override_client_instructions": True,
            "client_override_prompt": "Use the BackendOS persona.",
        }
    )

    prompt = prompt_formatter.build_initial_system_prompt(
        "Original client system/developer content",
        settings,
    )

    assert "Use the BackendOS persona." in prompt
    assert "Original client system/developer content" not in prompt
    assert prompt.startswith("[USER-DEFINED PERSONA & BEHAVIOR]\n")


def test_provider_prompt_override_replaces_shared_prompt_channels_for_its_provider_only():
    settings = _settings(False)
    settings.update(
        {
            "backend_system_prompt_enabled": True,
            "backend_system_prompt": "Shared system instruction",
            "override_client_instructions": True,
            "client_override_prompt": "Shared client override",
            "provider_prompt_overrides": {
                "gemini": {
                    "enabled": True,
                    "backend_system_prompt": "Gemini system instruction",
                    "client_override_prompt": "Gemini client override",
                },
            },
        }
    )

    gemini_prompt = prompt_formatter.build_initial_system_prompt(
        "Original client instructions",
        settings,
        provider="gemini",
    )
    chatgpt_prompt = prompt_formatter.build_initial_system_prompt(
        "Original client instructions",
        settings,
        provider="chatgpt",
    )

    assert "Gemini system instruction" in gemini_prompt
    assert "Gemini client override" in gemini_prompt
    assert "Shared system instruction" not in gemini_prompt
    assert "Shared client override" not in gemini_prompt
    assert "Original client instructions" not in gemini_prompt

    assert "Shared system instruction" in chatgpt_prompt
    assert "Shared client override" in chatgpt_prompt
    assert "Gemini system instruction" not in chatgpt_prompt
    assert "Gemini client override" not in chatgpt_prompt


def test_enabled_blank_provider_prompt_override_does_not_leak_shared_prompt_channels():
    settings = _settings(False)
    settings.update(
        {
            "backend_system_prompt_enabled": True,
            "backend_system_prompt": "Shared system instruction",
            "override_client_instructions": True,
            "client_override_prompt": "Shared client override",
            "provider_prompt_overrides": {
                "deepseek": {
                    "enabled": True,
                    "backend_system_prompt": "",
                    "client_override_prompt": "",
                },
            },
        }
    )

    prompt = prompt_formatter.build_initial_system_prompt(
        "Original client instructions",
        settings,
        provider="deepseek",
    )

    assert "Shared system instruction" not in prompt
    assert "Shared client override" not in prompt
    assert "Original client instructions" in prompt


def test_client_override_preserves_bounded_runtime_context_from_original_prompt():
    settings = _settings(False)
    settings.update(
        {
            "override_client_instructions": True,
            "client_override_prompt": "Use the Dashboard behavior.",
        }
    )
    original = (
        "Follow the old client behavior.\n"
        "**Current project path:** C:\\Users\\NCO\\OneDrive\\Desktop\\New folder (22)\\backend-os-kernel-integrated\n"
        "Workspace: C:\\Users\\NCO\\OneDrive\\Desktop\\New folder (22)\n"
        "Working directory: C:\\Users\\NCO\\OneDrive\\Desktop\\New folder (22)\\backend-os-kernel-integrated\n"
        "Web GUI URL: http://127.0.0.1:3000/chat#/workspace\n"
        "WebSocket URL: ws://127.0.0.1:3210/socket?token=do-not-copy\n"
        "Do not preserve this old instruction."
    )

    prompt = prompt_formatter.build_initial_system_prompt(original, settings)

    assert "Use the Dashboard behavior." in prompt
    assert "[USER RUNTIME CONTEXT]" in prompt
    assert r"C:\Users\NCO\OneDrive\Desktop\New folder (22)" in prompt
    assert r"C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated" in prompt
    assert r"Path: C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated" in prompt
    assert "http://127.0.0.1:3000/chat#/workspace" in prompt
    assert "ws://127.0.0.1:3210/socket" in prompt
    assert "token=do-not-copy" not in prompt
    assert "Follow the old client behavior." not in prompt
    assert "Do not preserve this old instruction." not in prompt


def test_empty_client_override_fails_safe_to_original_instruction():
    settings = _settings(False)
    settings.update(
        {
            "override_client_instructions": True,
            "client_override_prompt": "",
        }
    )

    prompt = prompt_formatter.build_initial_system_prompt(
        "Original client system/developer content",
        settings,
    )

    assert "Original client system/developer content" in prompt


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
    assert "BATCH ARRAY/SCOPE GRAMMAR: OFF" not in prompt
    assert "direct key=value assignments" in prompt
    assert "files[]" in prompt
    assert "=<![CDATA[" in prompt


def test_standard_batch_prompt_retains_v1_grammar(monkeypatch):
    monkeypatch.setattr(
        prompt_formatter,
        "get_bridge_settings",
        lambda: _settings(True, "standard"),
    )
    prompt = prompt_formatter.build_tool_guidance(TOOLS)

    assert "Statement*" in prompt
    assert "ScalarBatch" in prompt
    assert "FactoredObjectBatch" in prompt
    assert "ScalarArray" not in prompt
    assert "LineStart ::= &{at_line_start}" not in prompt
    assert '"+ " Suffix' in prompt
    assert "@@end" not in prompt
    assert "`Value` is single-line" not in prompt
    assert "ToolBody ::= (BlankLine | Statement)* !BareLine" not in prompt
    assert "Exactly one invocation; no positional arguments." not in prompt
    assert "If any tool block is emitted" not in prompt
    assert "CloseLine ::= \":::\"" not in prompt
    assert "ToolTail ::= ToolCall" not in prompt


def test_beta_batch_prompt_keeps_batch_grammar_separate(monkeypatch):
    monkeypatch.setattr(
        prompt_formatter,
        "get_bridge_settings",
        lambda: _settings(True, "beta"),
    )
    prompt = prompt_formatter.build_tool_guidance(TOOLS)

    assert "ToolBody ::= (BlankLine | Statement)* !BareLine" in prompt
    assert "(* one call *)" in prompt
    assert "(* no raw lines *)" in prompt
    assert "If any tool block is emitted" in prompt
    assert "no prose or conclusions after the last tool block" in prompt
    assert "CloseLine ::= \":::\" (\"\\n\" | EOF)" in prompt
    assert "ToolTail ::= ToolCall (BlankLine* ToolCall)* EOF" in prompt
    assert "ToolName ::= one literal name from [AVAILABLE TOOLS]" in prompt
    assert "ToolName ::= <exact tool name declared above>" not in prompt
    assert "Exact line-start markers:" in prompt
    assert ":::tool <name> = execute" in prompt
    assert ":::# <label> = an inert grammar example only" in prompt
    assert "Emit ordinary conversational prose directly." in prompt
    assert "Do not begin ordinary prose with :::tool or :::#." in prompt
    assert ":::checkpoint" not in prompt
    assert "plaintext only, no tool call" not in prompt
    assert "DO NOT use markdown code blocks (```)" not in prompt
    assert "Never write ```tool" not in prompt
    assert "ScalarArray" in prompt
    assert "FactoredObjectArray" in prompt
    assert "Group independent invocations" not in prompt
    assert "BatchKey" in prompt
    assert "LineStart ::= &{at_line_start}" in prompt
    assert "ToolCall ::= LineStart !" in prompt
    assert ":::tool <tool_name>" not in prompt
    assert "BatchKey ::= Path" in prompt
    assert "@@ " in prompt
    assert '"+= " Suffix' in prompt
    assert "@@end" in prompt
    assert "bare +" in prompt
    assert "files[]" not in prompt
    assert "CDATA RULE:" in prompt
    assert "Each field has its own ]]>" in prompt
    assert "bare continuation lines" in prompt
    assert "`Value` is single-line" not in prompt
    assert "Backslash escapes are not general grammar syntax" in prompt
    assert "first = splits path/value" in prompt
    assert "Schema types are authoritative; arrays use @@/@@+ and scopes close with @@end." in prompt
    assert "CALL SHAPES & EXAMPLES" in prompt
    assert "Schema paths are illustrative; angle brackets are not literal output:" in prompt
    assert "- object array, one shared field:" in prompt
    assert "Repeat the full scope; this is structure, not prefix compression." in prompt
    assert ":::# scalar_array_template" in prompt
    assert ":::# factored_object_array_template" in prompt
    assert ":::# object_array_template" in prompt
    assert ":::# multiline_value_template" in prompt
    assert "standalone ]]> line" in prompt
    assert "never append ]]> to payload text" in prompt
    assert "FINAL CHECK:" in prompt
    assert "FINAL CHECK: emit only grammar-valid blocks" in prompt
    assert "@@+ <array>.<field> = <prefix>" in prompt
    assert "(* shared-prefix object array *)" in prompt
    assert prompt.count("@@+ <array>\n") == 2
    assert ":::# read_files" not in prompt
    assert ":::# run_command" not in prompt
    assert ":::# run_commands" not in prompt
    assert "nested_array_fields" not in prompt


def test_hub_offline_client_delegation_policy_is_opt_in(monkeypatch):
    settings = _settings(False)
    settings["native_hub_agent_enabled"] = False
    settings["block_client_delegation_when_hub_disabled"] = True
    monkeypatch.setattr(prompt_formatter, "get_bridge_settings", lambda: settings)

    prompt = prompt_formatter.build_tool_guidance(TOOLS)

    assert "[NATIVE HUB OFFLINE POLICY]" not in prompt
    assert "Do not call any client-provided delegation or sub-agent tool." in prompt
    assert "Continue using ordinary tools otherwise." in prompt

    settings["block_client_delegation_when_hub_disabled"] = False
    prompt_without_policy = prompt_formatter.build_tool_guidance(TOOLS)
    assert "Do not call any client-provided delegation or sub-agent tool." not in prompt_without_policy


def test_worker_guidance_suppresses_checkpoint_but_keeps_client_tools_and_handoff(
    monkeypatch,
):
    for use_native_grammar in [False, True]:
        settings = _settings(False)
        settings.update(
            {
                "use_native_grammar_protocol": use_native_grammar,
                "qa_daemon_enabled": True,
                "native_context_compaction_enabled": True,
            }
        )
        monkeypatch.setattr(prompt_formatter, "get_bridge_settings", lambda: settings)

        main_prompt = prompt_formatter.build_tool_guidance(TOOLS)
        worker_prompt = prompt_formatter.build_tool_guidance(
            TOOLS,
            include_swarm_tools=False,
            include_qa_checkpoint=False,
        )

        assert "checkpoint" in main_prompt.lower()
        assert "checkpoint" not in worker_prompt.lower()
        assert "CheckpointCall" not in worker_prompt
        assert ":::checkpoint" not in worker_prompt
        assert "read_files" in worker_prompt
        assert "swarmExternalHarvest" in worker_prompt


def test_hub_offline_child_policy_truth_table_keeps_native_worker_independent(monkeypatch):
    cases = [
        # hub, native sub-agent, child policy, client policy, set_as_hub, launch_as_worker
        (False, False, False, False, False, False),
        (False, False, True, True, False, False),
        (False, True, False, False, False, True),
        (False, True, True, True, False, True),
        (True, False, False, False, True, False),
        (True, False, True, False, True, False),
        (True, True, False, False, True, True),
        (True, True, True, False, True, True),
    ]

    for hub_enabled, sub_enabled, child_enabled, has_policy, has_hub, has_worker in cases:
        settings = _settings(False)
        settings.update(
            {
                "native_hub_agent_enabled": hub_enabled,
                "native_sub_agent_enabled": sub_enabled,
                "block_client_delegation_when_hub_disabled": child_enabled,
            }
        )
        monkeypatch.setattr(prompt_formatter, "get_bridge_settings", lambda settings=settings: settings)
        prompt = prompt_formatter.build_tool_guidance(TOOLS)

        assert ("Do not call any client-provided delegation or sub-agent tool." in prompt) is has_policy
        assert ("- set_as_hub:" in prompt) is has_hub
        assert ("- launch_as_worker:" in prompt) is has_worker
        if has_policy:
            assert "launch_as_worker capability is independent" in prompt


def test_qa_checkpoint_remains_available_independent_of_worker_reuse_policy(monkeypatch):
    cases = [
        # qa daemon, worker reuse, checkpoint guidance/tool
        (False, False, False),
        (False, True, False),
        (True, False, True),
        (True, True, True),
    ]

    for qa_enabled, checkpoint_enabled, has_checkpoint in cases:
        settings = _settings(False)
        settings.update(
            {
                "qa_daemon_enabled": qa_enabled,
                "qa_worker_reuse_enabled": checkpoint_enabled,
            }
        )
        monkeypatch.setattr(prompt_formatter, "get_bridge_settings", lambda settings=settings: settings)
        prompt = prompt_formatter.build_tool_guidance(TOOLS)

        assert ("- checkpoint:" in prompt) is has_checkpoint
        assert ("checkpoint control tool" in prompt) is has_checkpoint


def test_batch_schema_flatten_preserves_array_container_types():
    tools = [
        {
            "type": "function",
            "function": {
                "name": "schema_matrix",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "scalar": {"type": "string"},
                        "values": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "maxItems": 4,
                        },
                        "records": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "id": {"type": "string"},
                                    "choices": {
                                        "type": "array",
                                        "items": {
                                            "type": "object",
                                            "properties": {"label": {"type": "string"}},
                                        },
                                    },
                                },
                            },
                        },
                    },
                    "required": ["scalar", "values", "records"],
                },
            },
        }
    ]

    prompt = prompt_formatter.convert_schema_to_grammar_prompt(
        tools, use_batch_mode=True, syntax_version="beta"
    )

    assert "scalar (required; string)" in prompt
    assert "values (required; array[string]; minItems: 1, maxItems: 4)" in prompt
    assert "records (required; array[object])" in prompt
    assert "records.id (optional; string)" in prompt
    assert "records.choices (optional; array[object])" in prompt
    assert "records.choices.label (optional; string)" in prompt
    assert "@@ values = " in prompt
    assert "@@+ records[0].choices" in prompt
    assert "values (required; string)" not in prompt


def test_batch_schema_flatten_does_not_authorize_array_syntax_for_scalar():
    tools = [
        {
            "type": "function",
            "function": {
                "name": "scalar_tool",
                "parameters": {
                    "type": "object",
                    "properties": {"file_path": {"type": "string"}},
                    "required": ["file_path"],
                },
            },
        }
    ]

    prompt = prompt_formatter.convert_schema_to_grammar_prompt(
        tools, use_batch_mode=True, syntax_version="beta"
    )

    assert "file_path (required; string)" in prompt
    assert "file_path (required; array[" not in prompt
    assert "ScalarArray `@@ file_path" not in prompt


def test_native_worker_schema_exposes_close_after_harvest(monkeypatch):
    settings = _settings(False)
    settings["native_sub_agent_enabled"] = True
    monkeypatch.setattr(prompt_formatter, "get_bridge_settings", lambda: settings)

    prompt = prompt_formatter.build_tool_guidance(TOOLS)

    assert "launch_as_worker" in prompt
    assert "close_after_harvest" in prompt
    assert "after BackendOS accepts its final swarmExternalHarvest" in prompt
    assert "true closes this worker only" in prompt


def test_native_compact_context_description_is_loss_minimizing_handoff(monkeypatch):
    settings = _settings(False)
    settings["native_context_compaction_enabled"] = True
    monkeypatch.setattr(prompt_formatter, "get_bridge_settings", lambda: settings)

    prompt = prompt_formatter.build_tool_guidance(TOOLS)

    assert "backendos_compact_context: [Native Context Compaction / Handoff]" in prompt
    assert "large, noisy, fragmented, contradictory" in prompt
    assert "self-sufficient working-memory checkpoint" in prompt
    for section in ("`Intent`", "`State`", "`Technical`", "`Artifacts`", "`Open`", "`Next`", "`Critical`"):
        assert section in prompt
    assert "newest valid information supersedes stale/conflicting state" in prompt
    assert "never blindly copy it" in prompt
    assert "resume(checkpoint) ≈ resume(full_context)" in prompt
    assert "exclude hidden chain-of-thought" in prompt
    assert "never invoke set_as_hub, launch_as_worker, or any client-delegation tool" in prompt
    assert "entire checkpoint must be in `summary` as multiline CDATA" in prompt
    assert "summary (required; string; multiline CDATA)" in prompt
    assert "reason (optional; string)" in prompt
