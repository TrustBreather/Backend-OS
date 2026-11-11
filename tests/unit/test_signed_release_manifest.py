import json
import subprocess
import textwrap

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from backend_update_manager import UpdateError, load_release_manifest
from release_manifest import ManifestProofError, sign_manifest_payload, verify_manifest_proof
from scripts.release.sign_release_manifest import build_signed_payload
from scripts.build.verify_backend_release import verify_local
import scripts.release.publish_signed_release as publisher
from scripts.release.publish_signed_release import _stage_exact_release_files


def _private_key_pem() -> str:
    return ed25519.Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("utf-8")


def _write_legacy_release(repo, *, dirty: bool) -> None:
    part = b"signed-artifact"
    (repo / "gpt_agent.exe.part001").write_bytes(part)
    (repo / "manifest.json").write_text(
        json.dumps(
            {
                "original_file": "gpt_agent.exe",
                "original_bytes": len(part),
                "original_sha256": __import__("hashlib").sha256(part).hexdigest().upper(),
                "chunk_size_mib": 23,
                "chunk_count": 1,
                "chunks": [{
                    "file": "gpt_agent.exe.part001",
                    "bytes": len(part),
                    "sha256": __import__("hashlib").sha256(part).hexdigest().upper(),
                }],
            }
        ),
        encoding="utf-8",
    )
    (repo / "release_identity.json").write_text(
        json.dumps(
            {
                "format": "backendos-release-identity-v1",
                "release_number": 12,
                "public_base_revision": 11,
                "public_base_commit": "a" * 40,
                "source_commit": "b" * 40,
                "source_worktree_dirty": dirty,
            }
        ),
        encoding="utf-8",
    )


def test_signer_creates_one_v2_manifest_with_clean_provenance(tmp_path):
    _write_legacy_release(tmp_path, dirty=False)
    private_pem = _private_key_pem()
    payload = build_signed_payload(tmp_path, private_pem, "stable", None)
    public_pem = serialization.load_pem_private_key(private_pem.encode("utf-8"), password=None).public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")

    (tmp_path / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    manifest = load_release_manifest(tmp_path, public_keys=(public_pem,), require_proof=True)
    (tmp_path / "release_identity.json").unlink()
    local_identity = verify_local(tmp_path, (public_pem,))

    assert payload["format"] == "backendos-artifact-v2"
    assert set(payload["proof"]) == {"data"}
    assert manifest.sequence == 12
    assert manifest.floor == 11
    assert local_identity["sequence"] == 12


def test_proof_keyring_tries_valid_key_after_invalid_pem():
    private_pem = _private_key_pem()
    private_key = serialization.load_pem_private_key(private_pem.encode("utf-8"), password=None)
    public_pem = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    payload = sign_manifest_payload({"format": "backendos-artifact-v2"}, private_pem)

    verify_manifest_proof(payload, ("not-a-valid-public-key", public_pem))
    with pytest.raises(ManifestProofError, match="did not verify"):
        verify_manifest_proof(payload, ("not-a-valid-public-key",))


def test_signer_rejects_dirty_source_provenance(tmp_path):
    _write_legacy_release(tmp_path, dirty=True)

    with pytest.raises(UpdateError) as rejected:
        build_signed_payload(tmp_path, _private_key_pem(), "stable", None)

    assert rejected.value.code == "RELEASE_SOURCE_DIRTY"


def test_signer_and_publisher_reject_unsupported_track_before_side_effects(tmp_path, monkeypatch):
    _write_legacy_release(tmp_path, dirty=False)
    with pytest.raises(UpdateError) as signer_rejected:
        build_signed_payload(tmp_path, _private_key_pem(), "preview", None)
    assert signer_rejected.value.code == "RELEASE_TRACK_UNSUPPORTED"

    def unexpected_preflight(*_args, **_kwargs):
        pytest.fail("Unsupported track reached release preflight")

    monkeypatch.setattr(publisher, "preflight_signed_release", unexpected_preflight)
    with pytest.raises(UpdateError) as publisher_rejected:
        publisher.publish_signed_release(tmp_path, tmp_path / "private.pem", tmp_path / "public.pem", track="preview")
    assert publisher_rejected.value.code == "RELEASE_TRACK_UNSUPPORTED"


def test_publisher_rejects_signing_keys_inside_source_or_public_checkout(tmp_path):
    repo = tmp_path / "public-checkout"
    (repo / ".git").mkdir(parents=True)
    (repo / "split.py").write_text("", encoding="utf-8")

    for private_key_path in (
        publisher.ROOT / "secrets" / "release-private.pem",
        repo / "release-private.pem",
    ):
        with pytest.raises(UpdateError) as rejected:
            publisher.preflight_signed_release(repo, private_key_path, tmp_path / "public.pem")
        assert rejected.value.code == "RELEASE_PRIVATE_KEY_LOCATION"


def test_publisher_stages_removed_stale_parts_with_the_signed_manifest(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True)

    git("init")
    git("config", "user.email", "release-test@example.invalid")
    git("config", "user.name", "Release Test")
    for name in ("gpt_agent.exe.part001", "gpt_agent.exe.part002", "manifest.json", "release_identity.json"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "initial")

    (tmp_path / "gpt_agent.exe.part002").unlink()
    (tmp_path / "manifest.json").write_text("new-manifest", encoding="utf-8")
    _stage_exact_release_files(
        tmp_path,
        ["release_identity.json", "manifest.json", "gpt_agent.exe.part001"],
    )

    staged = subprocess.check_output(
        ["git", "diff", "--cached", "--name-status"], cwd=tmp_path, text=True
    )
    assert "D\tgpt_agent.exe.part002" in staged
    assert "M\tmanifest.json" in staged


@pytest.mark.parametrize("invalid_provenance", [None, "base", "sequence", "origin"])
def test_publisher_commits_one_signed_manifest_and_removes_build_identity(tmp_path, monkeypatch, invalid_provenance):
    def git(cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)

    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(remote))
    repo = tmp_path / "release-repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.email", "release-test@example.invalid")
    git(repo, "config", "user.name", "Release Test")
    git(repo, "branch", "-M", "main")
    git(repo, "remote", "add", "origin", str(remote))
    (repo / "gpt_agent.exe").write_bytes(b"publisher-artifact")
    (repo / "release_identity.json").write_text(
        json.dumps(
            {
                "format": "backendos-release-identity-v1",
                "release_number": 2,
                "public_base_revision": 1,
                "public_base_commit": "a" * 40,
                "source_commit": "b" * 40,
                "source_worktree_dirty": False,
            }
        ),
        encoding="utf-8",
    )
    (repo / "split.py").write_text(
        textwrap.dedent(
            """
            import hashlib
            import json
            from pathlib import Path
            data = Path('gpt_agent.exe').read_bytes()
            part = Path('gpt_agent.exe.part001')
            part.write_bytes(data)
            digest = hashlib.sha256(data).hexdigest().upper()
            Path('manifest.json').write_text(json.dumps({
                'original_file': 'gpt_agent.exe',
                'original_bytes': len(data),
                'original_sha256': digest,
                'chunk_size_mib': 23,
                'chunk_count': 1,
                'chunks': [{'file': part.name, 'bytes': len(data), 'sha256': digest}],
            }), encoding='utf-8')
            """
        ),
        encoding="utf-8",
    )
    (repo / "deploy_ssh_key").write_text("local-test-key", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "base")
    base_commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    (repo / "release_identity.json").write_text(
        json.dumps(
            {
                "format": "backendos-release-identity-v1",
                "release_number": 2,
                "public_base_revision": 1,
                "public_base_commit": base_commit,
                "source_commit": "b" * 40,
                "source_worktree_dirty": False,
            }
        ),
        encoding="utf-8",
    )

    private_key = ed25519.Ed25519PrivateKey.generate()
    private_path = tmp_path / "private.pem"
    public_path = tmp_path / "public.pem"
    private_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public_path.write_bytes(
        private_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    verification = []
    # Exercise the real local Git branch/base/status checks and local bare
    # remote push. Only the GitHub-specific transport/authority seam is fake.
    monkeypatch.setattr(publisher, "_check_release_transport", lambda *_args: repo / "deploy_ssh_key")
    monkeypatch.setattr(publisher, "public_head", lambda *_args: base_commit)
    monkeypatch.setattr(publisher, "verify_remote", lambda *args: verification.append("remote"))
    monkeypatch.setattr(publisher, "verify_public_head", lambda *args: verification.append("head"))

    if invalid_provenance is not None:
        original_signer = publisher.sign_repository_manifest

        def sign_with_wrong_provenance(*args, **kwargs):
            signed = original_signer(*args, **kwargs)
            signed[invalid_provenance] = 3 if invalid_provenance == "sequence" else "c" * 40
            signed = sign_manifest_payload(signed, private_path.read_text(encoding="utf-8"))
            (repo / "manifest.json").write_text(json.dumps(signed), encoding="utf-8")
            return signed

        monkeypatch.setattr(publisher, "sign_repository_manifest", sign_with_wrong_provenance)

        with pytest.raises(UpdateError) as rejected:
            publisher.publish_signed_release(repo, private_path, public_path)
        assert rejected.value.code == "RELEASE_PROVENANCE_MISMATCH"
        assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip() == base_commit
        assert (repo / "release_identity.json").is_file()
        assert verification == []
        assert subprocess.run(
            ["git", "--git-dir", str(remote), "rev-parse", "refs/heads/main"],
            capture_output=True, text=True, check=False,
        ).returncode != 0
        return

    result = publisher.publish_signed_release(repo, private_path, public_path)

    assert result["status"] == "PUBLISHED"
    assert result["committed"] is True
    assert not (repo / "release_identity.json").exists()
    assert json.loads((repo / "manifest.json").read_text(encoding="utf-8"))["format"] == "backendos-artifact-v2"
    assert verification == ["remote", "head"]
    first_head = git(repo, "rev-parse", "HEAD").stdout.strip()
    assert subprocess.check_output(["git", "--git-dir", str(remote), "rev-parse", "main"], text=True).strip() == first_head

    # A subsequent v2 release has no tracked release_identity.json sidecar.
    # Build-local identity is copied into the checkout again before publishing.
    (repo / "gpt_agent.exe").write_bytes(b"publisher-artifact-second-release")
    (repo / "release_identity.json").write_text(
        json.dumps(
            {
                "format": "backendos-release-identity-v1",
                "release_number": 3,
                "public_base_revision": 2,
                "public_base_commit": first_head,
                "source_commit": "d" * 40,
                "source_worktree_dirty": False,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(publisher, "public_head", lambda *_args: first_head)
    second_result = publisher.publish_signed_release(repo, private_path, public_path)

    assert second_result["status"] == "PUBLISHED"
    assert second_result["sequence"] == 3
    assert second_result["committed"] is True
    assert not (repo / "release_identity.json").exists()
    assert git(repo, "rev-list", "--count", "HEAD").stdout.strip() == "3"
    assert git(repo, "ls-files", "release_identity.json").stdout.strip() == ""
    assert git(repo, "rev-parse", "HEAD").stdout.strip() == subprocess.check_output(
        ["git", "--git-dir", str(remote), "rev-parse", "main"], text=True
    ).strip()
    assert verification == ["remote", "head", "remote", "head"]
