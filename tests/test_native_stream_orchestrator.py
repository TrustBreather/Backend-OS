import asyncio
import json
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import re

import pytest

from api.models import SwarmExternalEnqueueRequest
from bridge_core.hosts import get_host_driver
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.stream_orchestrator import (
    StreamOrchestrator,
    STREAM_KEEPALIVE_INTERVAL_SECONDS,
    STREAM_MISSING_TIMEOUT_SECONDS,
    _build_client_delegation_task,
    _consume_checkpoint_fragment,
    _is_native_line_start,
    _native_grammar_diagnostic,
    _native_tool_field_names,
    _normalize_native_tool_name_for_schema,
    _stream_provenance,
    _unicode_multiline_field_guidance,
)
from bridge_core.pipeline.draft_recovery import draft_store
from bridge_core.native_grammar_profiles import resolve_native_grammar_profile
import swarm.endpoints as swarm_endpoints
import swarm_engine as swarm_engine_module
from swarm_engine import SwarmEngine, SwarmTab


def test_client_delegation_task_decodes_json_unicode_escapes():
    task = _build_client_delegation_task(
        "subagent",
        r'{"description":"Ki\u1ec3m tra file"}',
    )

    assert "Kiểm tra file" in task
    assert r"\u1ec3" not in task


def test_checkpoint_marker_requires_native_line_start():
    text = "prose :::checkpoint\n"

    assert _is_native_line_start(text, text.index(":::checkpoint")) is False
    assert _is_native_line_start(":::checkpoint\n", 0) is True
    assert _is_native_line_start("prose\n:::checkpoint\n", 6) is True


def test_checkpoint_fragment_scan_is_strict_and_chunk_safe():
    pending, closed, consumed = _consume_checkpoint_fragment(
        "intent\n::", ":\n:::\nmore"
    )
    assert (pending, closed, consumed) == ("intent\n", True, 1)

    pending, closed, consumed = _consume_checkpoint_fragment(
        "summary=<![CDATA[\nline\n", ":::\nmore\n]]>\n:::\n"
    )
    assert (pending, closed, consumed) == (
        "summary=<![CDATA[\nline\n:::\nmore\n]]>\n",
        True,
        len(":::\nmore\n]]>\n:::\n") - 1,
    )

    pending, closed, consumed = _consume_checkpoint_fragment(
        "intent\n", ":::not-a-close\nmore"
    )
    assert (pending, closed, consumed) == (
        "intent\n:::not-a-close\nmore",
        False,
        len(":::not-a-close\nmore"),
    )


def test_checkpoint_fragment_uses_active_profile_close_marker():
    profile = resolve_native_grammar_profile("unicode_frame_v1")

    pending, closed, consumed = _consume_checkpoint_fragment(
        "intent\n",
        "step\n⟵\nmore",
        profile,
    )

    assert (pending, closed, consumed) == (
        "intent\nstep\n",
        True,
        len("step\n⟵"),
    )


def test_native_error_provenance_includes_stream_id_and_ndjson_path():
    provenance = _stream_provenance("grammar-feedback-c63a4ef8")

    assert "job_id=grammar-feedback-c63a4ef8" in provenance
    assert "stream_id=grammar-feedback-c63a4ef8" in provenance
    assert provenance.endswith(
        ".gpt-agent\\swarm\\streams\\grammar-feedback-c63a4ef8.ndjson"
    )


def test_native_diagnostic_identifies_bare_continuation_without_echoing_payload():
    raw_payload = "TOP_SECRET_PAYLOAD"
    diagnostic = _native_grammar_diagnostic(
        "write",
        ValueError("expected path=value at line 3"),
        block_body=(
            "file_path=C:\\project\\main.py\n"
            "content=line one\n"
            f"{raw_payload}\n"
        ),
        declared_fields={"file_path", "content"},
    )

    assert diagnostic == (
        "Native syntax error: tool_name=write; parameter=content; line=3; "
        "received=bare continuation line; expected=path=value."
    )
    assert "line one" not in diagnostic
    assert raw_payload not in diagnostic


def test_native_diagnostic_classifies_batch_marker_without_using_marker_as_parameter():
    diagnostic = _native_grammar_diagnostic(
        "run_commands",
        ValueError("expected key=value at line 1"),
        block_body="@@ commands =\n",
        declared_fields={"commands"},
    )

    assert diagnostic == (
        "Native syntax error: tool_name=run_commands; parameter=unknown; line=1; "
        "received=batch or scope marker; expected=key=value or the declared grammar."
    )


def test_unicode_multiline_feedback_uses_active_unicode_frame_close_marker():
    profile = resolve_native_grammar_profile("unicode_frame_v1")

    guidance = _unicode_multiline_field_guidance(
        profile.cdata_open_marker,
        profile.cdata_close_marker,
        profile.tool_close_marker,
    )

    assert "key=「" in guidance
    assert "standalone 」 before the next key=." in guidance
    assert "or ⟵" not in guidance
    assert "never emit bare continuation lines" not in guidance
    assert ":::" not in guidance


def test_missing_stream_timeout_keeps_short_startup_grace():
    assert STREAM_MISSING_TIMEOUT_SECONDS == 4.0


@pytest.mark.asyncio
async def test_client_stream_advertises_no_transform_keepalive_headers():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
        },
        request_id="keepalive-headers",
        target_tab_id=123,
        job_id="keepalive-headers",
    )

    response = await StreamOrchestrator.generate_sse(ctx)

    assert STREAM_KEEPALIVE_INTERVAL_SECONDS == 15.0
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert response.headers["x-accel-buffering"] == "no"


def test_native_recovery_fields_are_derived_from_current_tool_schema():
    fields = _native_tool_field_names(
        [
            {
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
                    },
                },
            }
        ]
    )

    assert fields == {
        "edit": {"file_path", "old_string", "new_string"}
    }


def test_native_tool_name_normalizes_only_bounded_markdown_escapes():
    assert _normalize_native_tool_name_for_schema(r"fixture\_echo") == "fixture_echo"
    assert _normalize_native_tool_name_for_schema("fixture-echo") == "fixture-echo"
    assert _normalize_native_tool_name_for_schema(r"unknown\x") == r"unknown\x"


@pytest.mark.asyncio
async def test_qa_internal_tool_adapter_uses_backend_mcp_and_forces_default_job(
    monkeypatch,
):
    calls = []

    async def execute(tool_name, args, request):
        calls.append((tool_name, args, request))
        return ([{"type": "text", "text": "backend result"}], False)

    monkeypatch.setattr("bridge_core.backend_tool_registry.backend_tool_registry.execute", execute)

    request = object()
    from bridge_core.qa_tools import execute_qa_internal_tool

    result = await execute_qa_internal_tool(
        "fs_read",
        '{"path":"README.md","job_id":"client-job"}',
        request,
    )

    assert result == "backend result"
    assert calls == [
        (
            "fs_read",
            {
                "path": "README.md",
                "job_id": "mcp_default_session",
                "max_bytes": 256 * 1024,
            },
            request,
        )
    ]


class _Response:
    status_code = 200
    text = ""

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class _SnapshotClient:
    def __init__(self, base_url=None, **_kwargs):
        self.poll_count = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **_kwargs):
        if "/swarm/streams/" not in path:
            return _Response({"status": "ok"})

        self.poll_count += 1
        if self.poll_count == 1:
            return _Response({
                "events": [{"kind": "snapshot", "text": _STREAM_TEXT_CUT_1}],
                "next_offset": 1,
            })
        if self.poll_count == 2:
            return _Response({
                "events": [{"kind": "snapshot", "text": _STREAM_TEXT_CUT_2}],
                "next_offset": 2,
            })
        return _Response({
            "events": [
                {"kind": "snapshot", "text": _STREAM_TEXT},
                {"kind": "done", "text": _STREAM_TEXT},
            ],
            "next_offset": 4,
        })

    async def post(self, _path, **_kwargs):
        return _Response({"cleared": True})


class _UnicodeDirectAppendSnapshotClient:
    instances = []
    text = (
        "⟶tool search_codebase\n"
        "queries[]=localhost\n"
        "queries[]=target\n"
        "queries[]=gateway\n"
        "queries[]=domain\n"
        "⟵"
    )

    def __init__(self, base_url=None, **_kwargs):
        self.calls = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **kwargs):
        self.calls.append(("GET", path, kwargs))
        if "/swarm/streams/" not in path:
            return _Response({"status": "ok"})
        return _Response({
            "events": [
                {"kind": "snapshot", "text": self.text},
                {"kind": "done", "text": self.text},
            ],
            "next_offset": 2,
        })

    async def post(self, path, **kwargs):
        self.calls.append(("POST", path, kwargs))
        return _Response({"cleared": True})


class _StructuredToolCallClient:
    raw_text = '<call:lookup>{"query":"alpha"}</call>'

    def __init__(self, base_url=None, **_kwargs):
        self.poll_count = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **_kwargs):
        if "/swarm/external/result" in path:
            return _Response({"result": self.raw_text})
        if "/swarm/streams/" not in path:
            return _Response({"status": "ok"})

        self.poll_count += 1
        return _Response({
            "events": [
                {
                    "kind": "tool_call",
                    "call_id": "call_structured_001",
                    "name": "lookup",
                    "arguments": {"query": "alpha"},
                    "wire_type": "function",
                    "provider": "chatgpt",
                },
                {
                    "kind": "tool_call",
                    "call_id": "call_structured_001",
                    "name": "lookup",
                    "arguments": {"query": "alpha"},
                    "wire_type": "function",
                    "provider": "chatgpt",
                },
                {"kind": "done", "text": self.raw_text},
            ],
            "next_offset": 3,
        })

    async def post(self, _path, **_kwargs):
        return _Response({"cleared": True})


class _ContinuationStreamClient:
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        self.poll_count = 0
        self.calls = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **kwargs):
        self.calls.append(("GET", path, kwargs))
        if "/swarm/streams/" not in path:
            return _Response({"status": "ok"})

        self.poll_count += 1
        if self.poll_count == 1:
            return _Response({
                "events": [{"kind": "snapshot", "text": "first"}],
                "next_offset": 1,
            })
        if self.poll_count == 2:
            return _Response({
                "events": [{
                    "kind": "retrying",
                    "text": "[Provider continuing]",
                    "attempt": 1,
                    "retry_window_ms": 100000,
                }],
                "next_offset": 2,
            })
        if self.poll_count == 3:
            return _Response({
                "events": [{"kind": "snapshot", "text": "first continuation"}],
                "next_offset": 3,
            })
        return _Response({
            "events": [
                {"kind": "done", "text": "first continuation"},
            ],
            "next_offset": 4,
        })

    async def post(self, path, **kwargs):
        self.calls.append(("POST", path, kwargs))
        return _Response({"cleared": True})


class _ScannerFifoContinuationClient:
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        self.calls = []
        self.source_completed = False
        self.continuation_job_id = None
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **kwargs):
        self.calls.append(("GET", path, kwargs))
        if "/swarm/streams/" not in path:
            return _Response({"status": "ok"})

        stream_job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if stream_job_id == "scanner-fifo-source":
            raw_text = '<call:backendos_mcp_search>{"query":"repo"}</call>'
            return _Response({
                "events": [
                    {
                        "kind": "tool_call",
                        "call_id": "call_scanner_fifo",
                        "name": "backendos_mcp_search",
                        "arguments": {"query": "repo"},
                        "wire_type": "function",
                        "provider": "gemini",
                    },
                    {"kind": "done", "text": raw_text},
                ],
                "next_offset": 2,
            })

        assert stream_job_id == self.continuation_job_id
        if not self.source_completed:
            return _Response({
                "events": [{
                    "kind": "continuation_failed",
                    "text": "",
                    "continuation_action_id": "scanner-fifo-test",
                    "continuation_reason": "source_not_released",
                    "continuation_status": 409,
                }],
                "next_offset": 1,
            })
        text = "continued after scanner"
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 2,
        })

    async def post(self, path, **kwargs):
        self.calls.append(("POST", path, kwargs))
        payload = kwargs.get("json") or {}
        if path == "/swarm/external/enqueue":
            self.continuation_job_id = payload.get("client_job_id")
            return _Response({"status": "ok"})
        if path == "/swarm/streams/complete":
            if payload.get("task_id") == "scanner-fifo-source":
                self.source_completed = True
            return _Response({"status": "ok", "cleared": True})
        return _Response({"status": "ok"})


class _ContinuationFailureClient:
    instances = []
    failure_reason = "http_status"
    failure_status = 503

    def __init__(self, base_url=None, **_kwargs):
        self.calls = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **kwargs):
        self.calls.append(("GET", path, kwargs))
        if "/swarm/streams/" not in path:
            return _Response({"status": "ok"})
        return _Response({
            "events": [
                {
                    "kind": "snapshot",
                    "text": "<think>\n:::tool pwsh\ncommand=unsafe\n",
                },
                {
                    "kind": "retrying",
                    "text": "[Provider continuing]",
                    "attempt": 1,
                    "retry_window_ms": 100000,
                },
                {
                    "kind": "continuation_failed",
                    "text": "",
                    "continuation_action_id": "deepseek-continue-test",
                    "continuation_reason": self.__class__.failure_reason,
                    "continuation_status": self.__class__.failure_status,
                },
            ],
            "next_offset": 3,
        })

    async def post(self, path, **kwargs):
        self.calls.append(("POST", path, kwargs))
        return _Response({"cleared": True})


class _PreAcceptanceFailureClient:
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        self.calls = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **kwargs):
        self.calls.append(("GET", path, kwargs))
        if "/swarm/streams/" not in path:
            return _Response({"status": "ok"})
        return _Response({
            "events": [{
                "kind": "continuation_failed",
                "text": "",
                "continuation_reason": "chatgpt_model_control_unavailable",
                "continuation_status": 502,
                "provider_accepted": False,
            }],
            "next_offset": 1,
        })

    async def post(self, path, **kwargs):
        self.calls.append(("POST", path, kwargs))
        return _Response({"cleared": True})


class _ThinkOnlyFallbackClient:
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        self.poll_count = 0
        self.calls = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **kwargs):
        self.calls.append(("GET", path, kwargs))
        if "/swarm/streams/" not in path:
            return _Response({"status": "ok"})

        self.poll_count += 1
        if self.poll_count == 1:
            return _Response({
                "events": [{
                    "kind": "snapshot",
                    "text": "",
                    "delta": "<think>\n⟶tool",
                }],
                "next_offset": 1,
            })
        if self.poll_count == 2:
            return _Response({
                "events": [{
                    "kind": "snapshot",
                    "text": "",
                    "delta": (
                        " pwsh\n"
                        "command=Get-Content test.txt\n"
                        "description=Read file\n"
                        "⟵"
                    ),
                }],
                "next_offset": 2,
            })

        raw_tool_candidate = (
            "⟶tool pwsh\n"
            "command=Get-Content test.txt\n"
            "description=Read file\n"
            "⟵"
        )
        return _Response({
            "events": [{
                "kind": "done",
                "text": raw_tool_candidate,
                "delta": raw_tool_candidate,
                "is_fallback": True,
            }],
            "next_offset": 3,
        })

    async def post(self, path, **kwargs):
        self.calls.append(("POST", path, kwargs))
        return _Response({"cleared": True})


class _MissingStreamClient:
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        self.calls = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **kwargs):
        self.calls.append(("GET", path, kwargs))
        if "/swarm/jobs/status" in path:
            response = _Response({"detail": "Job not found"})
            response.status_code = 404
            return response
        return _Response({
            "events": [],
            "next_offset": 0,
            "summary": "Stream not found",
        })

    async def post(self, path, **kwargs):
        self.calls.append(("POST", path, kwargs))
        return _Response({"cleared": True})


class _MissingAssignedStreamClient(_MissingStreamClient):
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        super().__init__(base_url=base_url, **_kwargs)
        self.stream_polls = 0

    async def get(self, path, **kwargs):
        if "/swarm/jobs/status" in path:
            self.calls.append(("GET", path, kwargs))
            return _Response({"status": "assigned_stuck"})

        self.calls.append(("GET", path, kwargs))
        self.stream_polls += 1
        if self.stream_polls < 3:
            return _Response({
                "events": [],
                "next_offset": 0,
                "summary": "Stream not found",
            })
        return _Response({
            "events": [
                {"kind": "snapshot", "text": "late response"},
                {"kind": "done", "text": "late response"},
            ],
            "next_offset": 1,
        })


class _ForeverMissingAssignedStreamClient(_MissingAssignedStreamClient):
    instances = []

    async def get(self, path, **kwargs):
        if "/swarm/jobs/status" in path:
            self.calls.append(("GET", path, kwargs))
            return _Response({"status": "assigned_stuck"})

        self.calls.append(("GET", path, kwargs))
        self.stream_polls += 1
        return _Response({
            "events": [],
            "next_offset": 0,
            "summary": "Stream not found",
        })


class _DelayedMissingStreamClient:
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        self.stream_polls = 0
        self.calls = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **kwargs):
        self.calls.append(("GET", path, kwargs))
        if "/swarm/jobs/status" in path:
            return _Response({"status": "assigned_stuck"})
        self.stream_polls += 1
        if self.stream_polls == 1:
            return _Response({
                "events": [],
                "next_offset": 0,
                "summary": "Stream not found",
            })
        return _Response({
            "events": [
                {"kind": "snapshot", "text": "plain response"},
                {"kind": "done", "text": "plain response"},
            ],
            "next_offset": 1,
        })

    async def post(self, path, **kwargs):
        self.calls.append(("POST", path, kwargs))
        return _Response({"cleared": True})


class _StalledAfterProgressClient:
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        self.stream_polls = 0
        self.calls = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **kwargs):
        self.calls.append(("GET", path, kwargs))
        if "/swarm/jobs/status" in path:
            return _Response({"status": "assigned_stuck"})
        self.stream_polls += 1
        if self.stream_polls == 1:
            return _Response({
                "events": [{"kind": "snapshot", "text": "partial response"}],
                "next_offset": 1,
                "summary": "Read 1 event",
            })
        return _Response({
            "events": [],
            "next_offset": 1,
            "summary": "No new data",
        })

    async def post(self, path, **kwargs):
        self.calls.append(("POST", path, kwargs))
        return _Response({"cleared": True})


class _RawExampleSnapshotClient:
    def __init__(self, base_url=None, **_kwargs):
        self.poll_count = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **_kwargs):
        text = (
            ":::# set_as_hub rồi subagent\n"
            ":::tool set_as_hub\n"
            ":::\n"
            ":::tool subagent\n"
            "prompt=must stay raw\n"
            ":::\n"
            ":::\n"
        )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })

    async def post(self, _path, **_kwargs):
        return _Response({"cleared": True})


class _UnclosedUnicodeExampleSnapshotClient:
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        self.posts = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, _path, **_kwargs):
        text = (
            "⟶# Plaintext Response (No Tools)\n"
            "This is ordinary assistant prose, not an executable call.\n"
        )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })

    async def post(self, path, **kwargs):
        self.posts.append((path, kwargs))
        return _Response({"cleared": True})


class _MalformedExampleBeforeToolSnapshotClient:
    def __init__(self, base_url=None, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **_kwargs):
        text = (
            ":::#glob\n"
            "pattern=**\n"
            "path=C:\\workspace\n"
            ":::\n"
            ":::tool pwsh\n"
            "command=Get-ChildItem\n"
            "description=List files\n"
            "workdir=C:\\workspace\n"
            ":::\n"
        )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })

    async def post(self, _path, **_kwargs):
        return _Response({"cleared": True})


class _DirectNativeSnapshotClient:
    def __init__(self, base_url=None, **_kwargs):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **kwargs):
        self.calls.append(("GET", path, kwargs))
        text = (
            ":::ask_user_question\n"
            "@@+ questions\n"
            "id=next_step\n"
            "question=Continue?\n"
            "@@end\n"
            ":::"
        )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })

    async def post(self, path, **kwargs):
        self.calls.append(("POST", path, kwargs))
        return _Response({"cleared": True})


class _NativeGrammarFeedbackSnapshotClient:
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        self.base_url = base_url
        self.polls = {}
        self.enqueued = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **_kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({
                "status": "ok",
                "result": ":::tool run_commands\ncommand=Write-Output corrected\n:::",
            })
        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        self.polls[job_id] = self.polls.get(job_id, 0) + 1
        if job_id == "invalid-unicode-grammar-stream":
            text = (
                ":::tool write\n"
                "file_path=C:\\project\\main.py\n"
                "content=line one\n"
                "bare continuation\n"
                ":::\n"
            )
        elif job_id == "invalid-native-grammar-stream":
            text = ":::tool run_commands\n@@ commands =\n+ invalid\n@@end\n:::"
        else:
            if any("for write" in item.get("text", "") for item in self.enqueued):
                feedback = next(
                    item
                    for item in self.enqueued
                    if "for write" in item.get("text", "")
                )
                token = re.search(r"@draft-[0-9a-f]{12}", feedback["text"]).group(0)
                text = (
                    ":::tool write\n"
                    "file_path=C:\\project\\main.py\n"
                    f"content={token}\n"
                    ":::\n"
                )
            else:
                text = ":::tool run_commands\ncommand=Write-Output corrected\n:::"
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })

    async def post(self, path, **kwargs):
        if path == "/swarm/external/enqueue":
            self.enqueued.append(kwargs.get("json", {}))
        return _Response({"cleared": True})


class _NearMissNativeFeedbackSnapshotClient(
    _NativeGrammarFeedbackSnapshotClient
):
    instances = []

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "near-miss-native-stream":
            text = (
                "I will inspect tests.⟶tool pwsh\n"
                "command=ls tests\n"
                "description=List files in tests\n"
                "⟵"
            )
        else:
            text = (
                "⟶tool pwsh\n"
                "command=ls tests\n"
                "description=List files in tests\n"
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


class _StandardBoundaryGraceSnapshotClient(_NativeGrammarFeedbackSnapshotClient):
    instances = []

    @staticmethod
    def _text_for_job(job_id):
        if job_id == "mixed-boundary-valid-stream":
            return (
                "Let's list XAPK contents.:::tool pwsh\n"
                "command=Write-Output attached\n"
                "description=Attached boundary near-miss\n"
                ":::\n"
                "Retry with the required boundary.\n"
                ":::tool pwsh\n"
                "command=Write-Output strict-valid\n"
                "description=Strict valid call\n"
                ":::\n"
            )
        if job_id == "mixed-boundary-valid-stream-2":
            return (
                "Let me be efficient. Extract the main APK.:::tool pwsh\n"
                "command=Write-Output attached-second\n"
                "description=Historical attached boundary near-miss\n"
                ":::\n"
                "Retry with the required boundary.\n"
                ":::tool pwsh\n"
                "command=Write-Output strict-valid-second\n"
                "description=Historical strict valid call\n"
                ":::\n"
            )
        if job_id == "mixed-boundary-valid-stream-strict-first":
            return (
                ":::tool pwsh\n"
                "command=Write-Output strict-valid-first\n"
                "description=Strict valid call before near-miss\n"
                ":::\n"
                "Then an attached duplicate attempt.:::tool pwsh\n"
                "command=Write-Output attached-after\n"
                "description=Attached boundary near-miss after valid call\n"
                ":::\n"
            )
        if job_id == "invalid-boundary-grace-stream":
            return (
                "Run this.:::tool pwsh\n"
                "description=Missing required command\n"
                ":::\n"
            )
        if job_id == "nonstream-boundary-grace":
            return (
                "Run this.:::tool pwsh\n"
                "command=Write-Output nonstream-grace\n"
                "description=Grace call\n"
                ":::\n"
            )
        return (
            ":::tool pwsh\n"
            "command=Write-Output corrected\n"
            "description=Corrected call\n"
            ":::\n"
        )

    async def get(self, path, **_kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            job_id = path.split("task_id=", 1)[1].split("&", 1)[0]
            return _Response(
                {"status": "ok", "result": self._text_for_job(job_id)}
            )

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        text = self._text_for_job(job_id)
        return _Response(
            {
                "events": [
                    {"kind": "snapshot", "text": text},
                    {"kind": "done", "text": text},
                ],
                "next_offset": 1,
            }
        )


class _MissingUnicodeOpenerFallbackClient(_NativeGrammarFeedbackSnapshotClient):
    instances = []

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "missing-unicode-opener-fallback":
            terminal_text = (
                "The issue is likely that I emitted two read_files blocks? No, I emitted one "
                "block with two files entries. Hmm, the boundary error... maybe because the "
                "paths contain spaces which is fine. Let me retry with a single file entry.\n\n"
                "Actually the problem might be that the previous assistant message had a "
                "<tool_result> style... no. Let me just re-emit a clean single-file read.\n\n"
                "Actually the issue: the assistant message before had a line <tool_result> "
                "maybe? Let me just emit one clean block.tool read_files\n"
                "files[0].path=C:\\fixture\\ee_status.txt\n"
                "⟵"
            )
            return _Response({
                "events": [
                    {"kind": "snapshot", "text": "", "delta": "<think>\nThe"},
                    {"kind": "snapshot", "text": "", "delta": terminal_text[3:]},
                    {
                        "kind": "done",
                        "text": terminal_text,
                        "delta": terminal_text,
                        "is_fallback": True,
                    },
                ],
                "next_offset": 3,
            })

        corrected = (
            "⟶tool read_files\n"
            "files[0].path=C:\\fixture\\ee_status.txt\n"
            "⟵"
        )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": corrected},
                {"kind": "done", "text": corrected},
            ],
            "next_offset": 1,
        })


class _LineStartMissingUnicodeOpenerClient(_NativeGrammarFeedbackSnapshotClient):
    instances = []

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "missing-unicode-opener-grace":
            missing_opener = (
                "tool read_files\n"
                "files[0].path=C:\\fixture\\ee_status.txt\n"
                "⟵"
            )
            strict_block = (
                "⟶tool read_files\n"
                "files[0].path=C:\\fixture\\bridge_debug.log\n"
                "⟵"
            )
            text = f"{missing_opener}\n{strict_block}"
            return _Response({
                "events": [
                    {
                        "kind": "snapshot",
                        "text": "",
                        "delta": missing_opener[:29],
                    },
                    {
                        "kind": "snapshot",
                        "text": "",
                        "delta": f"{missing_opener[29:]}\n{strict_block}",
                    },
                    {"kind": "done", "text": text},
                ],
                "next_offset": 3,
            })
        else:
            text = (
                "⟶tool read_files\n"
                "files[0].path=C:\\fixture\\ee_status.txt\n"
                "⟵"
            )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })


class _LegacyToolRequestFeedbackSnapshotClient(
    _NativeGrammarFeedbackSnapshotClient
):
    instances = []

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        self.polls[job_id] = self.polls.get(job_id, 0) + 1
        if job_id == "legacy-tool-request-stream":
            text = (
                "Measured data is now authoritative.\n\n"
                "<tool requests>\n"
                '{"name":"editor","input":{"path":"C:\\\\work\\\\report.md","new_text":"fixed"}}\n'
                "</tool>\n\n"
                "<tool requests>\n"
                '{"name":"run_commands","input":{"commands":["python crosscheck3.py"]}}\n'
                "</tool>"
            )
            if self.polls[job_id] == 1:
                return _Response({
                    "events": [{"kind": "snapshot", "text": text}],
                    "next_offset": 1,
                })
            return _Response({
                "events": [{"kind": "done", "text": text}],
                "next_offset": 2,
            })

        text = (
            "⟶tool editor\n"
            "path=C:\\work\\report.md\n"
            "new_text=fixed\n"
            "⟵"
        )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })


class _DirtyXmlSplitTagFeedbackSnapshotClient(
    _NativeGrammarFeedbackSnapshotClient
):
    instances = []

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        self.polls[job_id] = self.polls.get(job_id, 0) + 1
        if job_id == "dirty-xml-split-tag-stream":
            part1 = (
                "<think>\nNeed to run check\n</think>\n\n"
                "Checking path.\n\n"
                "<run"
            )
            part2 = (
                "_commands>\n"
                "<commands>[\"Get-ChildItem\"]</commands>\n"
                "</run_commands>"
            )
            full = part1 + part2
            if self.polls[job_id] == 1:
                return _Response({
                    "events": [{"kind": "snapshot", "text": part1, "delta": part1}],
                    "next_offset": 1,
                })
            return _Response({
                "events": [
                    {"kind": "snapshot", "text": full, "delta": part2},
                    {"kind": "done", "text": full},
                ],
                "next_offset": 2,
            })

        text = (
            "⟶tool run_commands\n"
            "commands[0]=Get-ChildItem\n"
            "⟵"
        )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })


class _UnknownNativeToolFeedbackSnapshotClient(
    _NativeGrammarFeedbackSnapshotClient
):
    instances = []

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "unknown-native-tool-stream":
            text = (
                "⟶tool run_shell\n"
                "command=Get-ChildItem\n"
                "description=Deliberately undeclared tool\n"
                "⟵"
            )
        else:
            text = (
                "⟶tool pwsh\n"
                "command=Get-ChildItem\n"
                "description=Corrected declared tool\n"
                "⟵"
            )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })


class _UnicodeFrameGrammarFeedbackSnapshotClient(
    _NativeGrammarFeedbackSnapshotClient
):
    instances = []

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "invalid-unicode-frame-grammar-stream":
            text = (
                "<⟶tool write\n"
                "file_path=C:\\project\\main.py\n"
                "content=line one\n"
                "bare continuation\n"
                "⟵\""
            )
        else:
            feedback = next(
                item
                for item in self.enqueued
                if item.get("client_job_id", "").startswith("grammar-feedback-")
            )
            token = re.search(r"@draft-[0-9a-f]{12}", feedback["text"]).group(0)
            text = (
                "⟶tool write\n"
                "file_path=C:\\project\\main.py\n"
                f"content={token}\n"
                "⟵"
            )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })


class _DraftGrammarFeedbackSnapshotClient(_NativeGrammarFeedbackSnapshotClient):
    instances = []

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "draft-native-grammar-stream":
            text = (
                ":::tool edit\n"
                "file_path=C:\\project\\main.py\n"
                "new_string=<![CDATA[\n"
                "line one\n"
                "line two\n"
                "]] >\n"
                "bad_line\n"
                ":::"
            ).replace("]] >", "]]>")
        else:
            feedback = next(
                item
                for item in self.enqueued
                if item.get("client_job_id", "").startswith("grammar-feedback-")
            )
            token = re.search(r"@draft-[0-9a-f]{12}", feedback["text"]).group(0)
            text = (
                ":::tool edit\n"
                "file_path=C:\\project\\main.py\n"
                f"new_string={token}\n"
                ":::"
            )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })


class _UnclosedNativeGrammarFeedbackSnapshotClient(_DraftGrammarFeedbackSnapshotClient):
    instances = []

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "unclosed-native-grammar-stream":
            text = (
                ":::tool write\n"
                "file_path=C:\\project\\main.py\n"
                "content=<![CDATA[\n"
                "line one\n"
                "line two\n"
                ":::\n"
            )
        else:
            feedback = next(
                item
                for item in self.enqueued
                if item.get("client_job_id", "").startswith("grammar-feedback-")
            )
            token = re.search(r"@draft-[0-9a-f]{12}", feedback["text"]).group(0)
            text = (
                ":::tool write\n"
                "file_path=C:\\project\\main.py\n"
                f"content={token}\n"
                ":::\n"
            )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })


class _UnclosedUnicodeGrammarFeedbackSnapshotClient(
    _DraftGrammarFeedbackSnapshotClient
):
    instances = []

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "unclosed-unicode-grammar-stream":
            text = (
                ":::tool write\n"
                "file_path=C:\\project\\main.py\n"
                "content=「\n"
                "line one\n"
                "line two\n"
                ":::\n"
            )
        else:
            feedback = next(
                item
                for item in self.enqueued
                if item.get("client_job_id", "").startswith("grammar-feedback-")
            )
            token = re.search(r"@draft-[0-9a-f]{12}", feedback["text"]).group(0)
            text = (
                ":::tool write\n"
                "file_path=C:\\project\\main.py\n"
                f"content={token}\n"
                ":::\n"
            )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })


class _AttachedOuterCloserFeedbackSnapshotClient(
    _DraftGrammarFeedbackSnapshotClient
):
    instances = []

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "attached-outer-closer-stream":
            text = (
                "⟶tool write\n"
                "file_path=C:\\project\\main.py\n"
                "content=「\n"
                "line one\n"
                "line two\n"
                "」\n"
                "⟵Knights"
            )
        else:
            feedback = next(
                item
                for item in self.enqueued
                if item.get("client_job_id", "").startswith("grammar-feedback-")
            )
            token = re.search(r"@draft-[0-9a-f]{12}", feedback["text"]).group(0)
            text = (
                "⟶tool write\n"
                "file_path=C:\\project\\main.py\n"
                f"content={token}\n"
                "⟵"
            )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })


class _AttachedCdataGrammarFeedbackSnapshotClient(
    _DraftGrammarFeedbackSnapshotClient
):
    instances = []

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "attached-cdata-recovery-stream":
            text = (
                ":::tool edit\n"
                "file_path=C:\\project\\main.py\n"
                "old_string=<![CDATA[\n"
                "old line\n"
                "old end]]>\n"
                "new_string=<![CDATA[\n"
                "new line\n"
                "new end]]>\n"
                ":::\n"
            )
        elif job_id == "attached-unicode-recovery-stream":
            text = (
                ":::tool edit\n"
                "file_path=C:\\project\\main.py\n"
                "old_string=「\n"
                "old line\n"
                "old end」\n"
                "new_string=「\n"
                "new line\n"
                "new end」\n"
                ":::\n"
            )
        else:
            feedback = next(
                item
                for item in self.enqueued
                if item.get("client_job_id", "").startswith("grammar-feedback-")
            )
            tokens = re.findall(r"@draft-[0-9a-f]{12}", feedback["text"])
            assert len(tokens) == 2
            text = (
                ":::tool edit\n"
                "file_path=C:\\project\\main.py\n"
                f"old_string={tokens[0]}\n"
                f"new_string={tokens[1]}\n"
                ":::\n"
            )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })


class _SchemaGrammarFeedbackSnapshotClient(_DraftGrammarFeedbackSnapshotClient):
    instances = []

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "schema-feedback-stream":
            text = (
                ":::tool edit\n"
                "file_path=C:\\project\\main.py\n"
                "old_string=<![CDATA[\n"
                "old line\n"
                "old end\n"
                "]] >\n"
                ":::\n"
            ).replace("]] >", "]]>")
        else:
            feedback = next(
                item
                for item in self.enqueued
                if item.get("client_job_id", "").startswith("grammar-feedback-")
            )
            tokens = re.findall(r"@draft-[0-9a-f]{12}", feedback["text"])
            assert len(tokens) == 1
            text = (
                ":::tool edit\n"
                "file_path=C:\\project\\main.py\n"
                f"old_string={tokens[0]}\n"
                "new_string=new line\n"
                ":::\n"
            )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })


class _SchemaFieldNameFeedbackSnapshotClient(_NativeGrammarFeedbackSnapshotClient):
    instances = []

    async def get(self, path, **_kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return _Response({"status": "ok", "result": ""})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "schema-field-name-feedback-stream":
            text = (
                ":::tool read\n"
                "filepath=rat/ratcore.py\n"
                "limit=200\n"
                ":::"
            )
        else:
            text = (
                ":::tool read\n"
                "file_path=rat/rat_core.py\n"
                "limit=200\n"
                ":::"
            )
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })


class _SchemaThenPartialDoneSnapshotClient(_SchemaGrammarFeedbackSnapshotClient):
    """Reproduce schema feedback followed by a stale partial snapshot."""

    instances = []

    def __init__(self, base_url=None, **kwargs):
        super().__init__(base_url=base_url, **kwargs)
        self.initial_polls = 0

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return await super().get(path, **kwargs)

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        if job_id == "schema-partial-done-stream":
            self.initial_polls += 1
            edit_block = (
                ":::tool edit\n"
                "file_path=C:\\project\\main.py\n"
                "old_string=<![CDATA[\n"
                "old line\n"
                "]]" + ">\n"
                ":::\n"
            )
            # Keep the source edit semantically invalid (new_string is missing)
            # while the later authoritative snapshot closes glob correctly.
            partial = edit_block + (
                ":::tool glob\n"
                "pattern=**/*.png\n"
                "path=apps/web/public\n"
            )
            authoritative = partial + ":::\n"
            if self.initial_polls == 1:
                events = [{"kind": "snapshot", "text": partial}]
            else:
                events = [
                    {"kind": "snapshot", "text": authoritative},
                    {"kind": "done", "text": authoritative},
                ]
            return _Response({"events": events, "next_offset": self.initial_polls})

        return await super().get(path, **kwargs)


class _MixedNativeGrammarFeedbackSnapshotClient(_NativeGrammarFeedbackSnapshotClient):
    instances = []

    async def get(self, path, **kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return await super().get(path, **kwargs)
        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        self.polls[job_id] = self.polls.get(job_id, 0) + 1
        if job_id == "mixed-native-grammar-stream":
            text = (
                ":::tool read_files\n"
                "path=README.md\n"
                ":::\n"
                ":::tool run_commands\n"
                "@@ commands =\n"
                "+ invalid\n"
                "@@end\n"
                ":::"
            )
        else:
            text = ":::tool run_commands\ncommand=Write-Output corrected\n:::"
        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": 1,
        })


_STREAM_TEXT = (
    ":::tool run_commands\n"
    "@@ commands =\n"
    "+= Get-ChildItem -Force | Select-Object Mode,Length,Name | Format-Table -AutoSize\n"
    "+= git --no-pager status --short --branch\n"
    "@@end\n"
    ":::\n"
    ":::tool search_codebase\n"
    "@@ queries =\n"
    "+= package.json\n"
    "+= README\n"
    "+= \\\"scripts\\\"\\s*:\n"
    "@@end\n"
    ":::\n"
    ":::tool read_files\n"
    "@@+ files.path = C:\\workspace\\MirrorTab\\\n"
    "+= README.md\n"
    "+= package.json\n"
    "@@end\n"
    ":::\n"
)

_FIRST_BLOCK_END = _STREAM_TEXT.index(":::tool search_codebase")
_STREAM_TEXT_CUT_1 = _STREAM_TEXT[:_FIRST_BLOCK_END + 60]
_STREAM_TEXT_CUT_2 = _STREAM_TEXT[:_FIRST_BLOCK_END + 70]


@pytest.mark.asyncio
async def test_native_stream_parses_all_blocks_after_partial_snapshots():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "use_native_grammar_batch_mode": True,
            "native_grammar_syntax_version": "beta",
        },
        request_id="req-test-native-stream",
        target_tab_id=123,
        job_id="req-test-native-stream",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _SnapshotClient,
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
            "use_native_grammar_batch_mode": True,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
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

    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert [
        message["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
        for message in tool_messages
    ] == ["run_commands", "search_codebase", "read_files"]
    assert all(message["choices"][0]["finish_reason"] is None for message in tool_messages)

    arguments = {
        message["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]:
        json.loads(message["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"])
        for message in tool_messages
    }
    assert arguments["run_commands"]["commands"][0].startswith("Get-ChildItem")
    assert arguments["read_files"]["files"] == [
        {"path": "C:\\workspace\\MirrorTab\\README.md"},
        {"path": "C:\\workspace\\MirrorTab\\package.json"},
    ]

    terminal = messages[-1]["choices"][0]
    assert terminal["delta"] == {}
    assert terminal["finish_reason"] == "tool_calls"

    content_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("content", "").strip()
    ]
    assert not content_messages


@pytest.mark.asyncio
async def test_unicode_direct_array_append_reaches_client_tool_call_without_feedback():
    ctx = PipelineContext(
        request=SimpleNamespace(url=SimpleNamespace(port=3210)),
        stream=True,
        model="backend-os-browser",
        tools=[{
            "type": "function",
            "function": {
                "name": "search_codebase",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "queries": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["queries"],
                },
            },
        }],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "use_native_grammar_batch_mode": False,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="unicode-direct-array-append",
        target_tab_id=123,
        job_id="unicode-direct-array-append",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _UnicodeDirectAppendSnapshotClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value=ctx.bridge_settings,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            messages.extend(
                json.loads(event_line[6:])
                for event_line in line.splitlines()
                if event_line.startswith("data: {")
            )

    tool_calls = [
        tool_call
        for message in messages
        for tool_call in message["choices"][0]["delta"].get("tool_calls", [])
    ]
    assert len(tool_calls) == 1
    assert tool_calls[0]["function"]["name"] == "search_codebase"
    assert json.loads(tool_calls[0]["function"]["arguments"]) == {
        "queries": ["localhost", "target", "gateway", "domain"],
    }
    assert messages[-1]["choices"][0]["finish_reason"] == "tool_calls"
    client = _UnicodeDirectAppendSnapshotClient.instances[-1]
    assert not any(
        path == "/swarm/external/enqueue"
        for method, path, _ in client.calls
        if method == "POST"
    )


def _structured_tool_ctx(*, stream: bool) -> PipelineContext:
    case_id = "stream" if stream else "nonstream"
    return PipelineContext(
        request=SimpleNamespace(url=SimpleNamespace(port=3210)),
        stream=stream,
        model="backend-os-browser",
        tools=[{
            "type": "function",
            "function": {
                "name": "lookup",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                },
            },
        }],
        bridge_settings={
            "use_native_grammar_protocol": False,
            "native_grammar_syntax_version": "standard",
            "qa_daemon_enabled": False,
        },
        request_id=f"structured-tool-call-{case_id}",
        target_tab_id=123,
        job_id=f"structured-tool-call-{case_id}",
    )


@pytest.mark.asyncio
async def test_structured_tool_call_stream_preserves_id_and_suppresses_text_duplicate():
    ctx = _structured_tool_ctx(stream=True)

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _StructuredToolCallClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value=ctx.bridge_settings,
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

    tool_calls = [
        call
        for message in messages
        for call in message["choices"][0]["delta"].get("tool_calls", [])
    ]
    assert len(tool_calls) == 1
    assert tool_calls[0]["id"] == "call_structured_001"
    assert tool_calls[0]["function"] == {
        "name": "lookup",
        "arguments": '{"query":"alpha"}',
    }
    assert messages[-1]["choices"][0]["finish_reason"] == "tool_calls"
    assert not any(
        "<call:lookup>" in message["choices"][0]["delta"].get("content", "")
        for message in messages
    )


@pytest.mark.asyncio
async def test_structured_tool_call_nonstream_uses_same_call_id_without_terminal_reparse():
    ctx = _structured_tool_ctx(stream=False)

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _StructuredToolCallClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value=ctx.bridge_settings,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator._read_terminal_stream_text",
        return_value=None,
    ):
        response = await StreamOrchestrator.generate_sse(ctx)

    choice = response["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert len(choice["message"]["tool_calls"]) == 1
    call = choice["message"]["tool_calls"][0]
    assert call["id"] == "call_structured_001"
    assert call["function"] == {
        "name": "lookup",
        "arguments": '{"query":"alpha"}',
    }
    assert "<call:lookup>" not in (choice["message"]["content"] or "")


@pytest.mark.asyncio
async def test_retrying_continuation_keeps_one_client_stream_and_appends_new_snapshot():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": False,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
        request_id="continuation-client-stream",
        target_tab_id=123,
        job_id="continuation-client-stream",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _ContinuationStreamClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value={
            "use_native_grammar_protocol": False,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        raw_messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            raw_messages.extend(line.splitlines())

    content = "".join(
        json.loads(line[6:])["choices"][0]["delta"].get("content", "")
        for line in raw_messages
        if line.startswith("data: {")
    )
    assert "first" in content
    assert "continuation" in content
    assert sum(line == "data: [DONE]" for line in raw_messages) == 1
    client = _ContinuationStreamClient.instances[-1]
    assert [path for method, path, _ in client.calls if method == "POST"] == [
        "/swarm/streams/complete",
    ]


@pytest.mark.asyncio
async def test_scanner_deferred_continuation_releases_source_before_polling_replacement(monkeypatch):
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    settings = {
        "preferred_provider": "gemini",
        "use_native_grammar_protocol": False,
        "native_grammar_syntax_version": "standard",
        "qa_daemon_enabled": False,
        "mcp_scanner_integration_enabled": True,
    }
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[{
            "type": "function",
            "function": {
                "name": "backendos_mcp_search",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                },
            },
        }],
        bridge_settings=settings,
        request_id="scanner-fifo-source",
        target_tab_id=123,
        job_id="scanner-fifo-source",
    )

    async def no_sleep(_seconds):
        return None

    async def scanner_dispatch(tool_name, args, *, settings):
        assert tool_name == "mcp_search"
        assert args == {"query": "repo"}
        return {
            "status": "ok",
            "owner": "mcp_scanner",
            "tool": tool_name,
            "result": {"success": True, "data": {"results": []}},
        }

    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _ScannerFifoContinuationClient,
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        lambda _port: "http://127.0.0.1:3210",
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        lambda: "test-token",
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        lambda: settings,
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.dispatch_scanner_tool",
        scanner_dispatch,
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    )

    response = await StreamOrchestrator.generate_sse(ctx)
    messages = []
    async for raw in response.body_iterator:
        line = raw.decode() if isinstance(raw, bytes) else raw
        messages.extend(line.splitlines())

    client = _ScannerFifoContinuationClient.instances[-1]
    assert client.source_completed is True
    assert client.continuation_job_id
    assert any("continued after scanner" in item for item in messages)

    enqueue_index = next(
        index
        for index, (method, path, _kwargs) in enumerate(client.calls)
        if method == "POST" and path == "/swarm/external/enqueue"
    )
    source_complete_index = next(
        index
        for index, (method, path, kwargs) in enumerate(client.calls)
        if method == "POST"
        and path == "/swarm/streams/complete"
        and (kwargs.get("json") or {}).get("task_id") == "scanner-fifo-source"
    )
    continuation_poll_index = next(
        index
        for index, (method, path, _kwargs) in enumerate(client.calls)
        if method == "GET"
        and f"/swarm/streams/{client.continuation_job_id}" in path
    )
    assert enqueue_index < source_complete_index < continuation_poll_index


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure_reason", "failure_status", "expected_message"),
    [
        (
            "http_status",
            503,
            "Provider continuation failed before a replacement stream was created (http_status).",
        ),
        (
            "connector_row_missing",
            502,
            "Provider task failed (connector_row_missing).",
        ),
    ],
)
async def test_continuation_failure_ends_client_stream_without_parsing_incomplete_thinking(
    monkeypatch, failure_reason, failure_status, expected_message
):
    monkeypatch.setattr(_ContinuationFailureClient, "failure_reason", failure_reason)
    monkeypatch.setattr(_ContinuationFailureClient, "failure_status", failure_status)
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[{
            "type": "function",
            "function": {
                "name": "pwsh",
                "parameters": {"type": "object", "properties": {"command": {"type": "string"}}},
            },
        }],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
        request_id="continuation-failed-client-stream",
        target_tab_id=123,
        job_id="continuation-failed-client-stream",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _ContinuationFailureClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value=ctx.bridge_settings,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            messages.extend(
                event_line for event_line in line.splitlines()
                if event_line.startswith("data: ")
            )

    choice_messages = [
        json.loads(item[6:])
        for item in messages
        if item.startswith("data: {") and "choices" in json.loads(item[6:])
    ]
    assert not any(
        message["choices"][0]["delta"].get("tool_calls")
        for message in choice_messages
    )
    assert any(
        expected_message
        in message["choices"][0]["delta"].get("content", "")
        for message in choice_messages
    )
    error_messages = [
        json.loads(item[6:])
        for item in messages
        if item.startswith("data: {") and "error" in json.loads(item[6:])
    ]
    assert error_messages == [{
        "error": {
            "message": expected_message,
            "type": "server_error",
            "code": failure_reason,
        }
    }]
    assert messages[-1] == "data: [DONE]"
    client = _ContinuationFailureClient.instances[-1]
    assert [path for method, path, _ in client.calls if method == "POST"] == [
        "/swarm/streams/complete",
    ]


@pytest.mark.asyncio
async def test_pre_acceptance_provider_failure_rolls_back_prompt_contract_cache(monkeypatch):
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": False,
            "qa_daemon_enabled": False,
        },
        request_id="pre-acceptance-cache-rollback",
        target_tab_id=910003,
        actual_enqueue_tab_id=910003,
        job_id="pre-acceptance-cache-rollback",
    )
    reset_calls = []

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _PreAcceptanceFailureClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value=ctx.bridge_settings,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.reset_tab_prompt_contract_state",
        side_effect=lambda tab_id: reset_calls.append(tab_id),
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            messages.extend(
                event_line for event_line in line.splitlines()
                if event_line.startswith("data: ")
            )

    assert reset_calls == [910003]
    assert messages[-1] == "data: [DONE]"


@pytest.mark.asyncio
async def test_think_only_fallback_reparses_native_tool_after_partial_think_snapshot():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    tool = {
        "type": "function",
        "function": {
            "name": "pwsh",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "description": {"type": "string"},
                },
            },
        },
    }
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[tool],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "use_native_grammar_batch_mode": False,
            "qa_daemon_enabled": False,
        },
        request_id="think-only-fallback",
        target_tab_id=123,
        job_id="think-only-fallback",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _ThinkOnlyFallbackClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value=ctx.bridge_settings,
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

    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert len(tool_messages) == 1
    assert tool_messages[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"] == "pwsh"
    assert messages[-1]["choices"][0]["finish_reason"] == "tool_calls"


@pytest.mark.asyncio
async def test_missing_stream_is_cleaned_up_instead_of_polling_forever():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
        },
        request_id="missing-stream",
        target_tab_id=123,
        job_id="missing-stream",
    )

    async def no_sleep(_seconds):
        return None

    quarantined = []
    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _MissingStreamClient,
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
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.STREAM_MISSING_TIMEOUT_SECONDS",
        -1.0,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.quarantine_tab_routing_state",
        side_effect=quarantined.append,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator._append_timeout_fence",
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            messages.extend(
                event_line
                for event_line in line.splitlines()
                if event_line.startswith("data: ")
            )

    client = _MissingStreamClient.instances[-1]
    assert [path for method, path, _ in client.calls if method == "POST"] == [
        "/swarm/streams/complete",
    ]
    assert client.calls[-1][2]["json"] == {
        "task_id": "missing-stream",
        "tab_id": 123,
    }
    assert quarantined == [123]
    assert any("worker tab is no longer available" in item for item in messages)
    assert messages[-1] == "data: [DONE]"


@pytest.mark.asyncio
async def test_missing_stream_grace_allows_delayed_stream_creation():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
        },
        request_id="delayed-stream",
        target_tab_id=123,
        job_id="delayed-stream",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _DelayedMissingStreamClient,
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
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            messages.extend(
                event_line
                for event_line in line.splitlines()
                if event_line.startswith("data: ")
            )

    client = _DelayedMissingStreamClient.instances[-1]
    assert client.stream_polls == 2
    assert [path for method, path, _ in client.calls if method == "POST"] == [
        "/swarm/streams/complete",
    ]
    assert messages[-1] == "data: [DONE]"


@pytest.mark.asyncio
async def test_missing_stream_does_not_cleanup_while_job_stays_assigned():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
        },
        request_id="missing-assigned-stream",
        target_tab_id=123,
        job_id="missing-assigned-stream",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _MissingAssignedStreamClient,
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
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ), patch(
        # Force the missing-stream grace branch on the first empty poll; the
        # assigned_stuck status must prevent destructive cleanup.
        "bridge_core.pipeline.stream_orchestrator.STREAM_MISSING_TIMEOUT_SECONDS",
        -1.0,
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            messages.extend(
                event_line
                for event_line in line.splitlines()
                if event_line.startswith("data: ")
            )

    client = _MissingAssignedStreamClient.instances[-1]
    assert client.stream_polls == 3
    assert [path for method, path, _ in client.calls if method == "POST"] == [
        "/swarm/streams/complete",
    ]
    assert not any("Stream was not created" in item for item in messages)
    assert messages[-1] == "data: [DONE]"


@pytest.mark.asyncio
async def test_missing_assigned_stream_hits_configured_response_deadline():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
        },
        request_id="missing-assigned-stream-deadline",
        target_tab_id=123,
        job_id="missing-assigned-stream-deadline",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _ForeverMissingAssignedStreamClient,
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
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.STREAM_MISSING_TIMEOUT_SECONDS",
        -1.0,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator._response_wait_timeout_seconds",
        return_value=0.02,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator._append_timeout_fence",
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            messages.extend(
                event_line
                for event_line in line.splitlines()
                if event_line.startswith("data: ")
            )

    client = _ForeverMissingAssignedStreamClient.instances[-1]
    assert client.stream_polls > 1
    assert any(
        "/swarm/jobs/status" in path
        for method, path, _ in client.calls
        if method == "GET"
    )
    assert [path for method, path, _ in client.calls if method == "POST"] == [
        "/swarm/streams/complete",
    ]
    assert any("configured response deadline" in item for item in messages)
    error_messages = [
        json.loads(item[6:])
        for item in messages
        if item.startswith("data: {") and "error" in json.loads(item[6:])
    ]
    assert error_messages == [{
        "error": {
            "message": "Provider stream was not created before the configured response deadline",
            "type": "server_error",
            "code": "provider_stream_stalled",
        }
    }]
    assert messages[-1] == "data: [DONE]"


@pytest.mark.asyncio
async def test_missing_assigned_stream_can_arrive_after_legacy_cap_before_global_deadline():
    """An active Gemini turn gets the configured response window, not 120 seconds.

    This replays the live failure shape: the provider has accepted work and the
    swarm job remains assigned, but its task stream appears only after the old
    hidden 120-second startup cap. The global 30-minute deadline must keep the
    client stream alive long enough to consume that late provider result.
    """
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
        },
        request_id="missing-assigned-stream-after-legacy-cap",
        target_tab_id=123,
        job_id="missing-assigned-stream-after-legacy-cap",
        provider_response_wait_timeout_ms=1_800_000,
    )

    class LateAssignedStreamClient(_ForeverMissingAssignedStreamClient):
        instances = []

        async def get(self, path, **kwargs):
            if "/swarm/jobs/status" in path:
                self.calls.append(("GET", path, kwargs))
                return _Response({"status": "assigned_stuck"})

            self.calls.append(("GET", path, kwargs))
            self.stream_polls += 1
            if self.stream_polls <= 3:
                return _Response({
                    "events": [],
                    "next_offset": 0,
                    "summary": "Stream not found",
                })
            return _Response({
                "events": [
                    {"kind": "snapshot", "text": "late Gemini response"},
                    {"kind": "done", "text": "late Gemini response"},
                ],
                "next_offset": 1,
                "summary": "Read 2 events",
            })

    class AdvancingClock:
        def __init__(self):
            self.value = 0.0

        def __call__(self):
            self.value += 70.0
            return self.value

    async def no_sleep(_seconds):
        return None

    clock = AdvancingClock()
    timeout_fences = []
    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        LateAssignedStreamClient,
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
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.time.monotonic",
        clock,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.STREAM_MISSING_TIMEOUT_SECONDS",
        -1.0,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator._append_timeout_fence",
        side_effect=lambda job_id, reason: timeout_fences.append((job_id, reason)) or True,
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            messages.extend(
                event_line
                for event_line in line.splitlines()
                if event_line.startswith("data: ")
            )

    client = LateAssignedStreamClient.instances[-1]
    assert clock.value > 120.0
    assert client.stream_polls == 4
    assert timeout_fences == []
    assert any("late Gemini response" in item for item in messages)
    assert not any("configured response deadline" in item for item in messages)
    assert messages[-1] == "data: [DONE]"


@pytest.mark.asyncio
async def test_stream_stall_after_progress_uses_no_progress_cleanup():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
        },
        request_id="stalled-after-progress",
        target_tab_id=123,
        job_id="stalled-after-progress",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _StalledAfterProgressClient,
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
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.STREAM_NO_PROGRESS_TIMEOUT_SECONDS",
        -1.0,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator._append_timeout_fence",
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            messages.extend(
                event_line
                for event_line in line.splitlines()
                if event_line.startswith("data: ")
            )

    client = _StalledAfterProgressClient.instances[-1]
    assert [path for method, path, _ in client.calls if method == "POST"] == [
        "/swarm/streams/complete",
    ]
    assert any("Stream made no progress" in item for item in messages)
    error_messages = [
        json.loads(item[6:])
        for item in messages
        if item.startswith("data: {") and "error" in json.loads(item[6:])
    ]
    assert error_messages == [{
        "error": {
            "message": "Stream made no progress before the worker became available",
            "type": "server_error",
            "code": "provider_stream_stalled",
        }
    }]
    assert messages[-1] == "data: [DONE]"


@pytest.mark.asyncio
async def test_native_stream_returns_example_comment_raw_without_parsing_nested_tools():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
        },
        request_id="raw-example-stream",
        target_tab_id=123,
        job_id="raw-example-stream",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _RawExampleSnapshotClient,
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
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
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

    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    content = "".join(
        message["choices"][0]["delta"].get("content", "")
        for message in messages
    )

    assert tool_messages == []
    assert ":::# set_as_hub rồi subagent" in content
    assert ":::tool subagent" in content
    assert "must stay raw" in content


@pytest.mark.asyncio
async def test_unclosed_unicode_example_heading_stays_prose_without_raw_followup_injection():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
        },
        request_id="unclosed-unicode-example",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="unclosed-unicode-example",
    )

    class _RecordingEngine:
        def __init__(self):
            self.queue_calls = []

        def queue_injection(self, *args, **kwargs):
            self.queue_calls.append((args, kwargs))

    async def no_sleep(_seconds):
        return None

    recording_engine = _RecordingEngine()
    fake_swarm_engine_module = SimpleNamespace(swarm_engine=recording_engine)
    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _UnclosedUnicodeExampleSnapshotClient,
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
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ), patch.dict(sys.modules, {"swarm_engine": fake_swarm_engine_module}):
        response = await StreamOrchestrator.generate_sse(ctx)
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            for event_line in line.splitlines():
                if event_line.startswith("data: {"):
                    messages.append(json.loads(event_line[6:]))

    content = "".join(
        message["choices"][0]["delta"].get("content", "")
        for message in messages
    )
    client = _UnclosedUnicodeExampleSnapshotClient.instances[-1]
    assert content == (
        "⟶# Plaintext Response (No Tools)\n"
        "This is ordinary assistant prose, not an executable call.\n"
    )
    assert recording_engine.queue_calls == []
    assert [path for path, _kwargs in client.posts] == ["/swarm/streams/complete"]


@pytest.mark.asyncio
async def test_malformed_example_marker_does_not_hide_following_native_tool():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "pwsh",
                    "parameters": {"type": "object"},
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
        request_id="malformed-example-before-tool",
        target_tab_id=123,
        job_id="malformed-example-before-tool",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _MalformedExampleBeforeToolSnapshotClient,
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
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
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

    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert len(tool_messages) == 1
    assert (
        tool_messages[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
        == "pwsh"
    )
    content = "".join(
        message["choices"][0]["delta"].get("content", "")
        for message in messages
    )
    assert ":::#glob" in content


@pytest.mark.parametrize("dashboard_batch_enabled", [True, False])
@pytest.mark.asyncio
async def test_native_stream_recovers_declared_direct_marker_as_tool_call(dashboard_batch_enabled):
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    job_id = f"direct-native-marker-{int(dashboard_batch_enabled)}"
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "ask_user_question",
                    "parameters": {"type": "object"},
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "use_native_grammar_batch_mode": True,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
        request_id=job_id,
        target_tab_id=123,
        job_id=job_id,
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _DirectNativeSnapshotClient,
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
            "use_native_grammar_batch_mode": dashboard_batch_enabled,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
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

    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert len(tool_messages) == 1
    assert (
        tool_messages[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
        == "ask_user_question"
    )
    tool_args = json.loads(
        tool_messages[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"]
    )
    assert tool_args["questions"][0]["id"] == "next_step"


@pytest.mark.asyncio
async def test_complete_attached_native_opener_is_grace_passed_without_feedback():
    _NearMissNativeFeedbackSnapshotClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "pwsh",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {"type": "string"},
                            "description": {"type": "string"},
                        },
                        "required": ["command"],
                    },
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="near-miss-native-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="near-miss-native-stream",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _NearMissNativeFeedbackSnapshotClient,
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

    client = _NearMissNativeFeedbackSnapshotClient.instances[-1]
    feedback = [
        item
        for item in client.enqueued
        if item.get("client_job_id", "").startswith("grammar-feedback-")
    ]
    assert feedback == []

    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert len(tool_messages) == 1
    assert (
        tool_messages[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
        == "pwsh"
    )
    tool_args = json.loads(
        tool_messages[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"]
    )
    assert tool_args["command"] == "ls tests"


@pytest.mark.parametrize(
    ("job_id", "expected_command"),
    [
        ("mixed-boundary-valid-stream", "Write-Output strict-valid"),
        ("mixed-boundary-valid-stream-2", "Write-Output strict-valid-second"),
        (
            "mixed-boundary-valid-stream-strict-first",
            "Write-Output strict-valid-first",
        ),
    ],
)
@pytest.mark.asyncio
async def test_strict_native_call_takes_priority_over_attached_near_miss(
    job_id,
    expected_command,
):
    _StandardBoundaryGraceSnapshotClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "pwsh",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {"type": "string"},
                            "description": {"type": "string"},
                        },
                        "required": ["command"],
                    },
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
        request_id=job_id,
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id=job_id,
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _StandardBoundaryGraceSnapshotClient,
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
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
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

    client = _StandardBoundaryGraceSnapshotClient.instances[-1]
    feedback = [
        item
        for item in client.enqueued
        if item.get("client_job_id", "").startswith("grammar-feedback-")
    ]
    assert feedback == []

    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert len(tool_messages) == 1
    tool_args = json.loads(
        tool_messages[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"]
    )
    assert tool_args["command"] == expected_command


@pytest.mark.asyncio
async def test_attached_boundary_grace_still_feedbacks_invalid_schema():
    _StandardBoundaryGraceSnapshotClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "pwsh",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {"type": "string"},
                            "description": {"type": "string"},
                        },
                        "required": ["command"],
                    },
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
        request_id="invalid-boundary-grace-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="invalid-boundary-grace-stream",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _StandardBoundaryGraceSnapshotClient,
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
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        async for _raw in response.body_iterator:
            pass

    client = _StandardBoundaryGraceSnapshotClient.instances[-1]
    feedback = [
        item
        for item in client.enqueued
        if item.get("client_job_id", "").startswith("grammar-feedback-")
    ]
    assert len(feedback) == 1
    assert "Schema error:" in feedback[0]["text"]
    assert "command" in feedback[0]["text"]


@pytest.mark.asyncio
async def test_nonstream_attached_boundary_grace_emits_client_tool_with_correlation_flag():
    _StandardBoundaryGraceSnapshotClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=False,
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "pwsh",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {"type": "string"},
                            "description": {"type": "string"},
                        },
                        "required": ["command"],
                    },
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
        request_id="nonstream-boundary-grace",
        target_tab_id=123,
        route_mode="electron",
        job_id="nonstream-boundary-grace",
    )

    async def no_sleep(_seconds):
        return None

    registrations = []

    def register_emitted_tool(*_args, **kwargs):
        registrations.append(kwargs)
        return "call_nonstream_boundary_grace"

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _StandardBoundaryGraceSnapshotClient,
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
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator._register_emitted_client_tool",
        side_effect=register_emitted_tool,
    ):
        response = await StreamOrchestrator.generate_sse(ctx)

    message = response["choices"][0]["message"]
    assert len(message["tool_calls"]) == 1
    tool_call = message["tool_calls"][0]
    assert tool_call["function"]["name"] == "pwsh"
    assert json.loads(tool_call["function"]["arguments"])["command"] == (
        "Write-Output nonstream-grace"
    )
    assert registrations == [
        {
            "direct_tab_id": 123,
            "standalone_boundary_grace": True,
        }
    ]


@pytest.mark.asyncio
async def test_think_fallback_with_missing_unicode_opener_is_feedbacked_without_raw_client_output():
    _MissingUnicodeOpenerFallbackClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "read_files",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "files": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {"path": {"type": "string"}},
                                    "required": ["path"],
                                },
                            },
                        },
                        "required": ["files"],
                    },
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="missing-unicode-opener-fallback",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="missing-unicode-opener-fallback",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _MissingUnicodeOpenerFallbackClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value=ctx.bridge_settings,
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

    client = _MissingUnicodeOpenerFallbackClient.instances[-1]
    feedback = next(
        item
        for item in client.enqueued
        if item.get("client_job_id", "").startswith("grammar-feedback-")
    )
    assert "Native tool boundary error: tool opener is missing the required Unicode frame marker" in feedback["text"]
    assert "Previous native tool call for read_files was rejected before execution." in feedback["text"]

    content = "".join(
        message["choices"][0]["delta"].get("content") or ""
        for message in messages
    )
    assert "block.tool read_files" not in content

    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert len(tool_messages) == 1
    tool_call = tool_messages[0]["choices"][0]["delta"]["tool_calls"][0]
    assert tool_call["function"]["name"] == "read_files"
    assert json.loads(tool_call["function"]["arguments"]) == {
        "files": [{"path": "C:\\fixture\\ee_status.txt"}]
    }
    assert messages[-1]["choices"][0]["finish_reason"] == "tool_calls"


@pytest.mark.asyncio
async def test_line_start_missing_unicode_opener_is_reframed_without_raw_client_output():
    _LineStartMissingUnicodeOpenerClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "read_files",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "files": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {"path": {"type": "string"}},
                                    "required": ["path"],
                                },
                            },
                        },
                        "required": ["files"],
                    },
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="missing-unicode-opener-grace",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="missing-unicode-opener-grace",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _LineStartMissingUnicodeOpenerClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value=ctx.bridge_settings,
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

    client = _LineStartMissingUnicodeOpenerClient.instances[-1]
    assert not any(
        item.get("client_job_id", "").startswith("grammar-feedback-")
        for item in client.enqueued
    )
    content = "".join(
        message["choices"][0]["delta"].get("content") or ""
        for message in messages
    )
    assert "tool read_files" not in content
    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert len(tool_messages) == 2
    tool_calls = [
        message["choices"][0]["delta"]["tool_calls"][0]
        for message in tool_messages
    ]
    assert [tool_call["function"]["name"] for tool_call in tool_calls] == [
        "read_files",
        "read_files",
    ]
    assert [json.loads(tool_call["function"]["arguments"]) for tool_call in tool_calls] == [
        {"files": [{"path": "C:\\fixture\\ee_status.txt"}]},
        {"files": [{"path": "C:\\fixture\\bridge_debug.log"}]},
    ]
    assert messages[-1]["choices"][0]["finish_reason"] == "tool_calls"


@pytest.mark.asyncio
async def test_legacy_tool_request_is_feedbacked_without_raw_client_leak():
    _LegacyToolRequestFeedbackSnapshotClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "editor",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "new_text": {"type": "string"},
                        },
                        "required": ["path", "new_text"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "run_commands",
                    "parameters": {
                        "type": "object",
                        "properties": {"commands": {"type": "array"}},
                    },
                },
            },
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="legacy-tool-request-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="legacy-tool-request-stream",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _LegacyToolRequestFeedbackSnapshotClient,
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

    client = _LegacyToolRequestFeedbackSnapshotClient.instances[-1]
    feedback = next(
        item
        for item in client.enqueued
        if item.get("client_job_id", "").startswith("grammar-feedback-")
    )
    assert feedback["tab_id"] == 456
    assert feedback["client_pacing_mode"] == "feedback"
    assert "legacy <tool requests> wrapper is not the active native grammar" in feedback["text"]
    assert "Previous native tool call for editor was rejected before execution." in feedback["text"]

    content = "".join(
        message["choices"][0]["delta"].get("content", "")
        for message in messages
    )
    assert "<tool requests>" not in content
    assert '"name":"editor"' not in content
    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert len(tool_messages) == 1
    assert (
        tool_messages[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
        == "editor"
    )


@pytest.mark.asyncio
async def test_dirty_xml_split_tag_is_feedbacked_without_raw_client_leak():
    _DirtyXmlSplitTagFeedbackSnapshotClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "run_commands",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "commands": {
                                "type": "array",
                                "items": {"type": "string"},
                            }
                        },
                        "required": ["commands"],
                    },
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="dirty-xml-split-tag-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="dirty-xml-split-tag-stream",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _DirtyXmlSplitTagFeedbackSnapshotClient,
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

    client = _DirtyXmlSplitTagFeedbackSnapshotClient.instances[-1]
    feedback = next(
        item
        for item in client.enqueued
        if item.get("client_job_id", "").startswith("grammar-feedback-")
    )
    assert feedback["tab_id"] == 456
    assert feedback["client_pacing_mode"] == "feedback"
    assert "Previous native tool call for run_commands was rejected before execution." in feedback["text"]

    content = "".join(
        message["choices"][0]["delta"].get("content", "")
        for message in messages
    )
    assert "<run_commands>" not in content
    assert "<run" not in content
    assert "<commands>" not in content
    assert "Checking path." in content

    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert len(tool_messages) == 1
    assert (
        tool_messages[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
        == "run_commands"
    )


@pytest.mark.asyncio
async def test_undeclared_native_tool_is_feedbacked_before_unknown_tool_result():
    _UnknownNativeToolFeedbackSnapshotClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "pwsh",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {"type": "string"},
                            "description": {"type": "string"},
                        },
                        "required": ["command"],
                    },
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="unknown-native-tool-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="unknown-native-tool-stream",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _UnknownNativeToolFeedbackSnapshotClient,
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

    client = _UnknownNativeToolFeedbackSnapshotClient.instances[-1]
    feedback = next(
        item
        for item in client.enqueued
        if item.get("client_job_id", "").startswith("grammar-feedback-")
    )
    assert feedback["text"].startswith(
        "Previous native tool call for run_shell was rejected before execution."
    )
    assert "Schema error: UNKNOWN_TOOL_NAME at run_shell" in feedback["text"]
    assert "run_shell" in feedback["text"]
    assert "tool_result unknown_tool" not in feedback["text"]

    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert tool_messages
    assert (
        tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
        == "pwsh"
    )


@pytest.mark.parametrize("syntax_version", ["standard", "beta", "unicode_batch_v1"])
@pytest.mark.asyncio
async def test_native_stream_retries_invalid_grammar_as_internal_feedback(
    syntax_version,
):
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    test_tools = []
    if syntax_version == "unicode_batch_v1":
        test_tools = [
            {
                "type": "function",
                "function": {
                    "name": "write",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "file_path": {"type": "string"},
                            "content": {"type": "string"},
                        },
                    },
                },
            }
        ]
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=test_tools,
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": syntax_version,
        },
        request_id=(
            "invalid-unicode-grammar-stream"
            if syntax_version == "unicode_batch_v1"
            else "invalid-native-grammar-stream"
        ),
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id=(
            "invalid-unicode-grammar-stream"
            if syntax_version == "unicode_batch_v1"
            else "invalid-native-grammar-stream"
        ),
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _NativeGrammarFeedbackSnapshotClient,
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
            "native_grammar_syntax_version": syntax_version,
            "qa_daemon_enabled": False,
        },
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

    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert len(tool_messages) == 1
    expected_tool_name = "write" if syntax_version == "unicode_batch_v1" else "run_commands"
    assert (
        tool_messages[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
        == expected_tool_name
    )
    content = "".join(
        message["choices"][0]["delta"].get("content", "")
        for message in messages
    )
    assert "[System Error]" not in content

    feedback_client = _NativeGrammarFeedbackSnapshotClient.instances[-1]
    feedback = next(
        item for item in feedback_client.enqueued
        if item.get("client_job_id", "").startswith("grammar-feedback-")
    )
    assert feedback["tab_id"] == 456
    assert feedback["submit_enabled"] is False
    assert feedback["client_pacing_mode"] == "feedback"
    expected_feedback_tool = "write" if syntax_version == "unicode_batch_v1" else "run_commands"
    assert (
        f"Previous native tool call for {expected_feedback_tool} was rejected before execution"
        in feedback["text"]
    )
    assert "[BackendOS Native Tool Result]" not in feedback["text"]
    if syntax_version == "unicode_batch_v1":
        assert "Native syntax error: tool_name=write; parameter=content; line=3;" in feedback["text"]
        assert "received=bare continuation line;" in feedback["text"]
        assert "Unicode framing: use path=value for one-line values" not in feedback["text"]
        assert "use path=「 for real newlines" not in feedback["text"]
        token_match = re.search(r"@draft-[0-9a-f]{12}", feedback["text"])
        assert token_match is not None
        assert "Re-emit exactly one complete native tool call using the active grammar established at the beginning." in feedback["text"]
        assert "Output only that block; no answer, explanation, summary, manual workaround, alternate syntax, or extra delimiters." in feedback["text"]
        assert "Use these draft assignments literally:" in feedback["text"]
        assert f"content={token_match.group(0)}" in feedback["text"]
        assert "Do not regenerate, quote, or multiline-frame these fields; do not emit any assignment outside the block." in feedback["text"]
        assert "expected=path=value." in feedback["text"]
        assert "No draft token is available" not in feedback["text"]
        assert "Use the declared schema." not in feedback["text"]
        assert "The stored value is restored before delivery." not in feedback["text"]
        assert "@draft-" in feedback["text"]
    else:
        assert "Native syntax error: tool_name=run_commands; parameter=unknown; line=1;" in feedback["text"]
        assert "received=batch or scope marker;" in feedback["text"]
        assert "Use direct key=value assignments with indexed paths" in feedback["text"]


@pytest.mark.asyncio
async def test_unicode_frame_stream_retries_with_profile_boundary_and_draft():
    _UnicodeFrameGrammarFeedbackSnapshotClient.instances.clear()
    draft_store.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "write",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "file_path": {"type": "string"},
                            "content": {"type": "string"},
                        },
                    },
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "use_native_grammar_batch_mode": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="invalid-unicode-frame-grammar-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="invalid-unicode-frame-grammar-stream",
    )

    async def no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _UnicodeFrameGrammarFeedbackSnapshotClient,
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
                "use_native_grammar_batch_mode": True,
                "native_grammar_syntax_version": "unicode_frame_v1",
                "qa_daemon_enabled": False,
            },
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

        client = _UnicodeFrameGrammarFeedbackSnapshotClient.instances[-1]
        feedbacks = [
            item
            for item in client.enqueued
            if item.get("client_job_id", "").startswith("grammar-feedback-")
        ]
        assert feedbacks, (client.enqueued, messages)
        feedback = feedbacks[0]
        assert "Unicode framing: use path=value for one-line values" not in feedback["text"]
        token_match = re.search(r"@draft-[0-9a-f]{12}", feedback["text"])
        assert token_match is not None
        assert "Re-emit exactly one complete native tool call using the active grammar established at the beginning." in feedback["text"]
        assert "Use these draft assignments literally:" in feedback["text"]
        assert "Do not regenerate, quote, or multiline-frame these fields; do not emit any assignment outside the block." in feedback["text"]
        assert f"content={token_match.group(0)}" in feedback["text"]
        assert "Native syntax error: tool_name=write; parameter=content; line=3;" in feedback["text"]
        assert "received=bare continuation line;" in feedback["text"]
        assert "expected=path=value." in feedback["text"]

        tool_messages = [
            message
            for message in messages
            if message["choices"][0]["delta"].get("tool_calls")
        ]
        assert tool_messages
        assert (
            tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
            == "write"
        )
    finally:
        draft_store.clear()


@pytest.mark.parametrize("dashboard_native_enabled", [True, False])
@pytest.mark.asyncio
async def test_non_stream_native_grammar_feedback_is_not_returned_as_assistant_text(dashboard_native_enabled):
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    job_id = f"invalid-native-grammar-non-stream-{int(dashboard_native_enabled)}"
    ctx = PipelineContext(
        request=request,
        stream=False,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
        },
        request_id=job_id,
        target_tab_id=123,
        route_mode="electron",
        job_id=job_id,
    )

    async def no_sleep(_seconds):
        return None

    emitted_ids = []

    def register_emitted_tool(*_args, **_kwargs):
        call_id = f"call_nonstream_visible_{len(emitted_ids) + 1}"
        emitted_ids.append(call_id)
        return call_id

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _NativeGrammarFeedbackSnapshotClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value={
            "use_native_grammar_protocol": dashboard_native_enabled,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator._register_emitted_client_tool",
        side_effect=register_emitted_tool,
    ):
        response = await StreamOrchestrator.generate_sse(ctx)

    message = response["choices"][0]["message"]
    assert "[System Error]" not in (message.get("content") or "")
    assert message["tool_calls"][0]["function"]["name"] == "run_commands"
    assert emitted_ids == ["call_nonstream_visible_1"]
    assert message["tool_calls"][0]["id"] == emitted_ids[0]


@pytest.mark.asyncio
async def test_native_grammar_feedback_preserves_valid_tool_call_indexes():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
        },
        request_id="mixed-native-grammar-stream",
        target_tab_id=123,
        job_id="mixed-native-grammar-stream",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _MixedNativeGrammarFeedbackSnapshotClient,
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
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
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

    tool_messages = [
        message["choices"][0]["delta"]["tool_calls"][0]
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert [call["index"] for call in tool_messages] == [0, 1]
    assert [call["function"]["name"] for call in tool_messages] == [
        "read_files",
        "run_commands",
    ]


class _ClientDelegationSnapshotClient:
    instances = []

    def __init__(self, base_url=None, **_kwargs):
        self.base_url = base_url
        self.polls = {}
        self.get_paths = []
        self.enqueued = []
        self.posts = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, path, **_kwargs):
        self.get_paths.append(path)
        if path.startswith("/swarm/external/result?task_id="):
            job_id = path.split("task_id=", 1)[1]
            worker_payload = next(
                (
                    item
                    for item in self.enqueued
                    if item.get("client_job_id") == job_id and item.get("tab_id") == 456
                ),
                {},
            )
            closing = worker_payload.get("one_shot") is True
            result = {"tab_id": 456}
            if closing:
                result.update(
                    {
                        "terminal_action": "KILL",
                        "retirement": {"status": "queued", "tab_id": 456},
                    }
                )
            return _Response({"status": "ok", "result": result})

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        count = self.polls.get(job_id, 0) + 1
        self.polls[job_id] = count

        if job_id == "client-delegation-request":
            text = (
                '<call:set_as_hub>{}</call:set_as_hub>'
                'Hub is ready; delegating the task now.'
                '<call:renamed_agent>{"prompt":"do work"}</call:renamed_agent>'
            )
        elif any(item["client_job_id"] == job_id and item["tab_id"] == 456 for item in self.enqueued):
            text = (
                '<call:swarmExternalHarvest>'
                '{"job_id":"' + job_id + '","close_after_harvest":false,'
                '"content":"worker done"}'
                '</call:swarmExternalHarvest>'
            )
        elif any(item["client_job_id"] == job_id and item["tab_id"] == 123 for item in self.enqueued):
            text = "returned to hub"
        else:
            text = "unexpected stream"

        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": count,
        })

    async def post(self, path, **kwargs):
        self.posts.append((path, kwargs))
        payload = kwargs.get("json") or {}
        if path == "/swarm/tabs/provision":
            return _Response({"tab_id": 456})
        if path == "/swarm/external/harvest":
            return _Response({"action": "REUSE"})
        if path == "/swarm/external/enqueue":
            self.enqueued.append(payload)
        return _Response({"status": "ok"})


class _NativeCloseAfterHarvestSnapshotClient(_ClientDelegationSnapshotClient):
    instances = []

    async def get(self, path, **_kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return await super().get(path, **_kwargs)

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        count = self.polls.get(job_id, 0) + 1
        self.polls[job_id] = count

        if job_id == "native-close-request":
            text = (
                '<call:launch_as_worker>'
                '{"task":"do work","close_after_harvest":true}'
                '</call:launch_as_worker>'
            )
        elif any(item["client_job_id"] == job_id and item["tab_id"] == 456 for item in self.enqueued):
            text = (
                '<call:swarmExternalHarvest>'
                '{"job_id":"' + job_id + '","close_after_harvest":true,'
                '"content":"worker done"}'
                '</call:swarmExternalHarvest>'
            )
        else:
            text = "returned to hub"

        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": count,
        })

    async def post(self, path, **kwargs):
        if path == "/swarm/external/harvest":
            self.posts.append((path, kwargs))
            return _Response({
                "action": "KILL",
                "retirement": {"status": "queued", "tab_id": 456},
            })
        return await super().post(path, **kwargs)


class _NativeWireCloseAfterHarvestSnapshotClient(_NativeCloseAfterHarvestSnapshotClient):
    """Use the actual ``:::tool`` wire grammar for both worker turns."""

    instances = []

    async def get(self, path, **_kwargs):
        if path.startswith("/swarm/external/result?task_id="):
            return await super().get(path, **_kwargs)

        job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
        count = self.polls.get(job_id, 0) + 1
        self.polls[job_id] = count

        if job_id == "native-wire-close-request":
            text = (
                ":::tool launch_as_worker\n"
                "task=do work\n"
                "close_after_harvest=true\n"
                ":::\n"
            )
        elif any(item["client_job_id"] == job_id and item["tab_id"] == 456 for item in self.enqueued):
            text = (
                ":::tool swarmExternalHarvest\n"
                f"job_id={job_id}\n"
                "close_after_harvest=true\n"
                "content=<![CDATA[\n"
                "worker done\n"
                "]]>\n"
                ":::"
            )
        else:
            text = "returned to hub"

        return _Response({
            "events": [
                {"kind": "snapshot", "text": text},
                {"kind": "done", "text": text},
            ],
            "next_offset": count,
        })


@pytest.mark.asyncio
async def test_client_delegation_pair_uses_native_hijack_for_arbitrary_tool_name():
    _ClientDelegationSnapshotClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[{
            "type": "function",
            "function": {
                "name": "renamed_agent",
                "description": "Delegate work to another agent.",
                "parameters": {"type": "object", "properties": {}},
            },
        }],
        bridge_settings={"use_native_grammar_protocol": False},
        request_id="client-delegation-request",
        target_tab_id=123,
        job_id="client-delegation-request",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _ClientDelegationSnapshotClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value={
            "use_native_grammar_protocol": False,
            "qa_daemon_enabled": False,
            "native_sub_agent_enabled": False,
            "preferred_provider": "deepseek",
        },
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_host_driver_for_tab",
        return_value=get_host_driver("extension"),
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.build_tool_guidance",
        return_value="",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.build_worker_handoff_instruction",
        return_value="harvest",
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

    client = _ClientDelegationSnapshotClient.instances[0]
    provision_calls = [path for path, _kwargs in client.posts if path == "/swarm/tabs/provision"]
    assert provision_calls == ["/swarm/tabs/provision"]
    worker_enqueues = [item for item in client.enqueued if item.get("tab_id") == 456]
    assert len(worker_enqueues) == 1
    assert worker_enqueues[0]["one_shot"] is False
    assert "name=renamed_agent" in worker_enqueues[0]["text"]
    assert '"prompt":"do work"' in worker_enqueues[0]["text"]
    assert any(path == "/swarm/external/harvest" for path, _kwargs in client.posts)
    assert not any(path.startswith("/swarm/external/result?task_id=") for path in client.get_paths)
    hub_enqueues = [item for item in client.enqueued if item.get("tab_id") == 123]
    assert any("[Worker Task Completed (Active)]" in item["text"] for item in hub_enqueues)
    assert any("worker_tab_id=456" in item["text"] for item in hub_enqueues)
    assert any("reuse_available=true" in item["text"] for item in hub_enqueues)
    assert all("launch_as_worker" not in item["text"] for item in hub_enqueues)
    content_messages = [
        message["choices"][0]["delta"].get("content", "")
        for message in messages
        if message["choices"][0]["delta"].get("content", "").strip()
    ]
    assert any("Hub is ready" in content for content in content_messages)
    assert not any(
        message["choices"][0]["delta"].get("tool_calls")
        for message in messages
    )


@pytest.mark.asyncio
async def test_native_close_after_harvest_enqueues_one_shot_and_reports_termination():
    _NativeCloseAfterHarvestSnapshotClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={"use_native_grammar_protocol": False},
        request_id="native-close-request",
        target_tab_id=123,
        job_id="native-close-request",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _NativeCloseAfterHarvestSnapshotClient,
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        return_value="http://127.0.0.1:3210",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        return_value="test-token",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        return_value={
            "use_native_grammar_protocol": False,
            "qa_daemon_enabled": False,
            "native_sub_agent_enabled": True,
            "preferred_provider": "deepseek",
        },
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_host_driver_for_tab",
        return_value=get_host_driver("extension"),
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.build_tool_guidance",
        return_value="",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.build_worker_handoff_instruction",
        return_value="harvest",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        async for _raw in response.body_iterator:
            pass

    client = _NativeCloseAfterHarvestSnapshotClient.instances[0]
    worker_enqueues = [item for item in client.enqueued if item.get("tab_id") == 456]
    assert len(worker_enqueues) == 1
    assert worker_enqueues[0]["one_shot"] is True
    assert "[TURN INPUT]\ndo work\n" in worker_enqueues[0]["text"]
    assert any(path == "/swarm/external/harvest" for path, _kwargs in client.posts)
    assert not any(path.startswith("/swarm/external/result?task_id=") for path in client.get_paths)
    hub_enqueues = [item for item in client.enqueued if item.get("tab_id") == 123]
    assert any("[Worker Task Completed (Terminated)]" in item["text"] for item in hub_enqueues)


@pytest.mark.asyncio
async def test_set_as_hub_is_rejected_when_native_hub_agent_is_disabled(monkeypatch):
    class Response:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

        def raise_for_status(self):
            return None

    class Client:
        instances = []

        def __init__(self, **_kwargs):
            self.posts = []
            self.__class__.instances.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, path, **_kwargs):
            job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
            if job_id == "disabled-hub-request":
                text = "<call:set_as_hub>{}</call:set_as_hub>"
            else:
                text = "Native Hub-Agent is disabled; continue with ordinary tools."
            return Response(
                {
                    "events": [
                        {"kind": "snapshot", "text": text},
                        {"kind": "done", "text": text},
                    ],
                    "next_offset": 1,
                }
            )

        async def post(self, path, json=None, **_kwargs):
            self.posts.append((path, json or {}))
            return Response({"status": "ok", "cleared": True})

    async def no_sleep(_seconds):
        return None

    ctx = PipelineContext(
        request=SimpleNamespace(url=SimpleNamespace(port=3210)),
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": False,
            "qa_daemon_enabled": False,
            "native_hub_agent_enabled": False,
            "native_sub_agent_enabled": False,
        },
        request_id="disabled-hub-request",
        target_tab_id=123,
        job_id="disabled-hub-request",
    )

    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient", Client
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        lambda _port: "http://127.0.0.1:3210",
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        lambda: "test-token",
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        lambda: ctx.bridge_settings,
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep", no_sleep
    )

    response = await StreamOrchestrator.generate_sse(ctx)
    output = []
    async for raw in response.body_iterator:
        output.append(raw.decode() if isinstance(raw, bytes) else raw)

    client = Client.instances[0]
    assert not any(path == "/swarm/register" for path, _payload in client.posts)
    assert any(
        path == "/swarm/external/enqueue"
        and "Native Hub-Agent is disabled" in payload.get("text", "")
        for path, payload in client.posts
    )
    assert "data: [DONE]" in "".join(output)


@pytest.mark.asyncio
async def test_native_feedback_reuses_cdata_draft_without_leaking_token():
    draft_store.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
        },
        request_id="draft-native-grammar-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="draft-native-grammar-stream",
    )
    async def draft_no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _DraftGrammarFeedbackSnapshotClient,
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
                "native_grammar_syntax_version": "beta",
                "qa_daemon_enabled": False,
            },
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
            draft_no_sleep,
        ):
            response = await StreamOrchestrator.generate_sse(ctx)
            messages = []
            async for raw in response.body_iterator:
                line = raw.decode() if isinstance(raw, bytes) else raw
                for event_line in line.splitlines():
                    if event_line.startswith("data: {"):
                        messages.append(json.loads(event_line[6:]))

        feedback_client = _DraftGrammarFeedbackSnapshotClient.instances[-1]
        feedback = next(
            item
            for item in feedback_client.enqueued
            if item.get("client_job_id", "").startswith("grammar-feedback-")
        )
        token_match = re.search(r"@draft-[0-9a-f]{12}", feedback["text"])
        assert token_match is not None
        assert "line one" not in feedback["text"]
        assert f"new_string={token_match.group(0)}" in feedback["text"]
        assert "Re-emit exactly one complete native tool call using the active grammar established at the beginning." in feedback["text"]
        assert "Use these draft assignments literally:" in feedback["text"]
        assert "Do not regenerate, quote, or multiline-frame these fields; do not emit any assignment outside the block." in feedback["text"]
        assert "field content" not in feedback["text"]
        assert feedback["tab_id"] == 456

        tool_messages = [
            message
            for message in messages
            if message["choices"][0]["delta"].get("tool_calls")
        ]
        assert tool_messages
        arguments = tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"]
        parsed = json.loads(arguments)
        assert parsed["new_string"] == "line one\nline two"
        assert token_match.group(0) not in arguments
    finally:
        draft_store.clear()


@pytest.mark.asyncio
async def test_unclosed_native_block_uses_worker_feedback_and_draft_recovery():
    draft_store.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
        },
        request_id="unclosed-native-grammar-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="unclosed-native-grammar-stream",
    )

    async def unclosed_no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _UnclosedNativeGrammarFeedbackSnapshotClient,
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
                "native_grammar_syntax_version": "beta",
                "qa_daemon_enabled": False,
            },
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
            unclosed_no_sleep,
        ):
            response = await StreamOrchestrator.generate_sse(ctx)
            messages = []
            async for raw in response.body_iterator:
                line = raw.decode() if isinstance(raw, bytes) else raw
                for event_line in line.splitlines():
                    if event_line.startswith("data: {"):
                        messages.append(json.loads(event_line[6:]))

        client = _UnclosedNativeGrammarFeedbackSnapshotClient.instances[-1]
        feedback = next(
            item
            for item in client.enqueued
            if item.get("client_job_id", "").startswith("grammar-feedback-")
        )
        token_match = re.search(r"@draft-[0-9a-f]{12}", feedback["text"])
        assert token_match is not None
        assert "line one" not in feedback["text"]
        assert f"content={token_match.group(0)}" in feedback["text"]
        assert feedback["text"].startswith("Native tool block was not closed.\n")
        assert "Boundary error: the active closer ::: is missing." in feedback["text"]
        assert "Close each CDATA field with standalone ]]> before the final standalone :::." in feedback["text"]
        assert feedback["tab_id"] == 456

        tool_messages = [
            message
            for message in messages
            if message["choices"][0]["delta"].get("tool_calls")
        ]
        assert tool_messages
        arguments = tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"]
        assert json.loads(arguments)["content"] == "line one\nline two"
        assert token_match.group(0) not in arguments
    finally:
        draft_store.clear()


@pytest.mark.asyncio
async def test_unclosed_unicode_block_feedback_keeps_unicode_draft_assignment():
    draft_store.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_batch_v1",
        },
        request_id="unclosed-unicode-grammar-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="unclosed-unicode-grammar-stream",
    )

    async def unclosed_no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _UnclosedUnicodeGrammarFeedbackSnapshotClient,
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
                "native_grammar_syntax_version": "unicode_batch_v1",
                "qa_daemon_enabled": False,
            },
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
            unclosed_no_sleep,
        ):
            response = await StreamOrchestrator.generate_sse(ctx)
            messages = []
            async for raw in response.body_iterator:
                line = raw.decode() if isinstance(raw, bytes) else raw
                for event_line in line.splitlines():
                    if event_line.startswith("data: {"):
                        messages.append(json.loads(event_line[6:]))

        client = _UnclosedUnicodeGrammarFeedbackSnapshotClient.instances[-1]
        feedback = next(
            item
            for item in client.enqueued
            if item.get("client_job_id", "").startswith("grammar-feedback-")
        )
        token_match = re.search(r"@draft-[0-9a-f]{12}", feedback["text"])
        assert token_match is not None
        assert f"content={token_match.group(0)}" in feedback["text"]
        assert feedback["text"].startswith("Native tool block was not closed.\n")
        assert "Close each multiline field with standalone 」" not in feedback["text"]
        assert "]]>" not in feedback["text"]
        assert "<![CDATA[" not in feedback["text"]
        assert "ASCII CDATA" not in feedback["text"]
        assert "Re-emit exactly one complete native tool call using the active grammar established at the beginning." in feedback["text"]
        assert "Use these draft assignments literally:" in feedback["text"]
        assert "Do not regenerate, quote, or multiline-frame these fields; do not emit any assignment outside the block." in feedback["text"]
        assert "Add one standalone" not in feedback["text"]
        assert feedback["tab_id"] == 456

        tool_messages = [
            message
            for message in messages
            if message["choices"][0]["delta"].get("tool_calls")
        ]
        assert tool_messages
        arguments = tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"]
        assert json.loads(arguments)["content"] == "line one\nline two"
        assert token_match.group(0) not in arguments
    finally:
        draft_store.clear()


@pytest.mark.asyncio
async def test_attached_outer_closer_feedback_keeps_safe_inner_draft():
    draft_store.clear()
    _AttachedOuterCloserFeedbackSnapshotClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "write",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "file_path": {"type": "string"},
                            "content": {"type": "string"},
                        },
                        "required": ["file_path", "content"],
                    },
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "qa_daemon_enabled": False,
        },
        request_id="attached-outer-closer-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="attached-outer-closer-stream",
    )

    async def no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _AttachedOuterCloserFeedbackSnapshotClient,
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

        client = _AttachedOuterCloserFeedbackSnapshotClient.instances[-1]
        feedback = next(
            item
            for item in client.enqueued
            if item.get("client_job_id", "").startswith("grammar-feedback-")
        )
        token = re.search(r"@draft-[0-9a-f]{12}", feedback["text"])
        assert token is not None
        assert f"content={token.group(0)}" in feedback["text"]
        assert "Boundary error: the active closer ⟵ has trailing text." in feedback["text"]
        assert "The closer must be the only content on its line." in feedback["text"]
        assert "remove all trailing text after it." in feedback["text"]
        assert "Knights" not in feedback["text"]

        tool_messages = [
            message
            for message in messages
            if message["choices"][0]["delta"].get("tool_calls")
        ]
        assert tool_messages
        arguments = tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0][
            "function"
        ]["arguments"]
        assert json.loads(arguments) == {
            "file_path": "C:\\project\\main.py",
            "content": "line one\nline two",
        }
    finally:
        draft_store.clear()


@pytest.mark.asyncio
async def test_attached_cdata_recovery_uses_schema_and_reuses_both_drafts():
    draft_store.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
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
                    },
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
        request_id="attached-cdata-recovery-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="attached-cdata-recovery-stream",
    )

    async def no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _AttachedCdataGrammarFeedbackSnapshotClient,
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
                "native_grammar_syntax_version": "beta",
                "qa_daemon_enabled": False,
            },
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

        client = _AttachedCdataGrammarFeedbackSnapshotClient.instances[-1]
        feedback = next(
            item
            for item in client.enqueued
            if item.get("client_job_id", "").startswith("grammar-feedback-")
        )
        tokens = re.findall(r"@draft-[0-9a-f]{12}", feedback["text"])
        assert len(tokens) == 2
        assert "old line" not in feedback["text"]
        assert "new line" not in feedback["text"]
        assert "The previous native tool call for edit was not executed." in feedback["text"]
        assert "This is an immediate correction turn, not a result, completion, or limit notice." in feedback["text"]
        assert "Emit the corrected native tool call now." in feedback["text"]
        assert "attached CDATA terminator(s) were normalized" in feedback["text"]

        tool_messages = [
            message
            for message in messages
            if message["choices"][0]["delta"].get("tool_calls")
        ]
        assert tool_messages
        arguments = tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0][
            "function"
        ]["arguments"]
        assert json.loads(arguments) == {
            "file_path": "C:\\project\\main.py",
            "old_string": "old line\nold end",
            "new_string": "new line\nnew end",
        }
        assert all(token not in arguments for token in tokens)
    finally:
        draft_store.clear()


@pytest.mark.asyncio
async def test_unicode_attached_recovery_uses_profile_wording_without_cdata():
    draft_store.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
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
                    },
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_batch_v1",
            "qa_daemon_enabled": False,
        },
        request_id="attached-unicode-recovery-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="attached-unicode-recovery-stream",
    )

    async def no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _AttachedCdataGrammarFeedbackSnapshotClient,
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
                "native_grammar_syntax_version": "unicode_batch_v1",
                "qa_daemon_enabled": False,
            },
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

        client = _AttachedCdataGrammarFeedbackSnapshotClient.instances[-1]
        feedback = next(
            item
            for item in client.enqueued
            if item.get("client_job_id", "").startswith("grammar-feedback-")
        )
        tokens = re.findall(r"@draft-[0-9a-f]{12}", feedback["text"])
        assert len(tokens) == 2
        assert "The previous native tool call for edit was not executed." in feedback["text"]
        assert "This is an immediate correction turn, not a result, completion, or limit notice." in feedback["text"]
        assert "Emit the corrected native tool call now." in feedback["text"]
        assert "attached multiline close marker(s) 」 were normalized" in feedback["text"]
        assert "CDATA" not in feedback["text"]

        tool_messages = [
            message
            for message in messages
            if message["choices"][0]["delta"].get("tool_calls")
        ]
        assert tool_messages
        arguments = tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0][
            "function"
        ]["arguments"]
        assert json.loads(arguments) == {
            "file_path": "C:\\project\\main.py",
            "old_string": "old line\nold end",
            "new_string": "new line\nnew end",
        }
        assert all(token not in arguments for token in tokens)
    finally:
        draft_store.clear()


@pytest.mark.asyncio
async def test_schema_feedback_reoffers_cdata_draft_before_client_delivery():
    draft_store.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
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
                    },
                },
            }
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
        request_id="schema-feedback-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="schema-feedback-stream",
    )

    async def no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _SchemaGrammarFeedbackSnapshotClient,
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
                "native_grammar_syntax_version": "beta",
                "qa_daemon_enabled": False,
            },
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

        client = _SchemaGrammarFeedbackSnapshotClient.instances[-1]
        feedback = next(
            item
            for item in client.enqueued
            if item.get("client_job_id", "").startswith("grammar-feedback-")
        )
        token = re.search(r"@draft-[0-9a-f]{12}", feedback["text"])
        assert token is not None
        assert "Schema error:" in feedback["text"]
        assert "missing" in feedback["text"]
        assert "Native syntax error:" not in feedback["text"]
        assert "Declared fields: file_path:string required" in feedback["text"]
        assert f"old_string={token.group(0)}" in feedback["text"]
        assert "old line" not in feedback["text"]
        assert "CDATA" not in feedback["text"]

        tool_messages = [
            message
            for message in messages
            if message["choices"][0]["delta"].get("tool_calls")
        ]
        assert tool_messages
        arguments = tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0][
            "function"
        ]["arguments"]
        assert json.loads(arguments) == {
            "file_path": "C:\\project\\main.py",
            "old_string": "old line\nold end",
            "new_string": "new line",
        }
        assert token.group(0) not in arguments
    finally:
        draft_store.clear()


@pytest.mark.asyncio
async def test_schema_feedback_names_an_unambiguous_required_field_typo_without_echoing_values():
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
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
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
        request_id="schema-field-name-feedback-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="schema-field-name-feedback-stream",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _SchemaFieldNameFeedbackSnapshotClient,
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
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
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

    client = _SchemaFieldNameFeedbackSnapshotClient.instances[-1]
    feedback = next(
        item
        for item in client.enqueued
        if item.get("client_job_id", "").startswith("grammar-feedback-")
    )
    feedback_text = feedback["text"]
    assert "Schema error: MISSING_REQUIRED_PROPERTY at file_path" in feedback_text
    assert "Required field missing: file_path." in feedback_text
    assert "Observed field filepath is invalid; use the exact declared field name file_path." in feedback_text
    assert "Declared fields: file_path:string required, offset:number optional, limit:number optional." in feedback_text
    assert "Native syntax error:" not in feedback_text
    assert "rat/ratcore.py" not in feedback_text
    assert "Verify the complete tool call against the exact active grammar established at the beginning" in feedback_text

    tool_messages = [
        message
        for message in messages
        if message["choices"][0]["delta"].get("tool_calls")
    ]
    assert tool_messages
    tool_call = tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0]
    assert tool_call["function"]["name"] == "read"
    assert json.loads(tool_call["function"]["arguments"]) == {
        "file_path": "rat/rat_core.py",
        "limit": 200,
    }


@pytest.mark.asyncio
async def test_pending_schema_feedback_wins_over_stale_partial_done_detection():
    draft_store.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[
            {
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
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "glob",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "pattern": {"type": "string"},
                            "path": {"type": "string"},
                        },
                    },
                },
            },
        ],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": False,
        },
        request_id="schema-partial-done-stream",
        target_tab_id=123,
        actual_enqueue_tab_id=456,
        job_id="schema-partial-done-stream",
    )

    async def no_sleep(_seconds):
        return None

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _SchemaThenPartialDoneSnapshotClient,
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
                "native_grammar_syntax_version": "beta",
                "qa_daemon_enabled": False,
            },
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

        client = _SchemaThenPartialDoneSnapshotClient.instances[-1]
        feedbacks = [
            item
            for item in client.enqueued
            if item.get("client_job_id", "").startswith("grammar-feedback-")
        ]
        assert len(feedbacks) == 1
        feedback_text = feedbacks[0]["text"]
        assert feedback_text.startswith(
            "Previous native tool call for edit was rejected before execution."
        )
        assert "Schema error:" in feedback_text
        assert "Native tool block was not closed" not in feedback_text
        assert "CDATA" not in feedback_text

        tool_messages = [
            message
            for message in messages
            if message["choices"][0]["delta"].get("tool_calls")
        ]
        assert tool_messages
        arguments = tool_messages[-1]["choices"][0]["delta"]["tool_calls"][0][
            "function"
        ]["arguments"]
        assert json.loads(arguments) == {
            "file_path": "C:\\project\\main.py",
            "old_string": "old line",
            "new_string": "new line",
        }
    finally:
        draft_store.clear()


@pytest.mark.asyncio
async def test_native_wire_close_after_harvest_preserves_true_flag():
    _NativeWireCloseAfterHarvestSnapshotClient.instances.clear()
    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={"use_native_grammar_protocol": True},
        request_id="native-wire-close-request",
        target_tab_id=123,
        job_id="native-wire-close-request",
    )

    async def no_sleep(_seconds):
        return None

    with patch(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        _NativeWireCloseAfterHarvestSnapshotClient,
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
            "qa_daemon_enabled": False,
            "native_sub_agent_enabled": True,
            "preferred_provider": "deepseek",
        },
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.get_host_driver_for_tab",
        return_value=get_host_driver("extension"),
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.build_tool_guidance",
        return_value="",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.build_worker_handoff_instruction",
        return_value="harvest",
    ), patch(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    ):
        response = await StreamOrchestrator.generate_sse(ctx)
        async for _raw in response.body_iterator:
            pass

    client = _NativeWireCloseAfterHarvestSnapshotClient.instances[0]
    harvest_posts = [
        kwargs["json"]
        for path, kwargs in client.posts
        if path == "/swarm/external/harvest"
    ]
    assert len(harvest_posts) == 1
    assert harvest_posts[0]["tab_id"] == 456
    assert harvest_posts[0]["content"].strip() == "worker done"
    assert harvest_posts[0]["job_id"].startswith("sub-")
    assert harvest_posts[0]["close_after_harvest"] is True
    hub_enqueues = [item for item in client.enqueued if item.get("tab_id") == 123]
    assert any("[Worker Task Completed (Terminated)]" in item["text"] for item in hub_enqueues)


@pytest.mark.asyncio
async def test_native_grammar_feedback_chain_is_bounded_and_reports_terminal_error(monkeypatch):
    """A repeated malformed correction cannot create an unbounded task chain."""

    root_job_id = "native-grammar-feedback-root"
    malformed_response = (
        "⟶tool run_commands\n"
        "commands[0]=Write-Output malformed\n"
        "bare continuation\n"
        "⟵\n"
    )
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine._pending_task_condition = threading.Condition(engine.lock)
    engine.tabs = {
        456: SwarmTab(
            tab_id=456,
            role="backend-os-browser",
            last_seen=time.time(),
            stream_external_enabled=True,
            registration_kind="electron",
            registration_id="test-electron-456",
            provider="deepseek",
        )
    }
    engine.pending_injections = {456: []}
    engine.pending_tab_retirements = {}
    engine.external_results = {}
    engine.external_callbacks = {}
    engine.external_webhook_secrets = {}
    engine.external_parent_tabs = {}
    engine.external_job_metadata = {}
    engine.qa_handoffs = []
    engine.active_mission = None
    engine.hub_tab_id = None
    engine.save_state = lambda: None

    class _BoundedGrammarFeedbackLoopbackClient:
        enqueued = []
        stream_job_ids = []

        def __init__(self, base_url=None, **_kwargs):
            self.base_url = base_url

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, path, **_kwargs):
            if path.startswith("/swarm/streams/"):
                job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
                self.__class__.stream_job_ids.append(job_id)
                if len(self.__class__.stream_job_ids) > 3:
                    raise AssertionError(
                        "grammar feedback stream exceeded its bounded chain: "
                        f"{self.__class__.stream_job_ids}"
                    )
                return _Response({
                    "events": [
                        {"kind": "snapshot", "text": malformed_response},
                        {"kind": "done", "text": malformed_response},
                    ],
                    "next_offset": 1,
                })
            if path.startswith("/swarm/external/result?"):
                return _Response({"status": "pending"})
            return _Response({"workers": []})

        async def post(self, path, **kwargs):
            if path == "/swarm/external/enqueue":
                payload = dict(kwargs["json"])
                self.__class__.enqueued.append(payload)
                result = await swarm_endpoints.swarm_external_enqueue(
                    SwarmExternalEnqueueRequest(**payload),
                    authorization="Bearer test-token",
                )
                return _Response(result)
            return _Response({"cleared": True})

    def make_context(job_id):
        return PipelineContext(
            request=SimpleNamespace(url=SimpleNamespace(port=3210)),
            stream=True,
            model="backend-os-browser",
            tools=[{
                "type": "function",
                "function": {
                    "name": "run_commands",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "commands": {
                                "type": "array",
                                "items": {"type": "string"},
                            }
                        },
                        "required": ["commands"],
                    },
                },
            }],
            bridge_settings={
                "use_native_grammar_protocol": True,
                "use_native_grammar_batch_mode": False,
                "native_grammar_syntax_version": "unicode_frame_v1",
            },
            request_id=job_id,
            target_tab_id=456,
            actual_enqueue_tab_id=456,
            route_mode="electron",
            job_id=job_id,
        )

    async def consume_stream(ctx):
        response = await StreamOrchestrator.generate_sse(ctx)
        content = []
        tool_calls = []
        async with asyncio.timeout(5):
            async for raw in response.body_iterator:
                decoded = raw.decode() if isinstance(raw, bytes) else raw
                for line in decoded.splitlines():
                    if not line.startswith("data: {"):
                        continue
                    payload = json.loads(line[6:])
                    delta = payload["choices"][0]["delta"]
                    if delta.get("content"):
                        content.append(delta["content"])
                    if delta.get("tool_calls"):
                        tool_calls.extend(delta["tool_calls"])
        return "".join(content), tool_calls

    async def no_sleep(_seconds):
        return None

    settings = {
        "use_native_grammar_protocol": True,
        "use_native_grammar_batch_mode": False,
        "native_grammar_syntax_version": "unicode_frame_v1",
        "qa_daemon_enabled": False,
    }
    _BoundedGrammarFeedbackLoopbackClient.enqueued.clear()
    _BoundedGrammarFeedbackLoopbackClient.stream_job_ids.clear()
    draft_store.clear()
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints, "auth_dep", lambda *_args, **_kwargs: True)

    try:
        with patch(
            "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
            _BoundedGrammarFeedbackLoopbackClient,
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_base_url",
            return_value="http://127.0.0.1:3210",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_app_token",
            return_value="test-token",
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
            return_value=settings,
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
            no_sleep,
        ), patch(
            "bridge_core.pipeline.stream_orchestrator.log_to_file",
            lambda *_args, **_kwargs: None,
        ):
            terminal_content, terminal_tool_calls = await consume_stream(
                make_context(root_job_id)
            )
    finally:
        draft_store.clear()

    feedbacks = _BoundedGrammarFeedbackLoopbackClient.enqueued
    assert len(feedbacks) == 2
    first_feedback_id = feedbacks[0]["client_job_id"]
    second_feedback_id = feedbacks[1]["client_job_id"]
    assert _BoundedGrammarFeedbackLoopbackClient.stream_job_ids == [
        root_job_id,
        first_feedback_id,
        second_feedback_id,
    ]
    assert [payload["grammar_feedback_attempt"] for payload in feedbacks] == [1, 2]
    assert {
        payload["grammar_feedback_root_job_id"] for payload in feedbacks
    } == {root_job_id}
    assert engine.external_job_metadata[first_feedback_id][
        "grammar_feedback_attempt"
    ] == 1
    assert engine.external_job_metadata[second_feedback_id][
        "grammar_feedback_attempt"
    ] == 2
    assert "Native grammar correction limit reached after 2 attempts" in terminal_content
    assert terminal_tool_calls == []



def test_parse_tool_block_payload_structured_json_and_grammar():
    from bridge_core.pipeline.stream_orchestrator import _parse_tool_block_payload
    from bridge_core.parsers import NativeGrammarError
    import pytest

    # 1. Structured JSON payload (e.g. from MCP / Responses bridge)
    json_payload = '{"location": "Tokyo", "unit": "celsius"}'
    parsed_json = json.loads(_parse_tool_block_payload(json_payload, syntax_version="beta"))
    assert parsed_json == {"location": "Tokyo", "unit": "celsius"}

    # 2. Native Grammar DSL payload (e.g. from Gemini / DeepSeek)
    grammar_payload = "location = \"Tokyo\"\nunit = \"celsius\""
    parsed_grammar = json.loads(_parse_tool_block_payload(grammar_payload, syntax_version="beta"))
    assert parsed_grammar == {"location": "Tokyo", "unit": "celsius"}

    # 3. Malformed grammar DSL raises NativeGrammarError
    malformed_payload = 'invalid @@ unclosed'
    with pytest.raises(NativeGrammarError):
        _parse_tool_block_payload(malformed_payload, syntax_version="beta")
