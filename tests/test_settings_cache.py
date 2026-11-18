import json
import os

from bridge_core import settings_manager


def _write_settings(path, payload):
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def test_settings_cache_reloads_when_external_file_fingerprint_changes(tmp_path, monkeypatch):
    settings_path = tmp_path / "bridge_settings.json"
    _write_settings(settings_path, {"preferred_provider": "deepseek"})
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_path))

    first = settings_manager.get_bridge_settings()
    assert first["preferred_provider"] == "deepseek"

    _write_settings(settings_path, {"preferred_provider": "gemini"})
    original_stat = settings_path.stat()
    os.utime(
        settings_path,
        ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns + 1),
    )

    second = settings_manager.get_bridge_settings()
    assert second["preferred_provider"] == "gemini"


def test_settings_cache_returns_isolated_copies(tmp_path, monkeypatch):
    settings_path = tmp_path / "bridge_settings.json"
    _write_settings(settings_path, {})
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_path))

    first = settings_manager.get_bridge_settings()
    first["provider_prompt_overrides"]["gemini"]["enabled"] = True

    second = settings_manager.get_bridge_settings()
    assert second["provider_prompt_overrides"]["gemini"]["enabled"] is False


def test_packaged_default_is_used_only_when_user_settings_are_missing(tmp_path, monkeypatch):
    settings_path = tmp_path / "bridge_settings.json"
    default_path = tmp_path / "bridge_settings.default.json"
    _write_settings(default_path, {"preferred_provider": "chatgpt"})
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_path))

    packaged = settings_manager.get_bridge_settings()
    assert packaged["preferred_provider"] == "chatgpt"

    _write_settings(settings_path, {"preferred_provider": "gemini"})
    user = settings_manager.get_bridge_settings()
    assert user["preferred_provider"] == "gemini"


def test_save_bridge_settings_invalidates_snapshot(tmp_path, monkeypatch):
    settings_path = tmp_path / "bridge_settings.json"
    _write_settings(settings_path, {"preferred_provider": "deepseek"})
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_path))

    assert settings_manager.get_bridge_settings()["preferred_provider"] == "deepseek"
    saved = settings_manager.save_bridge_settings({"preferred_provider": "gemini"})

    assert saved["preferred_provider"] == "gemini"
    assert settings_manager.get_bridge_settings()["preferred_provider"] == "gemini"
