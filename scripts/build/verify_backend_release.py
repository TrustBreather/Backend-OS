"""Verify the split BackendOS artifact locally and on the public GitHub repo."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import time
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_update_manager import (  # noqa: E402
    UpdateError,
    _verify_chunk,
    load_release_manifest,
)


PART_RE = re.compile(r"^gpt_agent\.exe\.part[0-9]{3,}$", re.IGNORECASE)
RAW_MANIFEST_URL = "https://raw.githubusercontent.com/TrustBreather/Backend-OS/main/manifest.json"


def _manifest_identity(manifest) -> dict:
    return {
        "original_file": manifest.original_file,
        "original_bytes": manifest.original_bytes,
        "original_sha256": manifest.original_sha256,
        "chunk_size_mib": manifest.chunk_size_mib,
        "chunk_count": manifest.chunk_count,
        "chunks": [
            {
                "file": chunk.filename,
                "bytes": chunk.byte_count,
                "sha256": chunk.sha256,
            }
            for chunk in manifest.chunks
        ],
    }


def verify_local(repository_dir: Path) -> dict:
    repository_dir = repository_dir.resolve()
    manifest = load_release_manifest(repository_dir)
    expected_names = {chunk.filename for chunk in manifest.chunks}
    actual_parts = {path.name for path in repository_dir.iterdir() if path.is_file() and PART_RE.fullmatch(path.name)}
    extras = sorted(actual_parts - expected_names)
    missing = sorted(expected_names - actual_parts)
    if extras:
        raise UpdateError("RELEASE_STALE_PARTS", f"Unexpected stale part files: {', '.join(extras)}")
    if missing:
        raise UpdateError("RELEASE_MISSING_PARTS", f"Manifest parts are missing: {', '.join(missing)}")

    for chunk in manifest.chunks:
        _verify_chunk(repository_dir / chunk.filename, chunk)

    executable = repository_dir / manifest.original_file
    if executable.is_file():
        actual_bytes = executable.stat().st_size
        if actual_bytes != manifest.original_bytes:
            raise UpdateError("RELEASE_EXE_INVALID", "Local gpt_agent.exe byte count does not match manifest.")
        from backend_update_manager import sha256_file

        if sha256_file(executable) != manifest.original_sha256:
            raise UpdateError("RELEASE_EXE_INVALID", "Local gpt_agent.exe SHA-256 does not match manifest.")

    return _manifest_identity(manifest)


def fetch_remote_identity(retries: int = 5, delay_sec: float = 2.0) -> dict:
    request = Request(RAW_MANIFEST_URL, headers={"User-Agent": "BackendOS-release-verifier"})
    last_error = None
    for attempt in range(retries):
        try:
            with urlopen(request, timeout=10) as response:
                payload = json.loads(response.read(256 * 1024).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("remote manifest is not a JSON object")
            return payload
        except Exception as exc:  # noqa: BLE001 - retry reports the final cause
            last_error = exc
            if attempt + 1 < retries:
                time.sleep(delay_sec)
    raise UpdateError("RELEASE_REMOTE_VERIFY_FAILED", f"Could not read public manifest: {last_error}")


def verify_remote(local_identity: dict) -> dict:
    remote_payload = fetch_remote_identity()
    remote_identity = {
        "original_file": remote_payload.get("original_file"),
        "original_bytes": remote_payload.get("original_bytes"),
        "original_sha256": str(remote_payload.get("original_sha256", "")).upper(),
        "chunk_size_mib": remote_payload.get("chunk_size_mib"),
        "chunk_count": remote_payload.get("chunk_count"),
        "chunks": remote_payload.get("chunks"),
    }
    if remote_identity != local_identity:
        raise UpdateError(
            "RELEASE_REMOTE_MISMATCH",
            "Public manifest does not match the locally verified release artifact.",
        )
    return remote_identity


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-dir", type=Path, required=True)
    parser.add_argument("--remote", action="store_true", help="Also compare the public GitHub manifest.")
    parser.add_argument("--list-files", action="store_true", help="Print only manifest-listed files for git staging.")
    args = parser.parse_args()
    try:
        local_identity = verify_local(args.repo_dir)
        if args.list_files:
            print("manifest.json")
            for chunk in local_identity["chunks"]:
                print(chunk["file"])
            return 0
        print(f"[OK] Local release verified: {local_identity['original_sha256']}")
        if args.remote:
            verify_remote(local_identity)
            print(f"[OK] Public release manifest matches: {local_identity['original_sha256']}")
        return 0
    except (OSError, UpdateError, ValueError) as exc:
        print(f"[ERROR] Release verification failed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
