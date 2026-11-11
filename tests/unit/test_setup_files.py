import json
import hashlib
import sys
import types
import zipfile

import setup_files
from utils.electron_bundle_contract import REQUIRED_FILES, bundle_manifest
from utils.mcp_scanner_bundle_contract import (
    REQUIRED_FILES as SCANNER_REQUIRED_FILES,
    bundle_manifest as scanner_bundle_manifest,
)
from utils.managed_sidecar_bundle import write_executable_bundle_manifest


def test_existing_env_preserves_token_and_adds_tunnel_defaults(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text("GPT_AGENT_TOKEN=existing-token\nPORT=3210\n", encoding="utf-8")

    assert setup_files.create_env_file(tmp_path, "newly-generated-token") is True

    content = env_path.read_text(encoding="utf-8")
    assert "GPT_AGENT_TOKEN=existing-token" in content
    assert "TUNNEL_PROVIDER=ngrok" in content
    assert "MCP_OAUTH_TUNNEL_PROVIDER=" not in content
    assert "ENABLE_MCP_OAUTH=1" in content
    assert "MCP_OAUTH_PUBLIC_BASE_URL=" in content
    assert "BACKENDOS_ELECTRON_AUTO_START=1" in content
    assert "BACKENDOS_ELECTRON_HOST_PORT=3220" in content
    assert "BACKENDOS_ELECTRON_HOST_TOKEN=" in content
    assert "MCP_SCANNER_AUTO_START=1" in content
    assert "MCP_SCANNER_AUTH_TOKEN=" in content


def test_new_env_contains_token_and_provider_defaults(tmp_path):
    assert setup_files.create_env_file(tmp_path, "newly-generated-token") is True

    content = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "GPT_AGENT_TOKEN=newly-generated-token" in content
    assert "TUNNEL_PROVIDER=ngrok" in content
    assert "MCP_OAUTH_TUNNEL_PROVIDER=" not in content
    assert "BACKENDOS_ELECTRON_AUTO_START=1" in content
    assert "BACKENDOS_ELECTRON_PROVIDERS=chatgpt,gemini,deepseek" in content
    assert "BACKENDOS_CODEX_CHATGPT_RUNTIME_MODE=browser-only" in content
    assert "MCP_SCANNER_AUTO_START=1" in content
    assert "MCP_SCANNER_BASE_URL=http://127.0.0.1:38450/api/v1" in content


def test_legacy_oauth_provider_is_migrated_to_single_selector(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "GPT_AGENT_TOKEN=existing-token\nMCP_OAUTH_TUNNEL_PROVIDER=tailscale\n",
        encoding="utf-8",
    )

    assert setup_files.create_env_file(tmp_path, "new-token") is True

    content = env_path.read_text(encoding="utf-8")
    assert "TUNNEL_PROVIDER=tailscale" in content
    assert "MCP_OAUTH_TUNNEL_PROVIDER=" not in content


def test_batch_setup_copies_backendos_terminal_provisioning_assets(tmp_path):
    assert setup_files.create_batch_files(tmp_path) is True

    assert (tmp_path / "start_backend.bat").exists()
    assert (tmp_path / "provision_backendos_terminal.ps1").exists()
    assert (tmp_path / "setup_backendos.bat").exists()
    assert (
        tmp_path
        / "assets"
        / "backendos_terminal_animation"
        / "07_backendos_terminal_states.gif"
    ).exists()
    assert not (tmp_path / "assets" / "backendos_terminal_animation" / "FLOW.md").exists()
    assert not (tmp_path / "assets" / "backendos_terminal_animation" / "TODO.md").exists()


def test_fresh_setup_extracts_third_party_examples(tmp_path):
    assert setup_files.extract_third_party_examples(tmp_path) is True

    example_dir = tmp_path / "examples" / "third_party"
    assert (example_dir / "README.md").is_file()
    assert (example_dir / "backend_os_plugin.example.json").is_file()
    assert (example_dir / "gateway_client.example.json").is_file()


def test_fresh_setup_does_not_overwrite_existing_third_party_examples(tmp_path):
    example_dir = tmp_path / "examples" / "third_party"
    example_dir.mkdir(parents=True)
    marker = example_dir / "README.md"
    marker.write_text("user-owned copy\n", encoding="utf-8")

    assert setup_files.extract_third_party_examples(tmp_path) is True
    assert marker.read_text(encoding="utf-8") == "user-owned copy\n"
    assert (example_dir / "backend_os_plugin.example.json").is_file()
    assert (example_dir / "gateway_client.example.json").is_file()


def test_update_refresh_replaces_extension_bundle_but_keeps_user_config(tmp_path, monkeypatch):
    bundle_root = tmp_path / "bundle"
    extension_source = bundle_root / "extension bus"
    extension_source.mkdir(parents=True)
    (extension_source / "manifest.json").write_text('{"version":"new"}', encoding="utf-8")
    (extension_source / "new-runtime.js").write_text("new", encoding="utf-8")
    (bundle_root / "start_backend.bat").write_text("new launcher", encoding="utf-8")
    public_docs = bundle_root / "public_docs"
    public_docs.mkdir(parents=True)
    for filename in setup_files.PUBLIC_DOC_FILES:
        (public_docs / filename).write_text(f"{filename}\n", encoding="utf-8")

    electron_source = bundle_root / "external_electron"
    for relative in REQUIRED_FILES:
        required = electron_source / relative
        required.parent.mkdir(parents=True, exist_ok=True)
        required.write_bytes(b"runtime fixture")
    (electron_source / "src" / "main.js").write_text("new electron host", encoding="utf-8")
    (electron_source / "bundle_manifest.json").write_text(
        json.dumps(bundle_manifest(electron_source), sort_keys=True) + "\n",
        encoding="utf-8",
    )

    scanner_source = bundle_root / "MCP-Scanner"
    for relative in SCANNER_REQUIRED_FILES:
        required = scanner_source / relative
        required.parent.mkdir(parents=True, exist_ok=True)
        required.write_text("{}\n" if relative.name.endswith(".json") else "runtime fixture", encoding="utf-8")
    node_runtime = scanner_source / "runtime" / "node.exe"
    node_runtime.parent.mkdir(parents=True, exist_ok=True)
    node_runtime.write_bytes(b"node fixture")
    (scanner_source / "bundle_manifest.json").write_text(
        json.dumps(scanner_bundle_manifest(scanner_source, node_runtime), sort_keys=True) + "\n",
        encoding="utf-8",
    )

    client_root = tmp_path / "client"
    extension_dest = client_root / "extension bus"
    extension_dest.mkdir(parents=True)
    (extension_dest / "manifest.json").write_text('{"version":"old"}', encoding="utf-8")
    (extension_dest / "stale-runtime.js").write_text("old", encoding="utf-8")
    (client_root / ".env").write_text("GPT_AGENT_TOKEN=user-token\n", encoding="utf-8")
    (client_root / "license.json").write_text('{"user":"license"}', encoding="utf-8")
    (client_root / "bridge_settings.json").write_text('{"user":"settings"}', encoding="utf-8")

    monkeypatch.setattr(setup_files.sys, "frozen", True, raising=False)
    monkeypatch.setattr(setup_files.sys, "_MEIPASS", str(bundle_root), raising=False)

    assert setup_files.refresh_managed_bundle_assets(client_root) is True
    assert (extension_dest / "new-runtime.js").read_text(encoding="utf-8") == "new"
    assert not (extension_dest / "stale-runtime.js").exists()
    assert (client_root / "start_backend.bat").read_text(encoding="utf-8") == "new launcher"
    assert (client_root / ".env").read_text(encoding="utf-8") == "GPT_AGENT_TOKEN=user-token\n"
    assert (client_root / "license.json").read_text(encoding="utf-8") == '{"user":"license"}'
    assert (client_root / "bridge_settings.json").read_text(encoding="utf-8") == '{"user":"settings"}'
    extracted_electron = client_root / "external_electron"
    assert (extracted_electron / "src" / "main.js").read_text(encoding="utf-8") == "new electron host"

    extracted_scanner = client_root / "MCP-Scanner"
    assert (extracted_scanner / "dist" / "cli" / "index.js").is_file()
    assert (extracted_scanner / "runtime" / "node.exe").read_bytes() == b"node fixture"
    assert (client_root / ".gpt-agent" / "managed-sidecar-attestation.json").is_file()
    # A second unchanged refresh is served from the metadata cache.
    assert setup_files.refresh_managed_bundle_assets(client_root) is True

    # A changed extracted file must be detected and repaired before a future
    # Electron launch; the marker is not treated as sufficient evidence.
    (extracted_electron / "src" / "main.js").write_text("tampered", encoding="utf-8")
    assert setup_files.refresh_managed_bundle_assets(client_root) is True
    assert (extracted_electron / "src" / "main.js").read_text(encoding="utf-8") == "new electron host"
    (extracted_scanner / "dist" / "cli" / "index.js").write_text("tampered", encoding="utf-8")
    assert setup_files.refresh_managed_bundle_assets(client_root) is True
    assert (extracted_scanner / "dist" / "cli" / "index.js").read_text(encoding="utf-8") == "runtime fixture"


def test_lazy_sidecar_payload_extracts_once_for_a_fresh_packaged_user(tmp_path, monkeypatch):
    payload_buffer = __import__("io").BytesIO()
    with zipfile.ZipFile(payload_buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("external_electron/bundle_manifest.json", "{}\n")
        archive.writestr("external_electron/src/main.js", "electron")
        archive.writestr("MCP-Scanner/bundle_manifest.json", "{}\n")
        archive.writestr("MCP-Scanner/runtime/node.exe", "node")
    payload_bytes = payload_buffer.getvalue()
    fake_payload = types.SimpleNamespace(
        PAYLOAD_SHA256=hashlib.sha256(payload_bytes).hexdigest(),
        iter_payload_chunks=lambda: iter((payload_bytes,)),
    )
    monkeypatch.setitem(sys.modules, "managed_sidecar_payload", fake_payload)

    assert setup_files._extract_embedded_sidecars(tmp_path) is True
    assert (tmp_path / "external_electron" / "src" / "main.js").read_text(encoding="utf-8") == "electron"
    assert (tmp_path / "MCP-Scanner" / "runtime" / "node.exe").read_text(encoding="utf-8") == "node"


def test_new_executable_sidecar_layout_is_detected_and_has_no_source_tree(tmp_path):
    electron = tmp_path / "external_electron"
    scanner = tmp_path / "MCP-Scanner"
    (electron / "resources").mkdir(parents=True)
    (scanner / "resources").mkdir(parents=True)
    (electron / "BackendOS-Electron.exe").write_bytes(b"electron")
    (electron / "resources" / "app.asar").write_bytes(b"asar")
    (scanner / "MCP-Scanner.exe").write_bytes(b"scanner")
    (scanner / "resources" / "native.node").write_bytes(b"native")
    write_executable_bundle_manifest(
        electron,
        package="backendos-external-electron-executable",
        executable="BackendOS-Electron.exe",
    )
    write_executable_bundle_manifest(
        scanner,
        package="mcp-scanner-executable",
        executable="MCP-Scanner.exe",
    )

    assert setup_files._sidecars_are_executable(tmp_path) is True
    assert not (electron / "src").exists()
    assert not (scanner / "dist").exists()


def test_existing_client_configs_are_synchronized_with_persisted_token(tmp_path, monkeypatch):
    templates = {
        "client_config.template.json": json.dumps(
            {
                "models": {
                    "providers": {
                        "backend-os": {"apiKey": "old-token", "baseUrl": "http://127.0.0.1:3210/v1"}
                    }
                }
            }
        ),
        "mcp_client_config.template.json": json.dumps(
            {
                "mcpServers": {
                    "backend_os": {
                        "url": "http://127.0.0.1:3210/mcp/sse",
                        "env": {"Authorization": "Bearer old-token"},
                    }
                }
            }
        ),
    }
    monkeypatch.setattr(setup_files, "read_template_file", lambda name: templates.get(name))

    stale_client = tmp_path / "client_config.json"
    stale_client.write_text(templates["client_config.template.json"], encoding="utf-8")
    stale_mcp = tmp_path / "mcp_client_config.json"
    stale_mcp.write_text(templates["mcp_client_config.template.json"], encoding="utf-8")

    assert setup_files.create_instructions_file(tmp_path, "persisted-token") is True

    client = json.loads(stale_client.read_text(encoding="utf-8"))
    mcp = json.loads(stale_mcp.read_text(encoding="utf-8"))
    assert client["models"]["providers"]["backend-os"]["apiKey"] == "persisted-token"
    assert mcp["mcpServers"]["backend_os"]["env"]["Authorization"] == "Bearer persisted-token"
