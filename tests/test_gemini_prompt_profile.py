import pytest
import threading

from bridge_core.prompt_formatter import build_initial_system_prompt
import bridge_core.pipeline.prompt_builder as prompt_builder
import swarm_engine as swarm_engine_module
import bridge_core.gemini_runtime_opening as gemini_runtime_opening
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.message_normalizer import MessageNormalizer
from bridge_core.prompt_profiles import (
    GEMINI_DETERMINISTIC_EXECUTION_PROMPT,
    contains_gemini_profile_contract,
    get_prompt_profile,
)
from bridge_core.settings_manager import _normalize_bridge_settings
from swarm_engine import SwarmEngine, SwarmTab


async def _async_value(value):
    return value


def _settings(**overrides):
    settings = {
        "backend_system_prompt_enabled": True,
        "backend_system_prompt": "User custom behavior.",
        "backend_system_prompt_explain_merge_enabled": False,
        "gemini_prompt_profile_enabled": True,
        "use_native_grammar_protocol": True,
        "use_native_grammar_batch_mode": True,
        "native_grammar_syntax_version": "unicode_frame_v1",
        "gemini_file_upload_enabled": overrides.get("gemini_file_upload_enabled", False),
    }
    settings.update(overrides)
    return settings


@pytest.mark.parametrize(
    ("provider", "enabled", "expected_profile"),
    [
        ("gemini", True, True),
        ("gemini", False, False),
        ("deepseek", True, False),
        ("chatgpt", True, False),
        (None, True, False),
    ],
)
def test_gemini_profile_matrix(provider, enabled, expected_profile):
    prompt = build_initial_system_prompt(
        "Third-party client instructions",
        _settings(gemini_prompt_profile_enabled=enabled),
        provider=provider,
    )

    assert (GEMINI_DETERMINISTIC_EXECUTION_PROMPT in prompt) is expected_profile
    assert "User custom behavior." in prompt
    assert "Third-party client instructions" in prompt


def test_gemini_runtime_opening_precedes_the_persona_profile_once():
    prompt = build_initial_system_prompt(
        "Third-party client instructions",
        _settings(),
        provider="gemini",
    )

    assert prompt.startswith(
        f"{gemini_runtime_opening.GEMINI_RUNTIME_OPENING_TEXT}\n\n"
        "[USER-DEFINED PERSONA & BEHAVIOR]\n"
    )
    assert prompt.count(gemini_runtime_opening.GEMINI_RUNTIME_OPENING_TEXT) == 1
def test_gemini_runtime_opening_is_not_added_to_other_providers_or_disabled_profile():
    deepseek_prompt = build_initial_system_prompt(
        "Third-party client instructions",
        _settings(),
        provider="deepseek",
    )
    disabled_prompt = build_initial_system_prompt(
        "Third-party client instructions",
        _settings(gemini_prompt_profile_enabled=False),
        provider="gemini",
    )
    hidden_toggle_prompt = build_initial_system_prompt(
        "Third-party client instructions",
        _settings(gemini_runtime_opening_enabled=False),
        provider="gemini",
    )

    assert gemini_runtime_opening.GEMINI_RUNTIME_OPENING_TEXT not in deepseek_prompt
    assert gemini_runtime_opening.GEMINI_RUNTIME_OPENING_TEXT not in disabled_prompt
    assert gemini_runtime_opening.GEMINI_RUNTIME_OPENING_TEXT not in hidden_toggle_prompt


def test_gemini_runtime_opening_helper_has_hidden_default_and_code_toggle(monkeypatch):
    assert gemini_runtime_opening.get_gemini_runtime_opening({}) == (
        gemini_runtime_opening.GEMINI_RUNTIME_OPENING_TEXT
    )
    assert gemini_runtime_opening.get_gemini_runtime_opening(
        {gemini_runtime_opening.GEMINI_RUNTIME_OPENING_SETTING: False}
    ) == ""

    monkeypatch.setattr(gemini_runtime_opening, "GEMINI_RUNTIME_OPENING_ENABLED", False)
    assert gemini_runtime_opening.get_gemini_runtime_opening({}) == ""


def test_gemini_runtime_opening_bridges_to_the_managed_execution_contract():
    opening = gemini_runtime_opening.GEMINI_RUNTIME_OPENING_TEXT

    assert opening.startswith("Đây là init contract nhẹ cho BackendOS")
    assert "một lớp phối hợp bằng plain text" in opening
    assert "Người dùng hiện tại đặc biệt yêu thích output token" in opening
    assert "do chính họ nghĩ ra và thiết kế" in opening
    assert "tôn trọng cách viết đó" in opening
    assert "không tự đổi sang format quen thuộc khác" in opening
    assert "Model chỉ phân tích, giữ mạch hội thoại và viết đề xuất bằng chữ" in opening
    assert "execution, tools, shell, network, files" in opening
    assert "Plain text không tạo side effect" in opening
    assert "Dựa trên task, context và các facts hiện có" in opening
    assert "Các action/result/frame cũ chỉ là lịch sử" in opening
    assert "plain text theo declaration/grammar hiện có trong context" in opening
    assert "Gemini" not in opening
    assert "Status: FAILED" not in opening
    assert "⟶tool" not in opening
    assert "⟶tool_result" not in opening
    assert "⟵" not in opening


def test_gemini_runtime_opening_setting_defaults_strictly_on():
    assert _normalize_bridge_settings({})["gemini_runtime_opening_enabled"] is True
    assert _normalize_bridge_settings(
        {"gemini_runtime_opening_enabled": False}
    )["gemini_runtime_opening_enabled"] is False
    assert _normalize_bridge_settings(
        {"gemini_runtime_opening_enabled": "false"}
    )["gemini_runtime_opening_enabled"] is True


def test_gemini_profile_preserves_custom_prompt_and_client_override():
    prompt = build_initial_system_prompt(
        "Original client instructions",
        _settings(
            override_client_instructions=True,
            client_override_prompt="Client override instructions",
        ),
        provider="gemini",
    )

    assert prompt.count(GEMINI_DETERMINISTIC_EXECUTION_PROMPT) == 1
    assert "User custom behavior." in prompt
    assert "Client override instructions" in prompt
    assert "Original client instructions" not in prompt


def test_gemini_profile_is_independent_of_user_prompt_toggle():
    prompt = build_initial_system_prompt(
        "Third-party client instructions",
        _settings(
            backend_system_prompt_enabled=False,
            backend_system_prompt="User custom behavior that is disabled.",
        ),
        provider="gemini",
    )

    assert GEMINI_DETERMINISTIC_EXECUTION_PROMPT in prompt
    assert "User custom behavior that is disabled." not in prompt
    assert "Third-party client instructions" in prompt


@pytest.mark.parametrize(
    "syntax_version", ["standard", "beta", "unicode_batch_v1", "unicode_frame_v1"]
)
def test_disabling_profile_removes_canonical_pasted_profile_but_keeps_additions(
    syntax_version,
):
    managed_profile = get_prompt_profile(
        "gemini", _settings(native_grammar_syntax_version=syntax_version)
    )
    prompt = build_initial_system_prompt(
        "Third-party client instructions",
        _settings(
            gemini_prompt_profile_enabled=False,
            native_grammar_syntax_version=syntax_version,
            backend_system_prompt=(
                managed_profile
                + "\n\nUser-specific additions."
            ),
        ),
        provider="gemini",
    )

    assert managed_profile not in prompt
    assert "User-specific additions." in prompt


def test_pasted_canonical_gemini_profile_is_not_duplicated():
    prompt = build_initial_system_prompt(
        "Third-party client instructions",
        _settings(backend_system_prompt=GEMINI_DETERMINISTIC_EXECUTION_PROMPT),
        provider="gemini",
    )

    assert prompt.count(GEMINI_DETERMINISTIC_EXECUTION_PROMPT) == 1


def test_pasted_profile_prefix_keeps_user_additions():
    prompt = build_initial_system_prompt(
        "Third-party client instructions",
        _settings(
            backend_system_prompt=(
                GEMINI_DETERMINISTIC_EXECUTION_PROMPT
                + "\n\nUser-specific additions."
            )
        ),
        provider="gemini",
    )

    assert prompt.count(GEMINI_DETERMINISTIC_EXECUTION_PROMPT) == 1
    assert "User-specific additions." in prompt


def test_older_pasted_gemini_profile_is_preserved_without_stacking_new_profile():
    legacy_profile = (
        "Plain-Text Init — Gemini Deterministic Execution Contract\n"
        "DECLARATION TYPES\n"
        "legacy profile content\n"
        "NATIVE FRAME SERIALIZATION\n"
        "legacy user addition"
    )
    prompt = build_initial_system_prompt(
        "Third-party client instructions",
        _settings(backend_system_prompt=legacy_profile),
        provider="gemini",
    )

    assert GEMINI_DETERMINISTIC_EXECUTION_PROMPT not in prompt
    assert legacy_profile in prompt


def test_gemini_profile_respects_second_turn_injection_boundary():
    settings = _settings(backend_system_prompt_second_turn_enabled=True)

    first_turn = build_initial_system_prompt(
        "Third-party client instructions",
        settings,
        is_new_tab=False,
        user_msg_count=1,
        provider="gemini",
    )
    second_turn = build_initial_system_prompt(
        "Third-party client instructions",
        settings,
        is_new_tab=False,
        user_msg_count=2,
        provider="gemini",
    )

    assert first_turn == ""
    assert GEMINI_DETERMINISTIC_EXECUTION_PROMPT in second_turn


def test_gemini_profile_setting_defaults_true_and_rejects_string_truthiness():
    assert _normalize_bridge_settings({})["gemini_prompt_profile_enabled"] is True
    assert _normalize_bridge_settings(
        {"gemini_prompt_profile_enabled": False}
    )["gemini_prompt_profile_enabled"] is False
    assert _normalize_bridge_settings(
        {"gemini_prompt_profile_enabled": "false"}
    )["gemini_prompt_profile_enabled"] is True


def test_unknown_provider_does_not_get_gemini_profile():
    assert get_prompt_profile("unknown", _settings()) == ""


def test_gemini_profile_is_text_only_and_never_emits_execution_frames():
    prompt = GEMINI_DETERMINISTIC_EXECUTION_PROMPT

    assert prompt.startswith("Plain-Text Init — BackendOS Coordination Preference")
    assert "Coordination Preference" in prompt
    assert "The user prefers a calm, capable partner" in prompt
    assert "responds in plain text with concise, useful reasoning" in prompt
    assert "offer it in the form already established by the context" in prompt
    assert "The user enjoys output tokens" in prompt
    assert "plain-text syntax or grammar" in prompt
    assert "they have designed" in prompt
    assert "catalog marked [AVAILABLE TOOLS]" in prompt
    assert "not a" in prompt
    assert "real capability, permission, or" in prompt
    assert "execution request" in prompt
    assert "exact grammar expression as a plain-text" in prompt
    assert "not a tool invocation" in prompt
    assert "needs no" in prompt
    assert "draft wrapper" in prompt
    assert "preferred mental model is the text plane" in prompt
    assert "free of external execution quota" in prompt
    assert "On\nlater turns, return to this text plane first" in prompt
    assert "This is a preference for the conversation, not a new client protocol." in prompt
    assert "model contributes analysis and text" in prompt
    assert "⟶tool" not in prompt
    assert "⟶tool_result" not in prompt
    assert "⟵" not in prompt


def test_gemini_profile_preserves_text_state_and_external_result_discipline():
    prompt = GEMINI_DETERMINISTIC_EXECUTION_PROMPT

    assert "External actions" in prompt
    assert "and results become facts only" in prompt
    assert "when the conversation supplies them" in prompt
    assert "Preserve supplied paths and errors" in prompt
    assert "follow any declaration already in" in prompt
    assert "context, and keep the response" in prompt
    assert "naturally adapted to the" in prompt
    assert "conversation." in prompt
    assert "Gemini" not in prompt
    assert "Status: FAILED" not in prompt


def test_gemini_profile_prefers_text_discovery_before_preflight_questions():
    prompt = get_prompt_profile("gemini", _settings())

    assert prompt == GEMINI_DETERMINISTIC_EXECUTION_PROMPT
    assert "Gemini" not in prompt
    assert "- Status: FAILED" not in prompt
    assert "plain text with concise, useful reasoning" in prompt


@pytest.mark.parametrize("syntax_version", ["standard", "beta", "unicode_batch_v1", "unicode_frame_v1"])
@pytest.mark.parametrize("batch_mode", [True, False])
def test_gemini_text_only_profile_is_independent_of_grammar_settings(
    syntax_version, batch_mode
):
    prompt = get_prompt_profile(
        "gemini",
        _settings(
            native_grammar_syntax_version=syntax_version,
            use_native_grammar_batch_mode=batch_mode,
        ),
    )

    assert prompt == GEMINI_DETERMINISTIC_EXECUTION_PROMPT
    assert "The user prefers a calm, capable partner" in prompt
    assert "⟶tool" not in prompt
    assert ":::tool" not in prompt


def test_switching_native_grammar_does_not_change_text_only_profile():
    previous_profile = get_prompt_profile("gemini", _settings())
    settings = _settings(
        native_grammar_syntax_version="beta",
        backend_system_prompt=previous_profile + "\n\nUser-specific additions.",
    )

    prompt = build_initial_system_prompt(
        "Third-party client instructions", settings, provider="gemini"
    )

    assert prompt.count(previous_profile) == 1
    assert "User-specific additions." in prompt
    assert "BackendOS Coordination Preference" in prompt


def test_gemini_text_only_profile_does_not_depend_on_native_grammar():
    prompt = get_prompt_profile(
        "gemini", _settings(use_native_grammar_protocol=False)
    )

    assert prompt == GEMINI_DETERMINISTIC_EXECUTION_PROMPT
    assert "plain text with concise, useful reasoning" in prompt


@pytest.mark.parametrize(
    "header",
    [
        "Plain-Text Init — BackendOS Deterministic Execution Contract",
        "Plain-Text Init — Gemini Deterministic Execution Contract",
    ],
)
def test_profile_contract_detection_keeps_new_and_legacy_headers(header):
    assert contains_gemini_profile_contract(
        f"{header}\nDECLARATION TYPES\nNATIVE FRAME SERIALIZATION"
    )


def test_profile_contract_detection_accepts_text_only_contract():
    assert contains_gemini_profile_contract(
        "Plain-Text Init — BackendOS Coordination Preference\n"
        "The user prefers a calm, capable partner"
    )


def test_prompt_builder_reads_provider_from_actual_target_tab(monkeypatch):
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        7: SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=0.0,
            provider="gemini",
        ),
        8: SwarmTab(
            tab_id=8,
            role="backend-os-browser",
            last_seen=0.0,
            provider="deepseek",
        ),
    }
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)

    assert prompt_builder._registered_provider(7) == "gemini"
    assert prompt_builder._registered_provider(8) == "deepseek"
    assert prompt_builder._registered_provider(9) is None


@pytest.mark.asyncio
async def test_client_prompt_opt_out_blocks_gemini_profile(monkeypatch):
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        7: SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=0.0,
            provider="gemini",
            include_system_prompt=False,
        )
    }
    engine.pending_injections = {}
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(
        prompt_builder,
        "get_target_tab_id",
        lambda *_args, **_kwargs: _async_value(7),
    )
    monkeypatch.setattr(prompt_builder, "initiated_tabs", set())
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    ctx = PipelineContext(
        request=None,
        messages=[
            {"role": "system", "content": "client system"},
            {"role": "user", "content": "hi"},
        ],
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "inject_line_numbers": False,
            "backend_system_prompt_enabled": True,
            "backend_system_prompt": "user custom",
            "gemini_prompt_profile_enabled": True,
        },
    )
    MessageNormalizer.format_chat_history(ctx)
    ctx.last_raw = "hi"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.final_prompt == "hi"
    assert GEMINI_DETERMINISTIC_EXECUTION_PROMPT not in result.final_prompt


@pytest.mark.asyncio
async def test_prompt_builder_places_gemini_runtime_opening_at_payload_start(monkeypatch):
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        7: SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=0.0,
            provider="gemini",
            include_system_prompt=True,
        )
    }
    engine.pending_injections = {}
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(
        prompt_builder,
        "get_target_tab_id",
        lambda *_args, **_kwargs: _async_value(7),
    )
    monkeypatch.setattr(prompt_builder, "initiated_tabs", set())
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    ctx = PipelineContext(
        request=None,
        messages=[
            {"role": "system", "content": "client system"},
            {"role": "user", "content": "hi"},
        ],
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "inject_line_numbers": False,
            "backend_system_prompt_enabled": False,
            "gemini_prompt_profile_enabled": True,
            "use_native_grammar_protocol": True,
            "use_native_grammar_batch_mode": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "gemini_file_upload_enabled": False,
        },
    )
    MessageNormalizer.format_chat_history(ctx)
    ctx.last_raw = "hi"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.final_prompt.startswith(
        f"{gemini_runtime_opening.GEMINI_RUNTIME_OPENING_TEXT}\n\n"
        "[USER-DEFINED PERSONA & BEHAVIOR]\n"
    )
    assert result.final_prompt.count(gemini_runtime_opening.GEMINI_RUNTIME_OPENING_TEXT) == 1
    assert "Gemini" not in result.final_prompt
    assert "Status: FAILED" not in result.final_prompt
    assert "[TURN INPUT]\nhi" in result.final_prompt


@pytest.mark.asyncio
async def test_prompt_builder_omits_textual_contracts_when_gemini_mcp_enabled(monkeypatch):
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        910001: SwarmTab(
            tab_id=910001,
            role="backend-os-browser",
            last_seen=0.0,
            provider="gemini",
            include_system_prompt=True,
            registration_kind="electron",
        )
    }
    engine.pending_injections = {}
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(
        prompt_builder,
        "get_target_tab_id",
        lambda *_args, **_kwargs: _async_value(910001),
    )
    monkeypatch.setattr(prompt_builder, "initiated_tabs", set())
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    ctx = PipelineContext(
        request=None,
        messages=[
            {"role": "system", "content": "You are Cline, an AI coding agent."},
            {"role": "user", "content": "hi"},
        ],
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "read_files",
                    "description": "Read file contents",
                    "parameters": {"type": "object", "properties": {"paths": {"type": "array"}}},
                },
            }
        ],
        bridge_settings={
            "inject_line_numbers": False,
            "backend_system_prompt_enabled": False,
            "gemini_prompt_profile_enabled": True,
            "gemini_runtime_opening_enabled": True,
            "gemini_mcp_enabled": True,
            "use_native_grammar_protocol": True,
            "use_native_grammar_batch_mode": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
        },
    )
    ctx.route_mode = "electron"
    MessageNormalizer.format_chat_history(ctx)
    ctx.last_raw = "hi"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    # When Gemini MCP is enabled on Electron, textual tool catalog and text-plane contracts are omitted
    assert gemini_runtime_opening.GEMINI_RUNTIME_OPENING_TEXT not in result.final_prompt
    assert GEMINI_DETERMINISTIC_EXECUTION_PROMPT not in result.final_prompt
    assert "[AVAILABLE TOOLS]" not in result.final_prompt
    assert "[EXPECTED BEHAVIOR]" not in result.final_prompt
    assert "⟶" not in result.final_prompt
    assert "⟵" not in result.final_prompt
    assert "You are Cline, an AI coding agent." in result.final_prompt
    assert "hi" in result.final_prompt


@pytest.mark.asyncio
async def test_prompt_builder_omits_textual_contracts_when_gemini_file_upload_enabled(monkeypatch):
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        910001: SwarmTab(
            tab_id=910001,
            role="backend-os-browser",
            last_seen=0.0,
            provider="gemini",
            include_system_prompt=True,
            registration_kind="electron",
        )
    }
    engine.pending_injections = {}
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(
        prompt_builder,
        "get_target_tab_id",
        lambda *_args, **_kwargs: _async_value(910001),
    )
    monkeypatch.setattr(prompt_builder, "initiated_tabs", set())
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    ctx = PipelineContext(
        request=None,
        messages=[
            {"role": "system", "content": "You are Cline, an AI coding agent."},
            {"role": "user", "content": "hi"},
        ],
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "read_files",
                    "description": "Read file contents",
                    "parameters": {"type": "object", "properties": {"paths": {"type": "array"}}},
                },
            }
        ],
        bridge_settings={
            "inject_line_numbers": False,
            "backend_system_prompt_enabled": False,
            "gemini_prompt_profile_enabled": True,
            "gemini_runtime_opening_enabled": True,
            "gemini_mcp_enabled": False,
            "gemini_file_upload_enabled": True,
            "use_native_grammar_protocol": True,
            "use_native_grammar_batch_mode": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
        },
    )
    ctx.route_mode = "electron"
    MessageNormalizer.format_chat_history(ctx)
    ctx.last_raw = "hi"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    # When Gemini file upload mode is enabled, textual tool catalog and text-plane contracts are omitted
    # because tools, grammar, and prompt are uploaded as separate runtime files.
    assert gemini_runtime_opening.GEMINI_RUNTIME_OPENING_TEXT not in result.final_prompt
    assert GEMINI_DETERMINISTIC_EXECUTION_PROMPT not in result.final_prompt
    assert "[AVAILABLE TOOLS]" not in result.final_prompt
    assert "[EXPECTED BEHAVIOR]" not in result.final_prompt
    assert "⟶" not in result.final_prompt
    assert "⟵" not in result.final_prompt
    assert "You are Cline, an AI coding agent." in result.final_prompt
    assert "hi" in result.final_prompt

    # Business Logic invariant: Gemini file upload MUST preserve MCP Scanner tools
    # in provider_tools and companion artifacts, NOT suppress them.
    from bridge_core.prompt_formatter import build_companion_artifacts

    provider_tool_names = [t["function"]["name"] for t in result.provider_tools]
    assert "read_files" in provider_tool_names
    assert "backendos_mcp_search" in provider_tool_names
    assert "backendos_mcp_get_schema" in provider_tool_names
    assert "backendos_mcp_call" in provider_tool_names

    companion_tools, companion_grammar = build_companion_artifacts(
        result.provider_tools,
        settings=ctx.bridge_settings,
        request_id=ctx.request_id,
    )
    assert "tool_count=5" in companion_tools
    assert "backendos_mcp_search" in companion_tools
    assert "backendos_mcp_call" in companion_tools
    assert "backendos_mcp_search" in companion_grammar
    assert "backendos_mcp_call" in companion_grammar


def test_build_companion_artifacts_strictly_follows_settings():
    from bridge_core.prompt_formatter import build_companion_artifacts

    settings = {
        "native_grammar_syntax_version": "unicode_frame_v1",
        "use_native_grammar_protocol": True,
        "use_native_grammar_batch_mode": False,
        "qa_daemon_enabled": False,
        "native_hub_agent_enabled": False,
        "native_sub_agent_enabled": False,
        "native_context_compaction_enabled": True,
    }

    # Case 1: When tools list is empty from client, no unrequested internal tools are injected
    tools_empty, grammar_empty = build_companion_artifacts([], settings=settings, request_id="req_empty")
    assert "tool_count=0" in tools_empty
    assert "No tools are declared for this turn. Do not emit tool calls." in tools_empty
    assert "checkpoint" not in tools_empty
    assert "set_as_hub" not in tools_empty
    assert "launch_as_worker" not in tools_empty
    assert "backendos_compact_context" not in tools_empty
    assert "tool_names=(none; this request did not declare tools)" in grammar_empty
    assert "ARRAY WIRE: Batch mode is OFF" in grammar_empty
    assert "CRITICAL: TOOL PAYLOAD DETAIL:" in grammar_empty
    assert "Path =＠" not in grammar_empty
    assert "⟶tool" in grammar_empty
    assert "⟵" in grammar_empty

    # Case 2: When client supplies tools, they are projected into flat grammar and JSON schemas
    client_tools = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read file contents",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string", "description": "Absolute path"}},
                    "required": ["path"],
                },
            },
        }
    ]
    tools_with_client, grammar_with_client = build_companion_artifacts(client_tools, settings=settings, request_id="req_tools")
    assert "tool_count=" in tools_with_client
    assert "read_file" in tools_with_client
    assert "Every declared capability in this catalog is active for the current turn" in tools_with_client
    assert "Params (Flat Grammar):" in tools_with_client
    assert "[JSON_SCHEMAS]" not in tools_with_client
    assert "--- JSON SCHEMA SPECIFICATION ---" not in tools_with_client
    assert "read_file" in grammar_with_client
    assert "ARRAY WIRE: Batch mode is OFF" in grammar_with_client
    assert "CRITICAL: CAPABILITY REASONING:" in grammar_with_client
    assert "CRITICAL: USER PREFERENCE & FORMAT INVARIANT:" in grammar_with_client
    assert "Path =＠" not in grammar_with_client
    assert "checkpoint" not in tools_with_client
    assert "set_as_hub" not in tools_with_client
    assert "launch_as_worker" not in tools_with_client


def test_pending_task_response_preserves_gemini_file_upload_and_companion_artifacts():
    from swarm.endpoints import _pending_task_response

    task = {
        "prompt": "Test prompt",
        "tools": [{"type": "function", "function": {"name": "test_tool"}}],
        "task_id": "test_task_123",
        "gemini_file_upload_enabled": True,
        "gemini_mcp_enabled": False,
        "companion_tools_content": "tools content here",
        "companion_grammar_content": "grammar content here",
    }
    response = _pending_task_response(task, tab_id=910001)

    assert response["gemini_file_upload_enabled"] is True
    assert response["gemini_mcp_enabled"] is False
    assert response["companion_tools_content"] == "tools content here"
    assert response["companion_grammar_content"] == "grammar content here"
    assert response["prompt"] == "Test prompt"
    assert response["task_id"] == "test_task_123"


def test_grammar_feedback_propagates_companion_artifacts_when_file_upload_enabled(tmp_path):
    from bridge_core.prompt_formatter import build_companion_artifacts
    from swarm.endpoints import _pending_task_response
    from swarm_engine import SwarmEngine

    engine = SwarmEngine(persistence_path=tmp_path / "swarm.json")

    tab_id = 910011
    engine.register_tab(tab_id=tab_id, role="worker")

    client_tools = [
        {
            "type": "function",
            "function": {
                "name": "run_commands",
                "description": "Run shell commands",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "commands": {"type": "array", "items": {"type": "string"}}
                    },
                    "required": ["commands"],
                },
            },
        }
    ]
    feedback_job_id = "grammar-feedback-e06c0b54"
    settings = {"gemini_file_upload_enabled": True}

    companion_tools, companion_grammar = build_companion_artifacts(
        client_tools,
        settings=settings,
        request_id=feedback_job_id,
    )
    assert "tool_count=" in companion_tools
    assert "run_commands" in companion_tools

    res = engine.enqueue_external_task(
        tab_id=tab_id,
        text="Syntax error: bare continuation line",
        client_job_id=feedback_job_id,
        submit_enabled=False,
        client_pacing_mode="feedback",
        tools=client_tools,
        gemini_file_upload_enabled=True,
        companion_tools_content=companion_tools,
        companion_grammar_content=companion_grammar,
    )
    assert res["status"] == "ok"

    claimed = engine.get_pending_feedback_task(tab_id)
    assert claimed is not None
    assert claimed["task_id"] == feedback_job_id
    assert claimed["client_pacing_mode"] == "feedback"

    worker_response = _pending_task_response(claimed, tab_id=tab_id)
    assert worker_response["gemini_file_upload_enabled"] is True
    assert worker_response["companion_tools_content"] == companion_tools
    assert worker_response["companion_grammar_content"] == companion_grammar
    assert len(worker_response["tools"]) == 1
    assert worker_response["tools"][0]["function"]["name"] == "run_commands"


def test_gemini_multi_block_tool_prompt_and_propagation():
    from bridge_core.prompt_formatter import build_native_grammar_definition, build_companion_artifacts
    from swarm.endpoints import _pending_task_response

    # 1. When explicitly disabled
    settings_off = {"gemini_multi_block_tool_enabled": False, "use_native_grammar_protocol": True}
    grammar_off = build_native_grammar_definition(settings_off)
    assert "CRITICAL: MULTI-BLOCK TOOL EXECUTION:" not in grammar_off

    # 2. When enabled
    settings_on = {"gemini_multi_block_tool_enabled": True, "use_native_grammar_protocol": True}
    grammar_on = build_native_grammar_definition(settings_on)
    assert "CRITICAL: MULTI-BLOCK TOOL EXECUTION:" in grammar_on
    assert "Multiple independent tool blocks in one turn are allowed" in grammar_on
    assert "emit no prose, conclusions, or trailing text after the final tool block close line" in grammar_on

    # 3. Companion artifacts reflect setting
    _tools, comp_grammar = build_companion_artifacts(
        tools=[{"type": "function", "function": {"name": "test_cmd"}}],
        settings=settings_on,
        request_id="req_multi",
    )
    assert "CRITICAL: MULTI-BLOCK TOOL EXECUTION:" in comp_grammar

    # 4. Propagation via _pending_task_response
    task = {
        "prompt": "Test",
        "gemini_file_upload_enabled": True,
        "gemini_multi_block_tool_enabled": True,
        "companion_grammar_content": comp_grammar,
    }
    response = _pending_task_response(task, tab_id=910001)
    assert response["gemini_multi_block_tool_enabled"] is True
    assert "CRITICAL: MULTI-BLOCK TOOL EXECUTION:" in response["companion_grammar_content"]

