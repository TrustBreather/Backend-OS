from pathlib import Path
import io
import json
import os
import runpy
import zipfile

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

import build_exe
import build_armored
from utils.electron_bundle_contract import REQUIRED_FILES as ELECTRON_REQUIRED_FILES
from utils.electron_bundle_contract import ELECTRON_EXECUTABLE, ELECTRON_EXECUTABLE_PACKAGE
from utils.mcp_scanner_bundle_contract import SCANNER_EXECUTABLE, SCANNER_EXECUTABLE_PACKAGE
from utils.managed_sidecar_bundle import write_executable_bundle_manifest


def test_sidecar_obfuscation_staging_uses_independent_files(tmp_path):
    source = tmp_path / "source.js"
    staged = tmp_path / "staging" / "source.js"
    source.write_text("const source = true;\n", encoding="utf-8")

    build_armored._copy_for_mutation(source, staged)

    assert os.stat(source).st_ino != os.stat(staged).st_ino
    staged.write_text("const staged = true;\n", encoding="utf-8")
    assert source.read_text(encoding="utf-8") == "const source = true;\n"


def test_armored_build_compiles_tool_call_module_boundaries():
    assert "bridge_core/tool_calls/codec.py" in build_armored.NUITKA_TARGETS
    assert "bridge_core/tool_calls/resolution.py" in build_armored.NUITKA_TARGETS
    assert "launcher.py" in build_armored.NUITKA_TARGETS
    assert "setup_files.py" in build_armored.NUITKA_TARGETS
    assert "release_manifest.py" in build_armored.NUITKA_TARGETS
    assert "backend_os_supervisor.py" in build_armored.NUITKA_TARGETS
    assert not hasattr(build_armored, "PYARMOR_TARGETS")
    assert "backend_os_supervisor.py" in build_armored.ROOT_ASSETS
    assert "start_external_electron.bat" in build_armored.ROOT_ASSETS


def test_build_workspace_excludes_runtime_and_development_state():
    assert {".gpt-agent", ".codegraph", "node_modules", ".pytest_cache"}.issubset(
        build_armored.EXCLUDED_WORKSPACE_ITEMS
    )


def test_build_spec_places_generated_sidecar_markers_as_files_not_directories():
    source = (Path(__file__).resolve().parents[2] / "build.spec").read_text(encoding="utf-8")

    assert "validate_electron_source(_ELECTRON_SOURCE)" in source
    assert "validate_scanner_source(_SCANNER_SOURCE, _NODE_RUNTIME)" in source
    assert "launcher_entry.py" in source
    assert "datas.extend(pyinstaller_datas(_ELECTRON_SOURCE" not in source
    assert "datas.extend(scanner_pyinstaller_datas(_SCANNER_SOURCE" not in source


def test_build_spec_embeds_packaged_bridge_settings_default_before_freeze():
    source = (Path(__file__).resolve().parents[2] / "build.spec").read_text(encoding="utf-8")

    assert "write_packaged_settings_default(" in source
    assert 'ROOT / "bridge_settings.json"' in source
    assert '"bridge_settings.default.json"' in source
    assert "datas.append((str(_PACKAGED_SETTINGS_DEFAULT), \".\"))" in source


def test_build_spec_bundles_only_the_backendos_managed_tunnel_client(tmp_path):
    root = Path(__file__).resolve().parents[2]
    source = (root / "build.spec").read_text(encoding="utf-8")
    tunnel_client = root / "runtime" / "tunnel-client" / "tunnel-client.exe"

    assert tunnel_client.is_file()
    assert '"runtime" / "tunnel-client" / "tunnel-client.exe"' in source
    assert '"runtime/tunnel-client"' in source
    assert "codex-chatgpt-web" not in source


def test_electron_sidecar_stages_shell_assets_inside_app_archive(tmp_path, monkeypatch):
    electron_source = tmp_path / "electron-source"
    (electron_source / "src").mkdir(parents=True)
    (electron_source / "asset" / "teal").mkdir(parents=True)
    (electron_source / "runtime_assets").mkdir()
    (electron_source / "node_modules" / "kimetra").mkdir(parents=True)
    (electron_source / "node_modules" / "electron" / "dist").mkdir(parents=True)
    (electron_source / "package.json").write_text("{}\n", encoding="utf-8")
    (electron_source / "src" / "main.js").write_text("main\n", encoding="utf-8")
    (electron_source / "asset" / "teal" / "trustbreather-logo.png.png").write_bytes(b"logo")
    (electron_source / "runtime_assets" / "snapshot.json").write_text("{}\n", encoding="utf-8")
    (electron_source / "node_modules" / "kimetra" / "index.js").write_text("module.exports = {};\n", encoding="utf-8")
    (electron_source / "node_modules" / "electron" / "dist" / "electron.exe").write_bytes(b"electron")

    def fake_run(command, *, cwd):
        assert command[-2] == str(tmp_path / ".sidecar-executable-build" / "electron-app")
        Path(command[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(command[-1]).write_bytes(b"asar")

    monkeypatch.setattr(build_armored, "_npx_command", lambda: ["npx"])
    monkeypatch.setattr(build_armored, "run", fake_run)

    build_armored._build_electron_executable_sidecar(
        tmp_path,
        electron_source,
        tmp_path / "output",
    )

    staged_asset = tmp_path / ".sidecar-executable-build" / "electron-app" / "asset" / "teal" / "trustbreather-logo.png.png"
    assert staged_asset.read_bytes() == b"logo"
    bundle_root = tmp_path / "output" / "external_electron"
    manifest = json.loads((bundle_root / "bundle_manifest.json").read_text(encoding="utf-8"))
    assert manifest["image_layout"] == "electron-asar-only-v1"
    assert manifest["vendor_runtime_bundled"] is False
    assert not (bundle_root / "resources" / "app.asar.unpacked").exists()


def test_build_asset_copy_includes_backendos_terminal_profile_and_gif(tmp_path):
    source_dir = Path(__file__).resolve().parents[2]

    build_exe.copy_assets_to_dist(source_dir, tmp_path)

    start_backend = tmp_path / "start_backend.bat"
    assert start_backend.is_file()
    start_backend_text = start_backend.read_text(encoding="utf-8")
    assert "Never open a second BackendOS console" in start_backend_text
    assert 'cd /d "%~dp0"' in start_backend_text
    assert "provision_backendos_terminal.ps1" not in start_backend_text
    assert 'start "" "%BACKENDOS_WT_BIN%"' not in start_backend_text
    assert start_backend_text.count("pause") >= 2
    assert 'if exist "%~dp0gpt_agent.exe" goto :PACKAGED_START' in start_backend_text
    assert '"%~dp0gpt_agent.exe"' in start_backend_text
    assert (tmp_path / "provision_backendos_terminal.ps1").is_file()
    assert (tmp_path / "backend_update_helper.ps1").is_file()
    assert (tmp_path / "update_backend.ps1").is_file()
    assert (tmp_path / "update_backend.bat").is_file()
    setup_backend = tmp_path / "setup_backendos.bat"
    assert setup_backend.is_file()
    setup_backend_text = setup_backend.read_text(encoding="utf-8")
    assert 'if /I "%BACKENDOS_SETUP_AUTO%"=="1" exit /b 0' in setup_backend_text
    assert "pause" in setup_backend_text
    start_all = tmp_path / "start_all.bat"
    assert start_all.is_file()
    start_all_text = start_all.read_text(encoding="utf-8")
    assert 'cd /d "%~dp0"' in start_all_text
    assert "provision_backendos_terminal.ps1" not in start_all_text
    assert 'start "" "%BACKENDOS_WT_BIN%"' not in start_all_text
    assert (
        tmp_path
        / "assets"
        / "backendos_terminal_animation"
        / "07_backendos_terminal_states.gif"
    ).is_file()
    assert not (tmp_path / "assets" / "backendos_terminal_animation" / "FLOW.md").exists()
    assert not (tmp_path / "assets" / "backendos_terminal_animation" / "TODO.md").exists()


def test_build_asset_copy_includes_third_party_examples(tmp_path):
    source_dir = Path(__file__).resolve().parents[2]

    build_exe.copy_assets_to_dist(source_dir, tmp_path)

    example_dir = tmp_path / "examples" / "third_party"
    manifest_path = example_dir / "backend_os_plugin.example.json"
    gateway_example_path = example_dir / "gateway_client.example.json"
    readme_path = example_dir / "README.md"
    assert manifest_path.is_file()
    assert gateway_example_path.is_file()
    assert readme_path.is_file()
    assert '"enabled": false' in manifest_path.read_text(encoding="utf-8")
    assert "extension bus/manifest.json" in readme_path.read_text(encoding="utf-8")


def test_armored_finalize_keeps_sidecars_outside_pyinstaller_payload(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    workspace_dir = tmp_path / "workspace"
    source_dir.mkdir()
    (workspace_dir / "dist").mkdir(parents=True)
    (workspace_dir / "dist" / "gpt_agent.exe").write_bytes(b"test-artifact")

    examples_source = Path(__file__).resolve().parents[2] / "examples" / "third_party"
    target_examples = source_dir / "examples" / "third_party"
    target_examples.parent.mkdir(parents=True)
    import shutil

    shutil.copytree(examples_source, target_examples)

    electron_source = tmp_path / "electron-source"
    for relative in ELECTRON_REQUIRED_FILES:
        path = electron_source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"electron fixture")
    scanner_source = tmp_path / "scanner-source"
    scanner_source.mkdir(parents=True)
    (scanner_source / "package.json").write_text(json.dumps({"dependencies": {}}), encoding="utf-8")
    (scanner_source / "package-lock.json").write_text(json.dumps({"packages": {"": {}}}), encoding="utf-8")
    (scanner_source / "dist" / "cli").mkdir(parents=True)
    (scanner_source / "dist" / "cli" / "index.js").write_text("scanner", encoding="utf-8")
    node_runtime = tmp_path / "node.exe"
    node_runtime.write_bytes(b"node fixture")
    monkeypatch.setattr(build_armored, "electron_source_root", lambda: electron_source)
    monkeypatch.setattr(build_armored, "scanner_source_root", lambda: scanner_source)
    monkeypatch.setattr(build_armored, "node_runtime_path", lambda: node_runtime)
    monkeypatch.setattr(build_armored, "_obfuscate_javascript_tree", lambda *_args: None)

    def fake_build_executable_sidecars(workspace, _electron, _scanner, _node):
        output = workspace / ".sidecar-executable-build" / "output"
        electron_bundle = output / "external_electron"
        scanner_bundle = output / "MCP-Scanner"
        (electron_bundle / "resources").mkdir(parents=True)
        (scanner_bundle / "resources").mkdir(parents=True)
        (electron_bundle / ELECTRON_EXECUTABLE).write_bytes(b"electron exe")
        (electron_bundle / "resources" / "app.asar").write_bytes(b"asar")
        (scanner_bundle / SCANNER_EXECUTABLE).write_bytes(b"scanner exe")
        (scanner_bundle / "resources" / "native.node").write_bytes(b"native")
        write_executable_bundle_manifest(
            electron_bundle,
            package=ELECTRON_EXECUTABLE_PACKAGE,
            executable=ELECTRON_EXECUTABLE,
        )
        write_executable_bundle_manifest(
            scanner_bundle,
            package=SCANNER_EXECUTABLE_PACKAGE,
            executable=SCANNER_EXECUTABLE,
        )
        return electron_bundle, scanner_bundle

    monkeypatch.setattr(build_armored, "_build_executable_sidecars", fake_build_executable_sidecars)

    assert build_armored.finalize(source_dir, workspace_dir) is True

    artifact_dir = source_dir / "dist_armored"
    assert (artifact_dir / "examples" / "third_party" / "backend_os_plugin.example.json").is_file()
    assert (artifact_dir / "examples" / "third_party" / "gateway_client.example.json").is_file()
    assert (artifact_dir / "extension bus" / "manifest.json").is_file()
    assert not (artifact_dir / "external_electron").exists()
    assert not (artifact_dir / "MCP-Scanner").exists()
    manifest = json.loads((artifact_dir / "build_manifest.json").read_text(encoding="utf-8"))
    bundled_files = manifest["files_excluding_manifest"]
    assert "examples/third_party/backend_os_plugin.example.json" in bundled_files
    assert "examples/third_party/gateway_client.example.json" in bundled_files
    assert "extension bus/manifest.json" in bundled_files
    assert (artifact_dir / "release_identity.json").is_file()
    assert manifest["release_identity"]["format"] == "backendos-release-identity-v1"

    assert build_armored._write_managed_sidecar_payload(workspace_dir) is True
    payload_module = (workspace_dir / "managed_sidecar_payload.py").read_text(encoding="utf-8")
    assert "PAYLOAD_SHA256" in payload_module
    assert "iter_payload_chunks" in payload_module
    generated = runpy.run_path(str(workspace_dir / "managed_sidecar_payload.py"))
    with zipfile.ZipFile(io.BytesIO(generated["payload_bytes"]())) as payload_zip:
        names = set(payload_zip.namelist())
    assert "external_electron/bundle_manifest.json" in names
    assert "MCP-Scanner/bundle_manifest.json" in names
    assert "external_electron/BackendOS-Electron.exe" in names
    assert "external_electron/resources/app.asar" in names
    assert "MCP-Scanner/MCP-Scanner.exe" in names
    assert not any(name.startswith("external_electron/src/") for name in names)
    assert not any(name.startswith("MCP-Scanner/dist/") for name in names)


def test_resolve_release_identity_calculates_candidate_n_plus_one(monkeypatch, tmp_path):
    deploy_repo = tmp_path / "deploy"
    (deploy_repo / ".git").mkdir(parents=True)
    remote_head = "a" * 40
    source_head = "b" * 40

    responses = {
        ("status", "--porcelain", "--untracked-files=all"): "",
        ("rev-parse", "--abbrev-ref", "HEAD"): "main",
        ("rev-parse", "--is-shallow-repository"): "false",
        ("config", "--get", "remote.origin.url"): "git@github.com:TrustBreather/Backend-OS.git",
        ("rev-parse", "HEAD"): remote_head,
        ("rev-list", "--count", "HEAD"): "71",
    }

    def fake_git_output(_repository_dir, *args):
        return responses[args]

    monkeypatch.setattr(build_armored, "_git_output", fake_git_output)
    monkeypatch.setattr(build_armored, "_remote_head", lambda _url: remote_head)
    monkeypatch.setattr(build_armored, "_source_commit", lambda _src: source_head)
    monkeypatch.setattr(build_armored, "_source_worktree_dirty", lambda _src: False)

    identity = build_armored.resolve_release_identity(
        tmp_path / "source",
        deploy_repo,
        "https://github.com/TrustBreather/Backend-OS.git",
    )

    assert identity["public_base_revision"] == 71
    assert identity["release_number"] == 72
    assert identity["public_base_commit"] == remote_head

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    build_armored.write_build_identity_module(workspace, identity)
    assert 'DISPLAY_VERSION = "Release 72"' in (workspace / "build_identity.py").read_text(
        encoding="utf-8"
    )


def test_production_build_injects_only_the_release_proof_public_key(tmp_path):
    private_key = ed25519.Ed25519PrivateKey.generate()
    public_key_path = tmp_path / "release-proof-public.pem"
    public_key_path.write_bytes(
        private_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )

    normalized = build_armored.load_release_proof_public_key(public_key_path)
    build_armored.write_release_trust_module(tmp_path, normalized)
    generated = (tmp_path / "release_trust.py").read_text(encoding="utf-8")
    module_values = runpy.run_path(str(tmp_path / "release_trust.py"))

    assert "REQUIRE_PROOF = False" in generated
    assert module_values["PROOF_PUBLIC_KEYS"] == (normalized,)
    assert module_values["REQUIRE_PROOF"] is False
    assert "PRIVATE KEY" not in generated

    # Verify explicit require_proof=True
    build_armored.write_release_trust_module(tmp_path, normalized, require_proof=True)
    generated_strict = (tmp_path / "release_trust.py").read_text(encoding="utf-8")
    assert "REQUIRE_PROOF = True" in generated_strict


def test_release_build_wrappers_require_external_proof_key_paths():
    root = Path(__file__).resolve().parents[2]
    armored_batch = (root / "scripts" / "build" / "build_armored.bat").read_text(encoding="utf-8")

    assert "license_public_key.pem" in armored_batch
    assert "--proof-public-key" in armored_batch
    release_batch = (root / "scripts" / "release" / "publish_signed_release.bat").read_text(encoding="utf-8")
    assert "publish_signed_release.py" in release_batch
    assert "BACKENDOS_PROOF_PRIVATE_KEY" in release_batch
    assert "license_public_key.pem" in release_batch
    assert release_batch.count('--track "%BACKENDOS_PROOF_TRACK%"') == 2


def test_signed_release_batch_reads_paths_from_environment_without_powershell_interpolation():
    root = Path(__file__).resolve().parents[2]
    release_batch = (root / "scripts" / "release" / "publish_signed_release.bat").read_text(encoding="utf-8")

    for name in ("SOURCE_EXE", "SOURCE_IDENTITY", "DEPLOY_EXE", "DEPLOY_IDENTITY", "BACKENDOS_PUBLIC_DEPLOY_REPO"):
        assert f"$env:{name}" in release_batch
        assert f"'%{name}%'" not in release_batch
