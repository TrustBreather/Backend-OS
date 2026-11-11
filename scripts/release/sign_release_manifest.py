"""Convert a verified legacy artifact manifest into one signed v2 manifest.

This tool is intentionally explicit about the private-key path.  It never
generates, stores, prints, or commits private key material.  Invoke it only in
the release checkout after ``split.py`` has created the artifact parts.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_update_manager import UpdateError, load_release_manifest  # noqa: E402
from release_manifest import MANIFEST_FORMAT_V2, ManifestProofError, sign_manifest_payload  # noqa: E402
from scripts.build.verify_backend_release import load_release_identity  # noqa: E402


def validate_release_track(track: str) -> None:
    """Only emit releases supported by the installed updater."""
    if track != "stable":
        raise UpdateError("RELEASE_TRACK_UNSUPPORTED", "Only the stable release track can be published.")


def build_signed_payload(repository_dir: Path, private_key_pem: str, track: str, floor: int | None) -> dict:
    """Build a single signed v2 manifest from verified parts and provenance."""
    validate_release_track(track)
    identity = load_release_identity(repository_dir)
    if identity["source_worktree_dirty"]:
        raise UpdateError(
            "RELEASE_SOURCE_DIRTY",
            "Refusing to sign an artifact built from a dirty source worktree.",
        )
    legacy = load_release_manifest(repository_dir, require_proof=False)
    if legacy.format != "backendos-artifact-v1":
        raise UpdateError("RELEASE_MANIFEST_STATE", "Expected split.py to produce a legacy v1 manifest before signing.")
    # By default allow the immediately preceding release to upgrade. Using
    # the new sequence itself would reject that installed client.
    effective_floor = max(1, identity["release_number"] - 1) if floor is None else floor
    if type(effective_floor) is not int or not 1 <= effective_floor <= identity["release_number"]:
        raise UpdateError("RELEASE_MANIFEST_INVALID", "Manifest floor must be within the published release sequence.")
    payload = {
        "format": MANIFEST_FORMAT_V2,
        "origin": identity["source_commit"].lower(),
        "base": identity["public_base_commit"].lower(),
        "sequence": identity["release_number"],
        "track": track,
        "floor": effective_floor,
        "image": {
            "name": legacy.original_file,
            "bytes": legacy.original_bytes,
            "digest": legacy.original_sha256,
        },
        "segments": [
            {
                "name": chunk.filename,
                "bytes": chunk.byte_count,
                "digest": chunk.sha256,
            }
            for chunk in legacy.chunks
        ],
        # Keep legacy readers updateable through the first signed v2 release.
        # The v2 proof covers these mirrors, and the v2 parser rejects any
        # divergence between the two representations.
        "original_file": legacy.original_file,
        "original_bytes": legacy.original_bytes,
        "original_sha256": legacy.original_sha256,
        "chunk_size_mib": legacy.chunk_size_mib,
        "chunk_count": legacy.chunk_count,
        "chunks": [
            {
                "file": chunk.filename,
                "bytes": chunk.byte_count,
                "sha256": chunk.sha256,
            }
            for chunk in legacy.chunks
        ],
    }
    try:
        return sign_manifest_payload(payload, private_key_pem)
    except ManifestProofError as exc:
        raise UpdateError("RELEASE_MANIFEST_SIGN_FAILED", str(exc)) from exc


def sign_repository_manifest(repository_dir: Path, private_key_path: Path, track: str, floor: int | None) -> dict:
    repository_dir = repository_dir.resolve()
    try:
        private_key_pem = private_key_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise UpdateError("RELEASE_PRIVATE_KEY_UNAVAILABLE", f"Could not read private signing key: {exc}") from exc
    payload = build_signed_payload(repository_dir, private_key_pem, track, floor)
    manifest_path = repository_dir / "manifest.json"
    temporary = manifest_path.with_name(f".{manifest_path.name}.tmp")
    try:
        temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temporary.replace(manifest_path)
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise UpdateError("RELEASE_MANIFEST_WRITE_FAILED", f"Could not write signed manifest: {exc}") from exc
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Sign the single BackendOS public release manifest.")
    parser.add_argument("--repo-dir", type=Path, required=True)
    parser.add_argument("--private-key", type=Path, required=True)
    parser.add_argument("--track", default="stable")
    parser.add_argument("--floor", type=int)
    args = parser.parse_args()
    try:
        payload = sign_repository_manifest(args.repo_dir, args.private_key, args.track, args.floor)
        print(f"[OK] Signed v2 manifest for {payload['image']['digest']}")
        return 0
    except (OSError, UpdateError, ValueError) as exc:
        print(f"[ERROR] {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
