#!/usr/bin/env python3
"""
tools/sync_standalone_from_root.py

One-shot tool: copies root ui_computer_use and ui_automation into
standalone_ui_engine/ with normalized LF line endings to eliminate
EOL drift.

This is safe because the standalone engine imports these directly
by path. After sync, both trees are byte-for-byte identical (LF).
"""
from __future__ import annotations
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STANDALONE = ROOT / "standalone_ui_engine"
MODULES = ["ui_computer_use", "ui_automation"]


def sync_module(module: str) -> int:
    src = ROOT / module
    dst = STANDALONE / module
    if not src.exists():
        print(f"[SKIP] Source {module}/ not found")
        return 0
    if not dst.exists():
        dst.mkdir(parents=True)

    synced = 0
    for src_file in sorted(src.rglob("*.py")):
        rel = src_file.relative_to(src)
        dst_file = dst / rel
        dst_file.parent.mkdir(parents=True, exist_ok=True)

        # Normalize to LF
        src_content_lf = src_file.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")

        if dst_file.exists():
            dst_content_lf = dst_file.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            if src_content_lf == dst_content_lf:
                continue  # Already in sync

        dst_file.write_bytes(src_content_lf)
        print(f"  SYNCED: {module}/{rel}")
        synced += 1

    return synced


def main() -> None:
    print("Syncing standalone_ui_engine from root (normalizing EOL to LF)...")
    total = 0
    for mod in MODULES:
        n = sync_module(mod)
        total += n
    if total == 0:
        print("All files already in sync.")
    else:
        print(f"\nTotal synced: {total} file(s)")
    print("Done.")


if __name__ == "__main__":
    main()
