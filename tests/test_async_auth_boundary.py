import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_swarm_async_routes_do_not_call_sync_auth_directly():
    tree = ast.parse(
        (ROOT / "swarm" / "endpoints.py").read_text(encoding="utf-8")
    )

    violations = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        for child in ast.walk(node):
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Name)
                and child.func.id == "auth_dep"
            ):
                violations.append(f"{node.name}:{child.lineno}")

    assert violations == []
