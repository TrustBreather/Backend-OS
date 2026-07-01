"""
tests/contract/test_openapi_sync.py

Contract tests: verify check_openapi_sync tool is functional and that
api/endpoint_visibility.yaml is structurally correct.
"""
import pytest
import sys
from pathlib import Path

pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parent.parent.parent


def _load_check_openapi_sync():
    """Import check_openapi_sync via sys.path so dataclasses work correctly."""
    tools_dir = str(ROOT / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import importlib
    mod = importlib.import_module("check_openapi_sync")
    return mod


class TestOpenAPISyncTool:
    """check_openapi_sync.py must be importable and runnable."""

    def test_check_openapi_sync_importable(self):
        """check_openapi_sync tool must import without error."""
        mod = _load_check_openapi_sync()
        assert hasattr(mod, "check_openapi_sync"), "check_openapi_sync function must exist"
        assert hasattr(mod, "_normalize_path"), "_normalize_path must exist"

    def test_normalize_path_strips_trailing_slash(self):
        """Path normalization must strip trailing slash."""
        mod = _load_check_openapi_sync()
        assert mod._normalize_path("/v1/jobs/") == "/v1/jobs"
        assert mod._normalize_path("/V1/FS/READ") == "/v1/fs/read"

    def test_normalize_path_handles_param(self):
        """Path normalization must normalize {param} style."""
        mod = _load_check_openapi_sync()
        # :param syntax -> {param}
        assert mod._normalize_path("/v1/devices/:device_id") == "/v1/devices/{device_id}"

    def test_endpoint_visibility_yaml_has_public_section(self):
        """endpoint_visibility.yaml must have a non-empty public section."""
        try:
            import yaml
        except ImportError:
            pytest.skip("PyYAML not available")
        visibility_path = ROOT / "api" / "endpoint_visibility.yaml"
        data = yaml.safe_load(visibility_path.read_text(encoding="utf-8"))
        assert data.get("public"), "public section must be non-empty"
        assert len(data["public"]) >= 10, "Expected at least 10 classified public endpoints"

    def test_endpoint_visibility_yaml_has_internal_section(self):
        """endpoint_visibility.yaml must have an internal section."""
        try:
            import yaml
        except ImportError:
            pytest.skip("PyYAML not available")
        visibility_path = ROOT / "api" / "endpoint_visibility.yaml"
        data = yaml.safe_load(visibility_path.read_text(encoding="utf-8"))
        assert data.get("internal"), "internal section must be non-empty"

    def test_no_path_appears_in_both_public_and_internal(self):
        """No path must appear in both public and internal sections."""
        try:
            import yaml
        except ImportError:
            pytest.skip("PyYAML not available")
        visibility_path = ROOT / "api" / "endpoint_visibility.yaml"
        data = yaml.safe_load(visibility_path.read_text(encoding="utf-8"))
        public = {p.strip().lower() for p in (data.get("public") or [])}
        internal = {p.strip().lower() for p in (data.get("internal") or [])}
        overlap = public & internal
        assert not overlap, f"Paths in both public and internal: {overlap}"

    def test_check_openapi_sync_returns_list(self):
        """check_openapi_sync() must return a list of violations (possibly empty)."""
        mod = _load_check_openapi_sync()
        violations = mod.check_openapi_sync(ROOT)
        assert isinstance(violations, list), "check_openapi_sync() must return list"
