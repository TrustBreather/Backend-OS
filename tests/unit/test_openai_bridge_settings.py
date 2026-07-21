import json

import openai_bridge


def test_bridge_settings_default_includes_backend_prompt_fields(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(openai_bridge, "BRIDGE_SETTINGS_FILE", str(settings_file))

    settings = openai_bridge.get_bridge_settings()

    assert settings["inject_line_numbers"] is True
    assert settings["auto_provision_on_missing"] is False
    assert settings["backend_system_prompt_enabled"] is False
    assert settings["backend_system_prompt"] == ""
    assert settings["preferred_provider"] == "deepseek"


def test_save_bridge_settings_sanitizes_backend_prompt_and_provider(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(openai_bridge, "BRIDGE_SETTINGS_FILE", str(settings_file))

    saved = openai_bridge.save_bridge_settings({
        "backend_system_prompt_enabled": True,
        "backend_system_prompt": "a" * (openai_bridge.MAX_BACKEND_SYSTEM_PROMPT_CHARS + 10),
        "preferred_provider": "../bad-provider",
    })

    assert saved["backend_system_prompt_enabled"] is True
    assert len(saved["backend_system_prompt"]) == openai_bridge.MAX_BACKEND_SYSTEM_PROMPT_CHARS
    assert saved["preferred_provider"] == "deepseek"
    assert json.loads(settings_file.read_text(encoding="utf-8")) == saved


def test_build_initial_system_prompt_combines_backend_before_third_party():
    settings = {
        "backend_system_prompt_enabled": True,
        "backend_system_prompt": "Backend goal",
    }

    prompt = openai_bridge.build_initial_system_prompt("Third party prompt", settings)

    assert prompt.startswith("[BACKEND OS SESSION CONTEXT]\nBackend goal")
    assert "[3RD PARTY SYSTEM PROMPT]\nThird party prompt" in prompt


def test_build_initial_system_prompt_omits_disabled_backend_prompt():
    settings = {
        "backend_system_prompt_enabled": False,
        "backend_system_prompt": "Backend goal",
    }

    prompt = openai_bridge.build_initial_system_prompt("Third party prompt", settings)

    assert "Backend goal" not in prompt
    assert prompt == "[3RD PARTY SYSTEM PROMPT]\nThird party prompt"
