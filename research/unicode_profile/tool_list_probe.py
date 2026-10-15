"""Probe the proposed grammar against the current Beta tool list.

This is research-only. It validates syntax and a small schema projection
without importing or changing production tool execution code.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from prototype import (
    ASCII_CDATA_CLOSE,
    ASCII_CDATA_OPEN,
    UNICODE_CDATA_CLOSE,
    UNICODE_CDATA_OPEN,
    UnicodeGrammarError,
    parse_tool,
)


TOOLS = {
    "run_command": {
        "required": {"command"},
        "properties": {
            "command": str,
            "shell": str,
            "cwd": str,
            "timeout_sec": int,
            "requires_admin": bool,
        },
    },
    "fs_list": {
        "required": {"path"},
        "properties": {
            "path": str,
            "pattern": str,
            "recursive": bool,
            "directories_only": bool,
        },
    },
    "fs_read": {
        "required": {"path"},
        "properties": {
            "path": str,
            "start_line": int,
            "end_line": int,
            "max_bytes": int,
            "include_line_numbers": bool,
        },
    },
    "fs_search": {
        "required": {"query"},
        "properties": {
            "query": str,
            "path": str,
            "is_regex": bool,
            "case_sensitive": bool,
            "file_pattern": str,
        },
    },
}


VALID_CASES = [
    (
        "run_command",
        "unicode_batch_ascii_cdata",
        ":::tool run_command\n"
        "command=<![CDATA[\nGet-ChildItem\nGet-Content README.md\n]]>\n"
        "shell=powershell\ncwd=C:\\workspace\ntimeout_sec=30\nrequires_admin=false\n:::",
        ASCII_CDATA_OPEN,
        ASCII_CDATA_CLOSE,
    ),
    (
        "run_command",
        "unicode_batch_unicode_cdata",
        ":::tool run_command\n"
        "command=「\nGet-ChildItem\nGet-Content README.md\n」\n"
        "shell=powershell\ncwd=C:\\workspace\ntimeout_sec=30\nrequires_admin=false\n:::",
        UNICODE_CDATA_OPEN,
        UNICODE_CDATA_CLOSE,
    ),
    (
        "fs_list",
        "direct",
        ":::tool fs_list\npath=C:\\workspace\npattern=*.py\nrecursive=true\ndirectories_only=false\n:::",
        None,
        None,
    ),
    (
        "fs_read",
        "direct",
        ":::tool fs_read\npath=C:\\workspace\\README.md\nstart_line=1\nend_line=50\nmax_bytes=262144\ninclude_line_numbers=true\n:::",
        None,
        None,
    ),
    (
        "fs_search",
        "direct",
        ":::tool fs_search\nquery=TODO\npath=C:\\workspace\nis_regex=false\ncase_sensitive=true\nfile_pattern=*.py\n:::",
        None,
        None,
    ),
]


INVALID_CASES = [
    (
        "run_command_missing_close",
        ":::tool run_command\ncommand=Get-ChildItem\n",
        None,
        None,
    ),
    (
        "fs_list_unknown_field",
        ":::tool fs_list\npath=C:\\workspace\nunknown=value\n:::",
        None,
        None,
    ),
    (
        "fs_read_wrong_boolean",
        ":::tool fs_read\npath=C:\\workspace\\README.md\ninclude_line_numbers=maybe\n:::",
        None,
        None,
    ),
]


def _validate(tool_name: str, args: dict[str, Any]) -> list[str]:
    schema = TOOLS[tool_name]
    errors = []
    missing = schema["required"] - set(args)
    errors.extend(f"missing:{field}" for field in sorted(missing))
    unknown = set(args) - set(schema["properties"])
    errors.extend(f"unknown:{field}" for field in sorted(unknown))
    for field, expected in schema["properties"].items():
        if field not in args:
            continue
        value = args[field]
        if expected is int and isinstance(value, bool):
            errors.append(f"type:{field}")
        elif not isinstance(value, expected):
            errors.append(f"type:{field}")
    return errors


def run_probe() -> dict[str, Any]:
    valid_results = []
    for tool_name, variant, text, cdata_open, cdata_close in VALID_CASES:
        try:
            args = parse_tool(
                text,
                cdata_open=cdata_open or UNICODE_CDATA_OPEN,
                cdata_close=cdata_close or UNICODE_CDATA_CLOSE,
            )
            errors = _validate(tool_name, args)
            valid_results.append(
                {
                    "tool": tool_name,
                    "variant": variant,
                    "passed": not errors,
                    "field_count": len(args),
                    "schema_errors": errors,
                }
            )
        except Exception as exc:
            valid_results.append(
                {
                    "tool": tool_name,
                    "variant": variant,
                    "passed": False,
                    "error": str(exc),
                }
            )

    invalid_results = []
    for case_id, text, cdata_open, cdata_close in INVALID_CASES:
        try:
            tool_name = text.split(":::tool ", 1)[1].split("\n", 1)[0]
            args = parse_tool(
                text,
                cdata_open=cdata_open or UNICODE_CDATA_OPEN,
                cdata_close=cdata_close or UNICODE_CDATA_CLOSE,
            )
            errors = _validate(tool_name, args)
            invalid_results.append(
                {
                    "id": case_id,
                    "rejected": bool(errors),
                    "schema_errors": errors,
                }
            )
        except UnicodeGrammarError as exc:
            invalid_results.append(
                {"id": case_id, "rejected": True, "grammar_error": str(exc)}
            )
        except Exception as exc:
            invalid_results.append(
                {"id": case_id, "rejected": True, "error": str(exc)}
            )

    array_parameters = [
        tool_name
        for tool_name, schema in TOOLS.items()
        if any(value is list for value in schema["properties"].values())
    ]

    return {
        "production_profile_registered": False,
        "tool_count": len(TOOLS),
        "tools": sorted(TOOLS),
        "array_parameters_in_sample_tool_list": array_parameters,
        "valid_cases": valid_results,
        "invalid_cases": invalid_results,
        "valid_passed": sum(item["passed"] for item in valid_results),
        "valid_total": len(valid_results),
        "invalid_rejected": sum(item["rejected"] for item in invalid_results),
        "invalid_total": len(invalid_results),
        "array_marker_coverage": "NOT_COVERED"
        if not array_parameters
        else "COVERED",
        "prototype_limit": "No production schema/tool execution side effects.",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = run_probe()
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    print(rendered, end="")
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    return 0 if report["valid_passed"] == report["valid_total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
