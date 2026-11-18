import json

from utils.electron_bundle_contract import (
    ELECTRON_EXECUTABLE,
    ELECTRON_EXECUTABLE_PACKAGE,
    ELECTRON_SHELL_ASSET_FILES,
    FORBIDDEN_PATH_PARTS,
    REQUIRED_FILES,
    bundle_manifest,
    iter_runtime_files,
    validate_electron_source,
)
from utils.managed_sidecar_bundle import write_executable_bundle_manifest


def _fixture_bundle(tmp_path):
    root = tmp_path / "external_electron"
    for relative in REQUIRED_FILES:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(relative.as_posix().encode("utf-8"))
    # Development state must never be admitted even if it appears below an
    # allowlisted directory in a future source checkout.
    forbidden = root / "src" / ".git" / "objects" / "ignored"
    forbidden.parent.mkdir(parents=True)
    forbidden.write_bytes(b"must not ship")
    return root


def test_runtime_allowlist_excludes_development_state(tmp_path):
    root = _fixture_bundle(tmp_path)

    files = tuple(iter_runtime_files(root))
    assert files
    assert all(not (set(path.relative_to(root).parts) & FORBIDDEN_PATH_PARTS) for path in files)
    assert set(validate_electron_source(root)) == set(files)


def test_runtime_allowlist_includes_all_electron_shell_assets(tmp_path):
    root = _fixture_bundle(tmp_path)

    runtime_files = {
        path.relative_to(root).as_posix()
        for path in iter_runtime_files(root)
    }

    assert {path.as_posix() for path in ELECTRON_SHELL_ASSET_FILES} <= runtime_files


def test_armored_runtime_allowlist_excludes_optional_codex_vendor_tree(tmp_path):
    root = _fixture_bundle(tmp_path)
    vendor_file = (
        root
        / "third_party"
        / "codex-chatgpt-web"
        / "6.1.17"
        / "full"
        / "launcher"
        / "dist"
        / "index.html"
    )
    vendor_file.parent.mkdir(parents=True)
    vendor_file.write_bytes(b"must not ship")

    runtime_files = {
        path.relative_to(root).as_posix()
        for path in iter_runtime_files(root)
    }

    assert not any(path.startswith("third_party/codex-chatgpt-web/") for path in runtime_files)


def test_bundle_manifest_is_deterministic_and_changes_on_runtime_edit(tmp_path):
    root = _fixture_bundle(tmp_path)

    first = bundle_manifest(root)
    second = bundle_manifest(root)
    assert first == second
    assert first["file_count"] == len(tuple(iter_runtime_files(root)))

    changed = root / "src" / "main.js"
    changed.write_bytes(b"changed")
    third = bundle_manifest(root)
    assert third["tree_sha256"] != first["tree_sha256"]


def test_executable_bundle_manifest_rejects_tampering(tmp_path):
    root = tmp_path / "external_electron"
    root.mkdir()
    (root / ELECTRON_EXECUTABLE).write_bytes(b"electron")
    (root / "resources").mkdir()
    (root / "resources" / "app.asar").write_bytes(b"asar")
    write_executable_bundle_manifest(
        root,
        package=ELECTRON_EXECUTABLE_PACKAGE,
        executable=ELECTRON_EXECUTABLE,
    )
    expected = json.loads((root / "bundle_manifest.json").read_text(encoding="utf-8"))

    from utils.electron_bundle_contract import verify_materialized_bundle

    assert verify_materialized_bundle(root, expected) is True
    (root / ELECTRON_EXECUTABLE).write_bytes(b"patched")
    assert verify_materialized_bundle(root, expected) is False
