"""
tests/regression/test_license_fail_closed.py

Regression tests for license/integrity fail-closed behavior.
Ensures the production fail-closed invariant is never re-broken.
"""
import os
import sys
import pytest
from unittest.mock import patch

pytestmark = pytest.mark.regression


def test_production_does_not_continue_with_invalid_license():
    """
    Regression: production server must not continue with invalid license.
    Previously _startup_integrity_check had sys.exit(1) commented out.
    """
    import app as app_module
    with patch.dict(os.environ, {"ENVIRONMENT": "production", "ALLOW_LICENSE_BYPASS_FOR_DEV": "0"}):
        with patch("auth_verifier.verify_session", return_value=(False, "License invalid")):
            with pytest.raises(SystemExit) as exc_info:
                app_module._startup_integrity_check()
            assert exc_info.value.code == 1, (
                "Production startup MUST exit(1) on invalid license. "
                "If this fails, the sys.exit bypass was re-introduced."
            )


def test_dev_bypass_does_not_work_in_production():
    """
    Regression: ALLOW_LICENSE_BYPASS_FOR_DEV must not activate in production.
    """
    import app as app_module
    with patch.dict(os.environ, {"ENVIRONMENT": "production", "ALLOW_LICENSE_BYPASS_FOR_DEV": "1"}):
        with patch("auth_verifier.verify_session", return_value=(False, "License invalid")):
            with pytest.raises(SystemExit) as exc_info:
                app_module._startup_integrity_check()
            assert exc_info.value.code == 1, (
                "ALLOW_LICENSE_BYPASS_FOR_DEV must NOT affect production environment. "
                "Production must always abort on invalid license."
            )


def test_dev_bypass_does_not_work_in_development():
    """The legacy runtime bypass must not work in development either."""
    import app as app_module
    with patch.dict(os.environ, {"ENVIRONMENT": "development", "ALLOW_LICENSE_BYPASS_FOR_DEV": "1"}):
        with patch("auth_verifier.verify_session", return_value=(False, "License invalid")):
            with pytest.raises(SystemExit) as exc_info:
                app_module._startup_integrity_check()
            assert exc_info.value.code == 1


def test_startup_integrity_check_function_exists():
    """
    Regression: _startup_integrity_check must exist as a standalone function.
    Ensures it stays testable and is not inlined into lifespan.
    """
    import app as app_module
    assert hasattr(app_module, "_startup_integrity_check"), (
        "_startup_integrity_check must remain a standalone function for testability"
    )
    assert callable(app_module._startup_integrity_check)


def test_integrity_check_no_commented_exit():
    """
    Regression: app.py must not contain commented-out sys.exit in integrity check.
    This was the original bug: # sys.exit(1) was present.
    """
    from pathlib import Path
    app_text = (Path(__file__).resolve().parent.parent.parent / "app.py").read_text(encoding="utf-8")
    import re
    # Pattern: # sys.exit(1) anywhere near integrity check
    commented_exit = re.search(r'#\s*sys\.exit\s*\(\s*1\s*\)', app_text)
    assert commented_exit is None, (
        "BUG REGRESSION: app.py contains commented-out sys.exit(1) in integrity path. "
        f"Found at: {app_text[max(0, commented_exit.start()-50):commented_exit.end()+50]!r}"
        if commented_exit else ""
    )


def test_health_endpoint_does_not_expose_secrets():
    """
    Regression: /health must not expose any token or secret fields.
    """
    import asyncio
    import app as app_module
    result = asyncio.get_event_loop().run_until_complete(app_module.health())
    for key in result:
        assert "token" not in key.lower(), f"Health exposes field with 'token': {key}"
        assert "secret" not in key.lower(), f"Health exposes field with 'secret': {key}"
        assert "key" not in key.lower() or key.lower() in ("license_key_valid",), (
            f"Health exposes potentially sensitive field: {key}"
        )
