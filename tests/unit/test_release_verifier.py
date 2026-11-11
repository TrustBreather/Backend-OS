import hashlib
import json

from types import SimpleNamespace

from backend_update_manager import UpdateError
import scripts.build.verify_backend_release as release_verifier
from scripts.build.verify_backend_release import load_release_identity, verify_local


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


def test_release_verifier_rejects_stale_parts_and_accepts_exact_manifest(tmp_path):
    part = b"candidate"
    (tmp_path / "gpt_agent.exe.part001").write_bytes(part)
    manifest = {
        "original_file": "gpt_agent.exe",
        "original_bytes": len(part),
        "original_sha256": _sha256(part),
        "chunk_size_mib": 23,
        "chunk_count": 1,
        "chunks": [{
            "file": "gpt_agent.exe.part001",
            "bytes": len(part),
            "sha256": _sha256(part),
        }],
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "release_identity.json").write_text(
        json.dumps(
            {
                "format": "backendos-release-identity-v1",
                "release_number": 72,
                "public_base_revision": 71,
                "public_base_commit": "a" * 40,
                "public_remote_url": "https://github.com/TrustBreather/Backend-OS.git",
                "source_commit": "b" * 40,
                "source_worktree_dirty": False,
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "gpt_agent.exe").write_bytes(part)

    identity = verify_local(tmp_path)
    assert identity["original_sha256"] == _sha256(part)

    (tmp_path / "gpt_agent.exe.part002").write_bytes(b"stale")
    try:
        verify_local(tmp_path)
    except Exception as error:
        assert getattr(error, "code", None) == "RELEASE_STALE_PARTS"
    else:
        raise AssertionError("stale part was accepted")


def test_release_identity_rejects_non_n_plus_one_revision(tmp_path):
    (tmp_path / "release_identity.json").write_text(
        json.dumps(
            {
                "format": "backendos-release-identity-v1",
                "release_number": 71,
                "public_base_revision": 71,
                "public_base_commit": "a" * 40,
                "source_commit": "b" * 40,
                "source_worktree_dirty": False,
            }
        ),
        encoding="utf-8",
    )

    try:
        load_release_identity(tmp_path)
    except UpdateError as error:
        assert error.code == "RELEASE_IDENTITY_INVALID"
    else:
        raise AssertionError("non-N+1 release identity was accepted")


def test_v2_public_head_verification_uses_https_and_signed_base(monkeypatch, tmp_path):
    head = "b" * 40
    base = "a" * 40
    calls = []

    def fake_check_output(command, **_kwargs):
        calls.append(command)
        if "ls-remote" in command:
            return f"{head}\trefs/heads/main\n"
        if "rev-list" in command:
            return "2\n"
        if "cat-file" in command:
            return f"tree {'0' * 40}\nparent {base}\nauthor Test <test@example.invalid> 0 +0000\n\nupdate\n"
        return f"{head}\n"

    monkeypatch.setattr(release_verifier.subprocess, "check_output", fake_check_output)
    monkeypatch.setattr(
        release_verifier.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    manifest = SimpleNamespace(format="backendos-artifact-v2", sequence=2, base=base)

    release_verifier.verify_public_head(tmp_path, manifest)

    ls_remote = next(command for command in calls if "ls-remote" in command)
    assert "https://github.com/TrustBreather/Backend-OS.git" in ls_remote
