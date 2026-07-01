"""
tests/unit/test_command_validation.py

Unit tests for command execution validation.
"""
import pytest

pytestmark = pytest.mark.unit


def test_empty_command_rejected_by_validator():
    """Pydantic validator must reject empty command string."""
    from pydantic import ValidationError
    from api.models import RunCommandRequest
    with pytest.raises(ValidationError) as exc_info:
        RunCommandRequest(job_id="j_test", cwd="/tmp", command="")
    errors = exc_info.value.errors()
    assert any("command" in str(e) for e in errors)


def test_whitespace_only_command_rejected():
    """Whitespace-only command must also be rejected."""
    from pydantic import ValidationError
    from api.models import RunCommandRequest
    with pytest.raises(ValidationError):
        RunCommandRequest(job_id="j_test", cwd="/tmp", command="   ")


def test_valid_command_accepted():
    """Valid non-empty command must be accepted."""
    from api.models import RunCommandRequest
    req = RunCommandRequest(job_id="j_test", cwd="/tmp", command="ls -la")
    assert req.command == "ls -la"


def test_allow_shell_defaults_false():
    """allow_shell must default to False for backward compatibility."""
    from api.models import RunCommandRequest
    req = RunCommandRequest(job_id="j_test", cwd="/tmp", command="echo hello")
    assert req.allow_shell is False


def test_allow_network_defaults_false():
    """allow_network must default to False for backward compatibility."""
    from api.models import RunCommandRequest
    req = RunCommandRequest(job_id="j_test", cwd="/tmp", command="echo hello")
    assert req.allow_network is False


def test_reason_optional():
    """reason field must be optional."""
    from api.models import RunCommandRequest
    req = RunCommandRequest(job_id="j_test", cwd="/tmp", command="echo hello")
    assert req.reason is None
    req2 = RunCommandRequest(job_id="j_test", cwd="/tmp", command="echo hello", reason="Testing")
    assert req2.reason == "Testing"


def test_network_detection_true():
    """_has_network_command must detect curl."""
    from utils.security_utils import _has_network_command
    assert _has_network_command("curl https://example.com") is True
    assert _has_network_command("wget http://example.com") is True
    assert _has_network_command("ping google.com") is True


def test_network_detection_false_positive_prevention():
    """_has_network_command must not flag safe commands."""
    from utils.security_utils import _has_network_command
    # 'nc' as standalone only, not as part of 'echo'
    assert _has_network_command("echo hello") is False
    assert _has_network_command("dir /s") is False


def test_detect_risky_empty_patterns():
    """detect_risky with empty pattern list must return False."""
    from utils.security_utils import detect_risky
    assert detect_risky("rm -rf /", []) is False


def test_detect_risky_match():
    """detect_risky must match patterns case-insensitively."""
    from utils.security_utils import detect_risky
    assert detect_risky("rm -rf /home", ["rm -rf"]) is True
    assert detect_risky("RM -RF /home", ["rm -rf"]) is True


def test_detect_risky_no_match():
    """detect_risky must not match when pattern not present."""
    from utils.security_utils import detect_risky
    assert detect_risky("ls -la", ["rm -rf", "format"]) is False
