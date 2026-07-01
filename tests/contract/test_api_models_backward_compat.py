"""
tests/contract/test_api_models_backward_compat.py

Contract tests: api/models.py backward compatibility.
Verifies that existing public fields are not removed/renamed.
"""
import pytest

pytestmark = pytest.mark.contract


class TestRunCommandRequestBackwardCompat:
    """RunCommandRequest must preserve all existing public fields."""

    REQUIRED_FIELDS = {"job_id", "command", "cwd"}
    ADDED_OPTIONAL_FIELDS = {"allow_shell", "allow_network", "reason"}

    def test_required_fields_present(self):
        """Required fields must still be present in RunCommandRequest."""
        from api.models import RunCommandRequest
        import inspect
        sig = inspect.signature(RunCommandRequest)
        params = set(sig.parameters.keys())
        for field in self.REQUIRED_FIELDS:
            assert field in params or hasattr(RunCommandRequest, field) or hasattr(RunCommandRequest.model_fields if hasattr(RunCommandRequest, 'model_fields') else RunCommandRequest.__fields__, field), \
                f"Required field '{field}' must be present in RunCommandRequest"

    def test_new_fields_are_optional(self):
        """New fields (allow_shell, allow_network, reason) must be optional."""
        from api.models import RunCommandRequest
        # Must be constructable without the new fields
        req = RunCommandRequest(job_id="j_test", cwd="/tmp", command="echo hello")
        assert req.allow_shell is False
        assert req.allow_network is False
        assert req.reason is None

    def test_model_json_roundtrip(self):
        """RunCommandRequest must serialize and deserialize correctly."""
        from api.models import RunCommandRequest
        req = RunCommandRequest(
            job_id="j_test", cwd="/tmp", command="ls -la",
            allow_shell=True, allow_network=False, reason="testing"
        )
        data = req.model_dump()
        assert data["job_id"] == "j_test"
        assert data["command"] == "ls -la"
        assert data["allow_shell"] is True
        assert data["allow_network"] is False
        assert data["reason"] == "testing"


class TestErrorCodeEnum:
    """ErrorCode Literal in models.py must be backward compatible."""

    def test_required_error_codes_present(self):
        """All original error codes must remain in ErrorCode."""
        from api.models import ErrorCode
        import typing
        args = set(typing.get_args(ErrorCode))
        # From original spec
        original = {
            "INVALID_INPUT", "PERMISSION_DENIED", "FILE_NOT_FOUND",
            "TIMEOUT", "EXECUTION_ERROR", "INTERNAL_ERROR", "UNKNOWN",
        }
        missing = original - args
        assert not missing, f"ErrorCode missing original values: {missing}"

    def test_no_error_code_removed(self):
        """ErrorCode must have at least as many values as originally (no removals)."""
        from api.models import ErrorCode
        import typing
        args = typing.get_args(ErrorCode)
        assert len(args) >= 7, f"ErrorCode has fewer values than expected: {len(args)}"


class TestFsResponseBackwardCompat:
    """Filesystem responses must preserve backward-compatible fields."""

    def test_fs_list_response_has_status(self):
        from api.models import FsListResponse
        resp = FsListResponse(
            status="DONE",
            entries=[],
            returned_count=0,
            truncated=False,
            summary="ok",
        )
        assert resp.status == "DONE"
        assert resp.entries == []

    def test_fs_read_response_has_content_truncated(self):
        from api.models import FsReadResponse
        resp = FsReadResponse(
            status="DONE",
            content="hello",
            truncated=False,
            summary="Read 5 bytes",
        )
        assert resp.content == "hello"
        assert resp.truncated is False

    def test_fs_write_response_has_status_summary(self):
        from api.models import FsWriteResponse
        resp = FsWriteResponse(
            status="DONE",
            summary="Written",
        )
        assert resp.status == "DONE"
        assert resp.summary == "Written"
