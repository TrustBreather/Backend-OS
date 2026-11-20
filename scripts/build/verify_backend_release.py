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
    DEFAULT_REPOSITORY_URL,
    MAX_MANIFEST_BYTES,
    UpdateError,
    _verify_chunk,
    decode_manifest_json,
    load_release_manifest,
    parse_release_manifest_payload,
)


PART_RE = re.compile(r"^gpt_agent\.exe\.part[0-9]{3,}$", re.IGNORECASE)
SHA1_RE = re.compile(r"^[0-9a-fA-F]{40}$")
RAW_RELEASE_BASE_URL = "https://raw.githubusercontent.com/TrustBreather/Backend-OS"
RELEASE_IDENTITY_NAME = "release_identity.json"


def _manifest_identity(manifest) -> dict:
    return {
        "format": manifest.format,
        "origin": manifest.origin,
        "base": manifest.base,
        "sequence": manifest.sequence,
        "track": manifest.track,
        "floor": manifest.floor,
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
    if type(release_number) is not int or release_number < 1:
        raise UpdateError("RELEASE_IDENTITY_INVALID", "Release number must be a positive integer.")
    if type(base_revision) is not int or base_revision < 0 or release_number != base_revision + 1:
        raise UpdateError("RELEASE_IDENTITY_INVALID", "Release number is not public revision N+1.")
    if not SHA1_RE.fullmatch(base_commit):
        raise UpdateError("RELEASE_IDENTITY_INVALID", "Public base commit must be a full Git SHA-1.")
    if not SHA1_RE.fullmatch(source_commit):
        raise UpdateError("RELEASE_IDENTITY_INVALID", "Source commit must be a full Git SHA-1.")
    if not isinstance(payload.get("source_worktree_dirty"), bool):
        raise UpdateError("RELEASE_IDENTITY_INVALID", "source_worktree_dirty must be boolean.")
    return payload


def verify_local(repository_dir: Path, public_keys: tuple[str, ...] = ()) -> dict:
    repository_dir = repository_dir.resolve()
    manifest = load_release_manifest(
        repository_dir,
        public_keys=public_keys or None,
        require_proof=bool(public_keys),
    )
    if manifest.format == "backendos-artifact-v1":
        load_release_identity(repository_dir)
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


def _raw_url(revision: str, filename: str) -> str:
    return f"{RAW_RELEASE_BASE_URL}/{revision}/{filename}"


def _fetch_remote_json(revision: str, filename: str, retries: int = 5, delay_sec: float = 2.0) -> dict:
    request = Request(_raw_url(revision, filename), headers={"User-Agent": "BackendOS-release-verifier"})
    last_error = None
    for attempt in range(retries):
        try:
            with urlopen(request, timeout=10) as response:
                limit = MAX_MANIFEST_BYTES if filename == "manifest.json" else 64 * 1024
                raw = response.read(limit + 1)
            payload = decode_manifest_json(raw, max_bytes=limit)
            if not isinstance(payload, dict):
                raise ValueError(f"remote {filename} is not a JSON object")
            return payload
        except Exception as exc:  # noqa: BLE001 - retry reports the final cause
            last_error = exc
            if attempt + 1 < retries:
                time.sleep(delay_sec)
    raise UpdateError("RELEASE_REMOTE_VERIFY_FAILED", f"Could not read public {filename}: {last_error}")


def public_head(repository_dir: Path) -> str:
    """Read public main through fixed HTTPS, independent of deploy SSH state."""
    remote_result = subprocess.check_output(
        ["git", "-C", str(repository_dir), "ls-remote", DEFAULT_REPOSITORY_URL, "refs/heads/main"],
        text=True,
        stderr=subprocess.PIPE,
    ).strip()
    remote_fields = remote_result.split()
    remote_head = remote_fields[0].lower() if remote_fields else ""
    if not SHA1_RE.fullmatch(remote_head):
        raise UpdateError("RELEASE_PUBLIC_HEAD_INVALID", "Public main did not return a full Git SHA-1.")
    return remote_head


def verify_remote(
    repository_dir: Path,
    local_identity: dict,
    local_manifest,
    public_keys: tuple[str, ...] = (),
) -> dict:
    revision = public_head(repository_dir)
    remote_payload = _fetch_remote_json(revision, "manifest.json")
    remote_identity = _manifest_identity(
        parse_release_manifest_payload(
            remote_payload,
            public_keys=public_keys or None,
            require_proof=bool(public_keys),
        )
    )
    if local_manifest.format == "backendos-artifact-v2":
        # Derived identity discards proof and migration fields.  Compare the
        # full signed object to catch a remote manifest that has the same
        # artifact digest but different signed release policy/provenance.
        try:
            local_payload = json.loads((repository_dir / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise UpdateError("RELEASE_LOCAL_MANIFEST_INVALID", "Cannot read the local signed manifest.") from exc
        if remote_payload != local_payload:
            raise UpdateError("RELEASE_REMOTE_MISMATCH", "Public signed manifest differs from the local manifest.")
    if remote_identity != local_identity:
        raise UpdateError(
            "RELEASE_REMOTE_MISMATCH",
            "Public manifest does not match the locally verified release artifact.",
        )
    if local_manifest.format == "backendos-artifact-v1":
        local_release_identity = load_release_identity(repository_dir)
        remote_release_identity = _fetch_remote_json(revision, RELEASE_IDENTITY_NAME)
        if remote_release_identity != local_release_identity:
            raise UpdateError(
                "RELEASE_REMOTE_IDENTITY_MISMATCH",
                "Public release identity does not match the locally verified release identity.",
            )
    return remote_identity


def verify_local_release_commit(repository_dir: Path, manifest) -> str:
    """Check the committed release identity before any publish-side push."""
    repository_dir = repository_dir.resolve()
    local_head = subprocess.check_output(
        ["git", "-C", str(repository_dir), "rev-parse", "HEAD"],
        text=True,
        stderr=subprocess.PIPE,
    ).strip().lower()
    local_revision = int(
        subprocess.check_output(
            ["git", "-C", str(repository_dir), "rev-list", "--count", "HEAD"],
            text=True,
            stderr=subprocess.PIPE,
        ).strip()
    )
    expected_sequence = manifest.sequence
    if manifest.format == "backendos-artifact-v1":
        expected_sequence = load_release_identity(repository_dir)["release_number"]
    if local_revision != expected_sequence:
        raise UpdateError(
            "RELEASE_PUBLIC_REVISION_MISMATCH",
            "Public revision is not the expected N+1 release number: "
            f"actual={local_revision}, expected={expected_sequence}",
        )
    if manifest.format != "backendos-artifact-v1":
        commit = subprocess.check_output(
            ["git", "-C", str(repository_dir), "cat-file", "-p", "HEAD"],
            text=True,
            stderr=subprocess.PIPE,
        )
        parents = [line[7:].strip().lower() for line in commit.split("\n\n", 1)[0].splitlines() if line.startswith("parent ")]
        if len(parents) != 1 or parents[0] != manifest.base:
            raise UpdateError(
                "RELEASE_PUBLIC_BASE_MISMATCH",
                "The signed manifest base is not the direct parent of the public release head.",
            )
    return local_head


def verify_public_head(repository_dir: Path, manifest) -> None:
    local_head = verify_local_release_commit(repository_dir, manifest)
    remote_head = public_head(repository_dir.resolve())
    if remote_head != local_head:
        raise UpdateError(
            "RELEASE_PUBLIC_HEAD_MISMATCH",
            f"Public main does not point to pushed local HEAD: local={local_head}, remote={remote_head}",
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-dir", type=Path, required=True)
    parser.add_argument(
        "--proof-public-key",
        type=Path,
        action="append",
        default=[],
        help="Trusted Ed25519 public key used to verify a signed v2 manifest. Repeat for a keyring.",
    )
    parser.add_argument("--remote", action="store_true", help="Also compare the public GitHub manifest.")
    parser.add_argument(
        "--public-head",
        action="store_true",
        help="Verify public main points to local HEAD and has the release identity revision.",
    )
    parser.add_argument("--list-files", action="store_true", help="Print only manifest-listed files for git staging.")
    parser.add_argument("--allow-unsigned", action="store_true", help="Allow unverified legacy v1 manifests even if public key exists.")
    args = parser.parse_args()
    try:
        proof_key_paths = list(args.proof_public_key)
        if not proof_key_paths and not args.allow_unsigned:
            for candidate in [ROOT / "license_public_key.pem", args.repo_dir / "license_public_key.pem"]:
                if candidate.is_file():
                    proof_key_paths.append(candidate)
                    break
        public_keys = tuple(path.read_text(encoding="utf-8") for path in proof_key_paths)
        local_identity = verify_local(args.repo_dir, public_keys)
        local_manifest = load_release_manifest(
            args.repo_dir,
            public_keys=public_keys or None,
            require_proof=bool(public_keys),
        )
        if args.list_files:
            if local_manifest.format == "backendos-artifact-v1":
                print(RELEASE_IDENTITY_NAME)
            print("manifest.json")
            for chunk in local_identity["chunks"]:
                print(chunk["file"])
            return 0
        print(f"[OK] Local release verified: {local_identity['original_sha256']}")
        if args.remote:
            verify_remote(args.repo_dir, local_identity, local_manifest, public_keys)
            print(f"[OK] Public release manifest matches: {local_identity['original_sha256']}")
        if args.public_head:
            verify_public_head(args.repo_dir, local_manifest)
            print(
                "[OK] Public main matches pushed HEAD at release "
                f"{local_manifest.sequence or load_release_identity(args.repo_dir)['release_number']}"
            )
        return 0
    except (OSError, UpdateError, ValueError) as exc:
        print(f"[ERROR] Release verification failed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
