import json
import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from bridge_core.pipeline.deepseek_foreign_tool_recovery import (
    analyze_deepseek_foreign_tools,
)
from bridge_core.context_compactor import compact_context_tool_definition
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.draft_recovery import draft_store
from bridge_core.pipeline.stream_orchestrator import StreamOrchestrator


EDIT_TOOL = {
    "type": "function",
    "function": {
        "name": "edit",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string"},
                "old_string": {"type": "string"},
                "new_string": {"type": "string"},
            },
            "required": ["file_path", "old_string", "new_string"],
            "additionalProperties": False,
        },
    },
}

PWSH_TOOL = {
    "type": "function",
    "function": {
        "name": "pwsh",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "timeoutMs": {"type": "integer"},
            },
            "required": ["command"],
        },
    },
}

PWSH_FEEDBACK_TOOL = {
    "type": "function",
    "function": {
        "name": "pwsh",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "description": {"type": "string"},
                "timeoutMs": {"type": "number"},
                "workdir": {"type": "string"},
                "run_in_background": {"type": "boolean"},
                "sandbox_permissions": {"type": "string"},
                "justification": {"type": "string"},
            },
            "required": ["command", "description"],
        },
    },
}

READ_TOOL = {
    "type": "function",
    "function": {
        "name": "read",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string"},
                "offset": {"type": "number"},
                "limit": {"type": "number"},
            },
            "required": ["file_path"],
            "additionalProperties": False,
        },
    },
}

JOB_OUTPUT_TOOL = {
    "type": "function",
    "function": {
        "name": "job_output",
        "parameters": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "wait": {"type": "boolean"},
                "timeout_ms": {"type": "number"},
            },
            "required": ["job_id"],
            "additionalProperties": False,
        },
    },
}


def _dsml(value: str) -> str:
    return f"<｜｜DSML｜｜ parameter name=\"new_string\" string=\"true\">{value}</｜｜DSML｜｜ parameter>"


def test_complete_dsml_is_analyzed_without_exposing_long_values():
    new_value = "line one\n" + ("replacement\n" * 80)
    text = (
        "<｜｜DSML｜｜ calls>\n"
        "<｜｜DSML｜｜ invoke name=\"edit\">\n"
        "<｜｜DSML｜｜ parameter name=\"file_path\" string=\"true\">C:\\fixture.ps1</｜｜DSML｜｜ parameter>\n"
        "<｜｜DSML｜｜ parameter name=\"old_string\" string=\"true\">old line</｜｜DSML｜｜ parameter>\n"
        + _dsml(new_value)
        + "\n</｜｜DSML｜｜ invoke>\n</｜｜DSML｜｜ calls>"
    )

    finding = analyze_deepseek_foreign_tools(text, [EDIT_TOOL])

    assert finding is not None
    assert finding.kind == "complete"
    assert finding.recoverable is True
    assert finding.tool_name == "edit"
    assert finding.arguments["file_path"] == r"C:\fixture.ps1"
    assert len(finding.draft_sources) == 1
    assert finding.draft_sources[0].field_path == "new_string"
    assert finding.draft_sources[0].value == new_value
    assert new_value not in finding.diagnostic
    assert "Schema for edit:" in finding.diagnostic


def test_internal_compact_context_schema_recovers_dsml_without_client_tool_entry():
    text = (
        "<｜｜DSML｜｜ calls>"
        "<｜｜DSML｜｜ invoke name=\"backendos_compact_context\">"
        "<｜｜DSML｜｜ parameter name=\"summary\" string=\"true\">checkpoint</｜｜DSML｜｜ parameter>"
        "<｜｜DSML｜｜ parameter name=\"reason\" string=\"true\">automatic_turn_threshold</｜｜DSML｜｜ parameter>"
        "</｜｜DSML｜｜ invoke>"
        "</｜｜DSML｜｜ calls>"
    )

    finding = analyze_deepseek_foreign_tools(
        text,
        [compact_context_tool_definition()],
    )

    assert finding is not None
    assert finding.recoverable is True
    assert finding.tool_name == "backendos_compact_context"
    assert "Schema for backendos_compact_context:" in finding.diagnostic


def test_dsml_schema_mismatch_is_reported_without_execution_candidate():
    text = (
        "<｜｜DSML｜｜ calls>"
        "<｜｜DSML｜｜ invoke name=\"edit\">"
        "<｜｜DSML｜｜ parameter name=\"command\" string=\"true\">remove</｜｜DSML｜｜ parameter>"
        "</｜｜DSML｜｜ invoke>"
        "</｜｜DSML｜｜ calls>"
    )

    finding = analyze_deepseek_foreign_tools(text, [EDIT_TOOL])

    assert finding is not None
    assert finding.recoverable is True
    assert "Observed fields: command:string." in finding.diagnostic
    assert "UNKNOWN_PROPERTY" in finding.diagnostic or "MISSING_REQUIRED_PROPERTY" in finding.diagnostic


def test_orphan_dsml_closer_is_left_to_existing_text_flow():
    finding = analyze_deepseek_foreign_tools("⟶tool pwsh\ncommand=echo ok\n⟵\n</｜｜DSML｜｜ parameter>")

    assert finding is None


def test_dsml_calls_without_outer_wrapper_are_feedbackable_and_not_recoverable():
    text = (
        "<｜｜DSML｜｜ invoke name=\"read\">\n"
        "<｜｜DSML｜｜ parameter name=\"file_path\" string=\"true\">"
        "/fixture/README.md</｜｜DSML｜｜ parameter>\n"
        "<｜｜DSML｜｜ parameter name=\"limit\" string=\"false\">80</｜｜DSML｜｜ parameter>\n"
        "</｜｜DSML｜｜ invoke>\n"
        "<｜｜DSML｜｜ invoke name=\"read\">\n"
        "<｜｜DSML｜｜ parameter name=\"file_path\" string=\"true\">"
        "/fixture/ETHICS.md</｜｜DSML｜｜ parameter>\n"
        "<｜｜DSML｜｜ parameter name=\"limit\" string=\"false\">60</｜｜DSML｜｜ parameter>\n"
        "</｜｜DSML｜｜ invoke>\n"
        "</｜｜DSML｜｜ invoke>\n"
        "</｜｜DSML｜｜ calls>"
    )

    finding = analyze_deepseek_foreign_tools(text, [READ_TOOL])

    assert finding is not None
    assert finding.kind == "multiple_executable_calls"
    assert finding.recoverable is False
    assert finding.feedbackable is True
    assert finding.tool_name == "read"
    assert "The DSML calls wrapper was missing or malformed" in finding.diagnostic
    assert "Multiple executable calls were present (2); no call was executed." in finding.diagnostic
    assert "/fixture/README.md" not in finding.diagnostic


def test_mixed_native_and_complete_dsml_is_not_recoverable():
    text = (
        "<｜｜DSML｜｜ calls>"
        "<｜｜DSML｜｜ invoke name=\"edit\">"
        "<｜｜DSML｜｜ parameter name=\"file_path\" string=\"true\">x</｜｜DSML｜｜ parameter>"
        "</｜｜DSML｜｜ invoke>"
        "</｜｜DSML｜｜ calls>\n"
        "⟶tool pwsh\ncommand=echo ok\n⟵"
    )

    finding = analyze_deepseek_foreign_tools(text, [EDIT_TOOL])

    assert finding is not None
    assert finding.kind == "mixed_native_and_foreign"
    assert finding.recoverable is False
    assert finding.feedbackable is True
    assert finding.tool_name == "edit"
    assert "no call was executed" in finding.diagnostic


def test_unknown_dsml_tool_is_feedbackable_without_fabricating_schema():
    text = (
        "<｜｜DSML｜｜ calls>"
        "<｜｜DSML｜｜ invoke name=\"vendor_unknown\">"
        "<｜｜DSML｜｜ parameter name=\"value\" string=\"true\">x</｜｜DSML｜｜ parameter>"
        "</｜｜DSML｜｜ invoke>"
        "</｜｜DSML｜｜ calls>"
    )

    finding = analyze_deepseek_foreign_tools(text, [EDIT_TOOL])

    assert finding is not None
    assert finding.kind == "unknown_records"
    assert finding.feedbackable is True
    assert finding.tool_name == "vendor_unknown"
    assert "Undeclared executable tool(s): vendor_unknown" in finding.diagnostic
    assert "Schema for" not in finding.diagnostic


def test_incomplete_dsml_is_feedbackable_with_bounded_parser_detail():
    text = (
        "<｜｜DSML｜｜ calls>"
        "<｜｜DSML｜｜ invoke name=\"pwsh\">"
        "<｜｜DSML｜｜ parameter name=\"command\" string=\"true\">Get-ChildItem"
    )

    finding = analyze_deepseek_foreign_tools(text, [PWSH_TOOL])

    assert finding is not None
    assert finding.kind == "incomplete"
    assert finding.feedbackable is True
    assert finding.tool_name == "pwsh"
    assert "not executed" in finding.diagnostic
    assert "incomplete" in finding.diagnostic.lower()


def test_ds_safety_metadata_is_foreign_feedbackable_without_execution():
    finding = analyze_deepseek_foreign_tools(
        "<ds_safety>provider metadata content</ds_safety>",
        [PWSH_TOOL],
    )

    assert finding is not None
    assert finding.kind == "foreign_metadata"
    assert finding.feedbackable is True
    assert finding.tool_name == "unknown_tool"
    assert "DeepSeek foreign provider safety metadata was detected" in finding.diagnostic
    assert "Do not emit provider metadata" in finding.diagnostic
    assert "provider metadata content" not in finding.diagnostic


def test_ds_safety_metadata_does_not_mask_a_native_tool_candidate():
    text = (
        "<ds_safety>provider metadata content</ds_safety>\n"
        "⟶tool job_output\n"
        "job_id=pwsh-19\n"
        "wait=true\n"
        "timeout_ms=90000\n"
        "⟵"
    )

    finding = analyze_deepseek_foreign_tools(text, [
        {
            "type": "function",
            "function": {
                "name": "job_output",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "job_id": {"type": "string"},
                        "wait": {"type": "boolean"},
                        "timeout_ms": {"type": "number"},
                    },
                    "required": ["job_id"],
                    "additionalProperties": False,
                },
            },
        }
    ])

    # The foreign analyzer must leave a native candidate for the native
    # parser; it must not relabel it as unknown_tool or enqueue provider
    # metadata feedback.
    assert finding is None


def test_ds_safety_metadata_is_added_to_dsml_feedback_diagnostic():
    text = (
        "<ds_safety>provider metadata content</ds_safety>\n"
        "<｜｜DSML｜｜ calls>"
        "<｜｜DSML｜｜ invoke name=\"pwsh\">"
        "<｜｜DSML｜｜ parameter name=\"command\" string=\"true\">Get-ChildItem</｜｜DSML｜｜ parameter>"
        "</｜｜DSML｜｜ invoke>"
        "</｜｜DSML｜｜ calls>"
    )

    finding = analyze_deepseek_foreign_tools(text, [PWSH_TOOL])

    assert finding is not None
    assert finding.kind == "complete"
    assert finding.recoverable is True
    assert "Schema for pwsh:" in finding.diagnostic
    assert "Foreign provider safety metadata was detected" in finding.diagnostic


def test_multiple_dsml_wrappers_fail_closed_instead_of_recovering_only_last_call():
    text = (
        "<｜｜DSML｜｜tool_calls>"
        "<｜｜DSML｜｜invoke name=\"pwsh\">"
        "<｜｜DSML｜｜parameter name=\"command\" string=\"true\">one</｜｜DSML｜｜parameter>"
        "</｜｜DSML｜｜invoke>"
        "<｜｜DSML｜｜invoke name=\"pwsh\">"
        "<｜｜DSML｜｜parameter name=\"command\" string=\"true\">two</｜｜DSML｜｜parameter>"
        "</｜｜DSML｜｜invoke>"
        "</｜｜DSML｜｜/tool_calls>"
        "<｜｜DSML｜｜ calls>"
        "<｜｜DSML｜｜ invoke name=\"pwsh\">"
        "<｜｜DSML｜｜ parameter name=\"command\" string=\"true\">three</｜｜DSML｜｜ parameter>"
        "</｜｜DSML｜｜ invoke>"
        "</｜｜DSML｜｜ calls>"
    )

    finding = analyze_deepseek_foreign_tools(text, [PWSH_TOOL])

    assert finding is not None
    assert finding.kind == "multiple_executable_calls"
    assert finding.recoverable is False
    assert finding.feedbackable is True
    assert finding.tool_name == "pwsh"
    assert "Schema for pwsh:" in finding.diagnostic
    assert "Observed fields:" in finding.diagnostic
    assert "no call was executed" in finding.diagnostic


def test_generic_fallback_ignores_unrecognized_record_and_recovers_one_declared_call():
    text = (
        "<｜｜tool▁calls▁begin｜｜>"
        "<｜｜tool▁call▁begin｜｜>opaque_record\n"
        "opaque_id=pwsh-489\n"
        "<｜｜tool▁call▁end｜｜>"
        "<｜｜tool▁call▁begin｜｜>pwsh\n"
        "command=Get-ChildItem .cache -Recurse\n"
        "description=Inventory extracted files\n"
        "workdir=C:\\fixture\n"
        "timeoutMs=60000\n"
        "<｜｜tool▁call▁end｜｜>"
        "<｜｜tool▁calls▁end｜｜>"
    )
    pwsh = {
        "type": "function",
        "function": {
            "name": "pwsh",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "description": {"type": "string"},
                    "workdir": {"type": "string"},
                    "timeoutMs": {"type": "integer"},
                },
                "required": ["command"],
            },
        },
    }

    finding = analyze_deepseek_foreign_tools(text, [pwsh])

    assert finding is not None
    assert finding.kind == "complete"
    assert finding.recoverable is True
    assert finding.dialect == "generic_schema_shape"
    assert finding.tool_name == "pwsh"
    assert finding.result_records == ()
    assert finding.arguments["timeoutMs"] == 60000
    assert "opaque_record" not in finding.diagnostic


def test_unknown_wrapper_uses_schema_shape_fallback_without_new_dialect_code():
    text = (
        "<marker-17>pwsh\n"
        "command=Get-ChildItem .cache\n"
        "description=Inventory cache\n"
        "workdir=C:\\fixture\n"
        "</marker-17>"
    )
    pwsh = {
        "type": "function",
        "function": {
            "name": "pwsh",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "description": {"type": "string"},
                    "workdir": {"type": "string"},
                },
                "required": ["command"],
            },
        },
    }

    finding = analyze_deepseek_foreign_tools(text, [pwsh])

    assert finding is not None
    assert finding.kind == "complete"
    assert finding.dialect == "generic_schema_shape"
    assert finding.recoverable is True
    assert finding.tool_name == "pwsh"
    assert finding.arguments["command"] == "Get-ChildItem .cache"


def test_generic_fallback_does_not_promote_unbounded_prose():
    text = "The tool pwsh should receive command=example, but this is prose.\n"
    finding = analyze_deepseek_foreign_tools(text, [PWSH_TOOL])

    assert finding is None


def test_generic_fallback_does_not_drop_duplicate_fields():
    text = (
        "<vendor-call-begin>pwsh\n"
        "command=first\n"
        "command=second\n"
        "<vendor-call-end>"
    )
    finding = analyze_deepseek_foreign_tools(text, [PWSH_TOOL])

    assert finding is not None
    assert finding.kind == "incomplete"
    assert "duplicate foreign field command" in finding.diagnostic


def test_foreign_schema_error_matrix_keeps_missing_unknown_and_type_errors_visible():
    missing_required = (
        "<｜｜DSML｜｜ calls>"
        "<｜｜DSML｜｜ invoke name=\"edit\">"
        "<｜｜DSML｜｜ parameter name=\"old_string\" string=\"true\">old</｜｜DSML｜｜ parameter>"
        "<｜｜DSML｜｜ parameter name=\"new_string\" string=\"true\">new</｜｜DSML｜｜ parameter>"
        "</｜｜DSML｜｜ invoke></｜｜DSML｜｜ calls>"
    )
    missing = analyze_deepseek_foreign_tools(missing_required, [EDIT_TOOL])
    assert missing is not None
    assert "MISSING_REQUIRED_PROPERTY" in missing.diagnostic
    assert "file_path" in missing.diagnostic

    unknown_property = (
        "<vendor-call-begin>edit\n"
        "file_path=C:\\fixture.ps1\n"
        "old_string=old\n"
        "new_string=new\n"
        "command=unexpected\n"
        "<vendor-call-end>"
    )
    unknown = analyze_deepseek_foreign_tools(unknown_property, [EDIT_TOOL])
    assert unknown is not None
    assert "UNKNOWN_PROPERTY" in unknown.diagnostic
    assert "command" in unknown.diagnostic

    wrong_type = (
        "<｜｜tool▁calls▁begin｜｜>"
        "<｜｜tool▁call▁begin｜｜>pwsh\n"
        "command=Get-ChildItem\n"
        "timeoutMs=not-a-number\n"
        "<｜｜tool▁call▁end｜｜>"
        "<｜｜tool▁calls▁end｜｜>"
    )
    wrong = analyze_deepseek_foreign_tools(wrong_type, [PWSH_TOOL])
    assert wrong is not None
    assert "INVALID_TYPE" in wrong.diagnostic
    assert "timeoutMs" in wrong.diagnostic


class _Response:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload

    def raise_for_status(self):
        return None


class _DeepSeekDSMLRecoveryClient:
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        self.base_url = base_url
        self.enqueued = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **_kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "deepseek-dsml-recovery-stream":
            text = (
                "<｜｜DSML｜｜ calls>\n"
                "<｜｜DSML｜｜ invoke name=\"edit\">\n"
                "<｜｜DSML｜｜ parameter name=\"file_path\" string=\"true\">C:\\fixture.ps1</｜｜DSML｜｜ parameter>\n"
                "<｜｜DSML｜｜ parameter name=\"old_string\" string=\"true\">old line</｜｜DSML｜｜ parameter>\n"
                "<｜｜DSML｜｜ parameter name=\"new_string\" string=\"true\">"
                "new line\n"
                + ("replacement\n" * 80)
                + "</｜｜DSML｜｜ parameter>\n"
                "</｜｜DSML｜｜ invoke>\n"
                "</｜｜DSML｜｜ calls>"
            )
        else:
            feedback = next(
                item
                for item in self.enqueued
                if item.get("client_job_id", "").startswith("grammar-feedback-")
            )
            token = re.search(r"@draft-[0-9a-f]{12}", feedback["text"]).group(0)
            text = (
                "⟶tool edit\n"
                "file_path=C:\\fixture.ps1\n"
                "old_string=old line\n"
                f"new_string={token}\n"
                "⟵"
            )

        return _Response(
            {
                "events": [
                    {"kind": "snapshot", "text": text},
                    {"kind": "done", "text": text},
                ],
                "next_offset": 1,
            }
        )

    async def post(self, path, **kwargs):
        if path == "/swarm/external/enqueue":
            self.enqueued.append(kwargs.get("json", {}))
        return _Response({"cleared": True})


class _DeepSeekForeignSchemaErrorClient(_DeepSeekDSMLRecoveryClient):
    instances = []

    async def get(self, path, **_kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "deepseek-foreign-schema-error":
            text = (
                "<｜｜DSML｜｜ calls>\n"
                "<｜｜DSML｜｜ invoke name=\"edit\">\n"
                "<｜｜DSML｜｜ parameter name=\"file_path\" string=\"true\">C:\\fixture.ps1</｜｜DSML｜｜ parameter>\n"
                "<｜｜DSML｜｜ parameter name=\"old_string\" string=\"true\">old</｜｜DSML｜｜ parameter>\n"
                "<｜｜DSML｜｜ parameter name=\"new_string\" string=\"true\">new</｜｜DSML｜｜ parameter>\n"
                "<｜｜DSML｜｜ parameter name=\"command\" string=\"true\">unexpected</｜｜DSML｜｜ parameter>\n"
                "</｜｜DSML｜｜ invoke>\n"
                "</｜｜DSML｜｜ calls>"
            )
        else:
            text = (
                "⟶tool edit\n"
                "file_path=C:\\fixture.ps1\n"
                "old_string=old\n"
                "new_string=new\n"
                "⟵"
            )
        return _Response(
            {
                "events": [
                    {"kind": "snapshot", "text": text},
                    {"kind": "done", "text": text},
                ],
                "next_offset": 1,
            }
        )


class _DeepSeekCompactContextRecoveryClient(_DeepSeekDSMLRecoveryClient):
    instances = []

    async def get(self, path, **_kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "deepseek-compact-context-recovery":
            text = (
                "<｜｜DSML｜｜ calls>\n"
                "<｜｜DSML｜｜ invoke name=\"backendos_compact_context\">\n"
                "<｜｜DSML｜｜ parameter name=\"summary\" string=\"true\">"
                "checkpoint from provider\n"
                "</｜｜DSML｜｜ parameter>\n"
                "<｜｜DSML｜｜ parameter name=\"reason\" string=\"true\">"
                "automatic_turn_threshold"
                "</｜｜DSML｜｜ parameter>\n"
                "</｜｜DSML｜｜ invoke>\n"
                "</｜｜DSML｜｜ calls>"
            )
        else:
            text = (
                "⟶tool edit\n"
                "file_path=C:\\fixture.ps1\n"
                "old_string=old\n"
                "new_string=new\n"
                "⟵"
            )
        return _Response(
            {
                "events": [
                    {"kind": "snapshot", "text": text},
                    {"kind": "done", "text": text},
                ],
                "next_offset": 1,
            }
        )


class _DeepSeekMultipleDSMLRecoveryClient(_DeepSeekDSMLRecoveryClient):
    instances = []

    async def get(self, path, **_kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "deepseek-multiple-dsml-recovery":
            text = (
                "<｜｜DSML｜｜ calls>\n"
                "<｜｜DSML｜｜ invoke name=\"pwsh\">\n"
                "<｜｜DSML｜｜ parameter name=\"command\" string=\"true\">"
                "Get-ChildItem backend\\src -Directory"
                "</｜｜DSML｜｜ parameter>\n"
                "<｜｜DSML｜｜ parameter name=\"description\" string=\"true\">"
                "List backend src structure"
                "</｜｜DSML｜｜ parameter>\n"
                "</｜｜DSML｜｜ invoke>\n"
                "<｜｜DSML｜｜ invoke name=\"pwsh\">\n"
                "<｜｜DSML｜｜ parameter name=\"command\" string=\"true\">"
                "Get-ChildItem frontend\\src -Directory"
                "</｜｜DSML｜｜ parameter>\n"
                "<｜｜DSML｜｜ parameter name=\"description\" string=\"true\">"
                "List frontend src structure"
                "</｜｜DSML｜｜ parameter>\n"
                "</｜｜DSML｜｜ invoke>\n"
                "</｜｜DSML｜｜ calls>"
            )
        else:
            text = (
                "⟶tool edit\n"
                "file_path=C:\\fixture.ps1\n"
                "old_string=old\n"
                "new_string=new\n"
                "⟵"
            )
        return _Response(
            {
                "events": [
                    {"kind": "snapshot", "text": text},
                    {"kind": "done", "text": text},
                ],
                "next_offset": 1,
            }
        )


class _DeepSeekOrphanDSMLRecoveryClient(_DeepSeekDSMLRecoveryClient):
    instances = []

    async def get(self, path, **_kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "deepseek-orphan-dsml-recovery":
            text = (
                "<｜｜DSML｜｜ invoke name=\"read\">\n"
                "<｜｜DSML｜｜ parameter name=\"file_path\" string=\"true\">"
                "/fixture/README.md</｜｜DSML｜｜ parameter>\n"
                "<｜｜DSML｜｜ parameter name=\"limit\" string=\"false\">80</｜｜DSML｜｜ parameter>\n"
                "</｜｜DSML｜｜ invoke>\n"
                "<｜｜DSML｜｜ invoke name=\"read\">\n"
                "<｜｜DSML｜｜ parameter name=\"file_path\" string=\"true\">"
                "/fixture/ETHICS.md</｜｜DSML｜｜ parameter>\n"
                "<｜｜DSML｜｜ parameter name=\"limit\" string=\"false\">60</｜｜DSML｜｜ parameter>\n"
                "</｜｜DSML｜｜ invoke>\n"
                "</｜｜DSML｜｜ invoke>\n"
                "</｜｜DSML｜｜ calls>"
            )
        else:
            text = (
                "⟶tool read\n"
                "file_path=/fixture/README.md\n"
                "limit=80\n"
                "⟵"
            )
        return _Response(
            {
                "events": [
                    {"kind": "snapshot", "text": text},
                    {"kind": "done", "text": text},
                ],
                "next_offset": 1,
            }
        )


class _DeepSeekSafetyMetadataNativeClient(_DeepSeekDSMLRecoveryClient):
    instances = []

    async def get(self, path, **_kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})
        text = (
            "<ds_safety>provider metadata content</ds_safety>\n"
            "⟶tool job_output\n"
            "job_id=pwsh-19\n"
            "wait=true\n"
            "timeout_ms=90000\n"
            "⟵"
        )
        return _Response(
            {
                "events": [
                    {"kind": "snapshot", "text": text},
                    {"kind": "done", "text": text},
                ],
                "next_offset": 1,
            }
        )


@pytest.mark.asyncio
async def test_stream_routes_complete_deepseek_dsml_to_common_native_feedback():
    draft_store.clear()
    _DeepSeekDSMLRecoveryClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[EDIT_TOOL],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="deepseek-dsml-recovery-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="deepseek-dsml-recovery-stream",
    )

    async def no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _DeepSeekDSMLRecoveryClient,
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_base_url",
            return_value="http://127.0.0.1:3210",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_app_token",
            return_value="test-token",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
            return_value={
                "use_native_grammar_protocol": True,
                "native_grammar_syntax_version": "unicode_frame_v1",
                "qa_daemon_enabled": False,
            },
        ), patch(
            "bridge_core.pipeline.stream_orchestrator._provider_for_tab",
            return_value="deepseek",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
            no_sleep,
        ):
            response = await StreamOrchestrator.generate_sse(ctx)
            messages = []
            async for raw in response.body_iterator:
                line = raw.decode() if isinstance(raw, bytes) else raw
                for event_line in line.splitlines():
                    if event_line.startswith("data: {"):
                        messages.append(json.loads(event_line[6:]))

        client = _DeepSeekDSMLRecoveryClient.instances[-1]
        feedback = next(
            item
            for item in client.enqueued
            if item.get("client_job_id", "").startswith("grammar-feedback-")
        )
        assert "DeepSeek foreign tool format (deepseek_dsml) was detected and was not executed." in feedback["text"]
        assert "Schema for edit:" in feedback["text"]
        assert "Re-emit exactly one complete native tool call using the active grammar established at the beginning." in feedback["text"]
        assert "Use these draft assignments literally:" in feedback["text"]
        assert "Do not regenerate, quote, or multiline-frame these fields; do not emit any assignment outside the block." in feedback["text"]
        assert "<｜｜DSML｜｜" not in feedback["text"]

        tool_messages = [
            message
            for message in messages
            if message["choices"][0]["delta"].get("tool_calls")
        ]
        assert tool_messages
        assert (
            tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
            == "edit"
        )
        arguments = tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"]
        assert "replacement" in json.loads(arguments)["new_string"]
    finally:
        draft_store.clear()


@pytest.mark.asyncio
async def test_stream_keeps_valid_native_call_when_provider_metadata_precedes_it():
    draft_store.clear()
    _DeepSeekSafetyMetadataNativeClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[JOB_OUTPUT_TOOL],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="deepseek-safety-native-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="deepseek-safety-native-stream",
    )

    async def no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _DeepSeekSafetyMetadataNativeClient,
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_base_url",
            return_value="http://127.0.0.1:3210",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_app_token",
            return_value="test-token",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
            return_value={
                "use_native_grammar_protocol": True,
                "native_grammar_syntax_version": "unicode_frame_v1",
                "qa_daemon_enabled": False,
            },
        ), patch(
            "bridge_core.pipeline.stream_orchestrator._provider_for_tab",
            return_value="deepseek",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
            no_sleep,
        ):
            response = await StreamOrchestrator.generate_sse(ctx)
            messages = []
            async for raw in response.body_iterator:
                line = raw.decode() if isinstance(raw, bytes) else raw
                for event_line in line.splitlines():
                    if event_line.startswith("data: {"):
                        messages.append(json.loads(event_line[6:]))

        client = _DeepSeekSafetyMetadataNativeClient.instances[-1]
        assert not [
            item
            for item in client.enqueued
            if item.get("client_job_id", "").startswith("grammar-feedback-")
        ]

        assistant_text = "".join(
            message["choices"][0]["delta"].get("content") or ""
            for message in messages
        )
        assert "<ds_safety>" not in assistant_text

        tool_name = None
        tool_arguments = ""
        for message in messages:
            calls = message["choices"][0]["delta"].get("tool_calls") or []
            for call in calls:
                function = call.get("function") or {}
                tool_name = tool_name or function.get("name")
                tool_arguments += function.get("arguments") or ""
        assert tool_name == "job_output"
        assert json.loads(tool_arguments) == {
            "job_id": "pwsh-19",
            "wait": True,
            "timeout_ms": 90000,
        }
    finally:
        draft_store.clear()


@pytest.mark.asyncio
async def test_stream_routes_orphan_dsml_to_common_feedback_without_raw_client_output():
    draft_store.clear()
    _DeepSeekOrphanDSMLRecoveryClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[READ_TOOL],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="deepseek-orphan-dsml-recovery",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="deepseek-orphan-dsml-recovery",
    )

    async def no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _DeepSeekOrphanDSMLRecoveryClient,
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_base_url",
            return_value="http://127.0.0.1:3210",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_app_token",
            return_value="test-token",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
            return_value={
                "use_native_grammar_protocol": True,
                "native_grammar_syntax_version": "unicode_frame_v1",
                "qa_daemon_enabled": False,
            },
        ), patch(
            "bridge_core.pipeline.stream_orchestrator._provider_for_tab",
            return_value="deepseek",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
            no_sleep,
        ):
            response = await StreamOrchestrator.generate_sse(ctx)
            messages = []
            async for raw in response.body_iterator:
                line = raw.decode() if isinstance(raw, bytes) else raw
                for event_line in line.splitlines():
                    if event_line.startswith("data: {"):
                        messages.append(json.loads(event_line[6:]))

        client = _DeepSeekOrphanDSMLRecoveryClient.instances[-1]
        feedback = next(
            item
            for item in client.enqueued
            if item.get("client_job_id", "").startswith("grammar-feedback-")
        )
        assert "The DSML calls wrapper was missing or malformed" in feedback["text"]
        assert "Multiple executable calls were present (2); no call was executed." in feedback["text"]
        assert "<｜｜DSML｜｜" not in feedback["text"]

        assistant_text = "".join(
            message["choices"][0]["delta"].get("content") or ""
            for message in messages
        )
        assert "<｜｜DSML｜｜" not in assistant_text

        tool_messages = [
            message
            for message in messages
            if message["choices"][0]["delta"].get("tool_calls")
        ]
        assert tool_messages
        tool_call = tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0]
        assert tool_call["function"]["name"] == "read"
        assert json.loads(tool_call["function"]["arguments"]) == {
            "file_path": "/fixture/README.md",
            "limit": 80,
        }
    finally:
        draft_store.clear()


@pytest.mark.asyncio
async def test_stream_feedback_is_enqueued_for_multiple_dsml_calls_without_execution():
    draft_store.clear()
    _DeepSeekMultipleDSMLRecoveryClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[PWSH_FEEDBACK_TOOL, EDIT_TOOL],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="deepseek-multiple-dsml-recovery",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="deepseek-multiple-dsml-recovery",
    )

    async def no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _DeepSeekMultipleDSMLRecoveryClient,
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_base_url",
            return_value="http://127.0.0.1:3210",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_app_token",
            return_value="test-token",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
            return_value={
                "use_native_grammar_protocol": True,
                "native_grammar_syntax_version": "unicode_frame_v1",
                "qa_daemon_enabled": False,
                "native_context_compaction_enabled": True,
            },
        ), patch(
            "bridge_core.pipeline.stream_orchestrator._provider_for_tab",
            return_value="deepseek",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
            no_sleep,
        ):
            response = await StreamOrchestrator.generate_sse(ctx)
            messages = []
            async for raw in response.body_iterator:
                line = raw.decode() if isinstance(raw, bytes) else raw
                for event_line in line.splitlines():
                    if event_line.startswith("data: {"):
                        messages.append(json.loads(event_line[6:]))

        client = _DeepSeekMultipleDSMLRecoveryClient.instances[-1]
        feedback = next(
            item
            for item in client.enqueued
            if item.get("client_job_id", "").startswith("grammar-feedback-")
        )
        assert feedback["text"].startswith(
            "Previous native tool call for pwsh was rejected before execution."
        )
        assert "DeepSeek foreign tool format (deepseek_dsml) was detected and was not executed." in feedback["text"]
        assert "Detected tool: pwsh." in feedback["text"]
        assert "Schema for pwsh: command:string required, description:string required" in feedback["text"]
        assert "Observed fields: command:string, description:string." in feedback["text"]
        assert "Schema shape matched the declared tool contract." not in feedback["text"]
        assert "Do not repeat the rejected syntax. Verify the complete tool call against the exact active grammar established at the beginning, including its required framing and fields; emit only a complete block that parses under it, with no prose, mixed formats, or trailing syntax." in feedback["text"]
        assert "<｜｜DSML｜｜" not in feedback["text"]

        tool_messages = [
            message
            for message in messages
            if message["choices"][0]["delta"].get("tool_calls")
        ]
        assert tool_messages
        assert (
            tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
            == "edit"
        )
    finally:
        draft_store.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("compaction_enabled", [True, False])
async def test_stream_feedback_recovers_dsml_internal_compact_context(compaction_enabled):
    draft_store.clear()
    _DeepSeekCompactContextRecoveryClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[EDIT_TOOL],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="deepseek-compact-context-recovery",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="deepseek-compact-context-recovery",
    )

    async def no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _DeepSeekCompactContextRecoveryClient,
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_base_url",
            return_value="http://127.0.0.1:3210",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_app_token",
            return_value="test-token",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
            return_value={
                "use_native_grammar_protocol": True,
                "native_grammar_syntax_version": "unicode_frame_v1",
                "qa_daemon_enabled": False,
                "native_context_compaction_enabled": compaction_enabled,
            },
        ), patch(
            "bridge_core.pipeline.stream_orchestrator._provider_for_tab",
            return_value="deepseek",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
            no_sleep,
        ):
            response = await StreamOrchestrator.generate_sse(ctx)
            messages = []
            async for raw in response.body_iterator:
                line = raw.decode() if isinstance(raw, bytes) else raw
                for event_line in line.splitlines():
                    if event_line.startswith("data: {"):
                        messages.append(json.loads(event_line[6:]))

        client = _DeepSeekCompactContextRecoveryClient.instances[-1]
        if compaction_enabled:
            feedback = next(
                item
                for item in client.enqueued
                if item.get("client_job_id", "").startswith("grammar-feedback-")
            )
            assert "Detected tool: backendos_compact_context." in feedback["text"]
            assert "Schema for backendos_compact_context:" in feedback["text"]
            assert "<｜｜DSML｜｜" not in feedback["text"]
        else:
            disabled_feedback = next(
                item
                for item in client.enqueued
                if item.get("client_job_id", "").startswith("internal-tool-error-")
            )
            assert "Native context compaction is disabled" in disabled_feedback["text"]
            assert not any(
                item.get("client_job_id", "").startswith("grammar-feedback-")
                for item in client.enqueued
            )

        tool_messages = [
            message
            for message in messages
            if message["choices"][0]["delta"].get("tool_calls")
        ]
        assert tool_messages
        assert (
            tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
            == "edit"
        )
    finally:
        draft_store.clear()


@pytest.mark.asyncio
async def test_stream_routes_foreign_schema_error_to_common_feedback():
    draft_store.clear()
    _DeepSeekForeignSchemaErrorClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[EDIT_TOOL],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="deepseek-foreign-schema-error",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="deepseek-foreign-schema-error",
    )

    async def no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _DeepSeekForeignSchemaErrorClient,
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_base_url",
            return_value="http://127.0.0.1:3210",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_app_token",
            return_value="test-token",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
            return_value={
                "use_native_grammar_protocol": True,
                "native_grammar_syntax_version": "unicode_frame_v1",
                "qa_daemon_enabled": False,
            },
        ), patch(
            "bridge_core.pipeline.stream_orchestrator._provider_for_tab",
            return_value="deepseek",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
            no_sleep,
        ):
            response = await StreamOrchestrator.generate_sse(ctx)
            messages = []
            async for raw in response.body_iterator:
                line = raw.decode() if isinstance(raw, bytes) else raw
                for event_line in line.splitlines():
                    if event_line.startswith("data: {"):
                        messages.append(json.loads(event_line[6:]))

        client = _DeepSeekForeignSchemaErrorClient.instances[-1]
        feedback = next(
            item
            for item in client.enqueued
            if item.get("client_job_id", "").startswith("grammar-feedback-")
        )
        assert "Schema mismatch: UNKNOWN_PROPERTY" in feedback["text"]
        assert "command" in feedback["text"]
        assert "Do not repeat the rejected syntax. Verify the complete tool call against the exact active grammar established at the beginning, including its required framing and fields; emit only a complete block that parses under it, with no prose, mixed formats, or trailing syntax." in feedback["text"]
        assert "<｜｜DSML｜｜" not in feedback["text"]

        tool_messages = [
            message
            for message in messages
            if message["choices"][0]["delta"].get("tool_calls")
        ]
        assert tool_messages
        assert (
            tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
            == "edit"
        )
    finally:
        draft_store.clear()
