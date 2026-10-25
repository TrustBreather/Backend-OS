"""Regression tests for the customer-facing documentation allowlist."""

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
PUBLIC_DOCS = ROOT / "public_docs"
EXPECTED_PUBLIC_DOCS = {
    "README_CLIENT.md",
    "README_MCP.md",
    "client-openapi.yaml",
}


def test_public_docs_are_an_exact_allowlist():
    actual = {
        path.relative_to(PUBLIC_DOCS).as_posix()
        for path in PUBLIC_DOCS.rglob("*")
        if path.is_file()
    }
    assert actual == EXPECTED_PUBLIC_DOCS


def test_public_docs_do_not_contain_credentials_or_internal_route_catalogues():
    forbidden_fragments = (
        "gpt_agent_token=",
        "authorization: bearer {token}",
        "/v1/swarm/",
        "c:\\users\\",
        "d:\\",
        "docs/",
    )
    for path in PUBLIC_DOCS.iterdir():
        if not path.is_file():
            continue
        content = path.read_text(encoding="utf-8").lower()
        for fragment in forbidden_fragments:
            assert fragment not in content, f"{fragment!r} leaked into {path.name}"


def test_public_openapi_contains_only_customer_routes():
    document = yaml.safe_load(
        (PUBLIC_DOCS / "client-openapi.yaml").read_text(encoding="utf-8")
    )
    assert set(document["paths"]) == {
        "/health",
        "/v1/models",
        "/v1/chat/completions",
    }
    assert not any(path.startswith("/v1/swarm/") for path in document["paths"])


def test_build_spec_does_not_bundle_internal_docs_tree():
    spec = (ROOT / "build.spec").read_text(encoding="utf-8")
    assert 'ROOT / "docs"' not in spec
    assert '"openapi_kernel_only.yaml"' not in spec
    assert '"public_docs"' in spec
    assert '"README_CLIENT.md"' in spec


def test_setup_extracts_only_public_docs_and_does_not_print_token():
    setup_source = (ROOT / "setup_files.py").read_text(encoding="utf-8")
    assert "extract_public_docs(setup_dir, force_refresh=True)" in setup_source
    assert "Token của bạn là:" not in setup_source
