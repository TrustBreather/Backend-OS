"""
tests/unit/test_security_utils.py

Unit tests for utils/security_utils.py
"""
import pytest

pytestmark = pytest.mark.unit


def test_network_patterns_curl():
    from utils.security_utils import _has_network_command
    assert _has_network_command("curl https://example.com") is True


def test_network_patterns_wget():
    from utils.security_utils import _has_network_command
    assert _has_network_command("wget -O /tmp/file.zip https://example.com/file.zip") is True


def test_network_patterns_invoke_webrequest():
    from utils.security_utils import _has_network_command
    assert _has_network_command("Invoke-WebRequest -Uri https://example.com") is True


def test_network_patterns_ssh():
    from utils.security_utils import _has_network_command
    assert _has_network_command("ssh user@host.com") is True


def test_network_patterns_ping():
    from utils.security_utils import _has_network_command
    assert _has_network_command("ping google.com") is True


def test_network_patterns_false_positive_nc_in_word():
    """'nc' word boundary: 'lunch' should NOT be flagged."""
    from utils.security_utils import _has_network_command
    # 'nc' by itself is a network command; 'lunch' contains 'nc' but word boundary prevents match
    assert _has_network_command("eat lunch") is False


def test_network_patterns_nc_standalone():
    """'nc' standalone IS a network command."""
    from utils.security_utils import _has_network_command
    assert _has_network_command("nc -l 8080") is True


def test_safe_commands():
    from utils.security_utils import _has_network_command
    assert _has_network_command("dir /s") is False
    assert _has_network_command("ls -la") is False
    assert _has_network_command("echo hello world") is False
    assert _has_network_command("python script.py") is False


def test_detect_risky_patterns_match():
    from utils.security_utils import detect_risky
    assert detect_risky("rm -rf /", ["rm -rf"]) is True


def test_detect_risky_no_patterns():
    from utils.security_utils import detect_risky
    assert detect_risky("rm -rf /", []) is False


def test_detect_risky_case_insensitive():
    from utils.security_utils import detect_risky
    assert detect_risky("FORMAT C:", ["format"]) is True
