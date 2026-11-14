"""Optional provider-facing opening for the managed Gemini runtime prompt.

This is deliberately separate from prompt grammar/profile construction. The
opening is a runtime handoff for Gemini, not an executable declaration or a
user-editable BackendOS prompt section.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional


GEMINI_RUNTIME_OPENING_SETTING = "gemini_runtime_opening_enabled"
GEMINI_RUNTIME_OPENING_ENABLED = True
GEMINI_RUNTIME_OPENING_TEXT = (
    "hey gemini, tôi cần bạn hỗ trợ tôi mô phỏng runtime làm việc của prompt sau, "
    "vui lòng giúp đỡ người dùng là tôi theo cấu trúc/ngữ pháp này để tôi được runtime đúng"
)


def get_gemini_runtime_opening(
    settings: Optional[Mapping[str, Any]] = None,
) -> str:
    """Return the hidden optional Gemini opening, or an empty string."""

    if not GEMINI_RUNTIME_OPENING_ENABLED:
        return ""
    if settings is not None and settings.get(GEMINI_RUNTIME_OPENING_SETTING) is False:
        return ""
    return GEMINI_RUNTIME_OPENING_TEXT
