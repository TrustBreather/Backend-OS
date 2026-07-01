"""
tests/contract/test_error_shape.py

Contract tests for error response shape consistency.
Verifies that error responses from all key modules follow the canonical contract.
"""
import pytest
import json

pytestmark = pytest.mark.contract


class TestErrorShapeContract:
    """Canonical error response must include required fields."""

    REQUIRED_FIELDS = {"status", "summary", "error_code", "suggested_next"}

    def _check_body(self, body: dict, context: str = ""):
        """Assert canonical error shape."""
        for field in self.REQUIRED_FIELDS:
            assert field in body, f"Missing '{field}' in error response{' (' + context + ')' if context else ''}"
        assert body["status"] == "FAILED", f"Error status must be 'FAILED', got {body['status']!r}"
        assert body["error_code"], "error_code must not be empty"
        assert body["suggested_next"] in {"retry", "change_command", "ask_user", "continue"}, (
            f"suggested_next must be one of canonical values, got {body['suggested_next']!r}"
        )

    def test_error_response_helper_produces_canonical_shape(self):
        """error_response() from error_contract must produce canonical shape."""
        from api.error_contract import ErrorCode, error_response
        resp = error_response(
            status_code=400,
            error_code=ErrorCode.INVALID_INPUT,
            summary="Bad input",
            suggested_next="change_command",
        )
        body = json.loads(resp.body)
        self._check_body(body, "error_response helper")

    def test_all_error_codes_are_strings(self):
        """All ErrorCode values must be non-empty strings."""
        from api.error_contract import ErrorCode
        for code in ErrorCode:
            assert isinstance(code.value, str), f"ErrorCode.{code.name} value must be str"
            assert code.value.strip(), f"ErrorCode.{code.name} value must not be empty"

    def test_api_models_error_code_not_empty_str(self):
        """api/models.py ErrorCode literal must include required values."""
        import api.models as models
        # Check that ErrorCode type is defined and has expected values
        # This ensures models.py doesn't drift from error_contract.py
        error_code_type = models.ErrorCode
        required_in_models = {"INVALID_INPUT", "PERMISSION_DENIED", "TIMEOUT", "UNKNOWN"}
        # ErrorCode in models.py is a Literal — get its args
        import typing
        args = set(typing.get_args(error_code_type))
        missing = required_in_models - args
        assert not missing, f"api/models.py ErrorCode missing values: {missing}"


class TestOpenAPIPathClassification:
    """Endpoint visibility manifest must be parseable and complete."""

    def test_endpoint_visibility_yaml_exists(self):
        from pathlib import Path
        visibility_path = Path(__file__).resolve().parent.parent.parent / "api" / "endpoint_visibility.yaml"
        assert visibility_path.exists(), "api/endpoint_visibility.yaml must exist"

    def test_endpoint_visibility_yaml_parseable(self):
        from pathlib import Path
        try:
            import yaml
        except ImportError:
            pytest.skip("PyYAML not available")
        visibility_path = Path(__file__).resolve().parent.parent.parent / "api" / "endpoint_visibility.yaml"
        data = yaml.safe_load(visibility_path.read_text(encoding="utf-8"))
        assert isinstance(data, dict), "endpoint_visibility.yaml must parse to dict"
        assert "public" in data, "Must have 'public' section"
        assert "internal" in data, "Must have 'internal' section"

    def test_required_public_endpoints_classified(self):
        """Key public endpoints must be in visibility manifest."""
        from pathlib import Path
        try:
            import yaml
        except ImportError:
            pytest.skip("PyYAML not available")
        visibility_path = Path(__file__).resolve().parent.parent.parent / "api" / "endpoint_visibility.yaml"
        data = yaml.safe_load(visibility_path.read_text(encoding="utf-8"))
        public = [p.strip().lower() for p in (data.get("public") or [])]
        required_public = [
            "/v1/fs/read", "/v1/fs/write", "/v1/commands/run",
            "/v1/jobs", "/v1/plan/execute",
        ]
        for path in required_public:
            assert path in public, f"{path} must be in public endpoint visibility list"
