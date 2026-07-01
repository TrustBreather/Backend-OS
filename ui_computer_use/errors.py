"""
UI Computer Use Runtime — Error model.
Defines UIError exception and standard error codes.
"""
from __future__ import annotations

from typing import Any, Dict, Optional


# Canonical suggested_next per error code
_SUGGESTED_NEXT: Dict[str, str] = {
    "TARGET_NOT_FOUND":          "call_ui_observe_or_scroll",
    "AMBIGUOUS_TARGET":          "choose_specific_ref_id",
    "LOW_CONFIDENCE":            "call_ui_observe_with_lower_threshold_or_ask_user",
    "STALE_SNAPSHOT":            "call_ui_observe",
    "WINDOW_NOT_ACTIVE":         "call_ui_focus_window_or_ui_observe",
    "ACTION_BLOCKED_BY_POLICY":  "ask_user_or_change_command",
    "CONFIRMATION_REQUIRED":     "ask_user_for_confirmation",
    "OCR_UNAVAILABLE":           "retry_without_ocr_or_use_ui_tree",
    "UI_TREE_UNAVAILABLE":       "retry_with_ocr_only",
    "SCREENSHOT_UNAVAILABLE":    "retry_with_mode_desktop_or_check_display_session",
    "ACTION_TIMEOUT":            "call_ui_recover_or_retry",
    "VERIFY_FAILED":             "call_ui_observe_and_decide_next_step",
    "RECOVERY_FAILED":           "ask_user",
    "INVALID_INPUT":             "change_command",
    "UNSUPPORTED_PLATFORM":      "ask_user",
    "INTERNAL_ERROR":            "retry",
}


class UIError(Exception):
    """
    Structured error for UI Computer Use operations.

    Attributes:
        code:         UIErrorCode literal string
        summary:      Human-readable error message
        suggested_next: What the LLM should do next
        detail:       Optional extra context (dict or str)
    """

    def __init__(
        self,
        code: str,
        summary: str,
        suggested_next: Optional[str] = None,
        detail: Any = None,
    ) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary
        self.suggested_next = suggested_next or _SUGGESTED_NEXT.get(code, "retry")
        self.detail = detail

    def to_base_dict(self, job_id: Optional[str] = None) -> Dict[str, Any]:
        return {
            "status": "FAILED",
            "job_id": job_id,
            "summary": self.summary,
            "error_code": self.code,
            "suggested_next": self.suggested_next,
            "warnings": [],
        }

    # ------------------------------------------------------------------ #
    # Convenience converters — return plain dicts so callers don't need   #
    # to import response models here (avoids circular imports).            #
    # ------------------------------------------------------------------ #

    def to_observe_dict(self, job_id: Optional[str] = None) -> Dict[str, Any]:
        base = self.to_base_dict(job_id)
        base.update(
            snapshot_id=None,
            active_window=None,
            screen_summary="",
            elements=[],
            element_count=0,
            ocr_block_count=0,
            screenshot_artifact_id=None,
            annotated_artifact_id=None,
            metrics={},
        )
        return base

    def to_click_dict(
        self, job_id: Optional[str] = None, snapshot_id: str = "", ref_id: str = ""
    ) -> Dict[str, Any]:
        base = self.to_base_dict(job_id)
        base.update(
            snapshot_id=snapshot_id,
            ref_id=ref_id,
            clicked=False,
            dry_run=False,
            x=None,
            y=None,
            target=None,
            verification={},
            next_snapshot_id=None,
        )
        return base

    def to_type_dict(self, job_id: Optional[str] = None) -> Dict[str, Any]:
        base = self.to_base_dict(job_id)
        base.update(
            typed=False,
            strategy="clipboard_paste",
            chars_count=0,
            target_ref_id=None,
            verification={},
        )
        return base

    def to_wait_dict(self, job_id: Optional[str] = None, condition: str = "") -> Dict[str, Any]:
        base = self.to_base_dict(job_id)
        base.update(
            matched=False,
            condition=condition,
            elapsed_ms=0,
            attempts=0,
            snapshot_id=None,
            matches=[],
        )
        return base

    def to_verify_dict(self, job_id: Optional[str] = None, mode: str = "") -> Dict[str, Any]:
        base = self.to_base_dict(job_id)
        base.update(
            passed=False,
            mode=mode,
            confidence=0.0,
            evidence={},
            snapshot_id=None,
        )
        return base

    def __repr__(self) -> str:
        return f"UIError(code={self.code!r}, summary={self.summary!r})"
