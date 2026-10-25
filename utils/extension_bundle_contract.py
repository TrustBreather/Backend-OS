"""Validate local resources referenced by a packaged Chrome Extension.

The extension is copied into the BackendOS EXE as a pre-built directory. A
manifest can therefore remain syntactically valid while pointing at files
that were dropped by an earlier packaging step. Keep this check independent
of PyInstaller so both the build spec and focused regression tests can use the
same contract.
"""

from __future__ import annotations

import json
import hashlib
import os
import re
from pathlib import Path
from typing import Any


_RESOURCE_SUFFIXES = (
    ".css",
    ".gif",
    ".html",
    ".ico",
    ".jpeg",
    ".jpg",
    ".js",
    ".json",
    ".png",
    ".svg",
    ".wasm",
    ".webm",
    ".woff",
    ".woff2",
    ".zip",
    ".mp4",
)
_ASSET_REFERENCE_RE = re.compile(r"assets/[^\s\"'`<>]+")
_TRAILING_REFERENCE_PUNCTUATION = ".,;:)]}"
_SOURCE_SCAN_SUFFIXES = {".css", ".html", ".js"}
_IGNORED_SCAN_DIRS = {
    ".codegraph",
    ".git",
    "__pycache__",
    "dist",
    "dist_armored",
    "dist_armored_src",
    "node_modules",
    "target",
}


def _looks_like_local_resource(value: str) -> bool:
    """Return whether a manifest string may name a local bundle resource."""

    normalized = value.replace("\\", "/")
    if not normalized or normalized.startswith(("http:", "https:", "data:", "chrome:")):
        return False
    if normalized.startswith(("#", "//")):
        return False
    return "/" in normalized or normalized.lower().endswith(_RESOURCE_SUFFIXES)


def _add_reference(references: dict[str, str], value: str, source: str) -> None:
    normalized = value.replace("\\", "/").lstrip("./")
    if _looks_like_local_resource(normalized):
        references.setdefault(normalized, source)


def _collect_manifest_references(value: Any, source: str, references: dict[str, str]) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            _collect_manifest_references(child, f"{source}.{key}", references)
        return
    if isinstance(value, list):
        for index, child in enumerate(value):
            _collect_manifest_references(child, f"{source}[{index}]", references)
        return
    if isinstance(value, str):
        _add_reference(references, value, source)


def _collect_source_asset_references(
    extension_root: Path, references: dict[str, str]
) -> list[str]:
    read_errors: list[str] = []
    for directory, child_dirs, filenames in os.walk(extension_root):
        child_dirs[:] = [name for name in child_dirs if name not in _IGNORED_SCAN_DIRS]
        for filename in filenames:
            source_file = Path(directory) / filename
            if source_file.suffix.lower() not in _SOURCE_SCAN_SUFFIXES:
                continue
            try:
                text = source_file.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as exc:
                read_errors.append(f"{source_file}: could not read source ({exc})")
                continue
            for match in _ASSET_REFERENCE_RE.finditer(text):
                reference = match.group(0).rstrip(_TRAILING_REFERENCE_PUNCTUATION)
                # Obfuscation may split a path into fragments such as
                # ``"assets/gen" + ...``. Only a complete literal resource path
                # is evidence of a missing file; manifest paths remain checked
                # independently above.
                if not reference.lower().endswith(_RESOURCE_SUFFIXES):
                    continue
                _add_reference(references, reference, str(source_file))
    return read_errors


def find_missing_extension_references(extension_root: Path | str) -> list[str]:
    """Return missing local resources and unreadable files in an extension tree.

    The result is empty only when the tree, its manifest, all local resources
    named by the manifest, and all explicit ``assets/...`` references in the
    UI/runtime source are present.
    """

    root = Path(extension_root)
    if not root.is_dir():
        return [f"extension bundle directory is missing: {root}"]

    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        return [f"manifest.json is missing from extension bundle: {manifest_path}"]

    references: dict[str, str] = {}
    errors: list[str] = []
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return [f"manifest.json could not be parsed: {exc}"]

    _collect_manifest_references(manifest, "manifest", references)
    errors.extend(_collect_source_asset_references(root, references))

    for relative_path, source in sorted(references.items()):
        candidate = root / Path(relative_path)
        if not candidate.is_file():
            errors.append(f"{source} references missing bundle file: {relative_path}")
    return sorted(set(errors))


def find_tree_differences(source_root: Path | str, bundle_root: Path | str) -> list[str]:
    """Return source files missing or changed in a packaged asset tree."""

    source = Path(source_root)
    bundle = Path(bundle_root)
    if not source.is_dir():
        return [f"asset source directory is missing: {source}"]
    if not bundle.is_dir():
        return [f"asset bundle directory is missing: {bundle}"]

    differences: list[str] = []
    for source_file in sorted(path for path in source.rglob("*") if path.is_file()):
        relative_path = source_file.relative_to(source)
        bundle_file = bundle / relative_path
        if not bundle_file.is_file():
            differences.append(f"missing asset file: {relative_path.as_posix()}")
            continue
        if source_file.stat().st_size != bundle_file.stat().st_size:
            differences.append(f"asset size mismatch: {relative_path.as_posix()}")
            continue
        source_hash = hashlib.sha256(source_file.read_bytes()).digest()
        bundle_hash = hashlib.sha256(bundle_file.read_bytes()).digest()
        if source_hash != bundle_hash:
            differences.append(f"asset content mismatch: {relative_path.as_posix()}")
    return differences
