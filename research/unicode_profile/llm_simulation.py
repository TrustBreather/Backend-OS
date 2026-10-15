"""Deterministic LLM-output simulation for the Unicode Batch profile.

This is not a model benchmark.  It plays the model role by emitting canonical
and plausible malformed tool-call strings, then measures boundary parsing and
the existing schema gate without executing any tool.
"""

from __future__ import annotations

import json
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from bridge_core.native_protocol import iter_native_tool_blocks
from bridge_core.parsers import NativeGrammarError, parse_grammar_to_json
from bridge_core.tool_schema import validate_tool_arguments


PROFILE = "unicode_batch_v1"

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "command": {"type": "string"},
                    "shell": {"type": "string"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fs_list",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "path": {"type": "string"},
                    "recursive": {"type": "boolean"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "batch_demo",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "users": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "name": {"type": "string"},
                                "age": {"type": "integer"},
                                "tags": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                            },
                            "required": ["name"],
                        },
                    },
                    "matrix": {
                        "type": "array",
                        "items": {
                            "type": "array",
                            "items": {"type": "integer"},
                        },
                    },
                },
                "required": ["items"],
            },
        },
    },
]


@dataclass(frozen=True)
class SimCase:
    case_id: str
    output: str
    expected: str


CASES = [
    SimCase(
        "scalar_fullwidth_cdata",
        ":::tool run_command\ncommand=「\nGet-ChildItem\n:::\n」\nshell=powershell\n:::",
        "pass",
    ),
    SimCase(
        "scalar_array",
        ":::tool batch_demo\nitems=＠\n＋alpha\n＋beta\n－\n:::",
        "pass",
    ),
    SimCase(
        "empty_array",
        ":::tool batch_demo\nitems=＠\n－\n:::",
        "pass",
    ),
    SimCase(
        "object_array",
        ":::tool batch_demo\nitems=＠\n－\nusers=＠\n＋\nname=Alice\nage=30\n＋\nname=Bob\nage=25\n－\n:::",
        "pass",
    ),
    SimCase(
        "nested_array",
        ":::tool batch_demo\nitems=＠\n－\nmatrix=＠\n＋＠\n＋1\n＋2\n－\n＋＠\n＋3\n＋4\n－\n－\n:::",
        "pass",
    ),
    SimCase(
        "nested_object_array",
        ":::tool batch_demo\nitems=＠\n－\nusers=＠\n＋\nname=Alice\ntags=＠\n＋admin\n＋editor\n－\n－\n:::",
        "pass",
    ),
    SimCase(
        "two_independent_tool_blocks",
        ":::tool run_command\ncommand=Get-ChildItem\n:::\n\n:::tool fs_list\npath=C:\\\\workspace\nrecursive=true\n:::",
        "pass",
    ),
    SimCase(
        "ascii_lookalike",
        ":::tool batch_demo\nitems=@\n+alpha\n-\n:::",
        "reject",
    ),
    SimCase(
        "bare_ascii_plus",
        ":::tool batch_demo\nitems=＠\n+ alpha\n－\n:::",
        "reject",
    ),
    SimCase(
        "missing_scope_close",
        ":::tool batch_demo\nitems=＠\n＋alpha\n:::",
        "reject",
    ),
    SimCase(
        "unknown_field",
        ":::tool batch_demo\nitems=＠\n－\nunknown=value\n:::",
        "reject",
    ),
    SimCase(
        "wrong_object_shape",
        ":::tool batch_demo\nitems=＠\n－\nusers=＠\n＋Alice\n－\n:::",
        "reject",
    ),
    SimCase(
        "marker_like_cdata_payload",
        ":::tool run_command\ncommand=「\n＠\n＋not-a-scope\n－\n:::\n」\n:::",
        "pass",
    ),
    SimCase(
        "nfkc_lookalikes",
        unicodedata.normalize(
            "NFKC",
            ":::tool batch_demo\nitems=＠\n＋alpha\n－\n:::",
        ),
        "reject",
    ),
]


def _tool_map() -> dict[str, dict[str, Any]]:
    return {
        item["function"]["name"]: item
        for item in TOOLS
    }


def evaluate(case: SimCase) -> dict[str, Any]:
    blocks = list(iter_native_tool_blocks(case.output))
    if not blocks:
        return {
            "case_id": case.case_id,
            "expected": case.expected,
            "actual": "reject",
            "pass": case.expected == "reject",
            "reason": "no complete native block",
        }

    tool_map = _tool_map()
    errors: list[str] = []
    parsed_calls = 0
    for block in blocks:
        if block.tool_name not in tool_map:
            errors.append(f"unknown tool {block.tool_name}")
            continue
        try:
            arguments = parse_grammar_to_json(
                block.body.strip(),
                syntax_version=PROFILE,
                allow_batch=True,
            )
        except (NativeGrammarError, ValueError) as exc:
            errors.append(str(exc))
            continue
        schema_error = validate_tool_arguments(
            TOOLS,
            block.tool_name,
            arguments,
            phase="shape",
        )
        if schema_error is not None:
            errors.append(str(schema_error))
            continue
        parsed_calls += 1

    actual = "pass" if not errors and parsed_calls == len(blocks) else "reject"
    return {
        "case_id": case.case_id,
        "expected": case.expected,
        "actual": actual,
        "pass": actual == case.expected,
        "blocks": len(blocks),
        "parsed_calls": parsed_calls,
        "errors": errors,
    }


def main() -> None:
    results = [evaluate(case) for case in CASES]
    print(
        json.dumps(
            {
                "profile": PROFILE,
                "mode": "deterministic_llm_output_simulation",
                "tool_execution": "none",
                "total": len(results),
                "passed": sum(item["pass"] for item in results),
                "failed": sum(not item["pass"] for item in results),
                "results": results,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
