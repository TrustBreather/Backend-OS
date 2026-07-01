#!/usr/bin/env python3
"""Project architecture gate for contract-first, boundary-first changes.

This checker is intentionally conservative. It does not try to prove every
runtime invariant statically; it verifies the project contracts that can drift
quietly during everyday edits: governance files, playbook shape, public UI
surface synchronization, structured UI error codes, and cross-boundary imports.
"""
from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

try:
    import yaml
except ImportError:  # pragma: no cover - dependency is declared in requirements.
    yaml = None


ROOT = Path(__file__).resolve().parent.parent

REQUIRED_GOVERNANCE_FILES = [
    "docs/PROJECT_ARCHITECTURE_RULES.md",
    "docs/UI_ENGINE_ANTI_DRIFT_PLAYBOOK.md",
    "playbooks/project_contract_first.v1.yaml",
    "playbooks/ui_engine_anti_drift.v1.yaml",
    "standalone_ui_engine/PROJECT_ARCHITECTURE_RULES.md",
    "standalone_ui_engine/UI_ENGINE_ANTI_DRIFT_PLAYBOOK.md",
]

REQUIRED_RULE_PHRASES = [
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

REQUIRED_PROJECT_SCOPES = {
    "api/**",
    "browser_bridge/**",
    "docs/**",
    "jobs/**",
    "mcp_sse_router.py",
    "playbooks/**",
    "schemas/**",
    "standalone_ui_engine/**",
    "tests/**",
    "ui_automation/**",
    "ui_computer_use/**",
}

REQUIRED_CORE_CONTRACTS = {
    "contract_first_public_api_before_implementation",
    "boundary_first_owner_module_owns_behavior",
    "test_gated_behavior_changes",
    "backward_compatibility_or_versioned_breaking_change",
    "rest_mcp_openapi_models_tests_stay_aligned",
    "state_changing_actions_have_preflight_safety_verify_trace_recovery",
    "errors_fail_closed_with_stable_code_and_suggested_next",
    "standalone_snapshots_carry_project_rules_when_refreshed",
    "preflight_runs_project_architecture_checker",
}

REQUIRED_FORBIDDEN_DRIFT = {
    "app_specific_shortcut",
    "keyword_hack",
    "raw_coordinate_path_as_primary_llm_interface",
    "importing_internal_modules_across_boundaries",
    "bypassing_preflight_safety_verification_trace_or_recovery",
    "schema_drift_between_rest_mcp_openapi_models_and_tests",
    "unverified_state_change",
}

REQUIRED_UI_OPENAPI_PATHS = {
    "/v1/ui/observe",
    "/v1/ui/click_element",
    "/v1/ui/type_text",
    "/v1/ui/wait_condition",
    "/v1/ui/verify",
    "/v1/ui/engine/step",
    "/v1/ui/engine/run",
    "/v1/ui/engine/context",
    "/v1/ui/engine/diagnose",
}

REQUIRED_UI_ERROR_CODES = {
    "TARGET_NOT_FOUND",
    "AMBIGUOUS_TARGET",
    "LOW_CONFIDENCE",
    "STALE_SNAPSHOT",
    "WINDOW_NOT_ACTIVE",
    "ACTION_BLOCKED_BY_POLICY",
    "CONFIRMATION_REQUIRED",
    "OCR_UNAVAILABLE",
    "UI_TREE_UNAVAILABLE",
    "SCREENSHOT_UNAVAILABLE",
    "ACTION_TIMEOUT",
    "VERIFY_FAILED",
    "RECOVERY_FAILED",
    "INVALID_INPUT",
    "UNSUPPORTED_PLATFORM",
    "INTERNAL_ERROR",
}

MCP_ALLOWED_UI_RUNTIME_IMPORTS = {
    "ui_computer_use",
    "ui_computer_use.models",
    "ui_computer_use.engine.models",
    "ui_computer_use.public",
}

UI_ROUTER_ALLOWED_RUNTIME_IMPORTS = {
    "ui_computer_use",
    "ui_computer_use.public",
}

API_MODEL_ALLOWED_RUNTIME_IMPORTS = {
    "ui_computer_use",
    "ui_computer_use.models",
}


@dataclass(frozen=True)
class ArchitectureViolation:
    code: str
    path: str
    line: int | None
    message: str
    suggested_next: str

    def format(self) -> str:
        where = self.path if self.line is None else f"{self.path}:{self.line}"
        return f"{self.code} {where}: {self.message} suggested_next={self.suggested_next}"


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _violation(
    violations: list[ArchitectureViolation],
    code: str,
    path: str,
    message: str,
    *,
    line: int | None = None,
    suggested_next: str = "fix_architecture_contract",
) -> None:
    violations.append(
        ArchitectureViolation(
            code=code,
            path=path,
            line=line,
            message=message,
            suggested_next=suggested_next,
        )
    )


def _read_text(root: Path, relative_path: str) -> str | None:
    path = root / relative_path
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def _load_yaml(root: Path, relative_path: str, violations: list[ArchitectureViolation]) -> dict:
    if yaml is None:
        _violation(
            violations,
            "ARCH_YAML_UNAVAILABLE",
            relative_path,
            "PyYAML is required to validate architecture playbooks.",
            suggested_next="install_requirements",
        )
        return {}
    text = _read_text(root, relative_path)
    if text is None:
        _violation(violations, "ARCH_FILE_MISSING", relative_path, "Required playbook is missing.")
        return {}
    try:
        data = yaml.safe_load(text)
    except Exception as exc:
        _violation(
            violations,
            "ARCH_PLAYBOOK_PARSE_FAILED",
            relative_path,
            f"Playbook is not valid YAML: {exc}",
            suggested_next="fix_playbook_yaml",
        )
        return {}
    if not isinstance(data, dict):
        _violation(
            violations,
            "ARCH_PLAYBOOK_INVALID",
            relative_path,
            "Playbook must parse to an object.",
            suggested_next="fix_playbook_schema",
        )
        return {}
    return data


def check_governance_files(root: Path) -> list[ArchitectureViolation]:
    violations: list[ArchitectureViolation] = []
    for relative_path in REQUIRED_GOVERNANCE_FILES:
        if not (root / relative_path).is_file():
            _violation(violations, "ARCH_FILE_MISSING", relative_path, "Required governance file is missing.")

    text = (_read_text(root, "docs/PROJECT_ARCHITECTURE_RULES.md") or "").lower()
    for phrase in REQUIRED_RULE_PHRASES:
        if phrase not in text:
            _violation(
                violations,
                "ARCH_RULE_PHRASE_MISSING",
                "docs/PROJECT_ARCHITECTURE_RULES.md",
                f"Project architecture rules must mention {phrase!r}.",
                suggested_next="update_project_rules",
            )

    parent_playbook = (_read_text(root, "docs/UI_ENGINE_ANTI_DRIFT_PLAYBOOK.md") or "").lower()
    standalone_playbook = (
        _read_text(root, "standalone_ui_engine/UI_ENGINE_ANTI_DRIFT_PLAYBOOK.md") or ""
    ).lower()
    if "project_architecture_rules.md" not in parent_playbook:
        _violation(
            violations,
            "ARCH_PARENT_RULE_NOT_REFERENCED",
            "docs/UI_ENGINE_ANTI_DRIFT_PLAYBOOK.md",
            "UI anti-drift playbook must extend the project architecture rules.",
            suggested_next="link_project_architecture_rules",
        )
    if "project_architecture_rules.md" not in standalone_playbook:
        _violation(
            violations,
            "ARCH_PARENT_RULE_NOT_REFERENCED",
            "standalone_ui_engine/UI_ENGINE_ANTI_DRIFT_PLAYBOOK.md",
            "Standalone anti-drift playbook must extend its project architecture rules.",
            suggested_next="link_project_architecture_rules",
        )
    return violations


def check_project_playbook(root: Path) -> list[ArchitectureViolation]:
    violations: list[ArchitectureViolation] = []
    data = _load_yaml(root, "playbooks/project_contract_first.v1.yaml", violations)
    if not data:
        return violations

    if data.get("playbook_id") != "project.contract_first_boundary_first":
        _violation(
            violations,
            "ARCH_PLAYBOOK_ID_INVALID",
            "playbooks/project_contract_first.v1.yaml",
            "Project playbook id changed unexpectedly.",
            suggested_next="restore_project_playbook_id_or_version_breaking_change",
        )

    scopes = set(data.get("scope", {}).get("applies_to", []))
    missing_scopes = sorted(REQUIRED_PROJECT_SCOPES - scopes)
    if missing_scopes:
        _violation(
            violations,
            "ARCH_PLAYBOOK_SCOPE_MISSING",
            "playbooks/project_contract_first.v1.yaml",
            f"Missing scope entries: {', '.join(missing_scopes)}.",
            suggested_next="update_project_playbook_scope",
        )

    contracts = set(data.get("core_contracts", []))
    missing_contracts = sorted(REQUIRED_CORE_CONTRACTS - contracts)
    if missing_contracts:
        _violation(
            violations,
            "ARCH_PLAYBOOK_CONTRACT_MISSING",
            "playbooks/project_contract_first.v1.yaml",
            f"Missing core contracts: {', '.join(missing_contracts)}.",
            suggested_next="update_project_playbook_contracts",
        )

    forbidden = set(data.get("forbidden_drift", []))
    missing_forbidden = sorted(REQUIRED_FORBIDDEN_DRIFT - forbidden)
    if missing_forbidden:
        _violation(
            violations,
            "ARCH_PLAYBOOK_FORBIDDEN_DRIFT_MISSING",
            "playbooks/project_contract_first.v1.yaml",
            f"Missing forbidden drift entries: {', '.join(missing_forbidden)}.",
            suggested_next="update_project_playbook_forbidden_drift",
        )
    return violations


def check_preflight_gate(root: Path) -> list[ArchitectureViolation]:
    violations: list[ArchitectureViolation] = []
    text = _read_text(root, "tools/preflight.py") or ""
    if "check_project_architecture.py" not in text:
        _violation(
            violations,
            "ARCH_PREFLIGHT_RULEBOOK_DISABLED",
            "tools/preflight.py",
            "Preflight must run the project architecture checker as a required gate.",
            suggested_next="wire_project_architecture_checker_into_preflight",
        )
    return violations


def _iter_imports(path: Path) -> Iterable[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue
            if node.module:
                yield node.lineno, node.module


def _is_api_router(rel_path: str) -> bool:
    return rel_path.startswith("api/routers/") and rel_path.endswith(".py")


def _is_standalone_api_router(rel_path: str) -> bool:
    return rel_path.startswith("standalone_ui_engine/api/routers/") and rel_path.endswith(".py")


def _is_non_ui_api_router(rel_path: str) -> bool:
    return (_is_api_router(rel_path) or _is_standalone_api_router(rel_path)) and not rel_path.endswith("/ui.py")


def _module_is_any(module: str, prefixes: tuple[str, ...]) -> bool:
    return any(module == prefix or module.startswith(f"{prefix}.") for prefix in prefixes)


def check_python_boundaries(root: Path) -> list[ArchitectureViolation]:
    violations: list[ArchitectureViolation] = []
    files = [
        *root.glob("api/**/*.py"),
        *root.glob("standalone_ui_engine/api/**/*.py"),
        root / "mcp_sse_router.py",
        root / "standalone_ui_engine/mcp_sse_router.py",
        root / "api/models.py",
        root / "standalone_ui_engine/api/models.py",
    ]
    seen: set[Path] = set()

    for path in files:
        if not path.is_file() or path in seen:
            continue
        seen.add(path)
        rel_path = _rel(path, root)
        try:
            imports = list(_iter_imports(path))
        except SyntaxError as exc:
            _violation(
                violations,
                "ARCH_PYTHON_PARSE_FAILED",
                rel_path,
                f"Python file could not be parsed: {exc.msg}",
                line=exc.lineno,
                suggested_next="fix_python_syntax",
            )
            continue

        for line, module in imports:
            if rel_path in {"mcp_sse_router.py", "standalone_ui_engine/mcp_sse_router.py"}:
                if module.startswith("ui_computer_use") and module not in MCP_ALLOWED_UI_RUNTIME_IMPORTS:
                    _violation(
                        violations,
                        "ARCH_MCP_PRIVATE_UI_IMPORT",
                        rel_path,
                        f"MCP router may only import UI public models/facade, got {module!r}.",
                        line=line,
                        suggested_next="move_behavior_to_ui_router_or_public_runtime_contract",
                    )
                if _module_is_any(module, ("ui_automation", "browser_bridge")):
                    _violation(
                        violations,
                        "ARCH_MCP_ADAPTER_BYPASS",
                        rel_path,
                        f"MCP router must dispatch through public REST/UI contracts, got {module!r}.",
                        line=line,
                        suggested_next="route_through_public_ui_contract",
                    )

            if rel_path in {"api/routers/ui.py", "standalone_ui_engine/api/routers/ui.py"}:
                if module.startswith("ui_computer_use") and module not in UI_ROUTER_ALLOWED_RUNTIME_IMPORTS:
                    _violation(
                        violations,
                        "ARCH_UI_ROUTER_PRIVATE_RUNTIME_IMPORT",
                        rel_path,
                        f"UI router must import UI runtime through ui_computer_use.public, got {module!r}.",
                        line=line,
                        suggested_next="import_from_ui_computer_use_public",
                    )

            if rel_path in {"api/models.py", "standalone_ui_engine/api/models.py"}:
                if module.startswith("ui_computer_use") and module not in API_MODEL_ALLOWED_RUNTIME_IMPORTS:
                    _violation(
                        violations,
                        "ARCH_API_MODEL_RUNTIME_IMPORT",
                        rel_path,
                        f"API models may only re-export public UI models, got {module!r}.",
                        line=line,
                        suggested_next="move_runtime_import_to_public_contract_adapter",
                    )

            if _is_non_ui_api_router(rel_path) and _module_is_any(
                module, ("ui_computer_use", "ui_automation", "browser_bridge")
            ):
                _violation(
                    violations,
                    "ARCH_WRONG_ROUTER_UI_IMPORT",
                    rel_path,
                    f"Non-UI router imported UI behavior module {module!r}.",
                    line=line,
                    suggested_next="move_ui_behavior_to_api_routers_ui_or_owner_module",
                )

    return violations


# ---------------------------------------------------------------------------
# P0-04: device_plane boundary enforcement
# ---------------------------------------------------------------------------

def check_device_plane_boundaries(root: Path) -> list[ArchitectureViolation]:
    """
    device_plane/** must NOT import from app or api.routers.*.
    Allowed: api.models, jobs.plan_service, utils.*
    """
    import re
    violations: list[ArchitectureViolation] = []
    for path in root.glob("device_plane/**/*.py"):
        rel_path = _rel(path, root)
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = source.splitlines()
        for i, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if re.search(r'\bfrom\s+app\s+import\b|\bimport\s+app\b', stripped):
                _violation(
                    violations,
                    "ARCH_DEVICE_PLANE_APP_IMPORT",
                    rel_path,
                    "device_plane module imports from 'app'. Use jobs.plan_service instead.",
                    line=i,
                    suggested_next="move_to_jobs_plan_service",
                )
            if re.search(r'\bfrom\s+api\.routers\b|\bimport\s+api\.routers\b', stripped):
                _violation(
                    violations,
                    "ARCH_DEVICE_PLANE_ROUTER_IMPORT",
                    rel_path,
                    "device_plane module imports from api.routers. Use api.models or jobs.plan_service.",
                    line=i,
                    suggested_next="use_api_models_or_jobs_plan_service",
                )
    return violations


# ---------------------------------------------------------------------------
# P0-01/P0-02: No hardcoded bypasses or commented security exits
# ---------------------------------------------------------------------------

_SECURITY_BYPASS_PATTERNS = [
    (r"#\s*sys\.exit", "Commented-out sys.exit in security path"),
    (r"dummy_auth_code", "Dummy auth code in production path"),
    (r"bypass.*integrity", "Integrity bypass comment in code"),
]

RUNTIME_FILES_TO_SCAN = [
    "app.py",
    "core/security.py",
]


def check_no_hardcoded_bypasses(root: Path) -> list[ArchitectureViolation]:
    """Scan runtime files for hardcoded bypasses and commented security exits."""
    import re
    violations: list[ArchitectureViolation] = []
    for rel_path in RUNTIME_FILES_TO_SCAN:
        path = root / rel_path
        if not path.exists():
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            for pattern, description in _SECURITY_BYPASS_PATTERNS:
                if re.search(pattern, line, re.IGNORECASE):
                    _violation(
                        violations,
                        "ARCH_SECURITY_BYPASS_DETECTED",
                        rel_path,
                        f"{description}: {line.strip()[:80]}",
                        line=i,
                        suggested_next="remove_bypass_and_fix_fail_closed",
                    )
    return violations


# ---------------------------------------------------------------------------
# P0-05: Router failure paths — flag bare HTTPException string details
# ---------------------------------------------------------------------------

ROUTER_FILES_TO_AUDIT = [
    "api/routers/commands.py",
    "api/routers/fs.py",
]


def check_router_error_contract(root: Path) -> list[ArchitectureViolation]:
    """
    Router failure paths should use canonical error_contract, not ad-hoc string details.
    Best-effort: flags HTTPException with bare string or f-string detail.
    """
    import re
    violations: list[ArchitectureViolation] = []
    bare_patterns = [
        (r'HTTPException\s*\(\s*status_code\s*=\s*\d+\s*,\s*detail\s*=\s*"', "HTTPException with bare string detail"),
        (r'HTTPException\s*\(\s*status_code\s*=\s*\d+\s*,\s*detail\s*=\s*f"', "HTTPException with f-string detail"),
    ]
    for rel_path in ROUTER_FILES_TO_AUDIT:
        path = root / rel_path
        if not path.exists():
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            for pattern, description in bare_patterns:
                if re.search(pattern, stripped, re.IGNORECASE):
                    _violation(
                        violations,
                        "ARCH_ROUTER_BARE_ERROR",
                        rel_path,
                        f"{description}: {stripped[:80]}",
                        line=i,
                        suggested_next="use_api_error_contract_error_response",
                    )
    return violations


def check_ui_error_contract(root: Path) -> list[ArchitectureViolation]:

    violations: list[ArchitectureViolation] = []
    for relative_prefix in ("ui_computer_use", "standalone_ui_engine/ui_computer_use"):
        models_path = f"{relative_prefix}/models.py"
        errors_path = f"{relative_prefix}/errors.py"
        models_text = _read_text(root, models_path) or ""
        errors_text = _read_text(root, errors_path) or ""
        try:
            tree = ast.parse(errors_text, filename=errors_path)
        except SyntaxError as exc:
            _violation(
                violations,
                "ARCH_PYTHON_PARSE_FAILED",
                errors_path,
                f"Python file could not be parsed: {exc.msg}",
                line=exc.lineno,
                suggested_next="fix_python_syntax",
            )
            continue

        suggested_codes: set[str] = set()
        for node in ast.walk(tree):
            value: ast.AST | None = None
            if isinstance(node, ast.Assign):
                names = {target.id for target in node.targets if isinstance(target, ast.Name)}
                if "_SUGGESTED_NEXT" in names:
                    value = node.value
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if node.target.id == "_SUGGESTED_NEXT":
                    value = node.value

            if isinstance(value, ast.Dict):
                for key in value.keys:
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        suggested_codes.add(key.value)

        for code in sorted(REQUIRED_UI_ERROR_CODES):
            if f'"{code}"' not in models_text:
                _violation(
                    violations,
                    "ARCH_UI_ERROR_CODE_MISSING_FROM_MODEL",
                    models_path,
                    f"UIErrorCode must include {code}.",
                    suggested_next="sync_ui_error_model",
                )
            if code not in suggested_codes:
                _violation(
                    violations,
                    "ARCH_UI_ERROR_SUGGESTED_NEXT_MISSING",
                    errors_path,
                    f"UI error code {code} must have a canonical suggested_next.",
                    suggested_next="sync_ui_error_suggested_next",
                )
    return violations


def check_public_ui_surface(root: Path) -> list[ArchitectureViolation]:
    violations: list[ArchitectureViolation] = []
    data = _load_yaml(root, "openapi_kernel_only.yaml", violations)
    if data:
        paths = set((data.get("paths") or {}).keys())
        missing_paths = sorted(REQUIRED_UI_OPENAPI_PATHS - paths)
        if missing_paths:
            _violation(
                violations,
                "ARCH_OPENAPI_UI_PATH_MISSING",
                "openapi_kernel_only.yaml",
                f"Missing UI v2 paths: {', '.join(missing_paths)}.",
                suggested_next="sync_openapi_ui_contract",
            )

    router_text = _read_text(root, "api/routers/ui.py") or ""
    for path in sorted(REQUIRED_UI_OPENAPI_PATHS):
        route_literal = f'"{path}"'
        if route_literal not in router_text:
            _violation(
                violations,
                "ARCH_REST_UI_ROUTE_MISSING",
                "api/routers/ui.py",
                f"REST router does not expose {path}.",
                suggested_next="sync_rest_ui_contract",
            )
    return violations


def run_architecture_checks(root: Path | None = None) -> list[ArchitectureViolation]:
    root = root or ROOT
    checks = [
        check_governance_files,
        check_project_playbook,
        check_preflight_gate,
        check_python_boundaries,
        check_ui_error_contract,
        check_public_ui_surface,
        # P0-04: connector runtime boundary
        check_device_plane_boundaries,
        # P0-01/P0-02: no hardcoded bypasses
        check_no_hardcoded_bypasses,
        # P0-05: router canonical error contract
        check_router_error_contract,
    ]
    violations: list[ArchitectureViolation] = []
    for check in checks:
        violations.extend(check(root))
    return violations


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate Backend-OS project architecture contracts.")
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root to validate.")
    args = parser.parse_args()

    root = args.root.resolve()
    violations = run_architecture_checks(root)
    if violations:
        print("Project architecture check failed:")
        for violation in violations:
            print(f"  - {violation.format()}")
        return 1

    print("Project architecture check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
