"""
tests/unit/test_error_contract.py

Unit tests for api/error_contract.py — canonical error contract.
"""
import pytest
from fastapi.responses import JSONResponse

# Mark all tests in this file as unit tests
pytestmark = pytest.mark.unit


def test_error_code_enum_values():
    """ErrorCode enum must contain all required values from spec."""
    from api.error_contract import ErrorCode
    required = {
        "INVALID_INPUT", "PERMISSION_DENIED", "FILE_NOT_FOUND", "JOB_NOT_FOUND",
        "PAYLOAD_TOO_LARGE", "URI_TOO_LONG", "TIMEOUT", "EXECUTION_ERROR",
        "POLICY_VIOLATION", "NETWORK_NOT_ALLOWED", "VALIDATION_ERROR",
        "INTERNAL_ERROR", "UNKNOWN",
    }
    actual = {e.value for e in ErrorCode}
    missing = required - actual
    assert not missing, f"ErrorCode missing required values: {missing}"


def test_error_response_returns_json_response():
    """error_response() must return JSONResponse."""
    from api.error_contract import ErrorCode, error_response
    resp = error_response(
        status_code=400,
        error_code=ErrorCode.INVALID_INPUT,
        summary="Test error",
        suggested_next="change_command",
    )
    assert isinstance(resp, JSONResponse)
    assert resp.status_code == 400


def test_error_response_body_shape():
    """error_response() body must include all required fields."""
    import json
    from api.error_contract import ErrorCode, error_response
    resp = error_response(
        status_code=403,
        error_code=ErrorCode.PERMISSION_DENIED,
        summary="Access denied",
        suggested_next="ask_user",
        detail={"reason": "test"},
    )
    body = json.loads(resp.body)
    assert body["status"] == "FAILED"
    assert body["summary"] == "Access denied"
    assert body["error_code"] == "PERMISSION_DENIED"
    assert body["suggested_next"] == "ask_user"
    assert body["detail"] == {"reason": "test"}


def test_error_response_no_detail_omits_field():
    """When detail=None, detail key must be absent from body."""
    import json
    from api.error_contract import ErrorCode, error_response
    resp = error_response(
        status_code=500,
        error_code=ErrorCode.INTERNAL_ERROR,
        summary="Server error",
        suggested_next="retry",
    )
    body = json.loads(resp.body)
    assert "detail" not in body


def test_http_error_code_to_canonical_known():
    """http_error_code_to_canonical must map common status codes."""
    from api.error_contract import ErrorCode, http_error_code_to_canonical
    code, suggested = http_error_code_to_canonical(400)
    assert code == ErrorCode.INVALID_INPUT
    assert suggested == "change_command"

    code, suggested = http_error_code_to_canonical(403)
    assert code == ErrorCode.PERMISSION_DENIED

    code, suggested = http_error_code_to_canonical(404)
    assert code == ErrorCode.FILE_NOT_FOUND


def test_http_error_code_to_canonical_unknown():
    """Unknown HTTP status code must return UNKNOWN."""
    from api.error_contract import ErrorCode, http_error_code_to_canonical
    code, _ = http_error_code_to_canonical(418)
    assert code == ErrorCode.UNKNOWN
