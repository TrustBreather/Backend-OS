import hashlib
import json

from backend_update_manager import UpdateError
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
