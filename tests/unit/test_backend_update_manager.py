import hashlib
import json
from pathlib import Path
import subprocess

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

import backend_update_manager as manager
from release_manifest import MANIFEST_FORMAT_V2, sign_manifest_payload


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


def _proof_key_pair() -> tuple[str, str]:
    private_key = ed25519.Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("utf-8")
    public_pem = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return private_pem, public_pem


def _write_signed_v2_manifest(
    repo: Path, parts: list[bytes], private_pem: str, *, base: str = "b" * 40,
    sequence: int = 7, floor: int = 7,
) -> dict:
    legacy = _write_manifest(repo, parts)
    payload = {
        "format": MANIFEST_FORMAT_V2,
        "origin": "a" * 40,
        "base": base,
        "sequence": sequence,
        "track": "stable",
        "floor": floor,
        "image": {
            "name": legacy["original_file"],
            "bytes": legacy["original_bytes"],
            "digest": legacy["original_sha256"],
        },
        "segments": [
            {"name": item["file"], "bytes": item["bytes"], "digest": item["sha256"]}
            for item in legacy["chunks"]
        ],
        "original_file": legacy["original_file"],
        "original_bytes": legacy["original_bytes"],
        "original_sha256": legacy["original_sha256"],
        "chunk_size_mib": legacy["chunk_size_mib"],
        "chunk_count": legacy["chunk_count"],
        "chunks": legacy["chunks"],
    }
    signed = sign_manifest_payload(payload, private_pem)
    (repo / "manifest.json").write_text(json.dumps(signed), encoding="utf-8")
    return signed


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


def test_signed_v2_manifest_verifies_without_published_key_selector(tmp_path):
    repo = tmp_path / "artifact-repo"
    repo.mkdir()
    private_pem, public_pem = _proof_key_pair()
    _write_signed_v2_manifest(repo, [b"signed-release"], private_pem)

    manifest = manager.load_release_manifest(repo, public_keys=(public_pem,), require_proof=True)

    assert manifest.format == MANIFEST_FORMAT_V2
    assert manifest.origin == "a" * 40
    assert manifest.base == "b" * 40
    assert manifest.sequence == 7
    assert manifest.track == "stable"
    assert manifest.floor == 7
    assert manifest.original_sha256 == _sha256(b"signed-release")
    legacy_view = manager._parse_v1_manifest(json.loads((repo / "manifest.json").read_text(encoding="utf-8")))
    assert legacy_view.original_sha256 == manifest.original_sha256


def test_signed_v2_manifest_rejects_payload_tamper_and_wrong_key(tmp_path):
    repo = tmp_path / "artifact-repo"
    repo.mkdir()
    private_pem, public_pem = _proof_key_pair()
    payload = _write_signed_v2_manifest(repo, [b"signed-release"], private_pem)

    payload["floor"] = 6
    (repo / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(manager.UpdateError) as tampered:
        manager.load_release_manifest(repo, public_keys=(public_pem,), require_proof=True)
    assert tampered.value.code == "UPDATE_MANIFEST_PROOF_INVALID"

    payload = _write_signed_v2_manifest(repo, [b"signed-release"], private_pem)
    _, wrong_public_pem = _proof_key_pair()
    with pytest.raises(manager.UpdateError) as wrong_key:
        manager.load_release_manifest(repo, public_keys=(wrong_public_pem,), require_proof=True)
    assert wrong_key.value.code == "UPDATE_MANIFEST_PROOF_INVALID"


def test_signed_v2_manifest_rejects_a_validly_signed_legacy_mirror_mismatch(tmp_path):
    repo = tmp_path / "artifact-repo"
    repo.mkdir()
    private_pem, public_pem = _proof_key_pair()
    payload = _write_signed_v2_manifest(repo, [b"signed-release"], private_pem)
    unsigned = {key: value for key, value in payload.items() if key != "proof"}
    unsigned["original_sha256"] = "0" * 64
    mismatched = sign_manifest_payload(unsigned, private_pem)
    (repo / "manifest.json").write_text(json.dumps(mismatched), encoding="utf-8")

    with pytest.raises(manager.UpdateError) as rejected:
        manager.load_release_manifest(repo, public_keys=(public_pem,), require_proof=True)

    assert rejected.value.code == "UPDATE_MANIFEST_INVALID"


def test_production_policy_rejects_legacy_manifest(tmp_path):
    repo = tmp_path / "artifact-repo"
    repo.mkdir()
    _write_manifest(repo, [b"legacy"])

    with pytest.raises(manager.UpdateError) as rejected:
        manager.load_release_manifest(repo, public_keys=(), require_proof=True)
    assert rejected.value.code == "UPDATE_MANIFEST_PROOF_REQUIRED"


def test_prepare_candidate_accepts_signed_v2_under_production_policy(tmp_path, monkeypatch):
    repo = tmp_path / "artifact-repo"
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True, stderr=subprocess.PIPE).strip()

    git("init")
    git("config", "user.email", "release-test@example.invalid")
    git("config", "user.name", "Release Test")
    (repo / "README.md").write_text("base", encoding="utf-8")
    git("add", "README.md")
    git("commit", "-m", "base")
    base = git("rev-parse", "HEAD")
    private_pem, public_pem = _proof_key_pair()
    _write_signed_v2_manifest(repo, [b"signed-candidate"], private_pem, base=base, sequence=2, floor=1)
    git("add", "manifest.json", "gpt_agent.exe.part001")
    git("commit", "-m", "signed-release")
    head = git("rev-parse", "HEAD")
    current = tmp_path / "gpt_agent.exe"
    current.write_bytes(b"old-candidate")

    monkeypatch.setattr(manager, "_ensure_artifact_repository", lambda config: (repo, head))
    monkeypatch.setattr(manager, "_manifest_proof_policy", lambda: (True, (public_pem,)))
    monkeypatch.setattr(manager, "RELEASE_NUMBER", 1)
    config = manager._validate_config(manager.UpdateConfig(
        repository_dir=repo,
        runtime_dir=tmp_path,
        current_executable=current,
        health_url="http://127.0.0.1:3210/health",
    ))

    result, _ = manager._prepare_candidate(config)

    assert result["status"] == "UPDATE_STAGED"
    assert Path(result["state_path"]).is_file()
    assert Path(json.loads(Path(result["state_path"]).read_text(encoding="utf-8"))["candidate_path"]).read_bytes() == b"signed-candidate"

    # A signed sequence matching the installed release cannot replace a
    # different executable, even when the remote bytes are otherwise valid.
    monkeypatch.setattr(manager, "RELEASE_NUMBER", 2)
    with pytest.raises(manager.UpdateError) as check_conflict:
        manager.check_update(config)
    assert check_conflict.value.code == "UPDATE_RELEASE_IDENTITY_CONFLICT"
    with pytest.raises(manager.UpdateError) as apply_conflict:
        manager._prepare_candidate(config)
    assert apply_conflict.value.code == "UPDATE_RELEASE_IDENTITY_CONFLICT"

    current.write_bytes(b"signed-candidate")
    assert manager.check_update(config)["status"] == "UP_TO_DATE"
    up_to_date, target = manager._prepare_candidate(config)
    assert up_to_date["status"] == "UP_TO_DATE"
    assert target == current.resolve()
    current.write_bytes(b"old-candidate")
    monkeypatch.setattr(manager, "RELEASE_NUMBER", 1)

    # The same correctly signed manifest must not authorize another Git
    # snapshot, a changed worktree, or a locally unsupported upgrade.
    with pytest.raises(manager.UpdateError) as wrong_head:
        manager._verify_signed_checkout(repo, base, manager.load_release_manifest(repo), timeout=10)
    assert wrong_head.value.code == "UPDATE_SNAPSHOT_CHANGED"

    (repo / "README.md").write_text("modified", encoding="utf-8")
    with pytest.raises(manager.UpdateError) as dirty:
        manager._verify_signed_checkout(repo, head, manager.load_release_manifest(repo), timeout=10)
    assert dirty.value.code == "UPDATE_SNAPSHOT_CHANGED"
    git("restore", "README.md")

    monkeypatch.setattr(manager, "RELEASE_NUMBER", 0)
    with pytest.raises(manager.UpdateError) as unknown:
        manager._prepare_candidate(config)
    assert unknown.value.code == "UPDATE_LOCAL_REVISION_UNKNOWN"
    monkeypatch.setattr(manager, "RELEASE_NUMBER", 3)
    with pytest.raises(manager.UpdateError) as downgrade:
        manager._prepare_candidate(config)
    assert downgrade.value.code == "UPDATE_DOWNGRADE_REJECTED"


def test_signed_nonstable_track_rejected_at_check_and_apply_boundary(tmp_path, monkeypatch):
    repo = tmp_path / "artifact-repo"
    repo.mkdir()
    private_pem, public_pem = _proof_key_pair()
    signed = _write_signed_v2_manifest(repo, [b"preview-artifact"], private_pem, sequence=2, floor=1)
    unsigned = {key: value for key, value in signed.items() if key != "proof"}
    unsigned["track"] = "preview"
    (repo / "manifest.json").write_text(json.dumps(sign_manifest_payload(unsigned, private_pem)), encoding="utf-8")
    current = tmp_path / "gpt_agent.exe"
    current.write_bytes(b"installed-artifact")
    monkeypatch.setattr(manager, "_ensure_artifact_repository", lambda config: (repo, "a" * 40))
    monkeypatch.setattr(manager, "_manifest_proof_policy", lambda: (True, (public_pem,)))
    monkeypatch.setattr(manager, "RELEASE_NUMBER", 1)
    config = manager._validate_config(manager.UpdateConfig(repository_dir=repo, current_executable=current))

    for consumer in (manager.check_update, manager._prepare_candidate):
        with pytest.raises(manager.UpdateError) as rejected:
            consumer(config)
        assert rejected.value.code == "UPDATE_RELEASE_TRACK_UNSUPPORTED"


def test_signed_checkout_verifies_commit_parent_on_real_depth_one_clone(tmp_path, monkeypatch):
    repo = tmp_path / "public-source"
    repo.mkdir()

    def git(directory, *args):
        return subprocess.check_output(["git", *args], cwd=directory, text=True, stderr=subprocess.PIPE).strip()

    git(repo, "init")
    git(repo, "config", "user.email", "release-test@example.invalid")
    git(repo, "config", "user.name", "Release Test")
    git(repo, "branch", "-M", "main")
    (repo / "README.md").write_text("base", encoding="utf-8")
    git(repo, "add", "README.md")
    git(repo, "commit", "-m", "base")
    base = git(repo, "rev-parse", "HEAD")
    private_pem, public_pem = _proof_key_pair()
    _write_signed_v2_manifest(repo, [b"signed-shallow-release"], private_pem, base=base, sequence=2, floor=1)
    git(repo, "add", "manifest.json", "gpt_agent.exe.part001")
    git(repo, "commit", "-m", "signed-release")
    head = git(repo, "rev-parse", "HEAD")

    checkout = tmp_path / "depth-one-checkout"
    subprocess.run(
        ["git", "clone", "--depth", "1", "--branch", "main", repo.as_uri(), str(checkout)],
        cwd=tmp_path, check=True, capture_output=True, text=True,
    )
    assert git(checkout, "rev-parse", "--is-shallow-repository") == "true"
    assert git(checkout, "rev-parse", "HEAD") == head
    assert subprocess.run(["git", "rev-parse", "HEAD^"], cwd=checkout, capture_output=True).returncode != 0

    current = tmp_path / "gpt_agent.exe"
    current.write_bytes(b"installed-artifact")
    monkeypatch.setattr(manager, "_ensure_artifact_repository", lambda config: (checkout, head))
    monkeypatch.setattr(manager, "_manifest_proof_policy", lambda: (True, (public_pem,)))
    monkeypatch.setattr(manager, "RELEASE_NUMBER", 1)
    config = manager._validate_config(manager.UpdateConfig(
        repository_dir=checkout, runtime_dir=tmp_path, current_executable=current,
        health_url="http://127.0.0.1:3210/health",
    ))
    assert manager.check_update(config)["status"] == "UPDATE_AVAILABLE"
    staged, _ = manager._prepare_candidate(config)
    assert staged["status"] == "UPDATE_STAGED"
    state = json.loads(Path(staged["state_path"]).read_text(encoding="utf-8"))
    assert Path(state["candidate_path"]).read_bytes() == b"signed-shallow-release"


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
