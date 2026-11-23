import json
import os
import sys
from types import SimpleNamespace

from bridge_core import settings_manager
from mcp_core import mcp_protocol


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


def test_legacy_fresh_client_defaults_migrate_once_and_persist(tmp_path, monkeypatch):
    settings_path = tmp_path / "bridge_settings.json"
    _write_settings(
        settings_path,
        {
            "preferred_provider": "gemini",
            "chatgpt_client_tool_result_mode": "browser_continuation",
            "backendos_connector_display_name": "Codex Native2",
            "deepseek_deepthink": False,
        },
    )
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_path))

    migrated = settings_manager.get_bridge_settings()

    assert migrated["preferred_provider"] == "gemini"
    assert migrated["chatgpt_client_tool_result_mode"] == "mcp_deferred_result"
    assert migrated["backendos_connector_display_name"] == "backend os"
    assert migrated["deepseek_deepthink"] is True
    assert migrated[settings_manager.BRIDGE_SETTINGS_SCHEMA_KEY] == (
        settings_manager.BRIDGE_SETTINGS_SCHEMA_VERSION
    )
    persisted = json.loads(settings_path.read_text(encoding="utf-8"))
    assert persisted["chatgpt_client_tool_result_mode"] == "mcp_deferred_result"
    assert persisted["backendos_connector_display_name"] == "backend os"
    assert persisted["deepseek_deepthink"] is True

    # Once versioned, an explicit user choice must not be silently migrated
    # back to the current defaults on later reads.
    saved = settings_manager.save_bridge_settings(
        {
            "chatgpt_client_tool_result_mode": "browser_continuation",
            "deepseek_deepthink": False,
        }
    )
    assert saved["chatgpt_client_tool_result_mode"] == "browser_continuation"
    assert saved["deepseek_deepthink"] is False
    reloaded = settings_manager.get_bridge_settings()
    assert reloaded["chatgpt_client_tool_result_mode"] == "browser_continuation"
    assert reloaded["deepseek_deepthink"] is False


def test_legacy_settings_migration_preserves_customized_values(tmp_path, monkeypatch):
    settings_path = tmp_path / "bridge_settings.json"
    original = {
        "chatgpt_client_tool_result_mode": "browser_continuation",
        "backendos_connector_display_name": "My Connector",
        "deepseek_deepthink": False,
    }
    _write_settings(settings_path, original)
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_path))

    loaded = settings_manager.get_bridge_settings()

    assert loaded["chatgpt_client_tool_result_mode"] == "browser_continuation"
    assert loaded["backendos_connector_display_name"] == "My Connector"
    assert loaded["deepseek_deepthink"] is False
    assert json.loads(settings_path.read_text(encoding="utf-8")) == original


def test_schema1_default_provider_wait_migrates_to_max_once(tmp_path, monkeypatch):
    settings_path = tmp_path / "bridge_settings.json"
    _write_settings(
        settings_path,
        {
            settings_manager.BRIDGE_SETTINGS_SCHEMA_KEY: 1,
            "preferred_provider": "gemini",
            "chatgpt_client_tool_result_mode": "mcp_deferred_result",
            "backendos_connector_display_name": "backend os",
            "deepseek_deepthink": True,
            "provider_response_wait_timeout_ms": 120_000,
        },
    )
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_path))

    migrated = settings_manager.get_bridge_settings()

    assert migrated["preferred_provider"] == "gemini"
    assert migrated["provider_response_wait_timeout_ms"] == 1_800_000
    assert migrated[settings_manager.BRIDGE_SETTINGS_SCHEMA_KEY] == 4
    persisted = json.loads(settings_path.read_text(encoding="utf-8"))
    assert persisted["provider_response_wait_timeout_ms"] == 1_800_000
    assert persisted[settings_manager.BRIDGE_SETTINGS_SCHEMA_KEY] == 4

    saved = settings_manager.save_bridge_settings(
        {"provider_response_wait_timeout_ms": 120_000}
    )
    assert saved["provider_response_wait_timeout_ms"] == 120_000
    assert settings_manager.get_bridge_settings()["provider_response_wait_timeout_ms"] == 120_000


def test_schema1_custom_provider_wait_is_preserved(tmp_path, monkeypatch):
    settings_path = tmp_path / "bridge_settings.json"
    original = {
        settings_manager.BRIDGE_SETTINGS_SCHEMA_KEY: 1,
        "chatgpt_client_tool_result_mode": "mcp_deferred_result",
        "backendos_connector_display_name": "backend os",
        "deepseek_deepthink": True,
        "provider_response_wait_timeout_ms": 600_000,
    }
    _write_settings(settings_path, original)
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_path))

    loaded = settings_manager.get_bridge_settings()

    assert loaded["provider_response_wait_timeout_ms"] == 600_000
    assert json.loads(settings_path.read_text(encoding="utf-8")) == original


def test_schema2_native_grammar_batch_default_migrates_off_once(tmp_path, monkeypatch):
    settings_path = tmp_path / "bridge_settings.json"
    _write_settings(
        settings_path,
        {
            settings_manager.BRIDGE_SETTINGS_SCHEMA_KEY: 2,
            "native_hub_agent_enabled": False,
            "block_client_delegation_when_hub_disabled": True,
            "native_sub_agent_enabled": False,
            "native_context_compaction_enabled": True,
            "context_compaction_turn_threshold": 50,
            "qa_daemon_enabled": False,
            "qa_worker_reuse_enabled": True,
            "use_native_grammar_protocol": True,
            "use_native_grammar_batch_mode": True,
            "tool_result_grammar_reminder_enabled": True,
            "use_output_compression": True,
            "aecon_compress_result": True,
            "aecon_compress_error": True,
            "vision_fallback_enabled": False,
        },
    )
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_path))

    migrated = settings_manager.get_bridge_settings()

    assert migrated["use_native_grammar_batch_mode"] is False
    assert migrated[settings_manager.BRIDGE_SETTINGS_SCHEMA_KEY] == 4
    persisted = json.loads(settings_path.read_text(encoding="utf-8"))
    assert persisted["use_native_grammar_batch_mode"] is False
    assert persisted[settings_manager.BRIDGE_SETTINGS_SCHEMA_KEY] == 4

    saved = settings_manager.save_bridge_settings(
        {"use_native_grammar_batch_mode": True}
    )
    assert saved["use_native_grammar_batch_mode"] is True
    assert settings_manager.get_bridge_settings()["use_native_grammar_batch_mode"] is True


def test_schema3_gemini_multi_block_default_migrates_on_once(tmp_path, monkeypatch):
    settings_path = tmp_path / "bridge_settings.json"
    _write_settings(
        settings_path,
        {
            settings_manager.BRIDGE_SETTINGS_SCHEMA_KEY: 3,
            "gemini_multi_block_tool_enabled": False,
        },
    )
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_path))

    migrated = settings_manager.get_bridge_settings()

    assert migrated["gemini_multi_block_tool_enabled"] is True
    assert migrated[settings_manager.BRIDGE_SETTINGS_SCHEMA_KEY] == 4
    persisted = json.loads(settings_path.read_text(encoding="utf-8"))
    assert persisted["gemini_multi_block_tool_enabled"] is True
    assert persisted[settings_manager.BRIDGE_SETTINGS_SCHEMA_KEY] == 4

    # A user can still opt out after the one-time default migration.
    saved = settings_manager.save_bridge_settings(
        {"gemini_multi_block_tool_enabled": False}
    )
    assert saved["gemini_multi_block_tool_enabled"] is False
    assert settings_manager.get_bridge_settings()["gemini_multi_block_tool_enabled"] is False


def test_schema4_gemini_multi_block_explicit_opt_out_is_preserved(tmp_path, monkeypatch):
    settings_path = tmp_path / "bridge_settings.json"
    original = {
        settings_manager.BRIDGE_SETTINGS_SCHEMA_KEY: 4,
        "gemini_multi_block_tool_enabled": False,
    }
    _write_settings(settings_path, original)
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_path))

    loaded = settings_manager.get_bridge_settings()

    assert loaded["gemini_multi_block_tool_enabled"] is False
    assert json.loads(settings_path.read_text(encoding="utf-8")) == original


def test_schema2_native_grammar_batch_off_is_preserved(tmp_path, monkeypatch):
    settings_path = tmp_path / "bridge_settings.json"
    original = {
        settings_manager.BRIDGE_SETTINGS_SCHEMA_KEY: 2,
        "use_native_grammar_protocol": True,
        "use_native_grammar_batch_mode": False,
    }
    _write_settings(settings_path, original)
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_path))

    loaded = settings_manager.get_bridge_settings()

    assert loaded["use_native_grammar_batch_mode"] is False
    assert json.loads(settings_path.read_text(encoding="utf-8")) == original


def test_schema2_customized_native_grammar_bundle_keeps_batch_on(tmp_path, monkeypatch):
    settings_path = tmp_path / "bridge_settings.json"
    original = {
        settings_manager.BRIDGE_SETTINGS_SCHEMA_KEY: 2,
        "native_hub_agent_enabled": False,
        "block_client_delegation_when_hub_disabled": True,
        "native_sub_agent_enabled": False,
        "native_context_compaction_enabled": True,
        "context_compaction_turn_threshold": 50,
        "qa_daemon_enabled": False,
        "qa_worker_reuse_enabled": True,
        "use_native_grammar_protocol": True,
        "use_native_grammar_batch_mode": True,
        "tool_result_grammar_reminder_enabled": False,
        "use_output_compression": True,
        "aecon_compress_result": True,
        "aecon_compress_error": True,
        "vision_fallback_enabled": False,
    }
    _write_settings(settings_path, original)
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_path))

    loaded = settings_manager.get_bridge_settings()

    assert loaded["use_native_grammar_batch_mode"] is True
    assert json.loads(settings_path.read_text(encoding="utf-8")) == original


def test_save_bridge_settings_invalidates_snapshot(tmp_path, monkeypatch):
    settings_path = tmp_path / "bridge_settings.json"
    _write_settings(settings_path, {"preferred_provider": "deepseek"})
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_path))

    assert settings_manager.get_bridge_settings()["preferred_provider"] == "deepseek"
    saved = settings_manager.save_bridge_settings({"preferred_provider": "gemini"})

    assert saved["preferred_provider"] == "gemini"
    assert settings_manager.get_bridge_settings()["preferred_provider"] == "gemini"


def test_frozen_settings_share_executable_relative_path_across_cwds(tmp_path, monkeypatch):
    install_dir = tmp_path / "dist_armored"
    state_dir = tmp_path / "mcp-state"
    other_dir = tmp_path / "other-cwd"
    install_dir.mkdir()
    state_dir.mkdir()
    other_dir.mkdir()
    executable = install_dir / "gpt_agent.exe"
    executable.write_bytes(b"")
    settings_path = install_dir / "bridge_settings.json"
    _write_settings(
        settings_path,
        {
            "electron_browser_host_enabled": True,
            "electron_provider_mode": "electron",
            "preferred_provider": "chatgpt",
            "chatgpt_client_tool_result_mode": "mcp_deferred_result",
        },
    )

    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", "bridge_settings.json")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setenv("BACKENDOS_ELECTRON_AUTO_START", "1")

    monkeypatch.chdir(state_dir)
    assert settings_manager.get_bridge_settings()["chatgpt_client_tool_result_mode"] == "mcp_deferred_result"
    assert (
        mcp_protocol._client_harness_result_delivery_mode(SimpleNamespace(provider="chatgpt"))
        == "mcp_deferred_result"
    )

    saved = settings_manager.save_bridge_settings(
        {"chatgpt_client_tool_result_mode": "browser_continuation"}
    )
    assert saved["chatgpt_client_tool_result_mode"] == "browser_continuation"
    assert not (state_dir / "bridge_settings.json").exists()
    assert json.loads(settings_path.read_text(encoding="utf-8"))[
        "chatgpt_client_tool_result_mode"
    ] == "browser_continuation"

    monkeypatch.chdir(other_dir)
    assert settings_manager.get_bridge_settings()["chatgpt_client_tool_result_mode"] == "browser_continuation"
    assert (
        mcp_protocol._client_harness_result_delivery_mode(SimpleNamespace(provider="chatgpt"))
        == "browser_continuation"
    )
    assert not (other_dir / "bridge_settings.json").exists()


def test_source_relative_settings_remain_cwd_relative(tmp_path, monkeypatch):
    first_dir = tmp_path / "source-a"
    second_dir = tmp_path / "source-b"
    first_dir.mkdir()
    second_dir.mkdir()
    _write_settings(first_dir / "bridge_settings.json", {"preferred_provider": "deepseek"})
    _write_settings(second_dir / "bridge_settings.json", {"preferred_provider": "gemini"})

    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", "bridge_settings.json")
    monkeypatch.delattr(sys, "frozen", raising=False)

    monkeypatch.chdir(first_dir)
    assert settings_manager.get_bridge_settings()["preferred_provider"] == "deepseek"

    monkeypatch.chdir(second_dir)
    assert settings_manager.get_bridge_settings()["preferred_provider"] == "gemini"
