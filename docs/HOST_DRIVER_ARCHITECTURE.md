# Host Driver Architecture — Current Authoritative Boundary

**Status:** CURRENT / AUTHORITATIVE implementation boundary as of 2026-11-01; focused base-parity contracts are **VERIFIED**
**Scope:** BackendOS provider-host routing and physical lifecycle for the stable Chrome/Edge Extension path and the optional Electron Provider Host.

> **Parity correction (2026-11-01):** A fresh audit against base
> `7e53120f6e52be8fa840febca17c8c01d59f084d` found two real policy leaks:
> ChatGPT Hub continuation could activate before the effective host route was
> known, and `ExtensionHostDriver` contained an Electron-only ChatGPT provider
> restriction. Both have been removed/gated. Extension discovery now also
> excludes explicit Electron registrations while preserving all legacy kinds.
> See
> [`BASE_7E53120F_CONSOLE_EXTENSION_ELECTRON_ISOLATION_AUDIT_2026-11-01.md`](BASE_7E53120F_CONSOLE_EXTENSION_ELECTRON_ISOLATION_AUDIT_2026-11-01.md).
> Focused resolver/recovery/context-rotation/Hub/MCP tests now verify the local
> contract. Real-account provider E2E is a separate verification layer.

For the current behavior-by-behavior comparison between the two lanes, including
route precedence, registration ownership, provisioning, cancellation/reset,
retirement, context rotation, stale cleanup and Electron UI lifecycle, see
[`CONSOLE_EXTENSION_VS_ELECTRON_BEHAVIOR.md`](CONSOLE_EXTENSION_VS_ELECTRON_BEHAVIOR.md).

For the deeper boundary between provider-output parsing, MCP/OpenAI conversion,
ChatGPT structured tool calls, model discovery and vendored browser control, see
[`TOOL_CALL_AND_CHATGPT_PROVIDER_OWNERSHIP_ARCHITECTURE.md`](TOOL_CALL_AND_CHATGPT_PROVIDER_OWNERSHIP_ARCHITECTURE.md).

> **Precedence rule:** when an older migration plan, audit report, implementation
> note, or handover conflicts with this document, use this document together
> with the current source and tests. Historical documents remain evidence of
> earlier states; they are not instructions to move host-specific behavior back
> into shared BackendOS core.

> **ChatGPT runtime precedence (2026-10-31):** Electron now consumes the
> self-contained vendored `codex-chatgpt-web` `6.1.17` tree at
> `external_electron/third_party/codex-chatgpt-web/6.1.17/full`, pinned by
> `provenance.json` to tag `v6.1.17` / commit
> `860fa576eb47d9e20d7d8289235bfea94392d2fd`. No external upstream checkout is
> required for normal development or runtime. See
> [`CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md`](CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md)
> for provenance, compatibility seams, verification, and rollback rules.

## 1. Architectural invariant

BackendOS has one shared data plane and two physical host drivers.

```text
OpenAI / MCP / internal caller
        |
        v
shared BackendOS pipeline
  PromptBuilder / KernelDispatcher / SwarmEngine / StreamOrchestrator
        |
        | host route + physical lifecycle only
        v
BaseProviderHostDriver
        |
        +-------------------------+
        |                         |
        v                         v
ExtensionHostDriver        ElectronHostDriver
legacy Extension path      managed Electron path
```

The split is deliberately **not** two copies of BackendOS. Queue ownership,
task persistence, idempotency, stream state, and task correlation stay shared.
Only host-specific route policy and physical browser/worker lifecycle belong in
the drivers.

## 2. Ownership table

| Boundary | Authoritative owner | Rules |
|---|---|---|
| Queue, pending task state, persistence, idempotency | `SwarmEngine` | Single source of truth for both host lanes. Do not duplicate in a driver. |
| Shared enqueue boundary and enqueue metadata | `KernelDispatcher` | Host-neutral. Fields such as tools, grammar metadata and `is_new_tab` must survive this shared boundary. |
| Prompt/client instruction policy | `PromptBuilder` and behavior layer | Host-neutral. Electron Hub continuation is applied only after effective route resolution and only on the Electron lane. |
| New independent host selection | `bridge_core.hosts.get_host_driver_for_settings()` | Uses normalized settings; Electron OFF resolves Extension without importing the Electron driver. |
| Existing concrete tab ownership | persisted `SwarmTab.registration_kind` | Existing work stays on its physical owner even if runtime settings later change. |
| Legacy Extension route policy | `ExtensionHostDriver` | Manual Client priority, generic idle worker, quarantine handling, auto-provision, historical `openai_bridge.cached_tab_id`. |
| Extension physical lifecycle | `ExtensionHostDriver` | Extension SSE provisioning and durable `RETIRE` delivery. |
| Electron route policy | `ElectronHostDriver` | Only `registration_kind=electron`, exact provider match, idle/current-task checks, private provider-scoped route cache. |
| Electron physical lifecycle | `ElectronHostDriver` + sibling `external_electron` host | Authenticated loopback provision/cancel/reset/retire/models controls. |
| Browser/CDP/provider DOM execution | sibling `external_electron` | Electron-specific browser process, profile, surface, CDP and provider adapter behavior. |

`backend_os_supervisor.py` may own Electron process supervision/configuration.
The standard launchers expose Electron runtime eligibility through
`BACKENDOS_ELECTRON_AUTO_START`. An explicit opt-out (`0`) is a hard gate for
new Electron routes, so stale persisted settings cannot select a host that this
launch intentionally did not start. When Electron is eligible,
`bridge_settings.json` still owns route selection. Existing concrete tabs keep
their persisted physical owner.

## 3. Route decision matrix

| Situation | Route source | Required behavior |
|---|---|---|
| New independent request with no concrete owned tab | launcher runtime gate + current normalized settings | `BACKENDOS_ELECTRON_AUTO_START=0` from the standard launcher forces Extension before Electron import/discovery. Otherwise `electron_browser_host_enabled=false` forces Extension; if enabled, `electron_provider_mode` selects the configured host lane. |
| Explicit or previously registered tab | persisted `registration_kind` | Existing tab owner wins over current settings. A toggle must not migrate live work. |
| Context-rotation replacement / recovery | owner of the failed/parent tab | Replacement stays inside the same physical host unless a higher-level explicit migration contract is added later. |
| QA/child work derived from a concrete tab | parent/target tab owner | Do not re-resolve from global settings after ownership is known. |
| Close/retire/reset/cancel/models for a concrete tab | target tab owner | Dispatch lifecycle through the owning driver. |
| Direct API QA path that does not require browser work | direct QA path | Return before browser host/base URL/provisioning logic. |

The compatibility helper `openai_bridge.get_target_tab_id()` may remain as an
API seam, but host policy belongs in the HostDriver layer. New code must not
reintroduce Electron-vs-Extension branching into `openai_bridge.py`,
`PromptBuilder`, `KernelDispatcher`, or `SwarmEngine` when a driver boundary
already exists.

## 4. Lifecycle contracts

### Extension lane

- Provisioning uses the historical Extension SSE contract
  `/swarm/tabs/provision`.
- Retirement uses the durable BackendOS `RETIRE` command path.
- Legacy manual Client → idle worker → auto-provision precedence is preserved.
- `openai_bridge.cached_tab_id` is historical Extension state and must never be
  populated by an Electron worker.

### Electron lane

Electron lifecycle is an authenticated loopback control API owned by the
sibling `external_electron` runtime. BackendOS access to that transport belongs
in `ElectronHostDriver`.

```text
POST /v1/lifecycle/workers/provision
POST /v1/lifecycle/workers/{tab_id}/cancel
POST /v1/lifecycle/workers/{tab_id}/reset
POST /v1/lifecycle/workers/{tab_id}/retire
GET  /v1/lifecycle/workers/{tab_id}/models
```

The host URL must remain loopback and the lifecycle token remains environment
owned. Electron lifecycle must fail closed; it must not silently fall back to
Extension provisioning or retirement.

## 5. Cache isolation

- Extension route cache: historical `openai_bridge.cached_tab_id`.
- Electron route cache: private `_ELECTRON_ROUTE_CACHE` inside
  `bridge_core/hosts/electron_driver.py`.
- A cache entry is only an optimistic routing hint. Persisted Swarm
  registration remains the authoritative physical owner.
- Route invalidation/replacement must update only the cache belonging to that
  host lane.

## 6. Anti-drift rules for future changes

1. Do not add host-specific `if electron` policy to `SwarmEngine` or
   `KernelDispatcher`; keep their data-plane responsibilities shared.
2. Do not move shared queue/persistence/idempotency into separate Extension and
   Electron implementations.
3. Do not use current runtime settings to reroute a tab that already has a
   persisted owner.
4. Do not let Extension fallback mask an Electron lifecycle or routing failure.
5. Do not let Electron workers enter the historical Extension route cache.
6. Do not import Electron driver/runtime modules when Electron is disabled.
7. Host-specific behavior changes go to the matching driver/host repository;
   shared data-plane changes require regression coverage for both lanes.
8. `external_electron/third_party/**` and the upstream `codex-chatgpt-web`
   checkout remain vendor/upstream boundaries and must not be patched to make a
   BackendOS integration test pass.
9. Electron Gemini/DeepSeek provider scripts are runtime assets owned by the
   Electron repository. They are pinned under
   `external_electron/runtime_assets/providers/<snapshot>/`; normal Electron
   startup must not resolve or read the live `Chrome_Extension` checkout.
   Updating those scripts is an explicit cross-repo sync operation followed by
   Electron contract/provenance verification.

## 7. Verification snapshot

The 2026-11-01 base-isolation correction adds the following current evidence:

- Host/Hub/route regression: **50 passed**.
- Host + Hub + manual route + stream retry matrix: **74 passed** with two
  pre-existing Pydantic deprecation warnings.
- Legacy `openai_bridge` compatibility + context rotation: **43 passed**.
- Python compile for touched modules/tests: **PASS**.
- BackendOS `git diff --check`: **PASS**.

These are the authoritative local parity checks for the current HostDriver
boundary. The older verification snapshot below remains useful historical
cross-repo evidence but should not be substituted for these base-relative
checks.

The host-boundary closure was re-verified on the current 2026-10-31 source
after the continuation fail-closed hardening with:

- Targeted HostDriver/QA/continuation suite: **60 passed**.
- Relevant broader BackendOS behavior matrix: **107 passed**.
- Electron syntax/contract: `npm run check` **PASS**;
  `npm run test:contract` **57/57 passed**;
  `node --test tests/behavior-contracts.test.js` **7/7 passed**.
- Cross-repo controlled fixtures: provider fixture, BackendOS endpoint fixture,
  and public `/v1/chat/completions` fixture **PASS** for the exercised cells.
- `git diff --check` on BackendOS and Electron: **PASS** at that verification
  point.
- Historical scoped parity checks against `6.1.13` are retained only as prior
  evidence. The current `6.1.17` vendor was rebuilt from committed tag
  `v6.1.17`; canonical source parity is **349/349 tracked files matched** with
  `MISSING=0` and `MISMATCH=0`. The historical hidden `6.1.13` launcher patches
  were not propagated into the clean `6.1.17` vendor. See the upstream sync
  audit for the exact build/provenance boundary.

The project-wide `tools/check_project_architecture.py` governance check is not
green because of unrelated pre-existing UI-engine governance findings (missing
standalone UI rule/playbook copies, private UI-runtime imports, and UI error
schema/suggested-next synchronization failures). Those findings are outside the
HostDriver scope, so this document must not be read as a whole-repository
governance-clean claim.

These results prove the tested local contracts, not a real-account provider
session. Authenticated browser/provider E2E against live ChatGPT/Gemini/DeepSeek
accounts remains **NOT RUN** unless a later report records that exact evidence.

## 8. Change rule

Before changing routing or lifecycle, identify whether the requested behavior is
shared data-plane behavior or physical-host behavior. If it is physical-host
behavior, edit the owning HostDriver (and the sibling Electron runtime when
required). If it is shared data-plane behavior, keep one implementation and run
both Extension and Electron lane regression coverage. Do not solve a lane bug by
forking the shared state machine.
