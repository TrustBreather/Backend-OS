import json

from utils.electron_bundle_contract import (
    FORBIDDEN_PATH_PARTS,
    REQUIRED_FILES,
    bundle_manifest,
    iter_runtime_files,
    validate_electron_source,
)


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
