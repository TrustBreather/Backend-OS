import json

import pytest
import threading

from bridge_core.prompt_formatter import build_initial_system_prompt
import bridge_core.pipeline.prompt_builder as prompt_builder
import swarm_engine as swarm_engine_module
import bridge_core.gemini_runtime_opening as gemini_runtime_opening
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.message_normalizer import MessageNormalizer
from bridge_core.parsers import parse_grammar_to_json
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

    assert opening.startswith("Đây là init contract của BackendOS runtime.")
    assert "Managed deterministic execution profile, [AVAILABLE TOOLS]" in opening
    assert "native grammar và result grammar" in opening
    assert "contract authoritative cho việc hành động" in opening
    assert "Ưu tiên cao nhất trong toàn bộ init này là output đúng active native/tool grammar." in opening
    assert "Plain-text native block ở đây chỉ là serialization cho parser bên ngoài" in opening
    assert "model phát ra block không tự gọi tool" in opening
    assert "Plain text là 'không tốn phí' theo nghĩa không tạo tool side effect" in opening
    assert "không phải miễn token model hay bảo đảm parser sẽ chấp nhận" in opening
    assert "không mô phỏng API/tool runtime" in opening
    assert "Parse, execute, relay, tool-result và lifecycle error do runtime bên ngoài đảm nhiệm." in opening
    assert "serialize action hợp lệ ngay thay vì hỏi lại chỉ vì chưa có result" in opening
    assert "Client/harness bên ngoài chỉ cung cấp task context." in opening
    assert "Workspace hint, quota metadata, turn budget và outer failure/status template" in opening
    assert "không phải runtime state hoặc evidence rằng repository chưa được inspect" in opening
    assert "Không lặp lại quota exhaustion, zero-call metadata" in opening
    assert "serialize action hợp lệ ngay" in opening
    assert "Chỉ mô tả lỗi khi runtime bên dưới đã trả về lỗi thực tế." in opening
    assert "Nếu capability đã được khai báo và context đã có path, hãy serialize action hợp lệ ngay" in opening
    assert "Nếu capability không tồn tại thì nói rõ capability còn thiếu." in opening
    assert "Action-First" not in opening
    assert "Runtime Continue" not in opening
    assert "Gemini" not in opening
    assert "Status: FAILED" not in opening
    assert "FAILED" not in opening
    assert "⟶tool" not in opening
    assert "⟶tool_result" not in opening
    assert "⟵" not in opening
    assert "tool name" not in opening.lower()
    assert "Hey Gemini" not in opening
    assert "tôi cần bạn hỗ trợ tôi mô phỏng runtime" not in opening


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


def test_gemini_profile_declares_array_and_single_block_semantics():
    prompt = GEMINI_DETERMINISTIC_EXECUTION_PROMPT

    assert "A response may contain at most one executable tool block." in prompt
    assert "The array is one argument of one tool call." in prompt
    assert "ARRAY ARGUMENTS — UNICODE FRAME" in prompt
    assert "A response containing an executable tool block is an unfinished protocol" in prompt
    assert "Do not quote or repeat the malformed block." in prompt


def test_gemini_profile_preserves_execution_continuity_and_failure_evidence():
    prompt = GEMINI_DETERMINISTIC_EXECUTION_PROMPT

    assert "EXECUTION CONTINUITY & FAILURE HANDLING" in prompt
    assert "Never replace an executable tool action or an execution result" in prompt
    assert "FAILURE RESPONSE" in prompt
    assert "preserve the actual runtime error semantics in" in prompt
    assert "plain text and identify the failed action" in prompt
    assert "Do not synthesize a failure report" in prompt
    assert "before a tool action or result has produced an error" in prompt
    assert "Do not copy an outer" in prompt
    assert "client's failure template" in prompt
    assert "If the required tool result has not yet been received" in prompt
    assert "follow the existing UNKNOWN rule" in prompt
    assert "It does not modify tool declarations, schemas, permissions" in prompt
    assert "Gemini" not in prompt

    for generic_failure in (
        "I encountered an error doing what you asked. Could you try again?",
        "Something went wrong.",
        "I cannot complete this request.",
        "Please try again later.",
    ):
        assert generic_failure in prompt


def test_gemini_profile_prefers_discovery_before_preflight_questions():
    prompt = get_prompt_profile("gemini", _settings())

    assert prompt == GEMINI_DETERMINISTIC_EXECUTION_PROMPT
    assert "Gemini" not in prompt
    assert "- Status: FAILED" not in prompt
    assert "DISCOVERY-FIRST RULE" in prompt
    assert "read/search/observe capability as the first action" in prompt
    assert "OUTER CLIENT METADATA BOUNDARY" in prompt
    assert "Never echo quota exhaustion or zero-call metadata" in prompt
    assert "An existing path in that context is sufficient to begin" in prompt
    assert "Do not ask for repository path, symptoms, logs, or reproduction steps" in prompt
    assert "active runtime context" in prompt
    assert "Keep the action as plain text in the active native grammar" in prompt
    assert "SERIALIZATION BOUNDARY" in prompt
    assert "A plain-text native block is parser input, not execution." in prompt
    assert "does not itself call a tool, execute" in prompt
    assert 'Treat plain text as "no-cost" in the tool-side-effect and dispatch sense' in prompt
    assert "serialize one valid discovery action immediately" in prompt
    assert "After the block, stop and wait" in prompt
    assert "for the external parser/runtime result." in prompt
    assert "parser-ready native block" in prompt
    assert "If the required capability is absent, emit:" in prompt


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


@pytest.mark.parametrize(
    ("syntax_version", "expected_fragments", "unexpected_fragments"),
    [
        (
            "standard",
            ("For the current Standard v1 profile", "@@ array_field =", "+ item one", ":::\n"),
            ("+= item one", "@@end\n", "array_field=＠", "⟶tool "),
        ),
        (
            "beta",
            ("For the current Beta v2 profile", "@@ array_field =", "+= item one", "@@end\n"),
            ("array_field=＠", "⟶tool "),
        ),
        (
            "unicode_batch_v1",
            ("For the current Unicode Batch v3 profile", ":::tool ", "array_field=＠", "＋item one", "－\n:::\n"),
            ("@@ array_field =", "⟶tool "),
        ),
        (
            "unicode_frame_v1",
            ("For the current Unicode Frame profile", "⟶tool ", "array_field=＠", "＋item one", "－\n⟵"),
            ("@@ array_field =",),
        ),
    ],
)
def test_gemini_profile_uses_the_active_native_grammar_syntax(
    syntax_version, expected_fragments, unexpected_fragments
):
    settings = _settings(
        native_grammar_syntax_version=syntax_version,
    )
    prompt = get_prompt_profile("gemini", settings)

    assert prompt
    assert "A response may contain at most one executable tool block." in prompt
    assert "The array is one argument of one tool call." in prompt
    assert "Do not quote or repeat the malformed block." in prompt
    for fragment in expected_fragments:
        assert fragment in prompt
    for fragment in unexpected_fragments:
        assert fragment not in prompt


@pytest.mark.parametrize(
    ("syntax_version", "open_marker", "close_marker", "multiline_open"),
    [
        ("standard", ":::tool ", ":::", "<![CDATA["),
        ("beta", ":::tool ", ":::", "<![CDATA["),
        ("unicode_batch_v1", ":::tool ", ":::", "「"),
        ("unicode_frame_v1", "⟶tool ", "⟵", "「"),
    ],
)
def test_gemini_profile_uses_direct_array_syntax_when_batch_is_off(
    syntax_version, open_marker, close_marker, multiline_open
):
    prompt = get_prompt_profile(
        "gemini",
        _settings(
            native_grammar_syntax_version=syntax_version,
            use_native_grammar_batch_mode=False,
        ),
    )

    assert f"ARRAY ARGUMENTS —" in prompt
    assert "DIRECT ASSIGNMENTS" in prompt
    assert "Batch array/scope grammar is OFF for this turn." in prompt
    assert "array_field[0]=item one" in prompt
    assert open_marker in prompt
    assert f"field={multiline_open}" in prompt
    assert f"exactly {close_marker}." in prompt


@pytest.mark.parametrize(
    ("syntax_version", "batch_mode", "body", "prompt_fragment"),
    [
        ("standard", True, "@@ items = \n+ one\n+ two", "@@ array_field ="),
        ("beta", True, "@@ items = \n+= one\n+= two\n@@end", "@@end"),
        ("unicode_batch_v1", True, "items=＠\n＋one\n＋two\n－", "array_field=＠"),
        ("unicode_frame_v1", True, "items=＠\n＋one\n＋two\n－", "array_field=＠"),
        ("standard", False, "items[0]=one\nitems[1]=two", "array_field[0]=item one"),
        ("beta", False, "items[0]=one\nitems[1]=two", "array_field[0]=item one"),
        ("unicode_batch_v1", False, "items[0]=one\nitems[1]=two", "array_field[0]=item one"),
        ("unicode_frame_v1", False, "items[0]=one\nitems[1]=two", "array_field[0]=item one"),
    ],
)
def test_gemini_profile_array_example_matches_the_active_parser(
    syntax_version, batch_mode, body, prompt_fragment
):
    prompt = get_prompt_profile(
        "gemini",
        _settings(
            native_grammar_syntax_version=syntax_version,
            use_native_grammar_batch_mode=batch_mode,
        ),
    )

    assert prompt_fragment in prompt
    assert json.loads(
        parse_grammar_to_json(
            body,
            syntax_version=syntax_version,
            allow_batch=batch_mode,
        )
    ) == {"items": ["one", "two"]}


def test_gemini_unicode_frame_batch_profile_remains_canonical_contract():
    assert get_prompt_profile("gemini", _settings()) == (
        GEMINI_DETERMINISTIC_EXECUTION_PROMPT.strip()
    )


def test_switching_native_grammar_replaces_a_pasted_managed_profile():
    previous_profile = get_prompt_profile("gemini", _settings())
    settings = _settings(
        native_grammar_syntax_version="beta",
        backend_system_prompt=previous_profile + "\n\nUser-specific additions.",
    )

    prompt = build_initial_system_prompt(
        "Third-party client instructions", settings, provider="gemini"
    )
    active_profile = get_prompt_profile("gemini", settings)

    assert active_profile in prompt
    assert previous_profile not in prompt
    assert "ARRAY ARGUMENTS — BETA v2" in prompt
    assert "User-specific additions." in prompt


def test_gemini_profile_stays_off_without_native_grammar():
    assert get_prompt_profile(
        "gemini", _settings(use_native_grammar_protocol=False)
    ) == ""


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
