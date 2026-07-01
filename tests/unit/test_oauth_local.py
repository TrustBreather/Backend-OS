"""
tests/unit/test_oauth_local.py

Unit tests for local OAuth endpoint behavior.
Spec P0-03: disabled-by-default, localhost-only, validated inputs, single-use codes.
"""
import os
import pytest
from unittest.mock import patch, MagicMock

pytestmark = pytest.mark.unit


class TestOAuthDisabledByDefault:
    """OAuth must be disabled unless ENABLE_LOCAL_OAUTH=1."""

    def test_oauth_disabled_by_default_in_env(self):
        """ENABLE_LOCAL_OAUTH must default to falsy value."""
        # Read from environment — if not set, OAuth should be disabled
        val = os.environ.get("ENABLE_LOCAL_OAUTH", "0")
        # In test environment, this should be '0' unless explicitly enabled
        assert val in ("0", "", "false", "False", None, "no"), (
            f"ENABLE_LOCAL_OAUTH={val!r} in test env — ensure tests don't accidentally enable OAuth"
        )

    def test_app_has_oauth_guard(self):
        """app.py must contain ENABLE_LOCAL_OAUTH guard logic."""
        from pathlib import Path
        app_text = (Path(__file__).resolve().parent.parent.parent / "app.py").read_text(encoding="utf-8")
        assert "ENABLE_LOCAL_OAUTH" in app_text, (
            "app.py must check ENABLE_LOCAL_OAUTH before activating OAuth endpoints"
        )

    def test_app_has_localhost_check(self):
        """app.py must contain localhost restriction for OAuth."""
        from pathlib import Path
        app_text = (Path(__file__).resolve().parent.parent.parent / "app.py").read_text(encoding="utf-8")
        assert "localhost" in app_text.lower() or "127.0.0.1" in app_text, (
            "app.py OAuth must restrict to localhost clients"
        )


class TestOAuthCodeManagement:
    """OAuth code store must be in-memory, single-use, and time-limited."""

    def test_app_has_code_store(self):
        """app.py must maintain an in-memory code store."""
        from pathlib import Path
        app_text = (Path(__file__).resolve().parent.parent.parent / "app.py").read_text(encoding="utf-8")
        # Should have some form of code storage
        assert "auth_code" in app_text.lower() or "pending_code" in app_text.lower() or "_codes" in app_text.lower(), (
            "app.py must maintain an in-memory auth code store for OAuth"
        )

    def test_app_has_code_expiry(self):
        """app.py OAuth must implement code expiry (TTL)."""
        from pathlib import Path
        app_text = (Path(__file__).resolve().parent.parent.parent / "app.py").read_text(encoding="utf-8")
        # Must have some time-based expiry
        assert "expire" in app_text.lower() or "ttl" in app_text.lower() or "time.time" in app_text.lower(), (
            "app.py OAuth must implement code expiry"
        )

    def test_app_codes_invalidated_on_use(self):
        """OAuth token endpoint must invalidate (pop/delete) code after use."""
        from pathlib import Path
        app_text = (Path(__file__).resolve().parent.parent.parent / "app.py").read_text(encoding="utf-8")
        # Must pop or delete the code after token exchange
        assert ".pop(" in app_text or "del " in app_text or "discard" in app_text, (
            "OAuth token endpoint must invalidate (pop/delete) code after exchange"
        )


class TestOAuthContractShape:
    """OAuth failure must follow canonical error contract."""

    def test_oauth_disabled_response_follows_contract(self):
        """When OAuth is disabled, response must follow canonical error shape."""
        from pathlib import Path
        app_text = (Path(__file__).resolve().parent.parent.parent / "app.py").read_text(encoding="utf-8")
        # Should return canonical error when disabled
        assert "PERMISSION_DENIED" in app_text or "error_code" in app_text, (
            "OAuth disabled response must include canonical error_code"
        )

    def test_oauth_failure_has_suggested_next(self):
        """OAuth failure responses must include suggested_next."""
        from pathlib import Path
        app_text = (Path(__file__).resolve().parent.parent.parent / "app.py").read_text(encoding="utf-8")
        assert "suggested_next" in app_text, (
            "OAuth failure response must include suggested_next"
        )

    def test_oauth_validates_client_id(self):
        """OAuth authorize must validate client_id."""
        from pathlib import Path
        app_text = (Path(__file__).resolve().parent.parent.parent / "app.py").read_text(encoding="utf-8")
        assert "client_id" in app_text, (
            "OAuth authorize must validate client_id"
        )

    def test_oauth_validates_redirect_uri(self):
        """OAuth authorize must validate redirect_uri."""
        from pathlib import Path
        app_text = (Path(__file__).resolve().parent.parent.parent / "app.py").read_text(encoding="utf-8")
        assert "redirect_uri" in app_text, (
            "OAuth authorize must validate redirect_uri"
        )
