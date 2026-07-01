"""
utils/security_utils.py

Security utilities for command execution policy enforcement.

Contract:
  - check_network_allowed() raises HTTPException with canonical error on violation
  - detect_risky() is pure (no side effects) — returns True if command matches patterns
  - tokenized detection used to prevent simple substring false positives
"""
from __future__ import annotations

import re
from typing import List

from fastapi import HTTPException
import logging

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Network command tokenized detection
# ---------------------------------------------------------------------------

# Word-boundary regex patterns for network operations
_NETWORK_PATTERNS: list[re.Pattern] = [
    re.compile(r, re.IGNORECASE) for r in [
        r"\bcurl\b",
        r"\bwget\b",
        r"\binvoke-webrequest\b",
        r"\binvoke-restmethod\b",
        r"\bdownloadstring\b",
        r"\bdownloadfile\b",
        r"\bwebclient\b",
        r"\bhttpclient\b",
        r"\brequests\.get\b",
        r"\brequests\.post\b",
        r"\brequests\.put\b",
        r"\brequests\.delete\b",
        r"\burllib\b",
        r"\bhttpx\b",
        r"\bping\b",
        r"\bnslookup\b",
        r"\btracert\b",
        r"\btraceroute\b",
        r"\btelnet\b",
        r"\bnetcat\b",
        r"\bnc\b",
        r"\bssh\b",
        r"\bscp\b",
        r"\bsftp\b",
        r"\bftp\b",
    ]
]


def _has_network_command(command: str) -> bool:
    """
    Check if a command string contains network-related operations.
    Uses word-boundary regex to avoid false positives (e.g. 'echo' != 'nc').
    """
    for pattern in _NETWORK_PATTERNS:
        if pattern.search(command):
            return True
    return False


def detect_risky(command: str, patterns: List[str]) -> bool:
    """
    Detect if a command matches any risky patterns (approval gate patterns).
    Patterns are treated as case-insensitive substrings.
    Returns True if any pattern matches.
    """
    if not patterns:
        return False
    lower = command.lower()
    for p in patterns:
        if p.lower() in lower:
            return True
    return False


def check_network_allowed(
    job_id: str,
    command: str,
    *,
    allow_override: bool = False,
) -> None:
    """
    Enforce network access policy for a command.

    Policy resolution order:
    1. If allow_override=True (caller explicitly allows), skip check.
    2. If job policy allow_network=True, skip check.
    3. If command contains network operations, raise HTTPException 403.

    Args:
        job_id: Job ID (used to load policy).
        command: Command string to check.
        allow_override: If True, bypass network check (from request.allow_network).

    Raises:
        HTTPException 403 with canonical error body if network is blocked.
    """
    if allow_override:
        logger.debug("[security] Network check bypassed by allow_network=True for job=%s", job_id)
        return

    from jobs.manager import load_job_meta
    meta = load_job_meta(job_id)
    policy = meta.get("policy", {})

    if policy.get("allow_network", True):
        return  # Job policy allows network

    if _has_network_command(command):
        raise HTTPException(
            status_code=403,
            detail={
                "status": "FAILED",
                "summary": "Command requires network access but network is not allowed",
                "error_code": "NETWORK_NOT_ALLOWED",
                "suggested_next": "ask_user",
                "detail": {
                    "command_preview": command[:100],
                    "reason": "Job policy deny_network=true and command contains network operation",
                },
            },
        )
