# BackendOS Codebase Clean Audit — 2026-10-13

Status: `NOT CLEAN — SCOPED PUSH AUTHORIZED BY USER; NOT RELEASE-CLEAN`

## Scope

Scoped changes reviewed:

- `launcher.py`
- `start_backend.bat`
- `bridge_core/settings_manager.py`
- `bridge_core/pipeline/stream_orchestrator.py`
- `tests/test_launcher_runtime_guard.py`
- `tests/test_nonstream_tool_call_fallback.py`
- `NONSTREAM_HARVEST_JOB_NOT_FOUND_AUDIT_2026-10-13.md`

Pre-existing files excluded from staging/commit:

```text
agents.md
bridge_settings.json
client_config.json
JOB_CONTEXT.md
backend-os-codex-audit-33cf275.md
qa_orch.diff
qa_sao.diff
qa_so.diff
```

The root `.env` has a local `HOST=0.0.0.0` runtime change and is ignored by Git. The clean Hermes repository was not modified or included in this BackendOS scope.

## Verified gates

```text
python -m compileall -q launcher.py app.py openai_bridge.py swarm_engine.py bridge_core api core swarm jobs utils tests
PASS

py_compile scoped source/tests
PASS

git diff --check
PASS

tests/test_launcher_runtime_guard.py
3 passed

tests/test_nonstream_tool_call_fallback.py
4 passed

test_non_stream_native_grammar_feedback_is_not_returned_as_assistant_text
PASS

test_native_stream_retries_invalid_grammar_as_internal_feedback
PASS

tests/test_aecon_matrix.py
31 passed

Combined focused run
33 passed

Hermes npm test
16 passed, 0 failed
```

The launcher port guard was also tested against an occupied `3210`:

```text
PORT_GUARD_EXIT=1
PORT_GUARD_BLOCKED=TRUE
```

## Full-suite results

The repository is not clean at the full-suite level:

```text
pytest --collect-only -q
105 tests collected, 3 errors
```

The collection blocker is the script-style `tests/test_conversation.py`, which exits during import because it expects:

```text
tests/dist_armored/client_config.json
```

The broader contract/integration/regression/unit run produced:

```text
148 passed, 5 skipped, 4 failed
```

The four failures are baseline/missing-sibling-boundary failures for the absent:

```text
device_plane/connector_runtime/executor.py
```

The separate `tests/test_engine_generality.py` collection fails because the optional sibling package does not expose `ui_computer_use.engine`. These failures were not weakened or hidden.

## Non-stream/parser status

Verified:

- native `:::tool` output becomes `message.tool_calls`;
- legacy `<call:...>` output is supported when native grammar is disabled;
- malformed native grammar queues feedback;
- the opt-in OpenAI-shaped JSON `tool_calls` fallback exists and is disabled by default;
- undeclared tool names are rejected;
- the `JOB_NOT_FOUND` lifecycle mismatch is separate from parser fallback.

Not verified:

- exact raw payload behind historical `Extracted 0 tools` logs, because logs preserve length/count but not raw result content;
- a fresh real Zalo inbound turn after the fallback patch;
- clean non-stream production E2E after a fresh Backend restart;
- clean-machine EXE rebuild/install/rollback and WSL firewall reachability.

The fallback setting is currently normalized to:

```text
nonstream_tool_call_fallback_enabled=False
```

The fallback does not repair `JOB_NOT_FOUND`; that remains an open lifecycle issue.

## Push decision

The full repository is not clean: collection and sibling-boundary gates remain
open. The user explicitly authorized a scoped push despite those blockers.

Only the scoped source, tests, and audit Markdown files listed above may be
committed. The unrelated user changes remain unstaged. This push must not be
interpreted as a clean full-repository release or production-readiness claim.
