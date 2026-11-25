"""Build-time/runtime contract for the MCP Scanner release folder.

MCP Scanner is a TypeScript/Node service rather than a Python module. The
release folder contains its built ``dist`` tree, installed production
dependency closure, and exact Node runtime. Development sources, tests,
caches, and TypeScript toolchains are excluded.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Iterable

from utils.managed_sidecar_bundle import (
    executable_bundle_manifest,
    iter_artifact_files,
    verify_executable_bundle_manifest,
)


SCANNER_SOURCE_ENV = "BACKENDOS_MCP_SCANNER_SOURCE"
NODE_RUNTIME_ENV = "BACKENDOS_NODE_RUNTIME"
DEFAULT_SCANNER_SOURCE = Path(
    r"C:\Users\NCO\OneDrive\Desktop\New folder (22)\MCP-Scanner"
)
SCANNER_BUNDLE_MANIFEST = "bundle_manifest.json"
SCANNER_EXECUTABLE = "MCP-Scanner.exe"
SCANNER_EXECUTABLE_PACKAGE = "mcp-scanner-executable"
SCANNER_RUNTIME_NODE = Path("runtime") / "node.exe"
FORBIDDEN_PATH_PARTS = {
    ".git",
    ".gpt-agent",
    ".pytest_cache",
    "__pycache__",
    "node_modules/.bin",
    "test",
    "tests",
}
REQUIRED_FILES = (
    Path("package.json"),
    Path("package-lock.json"),
    Path("dist") / "cli" / "index.js",
)


def scanner_source_root() -> Path:
    configured = str(os.environ.get(SCANNER_SOURCE_ENV, "")).strip()
    return Path(configured).expanduser().resolve() if configured else DEFAULT_SCANNER_SOURCE


def _discover_fallback_node_runtime() -> Path | None:
    if os.name != "nt":
        return None
    candidates: list[Path] = []
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        rea_node_dir = Path(local_appdata) / "rea-node"
        if rea_node_dir.is_dir():
            candidates.extend(sorted(rea_node_dir.glob("*/node.exe"), reverse=True))
        playwright_dir = Path(local_appdata) / "ms-playwright-go"
        if playwright_dir.is_dir():
            candidates.extend(sorted(playwright_dir.glob("*/node.exe"), reverse=True))
    for env_var in ("ProgramFiles", "ProgramFiles(x86)"):
        pf = os.environ.get(env_var)
        if pf:
            candidates.append(Path(pf) / "nodejs" / "node.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def node_runtime_path() -> Path:
    configured = str(os.environ.get(NODE_RUNTIME_ENV, "")).strip()
    if configured:
        return Path(configured).expanduser().resolve()
    discovered = shutil.which("node.exe" if os.name == "nt" else "node") or shutil.which("node")
    if discovered:
        return Path(discovered).resolve()
    fallback = _discover_fallback_node_runtime()
    if fallback:
        return fallback
    raise RuntimeError(
        f"Node runtime is missing; set {NODE_RUNTIME_ENV} to an explicit node.exe path"
    )


def _package_dependencies(package_json: Path) -> tuple[set[str], set[str]]:
    try:
        payload = json.loads(package_json.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Invalid MCP Scanner package metadata: {package_json}") from exc
    required = set((payload.get("dependencies") or {}).keys())
    optional = set((payload.get("optionalDependencies") or {}).keys())
    return required - optional, optional


def _resolve_dependency(source: Path, parent: Path, package_name: str) -> Path | None:
    current = parent
    while True:
        candidate = current / "node_modules" / package_name
        if candidate.is_dir() and (candidate / "package.json").is_file():
            return candidate
        if current == source:
            break
        if current.parent == current:
            break
        current = current.parent
    candidate = source / "node_modules" / package_name
    return candidate if candidate.is_dir() and (candidate / "package.json").is_file() else None


def _production_dependency_directories(source_root: Path | str) -> tuple[Path, ...]:
    source = Path(source_root).resolve()
    root_package = source / "package.json"
    if not root_package.is_file():
        raise RuntimeError(f"MCP Scanner package.json is missing: {root_package}")

    queue: list[tuple[Path, str, bool]] = []
    required, optional = _package_dependencies(root_package)
    queue.extend((source, name, False) for name in sorted(required))
    queue.extend((source, name, True) for name in sorted(optional))
    selected: dict[Path, None] = {}
    while queue:
        parent, package_name, optional_dependency = queue.pop(0)
        package_dir = _resolve_dependency(source, parent, package_name)
        if package_dir is None:
            if optional_dependency:
                continue
            raise RuntimeError(
                f"MCP Scanner production dependency is missing: {package_name} (from {parent})"
            )
        if package_dir in selected:
            continue
        selected[package_dir] = None
        required, optional = _package_dependencies(package_dir / "package.json")
        queue.extend((package_dir, name, False) for name in sorted(required))
        queue.extend((package_dir, name, True) for name in sorted(optional))
    return tuple(sorted(selected, key=lambda item: item.relative_to(source).as_posix()))


def iter_runtime_files(source_root: Path | str, node_path: Path | str | None = None) -> Iterable[Path]:
    source = Path(source_root).resolve()
    seen: set[Path] = set()

    def emit(candidate: Path) -> Path | None:
        if not candidate.is_file() or candidate in seen:
            return None
        seen.add(candidate)
        return candidate

    for relative in REQUIRED_FILES:
        if relative.name == "package-lock.json":
            # Lockfile is a build input/provenance record, not a runtime need.
            continue
        candidate = emit(source / relative)
        if candidate is not None:
            yield candidate

    dist = source / "dist"
    if dist.is_dir():
        for candidate in sorted(dist.rglob("*")):
            if candidate.suffix.lower() in {".map", ".ts", ".cts", ".mts", ".d.ts"}:
                continue
            emitted = emit(candidate)
            if emitted is not None:
                yield emitted

    for package_dir in _production_dependency_directories(source):
        for candidate in sorted(package_dir.rglob("*")):
            if not candidate.is_file():
                continue
            relative_parts = candidate.relative_to(source).parts
            if candidate.suffix.lower() in {".map", ".ts", ".cts", ".mts", ".d.ts"}:
                continue
            if any(part.lower() in {"test", "tests", "__tests__"} for part in relative_parts):
                continue
            if "node_modules/.bin" in "/".join(relative_parts):
                continue
            emitted = emit(candidate)
            if emitted is not None:
                yield emitted

    if node_path is not None:
        candidate = Path(node_path).resolve()
        emitted = emit(candidate)
        if emitted is not None:
            yield emitted


def validate_scanner_source(source_root: Path | str, node_path: Path | str) -> tuple[Path, ...]:
    source = Path(source_root).resolve()
    node = Path(node_path).resolve()
    if not source.is_dir():
        raise RuntimeError(f"MCP Scanner source root is missing: {source}")
    missing = [str(relative) for relative in REQUIRED_FILES if not (source / relative).is_file()]
    if missing:
        raise RuntimeError(
            "MCP Scanner build is incomplete; missing required files:\n"
            + "\n".join(f"  - {item}" for item in missing)
        )
    if not node.is_file() or node.name.lower() != "node.exe":
        raise RuntimeError(f"Packaged MCP Scanner requires a Windows node.exe: {node}")
    files = tuple(iter_runtime_files(source, node))
    if not files:
        raise RuntimeError(f"MCP Scanner runtime bundle contains no files: {source}")
    for candidate in files:
        if candidate == node:
            continue
        if set(candidate.relative_to(source).parts) & {".git", ".gpt-agent", ".pytest_cache", "__pycache__", "test", "tests"}:
            raise RuntimeError(f"Forbidden MCP Scanner development file selected: {candidate}")
    return files


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def _manifest_relative(source: Path, candidate: Path, node_path: Path | None) -> str:
    if node_path is not None and candidate.resolve() == node_path.resolve():
        return SCANNER_RUNTIME_NODE.as_posix()
    return candidate.relative_to(source).as_posix()


def bundle_manifest(source_root: Path | str, node_path: Path | str) -> dict[str, object]:
    source = Path(source_root).resolve()
    node = Path(node_path).resolve()
    files = validate_scanner_source(source, node)
    digest = hashlib.sha256()
    total_bytes = 0
    for candidate in sorted(files, key=lambda item: _manifest_relative(source, item, node)):
        relative = _manifest_relative(source, candidate, node)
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
        "package": "mcp-scanner",
        "package_version": "1.0.0",
        "file_count": len(files),
        "total_bytes": total_bytes,
        "tree_sha256": digest.hexdigest(),
        "node_runtime": SCANNER_RUNTIME_NODE.as_posix(),
    }


def write_bundle_manifest(source_root: Path | str, node_path: Path | str, destination: Path | str) -> Path:
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(bundle_manifest(source_root, node_path), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return target


def pyinstaller_datas(
    source_root: Path | str,
    node_path: Path | str,
    destination_root: str = "MCP-Scanner",
) -> list[tuple[str, str]]:
    source = Path(source_root).resolve()
    node = Path(node_path).resolve()
    files = validate_scanner_source(source, node)
    result: list[tuple[str, str]] = []
    for candidate in files:
        if candidate == node:
            destination = Path(destination_root) / SCANNER_RUNTIME_NODE.parent
        else:
            destination = Path(destination_root) / candidate.relative_to(source).parent
        result.append((str(candidate), str(destination)))
    return result


def bundled_required_paths(bundle_root: Path | str) -> tuple[Path, ...]:
    root = Path(bundle_root).resolve()
    return tuple(root / relative for relative in (*REQUIRED_FILES, SCANNER_RUNTIME_NODE))


def verify_materialized_bundle(bundle_root: Path | str, expected: dict[str, object]) -> bool:
    root = Path(bundle_root).resolve()
    if expected.get("artifact_kind") == "executable-sidecar":
        return verify_executable_bundle_manifest(root, expected)
    node = root / SCANNER_RUNTIME_NODE
    try:
        actual = bundle_manifest(root, node)
    except (OSError, RuntimeError, ValueError):
        return False
    return actual == expected


__all__ = [
    "DEFAULT_SCANNER_SOURCE",
    "FORBIDDEN_PATH_PARTS",
    "NODE_RUNTIME_ENV",
    "REQUIRED_FILES",
    "SCANNER_BUNDLE_MANIFEST",
    "SCANNER_EXECUTABLE",
    "SCANNER_EXECUTABLE_PACKAGE",
    "SCANNER_RUNTIME_NODE",
    "SCANNER_SOURCE_ENV",
    "bundle_manifest",
    "bundled_required_paths",
    "node_runtime_path",
    "pyinstaller_datas",
    "scanner_source_root",
    "validate_scanner_source",
    "iter_artifact_files",
    "executable_bundle_manifest",
    "verify_materialized_bundle",
    "write_bundle_manifest",
]
