#!/usr/bin/env python3
"""Split gpt_agent.exe into 23 MiB parts and generate a signed v2 release manifest.

Supports:
- Splitting gpt_agent.exe into chunks (.part001, .part002, ...)
- Atomic part generation and stale part cleanup
- Reading release identity from release_identity.json or Git repository
- Locating Ed25519 signing key (--private-key, env BACKENDOS_PROOF_PRIVATE_KEY,
  or standard repo paths)
- Generating canonical Signed Manifest v2 (format: "backendos-artifact-v2", proof, etc.)
  with legacy v1 mirror fields for complete backwards compatibility
- Verifying the signature against public key if available
- Fallback to v1 unsigned manifest with clear warning if signing key is unavailable
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


MANIFEST_FORMAT_V2 = "backendos-artifact-v2"
RELEASE_PROOF_DOMAIN = b"BACKENDOS_RELEASE_MANIFEST_V2\0"
EXPECTED_EXECUTABLE_NAME = "gpt_agent.exe"
DEFAULT_CHUNK_SIZE_MIB = 23
DEFAULT_PUBLIC_REMOTE_URL = "https://github.com/TrustBreather/Backend-OS.git"

WELL_KNOWN_PRIVATE_KEY_PATHS = [
    Path(r"C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated\tools\license\license_private_key.pem"),
    Path(r"C:\Users\NCO\OneDrive\Desktop\backend-mcp\backend-os-kernel\license_private_key.pem"),
    Path(r"tools\license\license_private_key.pem"),
    Path(r"license_private_key.pem"),
]

WELL_KNOWN_PUBLIC_KEY_PATHS = [
    Path(r"C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated\license_public_key.pem"),
    Path(r"C:\Users\NCO\OneDrive\Desktop\backend-mcp\backend-os-kernel\license_public_key.pem"),
    Path(r"license_public_key.pem"),
]


def sha256_file(filepath: Path | str) -> str:
    digest = hashlib.sha256()
    with open(filepath, "rb") as handle:
        for byte_block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(byte_block)
    return digest.hexdigest().upper()


def _git_output(args: list[str], cwd: Path | None = None) -> str:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(cwd or Path.cwd()),
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except Exception:
        return ""


def find_private_key(explicit_path: Path | None = None) -> Path | None:
    if explicit_path and explicit_path.is_file():
        return explicit_path.resolve()

    env_val = os.environ.get("BACKENDOS_PROOF_PRIVATE_KEY")
    if env_val:
        env_path = Path(env_val).expanduser()
        if env_path.is_file():
            return env_path.resolve()

    cwd = Path.cwd()
    for candidate in WELL_KNOWN_PRIVATE_KEY_PATHS:
        candidate_resolved = (cwd / candidate).resolve() if not candidate.is_absolute() else candidate
        if candidate_resolved.is_file():
            return candidate_resolved

    for parent in [cwd, *cwd.parents]:
        p = parent / "license_private_key.pem"
        if p.is_file():
            return p.resolve()
        p2 = parent / "tools" / "license" / "license_private_key.pem"
        if p2.is_file():
            return p2.resolve()

    return None


def find_public_key(explicit_path: Path | None = None) -> Path | None:
    if explicit_path and explicit_path.is_file():
        return explicit_path.resolve()

    cwd = Path.cwd()
    for candidate in WELL_KNOWN_PUBLIC_KEY_PATHS:
        candidate_resolved = (cwd / candidate).resolve() if not candidate.is_absolute() else candidate
        if candidate_resolved.is_file():
            return candidate_resolved

    for parent in [cwd, *cwd.parents]:
        p = parent / "license_public_key.pem"
        if p.is_file():
            return p.resolve()

    return None


def resolve_release_metadata(repo_dir: Path, identity_path: Path | None = None) -> dict:
    identity_file = identity_path or (repo_dir / "release_identity.json")
    identity_data = {}
    if identity_file.is_file():
        try:
            identity_data = json.loads(identity_file.read_text(encoding="utf-8"))
        except Exception:
            identity_data = {}

    git_head = _git_output(["rev-parse", "HEAD"], cwd=repo_dir).lower()
    git_rev_count_str = _git_output(["rev-list", "--count", "HEAD"], cwd=repo_dir)
    git_rev_count = int(git_rev_count_str) if git_rev_count_str.isdigit() else 0

    sequence = identity_data.get("release_number")
    if not isinstance(sequence, int) or sequence < 1:
        sequence = git_rev_count + 1 if git_rev_count > 0 else 1

    base = git_head or str(identity_data.get("public_base_commit", "")).lower()
    origin = str(identity_data.get("source_commit", "")).lower() or base or ("0" * 40)
    remote_url = identity_data.get("public_remote_url") or DEFAULT_PUBLIC_REMOTE_URL

    return {
        "sequence": sequence,
        "base": base,
        "origin": origin,
        "remote_url": remote_url,
        "identity_file": identity_file,
    }


def canonical_manifest_bytes(payload: dict) -> bytes:
    unsigned = {key: value for key, value in payload.items() if key != "proof"}
    return RELEASE_PROOF_DOMAIN + json.dumps(
        unsigned,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def sign_manifest(
    unsigned_payload: dict,
    private_key_path: Path,
    public_key_path: Path | None = None,
) -> dict:
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError as exc:
        raise RuntimeError("Python package 'cryptography' is required to sign release manifests.") from exc

    private_pem = private_key_path.read_bytes()
    private_key = serialization.load_pem_private_key(private_pem, password=None)
    if not isinstance(private_key, ed25519.Ed25519PrivateKey):
        raise ValueError(f"Private signing key {private_key_path} is not an Ed25519 key.")

    canonical = canonical_manifest_bytes(unsigned_payload)
    signature = private_key.sign(canonical)

    if public_key_path and public_key_path.is_file():
        try:
            pub_pem = public_key_path.read_bytes()
            pub_key = serialization.load_pem_public_key(pub_pem)
            if isinstance(pub_key, ed25519.Ed25519PublicKey):
                pub_key.verify(signature, canonical)
        except Exception as exc:
            raise ValueError(f"Self-verification against public key {public_key_path} failed: {exc}") from exc

    signed = dict(unsigned_payload)
    signed["proof"] = {"data": base64.b64encode(signature).decode("ascii")}
    return signed


def main() -> int:
    parser = argparse.ArgumentParser(description="Split gpt_agent.exe and generate signed v2 manifest.")
    parser.add_argument("--file", default=EXPECTED_EXECUTABLE_NAME, help="Path to executable (default: gpt_agent.exe)")
    parser.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE_MIB, help="Chunk size in MiB (default: 23)")
    parser.add_argument("--private-key", type=Path, help="Path to Ed25519 private signing key")
    parser.add_argument("--public-key", type=Path, help="Path to Ed25519 public key for verification")
    parser.add_argument("--identity", type=Path, help="Path to release_identity.json")
    parser.add_argument("--track", default="stable", help="Release track (default: stable)")
    parser.add_argument("--floor", type=int, help="Upgrade floor (default: 1)")
    parser.add_argument("--no-sign", action="store_true", help="Skip cryptographic signing (legacy v1 manifest)")

    args = parser.parse_args()

    file_path = Path(args.file)
    if not file_path.is_file():
        print(f"[ERROR] Executable not found: {file_path}")
        return 1

    chunk_size_mib = args.chunk_size
    chunk_size_bytes = chunk_size_mib * 1024 * 1024

    original_bytes = file_path.stat().st_size
    print(f"Calculating SHA-256 for {file_path.name} ({original_bytes:,} bytes)...")
    original_sha256 = sha256_file(file_path)
    print(f"Executable SHA-256: {original_sha256}")

    chunks_info = []
    repo_dir = Path.cwd()
    staging_dir = Path(tempfile.mkdtemp(prefix=".split-staging-", dir=str(repo_dir)))

    try:
        with open(file_path, "rb") as input_file:
            chunk_index = 1
            while True:
                chunk_data = input_file.read(chunk_size_bytes)
                if not chunk_data:
                    break

                chunk_filename = f"{file_path.name}.part{chunk_index:03d}"
                staged_path = staging_dir / chunk_filename
                with open(staged_path, "wb") as chunk_file:
                    chunk_file.write(chunk_data)

                chunk_sha256 = sha256_file(staged_path)
                chunks_info.append({
                    "file": chunk_filename,
                    "bytes": len(chunk_data),
                    "sha256": chunk_sha256,
                })
                chunk_index += 1

        expected_names = {item["file"] for item in chunks_info}
        stale_pattern = re.compile(rf"^{re.escape(file_path.name)}\.part[0-9]{{3,}}$", re.IGNORECASE)
        for existing in repo_dir.iterdir():
            if existing.is_file() and stale_pattern.fullmatch(existing.name) and existing.name not in expected_names:
                existing.unlink()

        for chunk in chunks_info:
            target = repo_dir / chunk["file"]
            shutil.move(str(staging_dir / chunk["file"]), str(target))

    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)

    print(f"[OK] Split completed: {len(chunks_info)} chunks created.")

    # Release metadata resolution
    metadata = resolve_release_metadata(repo_dir, args.identity)
    sequence = metadata["sequence"]
    base = metadata["base"]
    origin = metadata["origin"]
    floor = 1 if args.floor is None else args.floor

    # Private key search
    private_key_path = None if args.no_sign else find_private_key(args.private_key)
    public_key_path = find_public_key(args.public_key)

    if private_key_path and private_key_path.is_file() and not args.no_sign:
        print(f"Signing manifest with Ed25519 key: {private_key_path}...")
        unsigned_manifest = {
            "format": MANIFEST_FORMAT_V2,
            "origin": origin,
            "base": base,
            "sequence": sequence,
            "track": args.track,
            "floor": floor,
            "image": {
                "name": file_path.name,
                "bytes": original_bytes,
                "digest": original_sha256,
            },
            "segments": [
                {
                    "name": chunk["file"],
                    "bytes": chunk["bytes"],
                    "digest": chunk["sha256"],
                }
                for chunk in chunks_info
            ],
            "original_file": file_path.name,
            "original_bytes": original_bytes,
            "original_sha256": original_sha256,
            "chunk_size_mib": chunk_size_mib,
            "chunk_count": len(chunks_info),
            "chunks": chunks_info,
        }
        manifest_payload = sign_manifest(unsigned_manifest, private_key_path, public_key_path)
        print(f"[OK] Signed v2 manifest created (Release {sequence}, floor {floor}, track {args.track}).")
    else:
        if not args.no_sign:
            print("[WARNING] No Ed25519 private signing key found!")
            print("[WARNING] Generating legacy v1 unsigned manifest. Packaged clients with REQUIRE_PROOF=True will reject updates!")
        manifest_payload = {
            "original_file": file_path.name,
            "original_bytes": original_bytes,
            "original_sha256": original_sha256,
            "chunk_size_mib": chunk_size_mib,
            "chunk_count": len(chunks_info),
            "chunks": chunks_info,
        }

    manifest_temp = repo_dir / "manifest.json.tmp"
    with open(manifest_temp, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(manifest_payload, handle, indent=4)
        handle.write("\n")
    manifest_final = repo_dir / "manifest.json"
    manifest_temp.replace(manifest_final)
    print(f"[OK] Wrote {manifest_final.name}")

    # Synchronize release_identity.json if present or relevant
    identity_target = metadata["identity_file"]
    try:
        updated_identity = {
            "format": "backendos-release-identity-v1",
            "release_number": sequence,
            "public_base_revision": sequence - 1,
            "public_base_commit": base,
            "public_remote_url": metadata["remote_url"],
            "source_commit": origin,
            "source_worktree_dirty": False,
        }
        identity_temp = identity_target.with_name(f".{identity_target.name}.tmp")
        identity_temp.write_text(json.dumps(updated_identity, indent=2) + "\n", encoding="utf-8")
        identity_temp.replace(identity_target)
        print(f"[OK] Updated {identity_target.name} (Release {sequence})")
    except Exception as exc:
        print(f"[INFO] Could not update {identity_target.name}: {exc}")

    print("\n[SUCCESS] Release preparation completed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
