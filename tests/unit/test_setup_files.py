import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import types
from unittest import mock
import zipfile


ROOT = Path(__file__).resolve().parents[2]

import setup_files
from utils.electron_bundle_contract import REQUIRED_FILES, bundle_manifest
from utils.mcp_scanner_bundle_contract import (
    REQUIRED_FILES as SCANNER_REQUIRED_FILES,
    bundle_manifest as scanner_bundle_manifest,
)
from utils.managed_sidecar_bundle import (
    verify_executable_bundle_manifest,
    write_executable_bundle_manifest,
)


def _env_keys(content: str) -> set[str]:
    return {
        line.split("=", 1)[0].strip()
        for line in content.splitlines()
        if line.strip() and not line.lstrip().startswith("#") and "=" in line
    }


def test_existing_env_preserves_token_and_adds_tunnel_defaults(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text("GPT_AGENT_TOKEN=existing-token\nPORT=3210\n", encoding="utf-8")

    assert setup_files.create_env_file(tmp_path, "newly-generated-token") is True

    content = env_path.read_text(encoding="utf-8")
    assert "GPT_AGENT_TOKEN=existing-token" in content
    assert "ENABLE_MCP_OAUTH=1" in content
    assert "CHATGPT_MCP_TUNNEL_PROVIDER=ngrok" in content
    assert "GEMINI_MCP_TUNNEL_PROVIDER=disabled" in content
    assert "MCP_OAUTH_NGROK_PUBLIC_BASE_URL=" in content
    assert "MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL=" in content
    for obsolete in setup_files.OBSOLETE_TUNNEL_ENV_KEYS:
        assert obsolete not in _env_keys(content)
    assert "BACKENDOS_ELECTRON_AUTO_START=1" in content
    assert "BACKENDOS_ELECTRON_HOST_PORT=3220" in content
    assert "BACKENDOS_ELECTRON_HOST_TOKEN=" in content
    assert "MCP_SCANNER_AUTO_START=1" in content
    assert "MCP_SCANNER_AUTH_TOKEN=" in content


def test_new_env_contains_token_and_provider_defaults(tmp_path):
    assert setup_files.create_env_file(tmp_path, "newly-generated-token") is True

    content = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "GPT_AGENT_TOKEN=newly-generated-token" in content
    assert "CHATGPT_MCP_TUNNEL_PROVIDER=ngrok" in content
    assert "GEMINI_MCP_TUNNEL_PROVIDER=disabled" in content
    assert "MCP_OAUTH_NGROK_PUBLIC_BASE_URL=" in content
    assert "MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL=" in content
    for obsolete in setup_files.OBSOLETE_TUNNEL_ENV_KEYS:
        assert obsolete not in _env_keys(content)
    assert "BACKENDOS_ELECTRON_AUTO_START=1" in content
    assert "BACKENDOS_ELECTRON_PROVIDERS=chatgpt,gemini,deepseek" in content
    assert "BACKENDOS_CODEX_CHATGPT_RUNTIME_MODE=browser-only" in content
    assert "MCP_SCANNER_AUTO_START=1" in content
    assert "MCP_SCANNER_BASE_URL=http://127.0.0.1:38450/api/v1" in content


def test_obsolete_tunnel_keys_are_removed_without_migration(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "GPT_AGENT_TOKEN=existing-token\n"
        "TUNNEL_PROVIDER=tailscale\n"
        "MCP_OAUTH_TUNNEL_PROVIDER=ngrok\n"
        "MCP_OAUTH_PUBLIC_BASE_URL=https://old.tail1234.ts.net\n"
        "MCP_PUBLIC_BASE_URL=https://old.example.test\n",
        encoding="utf-8",
    )

    assert setup_files.create_env_file(tmp_path, "new-token") is True

    content = env_path.read_text(encoding="utf-8")
    assert "CHATGPT_MCP_TUNNEL_PROVIDER=ngrok" in content
    assert "GEMINI_MCP_TUNNEL_PROVIDER=disabled" in content
    assert "MCP_OAUTH_NGROK_PUBLIC_BASE_URL=" in content
    assert "MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL=" in content
    for obsolete in setup_files.OBSOLETE_TUNNEL_ENV_KEYS:
        assert obsolete not in _env_keys(content)


def test_legacy_client_env_upgrade_adds_electron_and_scanner_defaults_and_is_idempotent(tmp_path):
    legacy_env = (
        "# GPT Agent Configuration\n"
        "GPT_AGENT_TOKEN=client-token-1234567890\n"
        "HOST=127.0.0.1\n"
        "PORT=3210\n"
        "RELOAD=false\n"
        "HEADLESS_CONCURRENCY=false\n"
        "ENABLE_MCP_OAUTH=1\n"
        "MCP_OAUTH_PUBLIC_BASE_URL=\n"
        "TUNNEL_PROVIDER=ngrok\n"
    )
    env_path = tmp_path / ".env"
    env_path.write_text(legacy_env, encoding="utf-8")

    # Initial upgrade call
    assert setup_files.create_env_file(tmp_path, "fallback-token") is True

    first_content = env_path.read_text(encoding="utf-8")
    # Preserves existing settings
    assert "GPT_AGENT_TOKEN=client-token-1234567890" in first_content
    assert "PORT=3210" in first_content
    assert "CHATGPT_MCP_TUNNEL_PROVIDER=ngrok" in first_content
    assert "GEMINI_MCP_TUNNEL_PROVIDER=disabled" in first_content
    assert "MCP_OAUTH_NGROK_PUBLIC_BASE_URL=" in first_content
    assert "MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL=" in first_content
    for obsolete in setup_files.OBSOLETE_TUNNEL_ENV_KEYS:
        assert obsolete not in _env_keys(first_content)

    # Appends missing Electron sidecar defaults
    assert "BACKENDOS_ELECTRON_AUTO_START=1" in first_content
    assert "BACKENDOS_ELECTRON_HOST=127.0.0.1" in first_content
    assert "BACKENDOS_ELECTRON_HOST_PORT=3220" in first_content
    assert "BACKENDOS_ELECTRON_PROVIDERS=chatgpt,gemini,deepseek" in first_content
    assert "BACKENDOS_ELECTRON_SHOW_UI=1" in first_content
    assert "BACKENDOS_ELECTRON_HOST_TOKEN=" in first_content

    # Appends missing MCP Scanner defaults
    assert "MCP_SCANNER_AUTO_START=1" in first_content
    assert "MCP_SCANNER_PORT=38450" in first_content
    assert "MCP_SCANNER_AUTH_TOKEN=" in first_content

    assert first_content.count("# Provider-owned MCP tunnel selections (no shared/both mode):") == 1

    # Idempotency check: a second run does not change content or regenerate tokens
    assert setup_files.create_env_file(tmp_path, "fallback-token") is True
    second_content = env_path.read_text(encoding="utf-8")
    assert second_content == first_content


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

    payload_buffer = io.BytesIO()
    with zipfile.ZipFile(payload_buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for path in sorted(bundle_root.rglob("*")):
            if path.is_file() and path.relative_to(bundle_root).parts[:1] in (("external_electron",), ("MCP-Scanner",)):
                archive.write(path, path.relative_to(bundle_root).as_posix())
    payload_bytes = payload_buffer.getvalue()
    monkeypatch.setitem(
        sys.modules,
        "managed_sidecar_payload",
        types.SimpleNamespace(
            PAYLOAD_SHA256=hashlib.sha256(payload_bytes).hexdigest(),
            iter_payload_chunks=lambda: iter((payload_bytes,)),
        ),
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


def test_frozen_release_does_not_use_embedded_source_tree_fallback(tmp_path, monkeypatch):
    bundle_root = tmp_path / "pyinstaller-meipass"
    sidecar = bundle_root / "MCP-Scanner"
    sidecar.mkdir(parents=True)
    (sidecar / "bundle_manifest.json").write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(setup_files.sys, "frozen", True, raising=False)
    monkeypatch.setattr(setup_files.sys, "_MEIPASS", str(bundle_root), raising=False)
    monkeypatch.delitem(sys.modules, "managed_sidecar_payload", raising=False)

    source, destination = setup_files._managed_sidecar_source(
        tmp_path / "client",
        "MCP-Scanner",
        "bundle_manifest.json",
    )

    assert source is None
    assert destination == (tmp_path / "client" / "MCP-Scanner")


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


def test_lazy_executable_sidecar_payload_materializes_and_verifies_atomically(tmp_path, monkeypatch):
    payload_root = tmp_path / "payload-source"
    electron = payload_root / "external_electron"
    scanner = payload_root / "MCP-Scanner"
    for root, executable, content in (
        (electron, "BackendOS-Electron.exe", b"electron"),
        (scanner, "MCP-Scanner.exe", b"scanner"),
    ):
        (root / "resources").mkdir(parents=True)
        (root / executable).write_bytes(content)
        (root / "resources" / "native.node").write_bytes(b"native")
        write_executable_bundle_manifest(
            root,
            package=(
                "backendos-external-electron-executable"
                if root is electron
                else "mcp-scanner-executable"
            ),
            executable=executable,
        )

    payload_buffer = io.BytesIO()
    with zipfile.ZipFile(payload_buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for path in sorted(payload_root.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(payload_root).as_posix())
    payload_bytes = payload_buffer.getvalue()
    fake_payload = types.SimpleNamespace(
        PAYLOAD_SHA256=hashlib.sha256(payload_bytes).hexdigest(),
        iter_payload_chunks=lambda: iter((payload_bytes,)),
    )
    monkeypatch.setitem(sys.modules, "managed_sidecar_payload", fake_payload)

    assert setup_files._extract_embedded_sidecars(tmp_path) is True
    for name in ("external_electron", "MCP-Scanner"):
        materialized = tmp_path / name
        manifest = json.loads((materialized / "bundle_manifest.json").read_text(encoding="utf-8"))
        assert verify_executable_bundle_manifest(materialized, manifest) is True
        assert not (materialized / "src").exists()
        assert not (materialized / "dist").exists()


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


def test_executable_sidecar_verification_ignores_mutable_scanner_registry_state(tmp_path):
    scanner = tmp_path / "MCP-Scanner"
    (scanner / "resources").mkdir(parents=True)
    (scanner / "MCP-Scanner.exe").write_bytes(b"scanner")
    (scanner / "resources" / "native.node").write_bytes(b"native")
    write_executable_bundle_manifest(
        scanner,
        package="mcp-scanner-executable",
        executable="MCP-Scanner.exe",
    )
    expected = json.loads((scanner / "bundle_manifest.json").read_text(encoding="utf-8"))

    # The SEA entrypoint runs with the sidecar as cwd and the real Scanner
    # creates this registry after startup. It is mutable state, not payload.
    (scanner / ".data").mkdir()
    (scanner / ".data" / "mcp-registry.sqlite").write_bytes(b"runtime registry")

    assert verify_executable_bundle_manifest(scanner, expected) is True
    inventory = setup_files._sidecar_inventory("MCP-Scanner", scanner)
    assert inventory["file_count"] == expected["file_count"]


def test_executable_sidecar_verification_ignores_runtime_debug_logs(tmp_path):
    electron = tmp_path / "external_electron"
    (electron / "resources").mkdir(parents=True)
    (electron / "BackendOS-Electron.exe").write_bytes(b"electron")
    (electron / "resources" / "native.node").write_bytes(b"native")
    write_executable_bundle_manifest(
        electron,
        package="backendos-external-electron-executable",
        executable="BackendOS-Electron.exe",
    )
    expected = json.loads((electron / "bundle_manifest.json").read_text(encoding="utf-8"))

    # Chromium / Electron creates debug.log in cwd at runtime
    (electron / "debug.log").write_text("ICU error log\n", encoding="utf-8")

    assert verify_executable_bundle_manifest(electron, expected) is True
    inventory = setup_files._sidecar_inventory("external_electron", electron)
    assert inventory["file_count"] == expected["file_count"]



def test_partial_executable_sidecar_cache_is_rejected(tmp_path):
    scanner = tmp_path / "MCP-Scanner"
    (scanner / "resources").mkdir(parents=True)
    executable = scanner / "MCP-Scanner.exe"
    executable.write_bytes(b"scanner")
    (scanner / "resources" / "native.node").write_bytes(b"native")
    write_executable_bundle_manifest(
        scanner,
        package="mcp-scanner-executable",
        executable="MCP-Scanner.exe",
    )
    expected = json.loads((scanner / "bundle_manifest.json").read_text(encoding="utf-8"))
    executable.unlink()

    assert verify_executable_bundle_manifest(scanner, expected) is False


def test_managed_sidecar_swap_preserves_scanner_runtime_state(tmp_path):
    source = tmp_path / "source" / "MCP-Scanner"
    destination = tmp_path / "client" / "MCP-Scanner"
    (source / "resources").mkdir(parents=True)
    (source / "MCP-Scanner.exe").write_bytes(b"new scanner")
    (source / "resources" / "native.node").write_bytes(b"native")
    write_executable_bundle_manifest(
        source,
        package="mcp-scanner-executable",
        executable="MCP-Scanner.exe",
    )
    (destination / ".data").mkdir(parents=True)
    (destination / ".data" / "mcp-registry.sqlite").write_bytes(b"user registry")
    (destination / "old.txt").write_text("stale", encoding="utf-8")

    assert setup_files._replace_managed_tree(source, destination) is True
    assert (destination / "MCP-Scanner.exe").read_bytes() == b"new scanner"
    assert (destination / ".data" / "mcp-registry.sqlite").read_bytes() == b"user registry"
    assert not (destination / "old.txt").exists()


def test_packaged_refresh_lock_serializes_processes(tmp_path):
    lock_script = """
import pathlib
import sys
import time
import setup_files

with setup_files._managed_sidecar_refresh_lock(pathlib.Path(sys.argv[1])):
    print("acquired", flush=True)
    time.sleep(float(sys.argv[2]))
"""
    first = subprocess.Popen(
        [sys.executable, "-c", lock_script, str(tmp_path), "0.8"],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert first.stdout is not None
    assert first.stdout.readline().strip() == "acquired"
    second = subprocess.Popen(
        [sys.executable, "-c", lock_script, str(tmp_path), "0"],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        time.sleep(0.2)
        assert second.poll() is None
        first_stdout, first_stderr = first.communicate(timeout=5)
        second_stdout, second_stderr = second.communicate(timeout=5)
        assert first.returncode == 0, first_stderr or first_stdout
        assert second.returncode == 0, second_stderr or second_stdout
        assert second_stdout.strip() == "acquired"
    finally:
        for process in (first, second):
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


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


def test_sidecars_need_extraction_detects_updated_payload(tmp_path, monkeypatch):
    electron = tmp_path / "external_electron"
    scanner = tmp_path / "MCP-Scanner"
    for root, exe in ((electron, "BackendOS-Electron.exe"), (scanner, "MCP-Scanner.exe")):
        (root / "resources").mkdir(parents=True)
        (root / exe).write_bytes(b"bin")
        write_executable_bundle_manifest(root, package=f"{exe}-pkg", executable=exe)

    hash_v1 = "1" * 64
    hash_v2 = "2" * 64

    # Case 1: Attestation has old hash -> need extraction
    setup_files._write_sidecar_attestation(tmp_path, {}, payload_sha256=hash_v1)
    monkeypatch.setattr(setup_files, "_embedded_executable_payload_hash", lambda: hash_v2)
    assert setup_files._sidecars_need_extraction(tmp_path) is True

    # Case 2: Attestation matches embedded hash -> fast reuse, no extraction needed
    setup_files._write_sidecar_attestation(tmp_path, {}, payload_sha256=hash_v2)
    assert setup_files._sidecars_need_extraction(tmp_path) is False

    # Case 3: Explicit refresh requested via env var -> forces extraction even if hashes match
    monkeypatch.setenv("BACKENDOS_REFRESH_MANAGED_ASSETS", "1")
    assert setup_files._sidecars_need_extraction(tmp_path) is True


def test_updated_executable_payload_replaces_old_sidecars_and_updates_attestation(tmp_path, monkeypatch):
    client_root = tmp_path / "client"
    client_root.mkdir()

    # Pre-install v1 sidecars
    old_electron = client_root / "external_electron"
    old_scanner = client_root / "MCP-Scanner"
    for root, exe, text in ((old_electron, "BackendOS-Electron.exe", b"v1-electron"), (old_scanner, "MCP-Scanner.exe", b"v1-scanner")):
        (root / "resources").mkdir(parents=True)
        (root / exe).write_bytes(text)
        (root / "resources" / "app.asar").write_bytes(b"v1-asar")
        write_executable_bundle_manifest(root, package=f"{exe}-pkg", executable=exe)
    setup_files._write_sidecar_attestation(client_root, {}, payload_sha256="1" * 64)

    # Build v2 payload
    payload_root = tmp_path / "payload-v2"
    new_electron = payload_root / "external_electron"
    new_scanner = payload_root / "MCP-Scanner"
    for root, exe, text in ((new_electron, "BackendOS-Electron.exe", b"v2-electron"), (new_scanner, "MCP-Scanner.exe", b"v2-scanner")):
        (root / "resources").mkdir(parents=True)
        (root / exe).write_bytes(text)
        (root / "resources" / "app.asar").write_bytes(b"v2-asar")
        write_executable_bundle_manifest(root, package=f"{exe}-pkg", executable=exe)

    payload_buffer = io.BytesIO()
    with zipfile.ZipFile(payload_buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for path in sorted(payload_root.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(payload_root).as_posix())
    payload_bytes = payload_buffer.getvalue()
    v2_payload_hash = hashlib.sha256(payload_bytes).hexdigest()
    fake_payload = types.SimpleNamespace(
        PAYLOAD_SHA256=v2_payload_hash,
        iter_payload_chunks=lambda: iter((payload_bytes,)),
    )
    monkeypatch.setitem(sys.modules, "managed_sidecar_payload", fake_payload)

    # Mock bundle root assets for extension bus, public docs, etc.
    bundle_root = tmp_path / "bundle-root"
    (bundle_root / "extension bus").mkdir(parents=True)
    (bundle_root / "public_docs").mkdir(parents=True)
    for doc in setup_files.PUBLIC_DOC_FILES:
        (bundle_root / "public_docs" / doc).write_bytes(b"doc")
    (bundle_root / "assets" / "backendos_terminal_animation").mkdir(parents=True)
    (bundle_root / "assets" / "backendos_terminal_animation" / "07_backendos_terminal_states.gif").write_bytes(b"gif")
    for asset in setup_files.MANAGED_RUNTIME_FILES:
        (bundle_root / asset).write_bytes(b"asset")
    monkeypatch.setattr(setup_files, "_bundle_root", lambda: bundle_root)

    # Run refresh: should detect v2 payload and update sidecars
    assert setup_files.refresh_managed_bundle_assets(client_root) is True

    # Assert sidecars were upgraded to v2
    assert (old_electron / "BackendOS-Electron.exe").read_bytes() == b"v2-electron"
    assert (old_scanner / "MCP-Scanner.exe").read_bytes() == b"v2-scanner"

    # Assert attestation now records v2 payload hash
    attestation = setup_files._read_sidecar_attestation(client_root)
    assert attestation["payload_sha256"] == v2_payload_hash

    # Run a second time without payload changes: should fast-reuse cache without extraction
    extract_calls = []
    original_extract = setup_files._extract_embedded_sidecars
    def tracked_extract(*args, **kwargs):
        extract_calls.append(True)
        return original_extract(*args, **kwargs)
    monkeypatch.setattr(setup_files, "_extract_embedded_sidecars", tracked_extract)

    assert setup_files.refresh_managed_bundle_assets(client_root) is True
    assert len(extract_calls) == 0, "Second startup must reuse cache, not re-extract"


def test_atomic_replace_with_retry(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "file.txt").write_text("hello", encoding="utf-8")
    dst = tmp_path / "dst"

    calls = []
    real_replace = os.replace

    def flaky_replace(s, d):
        calls.append(True)
        if len(calls) < 3:
            raise PermissionError("WinError 32: Access is denied")
        return real_replace(s, d)

    with mock.patch("os.replace", side_effect=flaky_replace):
        setup_files._atomic_replace_with_retry(src, dst, max_retries=5, delay=0.01)

    assert (dst / "file.txt").read_text(encoding="utf-8") == "hello"
    assert len(calls) == 3


def test_terminate_processes_in_directory(tmp_path):
    target_dir = tmp_path / "my_sidecar"
    target_dir.mkdir()

    class FakeProc:
        def __init__(self, pid, exe, cmdline):
            self.pid = pid
            self.info = {"pid": pid, "exe": exe, "cmdline": cmdline}
            self.terminated = False
            self.killed = False

        def terminate(self):
            self.terminated = True

        def kill(self):
            self.killed = True

    proc_inside = FakeProc(101, str(target_dir / "app.exe"), ["app.exe", "--serve"])
    proc_outside = FakeProc(202, "C:\\Windows\\system32\\notepad.exe", ["notepad.exe"])

    fake_psutil = mock.MagicMock()
    fake_psutil.process_iter.return_value = [proc_inside, proc_outside]
    fake_psutil.wait_procs.return_value = ([], [proc_inside])

    with mock.patch.dict("sys.modules", {"psutil": fake_psutil}):
        setup_files._terminate_processes_in_directory(target_dir)

    assert proc_inside.terminated is True
    assert proc_inside.killed is True
    assert proc_outside.terminated is False
    assert proc_outside.killed is False
