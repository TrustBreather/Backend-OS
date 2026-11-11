"""Common manifest and file-enumeration helpers for executable sidecars.

The production artifact contains executable sidecar images, not source trees.
This module deliberately excludes its own manifest from the hashed inventory so
the manifest can describe the artifact it belongs to without a circular hash.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Iterable


EXECUTABLE_ARTIFACT_SCHEMA_VERSION = 1
MANIFEST_NAME = "bundle_manifest.json"


def iter_artifact_files(root: Path | str) -> Iterable[Path]:
    """Yield every release artifact file except the self-describing manifest."""

    base = Path(root).resolve()
    if not base.is_dir():
        return
    for candidate in sorted(base.rglob("*")):
        if candidate.is_file() and candidate.relative_to(base).as_posix() != MANIFEST_NAME:
            yield candidate


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def executable_bundle_manifest(
    root: Path | str,
    *,
    package: str,
    executable: str,
    metadata: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build a content-addressed manifest for a materialized executable image."""

    base = Path(root).resolve()
    executable_path = base / executable
    if not executable_path.is_file():
        raise RuntimeError(f"Executable sidecar is missing: {executable_path}")

    files = tuple(iter_artifact_files(base))
    digest = hashlib.sha256()
    total_bytes = 0
    entries: list[dict[str, object]] = []
    for candidate in files:
        relative = candidate.relative_to(base).as_posix()
        file_hash, file_bytes = _sha256_file(candidate)
        total_bytes += file_bytes
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(file_bytes).encode("ascii"))
        digest.update(b"\0")
        digest.update(file_hash.encode("ascii"))
        digest.update(b"\n")
        entries.append({"path": relative, "bytes": file_bytes, "sha256": file_hash})

    manifest: dict[str, object] = {
        "schema_version": EXECUTABLE_ARTIFACT_SCHEMA_VERSION,
        "artifact_kind": "executable-sidecar",
        "package": package,
        "executable": executable,
        "file_count": len(files),
        "total_bytes": total_bytes,
        "tree_sha256": digest.hexdigest(),
        "files": entries,
    }
    if metadata:
        manifest.update(metadata)
    return manifest


def write_executable_bundle_manifest(
    root: Path | str,
    *,
    package: str,
    executable: str,
    metadata: dict[str, object] | None = None,
) -> Path:
    base = Path(root).resolve()
    target = base / MANIFEST_NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            executable_bundle_manifest(
                base,
                package=package,
                executable=executable,
                metadata=metadata,
            ),
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return target


def verify_executable_bundle_manifest(root: Path | str, expected: dict[str, object]) -> bool:
    """Recompute the artifact identity and compare it to the embedded marker."""

    try:
        base = Path(root).resolve()
        actual = executable_bundle_manifest(
            base,
            package=str(expected["package"]),
            executable=str(expected["executable"]),
            metadata={
                key: value
                for key, value in expected.items()
                if key
                not in {
                    "schema_version",
                    "artifact_kind",
                    "package",
                    "executable",
                    "file_count",
                    "total_bytes",
                    "tree_sha256",
                    "files",
                }
            },
        )
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return False
    return actual == expected


__all__ = [
    "EXECUTABLE_ARTIFACT_SCHEMA_VERSION",
    "MANIFEST_NAME",
    "executable_bundle_manifest",
    "iter_artifact_files",
    "verify_executable_bundle_manifest",
    "write_executable_bundle_manifest",
]
