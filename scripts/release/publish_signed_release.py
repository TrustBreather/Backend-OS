"""Publish a single signed BackendOS artifact manifest after an armored build.

This script is intentionally not invoked during tests.  It mutates only the
explicit public artifact checkout when a release operator later calls it.
Private-key bytes stay in the operator-supplied file and are never written to
the checkout or this repository.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Iterable

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_update_manager import UpdateError, load_release_manifest  # noqa: E402
from scripts.release.sign_release_manifest import sign_repository_manifest, validate_release_track  # noqa: E402
from scripts.build.verify_backend_release import (  # noqa: E402
    load_release_identity,
    public_head,
    verify_local,
    verify_local_release_commit,
    verify_public_head,
    verify_remote,
)


def _run(command: list[str], repository_dir: Path, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        command,
        cwd=str(repository_dir),
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-1000:]
        raise UpdateError("RELEASE_PROCESS_FAILED", f"{' '.join(command[:3])} failed: {detail}")
    # Preserve the leading status columns in `git status --porcelain`.
    return result.stdout.rstrip("\r\n")


def _public_key_from_private(private_key_path: Path) -> str:
    try:
        private_key = serialization.load_pem_private_key(private_key_path.read_bytes(), password=None)
    except (OSError, TypeError, ValueError) as exc:
        raise UpdateError("RELEASE_PRIVATE_KEY_UNAVAILABLE", "Could not load the release proof private key.") from exc
    if not isinstance(private_key, ed25519.Ed25519PrivateKey):
        raise UpdateError("RELEASE_PRIVATE_KEY_INVALID", "The release proof signing key must be Ed25519.")
    return private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")


def _read_public_key(path: Path) -> str:
    try:
        key = serialization.load_pem_public_key(path.read_bytes())
    except (OSError, TypeError, ValueError) as exc:
        raise UpdateError("RELEASE_PUBLIC_KEY_UNAVAILABLE", "Could not load the release proof public key.") from exc
    if not isinstance(key, ed25519.Ed25519PublicKey):
        raise UpdateError("RELEASE_PUBLIC_KEY_INVALID", "The release proof public key must be Ed25519.")
    return key.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")


def _assert_no_pre_staged_changes(repository_dir: Path) -> None:
    result = subprocess.run(
        ["git", "diff", "--cached", "--quiet"],
        cwd=str(repository_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode == 1:
        raise UpdateError("RELEASE_REPOSITORY_DIRTY", "The public checkout has pre-staged changes.")
    if result.returncode != 0:
        raise UpdateError("RELEASE_PROCESS_FAILED", "Could not inspect staged release changes.")


def _assert_no_unrelated_worktree_changes(repository_dir: Path) -> None:
    """Only copied release inputs may be dirty before split/sign operations."""
    status = _run(["git", "status", "--porcelain", "--untracked-files=normal"], repository_dir)
    allowed = {"gpt_agent.exe", "release_identity.json"}
    for line in status.splitlines():
        # Do not accept renames, deleted old parts, or arbitrary pre-existing
        # edits: splitting/committing would otherwise silently absorb them.
        if len(line) < 4 or line[3:] not in allowed or line[:2] not in {" M", "??"}:
            raise UpdateError("RELEASE_REPOSITORY_DIRTY", "Public checkout contains unrelated working changes.")


def _check_release_transport(repository_dir: Path) -> Path:
    origin = _run(["git", "remote", "get-url", "origin"], repository_dir)
    if origin != "git@github.com:TrustBreather/Backend-OS.git":
        raise UpdateError("RELEASE_REMOTE_INVALID", "Release origin must be the configured public GitHub SSH repository.")
    ssh_key = repository_dir / "deploy_ssh_key"
    if not ssh_key.is_file():
        raise UpdateError("RELEASE_PUSH_KEY_MISSING", "The deploy checkout is missing its SSH deploy key.")
    if not shutil.which("ssh") or not shutil.which("ssh-keygen"):
        raise UpdateError("RELEASE_SSH_UNAVAILABLE", "OpenSSH and ssh-keygen are required for verified publishing.")
    known_host = subprocess.run(
        ["ssh-keygen", "-F", "github.com"],
        capture_output=True, text=True, check=False,
    )
    if known_host.returncode != 0:
        raise UpdateError("RELEASE_SSH_HOST_UNTRUSTED", "github.com must exist in the operator's verified SSH known_hosts.")
    return ssh_key


def preflight_signed_release(
    repository_dir: Path,
    private_key_path: Path,
    public_key_path: Path,
    *,
    identity_path: Path | None = None,
) -> str:
    """Validate release authority and source identity without mutating files."""
    repository_dir = repository_dir.resolve()
    private_key_path = private_key_path.resolve()
    if not (repository_dir / ".git").is_dir():
        raise UpdateError("RELEASE_REPOSITORY_INVALID", "The public artifact directory is not a Git checkout.")
    if not (repository_dir / "split.py").is_file():
        raise UpdateError("RELEASE_SPLIT_MISSING", "The public artifact checkout is missing split.py.")
    if (
        private_key_path in (repository_dir, ROOT)
        or repository_dir in private_key_path.parents
        or ROOT in private_key_path.parents
    ):
        raise UpdateError(
            "RELEASE_PRIVATE_KEY_LOCATION",
            "The private signing key must stay outside both source and public repositories.",
        )
    _assert_no_pre_staged_changes(repository_dir)
    _assert_no_unrelated_worktree_changes(repository_dir)
    if _run(["git", "branch", "--show-current"], repository_dir) != "main":
        raise UpdateError("RELEASE_BRANCH_INVALID", "Only the main release branch may be published.")

    source = identity_path or (repository_dir / "release_identity.json")
    if source.name != "release_identity.json":
        raise UpdateError("RELEASE_IDENTITY_INVALID", "The source identity must be named release_identity.json.")
    identity = load_release_identity(source.parent)
    if identity["source_worktree_dirty"]:
        raise UpdateError("RELEASE_SOURCE_DIRTY", "Refusing to publish an artifact built from dirty source.")
    local_head = _run(["git", "rev-parse", "HEAD"], repository_dir).lower()
    if local_head != identity["public_base_commit"].lower():
        raise UpdateError("RELEASE_BASE_MISMATCH", "Local checkout HEAD does not match the build's public base commit.")
    try:
        base_sequence = int(_run(["git", "rev-list", "--count", "HEAD"], repository_dir))
    except ValueError as exc:
        raise UpdateError("RELEASE_BASE_INVALID", "Could not count the release base commits.") from exc
    if base_sequence != identity["public_base_revision"]:
        raise UpdateError("RELEASE_BASE_MISMATCH", "Public base release sequence differs from build identity.")

    _check_release_transport(repository_dir)
    derived_public = _public_key_from_private(private_key_path)
    configured_public = _read_public_key(public_key_path)
    if derived_public != configured_public:
        raise UpdateError("RELEASE_KEY_MISMATCH", "The supplied public key does not match the private signing key.")
    try:
        remote_head = public_head(repository_dir)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise UpdateError("RELEASE_PUBLIC_HEAD_UNAVAILABLE", "Cannot confirm public HTTPS main before publishing.") from exc
    if remote_head != local_head:
        raise UpdateError("RELEASE_PUBLIC_HEAD_MISMATCH", "Public main changed after the artifact's build identity was recorded.")
    return configured_public


def _stage_exact_release_files(
    repository_dir: Path,
    filenames: Iterable[str],
    removed_files: Iterable[str] = (),
) -> None:
    allowed = set(filenames) | set(removed_files)
    tracked_parts = set(
        filter(
            None,
            _run(["git", "ls-files", "--", ":(glob)gpt_agent.exe.part*"], repository_dir).splitlines(),
        )
    )
    for stale_name in sorted(name for name in tracked_parts if not (repository_dir / name).is_file()):
        _run(["git", "add", "-u", "--", stale_name], repository_dir)
        allowed.add(stale_name)
    for name in removed_files:
        if not (repository_dir / name).exists() and _run(
            ["git", "ls-files", "--", name], repository_dir
        ):
            _run(["git", "add", "-u", "--", name], repository_dir)
    for name in filenames:
        _run(["git", "add", "--", name], repository_dir)
    staged = set(filter(None, _run(["git", "diff", "--cached", "--name-only"], repository_dir).splitlines()))
    unexpected = sorted(staged - allowed)
    if unexpected:
        raise UpdateError("RELEASE_STAGE_INVALID", f"Unexpected staged files: {', '.join(unexpected)}")


def _commit_if_needed(repository_dir: Path) -> bool:
    result = subprocess.run(
        ["git", "diff", "--cached", "--quiet"],
        cwd=str(repository_dir),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode == 0:
        return False
    if result.returncode != 1:
        raise UpdateError("RELEASE_PROCESS_FAILED", "Could not inspect staged release changes.")
    _run(["git", "commit", "-m", "update"], repository_dir)
    return True


def _verify_precommit_provenance(repository_dir: Path, manifest, signed_payload: dict) -> None:
    """Reject a signed release that drifted from its build identity before committing."""
    identity = load_release_identity(repository_dir)
    head = _run(["git", "rev-parse", "HEAD"], repository_dir).lower()
    try:
        base_sequence = int(_run(["git", "rev-list", "--count", "HEAD"], repository_dir))
        on_disk = json.loads((repository_dir / "manifest.json").read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise UpdateError("RELEASE_PROVENANCE_MISMATCH", "Cannot confirm signed manifest provenance before commit.") from exc
    if (
        identity["source_worktree_dirty"]
        or head != identity["public_base_commit"].lower()
        or base_sequence != identity["public_base_revision"]
        or manifest.base != head
        or manifest.origin != identity["source_commit"].lower()
        or manifest.sequence != base_sequence + 1
        or manifest.sequence != identity["release_number"]
        or on_disk != signed_payload
    ):
        raise UpdateError(
            "RELEASE_PROVENANCE_MISMATCH",
            "Signed manifest does not match the build identity and current release base.",
        )


def publish_signed_release(
    repository_dir: Path,
    private_key_path: Path,
    public_key_path: Path,
    *,
    track: str = "stable",
    floor: int | None = None,
) -> dict:
    """Split, sign, verify, commit and push one public signed release."""
    validate_release_track(track)
    repository_dir = repository_dir.resolve()
    configured_public_key = preflight_signed_release(repository_dir, private_key_path, public_key_path)
    if not (repository_dir / "gpt_agent.exe").is_file():
        raise UpdateError("RELEASE_ARTIFACT_MISSING", "The copied gpt_agent.exe is missing.")

    _run([sys.executable, str(repository_dir / "split.py")], repository_dir)
    signed_payload = sign_repository_manifest(repository_dir, private_key_path, track, floor)
    public_keys = (configured_public_key,)
    local_identity = verify_local(repository_dir, public_keys)
    local_manifest = load_release_manifest(repository_dir, public_keys=public_keys, require_proof=True)
    _verify_precommit_provenance(repository_dir, local_manifest, signed_payload)

    identity_path = repository_dir / "release_identity.json"
    if identity_path.is_file():
        identity_path.unlink()
    filenames = ["manifest.json"] + [
        segment["name"] for segment in signed_payload["segments"]
    ]
    _stage_exact_release_files(repository_dir, filenames, removed_files=("release_identity.json",))
    committed = _commit_if_needed(repository_dir)
    # Reject signed provenance that does not describe the committed snapshot
    # before attempting a network push.  Post-push checks cannot undo a push.
    verify_local_release_commit(repository_dir, local_manifest)

    ssh_key = repository_dir / "deploy_ssh_key"
    push_env = dict(os.environ)
    push_env["GIT_SSH_COMMAND"] = f'ssh -i "{ssh_key}" -o StrictHostKeyChecking=yes -o BatchMode=yes'
    _run(["git", "push", "origin", "main"], repository_dir, push_env)
    verify_remote(repository_dir, local_identity, local_manifest, public_keys)
    verify_public_head(repository_dir, local_manifest)
    return {
        "status": "PUBLISHED",
        "committed": committed,
        "digest": signed_payload["image"]["digest"],
        "sequence": signed_payload["sequence"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Publish one signed BackendOS artifact release.")
    parser.add_argument("--repo-dir", type=Path, required=True)
    parser.add_argument("--private-key", type=Path, required=True)
    parser.add_argument("--public-key", type=Path, required=True)
    parser.add_argument("--track", default="stable")
    parser.add_argument("--floor", type=int)
    parser.add_argument("--preflight-only", action="store_true", help="Verify release inputs before copying any artifact files.")
    parser.add_argument("--release-identity", type=Path, help="Build-local identity for preflight before copying the EXE.")
    args = parser.parse_args()
    try:
        validate_release_track(args.track)
        if args.preflight_only:
            preflight_signed_release(
                args.repo_dir, args.private_key, args.public_key,
                identity_path=args.release_identity,
            )
            print("[OK] Signed release preflight passed without changing the public checkout.")
            return 0
        result = publish_signed_release(
            args.repo_dir,
            args.private_key,
            args.public_key,
            track=args.track,
            floor=args.floor,
        )
        print(f"[OK] Published signed release {result['sequence']} ({result['digest']})")
        return 0
    except (OSError, UpdateError, ValueError) as exc:
        print(f"[ERROR] {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
