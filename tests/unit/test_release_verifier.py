import hashlib
import json

from scripts.build.verify_backend_release import verify_local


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
