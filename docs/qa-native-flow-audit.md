# BackendOS ↔ Chrome Extension Flow Audit

Date: 2026-10-12

Repositories audited:

- BackendOS: `backend-os-kernel-integrated`, branch `main`
- Extension: `BackendOS_Contract_Parts/Chrome_Extension`, branch `feature-native-grammar-toggle`

## Executive result

The scoped QA/native/physical-tab changes are internally consistent and the
focused regression matrix passes. The working trees are not globally clean:
both contain pre-existing local configuration, handover, artifact, or
untracked files that are intentionally excluded from the scoped commits.

The comprehensive BackendOS pytest command is currently blocked by an
artifact test under `tests/test_conversation.py` that resolves a missing
`tests/dist_armored/client_config.json`. The comprehensive Extension harness
also does not provide a clean gate: it hangs in this environment without
output, while the focused Extension simulations and provider contracts pass.

Therefore, this document records a scoped verification result, not a claim of
full-repository release readiness.

## End-to-end flow

```text
Chrome provider page
  │
  ├─ background.js registers tab + role + optional stream capability
  │    └─ registration_id identifies this tab incarnation
  │
  ├─ provider monitor sends STREAM_SYNC snapshots/done events
  │    └─ POST /v1/swarm/streams/append
  │
  └─ provider monitor sends HARVEST / external HARVEST
       └─ BackendOS validates task/job/tab ownership

OpenAI-compatible client
  │
  └─ POST /v1/chat/completions
       ├─ Gateway parses body
       ├─ PromptBuilder selects exact tab/conversation QA gate
       ├─ KernelDispatcher enqueues the current turn
       └─ StreamOrchestrator polls the side-car stream
            ├─ canonical :::tool name blocks
            ├─ bounded direct :::name compatibility fallback
            ├─ grammar parser + schema validation
            └─ OpenAI SSE tool_calls/content response

Main LLM :::checkpoint
  │
  ├─ StreamOrchestrator registers an exact parent/conversation QA gate
  ├─ Watchdog provisions/reuses QA worker and runs internal QA tools
  ├─ QA report is stored as READY on the gate
  └─ next matching main turn claims the report
       ├─ QA handoff directive
       ├─ [AVAILABLE TOOLS] grammar contract re-injected
       └─ current task resumes through normal native parser flow

Tab close/retire
  │
  ├─ chrome.tabs.onRemoved sends exact unregister immediately
  ├─ pending unregister survives token/network/service-worker failure
  ├─ registration_id rejects stale unregister after tab-id reuse
  └─ stream no-progress cleanup is the backend fallback
```

## Contracts reviewed

### QA gate

- Checkpoint registration is keyed by parent stream job, parent tab, and
  conversation key.
- A report is claimable only after the QA worker reaches READY.
- A claim is acknowledged only after `/external/enqueue` succeeds.
- Enqueue failure releases the claim for retry.
- A report is quoted review context; it is not itself a tool call.
- The QA handoff turn re-injects the current tool schema and native grammar.
- Tool-result continuations refer to the original checkpoint intent already in
  the tab instead of repeating a hard-coded QA-review scope. The suffix after
  tool results is intentionally one handoff sentence; the actual root job id
  remains in the tab's handoff/context and BackendOS metadata.
- A newly provisioned QA tab receives the full contract; a reused QA tab receives
  only the new intent, evidence/verdict rules, and exact job-scoped handoff.
  Measured prompt size is 8,536 chars versus 1,690 chars (80.2% reduction).

### Native parser

- Canonical syntax remains `:::tool <declared_name>` with a standalone `:::`
  close line.
- Compatibility syntax `:::<declared_name>` is accepted only when the name is
  present in the current request schema.
- Unknown direct markers, inline prose, and `:::#` examples stay inert.
- Both streaming and non-streaming paths use the compatibility boundary.
- The fallback preserves source spans and does not rewrite stream buffers.

### Physical tab lifecycle

- Registration sends `registration_id`.
- Close/unregister sends the exact tab id and matching incarnation token.
- Backend rejects stale unregister without clearing routing for the newer tab.
- Legacy clients without the optional token remain accepted.
- Pending unregister entries accept both old numeric and new object formats.
- Backend stream cleanup remains bounded at 30 seconds for a missing stream and
  120 seconds for a stream that stopped progressing.

## Verification matrix

| Case | Evidence | Status |
|---|---|---|
| Canonical native tool block | `tests/test_native_protocol_boundaries.py`, stream matrix | COVERED |
| Declared direct `:::name` fallback | parser + stream regression tests | COVERED |
| Unknown direct marker | parser regression test | COVERED |
| Direct marker inside `:::#` example | parser regression test | COVERED |
| QA report next-turn handoff | `tests/test_qa_gate.py` | COVERED |
| QA handoff re-injects tool grammar | `tests/test_qa_gate.py` | COVERED |
| Reused QA tab compact prompt | `tests/test_qa_worker_contract.py` | COVERED |
| Missing stream / assigned-stuck cleanup | native stream tests | COVERED |
| Stream stalls after progress | native stream tests | COVERED |
| Orphan stream metadata cleanup | stream completion tests | COVERED |
| Stale unregister after tab-id reuse | stream completion test + Extension simulation | COVERED |
| Duplicate physical close event | Extension simulation | COVERED |
| Legacy pending unregister numeric format | compatibility code path | SOURCE-REVIEWED |
| Backend/token offline pending replay | retry/queue code path | NOT VERIFIED in live browser |
| Browser process crash before `tabs.onRemoved` | heartbeat/stream fallback only | NOT VERIFIED in live browser |
| Real Chrome E2E after Extension reload | requires browser restart/reload | NOT RUN |
| Full BackendOS pytest collection | artifact path failure in `tests/test_conversation.py` | BLOCKED |
| Full Extension `tests/run-tests.js` | no output/hangs in this environment | NOT RUN |

## Commands and results

Latest focused BackendOS matrix:

```text
118 passed
```

The matrix includes QA worker prompt/reuse, continuation, direct-marker
fallback, native parsing, stream lifecycle, harvest, and gate tests.

Earlier parser/QA/stream matrix including the direct-marker fallback:

```text
115 passed
```

Compilation and whitespace checks:

```text
python -m py_compile ...       PASS
git diff --check               PASS
node --check background.js     PASS
```

Focused Extension checks:

```text
background simulation          43/43 PASS
provider/session contracts     PASS
```

The full BackendOS collection is not a clean release gate because the nested
artifact test exits during collection while resolving:

```text
tests/dist_armored/client_config.json
```

The full Extension harness was not used as a PASS gate because it did not
produce output and was stopped as the exact test process; focused simulations
remain green.

## Scoped Git decision

The following files are in scope for the current functional changes:

- BackendOS runtime/parser/QA files and their focused tests
- `docs/qa-native-flow-audit.md`
- Extension `background.js`, its focused simulation test, and
  `docs/CONTRACT.md`

The following remain local and must not be staged by this audit:

- BackendOS `agents.md`, `bridge_settings.json`, `client_config.json`
- BackendOS local handover/audit artifacts and `qa_*.diff`
- Extension `.codegraph/`, local architecture/demo documents, and the existing
  untracked provisioning test

Push should be treated as a scoped change push, not as a claim that every
repository test or browser E2E gate is green.
