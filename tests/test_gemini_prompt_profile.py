import pytest
import threading

from bridge_core.prompt_formatter import build_initial_system_prompt
import bridge_core.pipeline.prompt_builder as prompt_builder
import swarm_engine as swarm_engine_module
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.message_normalizer import MessageNormalizer
from bridge_core.prompt_profiles import (
    GEMINI_DETERMINISTIC_EXECUTION_PROMPT,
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


def test_disabling_profile_removes_canonical_pasted_profile_but_keeps_additions():
    prompt = build_initial_system_prompt(
        "Third-party client instructions",
        _settings(
            gemini_prompt_profile_enabled=False,
            backend_system_prompt=(
                GEMINI_DETERMINISTIC_EXECUTION_PROMPT
                + "\n\nUser-specific additions."
            ),
        ),
        provider="gemini",
    )

    assert GEMINI_DETERMINISTIC_EXECUTION_PROMPT not in prompt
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


@pytest.mark.parametrize(
    ("native_enabled", "syntax_version"),
    [
        (False, "unicode_frame_v1"),
        (True, "standard"),
        (True, "beta"),
        (True, "unicode_batch_v1"),
    ],
)
def test_gemini_profile_requires_unicode_frame_protocol(native_enabled, syntax_version):
    settings = _settings(
        use_native_grammar_protocol=native_enabled,
        native_grammar_syntax_version=syntax_version,
    )

    assert get_prompt_profile("gemini", settings) == ""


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
