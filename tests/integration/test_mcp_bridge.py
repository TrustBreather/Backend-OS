"""
tests/integration/test_mcp_bridge.py

Integration tests for MCP SSE router.
Verifies MCP bridge module boundary — must NOT dispatch through app.py directly.
"""
import pytest
from pathlib import Path

pytestmark = [pytest.mark.integration]

ROOT = Path(__file__).resolve().parent.parent.parent


class TestMCPBridgeImport:
    """MCP SSE router must import cleanly."""

    def test_mcp_sse_router_importable(self):
        """mcp_sse_router must import without error (mocked dependencies)."""
        try:
            import mcp_sse_router
            assert mcp_sse_router is not None
        except ImportError as e:
            pytest.fail(f"mcp_sse_router is not importable after core dependency installation: {e}")

    def test_mcp_sse_router_exists(self):
        """mcp_sse_router.py must exist in repo root."""
        assert (ROOT / "mcp_sse_router.py").exists(), "mcp_sse_router.py must exist"


class TestMCPBridgeBoundary:
    """MCP router must not bypass public UI contracts."""

    def test_mcp_router_no_private_browser_bridge(self):
        """mcp_sse_router.py must not import browser_bridge internals directly."""
        mcp_text = (ROOT / "mcp_sse_router.py").read_text(encoding="utf-8")
        import re
        lines = mcp_text.splitlines()
        for i, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            # Check for direct browser_bridge private imports
            if re.search(r'\bfrom\s+browser_bridge\._', stripped):
                pytest.fail(
                    f"mcp_sse_router.py line {i} imports browser_bridge private module: {stripped}"
                )

    def test_mcp_sse_path_exists_in_visibility(self):
        """MCP SSE endpoint must be classified as internal in endpoint_visibility.yaml."""
        try:
            import yaml
        except ImportError:
            pytest.skip("PyYAML not available")
        visibility_path = ROOT / "api" / "endpoint_visibility.yaml"
        data = yaml.safe_load(visibility_path.read_text(encoding="utf-8"))
        internal = [p.strip().lower() for p in (data.get("internal") or [])]
        assert "/mcp/sse" in internal, (
            "/mcp/sse must be classified as 'internal' in api/endpoint_visibility.yaml"
        )
