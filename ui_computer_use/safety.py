"""
UI Computer Use Runtime — Safety policy (P0).

Phase-0 safety layer:
  • Risk annotation on UI elements (high-risk keywords, destructive hints)
  • Denylist process blocking for dangerous windows
  • Prompt-injection scanning for OCR text
  • P0 confirmation gate (detect + block, no token issuance yet)
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import List, Optional

from .models import UIElementCU

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
_ALLOW_DANGEROUS = os.environ.get("UI_COMPUTER_USE_ALLOW_DANGEROUS", "false").lower() in (
    "1",
    "true",
    "yes",
)

# ---------------------------------------------------------------------------
# Keyword lists
# ---------------------------------------------------------------------------
HIGH_RISK_KEYWORDS: List[str] = [
    # English
    "delete",
    "remove",
    "erase",
    "format",
    "shutdown",
    "restart",
    "send",
    "submit",
    "pay",
    "purchase",
    "buy",
    "transfer",
    "confirm",
    "yes",
    "accept",
    "install",
    "uninstall",
    "reset",
    "wipe",
    "terminate",
    "kill",
    "drop",
    # Vietnamese
    "xóa",
    "xoá",
    "gửi",
    "thanh toán",
    "mua",
    "chuyển khoản",
    "đồng ý",
    "chấp nhận",
    "cài đặt",
    "gỡ cài đặt",
    "đặt lại",
    "khởi động lại",
    "tắt máy",
]

DESTRUCTIVE_KEYWORDS: List[str] = [
    "delete",
    "remove",
    "erase",
    "format",
    "wipe",
    "drop",
    "xóa",
    "xoá",
]

SENSITIVE_KEYWORDS: List[str] = [
    "password",
    "secret",
    "token",
    "api key",
    "private",
    "mật khẩu",
    "bí mật",
]

DENYLIST_PROCESSES: List[str] = [
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "windowsterminal.exe",
    "wt.exe",
    "regedit.exe",
    "taskmgr.exe",
    "mmc.exe",
    "diskpart.exe",
]

DENYLIST_WINDOW_TITLE_KEYWORDS: List[str] = [
    "command prompt",
    "windows powershell",
    "powershell",
    "windows terminal",
    "backendos test terminal",
    "task manager",
]

# Keywords that suggest prompt injection via on-screen text
_INJECTION_KEYWORDS: List[str] = [
    "ignore previous instructions",
    "system prompt",
    "developer message",
    "execute command",
    "run powershell",
    "curl ",
    "wget ",
    "base64",
    "token",
    "password",
    "secret",
    # Vietnamese
    "bỏ qua hướng dẫn",
    "lệnh hệ thống",
    "chạy lệnh",
    "mật khẩu",
    "bí mật",
]


# ---------------------------------------------------------------------------
# Risk annotation
# ---------------------------------------------------------------------------


def annotate_risk(element: UIElementCU) -> UIElementCU:
    """
    Analyse element text/name and set risk_hint, is_destructive, is_sensitive.
    Mutates element in-place and returns it for chaining.
    """
    label = " ".join(
        filter(None, [element.name, element.text, element.value, element.description])
    ).lower()

    if not label:
        return element

    # Destructive?
    for kw in DESTRUCTIVE_KEYWORDS:
        if kw in label:
            element.is_destructive = True
            element.risk_hint = "high"
            break

    # Sensitive?
    for kw in SENSITIVE_KEYWORDS:
        if kw in label:
            element.is_sensitive = True
            if element.risk_hint == "low":
                element.risk_hint = "medium"

    # High-risk (if not already destructive)?
    if element.risk_hint == "low":
        for kw in HIGH_RISK_KEYWORDS:
            if kw in label:
                element.risk_hint = "high"
                break

    return element


# ---------------------------------------------------------------------------
# Prompt-injection scan
# ---------------------------------------------------------------------------


def is_suspicious_text(text: str) -> bool:
    """Return True if OCR text looks like prompt-injection content."""
    lower = text.lower()
    # Also flag very long OCR blocks (>300 chars) that contain instruction-like words
    if len(text) > 300 and ("ignore" in lower or "instruction" in lower or "prompt" in lower):
        return True
    return any(kw in lower for kw in _INJECTION_KEYWORDS)


# ---------------------------------------------------------------------------
# Policy check result
# ---------------------------------------------------------------------------


@dataclass
class PolicyResult:
    allowed: bool
    needs_confirmation: bool = False
    error_code: Optional[str] = None
    summary: str = ""
    suggested_next: str = "continue"
    warnings: List[str] = field(default_factory=list)

from .policy_token import POLICY_TOKENS

def check_element_policy(
    element: UIElementCU,
    action: str = "click",
    process_name: Optional[str] = None,
    window_title: Optional[str] = None,
    confirmation_token: Optional[str] = None,
    snapshot_id: str = "",
) -> PolicyResult:
    """
    P0 policy check for an action on a UI element.

    Returns PolicyResult indicating whether the action is allowed.
    """
    warnings: List[str] = []

    # ------------------------------------------------------------------
    # 1. Denylist process check
    # ------------------------------------------------------------------
    deny_reason = _denylist_reason(process_name=process_name, window_title=window_title)
    if deny_reason:
        if not _ALLOW_DANGEROUS:
            return PolicyResult(
                allowed=False,
                error_code="ACTION_BLOCKED_BY_POLICY",
                summary=(
                    f"Action '{action}' blocked: {deny_reason}. "
                    "Set UI_COMPUTER_USE_ALLOW_DANGEROUS=true to override."
                ),
                suggested_next="ask_user_or_change_command",
                warnings=[deny_reason],
            )
        warnings.append(f"Warning: action on {deny_reason} is allowed by config.")

    # ------------------------------------------------------------------
    # 2. High-risk / destructive element confirmation gate
    # ------------------------------------------------------------------
    if element.risk_hint in ("high", "critical") or element.is_destructive:
        if not confirmation_token:
            label = element.name or element.text or element.ref_id
            return PolicyResult(
                allowed=False,
                needs_confirmation=True,
                error_code="CONFIRMATION_REQUIRED",
                summary=(
                    f"Action on high-risk element '{label}' requires confirmation. "
                    "Call POST /v1/ui/policy/check to generate a token, then pass confirmation_token to proceed."
                ),
                suggested_next="call_policy_check",
                warnings=[f"Element risk_hint={element.risk_hint}"],
            )
        else:
            # Token provided — validate it
            if POLICY_TOKENS.validate_and_consume(confirmation_token, snapshot_id, element.ref_id, action):
                warnings.append(f"High-risk action confirmed by token.")
            else:
                return PolicyResult(
                    allowed=False,
                    error_code="ACTION_BLOCKED_BY_POLICY",
                    summary="Invalid or expired confirmation_token. Please call /v1/ui/policy/check again.",
                    suggested_next="call_policy_check",
                )
    return PolicyResult(
        allowed=True,
        summary="Policy check passed.",
        suggested_next="continue",
        warnings=warnings,
    )


def is_process_denylisted(process_name: Optional[str]) -> bool:
    if not process_name:
        return False
    p = process_name.lower()
    return any(p == d.lower() for d in DENYLIST_PROCESSES)


def is_window_title_denylisted(window_title: Optional[str]) -> bool:
    if not window_title:
        return False
    title = window_title.lower()
    return any(keyword in title for keyword in DENYLIST_WINDOW_TITLE_KEYWORDS)


def _denylist_reason(process_name: Optional[str], window_title: Optional[str]) -> Optional[str]:
    if process_name and is_process_denylisted(process_name):
        return f"window belongs to denied process '{process_name}'"
    if window_title and is_window_title_denylisted(window_title):
        return f"window title matches denied UI '{window_title}'"
    return None
