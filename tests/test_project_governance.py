from __future__ import annotations

import unittest
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - dependency is expected in project envs.
    yaml = None


ROOT = Path(__file__).resolve().parents[1]


class TestProjectArchitectureRules(unittest.TestCase):
    def test_required_governance_files_exist(self):
        required = [
            "docs/PROJECT_ARCHITECTURE_RULES.md",
            "docs/UI_ENGINE_ANTI_DRIFT_PLAYBOOK.md",
            "playbooks/project_contract_first.v1.yaml",
            "playbooks/ui_engine_anti_drift.v1.yaml",
            "standalone_ui_engine/PROJECT_ARCHITECTURE_RULES.md",
            "standalone_ui_engine/UI_ENGINE_ANTI_DRIFT_PLAYBOOK.md",
        ]

        missing = [path for path in required if not (ROOT / path).is_file()]
        self.assertEqual(missing, [])

    def test_project_rules_cover_non_negotiable_contracts(self):
        text = (ROOT / "docs/PROJECT_ARCHITECTURE_RULES.md").read_text(encoding="utf-8").lower()
        required_phrases = [
            "contract-first",
            "boundary-first",
            "test-gated",
            "public contract",
            "preflight",
            "safety",
            "verify",
            "trace",
            "recovery",
            "fail-closed",
            "suggested_next",
            "backward compatible",
            "versioned",
            "raw screen coordinates",
            "keyword hacks",
            "app-specific shortcuts",
        ]

        missing = [phrase for phrase in required_phrases if phrase not in text]
        self.assertEqual(missing, [])

    def test_ui_playbooks_extend_project_rules(self):
        parent_text = (ROOT / "docs/UI_ENGINE_ANTI_DRIFT_PLAYBOOK.md").read_text(encoding="utf-8").lower()
        standalone_text = (ROOT / "standalone_ui_engine/UI_ENGINE_ANTI_DRIFT_PLAYBOOK.md").read_text(
            encoding="utf-8"
        ).lower()

        self.assertIn("project_architecture_rules.md", parent_text)
        self.assertIn("project_architecture_rules.md", standalone_text)


@unittest.skipIf(yaml is None, "PyYAML is required for playbook parsing")
class TestProjectPlaybooks(unittest.TestCase):
    def _load(self, relative_path: str) -> dict:
        with (ROOT / relative_path).open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        self.assertIsInstance(data, dict)
        return data

    def test_project_playbook_is_parseable_and_scoped(self):
        data = self._load("playbooks/project_contract_first.v1.yaml")

        self.assertEqual(data["playbook_id"], "project.contract_first_boundary_first")
        applies_to = set(data["scope"]["applies_to"])
        for required_scope in {
            "api/**",
            "browser_bridge/**",
            "mcp_sse_router.py",
            "schemas/**",
            "standalone_ui_engine/**",
            "tests/**",
            "ui_computer_use/**",
        }:
            self.assertIn(required_scope, applies_to)

    def test_project_playbook_blocks_known_drift_classes(self):
        data = self._load("playbooks/project_contract_first.v1.yaml")
        forbidden = set(data["forbidden_drift"])

        for drift in {
            "app_specific_shortcut",
            "keyword_hack",
            "raw_coordinate_path_as_primary_llm_interface",
            "importing_internal_modules_across_boundaries",
            "bypassing_preflight_safety_verification_trace_or_recovery",
            "schema_drift_between_rest_mcp_openapi_models_and_tests",
            "unverified_state_change",
        }:
            self.assertIn(drift, forbidden)

    def test_project_playbook_requires_full_state_change_controls(self):
        data = self._load("playbooks/project_contract_first.v1.yaml")
        contracts = set(data["core_contracts"])
        review_gate = set(data["review_gate"]["must_answer_yes"])

        self.assertIn("state_changing_actions_have_preflight_safety_verify_trace_recovery", contracts)
        self.assertIn("errors_fail_closed_with_stable_code_and_suggested_next", contracts)
        self.assertIn("state_changes_have_preflight_safety_verify_trace_recovery", review_gate)
        self.assertIn("errors_fail_closed_with_code_and_suggested_next", review_gate)

    def test_ui_playbook_stays_parseable_and_ui_specific(self):
        data = self._load("playbooks/ui_engine_anti_drift.v1.yaml")

        self.assertEqual(data["playbook_id"], "ui_engine.anti_drift")
        self.assertIn("ui_computer_use/**", data["scope"]["applies_to"])
        self.assertIn("raw_coordinate_click_type_drag_scroll_as_primary_llm_path", data["forbidden_drift"])
        self.assertIn("rest_mcp_openapi_tests_stay_aligned", data["core_contracts"])


if __name__ == "__main__":
    unittest.main()
