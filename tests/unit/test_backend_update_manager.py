import hashlib
import json
from pathlib import Path

import pytest

import backend_update_manager as manager


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


def _write_manifest(repo: Path, parts: list[bytes]) -> dict:
    chunks = []
    for index, data in enumerate(parts, start=1):
        filename = f"gpt_agent.exe.part{index:03d}"
        (repo / filename).write_bytes(data)
        chunks.append({
            "file": filename,
            "bytes": len(data),
            "sha256": _sha256(data),
        })
    payload = {
        "original_file": "gpt_agent.exe",
        "original_bytes": sum(len(part) for part in parts),
        "original_sha256": _sha256(b"".join(parts)),
        "chunk_size_mib": 23,
        "chunk_count": len(chunks),
        "chunks": chunks,
    }
    (repo / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    return payload


def test_manifest_validation_and_candidate_assembly(tmp_path):
    repo = tmp_path / "artifact-repo"
    repo.mkdir()
    expected = _write_manifest(repo, [b"first-", b"second"])
    manifest = manager.load_release_manifest(repo)

    staging = tmp_path / "staging"
    staging.mkdir()
    candidate = manager._assemble_candidate(repo, manifest, staging)

    assert candidate.read_bytes() == b"first-second"
    assert candidate.stat().st_size == expected["original_bytes"]
    assert manager.sha256_file(candidate) == expected["original_sha256"]


def test_manifest_rejects_path_escape_and_byte_mismatch(tmp_path):
    repo = tmp_path / "artifact-repo"
    repo.mkdir()
    payload = _write_manifest(repo, [b"safe"])

    payload["chunks"][0]["file"] = "../gpt_agent.exe.part001"
    (repo / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(manager.UpdateError) as escaped:
        manager.load_release_manifest(repo)
    assert escaped.value.code == "UPDATE_MANIFEST_INVALID"

    payload = _write_manifest(repo, [b"safe"])
    payload["original_bytes"] += 1
    (repo / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(manager.UpdateError) as mismatch:
        manager.load_release_manifest(repo)
    assert mismatch.value.code == "UPDATE_MANIFEST_INVALID"


def test_repository_and_health_targets_are_fail_closed(tmp_path):
    with pytest.raises(manager.UpdateError) as remote_error:
        manager._validate_config(manager.UpdateConfig(repository_url="https://evil.example/repo.git"))
    assert remote_error.value.code == "UPDATE_REPOSITORY_INVALID"

    config = manager.UpdateConfig(
        repository_dir=tmp_path / "repo",
        runtime_dir=tmp_path,
        health_url="https://127.0.0.1/health",
    )
    with pytest.raises(manager.UpdateError) as health_error:
        manager._health_url(manager._validate_config(config))
    assert health_error.value.code == "UPDATE_HEALTH_URL_INVALID"


def test_manifest_rejects_chunk_hash_mismatch(tmp_path):
    repo = tmp_path / "artifact-repo"
    repo.mkdir()
    _write_manifest(repo, [b"safe"])
    payload = json.loads((repo / "manifest.json").read_text(encoding="utf-8"))
    payload["chunks"][0]["sha256"] = "0" * 64
    (repo / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    manifest = manager.load_release_manifest(repo)
    staging = tmp_path / "staging"
    staging.mkdir()
    with pytest.raises(manager.UpdateError) as mismatch:
        manager._assemble_candidate(repo, manifest, staging)
    assert mismatch.value.code == "UPDATE_CHUNK_INVALID"


def test_prepare_candidate_stages_verified_executable_without_touching_current(tmp_path, monkeypatch):
    repo = tmp_path / "artifact-repo"
    repo.mkdir()
    _write_manifest(repo, [b"new-executable"])
    current = tmp_path / "gpt_agent.exe"
    current.write_bytes(b"old-executable")

    monkeypatch.setattr(
        manager,
        "_ensure_artifact_repository",
        lambda config: (repo, "a" * 40),
    )
    config = manager._validate_config(manager.UpdateConfig(
        repository_dir=repo,
        runtime_dir=tmp_path,
        current_executable=current,
        health_url="http://127.0.0.1:3210/health",
    ))

    result, target = manager._prepare_candidate(config)

    assert result["status"] == "UPDATE_STAGED"
    assert target == current.resolve()
    assert current.read_bytes() == b"old-executable"
    state = json.loads(Path(result["state_path"]).read_text(encoding="utf-8"))
    assert Path(state["candidate_path"]).read_bytes() == b"new-executable"
    assert state["expected_sha256"] == _sha256(b"new-executable")
    assert Path(state["backup_path"]).parent == Path(result["state_path"]).parent
    assert Path(state["backup_path"]).name == "previous-gpt_agent.exe"
    assert state["parent_exit_grace_sec"] == 2
    assert state["parent_force_kill_timeout_sec"] == 10
    assert Path(state["candidate_stdout_path"]).parent == Path(result["state_path"]).parent
    assert Path(state["candidate_stderr_path"]).parent == Path(result["state_path"]).parent
    assert state["refresh_managed_assets"] is True
