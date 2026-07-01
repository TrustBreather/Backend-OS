#!/usr/bin/env python3
"""
tools/check_no_secrets.py

Secret hygiene gate for Backend OS Kernel.
Scans tracked files for leaked secrets, real tokens, live ngrok URLs, and private keys.

Fails (exit 1) if any violation is found.

Usage:
    python tools/check_no_secrets.py
    python tools/check_no_secrets.py --root /path/to/repo
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Patterns that indicate a real secret
# ---------------------------------------------------------------------------

# GPT_AGENT_TOKEN with a non-placeholder value (placeholder must be REPLACE_ or similar)
_RE_AGENT_TOKEN = re.compile(
    r'GPT_AGENT_TOKEN\s*=\s*(?!REPLACE_|<|your_|YOUR_|dev-token-change-me|""$|\'\'$)'
    r'([A-Za-z0-9\-_]{20,})',
    re.MULTILINE,
)

# Bearer-looking hardcoded tokens (long random strings assigned to variables)
_RE_BEARER_TOKEN = re.compile(
    r'(?:access_token|auth_token|api_token|token|secret|password|passwd|pwd|key)\s*'
    r'=\s*["\']([A-Za-z0-9\-_\.]{32,})["\']',
    re.IGNORECASE | re.MULTILINE,
)

# Live ngrok HTTPS URLs in YAML/JSON files (should be placeholders in committed files)
_RE_NGROK_URL = re.compile(
    r'https?://[a-z0-9\-]+\.ngrok(?:\.io|\.app|free\.app|\.dev)?',
    re.IGNORECASE,
)

# PEM private key blocks
_RE_PRIVATE_KEY = re.compile(
    r'-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----',
    re.IGNORECASE,
)

# AWS / GCP / Azure credential patterns
_RE_CLOUD_CREDS = re.compile(
    r'(?:'
    r'AKIA[0-9A-Z]{16}'               # AWS access key
    r'|ya29\.[0-9A-Za-z\-_]{68}'      # GCP OAuth token
    r')',
)


# ---------------------------------------------------------------------------
# File selection — only check text files that are likely tracked
# ---------------------------------------------------------------------------

SCAN_EXTENSIONS = {
    ".py", ".yaml", ".yml", ".json", ".toml", ".ini", ".cfg",
    ".env", ".txt", ".md", ".sh", ".bat", ".ps1",
}

SKIP_DIRS = {
    ".git", "__pycache__", ".venv", "venv", "env", "ENV",
    "node_modules", "dist", "build", "dist_armored", "obfuscated",
    ".gpt-agent", "archived",
}

# Files we must never check (safe template or gitignored local files)
SKIP_FILES = {
    ".env",           # gitignored local config — not a tracked file
    ".env.example",   # safe template
    "check_no_secrets.py",  # self
}


# ---------------------------------------------------------------------------
# Allowlist — known-safe false positives
# ---------------------------------------------------------------------------

# Paths relative to root that are explicitly allowlisted (e.g. key files that
# contain only the PUBLIC key or deliberately short demo keys).
ALLOWLISTED_PATHS = {
    "license_public_key.pem",  # public key — no private key content
}


@dataclass(frozen=True)
class SecretViolation:
    path: str
    line: int
    kind: str
    preview: str  # masked preview

    def format(self) -> str:
        return f"  [{self.kind}] {self.path}:{self.line} — {self.preview}"


def _mask(value: str) -> str:
    """Mask most of a string for safe display."""
    if len(value) <= 8:
        return "***"
    return value[:4] + "***" + value[-4:]


def _check_file(path: Path, root: Path) -> list[SecretViolation]:
    rel = path.relative_to(root).as_posix()

    if rel in ALLOWLISTED_PATHS or path.name in SKIP_FILES:
        return []

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except (OSError, PermissionError):
        return []

    lines = text.splitlines()
    violations: list[SecretViolation] = []

    def _add(line_idx: int, kind: str, preview: str) -> None:
        violations.append(SecretViolation(
            path=rel,
            line=line_idx + 1,
            kind=kind,
            preview=preview,
        ))

    # ---- GPT_AGENT_TOKEN with real value ----
    for m in _RE_AGENT_TOKEN.finditer(text):
        line_idx = text[: m.start()].count("\n")
        _add(line_idx, "REAL_AGENT_TOKEN", f"GPT_AGENT_TOKEN={_mask(m.group(1))}")

    # ---- Hardcoded bearer/secret token ----
    # Only flag in .env and .py files (other files may legitimately reference token names)
    if path.suffix in {".env", ".py", ".yaml", ".yml", ".json"}:
        for m in _RE_BEARER_TOKEN.finditer(text):
            val = m.group(1)
            # Skip if it looks like a placeholder
            if any(p in val.lower() for p in ["replace", "your_", "change_me", "example", "placeholder", "xxx"]):
                continue
            # Skip short values that are likely config values, not tokens
            if len(val) < 32:
                continue
            line_idx = text[: m.start()].count("\n")
            _add(line_idx, "HARDCODED_TOKEN", f"{m.group(0)[:20]}... = {_mask(val)}")

    # ---- Live ngrok URLs in committed YAML/JSON (should not be in committed files) ----
    if path.suffix in {".yaml", ".yml", ".json"}:
        for m in _RE_NGROK_URL.finditer(text):
            line_idx = text[: m.start()].count("\n")
            _add(line_idx, "LIVE_NGROK_URL", m.group(0))

    # ---- Private key blocks ----
    for m in _RE_PRIVATE_KEY.finditer(text):
        line_idx = text[: m.start()].count("\n")
        _add(line_idx, "PRIVATE_KEY", "Private key block detected")

    # ---- Cloud credential patterns ----
    for m in _RE_CLOUD_CREDS.finditer(text):
        line_idx = text[: m.start()].count("\n")
        _add(line_idx, "CLOUD_CREDENTIAL", _mask(m.group(0)))

    return violations


def scan(root: Path) -> list[SecretViolation]:
    all_violations: list[SecretViolation] = []

    for path in root.rglob("*"):
        if not path.is_file():
            continue
        # Skip excluded directories
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix.lower() not in SCAN_EXTENSIONS and path.name not in {".env", ".env.local"}:
            continue
        all_violations.extend(_check_file(path, root))

    return all_violations


def main() -> int:
    parser = argparse.ArgumentParser(description="Secret hygiene gate for Backend OS Kernel.")
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root to scan.")
    args = parser.parse_args()

    root = args.root.resolve()
    violations = scan(root)

    if violations:
        print("Secret hygiene check FAILED:")
        for v in violations:
            print(v.format())
        print(f"\n{len(violations)} violation(s) found.")
        print("Action required:")
        print("  1. Revoke/rotate any real credentials immediately.")
        print("  2. Remove secrets from tracked files.")
        print("  3. Use .env (gitignored) for local secrets.")
        print("  4. Use placeholders in .env.example only.")
        return 1

    print("Secret hygiene check PASSED — no secrets found in tracked files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
