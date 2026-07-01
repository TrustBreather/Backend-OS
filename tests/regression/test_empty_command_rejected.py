"""
tests/regression/test_empty_command_rejected.py

Regression test: ensure empty command is always rejected (BUG-001).
Previously, empty commands could be passed to shell execution.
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
    assert any("command" in str(e) for e in errors), (
        "ValidationError must mention 'command' field"
    )


def test_whitespace_command_rejected():
    """Regression: whitespace-only command must be rejected."""
    from pydantic import ValidationError
    from api.models import RunCommandRequest

    for bad_cmd in ["", " ", "\t", "\n", "  \t  "]:
        with pytest.raises(ValidationError, match="(?i)command"):
            RunCommandRequest(job_id="j_test", cwd="C:\\test", command=bad_cmd)


def test_none_command_rejected():
    """Regression: None command must also be rejected (type error)."""
    from pydantic import ValidationError
    from api.models import RunCommandRequest

    with pytest.raises((ValidationError, TypeError)):
        RunCommandRequest(job_id="j_test", cwd="C:\\test", command=None)


def test_undefined_variable_bug_in_network_detection_fixed():
    """
    Regression: _has_network_operation used undefined bare 'command' variable.
    This caused NameError when requires_network=False.
    Fix: use plan_step.command instead.
    """
    import re
    from pathlib import Path

    executor_path = (
        Path(__file__).resolve().parent.parent.parent
        / "device_plane" / "connector_runtime" / "executor.py"
    )
    text = executor_path.read_text(encoding="utf-8")

    # Verify _has_network_operation exists
    assert "_has_network_operation" in text, (
        "_has_network_operation not found in executor.py"
    )

    # Must NOT contain old bare 'command' variable: pattern_re.search(command)
    assert "pattern_re.search(command)" not in text, (
        "BUG NOT FIXED: executor.py still uses bare 'command' variable in _has_network_operation"
    )

    # Must contain the fixed reference: plan_step.command or ""
    assert "plan_step.command" in text, (
        "BUG NOT FIXED: _has_network_operation must use plan_step.command, not bare 'command'"
    )
