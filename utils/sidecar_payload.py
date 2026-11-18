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
    validate_electron_source,
)
from utils.mcp_scanner_bundle_contract import (
    SCANNER_RUNTIME_NODE,
    bundle_manifest as scanner_bundle_manifest,
    validate_scanner_source,
)
from utils.managed_sidecar_bundle import (
    iter_artifact_files,
    verify_executable_bundle_manifest,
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
    """Create a compressed archive for the generated module."""

    electron_files = tuple(validate_electron_source(electron_source))
    scanner_files = tuple(validate_scanner_source(scanner_source, node_runtime))
    electron_manifest = electron_bundle_manifest(electron_source)
    scanner_manifest = scanner_bundle_manifest(scanner_source, node_runtime)
    archive_path.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(
        archive_path,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=6,
    ) as archive:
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


def build_executable_sidecar_payload_archive(
    electron_bundle: Path,
    scanner_bundle: Path,
    archive_path: Path,
) -> dict[str, object]:
    """Archive already-built executable sidecar images for lazy extraction.

    This path is intentionally separate from ``build_sidecar_payload_archive``:
    source-tree validation remains useful for build inputs, while production
    payloads must contain only the final executable images and their runtime
    resources.
    """

    electron_bundle = Path(electron_bundle).resolve()
    scanner_bundle = Path(scanner_bundle).resolve()
    manifests: dict[str, dict[str, object]] = {}
    for name, root in (("external_electron", electron_bundle), ("MCP-Scanner", scanner_bundle)):
        marker = root / "bundle_manifest.json"
        try:
            payload = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Executable sidecar manifest is invalid: {marker}") from exc
        if not isinstance(payload, dict) or payload.get("artifact_kind") != "executable-sidecar":
            raise RuntimeError(f"Executable sidecar manifest is not an executable artifact: {marker}")
        if not verify_executable_bundle_manifest(root, payload):
            raise RuntimeError(f"Executable sidecar manifest does not match its files: {root}")
        manifests[name] = payload

    archive_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(
        archive_path,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=6,
    ) as archive:
        for name, root in (("external_electron", electron_bundle), ("MCP-Scanner", scanner_bundle)):
            archive.writestr(
                f"{name}/bundle_manifest.json",
                json.dumps(manifests[name], indent=2, sort_keys=True) + "\n",
            )
            for path in iter_artifact_files(root):
                archive.write(path, f"{name}/{path.relative_to(root).as_posix()}")

    digest = _sha256_file(archive_path)
    return {
        "schema_version": PAYLOAD_SCHEMA_VERSION,
        "sha256": digest,
        "bytes": archive_path.stat().st_size,
        "electron_tree_sha256": manifests["external_electron"].get("tree_sha256"),
        "scanner_tree_sha256": manifests["MCP-Scanner"].get("tree_sha256"),
    }


def write_payload_module(
    archive_path: Path,
    module_path: Path,
    metadata: dict[str, object] | None = None,
) -> dict[str, object]:
    """Generate a lazy Python module containing the archive as base85 chunks."""

    file_sha = _sha256_file(archive_path)
    meta = {
        "schema_version": PAYLOAD_SCHEMA_VERSION,
        "sha256": file_sha,
        "bytes": archive_path.stat().st_size,
    }
    if metadata:
        meta.update(metadata)
        meta["sha256"] = file_sha

    chunks: list[str] = []
    with archive_path.open("rb") as stream:
        while True:
            raw = stream.read(PAYLOAD_CHUNK_BYTES)
            if not raw:
                break
            chunks.append(base64.b85encode(raw).decode("ascii"))
    module_path.parent.mkdir(parents=True, exist_ok=True)
    electron_tree = str(meta.get("electron_tree_sha256", "") or "").lower()
    scanner_tree = str(meta.get("scanner_tree_sha256", "") or "").lower()
    with module_path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write('"""Generated lazy managed sidecar payload; do not edit."""\n\n')
        stream.write("import base64\n\n")
        stream.write(f"PAYLOAD_SCHEMA_VERSION = {PAYLOAD_SCHEMA_VERSION}\n")
        stream.write(f"PAYLOAD_SHA256 = {meta['sha256']!r}\n")
        stream.write(f"ELECTRON_TREE_SHA256 = {electron_tree!r}\n")
        stream.write(f"SCANNER_TREE_SHA256 = {scanner_tree!r}\n")
        stream.write("PAYLOAD_CHUNKS = (\n")
        for chunk in chunks:
            stream.write(f"    {chunk!r},\n")
        stream.write(")\n\n")
        stream.write("def iter_payload_chunks():\n")
        stream.write("    for chunk in PAYLOAD_CHUNKS:\n")
        stream.write("        yield base64.b85decode(chunk)\n\n")
        stream.write("def payload_bytes():\n")
        stream.write("    return b''.join(iter_payload_chunks())\n")
    return meta


__all__ = [
    "PAYLOAD_CHUNK_BYTES",
    "PAYLOAD_MODULE_NAME",
    "PAYLOAD_SCHEMA_VERSION",
    "build_sidecar_payload_archive",
    "build_executable_sidecar_payload_archive",
    "write_payload_module",
]
