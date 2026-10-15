"""Run the isolated Unicode profile research corpus and emit evidence."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import unicodedata
from pathlib import Path
from typing import Any

from prototype import (
    ASCII_CDATA_CLOSE,
    ASCII_CDATA_OPEN,
    UNICODE_CDATA_CLOSE,
    UNICODE_CDATA_OPEN,
    UnicodeGrammarError,
    parse_body,
    parse_tool,
)


ROOT = Path(__file__).resolve().parent
CORPUS_PATH = ROOT / "corpus.json"
MARKERS = "＠＋－「」"
sys.path.insert(0, str(ROOT.parents[1]))


def _profile_state() -> dict[str, Any]:
    try:
        from bridge_core.native_grammar_profiles import resolve_native_grammar_profile

        profile = resolve_native_grammar_profile("unicode_batch_v1", strict=True)
        return {
            "experimental_profile_registered": profile.status == "experimental",
            "stable_profile_promoted": profile.status == "stable",
        }
    except Exception:
        return {
            "experimental_profile_registered": False,
            "stable_profile_promoted": False,
        }


def _variant_kwargs(variant: str) -> dict[str, str]:
    if variant == "unicode_batch_ascii_cdata":
        return {
            "cdata_open": ASCII_CDATA_OPEN,
            "cdata_close": ASCII_CDATA_CLOSE,
        }
    return {
        "cdata_open": UNICODE_CDATA_OPEN,
        "cdata_close": UNICODE_CDATA_CLOSE,
    }


def _run_corpus(corpus: dict[str, Any]) -> dict[str, Any]:
    valid_results = []
    for case in corpus["valid"]:
        kwargs = _variant_kwargs(case["variant"])
        try:
            actual = parse_body(case["body"], **kwargs)
            passed = actual == case["expected"]
            valid_results.append(
                {
                    "id": case["id"],
                    "passed": passed,
                    "actual": actual,
                    "expected": case["expected"],
                }
            )
        except Exception as exc:
            valid_results.append(
                {"id": case["id"], "passed": False, "error": repr(exc)}
            )

    invalid_results = []
    for case in corpus["invalid"]:
        kwargs = _variant_kwargs(case["variant"])
        try:
            parse_body(case["body"], **kwargs)
        except UnicodeGrammarError as exc:
            invalid_results.append(
                {
                    "id": case["id"],
                    "passed": case["error"].lower() in str(exc).lower(),
                    "error": str(exc),
                    "expected_error": case["error"],
                }
            )
        except Exception as exc:
            invalid_results.append(
                {"id": case["id"], "passed": False, "error": repr(exc)}
            )
        else:
            invalid_results.append(
                {
                    "id": case["id"],
                    "passed": False,
                    "error": "accepted invalid case",
                    "expected_error": case["error"],
                }
            )

    return {
        "valid": valid_results,
        "invalid": invalid_results,
        "valid_passed": sum(item["passed"] for item in valid_results),
        "valid_total": len(valid_results),
        "invalid_passed": sum(item["passed"] for item in invalid_results),
        "invalid_total": len(invalid_results),
    }


def _run_boundary_checks() -> dict[str, Any]:
    cases = [
        (
            "unicode_cdata_keeps_tool_close_literal",
            ":::tool run_command\ncommand=「\n:::\n＋not-a-tool\n」\n:::",
            {"command": ":::\n＋not-a-tool"},
            {"cdata_open": UNICODE_CDATA_OPEN, "cdata_close": UNICODE_CDATA_CLOSE},
        ),
        (
            "ascii_cdata_keeps_tool_close_literal",
            ":::tool run_command\ncommand=<![CDATA[\n:::\n+not-a-tool\n]]>\n:::",
            {"command": ":::\n+not-a-tool"},
            {"cdata_open": ASCII_CDATA_OPEN, "cdata_close": ASCII_CDATA_CLOSE},
        ),
    ]
    results = []
    for name, text, expected, kwargs in cases:
        try:
            actual = parse_tool(text, **kwargs)
            results.append({"id": name, "passed": actual == expected, "actual": actual})
        except Exception as exc:
            results.append({"id": name, "passed": False, "error": repr(exc)})

    split_results = []
    split_source = cases[0][1]
    for split_at in range(1, len(split_source)):
        left, right = split_source[:split_at], split_source[split_at:]
        try:
            parsed = parse_tool(left + right, **cases[0][3])
            split_results.append(parsed == cases[0][2])
        except Exception:
            split_results.append(False)

    return {
        "boundary_cases": results,
        "all_boundary_cases_passed": all(item["passed"] for item in results),
        "concatenation_split_passed": all(split_results),
        "concatenation_split_total": len(split_results),
    }


def _tokenizer_status() -> dict[str, Any]:
    candidates = ["tiktoken", "transformers", "tokenizers", "sentencepiece"]
    available = [name for name in candidates if importlib.util.find_spec(name)]
    if not available:
        return {
            "status": "NOT_RUN",
            "reason": "No target tokenizer package is installed in the active .venv.",
            "available_packages": [],
        }
    return {
        "status": "AVAILABLE_NOT_EXECUTED",
        "available_packages": available,
        "reason": "A tokenizer/model identifier was not configured by this research run.",
    }


def build_report() -> dict[str, Any]:
    corpus = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    corpus_result = _run_corpus(corpus)
    boundary_result = _run_boundary_checks()
    nfkc = unicodedata.normalize("NFKC", MARKERS)
    profile_state = _profile_state()
    return {
        "research": "unicode_profile",
        **profile_state,
        "production_beta_modified": False,
        "markers": {
            "value": MARKERS,
            "codepoints": [f"U+{ord(char):04X}" for char in MARKERS],
            "nfc_round_trip": unicodedata.normalize("NFC", MARKERS) == MARKERS,
            "nfkc_changes_value": nfkc != MARKERS,
            "nfkc_value": nfkc,
        },
        "corpus": corpus_result,
        "boundary": boundary_result,
        "tokenizer": _tokenizer_status(),
        "acceptance": {
            "valid_corpus": corpus_result["valid_passed"] == corpus_result["valid_total"],
            "invalid_corpus": corpus_result["invalid_passed"] == corpus_result["invalid_total"],
            "boundary": boundary_result["all_boundary_cases_passed"],
            "tokenizer": "NOT_VERIFIED",
            "decision": (
                "experimental_opt_in_until_target_tokenizer_benchmark"
                if profile_state["experimental_profile_registered"]
                else "research_only_until_target_tokenizer_benchmark"
            ),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = build_report()
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    print(rendered, end="")
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    return 0 if report["acceptance"]["valid_corpus"] and report["acceptance"]["invalid_corpus"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
