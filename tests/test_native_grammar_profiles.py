import pytest
from dataclasses import replace
from types import MappingProxyType

import bridge_core.native_grammar_profiles as profile_module
from bridge_core.native_grammar_profiles import (
    DEFAULT_NATIVE_GRAMMAR_PROFILE_ID,
    NATIVE_GRAMMAR_SYNTAX_STANDARD,
    NATIVE_GRAMMAR_SYNTAX_UNICODE_FRAME,
    NativeGrammarProfileError,
    get_native_grammar_profile_metadata,
    get_native_grammar_profiles,
    resolve_native_grammar_profile,
)


def test_registry_exposes_current_profiles_as_safe_metadata():
    profiles = get_native_grammar_profiles()
    assert [profile.id for profile in profiles] == [
        "standard",
        "beta",
        "unicode_batch_v1",
        "unicode_frame_v1",
    ]
    assert get_native_grammar_profile_metadata() == [
        {
            "id": "standard",
            "label": "Standard",
            "version_label": "v1",
            "status": "stable",
            "supports_batch": True,
            "tool_open_marker": ":::tool",
            "tool_close_marker": ":::",
            "tool_result_open_marker": ":::tool_result",
            "tool_result_close_marker": ":::",
            "checkpoint_open_marker": ":::checkpoint",
            "example_open_marker": ":::#",
        },
        {
            "id": "beta",
            "label": "Beta",
            "version_label": "v2",
            "status": "experimental",
            "supports_batch": True,
            "tool_open_marker": ":::tool",
            "tool_close_marker": ":::",
            "tool_result_open_marker": ":::tool_result",
            "tool_result_close_marker": ":::",
            "checkpoint_open_marker": ":::checkpoint",
            "example_open_marker": ":::#",
        },
        {
            "id": "unicode_batch_v1",
            "label": "Unicode Batch",
            "version_label": "v3",
            "status": "experimental",
            "supports_batch": True,
            "tool_open_marker": ":::tool",
            "tool_close_marker": ":::",
            "tool_result_open_marker": ":::tool_result",
            "tool_result_close_marker": ":::",
            "checkpoint_open_marker": ":::checkpoint",
            "example_open_marker": ":::#",
        },
        {
            "id": "unicode_frame_v1",
            "label": "Unicode Frame",
            "version_label": "v4",
            "status": "experimental",
            "supports_batch": True,
            "tool_open_marker": "⟶tool",
            "tool_close_marker": "⟵",
            "tool_result_open_marker": "⟶tool_result",
            "tool_result_close_marker": "⟵",
            "checkpoint_open_marker": "⟶checkpoint",
            "example_open_marker": "⟶#",
        },
    ]


def test_aecon_path_factorization_is_explicitly_disabled_for_unicode_profiles():
    profiles = {profile.id: profile for profile in get_native_grammar_profiles()}

    assert profiles["standard"].aecon_path_factorization_enabled is True
    assert profiles["beta"].aecon_path_factorization_enabled is True
    assert profiles["standard"].aecon_result_path_base_enabled is True
    assert profiles["beta"].aecon_result_path_base_enabled is True
    assert profiles["unicode_batch_v1"].aecon_path_factorization_enabled is False
    assert profiles["unicode_batch_v1"].aecon_result_path_base_enabled is True
    assert profiles["unicode_frame_v1"].aecon_path_factorization_enabled is False
    assert profiles["unicode_frame_v1"].aecon_dialect == "path_base_v1"
    assert profiles["unicode_frame_v1"].aecon_result_path_base_enabled is True


def test_profile_resolution_keeps_legacy_read_fallback_explicit():
    assert DEFAULT_NATIVE_GRAMMAR_PROFILE_ID == NATIVE_GRAMMAR_SYNTAX_UNICODE_FRAME
    assert resolve_native_grammar_profile("unknown").id == NATIVE_GRAMMAR_SYNTAX_STANDARD


def test_profile_resolution_strict_mode_rejects_unknown_values():
    with pytest.raises(
        NativeGrammarProfileError,
        match="unsupported native grammar profile",
    ):
        resolve_native_grammar_profile("unknown", strict=True)


def test_disabled_profile_falls_back_on_read_and_rejects_strict_write(monkeypatch):
    standard = resolve_native_grammar_profile("standard")
    disabled = replace(
        standard,
        id="disabled-profile",
        label="Disabled",
        status="disabled",
    )
    monkeypatch.setattr(
        profile_module,
        "_PROFILE_REGISTRY",
        MappingProxyType({"standard": standard, "disabled-profile": disabled}),
    )

    assert resolve_native_grammar_profile("disabled-profile").id == "standard"
    with pytest.raises(NativeGrammarProfileError, match="is disabled"):
        resolve_native_grammar_profile("disabled-profile", strict=True)
