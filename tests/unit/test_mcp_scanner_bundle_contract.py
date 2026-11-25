import json

from utils.mcp_scanner_bundle_contract import (
    SCANNER_EXECUTABLE,
    SCANNER_EXECUTABLE_PACKAGE,
    REQUIRED_FILES,
    SCANNER_RUNTIME_NODE,
    bundle_manifest,
    iter_runtime_files,
    validate_scanner_source,
)
from utils.managed_sidecar_bundle import write_executable_bundle_manifest


def _fixture_scanner(tmp_path):
    root = tmp_path / "MCP-Scanner"
    root.mkdir(parents=True)
    (root / "package.json").write_text(json.dumps({"dependencies": {}}), encoding="utf-8")
    (root / "package-lock.json").write_text(json.dumps({"packages": {"": {}}}), encoding="utf-8")
    (root / "dist" / "cli").mkdir(parents=True)
    (root / "dist" / "cli" / "index.js").write_text("console.log('scanner');", encoding="utf-8")
    node = root / SCANNER_RUNTIME_NODE
    node.parent.mkdir(parents=True)
    node.write_bytes(b"node")
    return root, node


def test_scanner_contract_requires_built_cli_and_bundled_node(tmp_path):
    root, node = _fixture_scanner(tmp_path)

    files = tuple(iter_runtime_files(root, node))
    assert set(validate_scanner_source(root, node)) == set(files)
    assert root / "dist" / "cli" / "index.js" in files
    assert node in files


def test_scanner_manifest_detects_sidecar_tampering(tmp_path):
    root, node = _fixture_scanner(tmp_path)
    expected = bundle_manifest(root, node)

    (root / "dist" / "cli" / "index.js").write_text("tampered", encoding="utf-8")
    assert bundle_manifest(root, node)["tree_sha256"] != expected["tree_sha256"]


def test_executable_scanner_manifest_rejects_tampering(tmp_path):
    root = tmp_path / "MCP-Scanner"
    root.mkdir()
    (root / SCANNER_EXECUTABLE).write_bytes(b"scanner")
    (root / "resources").mkdir()
    (root / "resources" / "native.node").write_bytes(b"native")
    write_executable_bundle_manifest(
        root,
        package=SCANNER_EXECUTABLE_PACKAGE,
        executable=SCANNER_EXECUTABLE,
    )
    expected = json.loads((root / "bundle_manifest.json").read_text(encoding="utf-8"))

    from utils.mcp_scanner_bundle_contract import verify_materialized_bundle

    assert verify_materialized_bundle(root, expected) is True
    (root / "resources" / "native.node").write_bytes(b"patched")
    assert verify_materialized_bundle(root, expected) is False


def test_node_runtime_fallback_discovery(monkeypatch, tmp_path):
    from utils.mcp_scanner_bundle_contract import node_runtime_path

    fake_node = tmp_path / "rea-node" / "node-v24.22.1" / "node.exe"
    fake_node.parent.mkdir(parents=True)
    fake_node.write_bytes(b"mock_node")

    monkeypatch.delenv("BACKENDOS_NODE_RUNTIME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr("shutil.which", lambda _: None)
    monkeypatch.setattr("os.name", "nt")

    resolved = node_runtime_path()
    assert resolved == fake_node.resolve()
