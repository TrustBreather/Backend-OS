"""Build-time contract for the Electron provider release folder.

The Electron host is shipped beside ``gpt_agent.exe`` and reused across
launches. Keep the allowlist here so the build cannot silently fall back to a
source-workspace path or ship development state.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Iterable

from utils.managed_sidecar_bundle import (
    executable_bundle_manifest,
    iter_artifact_files,
    verify_executable_bundle_manifest,
)


ELECTRON_SOURCE_ENV = "BACKENDOS_ELECTRON_SOURCE"
DEFAULT_ELECTRON_SOURCE = Path(
    r"C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron"
)
ELECTRON_BUNDLE_MANIFEST = "bundle_manifest.json"
ELECTRON_EXECUTABLE = "BackendOS-Electron.exe"
ELECTRON_EXECUTABLE_PACKAGE = "backendos-external-electron-executable"
ELECTRON_VENDOR_VERSION = "6.1.17"
ELECTRON_VENDOR_ROOT = (
    Path("third_party") / "codex-chatgpt-web" / ELECTRON_VENDOR_VERSION / "full"
)
ELECTRON_VENDOR_RUNTIME_DIRECTORIES = (
    ELECTRON_VENDOR_ROOT / "dist" / "runtime",
    ELECTRON_VENDOR_ROOT / "launcher" / "dist",
    ELECTRON_VENDOR_ROOT / "launcher" / "electron",
)

# These files are referenced by the Electron shell through paths relative to
# ``src`` (for example ``../asset/...``). Keep them explicit so a missing
# branded asset fails the source validation instead of producing a package
# whose UI silently loses its artwork.
ELECTRON_SHELL_ASSET_FILES = (
    Path("asset") / "trustbreather-special-background.png",
    Path("asset") / "trustbreather-special-background.webp",
    Path("asset") / "trustbreather-special-icon.png",
    Path("asset") / "trustbreather-special-logo-dark.png",
    Path("asset") / "trustbreather-special-logo.png",
    Path("asset") / "teal" / "trustbreather-background.png.png",
    Path("asset") / "teal" / "trustbreather-icon.png.png",
    Path("asset") / "teal" / "trustbreather-logo.png.png",
)

# These are deliberately runtime-only paths.  In particular, do not bundle
# the Electron repository metadata, tests, scratch files, or the older vendor
# snapshot that is not selected by the production config default.
RUNTIME_DIRECTORIES = (
    Path("src"),
    Path("asset"),
    Path("runtime_assets"),
    *ELECTRON_VENDOR_RUNTIME_DIRECTORIES,
    Path("node_modules") / "electron",
    Path("node_modules") / "kimetra",
)
RUNTIME_FILES = (
    Path("package.json"),
)
REQUIRED_FILES = (
    Path("package.json"),
    Path("package-lock.json"),
    Path("src") / "main.js",
    Path("src") / "config.js",
    *ELECTRON_SHELL_ASSET_FILES,
    Path("runtime_assets") / "providers" / "chrome-extension-0f36d587" / "snapshot.json",
    Path("node_modules") / "electron" / "dist" / "electron.exe",
    Path("node_modules") / "electron" / "path.txt",
    Path("node_modules") / "kimetra" / "src" / "kimetra.js",
    ELECTRON_VENDOR_ROOT / "launcher" / "dist" / "index.html",
    ELECTRON_VENDOR_ROOT / "launcher" / "electron" / "preload.cjs",
    ELECTRON_VENDOR_ROOT / "launcher" / "electron" / "browser-host.cjs",
    ELECTRON_VENDOR_ROOT / "launcher" / "electron" / "control-server.cjs",
    ELECTRON_VENDOR_ROOT / "launcher" / "electron" / "runtime-supervisor.cjs",
    ELECTRON_VENDOR_ROOT / "launcher" / "electron" / "runtime.cjs",
    ELECTRON_VENDOR_ROOT / "launcher" / "electron" / "limits-controller.cjs",
    ELECTRON_VENDOR_ROOT / "dist" / "runtime" / "app" / "cli.js",
    ELECTRON_VENDOR_ROOT / "dist" / "runtime" / "app" / "browser-helper.cjs",
)
FORBIDDEN_PATH_PARTS = {
    ".git",
    ".gpt-agent",
    ".pytest_cache",
    "__pycache__",
    "scratch",
    "tests",
}


def electron_source_root() -> Path:
    """Resolve the build input without accepting a missing/ambiguous path."""

    configured = str(os.environ.get(ELECTRON_SOURCE_ENV, "")).strip()
    return Path(configured).expanduser().resolve() if configured else DEFAULT_ELECTRON_SOURCE


def _relative(path: Path) -> str:
    return path.as_posix()


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def iter_runtime_files(source_root: Path | str) -> Iterable[Path]:
    """Yield the exact files allowed into the Electron data bundle."""

    source = Path(source_root).resolve()
    for relative in RUNTIME_FILES:
        candidate = source / relative
        if candidate.is_file():
            yield candidate
    for relative_dir in RUNTIME_DIRECTORIES:
        directory = source / relative_dir
        if not directory.is_dir():
            continue
        for candidate in sorted(directory.rglob("*")):
            if not candidate.is_file():
                continue
            if candidate.suffix.lower() in {".map", ".ts", ".cts", ".mts", ".d.ts"}:
                continue
            relative_parts = candidate.relative_to(source).parts
            if set(relative_parts) & FORBIDDEN_PATH_PARTS:
                continue
            yield candidate


def validate_electron_source(source_root: Path | str) -> tuple[Path, ...]:
    """Fail closed if the selected host/runtime is incomplete."""

    source = Path(source_root).resolve()
    if not source.is_dir():
        raise RuntimeError(f"Electron source root is missing: {source}")

    missing = [str(relative) for relative in REQUIRED_FILES if not (source / relative).is_file()]
    if missing:
        raise RuntimeError(
            "Electron runtime bundle is incomplete; missing required files:\n"
            + "\n".join(f"  - {item}" for item in missing)
        )

    files = tuple(iter_runtime_files(source))
    if not files:
        raise RuntimeError(f"Electron runtime bundle contains no files: {source}")
    expected = {source / relative for relative in RUNTIME_FILES if (source / relative).is_file()}
    expected.update(
        candidate
        for relative_dir in RUNTIME_DIRECTORIES
        for candidate in (source / relative_dir).rglob("*")
        if candidate.is_file()
        and candidate.suffix.lower() not in {".map", ".ts", ".cts", ".mts", ".d.ts"}
        and not (set(candidate.relative_to(source).parts) & FORBIDDEN_PATH_PARTS)
    )
    if set(files) != expected:
        raise RuntimeError("Electron runtime bundle file enumeration is not deterministic")
    return files


def bundle_manifest(source_root: Path | str) -> dict[str, object]:
    """Return a compact identity marker used to skip redundant extraction."""

    source = Path(source_root).resolve()
    files = validate_electron_source(source)
    digest = hashlib.sha256()
    total_bytes = 0
    for candidate in sorted(files, key=lambda item: _relative(item.relative_to(source))):
        relative = _relative(candidate.relative_to(source))
        file_hash, file_bytes = _sha256_file(candidate)
        total_bytes += file_bytes
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(file_bytes).encode("ascii"))
        digest.update(b"\0")
        digest.update(file_hash.encode("ascii"))
        digest.update(b"\n")
    return {
        "schema_version": 1,
        "package": "backendos-external-electron",
        "vendor_version": ELECTRON_VENDOR_VERSION,
        "file_count": len(files),
        "total_bytes": total_bytes,
        "tree_sha256": digest.hexdigest(),
    }


def write_bundle_manifest(source_root: Path | str, destination: Path | str) -> Path:
    """Write the identity marker to a build workspace for PyInstaller."""

    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(bundle_manifest(source_root), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return target


def pyinstaller_datas(source_root: Path | str, destination_root: str = "external_electron") -> list[tuple[str, str]]:
    """Map the allowlisted source files to PyInstaller data destinations."""

    source = Path(source_root).resolve()
    files = validate_electron_source(source)
    return [
        (str(candidate), str(Path(destination_root) / candidate.relative_to(source).parent))
        for candidate in files
    ]


def bundled_required_paths(bundle_root: Path | str) -> tuple[Path, ...]:
    """Return required paths under an already-materialized bundle."""

    root = Path(bundle_root).resolve()
    return tuple(root / relative for relative in REQUIRED_FILES)


def verify_materialized_bundle(bundle_root: Path | str, expected: dict[str, object]) -> bool:
    """Verify an extracted bundle against the marker embedded in the EXE."""

    if expected.get("artifact_kind") == "executable-sidecar":
        return verify_executable_bundle_manifest(bundle_root, expected)
    try:
        actual = bundle_manifest(bundle_root)
    except (OSError, RuntimeError, ValueError):
        return False
    return actual == expected


__all__ = [
    "ELECTRON_BUNDLE_MANIFEST",
    "ELECTRON_EXECUTABLE",
    "ELECTRON_EXECUTABLE_PACKAGE",
    "ELECTRON_SHELL_ASSET_FILES",
    "ELECTRON_SOURCE_ENV",
    "ELECTRON_VENDOR_VERSION",
    "ELECTRON_VENDOR_ROOT",
    "ELECTRON_VENDOR_RUNTIME_DIRECTORIES",
    "DEFAULT_ELECTRON_SOURCE",
    "RUNTIME_DIRECTORIES",
    "RUNTIME_FILES",
    "REQUIRED_FILES",
    "bundle_manifest",
    "bundled_required_paths",
    "electron_source_root",
    "iter_runtime_files",
    "iter_artifact_files",
    "executable_bundle_manifest",
    "pyinstaller_datas",
    "validate_electron_source",
    "verify_materialized_bundle",
    "write_bundle_manifest",
]
