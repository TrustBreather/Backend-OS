import json

from build_default_settings import write_packaged_settings_default


def test_packaged_settings_snapshot_preserves_global_policy_and_strips_credentials(tmp_path):
    source = tmp_path / "bridge_settings.json"
    destination = tmp_path / "dist" / "bridge_settings.default.json"
    source.write_text(
        json.dumps(
            {
                "preferred_provider": "chatgpt",
                "electron_provider_mode": "electron",
                "vision_fallback_max_tokens": 512,
                "vision_fallback_api_key": "do-not-ship",
                "plugins": [{"execute_endpoint": "http://127.0.0.1:30303"}],
            }
        ),
        encoding="utf-8",
    )

    snapshot = write_packaged_settings_default(source, destination)
    written = json.loads(destination.read_text(encoding="utf-8"))

    assert snapshot["preferred_provider"] == "chatgpt"
    assert snapshot["electron_provider_mode"] == "electron"
    assert snapshot["vision_fallback_max_tokens"] == 512
    assert snapshot["chatgpt_client_tool_result_mode"] == "mcp_deferred_result"
    assert snapshot["backendos_connector_display_name"] == "backend os"
    assert snapshot["deepseek_deepthink"] is True
    assert snapshot["use_native_grammar_batch_mode"] is False
    assert snapshot["provider_response_wait_timeout_ms"] == 1_800_000
    assert snapshot["bridge_settings_schema_version"] == 3
    assert "vision_fallback_api_key" not in snapshot
    assert "vision_fallback_api_key" not in written
    assert written["plugins"][0]["execute_endpoint"] == "http://127.0.0.1:30303"
