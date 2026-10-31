# Agent 3 Follow-up Audit — BackendOS × Electron Behavior Layer

> **HISTORICAL AUDIT SNAPSHOT (2026-10-30):** This file records evidence and
> defects observed at that point in time. Several `PARTIAL`/`NOT VERIFIED`
> findings below were subsequently addressed. It is not the current routing or
> lifecycle specification. For current host ownership, read
> [`HOST_DRIVER_ARCHITECTURE.md`](HOST_DRIVER_ARCHITECTURE.md) together with
> current source/tests. Do not reintroduce old `PromptBuilder`/`openai_bridge`
> host policy merely because an issue is described below.

Ngày audit: 2026-10-30
Phạm vi: kiểm tra độc lập report Agent 3 trong "pasted-text.txt" đối chiếu với source/worktree hiện tại.
Verdict: PARTIAL — state/contract hardening có thật; cross-repo runtime pipeline chưa được chứng minh và một số claim trong report là overclaim.

## 1. Evidence hiện tại

### Offline verification được replay

| Check | Kết quả | Phạm vi được chứng minh |
|---|---:|---|
| Backend behavior/orchestrator suite | 113 passed in 3.74s | Python unit/contract/state fixtures |
| Electron syntax | exit 0 | JS parse/syntax |
| Electron contract suite | 36/36 passed | Electron host/provider contract fixtures |
| Electron behavior contracts | 7/7 passed | local JS broker/UI/model contracts |
| BackendOS git diff check | no errors | tracked diff whitespace |
| Electron git diff check | no errors, CRLF warnings | tracked diff whitespace |
| BackendOS port 3210 | no listener | live backend was not running |
| Electron port 3220 | no listener | live Electron host was not running |

A direct no-worker-tab execution was also replayed:

~~~json
{
  "is_error": false,
  "result": {
    "status": "success",
    "provider": "deepseek",
    "tab_id": null,
    "dispatched": false
  }
}
~~~

This is decisive evidence that the current MCP executor can report success while no provider worker was dispatched.

## 2. Claim-by-claim verdict

| Report claim | Audit verdict | Reason |
|---|---|---|
| MCP schema and executor aligned | PARTIAL | Field names now align better and provider is declared, but this is source/static alignment; live JSON-RPC session/owner binding is not proven |
| Broker collision/idempotency hardening | VERIFIED for local broker invariants | 113-test suite and JS 7-test suite exercise local state; this does not prove provider lifecycle |
| Pending calls cannot orphan | PARTIAL | Code marks pending calls cancelled when completing/closing, but silently discarding a client continuation is not the same as proving correct terminal semantics |
| Electron behavior production wiring | PARTIAL, not VERIFIED | main.js imports/instantiates a local JS broker and exposes snapshot/IPC counters; ProviderWorker, BackendClient and ChatGPT surface do not use the same broker IDs |
| Hub flag runtime gate | VERIFIED only for PromptBuilder source/fixture boundary | The new correlation branch is gated; the complete four-mode Electron/Extension/MCP runtime matrix is not run |
| MCP launch reaches real worker lifecycle | NOT VERIFIED | Direct execution can return status=success, dispatched=false; queue insertion is not provider completion/result return |
| MCP close reaches real lifecycle | PARTIAL | It invokes recover_tab_task when a lease/tab is available, but owner validation, exact task ownership, stream terminal fence and physical provider cleanup are not live-proven |
| Client-owned tool loop is end-to-end | NOT VERIFIED | Tests exercise broker/PipelineContext fixtures; no real provider stream emits a tool call and receives a real client continuation |
| Gemini + DeepSeek fan-out | PARTIAL | Broker can hold two leases in a unit fixture; public MCP launch does not reserve/provision two real workers |
| Structured ChatGPT function call preserved | NOT VERIFIED for Hub | Local envelope adapters preserve fields, but codex-chatgpt-surface.js still has text conversion behavior and no live structured continuation round trip |
| Codex app gate is enforced | NOT VERIFIED | CodexAppOwner is an adapter; no authoritative gate/session authorization path was demonstrated |
| Upstream unchanged | NOT VERIFIED at the report's stated scope until a fresh provenance check is attached | Report numbers vary (289 vs earlier 320/336 scopes); parity must state exact filters and provenance |

## 3. Concrete source gaps

### 3.1 MCP launch is not a complete Hub delegation

Current mcp_core/mcp_executor.py:

1. Creates or finds a broker root.
2. Selects an existing idle swarm_engine tab.
3. Creates a WorkerLease.
4. Queues a prompt into pending_injections if a tab exists.
5. Returns an acknowledgement.

Important missing/incorrect behavior:

- If no idle tab exists, it still returns success with dispatched=false.
- Newly created roots are not given a hub_tab_id from the MCP request/header.
- Therefore external_parent_tabs[job_id] is normally not populated.
- The queued prompt is only task_desc; the executor does not construct the worker system/tool contract, client-owned tool schema, or final harvest handoff.
- The queue payload has task_id, but the Electron ProviderWorker local active event does not receive the BackendOS broker lease_id/root_session_id.
- ProviderWorker completes through /v1/swarm/streams/complete; this is not the same as returning a final result to the pending MCP tools/call or injecting a correlated Hub continuation.
- No live evidence proves launch_as_worker -> worker result -> ChatGPT Hub result.

Therefore M5 in the Agent 3 report must be NOT VERIFIED, not VERIFIED.

### 3.2 Electron production wiring is currently observability wiring

external_electron/src/main.js now imports and creates DelegationBroker, and exposes:

- UI capability counts;
- behavior:get-broker-state;
- /v1/lifecycle/status behavior counters.

However source search shows no equivalent broker use in:

- provider-worker.js;
- backend-client.js;
- codex-chatgpt-surface.js;
- codex-browser-host.js.

The Electron broker is therefore a local process map used for reporting, not yet the authoritative broker connected to BackendOS RootInteractionSession/WorkerLease/ToolCallEnvelope. The same root/lease IDs are not traced across BackendOS, Electron and persisted stream.

Correct status: PARTIAL.

### 3.3 Multi-tool continuation still has a routing limitation

PromptBuilder now scans multiple trailing role=tool messages and delivers them to multiple leases. It then keeps only one resumed_lease and sets one ctx.target_tab_id to the last worker tab.

That is not sufficient to prove parallel multi-worker resume. If one OpenAI continuation contains results for Gemini and DeepSeek, the code can deliver both results to the broker but route the actual next provider request to only one tab. The other worker continuation is not independently resumed by this request.

Required decision:

- either define one continuation/request per worker and reject mixed-worker batches;
- or implement a real fan-out continuation scheduler with per-worker task/stream correlation.

Do not call the current loop full parallel continuation support.

### 3.4 Error handling can hide a failed continuation

PromptBuilder catches deliver_tool_result exceptions, logs a warning, and continues building the request. A wrong owner, stale call, conflicting duplicate, or missing call may therefore become a normal provider request instead of a client-visible structured failure.

For a correctness-sensitive boundary this should be fail-closed or carry an explicit continuation error state. Logging alone is not verification.

### 3.5 Ownership/gate binding is not enforced at the MCP executor boundary

The executor creates roots with owner_type=client_harness and connector_profile=backendos_hub by default. It accepts a caller-provided root ID/header but does not prove:

- authenticated session owns that root;
- MCP profile is bound to that owner;
- gate_id is active;
- close_worker caller may close that lease;
- client-harness requests cannot address a Codex-app root.

The MCP router query/header profile selection is also not a durable owner-bound session capability. A profile string is not an authorization boundary.

### 3.6 Silent provider fallback remains

The executor coerces an unsupported provider to gemini instead of rejecting the request. That violates fail-closed provider selection and can silently execute work on the wrong provider.

Expected behavior: invalid provider -> structured error; no fallback after the request has selected a provider.

### 3.7 Broker terminalization semantics need an explicit product decision

complete_worker_lease and close_worker_lease mark pending client calls cancelled and clear them. This prevents an in-memory orphan, but it can also discard a valid client result that has not arrived yet.

The correct invariant must state whether:

- terminal harvest with pending client calls is rejected;
- pending calls are explicitly cancelled and a client-visible continuation failure is emitted;
- or the lease stays pending until the client result/cancellation arrives.

The current code/test proves only map cleanup, not correct user-visible semantics.

### 3.8 Persistence hardening is incomplete

The new version marker and corrupted-file quarantine are useful. They do not yet prove:

- cross-process locking;
- fsync/durability after external side effect;
- schema migration from older versions;
- reconciliation of persisted leases with actual provider tabs after restart;
- cleanup of orphan provider tasks after broker restore.

Status: PARTIAL.

## 4. Corrected phase/acceptance status

| Phase / matrix cell | Correct status |
|---|---|
| G1 canonical models and local broker invariants | VERIFIED within offline test scope |
| G2 local single-worker correlation fixture | VERIFIED as fixture only; live provider loop NOT VERIFIED |
| G3 local multi-worker lease fixture | VERIFIED as fixture only; real fan-out NOT VERIFIED |
| G4 owner wire adapters | VERIFIED as adapter shape only; gate enforcement NOT VERIFIED |
| G5 MCP schema field alignment | PARTIAL — static schema/executor alignment, no live MCP session proof |
| G5 real MCP launch/close/provider lifecycle | NOT VERIFIED |
| G5 Electron broker production integration | PARTIAL — local broker observability only |
| G5 Hub result return/awaitable MCP semantics | NOT VERIFIED |
| G6 dashboard capability display | VERIFIED only as rendered/config contract; authoritative readiness NOT VERIFIED |
| G7 live provider matrix | NOT RUN |
| Electron OFF / Hub OFF rollback runtime | NOT RUN |
| Upstream parity | NOT VERIFIED until exact current scope/provenance is replayed |

## 5. Required next patch boundary for Agent 3

Do not add more model-only tests first. The next implementation boundary must be the actual MCP-to-provider adapter:

1. Resolve and authenticate the MCP session owner/profile/gate.
2. Require a valid provider worker or explicitly provision one; return structured failure when none is available. Never return success with dispatched=false unless the public contract explicitly says accepted/queued and a later result channel is proven.
3. Create the root with the actual Hub identity and hub_tab_id/return channel.
4. Build the worker prompt/tool contract and final harvest/return metadata.
5. Reserve the worker tab atomically so two launches cannot queue onto the same idle tab.
6. Carry root_id, lease_id, job_id, provider tab ID and stream ID into the Electron task payload and provider events.
7. Choose the two-tool async semantic explicitly:
   - awaitable launch_as_worker returning terminal result; or
   - a protocol-native progress/continuation channel supported by the actual MCP client.
8. Return the result to the active Hub and then to the original OpenAI/Codex owner.
9. Make close/cancel owner-scoped and verify provider task, stream terminal state, lease state and tab cleanup.
10. Add one cross-layer test through MCP JSON-RPC plus one live canary before upgrading any NOT VERIFIED status.

## 6. Final audit verdict

The Agent 3 work is useful and materially improves local contracts:

- VERIFIED: local broker invariants, schema declarations, PromptBuilder Hub gate source branch, offline tests, Electron syntax/contracts.
- PARTIAL: Electron local broker wiring, MCP queue dispatch, cancellation propagation, persistence quarantine, multi-tool state handling.
- NOT VERIFIED: real MCP Hub connector session, worker system prompt/tool contract, provider launch/result lifecycle, Hub return, client-owned tool loop through a real browser, Codex gate enforcement, cross-owner authorization.
- NOT RUN: BackendOS/Electron live runtime because ports 3210/3220 were not listening.

Do not mark the migration complete. The report's M5/M6 and the “13 câu trả lời CÓ” must be corrected to the statuses above until live evidence exists.
