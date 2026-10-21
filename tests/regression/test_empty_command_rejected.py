"""
tests/regression/test_empty_command_rejected.py

Regression tests: empty commands must never reach shell execution.
"""

import pytest

pytestmark = pytest.mark.regression


def test_empty_command_string_rejected():
    """Regression: empty command must raise ValidationError."""
    from pydantic import ValidationError
    from api.models import RunCommandRequest

    with pytest.raises(ValidationError) as exc_info:
        RunCommandRequest(job_id="j_test", cwd="C:\\test", command="")

    errors = exc_info.value.errors()
    assert any("command" in str(error) for error in errors), (
        "ValidationError must mention the command field"
    )


def test_whitespace_command_rejected():
    """Whitespace-only commands must also be rejected."""
    from pydantic import ValidationError
    from api.models import RunCommandRequest

    for bad_command in ["", " ", "\t", "\n", "  \t  "]:
        with pytest.raises(ValidationError, match="(?i)command"):
            RunCommandRequest(job_id="j_test", cwd="C:\\test", command=bad_command)


def test_none_command_rejected():
    """None is not a valid command value."""
    from pydantic import ValidationError
    from api.models import RunCommandRequest

    with pytest.raises((ValidationError, TypeError)):
        RunCommandRequest(job_id="j_test", cwd="C:\\test", command=None)
