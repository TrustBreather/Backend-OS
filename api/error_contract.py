"""
api/error_contract.py

Canonical error contract for Backend OS Kernel API.

All failed HTTP responses MUST use this module.
No router is allowed to construct error payloads manually.

Contract (enforced via error_response()):
    {
        "status": "FAILED",
        "summary": "<human-readable description>",
        "error_code": "<ErrorCode enum value>",
        "suggested_next": "<one of: retry | change_command | ask_user | continue>",
        "detail": {<optional structured detail>}
    }

Architecture rule:
    Every router failure path must call error_response().
    Do not use HTTPException with bare string details where structured error is needed.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Literal, Optional

from fastapi.responses import JSONResponse


class ErrorCode(str, Enum):
    """Canonical error codes for all API failure responses."""
    # Input errors
    INVALID_INPUT = "INVALID_INPUT"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    MISSING_FIELD = "MISSING_FIELD"

    # Resource errors
    FILE_NOT_FOUND = "FILE_NOT_FOUND"
    JOB_NOT_FOUND = "JOB_NOT_FOUND"

    # Permission / security errors
    PERMISSION_DENIED = "PERMISSION_DENIED"
    NETWORK_NOT_ALLOWED = "NETWORK_NOT_ALLOWED"
    POLICY_VIOLATION = "POLICY_VIOLATION"

    # Execution errors
    EXECUTION_ERROR = "EXECUTION_ERROR"
    TIMEOUT = "TIMEOUT"

    # Payload / transport errors
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    URI_TOO_LONG = "URI_TOO_LONG"

    # Server errors
    INTERNAL_ERROR = "INTERNAL_ERROR"
    UNKNOWN = "UNKNOWN"


SuggestedNext = Literal["retry", "change_command", "ask_user", "continue"]


def error_response(
    *,
    status_code: int,
    error_code: ErrorCode,
    summary: str,
    suggested_next: SuggestedNext = "retry",
    detail: Optional[Any] = None,
) -> JSONResponse:
    """
    Build a canonical error JSONResponse.

    All arguments are keyword-only to prevent positional confusion.

    Args:
        status_code: HTTP status code (4xx/5xx).
        error_code: One of the ErrorCode enum values.
        summary: Short human-readable description of the error.
        suggested_next: Next action hint for the caller.
        detail: Optional structured detail dict or string.

    Returns:
        JSONResponse with canonical error body.
    """
    body: dict[str, Any] = {
        "status": "FAILED",
        "summary": summary,
        "error_code": error_code.value,
        "suggested_next": suggested_next,
    }
    if detail is not None:
        body["detail"] = detail
    return JSONResponse(status_code=status_code, content=body)


def http_error_code_to_canonical(http_status: int) -> tuple[ErrorCode, SuggestedNext]:
    """
    Map HTTP status codes to canonical (ErrorCode, suggested_next) pairs.
    Used by global exception handlers and helpers.
    """
    mapping: dict[int, tuple[ErrorCode, SuggestedNext]] = {
        400: (ErrorCode.INVALID_INPUT, "change_command"),
        401: (ErrorCode.PERMISSION_DENIED, "ask_user"),
        403: (ErrorCode.PERMISSION_DENIED, "ask_user"),
        404: (ErrorCode.FILE_NOT_FOUND, "ask_user"),
        413: (ErrorCode.PAYLOAD_TOO_LARGE, "change_command"),
        414: (ErrorCode.URI_TOO_LONG, "change_command"),
        422: (ErrorCode.VALIDATION_ERROR, "change_command"),
        429: (ErrorCode.POLICY_VIOLATION, "retry"),
        500: (ErrorCode.INTERNAL_ERROR, "retry"),
        502: (ErrorCode.INTERNAL_ERROR, "retry"),
        503: (ErrorCode.INTERNAL_ERROR, "retry"),
        504: (ErrorCode.TIMEOUT, "retry"),
    }
    return mapping.get(http_status, (ErrorCode.UNKNOWN, "retry"))


__all__ = [
    "ErrorCode",
    "SuggestedNext",
    "error_response",
    "http_error_code_to_canonical",
]
