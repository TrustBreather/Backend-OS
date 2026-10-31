# Electron Behavior Layer: ChatGPT Brain, Client-Owned Tool Loop, and Multi-Worker Broker

Status: HISTORICAL development handoff plan; implementation has progressed beyond this snapshot.

Scope: Electron behavior layer and its BackendOS contracts. This document is a plan, not evidence that the behavior is already implemented.

Upstream policy: do not modify the vendored or authoritative codex-chatgpt-web source.

> **Current precedence:** route selection, physical host ownership, lifecycle,
> cache isolation, and feature-toggle behavior are defined by
> [`HOST_DRIVER_ARCHITECTURE.md`](HOST_DRIVER_ARCHITECTURE.md). Statements below
> such as `planned`, `not implemented`, `PARTIAL`, or direct ownership by
> `PromptBuilder` describe the 2026-10-30 handoff state unless independently
> re-verified against current source. Preserve them as historical rationale; do
> not use them to move Electron/Extension host policy back into shared core.

> **Current ChatGPT runtime reference:** use the self-contained vendored
> `external_electron/third_party/codex-chatgpt-web/6.1.17/full` tree. It is pinned
> to committed `v6.1.17`; the runtime sync is complete and no external upstream
> checkout is required by current operations.
> See [`CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md`](CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md).

## 1. Mission

Build a provider-agnostic behavior layer on top of the Electron provider host:

    Client harness or Codex app
        -> root interaction owner
        -> ChatGPT provider as reasoning Hub
        -> BackendOS MCP/control plane
        -> one or more Gemini/DeepSeek worker sessions
        -> when ChatGPT Hub is ON, worker uses the client-owned tool contract supplied in its system prompt
        -> when ChatGPT Hub is OFF, existing BackendOS native worker tool behavior remains unchanged
        -> worker tool call returns through an OpenAI/Responses-compatible gate
        -> client owner returns the tool result on its normal continuation turn
        -> BackendOS resumes the correct worker
        -> worker result returns to ChatGPT Hub
        -> final response returns to the original client owner

The client harness remains the outer conversation/tool-loop owner. It must not need to know whether a tool call originated from ChatGPT, Gemini, DeepSeek, or a delegated worker. BackendOS and Electron preserve the ordinary client protocol while maintaining the internal correlation graph.

This is a behavior layer, not a second Swarm engine, a second MCP server, or a vendor-specific ChatGPT fork.

The behavior layer is opt-in from the Electron dashboard. It must not replace
the existing Electron provider behavior or the legacy BackendOS + Chrome
Extension console path unless the user explicitly enables the ChatGPT Hub
option.

## 2. Authoritative workspaces and baseline

Inspect these paths before implementation:

    BackendOS:
    C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated

    Electron provider host:
    C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron

    Chrome Extension behavioral baseline:
    C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension

    Vendored ChatGPT runtime:
    C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\third_party\codex-chatgpt-web\6.1.17\full

    Existing design/audit references:
    BackendOS\docs\ELECTRON_CDP_MULTI_PROVIDER_BROWSER_HOST_PLAN.md
    BackendOS\docs\ELECTRON_CDP_GEMINI_DEEPSEEK_IMPLEMENTATION.md
    BackendOS\docs\ELECTRON_BACKENDOS_DIFF_BEHAVIOR_AUDIT.md
    BackendOS\docs\ELECTRON_LIVE_RUNTIME_TRACE_2026-10-29.md
    BackendOS\.agents.md

The current worktrees are dirty. Preserve all existing user changes, untracked probes, reports, handover files, and unrelated security/launcher work. Do not reset, restore, or clean broad paths.

Useful existing seams:

- openai_bridge.py:hijacked_sessions currently stores one hub_tab_id -> (worker_tab_id, job_id) tuple.
- swarm_engine.external_parent_tabs stores a per-job parent relationship.
- swarm_engine.external_results stores per-job external results.
- stream_orchestrator.py intercepts set_as_hub, launch_as_worker, client delegation, and swarmExternalHarvest.
- build_tool_guidance(..., include_swarm_tools=False, include_qa_checkpoint=False) expresses the intended worker prompt boundary.
- KernelDispatcher and SwarmExternalEnqueueRequest preserve selected structured OpenAI tool fields across the queue boundary.
- Electron ProviderWorker normalizes provider events and owns provider lease/lifecycle state.

These are evidence of existing seams, not proof that the new multi-worker client-owned loop is complete.

## 2.1 Current-state risk register

The following gaps are known from the current source and must remain visible.
They are implementation targets for Agent 3, not resolved behavior:

| Gap | Current evidence | Required treatment |
|---|---|---|
| Single-worker hijack state | openai_bridge.py currently maps one Hub tab to one worker/job tuple | migrate to root session plus multiple WorkerLease records |
| Non-stream delegation | current stream orchestrator explicitly falls back to asynchronous spawn when a launch_as_worker path is non-streaming | current harnesses use stream=true; keep this as a visible compatibility note and do not silently claim non-stream parity |
| ChatGPT function-call boundary | current Electron surface converts Responses function/custom tool output into :::tool text | use a profile-aware structured parser/gate for the new Hub path; prefer the Unicode Frame v4 profile for worker output where the existing DeepSeek/Gemini parser contract supports it |
| ChatGPT Hub dashboard option | current Electron UI has Electron/provider controls but no implemented chatgpt_hub_enabled capability | add normalized setting, hydration, negative route behavior, and ON/OFF UI state |
| Public MCP control list | current source has no verified tools/list assertion for the two-tool contract | expose and verify exactly launch_as_worker and close_worker |
| Full connector identity | current Electron Full validation still requires Codex Native2 and an upstream automatic tunnel | make appName a dashboard/user setting, require the user to sync it with the ChatGPT Web connector, and keep BackendOS MCP endpoint ownership explicit without editing upstream |
| Root-session persistence | current hijacked_sessions is process-local and existing parent metadata is not the complete RootInteractionSession contract | persist/recover root, worker, call, and continuation state |
| Client-owned tool resume | current client-delegation handoff is prompt/text-oriented; no live proof exists for worker tool_call -> client role=tool -> exact worker resume | add a cross-layer regression and live evidence |
| Two-worker fan-out | current routing cache cannot represent Gemini and DeepSeek simultaneously under one Hub | add independent leases, call-ID namespaces, fan-in, and cancellation cascade |
| Codex app gate | generic gate contract is planned but not implemented or live verified | implement an adapter without upstream changes and test it separately from client harness entry |
| Capability/approval behavior | the current console already owns the active tool/approval behavior | preserve that behavior for legacy console and Electron Hub OFF; do not introduce a new per-worker authority model in this phase |
| Cross-owner isolation | current source has no verified owner-scoped connector/gate contract | bind every root to owner_type, gate_id, connector profile/name, and reject reverse push across owners |
| Turn-policy conflation | upstream Codex app has retained-conversation/compaction/new-surface controls while BackendOS Hub has separate context rotation | keep owner/profile-specific turn policy; do not make Codex fresh-tab behavior the default ChatGPT Hub behavior |

Any row without direct downstream evidence remains NOT VERIFIED even if a
nearby unit or contract test passes.

## 2.2 Cross-repo checkpoint and Git workflow

Agent 3 must not begin implementation on the current mixed dirty worktrees.
The current dirty state contains migration work, unrelated BackendOS
security/launcher changes, docs, probes, and runtime helpers. A new dirty
development pass would make the behavior-layer diff unauditable.

### Repository roles

    BackendOS
        authoritative API, prompt, Swarm, MCP, stream, persistence, recovery

    external_electron
        Electron provider host and new behavior-layer adapters

    Chrome_Extension
        behavioral baseline and legacy rollback path

    codex-chatgpt-web
        upstream reference/vendor source; read-only for this work

### Preflight record

Before staging anything, record for every repository:

    git status --short --branch
    git rev-parse HEAD
    git diff --stat
    git diff --check
    untracked files classified as source, docs, probe, runtime artifact, or secret-risk

Store a sanitized baseline record containing:

    repository path
    branch
    HEAD
    dirty file classification
    excluded files
    runtime/test provenance if relevant

Do not store tokens, runtime keys, cookies, raw prompts, raw responses, or
runtime logs in the baseline record.

### Checkpoint policy

Preserve the existing HEAD as the pre-checkpoint comparison point.
Create scoped checkpoint commits only after separating unrelated changes:

    existing HEAD
        -> migration baseline checkpoint
        -> Agent 3 behavior-layer branch

The intended comparisons are:

    git diff PRE_CHECKPOINT_HEAD..MIGRATION_BASELINE
        -> migration already present before Agent 3

    git diff MIGRATION_BASELINE..AGENT3_BRANCH
        -> new Electron behavior-layer work

Do not create one mega-commit from the entire BackendOS dirty tree. The
BackendOS checkpoint must exclude unrelated security/license/launcher/tunnel
changes unless those files are demonstrably part of the authorized behavior
boundary.

Recommended scoped commits:

    BackendOS:
        migration routing/queue/stream/hijack baseline
        behavior-layer broker/control-plane changes
        tests/docs for those changes

    external_electron:
        provider-host migration baseline
        behavior-layer/session/gate changes
        dashboard capability changes
        tests/docs for those changes

    plan/docs:
        Electron behavior-layer handoff and cross-repo contract

    Chrome_Extension:
        no commit if it remains a behavioral baseline
        separate scoped commit only if legacy behavior is intentionally changed

    codex-chatgpt-web:
        no source modification, no vendor commit, no upstream history rewrite

If the BackendOS dirty state cannot be separated safely, Agent 3 must stop
before staging and report BLOCKED rather than committing a mixed snapshot.

### Agent 3 branch and commit policy

After the scoped checkpoint:

    create a new behavior-layer branch from the checkpoint
    keep the checkpoint branch/tag immutable
    commit by behavior boundary, not by arbitrary file batch
    run relevant tests before each commit
    never force-push or rewrite the checkpoint

Suggested behavior commits:

    behavior: add root session and canonical envelopes
    behavior: add single-worker client-owned continuation
    behavior: add multi-worker lease correlation
    behavior: add owner-scoped connector/gate isolation
    behavior: add ChatGPT Hub dashboard option
    behavior: add profile-aware turn/return/compaction integration

The agent must not stage:

- runtime logs or stream artifacts;
- secrets, runtime keys, cookies, or environment files containing secrets;
- temporary CDP/probe output;
- unrelated pre-existing changes;
- generated dependency/build directories;
- .codegraph or local handover files when repository policy excludes them.

### Cross-repo wire/schema changes

Any change crossing BackendOS and Electron must identify both sides:

    producer field/event
        -> serializer/request
        -> receiver schema
        -> persisted/in-memory state
        -> consumer behavior

Do not commit only one side of a new root-session, WorkerLease,
ToolCallEnvelope, ToolResultEnvelope, connector profile, or Hub toggle
contract and call the feature compatible. Pair the producer/consumer change
with focused contract tests and a migration/default path.

### Rollback

Rollback must be possible by:

    disabling chatgpt_hub_enabled
    setting Electron route back to extension/off
    stopping Electron behavior-layer processes
    returning to the migration baseline checkpoint

The rollback must leave the BackendOS + Chrome Extension console path usable.
Do not use destructive reset/restore commands as the normal rollback method.

## 2.3 Cross-repo implementation audit for Agent 3 (2026-10-30)

This section is an evidence boundary, not a completion claim. The current
behavior-layer files and offline tests establish several useful contracts, but
they do not yet prove that the Electron Hub can launch a real Gemini/DeepSeek
worker, surface a client-owned tool call, resume that exact worker, and return
the result to the original owner. Agent 3 must start from this audit rather
than treating the implementation report, a green unit test, or a dashboard
screen as proof of live behavior.

### What is present versus what is actually wired

| Boundary | Current source evidence | Current status | Agent 3 must prove |
|---|---|---|---|
| Canonical BackendOS broker | `bridge_core/behavior/` contains root/session, lease, call/result envelope, persistence, and correlation models | `PARTIAL`: model/state scaffolding exists; legacy `hijacked_sessions` is still a one-hub-to-one-worker tuple and can be overwritten by a second lease | One root owns multiple durable leases; old state migrates safely; duplicate/stale/wrong-owner events are rejected without losing the other worker |
| MCP `launch_as_worker` | `mcp_core/mcp_executor.py` creates a broker root/lease and returns a text acknowledgement | `NOT VERIFIED`: current path does not itself prove provider-tab provisioning, Swarm enqueue, Electron host registration, or a worker task | `launch_as_worker` must cross the real BackendOS-to-worker boundary and return/correlate a durable `root_id`, `lease_id`, `job_id`, and provider tab/worker identity |
| MCP `close_worker` | `mcp_core/mcp_executor.py` changes broker lease state | `NOT VERIFIED`: state transition alone does not cancel the provider task, close/recover the worker tab, or clean the stream | Close must be owner/root-scoped, idempotent, and observable at provider task, stream, lease, and physical tab lifecycle; no arbitrary worker may be closed by a mismatched caller |
| MCP SSE/tool exposure | `mcp_core/mcp_schema.py` has the intended two-tool Hub list; `mcp_sse_router.py` can select Hub tools from profile/settings | `PARTIAL`: schema/list tests are not proof of a live owner-bound MCP session; global Hub settings can affect an unprofiled request | Live `tools/list` contains exactly `launch_as_worker` and `close_worker` for a valid Hub owner, while legacy mode keeps the old native tool surface; owner/gate/profile binding is enforced at the session boundary |
| MCP schema/executor argument contract | `mcp_core/mcp_schema.py` publishes `worker_session_id`, `tab_id`, and `close_after_harvest`; `mcp_core/mcp_executor.py` reads `lease_id`, `provider`, `job_id`, and `root_session_id` instead | `NOT VERIFIED`: the current Hub test calls fields that are not declared by `tools/list`, while declared close/reuse/retirement fields are not exercised by the executor | Define one canonical request/response schema, validate it at the MCP boundary, pass `tab_id`/provider/task/close policy through the real provisioning path, and test the exact JSON-RPC payload emitted by ChatGPT rather than an executor-only shape |
| Worker tool loop | `prompt_builder.py` recognizes a continuation whose final message is `role=tool` and forwards one result | `PARTIAL`: one-result continuation is covered narrowly; multiple tool results, error results, stale calls, and parallel tool calls are not proven | Preserve all `tool_call_id`s and error semantics, deliver each result exactly once, resume the same worker job/tab, and expose standard OpenAI `delta.tool_calls` to the client harness |
| Cross-root call identity | `DelegationBroker.register_tool_call()` rejects a duplicate only when the existing call belongs to the same root; a collision from another root can overwrite `_tool_calls`/`_call_to_lease` | `NOT VERIFIED`: global call IDs are treated as if provider/client uniqueness were guaranteed | Enforce globally unique or root-namespaced call IDs and reject collisions before mutating either map; preserve the original call's owner and worker |
| Duplicate-result identity | `deliver_tool_result()` returns an existing lease before rechecking the incoming result's root, worker, or source owner | `NOT VERIFIED`: a repeated/stale caller can receive an apparently successful idempotent response without proving it owns the call | Check root/worker/owner identity before the idempotency fast path; distinguish the exact same result from a conflicting duplicate and retain an auditable rejection reason |
| Terminal transition with pending calls | `complete_worker_lease()` can mark a lease completed while `pending_call_ids` still contains client-owned calls; `close_worker_lease()` only changes state | `NOT VERIFIED`: a worker harvest/close can silently discard a continuation that the client still has to answer | Define the pending-call terminal state, reject or explicitly cancel pending calls, propagate cancellation to provider/stream, and test harvest/close races |
| Legacy hijack cleanup on cancellation | `create_worker_lease()` mirrors the legacy `hijacked_sessions` map, while cancel/close paths do not consistently remove the corresponding tuple | `NOT VERIFIED`: a cancelled worker can leave the old single-worker route pointing at a dead tab/job | Make legacy compatibility mapping a derived, fenced view with explicit cleanup and stale-generation rejection; test cancel, restart, and late result |
| Broker persistence boundary | broker persistence is a process-local JSON snapshot with best-effort exception swallowing and no cross-process lock/fsync/recovery marker | `PARTIAL`: same-process fixture reload is not crash/restart durability proof | Define atomic durability/recovery semantics, corruption handling, version/migration marker, and the owner that reconciles persisted leases with actual provider state |
| Electron behavior layer | `external_electron/src/behavior/` contains JS models/broker contracts | `NOT VERIFIED`: the current Electron runtime files do not import/wire these modules into `main.js`, `provider-worker.js`, the ChatGPT surface, or the BackendOS client | A live Electron process must use the same broker/lease IDs as BackendOS; an isolated contract module must not be mistaken for production routing |
| Dashboard Hub option | Electron UI/config and BackendOS settings contain `chatgptHubEnabled`/`chatgpt_hub_enabled`; current stream/prompt delegation branches still key off `native_sub_agent_enabled`, while the Hub flag is directly consumed by MCP tool-list selection/snapshot only | `PARTIAL`: settings/UI hydration exists, but the new Hub option is not yet proven to gate the actual stream/provider behavior | Default OFF; Electron OFF keeps BackendOS + Chrome Extension behavior; Electron ON + Hub OFF keeps current Electron behavior; only Electron ON + Hub ON activates client-owned Hub delegation |
| ChatGPT surface | `codex-chatgpt-surface.js` can observe Responses output items and currently converts function/custom tool output to `:::tool` text | `NOT VERIFIED`: this is not a structured broker continuation and no complete `previous_response_id`/tool-result round trip is proven | Keep upstream source untouched; add an adapter/gate that preserves structured function-call identity, sends the appropriate continuation, and does not use plain text as the canonical worker state |
| Provider lifecycle | Electron `ProviderWorker` has normalized provider events and lease state; Extension remains the historical behavioral baseline | `PARTIAL`: provider event normalization is not the same as real provisioning, retry, cancellation, harvest, or cleanup | Trace one real request through provider launch, injection/send/stream, retry or failure, harvest, result return, cancellation/close, and cleanup for both Gemini and DeepSeek |
| Connector ownership | current defaults/Full validation still use `Codex Native2` in parts of Electron/upstream-compatible code | `NOT VERIFIED`: a generic client-harness root must not accidentally address the Codex app connector | Bind `owner_type`, `gate_id`, connector profile, and configured app name at the root; client-harness requests never reverse-push to a closed Codex app; Codex-app requests require their own active gate |

The MCP mismatch has a direct provider consequence: the public
`launch_as_worker` schema does not declare `provider`, while the executor
silently defaults to `gemini`. Therefore the current public contract cannot
reliably ask for a DeepSeek worker, and it cannot express the user's intended
Gemini+DeepSeek fan-out. Agent 3 must resolve provider selection in one
authoritative schema (or an explicit server-side scheduling policy), then
prove both providers through the same JSON-RPC/MCP path.

The existing native `stream_orchestrator.py` branch is a separate path: it can
provision/enqueue a worker after parsing a native `launch_as_worker` block and
uses `preferred_provider`. That proves only the legacy/native parser path. It
must not be used as indirect evidence that an external ChatGPT MCP
`tools/call` reaches the same provisioning path; the two paths need an
explicit shared adapter or separate end-to-end traces.

### Required cross-repo data-flow trace

For every field that controls behavior, Agent 3 must trace the complete path;
the producer existing is not evidence that the consumer received it. At
minimum, capture these fields:

    owner_type / interaction_owner
    root_id
    lease_id
    job_id
    provider / provider_tab_id / provider_worker_id
    gate_id / connector_profile / connector_name
    tool_call_id / tool_name / arguments
    tool_result / is_error
    turn_id / conversation_key / previous_response_id
    stream_id / terminal state / cancellation reason

The trace must be explicit at each hop:

    client harness or Codex app request
      -> BackendOS route and owner/gate resolver
      -> RootInteractionSession persistence
      -> MCP session and launch_as_worker
      -> provider provisioning / Swarm enqueue / Electron ProviderWorker
      -> provider injection, send, retry, stream, or failure
      -> normalized ProviderEvent and persisted stream/result artifact
      -> worker output parser and ToolCallEnvelope
      -> original client OpenAI tool_calls or Codex gate event
      -> client role=tool continuation
      -> ToolResultEnvelope and exact worker resume
      -> worker final result / Hub return path
      -> original client-visible terminal response

At each arrow record: serializer/schema, authoritative state owner, duplicate
and stale-event behavior, error representation, persistence/restart behavior,
and cleanup. If a hop is only simulated by a fixture, mark that hop
`NOT VERIFIED`; do not promote it to live compatibility.

### Mandatory mode matrix across repositories

The following four modes are separate contracts and must not be collapsed into
one global switch:

| Electron | ChatGPT Hub | Required behavior |
|---|---|---|
| OFF | ignored/reported `requires_electron` | Existing BackendOS console + Chrome Extension route remains authoritative; native BackendOS tools and current worker behavior remain unchanged |
| ON | OFF | Existing Electron provider-host behavior remains active; no ChatGPT Hub MCP fan-out, no client-owned worker loop, and no unsolicited Codex connector use |
| ON | ON, client-harness root | ChatGPT is the Hub; BackendOS MCP exposes only the two Hub controls; Gemini/DeepSeek are leased workers; client-owned tool schemas/continuations remain on the original client owner |
| ON | ON, Codex-app root | Use the same generic broker but require the configured Codex-app gate/connector; preserve upstream retained-conversation, compaction, and connector lifecycle semantics; never infer this root from a client-harness request |

The Extension is not a hidden fifth implementation of Electron behavior. It is
the rollback/baseline route when Electron is OFF, and any intentional change to
it requires a separate scoped change and separate regression evidence.

### Current test evidence must be interpreted narrowly

The existing offline results are useful but bounded:

    Backend behavior/regression fixtures: 113 passed
    Electron static/contract checks: npm run check, 36/36 contract tests
    Electron behavior contract tests: 7/7
    Upstream/vendor source comparison: 87 upstream src files compared,
    missing 0, differing 0

These results verify local contracts and source parity for the checked scope;
they do not verify live MCP SSE, real provider provisioning, CDP injection,
stream completion, retry, cancellation, worker close, client role=tool
continuation, two-provider fan-out, or cross-repo cleanup. The current
implementation status for those properties is `NOT VERIFIED` until the live
matrix in Section 10/11 produces correlated artifacts from the same source
commit and runtime configuration.

The broader completion report's claim of “320 tracked source files, 0 bytes
drift” must not be copied without its scope. A fresh raw-tree comparison found
338 files on each side; the unfiltered comparison had one packaging difference
(`.gitignore`) and one generated launcher artifact absent from the vendor
snapshot (`.launcher-runtime/browser-helper.cjs`). After excluding those
explicitly documented non-source/generated entries, 336 files compared with
`missing=0` and `differing=0`. This is parity evidence for that defined scope;
it is not evidence that every possible build/runtime artifact is identical.

### 2.4 Agent 3 follow-up audit result (2026-10-30)

The follow-up source audit is recorded in
`docs/ELECTRON_BEHAVIOR_LAYER_AGENT3_AUDIT_2026-10-30.md`.

The correct interpretation of the Agent 3 changes is:

    VERIFIED:
        local broker invariants, schema declarations, PromptBuilder Hub gate
        branch, offline Python/JS contract tests, Electron syntax checks;

    PARTIAL:
        Electron local broker observability, MCP queue dispatch,
        cancellation propagation, persistence quarantine, multi-tool state;

    NOT VERIFIED:
        real MCP session ownership, worker prompt/tool contract, provider
        launch/result lifecycle, Hub return, real client-owned tool loop,
        Codex gate authorization, cross-owner isolation;

    NOT RUN:
        live BackendOS/Electron/browser matrix because ports 3210/3220 were
        not listening during the audit.

Important source evidence: calling `launch_as_worker` without an available
worker tab returns `status=success` with `dispatched=false`; this is not a
provider lifecycle success. Electron `main.js` instantiates a local broker for
capability counters, but ProviderWorker/BackendClient/ChatGPT surface do not
share BackendOS root/lease IDs. Multiple trailing tool results are delivered
to the broker, but PromptBuilder selects only one final target tab for the next
request. These boundaries remain open until a cross-layer test and live canary
prove them.

## 3. Binding decisions

### 3.1 ChatGPT is the reasoning Hub

When the selected Electron provider is ChatGPT, ChatGPT is the model/brain that may decompose the task and request worker delegation.

ChatGPT is not the owner of:

- BackendOS task persistence;
- provider worker leases;
- client tool execution;
- stream terminal state;
- global worker scheduling;
- arbitrary client tool registration into MCP.

### 3.2 Gemini and DeepSeek are workers

Gemini and DeepSeek remain provider-specific browser workers. Their DOM/CDP/stream adapters remain isolated in the provider layer. They must not become a second Hub implementation.

Worker tool ownership is mode-dependent and must not be collapsed:

    Legacy console / Extension path
    Electron ON + ChatGPT Hub OFF
        -> preserve the current BackendOS native tool contract and behavior
        -> do not switch the worker to client-owned tools

    Electron ON + ChatGPT Hub ON
        -> worker inherits the client tool contract through its generated system prompt
        -> worker emits a structured client-tool call
        -> the client owner returns the result through the normal gate

    ChatGPT Hub MCP control tools
        -> visible to the ChatGPT Hub only
        -> launch_as_worker and close_worker
        -> not copied into the worker's client tool schema

The Hub option is therefore not a global replacement for the existing
BackendOS native tool path. It is a separate Electron behavior mode.

### 3.3 BackendOS remains the authoritative control plane

BackendOS remains owner of:

- /v1/chat/completions;
- request/conversation identity;
- prompt construction;
- client tool schema validation and request-scoped registry;
- task/job/worker persistence;
- MCP host and MCP policy;
- worker routing;
- stream artifacts and terminal fence;
- cancellation and recovery;
- result correlation;
- authorization/capability policy.

Electron owns browser/provider transport and lifecycle. Electron may contain a broker adapter, but it must not become an independent scheduler or authoritative result store.

### 3.4 MCP is a control/capability transport, not the canonical tool representation

Use MCP for the ChatGPT Hub -> BackendOS worker-control path.

Do not convert MCP calls into pseudo-text as the canonical internal representation. Normalize all provider/client/MCP tool calls into a structured envelope first. Adapt the envelope to OpenAI Chat Completions, Responses, Codex gate, Gemini grammar, DeepSeek grammar, or MCP only at the boundary that requires it.

### 3.5 Connector identity is configuration

Do not hard-code Codex Native2 as the BackendOS product identity.

Use configurable identity fields:

    backendos_connector_display_name
    upstream_connector_compatibility_name
    backendos_mcp_endpoint_ref

The product/control-plane identity belongs to BackendOS. Any upstream compatibility name is an adapter detail and must not leak into generic routing, session, or worker logic.

The appName/connector display name must be user-configurable in the Electron
dashboard and persisted through the shared settings contract. The UI must
explain that the user must create or update the matching connector name in
ChatGPT Web. Runtime readiness is not complete until the configured appName
and the ChatGPT Web connector identity match.

Do not use Codex Native2 as a hidden fallback identity. If unchanged upstream
validation requires a compatibility name, keep that mapping explicit in the
adapter and show the effective connector identity in diagnostics.

### 3.6 ChatGPT Hub is an explicit dashboard capability

Add a shared dashboard capability with a default of false:

    chatgpt_hub_enabled = false

The effective route is the combination of the existing Electron route settings
and this capability:

    Electron OFF
        -> existing BackendOS + Chrome Extension console path
        -> no Electron behavior layer
        -> no ChatGPT Hub MCP delegation

    Electron ON + ChatGPT Hub OFF
        -> existing Electron provider behavior remains unchanged
        -> ChatGPT is the current direct Electron provider route
        -> no new Hub delegation behavior
        -> no worker fan-out through the new broker

    Electron ON + ChatGPT Hub ON
        -> activate the new Electron behavior layer
        -> ChatGPT is the reasoning Hub
        -> BackendOS MCP exposes the two Hub control tools
        -> Gemini/DeepSeek worker leases may be created
        -> client-owned tool loop and multi-worker broker are active

The Hub option must not silently turn Electron on. If the user enables
chatgpt_hub_enabled while Electron is disabled, the effective state is
requires_electron and the legacy Extension route remains authoritative.
The dashboard must show this state rather than silently switching transport.

### 3.7 Connector and root-session ownership are isolated

The existing Codex Native2 connector is a Codex-app-owned connector. It is
valid only after the user has booted the Codex app flow and an active Codex
InteractionOwner/gate has created a root session.

It is not a universal MCP route that ChatGPT may use from an unrelated client
harness request. In particular:

    client_harness request + Codex app closed
        -> must not call Codex Native2
        -> must not push into a Codex app
        -> must use the configured BackendOS Hub path, or fail closed

    Codex app request with no active root/gate
        -> must not accept unsolicited reverse work
        -> must fail closed or wait for the Codex app to open its own session

The broker may use one generic interface for both owners, but every root
session is pinned at creation to:

    owner_type
    owner_id
    gate_id
    connector_profile
    connector_name
    mcp_endpoint_ref

There is no cross-owner reverse push. A client-harness root cannot silently
route into a closed Codex app root, and a Codex-app root cannot silently
receive work created by an unrelated client-harness root.

### 3.8 Turn and context policy is owner/profile-specific

The upstream Codex app flow retains behavior that belongs to its own runtime
contract:

    turn start
        -> conversationKey
        -> connector identity when native/retained behavior requires it
        -> requireRetainedConversation when requested
        -> launcher returns surfaceId + reused

    turn end
        -> retain conversation when the upstream turn requests it
        -> connectorBound for native/local-tool turns

The upstream source also exposes separate compaction and fresh-conversation
controls. These must remain upstream-owned for the Codex-app profile.

The ChatGPT Hub Electron profile must initially use an
upstream-compatible default rather than inventing a new turn policy:

    Hub turn 1
        -> ChatGPT Hub receives the user request
        -> selects the configured BackendOS connector
        -> calls launch_as_worker when delegation is needed
        -> worker result returns through the existing Hub return contract
        -> the active upstream-compatible surface/retained-conversation policy continues

    Hub turn 2 + N
        -> follow the selected upstream-compatible reused/new-surface policy
        -> inject/resume worker result through a fresh correlated Hub stream
        -> do not invent a second Electron-only conversation policy before tracing the baseline

The initial Hub policy may therefore reuse or create a new surface according to
the upstream profile's retained-conversation, fresh-conversation, and
compaction settings. A later optimization may prefer same-tab continuation
when evidence proves it safe, but that is not the initial compatibility rule.

Compaction or a new Hub tab must still have an explicit upstream/BackendOS
reason:

- BackendOS context-compaction threshold or provider context pressure;
- explicit user/profile setting;
- retained conversation/connector lease lost;
- renderer/provider recovery requiring a fresh surface;
- stale/ambiguous stream recovery;
- a controlled context-rotation decision made by the authoritative BackendOS policy.

When rotation is required, preserve root_session_id, conversation_key,
tool_registry_id, worker leases, pending call IDs, connector profile, and
broker state before switching. The replacement tab must be bootstrapped and
made authoritative before the old tab is retired. Late events from the old
tab must be rejected.

Do not silently override experimentalFreshConversationPerTurn for ChatGPT Hub.
Read it from the owner/profile policy, defaulting to the existing upstream
profile behavior. It is an owner/profile setting, not a universal Electron
default.

Authoritative source anchors inspected for this distinction:

- upstream ChatGPT browser worker: src/adapters/chatgpt-web/browser-worker.ts
  turn start/end launcher lease, reused surface, retained conversation,
  connector identity, compaction flag, and fresh-conversation capability;
- upstream compaction handoff: src/adapters/chatgpt-web/compaction-handoff.ts
  retained conversation key, native connector, requireRetainedConversation,
  and compaction handoff transaction;
- upstream response continuity: src/responses/state.ts and
  src/responses/compaction.ts for previous-response replay and compaction
  state;
- BackendOS context rotation:
  bridge_core/pipeline/stream_orchestrator.py:prepare_context_rotation
  bootstraps the replacement tab, records tool/prompt state, activates the
  replacement, and retires the old tab;
- BackendOS Hub return path:
  bridge_core/pipeline/stream_orchestrator.py creates a fresh hub-ret stream
  and injects the worker result back to the current Hub path.
- Existing console worker-return baseline:
  stream_orchestrator.py intercepts swarmExternalHarvest, validates the exact
  worker/job pair through /swarm/external/harvest, defers intermediate
  one-shot harvests, creates a fresh hub-ret job, and switches the stream
  poller without reusing the original launch stream. swarm_engine does not
  raw-inject the result, preventing double delivery and context bloat.

These paths must not be collapsed into one universal turn implementation.

### 3.9 One generic BackendOS MCP Gateway, app-specific connector profiles

The preferred architecture is one generic BackendOS MCP Gateway/endpoint, not
one ChatGPT-only MCP implementation and not one globally shared conversation
or credential. The gateway is a protocol/control-plane boundary; app-specific
behavior remains in a connector profile and an InteractionOwner/GateAdapter.

```text
BackendOS MCP Gateway
  ├─ authenticated MCP session registry
  ├─ connector/profile capability registry
  ├─ RootInteractionSession + DelegationBroker
  ├─ provider worker dispatch and lifecycle
  └─ public Hub control surface
       ├─ launch_as_worker
       └─ close_worker

ChatGPT Web
  └─ profile: chatgpt_hub
       └─ required when Electron ON + ChatGPT Hub ON

Codex app / cloned native app
  └─ default: native upstream/direct flow, no BackendOS connection
  └─ optional: explicit native_app/codex_app adapter to the same gateway
```

Binding rules:

- ChatGPT must use a BackendOS MCP connector when it is selected as the
  Electron reasoning Hub and Hub mode is ON. If ChatGPT is used only as a
  browser-only provider with Hub OFF, this connector is not required.
- Codex app does not enter BackendOS by default. Its existing upstream native
  flow remains independent. A future hook/clone may opt into the same generic
  gateway only through an explicit connector profile and its own gate.
- A connector display name is not an authorization boundary. Do not infer app
  ownership from `Codex Native2`, `@codex`, or a UI label. Bind every MCP
  session to authenticated client registration, `owner_type`, `owner_id`,
  `gate_id`, `connector_profile`, `root_session_id`, and endpoint scope.
- One endpoint may serve many apps, but credentials, MCP sessions, roots,
  leases, tool calls, cancellation authority, and result return paths must be
  isolated per app/root. “Generic” must not mean shared mutable state.
- The Hub profile exposes exactly `launch_as_worker` and `close_worker`.
  Legacy console/QA tools are a different profile and must not leak into a
  ChatGPT Hub session.
- A cloned open-source native app can reuse this gateway only if it implements
  an MCP client or has a small adapter/bridge. Unsupported app transports must
  be handled by a GateAdapter; they must not create a second scheduler or a
  vendor branch in the broker core.

The two-tool contract also needs an explicit asynchronous result semantic. An
MCP `launch_as_worker` call cannot return only an immediate lease acknowledgement
and expect ChatGPT to discover the result without a third `wait`/`get_result`
tool. Keep the public surface at two controls by choosing and testing one of:

    preferred generic contract:
        launch_as_worker remains an awaitable/long-lived MCP call and returns
        the terminal worker result; close_worker may cancel it from a separate
        authorized concurrent MCP request;

    alternative only with explicit client support:
        use protocol-native progress/cancellation notifications and a bound
        continuation channel, without exposing a public polling tool.

Do not silently add `wait_for_worker` or `get_worker_result` to hide this
protocol issue. The client-owned OpenAI tool loop remains a separate gate: MCP
controls Hub-to-BackendOS delegation, while worker client-tool calls still
return through the original OpenAI/Codex interaction owner and must resume the
exact root/lease.

## 4. Behavior-layer architecture

    Client harness
        -> InteractionOwner adapter
    Codex app
        -> InteractionOwner adapter
    InteractionOwner
        -> RootInteractionSession
    RootInteractionSession
        -> DelegationBroker
    DelegationBroker
        -> ChatGPT Hub surface
        -> BackendOS MCP/control adapter
        -> Worker fan-out coordinator
    Worker fan-out coordinator
        -> Gemini WorkerLease
        -> DeepSeek WorkerLease
    Worker provider adapter
        -> system prompt + client tool contract
        -> ToolCallEnvelope
    ToolCallEnvelope
        -> DelegationBroker
        -> InteractionOwner
        -> client tool executor
    ToolResultEnvelope
        -> DelegationBroker
        -> exact worker continuation

Suggested Electron module boundaries. Names may change after inspection, but responsibilities must remain separate:

    external_electron/src/behavior/
        interaction-owner.js
        root-session.js
        delegation-broker.js
        worker-fanout.js
        tool-envelope.js
        capability-policy.js
        gates/openai-chat-completions-gate.js
        gates/codex-responses-gate.js
        adapters/mcp-hub-adapter.js
        adapters/provider-worker-adapter.js

If authoritative ownership requires a BackendOS module instead, keep the same interface and place persistence/orchestration in BackendOS. Do not duplicate swarm_engine scheduling in Electron.

## 5. Canonical contracts

### 5.1 RootInteractionSession

Every entrypoint creates or resumes one root session:

    {
      root_session_id,
      owner_type: client_harness | codex_app,
      owner_id,
      conversation_key,
      entry_protocol: openai_chat_completions | codex_responses,
      hub_provider: chatgpt,
      gate_id,
      connector_profile,
      connector_name,
      mcp_endpoint_ref,
      tool_registry_id,
      execution_policy: client_owned | backendos_managed | hybrid,
      status: active | waiting_tool | waiting_worker | completed | failed | cancelled,
      created_at,
      updated_at
    }

Requirements:

- stable across continuation requests;
- not keyed only by browser tab ID;
- persisted or recoverable for the lifetime of a pending tool/worker operation;
- safe to resume after Electron/provider restart;
- explicit owner and entry protocol;
- no raw tokens, cookies, or raw prompts in public diagnostics.

### 5.2 WorkerLease

Each delegated provider gets an independent lease:

    {
      worker_session_id,
      root_session_id,
      job_id,
      provider: gemini | deepseek,
      provider_worker_id,
      state: queued | running | waiting_client_tool | completed | failed | cancelled,
      tool_registry_id,
      pending_call_ids,
      result_id,
      cancel_token,
      created_at,
      updated_at
    }

The broker must support multiple WorkerLease values under one root session. A single mutable hub_tab_id -> tuple is not sufficient.

### 5.3 ToolCallEnvelope

Canonical internal representation:

    {
      root_session_id,
      worker_session_id,
      call_id,
      tool_name,
      arguments,
      schema_hash,
      source: worker | hub | client,
      return_owner: client_harness | codex_app | backendos,
      execution_policy: client_owned | backendos_managed | hybrid,
      status: created | emitted | awaiting_result | completed | failed | cancelled
    }

Invariants:

- call_id is unique within the root session;
- tool name/schema are validated against the request-scoped registry;
- worker/provider identity is retained;
- no tool call is routed by last active worker;
- no tool result is accepted without matching root/worker/call identity;
- duplicate result delivery is idempotent;
- stale result cannot complete a newer worker lease.

### 5.4 ToolResultEnvelope

    {
      root_session_id,
      worker_session_id,
      call_id,
      status: completed | failed | cancelled,
      output,
      is_error,
      source_owner: client_harness | codex_app | backendos,
      created_at
    }

Adapt the result at the outer gate:

    OpenAI Chat Completions:
        role=tool, tool_call_id=call_id

    Codex Responses:
        function_call_output or custom_tool_call_output

    Gemini/DeepSeek:
        provider-native continuation or BackendOS prompt/result frame

## 6. Required flows

### 6.1 Client harness entrypoint

1. Accept an OpenAI-compatible request.
2. Create a root session pinned to owner_type=client_harness and the configured BackendOS Hub connector profile.
3. Snapshot the request-scoped client tool registry.
4. Route to ChatGPT Hub.
5. ChatGPT requests a worker through the BackendOS Hub MCP/control capability.
6. Create one WorkerLease per worker.
7. Build each worker prompt with client tools and provider system contract; exclude BackendOS control tools unless explicitly allowed.
8. If a worker emits a client tool call, return an OpenAI-compatible tool_calls message to the client harness.
9. Persist broker state as waiting_client_tool.
10. On the next client continuation request, match role=tool by call_id, not by tab/provider.
11. Resume the exact worker.
12. When the worker completes, return a structured worker result through the active Hub MCP call.
13. Let ChatGPT produce the final response.
14. Stream the final response through the existing BackendOS stream/terminal contract.

This path never routes through the Codex Native2/custom Codex-app connector
unless the owner is explicitly a Codex app root.

The client harness must not need to know that the tool call came from a delegated worker.

### 6.2 Codex app entrypoint

1. Require the user-booted Codex app gate/root before accepting the flow.
2. Bind the root to owner_type=codex_app and its configured connector profile/name.
3. Use a generic InteractionOwner/gate adapter.
4. Keep upstream codex-chatgpt-web unchanged.
5. Translate the canonical envelope to the Codex/Responses gate only in the adapter.
6. Preserve call_id, response identity, previous-response semantics, cancellation, and continuation state.
7. Do not accept unsolicited work from an unrelated client-harness root.
8. Do not assume Codex app is the only broker or hard-code a Codex-specific path into BackendOS core.

The same RootInteractionSession and DelegationBroker support both entrypoints. Only the outer gate differs.

### 6.3 Two workers in one root run

When ChatGPT requests Gemini and DeepSeek concurrently:

    root run
        -> Gemini WorkerLease
        -> DeepSeek WorkerLease

Requirements:

- independent job/stream/lease/call identity;
- no overwrite of one worker by the other;
- parallel tool calls remain parallel or are explicitly serialized by policy;
- each client tool_call_id maps to one worker;
- root cancellation cascades to both workers;
- one worker failure is represented as a partial result, not silently treated as success;
- final fan-in waits for the declared worker policy;
- late result from an old worker cannot overwrite a newer root turn.

### 6.4 Worker prompt/tool boundary

The worker prompt must be selected by the active mode:

    Legacy console / Electron Hub OFF:
        BackendOS/provider system contract
        current BackendOS native tool contract
        current task and worker handoff/result protocol

    Electron ChatGPT Hub ON:
        BackendOS/provider system contract
        allowed client system/developer instructions
        request-scoped client tool schemas
        current task and worker handoff/result protocol

In both modes the worker does not receive:

    ChatGPT Hub control tools
    global scheduler authority
    other worker private state
    raw credentials
    unscoped filesystem/network authority

The existing build_tool_guidance(..., include_swarm_tools=False, include_qa_checkpoint=False) boundary is the starting point. Validate actual downstream output; prompt construction alone does not prove tool behavior.

## 7. MCP contract for the ChatGPT Hub

The public BackendOS MCP surface for the ChatGPT Hub contains exactly two
control tools:

    launch_as_worker
    close_worker

These tools are exposed only through the active root's connector profile.
The BackendOS Hub profile is used by the client-harness entrypoint. A
Codex-app profile is used only by a root that was opened by the Codex app.
The existing Codex Native2/custom connector is never a global fallback for
client-harness requests.

launch_as_worker is the Hub's active delegation operation. It creates a
WorkerLease and, through the broker, resolves to the structured worker result
for that logical call. The client tool loop may suspend/resume internally, but
the Hub does not receive separate public wait_for_worker or
get_worker_result tools.

close_worker is the preferred public lifecycle operation. It requests closure
of an active worker lease and its provider surface. A lower-level cancel signal
may exist inside the broker/BackendOS recovery contract, but cancel_worker is
not a third public MCP control tool.

The MCP tools do not directly expose arbitrary client tools as an MCP catalog:

    ChatGPT MCP call
        -> BackendOS creates WorkerLease
        -> in ChatGPT Hub mode the worker uses request-scoped client tool contract
        -> in legacy/Hub-OFF mode the existing BackendOS native tool contract remains unchanged
        -> client-owned tool call returns through the root gate
        -> broker resumes the worker
        -> worker result returns from launch_as_worker
        -> ChatGPT continues

The broker must reject a call whose connector profile, gate_id, or owner_type
does not match the active RootInteractionSession. It must never push a
client-harness request into a closed Codex app or push a Codex-app result into
an unrelated client-harness conversation.

The implementation must verify how the upstream MCP transport holds a
long-running launch_as_worker call. If the remote transport cannot hold the
call open, the broker must use its internal persisted state/continuation
mechanism; do not add wait_for_worker or get_worker_result merely to hide an
unverified timeout assumption.

## 8. State machine

### Root session

    created
    -> hub_running
    -> worker_running
    -> waiting_client_tool
    -> worker_resuming
    -> worker_completed
    -> hub_resuming
    -> final_response
    -> completed

Failure transitions:

    any active state
    -> cancelled
    -> failed
    -> recovered

### Worker tool call

    worker_running
    -> tool_call_emitted
    -> tool_call_persisted
    -> client_tool_call_returned
    -> waiting_client_tool_result
    -> tool_result_received
    -> tool_result_validated
    -> worker_resumed
    -> worker_running

Required failure tests:

- duplicate tool result;
- wrong call_id;
- wrong root session;
- stale worker result;
- worker restart while waiting;
- client continuation after broker restart;
- cancellation while client tool is pending;
- one of two workers fails while the other continues;
- timeout after tool side effect but before continuation;
- duplicate ChatGPT MCP launch/close call;
- root completion before all child leases settle.

## 9. Implementation phases for Agent 3

### Phase G0: inventory and baseline

Deliver:

- owner map for BackendOS/Electron/Extension/upstream;
- dirty-worktree inventory;
- the Section 2.3 cross-repo audit table updated with actual source symbols,
  commit provenance, and `VERIFIED`/`NOT VERIFIED` status;
- exact source trace for hijacked_sessions, external_parent_tabs, external_results, set_as_hub, launch_as_worker, swarmExternalHarvest, build_tool_guidance, and provider stream output;
- a producer-to-consumer field map for root_id, lease_id, job_id, provider
  identity, owner/gate/connector identity, tool_call_id, tool result error
  state, conversation/turn identity, and terminal/cancellation state;
- an explicit list of runtime modules that import the new behavior layer and
  the modules that do not; a contract test for an unimported module is not
  runtime evidence;
- baseline tests and known failures;
- no production changes.

Gate: do not implement until current single-worker routing and
client-delegation text path are documented, the four mode matrix is mapped to
real route/settings gates, and the Agent 3 baseline/checkpoint can be
reproduced independently in all affected repositories.

### Phase G1: canonical envelope and session model

Implement the smallest stable contracts for:

- RootInteractionSession;
- WorkerLease;
- ToolCallEnvelope;
- ToolResultEnvelope;
- InteractionOwner;
- DelegationBroker interface.

Rules:

- no provider-specific branches in the canonical envelope;
- no raw prompt/secret logging;
- no global mutable map without ownership/lifecycle/persistence analysis;
- preserve compatibility with existing single-worker state;
- add migration/rollback behavior for old persisted state.

Tests:

- serialization/deserialization;
- duplicate/idempotent result;
- stale call rejection;
- wrong-owner rejection;
- restart/recovery fixture.

### Phase G2: single worker, client-owned tool loop

Implement one provider first, preferably a controlled Electron fixture:

    client harness
    -> ChatGPT/Hub delegation fixture
    -> one worker
    -> worker emits client tool call
    -> OpenAI tool_calls to harness
    -> role=tool continuation
    -> worker resumes
    -> worker result returns to Hub
    -> final response

Assert the downstream client-visible tool_calls, continuation request, worker resumption, and final response. Do not use a fake final text marker as the only assertion.

This phase is for ChatGPT Hub ON only. The default console/Extension path must
continue using the existing BackendOS native tool behavior. For DeepSeek/Gemini
worker output, use the existing profile-aware parser contract and prefer
Unicode Frame v4 when the current profile registry and provider fixture
support it. Do not replace a profile-aware frame with a generic text marker.

### Phase G3: Gemini + DeepSeek fan-out

Add two independent worker leases under one root session.

Required evidence:

- both workers active at once;
- distinct job IDs and call IDs;
- both can request the same client tool without collision;
- one can complete while the other waits;
- root cancellation cancels both;
- final fan-in is deterministic;
- late result is rejected or quarantined.

### Phase G4: Codex app gate adapter

Add the second InteractionOwner without changing upstream:

- client harness OpenAI gate;
- Codex/Responses/native gate.

Only the gate adapter knows wire shape. The broker and worker session model remain provider/entrypoint agnostic.

### Phase G5: ChatGPT Electron Hub integration

Integrate the broker with ChatGPT Electron behavior:

- ChatGPT remains reasoning Hub;
- BackendOS MCP remains the control plane;
- connector identity is configuration;
- no hard-coded Codex Native2;
- Full/native connector lifecycle is explicit;
- browser-only response mode remains available;
- worker tool schemas are not silently converted into arbitrary native MCP registrations;
- CodexChatGPTSurface must not finalize a function call as :::tool text when the canonical path requires a structured gate/broker event.
- the behavior layer is unreachable when chatgpt_hub_enabled=false;
- enabling the Hub option does not silently enable Electron transport;
- launch_as_worker and close_worker are the only public MCP control tools.
- the default console/Extension path keeps the existing BackendOS native tool behavior;
- the Hub path uses the configured appName and reports connector-name mismatch;
- no new per-worker capability/approval policy is invented in this phase; current console policy is preserved.
- the Hub returns worker results through the active upstream-compatible Hub return path;
- Hub turn 2 + N follows the selected upstream-compatible retained/new-surface policy;
- a worker result alone does not invent a second Electron-only tab policy;
- compaction/new-tab decisions use explicit upstream/BackendOS triggers and preserve root/broker state;
- Codex-app retained-conversation/compaction behavior remains an owner-scoped upstream profile.

Cross-repo implementation gate for G5:

    mcp_executor launch_as_worker
      must reach real provider provisioning/enqueue, not only create a lease;
    mcp_executor close_worker
      must reach provider cancellation/retirement/cleanup, not only set state;
    BackendOS broker IDs
      must be the same IDs observed by Electron ProviderWorker and persisted
      stream/result artifacts;
    Electron behavior modules
      must be imported by the production main/provider/surface path, or the
      feature is not wired;
    ChatGPT surface
      must preserve structured function-call identity and continuation state;
    PromptBuilder continuation
      must preserve all pending tool calls and `is_error`, not only the final
      `role=tool` message;
    Hub toggle
      must gate route behavior at runtime and remain OFF-safe after reload,
      restart, and legacy Extension fallback;
    owner/gate resolution
      must be checked before MCP tool exposure, launch, close, result return,
      and connector/tab rotation.

Do not close G5 because the dashboard renders a ready card or because the
broker contract tests pass. G5 is complete only after one live trace proves
`launch -> provider task -> stream -> worker tool_call -> client role=tool ->
exact worker resume -> Hub return`, and the corresponding negative/rollback
trace proves Electron OFF and Hub OFF preserve the legacy path.

### Phase G6: dashboard capability state

Expose separate states:

    Electron route: extension/electron/off
    ChatGPT Hub behavior: disabled/enabled/requires_electron
    Active interaction owner: none/client_harness/codex_app
    Connector profile: backendos_hub/codex_app_custom
    Connector name match: matched/mismatched/not_checked
    Owner gate: closed/open/ready
    ChatGPT response plane: ready/unavailable
    BackendOS MCP host: ready/unavailable
    MCP tunnel: ready/unavailable
    ChatGPT connector: attached/not attached
    Gemini worker: ready/auth_required/quarantined
    DeepSeek worker: ready/auth_required/quarantined
    Client tool gate: connected/waiting/unsupported

Do not claim external action readiness from a runtime key or process liveness check alone.

### Phase G7: live verification and handoff

Run the matrix in Section 10. Record command, config provenance, process IDs, task/run IDs, markers, artifact paths, exit codes, and cleanup status.

Do not mark complete while a required live cell is NOT VERIFIED, BLOCKED, or NOT RUN.

## 10. Acceptance matrix

### A. Ownership

| Criterion | Required evidence |
|---|---|
| Electron is not a second Swarm scheduler | source owner map plus runtime state trace |
| BackendOS remains authoritative for task/stream/result | cross-layer trace to persisted artifact and client response |
| Upstream source is unchanged | source hash/diff check |
| Extension normal path remains intact | existing Extension regression suite plus route-off test |
| ChatGPT Hub option defaults OFF | settings normalization, UI hydration, and negative route test |
| Electron OFF preserves the legacy console path | BackendOS + Extension runtime test with Hub option ignored/reported as requires_electron |
| Electron ON + Hub OFF preserves current Electron behavior | negative delegation test; no new MCP worker fan-out |
| Electron ON + Hub ON activates the new behavior layer | positive dashboard/routing/Hub capability test |
| Legacy console/Hub OFF keeps native BackendOS worker tools | route-mode prompt/schema assertion |
| Hub ON switches only the Electron behavior layer to client-owned worker tools | positive Hub prompt/schema assertion |
| Cross-repo baseline is reproducible | per-repo HEAD/branch/dirty manifest plus scoped checkpoint commits |
| New behavior diff is isolated from migration baseline | PRE_CHECKPOINT_HEAD..MIGRATION_BASELINE and MIGRATION_BASELINE..AGENT3_BRANCH comparisons |
| Cross-repo fields are preserved end-to-end | producer/serializer/schema/persistence/consumer test pair |
| Rollback preserves legacy console | route-off/Extension regression after behavior-layer shutdown |
| MCP launch reaches a real worker boundary | live MCP request correlated to provider tab/worker, job, stream, and terminal result; lease creation alone is insufficient |
| MCP close reaches real lifecycle cleanup | close request correlated to provider cancellation/retirement, stream terminal state, lease state, and no orphan worker/tab |
| MCP schema and executor use the same fields | exact JSON-RPC `tools/call` payload generated from `tools/list` succeeds for launch and close; no undeclared `lease_id`/`provider`/`job_id` dependency and no ignored `tab_id`/`close_after_harvest` |
| Electron behavior code is production-wired | import/call trace from `main.js`/provider/surface to behavior module plus live runtime marker |
| Hub toggle is an actual runtime gate | OFF/ON matrix after reload/restart, including Electron OFF legacy route and Hub OFF native tool behavior |
| Owner/gate/connector fields survive every hop | sanitized field-preservation trace and wrong-owner negative test across BackendOS, MCP, Electron, and provider |
| One continuation can carry all pending tool results | parallel/multiple `role=tool` request preserves every call ID, result, and error flag before exact worker resume |
| Call IDs remain isolated across roots | collision test proves a call from root B cannot overwrite or settle root A's worker call |
| Duplicate results preserve ownership/error semantics | same-result retry is idempotent only after identity validation; conflicting root/worker/source is rejected |
| Pending tool calls cannot disappear at terminal harvest/close | pending-call state, cancellation reason, provider terminal state, and client-visible error are all correlated |
| Legacy hijack compatibility is fenced | cancel/restart/late-result tests prove no stale `hijacked_sessions` tuple can route work to a retired worker |
| Broker restart/recovery is authoritative | crash/reload fixture includes persistence version, corruption behavior, provider reconciliation, and cleanup outcome |
| ChatGPT structured function call is not downgraded to canonical text | Responses/output-item to broker/client continuation assertion with no `:::tool`-only success path |

### B. Client-owned tool loop

| Criterion | Required evidence |
|---|---|
| Worker receives client tool schema via system prompt | sanitized prompt trace showing declared schema |
| Worker does not receive BackendOS control tools by default | prompt/schema assertion |
| Worker tool call reaches client as OpenAI tool_calls | actual streamed SSE assertion |
| Client sends normal role=tool continuation | captured second request with matching call ID |
| BackendOS resumes exact worker | worker/job/session correlation assertion |
| Final result reaches Hub and client | final SSE/JSON plus persisted stream |
| Worker output uses the selected profile-aware grammar | profile ID and downstream parser assertion; prefer Unicode Frame v4 where supported |

### C. Multi-worker

| Criterion | Required evidence |
|---|---|
| Gemini and DeepSeek run concurrently | two active worker leases under one root |
| Call IDs do not collide | envelope and continuation assertions |
| Results route to correct worker | wrong-route negative test |
| One worker failure does not erase the other | partial-result fixture |
| Cancellation cascades | no orphan worker/task/stream |
| Restart recovery preserves pending calls | persisted state replay |

### D. Entrypoints

| Criterion | Required evidence |
|---|---|
| Client harness entry works | OpenAI v1 multi-turn tool loop |
| Codex app entry uses the same broker model | gate adapter contract/integration test |
| Broker is not hard-coded to Codex | provider/owner-neutral source test |
| App/connector identity is configurable | dashboard setting, persisted value, and ChatGPT Web connector-name match test |
| Public Hub MCP surface has exactly two controls | MCP tools/list assertion: launch_as_worker and close_worker only |
| Existing console capability/approval behavior is preserved | legacy route regression with unchanged tool policy |
| Client harness does not route through Codex app MCP | closed-Codex negative test with owner/profile mismatch |
| Codex app does not receive unsolicited client-harness work | no-active-Codex-root negative test |
| Agent 3 changes are staged only from authorized scope | staged-file allowlist and no secret/runtime artifact audit |
| Codex app retains upstream turn/compaction contract | upstream profile test with conversationKey/reused/retain/compaction markers |
| Hub turn 1 can attach connector and delegate | live connector-selection plus launch_as_worker correlation |
| Hub worker result returns through the active Hub path | fresh hub-ret stream, exactly-once result injection, no duplicate old-tool replay |
| Hub turn 2 + N follows the selected upstream-compatible policy | consecutive-turn test recording reused/new surface and retained state |
| Hub compaction/new-tab is reasoned and profile-aware | threshold/pressure/recovery test with state transfer and old-tab fence |

### E. Failure semantics

Test:

- wrong call_id;
- duplicate continuation;
- stale worker event;
- provider renderer loss;
- MCP unavailable;
- tunnel unavailable;
- client harness does not support tool continuation;
- client disconnect;
- backend restart with pending worker;
- one worker timeout;
- one worker result after root cancellation;
- tool result after a newer root turn.
- connector profile/owner mismatch;
- client-harness request while Codex app root is closed;
- Codex-app request without an active Codex gate.
- worker result injected into a stale/retired Hub tab;
- replacement Hub tab activated before old-tab retirement;
- compaction during a pending worker/tool call;
- duplicate hub-ret stream after a worker harvest.
- stream=false launch_as_worker compatibility remains explicit; current harness stream=true is not evidence for non-stream parity.

Each cell is marked COVERED, NOT COVERED, BLOCKED, or NOT APPLICABLE.

## 11. Verification and evidence

After inspecting scripts and dependencies, run the existing offline baseline:

    cd C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron
    npm run check
    npm run test:contract

    cd C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated
    .\.venv\Scripts\python.exe -m pytest -q tests/test_native_stream_orchestrator.py tests/test_electron_provider_host_routing.py
    git diff --check

Add focused tests before live runtime:

    single-worker client-owned tool loop
    two-worker fan-out/fan-in
    wrong call_id rejection
    duplicate tool result idempotency
    restart recovery
    client owner versus Codex owner gate selection
    ChatGPT Hub option OFF/ON matrix
    Electron OFF legacy Extension matrix
    public MCP tools/list contains exactly launch_as_worker and close_worker
    MCP launch/close cross the real BackendOS-to-provider boundary
    Electron behavior module import/wiring and runtime gate marker
    Electron OFF, Hub OFF, Hub ON client-harness, and Hub ON Codex-app matrix
    owner/gate/connector mismatch and closed-Codex negative paths
    multiple pending role=tool results including is_error preservation
    structured ChatGPT function-call continuation without text-only downgrade

Live evidence must include:

- exact BackendOS/Electron/upstream config provenance;
- process/port/run IDs;
- root session ID;
- worker job IDs;
- call IDs;
- public response status and terminal [DONE] where applicable;
- persisted stream/result artifact summary;
- worker idle/cleanup state;
- no raw secrets, cookies, raw prompts, or full tool arguments.

Do not call a fixture PASS equivalent to live provider behavior.

## 12. Explicit non-goals and forbidden shortcuts

Do not:

- modify third_party/codex-chatgpt-web;
- hard-code Codex Native2 into generic BackendOS/Electron behavior;
- create a second MCP server inside Electron;
- create a second Swarm scheduler in Electron;
- expose wait_for_worker or get_worker_result as public ChatGPT MCP controls;
- make hijacked_sessions[hub] = (worker, job) the final multi-worker design;
- execute client-owned tools silently in BackendOS;
- turn worker tool calls into plain text as the canonical state;
- send raw client tool schemas to ChatGPT native MCP without explicit policy;
- expose raw secrets or raw prompt/response bodies in diagnostics;
- treat process liveness as connector/task success;
- silently fall back to another provider or worker after an ambiguous side effect;
- mark a worker result complete before all required tool results are correlated;
- claim multi-worker support from a single-worker test.

## 13. Required handoff from Agent 3

Return:

1. changed files and ownership rationale;
2. canonical contract/schema diff;
3. state-machine transitions;
4. compatibility/migration behavior for existing single-worker hijack state;
5. offline test results;
6. live test matrix with VERIFIED/NOT VERIFIED/BLOCKED/NOT RUN;
7. exact unresolved risks;
8. cleanup/process status;
9. commit/push state;
10. rollback instructions.
11. per-repository baseline manifest and checkpoint commit IDs;
12. exact diff commands used to separate migration baseline from Agent 3 work;
13. staged-file audit proving no unrelated/secret/runtime artifact was committed.

The final report must explicitly answer:

    Can client harness remain unaware of worker origin?
    Can one root run use Gemini and DeepSeek concurrently?
    Can a worker call a client-owned tool and resume after role=tool?
    Can the same broker serve client harness and Codex app entrypoints?
    Is ChatGPT Hub behavior disabled by default and opt-in from the dashboard?
    Does Electron OFF preserve the BackendOS + Chrome Extension console path?
    Does MCP expose only launch_as_worker and close_worker?
    Does Hub OFF preserve native BackendOS tool behavior?
    Does the dashboard appName match the ChatGPT Web connector identity?
    Does the Hub worker path prefer the selected profile-aware Unicode Frame v4 parser for worker output?
    Does a client-harness root avoid Codex Native2 when the Codex app is closed?
    Does a Codex-app root require its own opened gate before accepting work?
    Does Codex app preserve upstream retained-conversation/compaction behavior?
    Does ChatGPT Hub follow the selected upstream-compatible turn policy after a worker result?
    Does Hub avoid inventing a new tab solely because a worker result arrived?
    Is upstream codex-chatgpt-web unchanged?
    Does any generic path still depend on hard-coded Codex Native2?

## 14. Definition of done

This plan is implemented only when all of the following are directly evidenced:

    client harness -> ChatGPT Hub -> worker
    worker -> client-owned tool_call
    client harness -> role=tool continuation
    BackendOS -> exact worker resume
    Gemini + DeepSeek concurrent fan-out
    worker results -> ChatGPT Hub fan-in
    final response -> original client owner
    Codex app gate uses the same generic broker
    ChatGPT Hub is opt-in and OFF preserves the legacy Extension route
    public MCP control surface contains only launch_as_worker and close_worker
    legacy console/Hub OFF preserves native BackendOS tool behavior
    dashboard appName is synchronized with ChatGPT Web connector identity
    owner-scoped connector/gate isolation prevents cross-owner reverse push
    Codex-app upstream turn policy and ChatGPT-Hub turn policy remain separate
    Hub worker results resume the active Hub owner before any optional rotation
    context rotation transfers broker/tool state before retiring the old tab
    upstream source unchanged
    no hard-coded Codex Native2 in generic behavior

Until then the status is PARTIAL and missing cells remain visible.
