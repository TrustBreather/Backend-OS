"""Build and lazy-load the one-EXE sidecar payload.

The payload is intentionally a Python module, not PyInstaller ``datas``. The
module lives in the PYZ archive, so the bootloader does not extract Electron
or MCP Scanner before BackendOS has passed its license gate. Runtime code
decodes/extracts it once into managed folders beside the EXE.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import zipfile

from utils.electron_bundle_contract import (
    bundle_manifest as electron_bundle_manifest,
    iter_runtime_files as iter_electron_runtime_files,
    validate_electron_source,
)
from utils.mcp_scanner_bundle_contract import (
    SCANNER_RUNTIME_NODE,
    bundle_manifest as scanner_bundle_manifest,
    iter_runtime_files as iter_scanner_runtime_files,
    validate_scanner_source,
)


PAYLOAD_MODULE_NAME = "managed_sidecar_payload"
PAYLOAD_SCHEMA_VERSION = 1
PAYLOAD_CHUNK_BYTES = 1024 * 1024


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(PAYLOAD_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _zip_entry_name(root: Path, path: Path, prefix: str, node: Path | None = None) -> str:
    if node is not None and path.resolve() == node.resolve():
        relative = SCANNER_RUNTIME_NODE
    else:
        relative = path.relative_to(root)
    return f"{prefix}/{relative.as_posix()}"


def build_sidecar_payload_archive(
    electron_source: Path,
    scanner_source: Path,
    node_runtime: Path,
    archive_path: Path,
) -> dict[str, object]:
    """Create a deterministic uncompressed archive for the generated module."""

    electron_files = tuple(validate_electron_source(electron_source))
    scanner_files = tuple(validate_scanner_source(scanner_source, node_runtime))
    electron_manifest = electron_bundle_manifest(electron_source)
    scanner_manifest = scanner_bundle_manifest(scanner_source, node_runtime)
    archive_path.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(
            "external_electron/bundle_manifest.json",
            json.dumps(electron_manifest, indent=2, sort_keys=True) + "\n",
        )
        for path in electron_files:
            archive.write(path, _zip_entry_name(electron_source, path, "external_electron"))
        archive.writestr(
            "MCP-Scanner/bundle_manifest.json",
            json.dumps(scanner_manifest, indent=2, sort_keys=True) + "\n",
        )
        for path in scanner_files:
            archive.write(path, _zip_entry_name(scanner_source, path, "MCP-Scanner", node_runtime))

    digest = _sha256_file(archive_path)
    return {
        "schema_version": PAYLOAD_SCHEMA_VERSION,
        "sha256": digest,
        "bytes": archive_path.stat().st_size,
        "electron_tree_sha256": electron_manifest["tree_sha256"],
        "scanner_tree_sha256": scanner_manifest["tree_sha256"],
    }


def write_payload_module(archive_path: Path, module_path: Path) -> dict[str, object]:
    """Generate a lazy Python module containing the archive as base85 chunks."""

    metadata = {
        "schema_version": PAYLOAD_SCHEMA_VERSION,
        "sha256": _sha256_file(archive_path),
        "bytes": archive_path.stat().st_size,
    }
    chunks: list[str] = []
    with archive_path.open("rb") as stream:
        while True:
            raw = stream.read(PAYLOAD_CHUNK_BYTES)
            if not raw:
                break
            chunks.append(base64.b85encode(raw).decode("ascii"))
    module_path.parent.mkdir(parents=True, exist_ok=True)
    with module_path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write('"""Generated lazy managed sidecar payload; do not edit."""\n\n')
        stream.write("import base64\n\n")
        stream.write(f"PAYLOAD_SCHEMA_VERSION = {PAYLOAD_SCHEMA_VERSION}\n")
        stream.write(f"PAYLOAD_SHA256 = {metadata['sha256']!r}\n")
        stream.write("PAYLOAD_CHUNKS = (\n")
        for chunk in chunks:
            stream.write(f"    {chunk!r},\n")
        stream.write(")\n\n")
        stream.write("def iter_payload_chunks():\n")
        stream.write("    for chunk in PAYLOAD_CHUNKS:\n")
        stream.write("        yield base64.b85decode(chunk)\n\n")
        stream.write("def payload_bytes():\n")
        stream.write("    return b''.join(iter_payload_chunks())\n")
    return metadata


__all__ = [
    "PAYLOAD_CHUNK_BYTES",
    "PAYLOAD_MODULE_NAME",
    "PAYLOAD_SCHEMA_VERSION",
    "build_sidecar_payload_archive",
    "write_payload_module",
]
