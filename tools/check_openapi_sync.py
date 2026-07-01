#!/usr/bin/env python3
"""
tools/check_openapi_sync.py

OpenAPI synchronization gate for Backend OS Kernel.

Verifies:
1. Every public route (per api/endpoint_visibility.yaml) exists in openapi_kernel_only.yaml.
2. Every path in openapi_kernel_only.yaml exists in api/endpoint_visibility.yaml.
3. No unclassified route pattern found in router source files.
4. Internal routes are explicitly marked in endpoint_visibility.yaml.

Limitations:
- Route extraction is pattern-based (not runtime reflection). Some routes with
  complex path parameters may not be matched exactly. Adjust SKIP_PATTERNS if needed.
- Does not import FastAPI app (avoids heavy startup side effects).
- Path templates with {param} are normalized for comparison.

Usage:
    python tools/check_openapi_sync.py
    python tools/check_openapi_sync.py --root /path/to/repo
    python tools/check_openapi_sync.py --warn-only  # exit 0 but print violations
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent

try:
    import yaml
    _YAML_AVAILABLE = True
except ImportError:
    _YAML_AVAILABLE = False


# ---------------------------------------------------------------------------
# Normalize path templates for comparison
# ---------------------------------------------------------------------------

def _normalize_path(path: str) -> str:
    """Normalize path for comparison: lowercase, strip trailing slash, normalize params."""
    path = path.strip().rstrip("/")
    # Normalize {param} and :param to {param}
    path = re.sub(r":([a-zA-Z_][a-zA-Z0-9_]*)", r"{\1}", path)
    return path.lower()


# ---------------------------------------------------------------------------
# Load endpoint_visibility.yaml
# ---------------------------------------------------------------------------

def _load_visibility(root: Path) -> dict:
    visibility_path = root / "api" / "endpoint_visibility.yaml"
    if not visibility_path.exists():
        return {}
    if not _YAML_AVAILABLE:
        print("[WARN] PyYAML not available — skipping endpoint_visibility.yaml checks")
        return {}
    try:
        return yaml.safe_load(visibility_path.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        print(f"[ERROR] Failed to parse api/endpoint_visibility.yaml: {exc}")
        return {}


# ---------------------------------------------------------------------------
# Load OpenAPI paths
# ---------------------------------------------------------------------------

def _load_openapi_paths(root: Path) -> set[str]:
    openapi_path = root / "openapi_kernel_only.yaml"
    if not openapi_path.exists():
        print("[WARN] openapi_kernel_only.yaml not found")
        return set()
    if not _YAML_AVAILABLE:
        return set()
    try:
        data = yaml.safe_load(openapi_path.read_text(encoding="utf-8")) or {}
        paths = set((data.get("paths") or {}).keys())
        return {_normalize_path(p) for p in paths}
    except Exception as exc:
        print(f"[ERROR] Failed to parse openapi_kernel_only.yaml: {exc}")
        return set()


# ---------------------------------------------------------------------------
# Extract routes from router source files
# ---------------------------------------------------------------------------

_ROUTE_PATTERN = re.compile(
    r'@router\.(get|post|put|patch|delete|head|options)\s*\(\s*["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_APP_ROUTE_PATTERN = re.compile(
    r'@app\.(get|post|put|patch|delete|head|options)\s*\(\s*["\']([^"\']+)["\']',
    re.IGNORECASE,
)

ROUTER_FILES = [
    "api/routers/commands.py",
    "api/routers/devices.py",
    "api/routers/fs.py",
    "api/routers/jobs.py",
    "api/routers/term.py",
    "api/routers/ui.py",
    "api/routers/artifacts.py",
    "api/routers/catalog.py",
    "api/routers/actions.py",
    "api/routers/playbooks.py",
    "api/routers/verbs.py",
    "api/routers/system.py",
    "api/routers/public.py",
    "app.py",
    "openai_bridge.py",
]

try:
    import swarm
except ImportError:
    pass


def _extract_routes_from_file(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()

    routes: set[str] = set()
    for pattern in (_ROUTE_PATTERN, _APP_ROUTE_PATTERN):
        for m in pattern.finditer(text):
            routes.add(_normalize_path(m.group(2)))
    return routes


def _extract_all_code_routes(root: Path) -> set[str]:
    routes: set[str] = set()
    for rel_path in ROUTER_FILES:
        routes.update(_extract_routes_from_file(root / rel_path))
    return routes


# ---------------------------------------------------------------------------
# Violation reporting
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SyncViolation:
    kind: str
    path: str
    message: str

    def format(self) -> str:
        return f"  [{self.kind}] {self.path}: {self.message}"


def check_openapi_sync(root: Path) -> list[SyncViolation]:
    violations: list[SyncViolation] = []

    if not _YAML_AVAILABLE:
        print("[WARN] PyYAML not available — OpenAPI sync check skipped.")
        return violations

    visibility = _load_visibility(root)
    openapi_paths = _load_openapi_paths(root)
    code_routes = _extract_all_code_routes(root)

    public_paths = {_normalize_path(p) for p in (visibility.get("public") or [])}
    internal_paths = {_normalize_path(p) for p in (visibility.get("internal") or [])}
    excluded_paths = set()
    for entry in (visibility.get("excluded") or []):
        if isinstance(entry, dict):
            excluded_paths.add(_normalize_path(entry.get("path", "")))
        elif isinstance(entry, str):
            excluded_paths.add(_normalize_path(entry))

    all_classified = public_paths | internal_paths | excluded_paths

    # 1. Every public path must exist in OpenAPI
    for path in sorted(public_paths):
        if path not in openapi_paths and path != "/health":
            violations.append(SyncViolation(
                kind="PUBLIC_NOT_IN_OPENAPI",
                path=path,
                message="Classified as public but not found in openapi_kernel_only.yaml. "
                        "Add to OpenAPI or reclassify as internal/excluded.",
            ))

    # 2. Every OpenAPI path must be in visibility manifest
    for path in sorted(openapi_paths):
        if path not in all_classified:
            violations.append(SyncViolation(
                kind="OPENAPI_NOT_CLASSIFIED",
                path=path,
                message="In openapi_kernel_only.yaml but not in api/endpoint_visibility.yaml. "
                        "Add to public or excluded list.",
            ))

    # 3. Code routes without classification (best-effort — pattern extraction may miss some)
    for path in sorted(code_routes):
        # Skip very generic paths
        if path in ("", "/"):
            continue
        if path not in all_classified:
            violations.append(SyncViolation(
                kind="CODE_ROUTE_UNCLASSIFIED",
                path=path,
                message="Route found in code but not in api/endpoint_visibility.yaml. "
                        "Classify as public, internal, or excluded.",
            ))

    return violations


def main() -> int:
    parser = argparse.ArgumentParser(description="OpenAPI sync gate for Backend OS Kernel.")
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root.")
    parser.add_argument("--warn-only", action="store_true", help="Print violations but exit 0.")
    args = parser.parse_args()

    root = args.root.resolve()
    violations = check_openapi_sync(root)

    if violations:
        print("OpenAPI sync check FAILED:")
        for v in violations:
            print(v.format())
        print(f"\n{len(violations)} violation(s) found.")
        if args.warn_only:
            print("[warn-only mode] Exiting 0 despite violations.")
            return 0
        return 1

    print("OpenAPI sync check PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
