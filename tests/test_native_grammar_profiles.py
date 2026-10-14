import pytest

from bridge_core.native_grammar_profiles import (
    NativeGrammarProfileError,
    get_native_grammar_profile_metadata,
    get_native_grammar_profiles,
    resolve_native_grammar_profile,
)


def test_registry_exposes_current_profiles_as_safe_metadata():
    profiles = get_native_grammar_profiles()
    assert [profile.id for profile in profiles] == ["standard", "beta"]
    assert get_native_grammar_profile_metadata() == [
        {
            "id": "standard",
            "label": "Standard",
            "version_label": "v1",
            "status": "stable",
            "supports_batch": True,
        },
        {
            "id": "beta",
            "label": "Beta",
            "version_label": "v2",
            "status": "experimental",
            "supports_batch": True,
        },
    ]


def test_profile_resolution_keeps_legacy_read_fallback_explicit():
    assert resolve_native_grammar_profile("unknown").id == "standard"


def test_profile_resolution_strict_mode_rejects_unknown_values():
    with pytest.raises(
        NativeGrammarProfileError,
        match="unsupported native grammar profile",
    ):
        resolve_native_grammar_profile("unknown", strict=True)
