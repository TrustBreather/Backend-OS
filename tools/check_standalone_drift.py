#!/usr/bin/env python3
"""
tools/check_standalone_drift.py

Checks for implementation drift between the root ui_computer_use/ui_automation
modules and their mirrors in standalone_ui_engine/.

Per spec P1-06: standalone implementation must not duplicate shared runtime.
This tool is a drift gate — it reports files that have drifted between the
canonical root and the standalone mirror.

Short-term goal: report drift.
Long-term goal: consolidate to shared package (ui_engine_core).

Usage:
    python tools/check_standalone_drift.py
    python tools/check_standalone_drift.py --warn-only   # exit 0 always
    python tools/check_standalone_drift.py --report-only # just print, don't exit 1
"""
from __future__ import annotations

import argparse
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent

MIRRORED_MODULES = [
    "ui_computer_use",
    "ui_automation",
]

STANDALONE_ROOT = ROOT / "standalone_ui_engine"


@dataclass(frozen=True)
class DriftEntry:
    module: str
    rel_path: str
    kind: str  # MODIFIED | ADDED_ROOT | ADDED_STANDALONE

    def format(self) -> str:
        tag = {
            "MODIFIED": "DRIFT",
            "ADDED_ROOT": "ONLY_ROOT",
            "ADDED_STANDALONE": "ONLY_STANDALONE",
        }.get(self.kind, self.kind)
        return f"  [{tag}] {self.module}/{self.rel_path}"


def _normalize(data: bytes) -> bytes:
    """Normalize line endings to LF for cross-platform comparison."""
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _md5(path: Path) -> str:
    return hashlib.md5(_normalize(path.read_bytes())).hexdigest()


def check_standalone_drift(root: Path = ROOT) -> list[DriftEntry]:
    standalone = root / "standalone_ui_engine"
    if not standalone.exists():
        print("[WARN] standalone_ui_engine/ not found — skip drift check.")
        return []

    entries: list[DriftEntry] = []

    for module in MIRRORED_MODULES:
        root_mod = root / module
        standalone_mod = standalone / module

        if not root_mod.exists():
            print(f"[WARN] Root module {module}/ not found — skipping")
            continue
        if not standalone_mod.exists():
            print(f"[WARN] Standalone mirror {module}/ not found — skipping")
            continue

        root_files = {
            str(f.relative_to(root_mod)): f
            for f in root_mod.rglob("*.py")
        }
        standalone_files = {
            str(f.relative_to(standalone_mod)): f
            for f in standalone_mod.rglob("*.py")
        }

        # Files only in root
        for rel in sorted(set(root_files) - set(standalone_files)):
            entries.append(DriftEntry(module=module, rel_path=rel, kind="ADDED_ROOT"))

        # Files only in standalone
        for rel in sorted(set(standalone_files) - set(root_files)):
            entries.append(DriftEntry(module=module, rel_path=rel, kind="ADDED_STANDALONE"))

        # Files in both — check for drift
        for rel in sorted(set(root_files) & set(standalone_files)):
            try:
                h_root = _md5(root_files[rel])
                h_standalone = _md5(standalone_files[rel])
                if h_root != h_standalone:
                    entries.append(DriftEntry(module=module, rel_path=rel, kind="MODIFIED"))
            except OSError:
                entries.append(DriftEntry(module=module, rel_path=rel, kind="MODIFIED"))

    return entries


def main() -> int:
    parser = argparse.ArgumentParser(description="Standalone UI drift detector.")
    parser.add_argument("--warn-only", action="store_true", help="Print but always exit 0.")
    parser.add_argument("--report-only", action="store_true", help="Same as --warn-only.")
    args = parser.parse_args()

    warn_only = args.warn_only or args.report_only

    entries = check_standalone_drift()

    modified = [e for e in entries if e.kind == "MODIFIED"]
    only_root = [e for e in entries if e.kind == "ADDED_ROOT"]
    only_standalone = [e for e in entries if e.kind == "ADDED_STANDALONE"]

    if not entries:
        print("Standalone drift check PASSED — no drift found.")
        return 0

    print("Standalone drift check report:")
    print(f"  {len(modified)} drifted file(s)")
    print(f"  {len(only_root)} root-only file(s)")
    print(f"  {len(only_standalone)} standalone-only file(s)")
    print()

    if modified:
        print(f"Drifted files ({len(modified)}):")
        for e in modified[:20]:
            print(e.format())
        if len(modified) > 20:
            print(f"  ... and {len(modified) - 20} more")
        print()

    if only_root:
        print(f"Only in root ({len(only_root)}):")
        for e in only_root[:10]:
            print(e.format())
        print()

    if only_standalone:
        print(f"Only in standalone ({len(only_standalone)}):")
        for e in only_standalone[:10]:
            print(e.format())
        print()

    print(
        "ACTION REQUIRED: Standalone implementation has drifted from root.\n"
        "Per spec P1-06, these must be consolidated into a shared package (ui_engine_core).\n"
        "See docs/PROJECT_ARCHITECTURE_RULES.md for consolidation plan."
    )

    if warn_only:
        print("[warn-only mode] Exiting 0 despite drift.")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
