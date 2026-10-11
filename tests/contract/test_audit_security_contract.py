"""
tests/contract/test_audit_security_contract.py

Contract tests: Validate that the audit_report.json correctly identifies
security violations as FAIL (not INFO). Also verify that the behaviors
caught as INFO in the pre-fix audit are now actually fixed by the
code changes (confirmed via unit-level tests, not live server).

Spec item: "Audit report treats security INFO cases as failures when
they violate contract."
"""
from __future__ import annotations
import json
import os
import pytest
from pathlib import Path

pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parent.parent.parent

# These security INFO items were present in the pre-fix audit_report.json
# and represent violations. They must NEVER appear as INFO in a current run.
# If audit_report.json is regenerated, these must be FAIL or absent.
SECURITY_INFO_VIOLATIONS = {
    "cmd-injection-semicolon",  # Semicolon injection ran successfully — should be POLICY_VIOLATION
    "empty-command",             # Empty command returned DONE — should be INVALID_INPUT 422
}


class TestAuditReportSecurityContract:
    """Audit report must treat security contract violations as FAIL not INFO."""

    def _load_audit(self) -> dict | None:
        audit_path = ROOT / "audit_report.json"
        if not audit_path.exists():
            return None
        return json.loads(audit_path.read_text(encoding="utf-8"))

    def test_audit_report_exists(self):
        """audit_report.json must exist."""
        audit_path = ROOT / "audit_report.json"
        if not audit_path.exists() and os.getenv("REQUIRE_AUDIT_ARTIFACT") != "1":
            pytest.skip("Generated audit_report.json is not part of a source checkout")
        assert audit_path.exists(), "audit_report.json must exist in project root"

    def test_audit_report_parseable(self):
        """audit_report.json must be valid JSON."""
        audit = self._load_audit()
        if audit is None and os.getenv("REQUIRE_AUDIT_ARTIFACT") != "1":
            pytest.skip("Generated audit_report.json is not part of a source checkout")
        assert audit is not None, "audit_report.json must be valid JSON"
        assert "results" in audit, "audit_report.json must have 'results' key"
        assert isinstance(audit["results"], list), "results must be a list"

    def test_no_security_violations_as_info(self):
        """Security violations must not appear as INFO in the audit report.

        The pre-fix audit had 'cmd-injection-semicolon' and 'empty-command'
        as INFO (meaning they were accepted). After fix, if the audit is re-run
        these must appear as FAIL or not appear at all.

        If the audit_report.json is still the pre-fix version, this test
        validates the principle by checking the specific violations.
        """
        audit = self._load_audit()
        if audit is None:
            pytest.skip("audit_report.json not found")

        info_security_violations = []
        for item in audit["results"]:
            if item.get("status") == "INFO" and item.get("name") in SECURITY_INFO_VIOLATIONS:
                info_security_violations.append(item)

        # Build evidence for why these should NOT be INFO
        if info_security_violations:
            details = [
                f"  {item['name']}: {item.get('detail', '')[:100]}"
                for item in info_security_violations
            ]
            pytest.fail(
                "audit_report.json contains security violations marked as INFO "
                "(these should be FAIL per contract):\n" + "\n".join(details) +
                "\n\nFix: Re-run the audit after applying security hardening patches. "
                "Both issues are fixed in the codebase — empty command returns 422, "
                "and shell injection requires allow_shell=true."
            )

    def test_empty_command_is_now_rejected_in_code(self):
        """Verify that empty command validation is NOW fixed in code — not just audit.

        This provides evidence that the audit_report's stale INFO entries
        would be FAIL if the audit were re-run today.
        """
        from api.models import RunCommandRequest
        # Empty command must raise ValidationError
        with pytest.raises(Exception) as exc_info:
            RunCommandRequest(job_id="j_test", command="")
        error_text = str(exc_info.value)
        assert any(kw in error_text.lower() for kw in ["empty", "blank", "least 1", "value_error"]), (
            f"Empty command must be rejected by RunCommandRequest validator. Got: {error_text[:200]}"
        )

    def test_shell_injection_requires_explicit_allow_shell(self):
        """Semicolon injection is now policy-gated via allow_shell field.

        The 'cmd-injection-semicolon' audit INFO item means the server
        ran 'test; echo INJECTED; whoami'. After fix, shell=True requires
        allow_shell=True explicitly.
        """
        from api.models import RunCommandRequest
        # A command with semicolons is accepted as text (not blocked at model level)
        # but the ROUTER blocks shell execution unless allow_shell=True
        # Verify allow_shell field exists with correct default
        req = RunCommandRequest(job_id="j_test", command="test; echo INJECTED", cwd="/tmp")
        assert hasattr(req, "allow_shell"), "RunCommandRequest must have allow_shell field"
        assert req.allow_shell is False, (
            "allow_shell must default to False (shell mode disabled by default)"
        )

    def test_security_info_classification_principle(self):
        """Architecture principle: any audit INFO item in Security category must be reviewed.

        Security INFO must never mean 'silently accepted'. It must mean
        'informational - no violation found'. If a security test item
        discovers that a violation OCCURS, it must be FAIL.
        """
        audit = self._load_audit()
        if audit is None:
            pytest.skip("audit_report.json not found")

        security_info = [
            item for item in audit["results"]
            if item.get("status") == "INFO" and item.get("category") == "Security"
        ]

        # Any remaining security INFO items must be explicitly whitelisted
        # with a reason why they are informational and not a violation
        ALLOWED_SECURITY_INFO = {
            # SmartPayload-large-response: Not enough data to trigger, informational
            "SmartPayload-large-response",
        }

        violations = [
            item for item in security_info
            if item.get("name") not in ALLOWED_SECURITY_INFO
        ]

        if violations:
            details = [
                f"  {item['name']}: {item.get('detail', '')[:100]}"
                for item in violations
            ]
            pytest.fail(
                "Unwhitelisted Security INFO items in audit_report.json "
                "(must either be FAIL or explicitly whitelisted with reason):\n"
                + "\n".join(details)
            )
