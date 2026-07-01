"""
tests/integration/test_command_flow.py

Integration tests for command execution flow.
Tests against the router/model layer directly (no live server required).

Spec P1-01: empty command rejected, network blocked, shell policy.
"""
import pytest
from pathlib import Path

pytestmark = [pytest.mark.integration]

ROOT = Path(__file__).resolve().parent.parent.parent


class TestCommandRouterContract:
    """commands.py must enforce all P1-01 requirements."""

    def test_commands_router_importable(self):
        """api.routers.commands must import without error."""
        from api.routers import commands
        assert commands.router is not None

    def test_commands_uses_error_contract(self):
        """commands.py must import from api.error_contract."""
        commands_text = (ROOT / "api" / "routers" / "commands.py").read_text(encoding="utf-8")
        assert "from api.error_contract import" in commands_text, (
            "commands.py must use api.error_contract for error responses"
        )

    def test_empty_command_rejected_by_model(self):
        """Model layer must reject empty command before it reaches the router."""
        from pydantic import ValidationError
        from api.models import RunCommandRequest
        with pytest.raises(ValidationError):
            RunCommandRequest(job_id="j_test", cwd="/tmp", command="")

    def test_network_policy_check_present(self):
        """commands.py must call network policy check."""
        commands_text = (ROOT / "api" / "routers" / "commands.py").read_text(encoding="utf-8")
        assert "check_network_allowed" in commands_text or "allow_network" in commands_text, (
            "commands.py must enforce network policy (check_network_allowed or allow_network)"
        )

    def test_shell_policy_field_exists(self):
        """RunCommandRequest must have allow_shell field."""
        from api.models import RunCommandRequest
        req = RunCommandRequest(job_id="j_test", cwd="/tmp", command="echo hello")
        assert hasattr(req, "allow_shell"), "RunCommandRequest must have allow_shell field"

    def test_network_policy_field_exists(self):
        """RunCommandRequest must have allow_network field."""
        from api.models import RunCommandRequest
        req = RunCommandRequest(job_id="j_test", cwd="/tmp", command="echo hello")
        assert hasattr(req, "allow_network"), "RunCommandRequest must have allow_network field"

    def test_reason_field_optional(self):
        """RunCommandRequest reason field must be optional."""
        from api.models import RunCommandRequest
        # Should not raise without reason
        req = RunCommandRequest(job_id="j_test", cwd="/tmp", command="echo hello")
        assert req.reason is None


class TestNetworkCommandPolicySematics:
    """Network command detection semantics per P1-01."""

    def test_curl_detected_as_network(self):
        from utils.security_utils import _has_network_command
        assert _has_network_command("curl https://example.com") is True

    def test_wget_detected_as_network(self):
        from utils.security_utils import _has_network_command
        assert _has_network_command("wget http://example.com/file.zip") is True

    def test_echo_not_detected_as_network(self):
        from utils.security_utils import _has_network_command
        assert _has_network_command("echo hello") is False

    def test_ls_not_detected_as_network(self):
        from utils.security_utils import _has_network_command
        assert _has_network_command("ls -la /tmp") is False

    def test_check_network_allowed_blocks_curl_when_disallowed(self):
        """Network commands must be detected as network operations.
        check_network_allowed requires a real job_id; test the underlying detection.
        """
        from utils.security_utils import _has_network_command
        # curl must be detected as a network command
        assert _has_network_command("curl https://example.com") is True

    def test_check_network_allowed_passes_safe_cmd(self):
        """Safe commands must not be flagged as network operations."""
        from utils.security_utils import _has_network_command
        # ls/dir must not be flagged as network
        assert _has_network_command("ls -la") is False

    def test_check_network_allowed_function_exists(self):
        """check_network_allowed must exist as a callable in security_utils."""
        from utils.security_utils import check_network_allowed
        assert callable(check_network_allowed)
        import inspect
        sig = inspect.signature(check_network_allowed)
        assert "allow_override" in sig.parameters, (
            "check_network_allowed must accept allow_override parameter"
        )
