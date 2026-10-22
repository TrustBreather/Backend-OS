from bridge_core.context_compactor import COMPACT_TOOL_NAME
from bridge_core.internal_tool_registry import (
    get_internal_tool_capabilities,
    get_internal_tool_definitions,
    get_internal_tool_disabled_message,
    get_internal_tool_names,
    is_internal_tool_enabled,
)
import bridge_core.prompt_formatter as prompt_formatter


def test_compact_context_capability_is_registered_with_bridge_setting_gate():
    capabilities = get_internal_tool_capabilities()

    assert [capability.name for capability in capabilities] == [COMPACT_TOOL_NAME]
    assert capabilities[0].setting_key == "native_context_compaction_enabled"
    assert is_internal_tool_enabled(
        COMPACT_TOOL_NAME,
        {"native_context_compaction_enabled": True},
    ) is True
    assert is_internal_tool_enabled(
        COMPACT_TOOL_NAME,
        {"native_context_compaction_enabled": False},
    ) is False
    assert get_internal_tool_disabled_message(COMPACT_TOOL_NAME).startswith(
        "[System Error]\nNative context compaction is disabled"
    )


def test_disabled_internal_tool_remains_parseable_but_not_exposed():
    disabled = {"native_context_compaction_enabled": False}

    assert COMPACT_TOOL_NAME in get_internal_tool_names(disabled)
    assert COMPACT_TOOL_NAME not in get_internal_tool_names(
        disabled,
        include_disabled=False,
    )
    assert get_internal_tool_definitions(disabled)
    assert get_internal_tool_definitions(disabled, include_disabled=False) == []


def test_enabled_internal_tool_is_exposed_from_the_same_registry():
    enabled = {"native_context_compaction_enabled": True}
    definitions = get_internal_tool_definitions(enabled, include_disabled=False)

    assert [definition["function"]["name"] for definition in definitions] == [
        COMPACT_TOOL_NAME
    ]
    parameters = definitions[0]["function"]["parameters"]
    assert parameters["required"] == ["summary"]
    assert parameters["additionalProperties"] is False


def test_prompt_exposure_follows_the_registry_setting(monkeypatch):
    settings = {
        "native_context_compaction_enabled": True,
        "native_hub_agent_enabled": False,
        "native_sub_agent_enabled": False,
        "qa_daemon_enabled": False,
        "use_native_grammar_protocol": False,
    }
    monkeypatch.setattr(prompt_formatter, "get_bridge_settings", lambda: settings)

    enabled_prompt = prompt_formatter.build_tool_guidance([])
    assert COMPACT_TOOL_NAME in enabled_prompt

    settings["native_context_compaction_enabled"] = False
    disabled_prompt = prompt_formatter.build_tool_guidance([])
    assert COMPACT_TOOL_NAME not in disabled_prompt
