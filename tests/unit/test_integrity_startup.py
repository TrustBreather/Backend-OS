"""
tests/unit/test_integrity_startup.py

Unit tests for startup integrity / license fail-closed behavior.

These tests patch auth_verifier and environment variables so they do NOT
require a running server or real license file.
"""
import sys
import os
import pytest
from unittest.mock import patch, MagicMock

pytestmark = pytest.mark.unit


def _import_app_module_fresh():
    """Re-import app module after patching to test startup logic."""
    import importlib
    # We don't actually want to run the full FastAPI startup; we test the helper functions directly.
    # Import the standalone functions rather than re-running lifespan.
    import app as app_module
    return app_module


class TestIntegrityStartupCheck:
    """Tests for _startup_integrity_check() function."""

    def test_production_invalid_license_aborts(self):
        """In production, invalid license must call sys.exit(1)."""
        import app as app_module
        with patch.dict(os.environ, {"ENVIRONMENT": "production", "ALLOW_LICENSE_BYPASS_FOR_DEV": "0"}):
            with patch("auth_verifier.verify_session", return_value=(False, "License invalid")):
                with pytest.raises(SystemExit) as exc_info:
                    app_module._startup_integrity_check()
                assert exc_info.value.code == 1

    def test_development_without_bypass_aborts(self):
        """In development without bypass flag, invalid license must call sys.exit(1)."""
        import app as app_module
        with patch.dict(os.environ, {"ENVIRONMENT": "development", "ALLOW_LICENSE_BYPASS_FOR_DEV": "0"}):
            with patch("auth_verifier.verify_session", return_value=(False, "License invalid")):
                with pytest.raises(SystemExit) as exc_info:
                    app_module._startup_integrity_check()
                assert exc_info.value.code == 1

    def test_development_bypass_flag_is_ignored(self):
        """An invalid license must abort even when the legacy bypass flag is set."""
        import app as app_module
        with patch.dict(os.environ, {"ENVIRONMENT": "development", "ALLOW_LICENSE_BYPASS_FOR_DEV": "1"}):
            with patch("auth_verifier.verify_session", return_value=(False, "License invalid")):
                with pytest.raises(SystemExit) as exc_info:
                    app_module._startup_integrity_check()
                assert exc_info.value.code == 1

    def test_valid_license_continues(self):
        """Valid license must allow startup to continue."""
        import app as app_module
        with patch.dict(os.environ, {"ENVIRONMENT": "production"}):
            with patch("auth_verifier.verify_session", return_value=(True, "License OK")):
                # Should NOT raise SystemExit
                app_module._startup_integrity_check()

    def test_exception_in_check_aborts(self):
        """Any exception in session verification must also abort (fail-closed)."""
        import app as app_module
        with patch("auth_verifier.verify_session", side_effect=RuntimeError("check failed")):
            with pytest.raises(SystemExit) as exc_info:
                app_module._startup_integrity_check()
            assert exc_info.value.code == 1


class TestHealthEndpoint:
    """Tests for /health endpoint — must not expose secrets."""

    def test_health_exposes_license_valid(self):
        """Health endpoint must expose license_valid boolean."""
        import app as app_module
        # Check the health function returns license_valid
        import asyncio
        result = asyncio.get_event_loop().run_until_complete(app_module.health())
        assert "license_valid" in result
        assert isinstance(result["license_valid"], bool)

    def test_health_does_not_expose_token(self):
        """Health endpoint must NOT expose any token or secret."""
        import app as app_module
        import asyncio
        result = asyncio.get_event_loop().run_until_complete(app_module.health())
        for key in result:
            assert "token" not in key.lower(), f"Health endpoint exposes '{key}' which may be a token"
            assert "secret" not in key.lower(), f"Health endpoint exposes '{key}' which may be a secret"
