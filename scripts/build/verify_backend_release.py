"""Verify the split BackendOS artifact locally and on the public GitHub repo."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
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
SHA1_RE = re.compile(r"^[0-9a-fA-F]{40}$")
RAW_MANIFEST_URL = "https://raw.githubusercontent.com/TrustBreather/Backend-OS/main/manifest.json"
RAW_RELEASE_IDENTITY_URL = "https://raw.githubusercontent.com/TrustBreather/Backend-OS/main/release_identity.json"
RELEASE_IDENTITY_NAME = "release_identity.json"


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


def load_release_identity(repository_dir: Path) -> dict:
    path = repository_dir / RELEASE_IDENTITY_NAME
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise UpdateError("RELEASE_IDENTITY_MISSING", f"Could not read {path}: {exc}") from exc
    except (TypeError, ValueError) as exc:
        raise UpdateError("RELEASE_IDENTITY_INVALID", f"Release identity is not valid JSON: {path}") from exc

    if not isinstance(payload, dict) or payload.get("format") != "backendos-release-identity-v1":
        raise UpdateError("RELEASE_IDENTITY_INVALID", "Release identity format is unsupported.")

    release_number = payload.get("release_number")
    base_revision = payload.get("public_base_revision")
    base_commit = str(payload.get("public_base_commit", ""))
    source_commit = str(payload.get("source_commit", ""))
    if not isinstance(release_number, int) or release_number < 1:
        raise UpdateError("RELEASE_IDENTITY_INVALID", "Release number must be a positive integer.")
    if not isinstance(base_revision, int) or base_revision < 0 or release_number != base_revision + 1:
        raise UpdateError("RELEASE_IDENTITY_INVALID", "Release number is not public revision N+1.")
    if not SHA1_RE.fullmatch(base_commit):
        raise UpdateError("RELEASE_IDENTITY_INVALID", "Public base commit must be a full Git SHA-1.")
    if not SHA1_RE.fullmatch(source_commit):
        raise UpdateError("RELEASE_IDENTITY_INVALID", "Source commit must be a full Git SHA-1.")
    if not isinstance(payload.get("source_worktree_dirty"), bool):
        raise UpdateError("RELEASE_IDENTITY_INVALID", "source_worktree_dirty must be boolean.")
    return payload


def verify_local(repository_dir: Path) -> dict:
    repository_dir = repository_dir.resolve()
    load_release_identity(repository_dir)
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


def fetch_remote_release_identity(retries: int = 5, delay_sec: float = 2.0) -> dict:
    request = Request(RAW_RELEASE_IDENTITY_URL, headers={"User-Agent": "BackendOS-release-verifier"})
    last_error = None
    for attempt in range(retries):
        try:
            with urlopen(request, timeout=10) as response:
                payload = json.loads(response.read(64 * 1024).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("remote release identity is not a JSON object")
            return payload
        except Exception as exc:  # noqa: BLE001 - retry reports the final cause
            last_error = exc
            if attempt + 1 < retries:
                time.sleep(delay_sec)
    raise UpdateError(
        "RELEASE_REMOTE_VERIFY_FAILED",
        f"Could not read public release identity: {last_error}",
    )


def verify_remote(local_identity: dict, local_release_identity: dict) -> dict:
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
    remote_release_identity = fetch_remote_release_identity()
    if remote_release_identity != local_release_identity:
        raise UpdateError(
            "RELEASE_REMOTE_IDENTITY_MISMATCH",
            "Public release identity does not match the locally verified release identity.",
        )
    return remote_identity


def verify_public_head(repository_dir: Path, release_identity: dict) -> None:
    repository_dir = repository_dir.resolve()
    local_head = subprocess.check_output(
        ["git", "-C", str(repository_dir), "rev-parse", "HEAD"],
        text=True,
        stderr=subprocess.PIPE,
    ).strip().lower()
    remote_result = subprocess.check_output(
        ["git", "-C", str(repository_dir), "ls-remote", "origin", "refs/heads/main"],
        text=True,
        stderr=subprocess.PIPE,
    ).strip()
    remote_fields = remote_result.split()
    remote_head = remote_fields[0].lower() if remote_fields else ""
    if remote_head != local_head:
        raise UpdateError(
            "RELEASE_PUBLIC_HEAD_MISMATCH",
            f"Public main does not point to pushed local HEAD: local={local_head}, remote={remote_head}",
        )

    local_revision = int(
        subprocess.check_output(
            ["git", "-C", str(repository_dir), "rev-list", "--count", "HEAD"],
            text=True,
            stderr=subprocess.PIPE,
        ).strip()
    )
    if local_revision != release_identity["release_number"]:
        raise UpdateError(
            "RELEASE_PUBLIC_REVISION_MISMATCH",
            "Public revision is not the expected N+1 release number: "
            f"actual={local_revision}, expected={release_identity['release_number']}",
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-dir", type=Path, required=True)
    parser.add_argument("--remote", action="store_true", help="Also compare the public GitHub manifest.")
    parser.add_argument(
        "--public-head",
        action="store_true",
        help="Verify public main points to local HEAD and has the release identity revision.",
    )
    parser.add_argument("--list-files", action="store_true", help="Print only manifest-listed files for git staging.")
    args = parser.parse_args()
    try:
        local_identity = verify_local(args.repo_dir)
        local_release_identity = load_release_identity(args.repo_dir)
        if args.list_files:
            print(RELEASE_IDENTITY_NAME)
            print("manifest.json")
            for chunk in local_identity["chunks"]:
                print(chunk["file"])
            return 0
        print(f"[OK] Local release verified: {local_identity['original_sha256']}")
        if args.remote:
            verify_remote(local_identity, local_release_identity)
            print(f"[OK] Public release manifest matches: {local_identity['original_sha256']}")
        if args.public_head:
            verify_public_head(args.repo_dir, local_release_identity)
            print(
                "[OK] Public main matches pushed HEAD at release "
                f"{local_release_identity['release_number']}"
            )
        return 0
    except (OSError, UpdateError, ValueError) as exc:
        print(f"[ERROR] Release verification failed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
