# Console/Extension vs Electron — Authoritative Behavior Comparison

**Status:** CURRENT / AUTHORITATIVE behavior map as of 2026-11-01; focused implementation parity is **VERIFIED**
**Scope:** Differences between the stable BackendOS Console + Chrome/Edge Extension lane and the optional managed Electron Provider Host lane.
**Architecture boundary:** See [`HOST_DRIVER_ARCHITECTURE.md`](HOST_DRIVER_ARCHITECTURE.md).

> **Implementation correction (2026-11-01):** The base-relative audit found
> concrete cross-lane leaks and they have been corrected. ChatGPT Hub behavior
> is now gated by the effective Electron route; the Extension resolver no
> longer contains Electron-only ChatGPT policy; Extension discovery excludes
> explicit Electron workers; and the default MCP Hub surface is route-gated.
> Focused source/tests now verify the behavior map below. Live browser/provider
> E2E remains a separate evidence layer. Details are in
> [`BASE_7E53120F_CONSOLE_EXTENSION_ELECTRON_ISOLATION_AUDIT_2026-11-01.md`](BASE_7E53120F_CONSOLE_EXTENSION_ELECTRON_ISOLATION_AUDIT_2026-11-01.md).

> This document compares observable behavior and ownership. It does **not**
> define a second BackendOS implementation. `PromptBuilder`, `KernelDispatcher`,
> `SwarmEngine`, stream artifacts, job correlation, persistence and idempotency
> remain one shared data plane for both lanes.

## 1. Terminology

In this document:

- **Console/Extension lane** means the normal BackendOS flow whose physical
  browser tabs are owned by the Chrome/Edge Extension. It includes historical
  `client`, `worker`, `hub`, and legacy registrations.
- **Electron lane** means tabs registered with
  `registration_kind="electron"` and physically owned by the sibling
  `external_electron` runtime.
- **Host selection** chooses a lane for new work.
- **Tab ownership** is the persisted physical owner of an already registered
  tab. Once a concrete tab exists, ownership takes precedence over current
  feature-toggle settings.

## 2. Executive comparison

| Behavior | Console/Extension | Electron | Shared invariant |
|---|---|---|---|
| Runtime eligibility | Always available with the normal BackendOS + Extension runtime | Optional; standard launcher requires `BACKENDOS_ELECTRON_AUTO_START=1` before settings can select Electron | Runtime eligibility is separate from persisted route settings |
| Registration ownership | Every historical registration kind except `electron` | Only `registration_kind=electron` | `SwarmTab.registration_kind` is authoritative for an existing tab |
| New-route precedence | Cached Extension route → manual Client → idle bridge worker → auto-provision | Provider-scoped cache → idle Electron worker for exact provider | No cross-lane fallback after a lane has been selected |
| Route cache | Historical `openai_bridge.cached_tab_id` | Private `_ELECTRON_ROUTE_CACHE[provider]` | Cache is only a hint; registry ownership remains authoritative |
| Provisioning | Extension SSE `/swarm/tabs/provision`; caller cannot assign tab ID | Authenticated loopback `POST /v1/lifecycle/workers/provision`; host may allocate or accept a spawned tab ID | Provisioning is physical-host behavior, not queue ownership |
| Tab IDs | Native browser tab IDs | Default provider tabs `910001`/`910002`/`910003`; spawned workers must be `> 910010` | Numeric ID alone does not determine ownership; `registration_kind` does |
| Task queue | Shared `SwarmEngine.pending_injections` / external enqueue | Same | One queue/persistence/idempotency owner |
| Worker heartbeat | Extension background heartbeats registered tabs | `ProviderWorker` heartbeats each managed worker | BackendOS stale-tab reaper is shared |
| Task acquisition | Extension background polls pending tasks and dispatches to content/provider modules | `ProviderWorker.pollTask()` polls the same BackendOS pending-task surface | BackendOS owns task state; host owns browser execution |
| Stream/result return | Extension stream relay / harvest paths | Electron appends stream events and calls stream completion | Consumer-visible stream state stays in shared BackendOS artifacts |
| Cancel | No normalized HostDriver cancel contract today | Explicit lifecycle cancel; exact active `task_id` required | Do not invent parity by bypassing host ownership |
| Reset | No normalized HostDriver reset contract today | Default Electron provider tabs reset in place; spawned tabs reject reset | Reset semantics are host-specific |
| Retire | Durable BackendOS `RETIRE` command delivered through provisioning SSE | Default tab retires by reset; spawned tab stops, unregisters and disposes its view | Context rotation retires through the current tab's owner |
| Model discovery | No normalized HostDriver models contract today | Per-worker endpoint exists, but capability is provider-specific: Gemini DOM enumeration is partial and DeepSeek currently returns an empty list | Capability absence must remain visible, not silently emulated |
| Browser state | Extension/browser tab + content-script lifecycle | Explicit lease/state machine and managed `WebContentsView`/BrowserWindow lifecycle | Browser/UI mechanics stay outside shared core |
| Failure isolation | Manual Client quarantine and Extension reconnect/provision semantics | Provider lease can quarantine; renderer/surface loss fails the active task and prevents stale reuse | Do not route around a host failure by silently switching lanes |

## 3. New work: launcher and route selection

The standard launcher exports `BACKENDOS_ELECTRON_AUTO_START`. Its meaning is
runtime eligibility, not merely convenience:

```text
BACKENDOS_ELECTRON_AUTO_START=0
        |
        v
new independent request
        |
        v
ExtensionHostDriver
```

With the standard launcher, explicit `0` forces the Extension lane before the
Electron driver is imported or Electron discovery is attempted. This protects
the normal Console flow from stale persisted settings such as
`electron_browser_host_enabled=true` + `electron_provider_mode=electron` when
the Electron sidecar was intentionally not started.

When the launcher makes Electron eligible, normalized BackendOS settings still
select the new-work lane:

```text
electron_browser_host_enabled=false  -> extension
electron_browser_host_enabled=true
  + electron_provider_mode=extension -> extension
  + electron_provider_mode=electron  -> electron
```

The Electron dashboard exposes only one authoritative routing control for this
pair: **Transport mode**. Saving `Electron` writes
`electron_browser_host_enabled=true` and `electron_provider_mode=electron` as
one atomic settings patch. Saving `Extension` writes the matching
`false`/`extension` pair. BackendOS intentionally remains conservative when
reading settings: `electron_browser_host_enabled=false` still forces the
Extension lane even if an older or externally edited settings file contains a
stale `electron_provider_mode=electron`. This preserves the Console/Extension
baseline while preventing the Electron UI from creating that contradictory
state again.

`dual_shadow` is reserved and intentionally rejected; it is not a silent
dual-write or fallback mode.

For an **existing** concrete tab, this settings decision is no longer
authoritative. `get_route_mode_for_tab_or_settings()` reads the registered tab
first and maps `registration_kind=electron` to Electron; all historical kinds
map to Extension. Toggling the feature flag must therefore affect new work only,
not migrate an in-flight or persisted tab between physical hosts.

## 4. Registration and incarnation ownership

The shared registration schema accepts:

```text
client | worker | hub | electron
```

`SwarmEngine.register_tab()` persists both `registration_kind` and
`registration_id`.

- Extension owns every registration whose kind is not `electron`.
- Electron owns only registrations explicitly marked `electron`.
- Re-registering the same numeric tab without a new kind preserves the previous
  physical ownership.
- `registration_id` is an incarnation token. A delayed unregister from an old
  incarnation must not delete a newer registration that reused the same numeric
  tab ID.
- Electron uses a new registration ID for its worker instance and resets the
  per-tab prompt-contract cache if the same Electron tab ID is re-registered as
  a new incarnation.

Both lanes use the same BackendOS registration, heartbeat, pending-task and
unregister surfaces. This is shared protocol, not shared browser ownership.

## 5. Console/Extension routing behavior

`ExtensionHostDriver.resolve_target_tab()` preserves the historical routing
order:

```text
valid cached Extension route
        |
        v
registered manual Client
        |
        v
manual-Client quarantine check
        |
        v
idle bridge worker
        |
        v
auto-provision through Extension SSE (if enabled)
```

Important consequences:

1. A registered manual Client has priority over a generic idle worker.
2. The manual Client registration is singleton-oriented; a quarantined manual
   Client fails closed rather than being bypassed by another route.
3. Auto-provision is the final fallback and uses the historical Extension
   provisioning channel.
4. `openai_bridge.cached_tab_id` belongs only to this lane. An Electron worker
   must never populate it.
5. Extension provisioning does not accept a caller-assigned tab ID; Chrome owns
   the actual browser tab identity.

### Missing-target recovery

When the shared enqueue boundary receives a 404 for an Extension target,
`ExtensionHostDriver.recover_missing_target()` preserves the established
Console recovery contract:

1. invalidate the dead Extension route;
2. check whether a manual Client reconnected during the race;
3. fail closed if that Client is quarantined;
4. only then auto-provision a new Extension worker when configured.

This ordering is covered by the existing 404/quarantine regression fixtures and
must not be replaced by Electron provider lookup.

## 6. Electron routing behavior

`ElectronHostDriver.resolve_target_tab()` is provider-strict. Supported provider
identities are currently `gemini`, `deepseek`, and `chatgpt`.

The route search is:

```text
provider-scoped Electron cache
        |
        v
local SwarmEngine registry
        |
        v
/swarm/workers discovery fallback
        |
        v
503 electron_provider_unavailable
```

An Electron candidate is eligible only when all of the following are true:

- `registration_kind == "electron"`;
- provider exactly matches the requested provider;
- status is `idle`;
- no `current_task_payload` is present.

There is intentionally no fallback to a manual Client, generic Extension
worker, or another provider. `electron_provider_unavailable` is a real lane
failure, not a signal to cross the physical-host boundary.

The Electron cache is provider-scoped. Invalidating or rotating DeepSeek must
not clear or replace the cached ChatGPT/Gemini route, and it must never mutate
the historical Extension cache.

## 7. Physical provisioning and browser lifecycle

### Console/Extension

Extension provisioning is driven by the BackendOS provisioning SSE contract.
The Extension background receives a `PROVISION` event, creates a real browser
tab, reports the callback/registration, heartbeats it, polls pending work, and
later consumes durable `RETIRE` events. Pending provision/unregister correlation
is persisted so MV3 service-worker suspension or a tab closing during startup
does not silently orphan the BackendOS provision waiter.

The browser tab and content/provider scripts remain the physical execution
environment. BackendOS does not create a second lease state machine for that
tab.

### Electron

Electron provisioning is controlled through an authenticated loopback API. The
BackendOS adapter validates that the host URL is loopback and requires
`BACKENDOS_ELECTRON_HOST_TOKEN`; missing token, invalid host response or host
unavailability fails closed.

The Electron host owns default provider instances and can create additional
spawned workers. Current default IDs are:

| Provider | Default tab ID |
|---|---:|
| Gemini | `910001` |
| DeepSeek | `910002` |
| ChatGPT | `910003` |

Spawned instances use IDs greater than `910010`. The host refuses to provision
a spawned worker into the reserved default range or onto an existing worker ID.

Each managed worker has an explicit lease/state machine. It loads/probes the
provider surface, registers only after the editor is usable, transitions to
`auth_required` when login is required, polls work only while idle, and can
quarantine itself after surface/runtime failure. BackendOS still owns the job;
the Electron lease only owns browser execution for that job.

## 8. Prompt, enqueue and stream behavior: deliberately shared

The following must stay host-neutral:

```text
caller
  -> PromptBuilder
  -> KernelDispatcher
  -> SwarmEngine external enqueue / pending task
  -> physical host executes browser turn
  -> shared stream artifact / completion
  -> OpenAI/MCP/client consumer
```

`KernelDispatcher` is the enqueue authority. Host drivers deliberately do not
own a second `enqueue_task()` implementation. Enqueue metadata such as tools,
tool choice, parallel tool calls, native grammar profile and `is_new_tab` must
survive the same shared boundary for both lanes.

Electron registers managed workers with `stream_external_enabled=true` and
`include_system_prompt=true`, matching provision-like worker behavior. The
Extension lane additionally supports manual Client policy where the initial
BackendOS system prompt can be explicitly included or skipped; that manual
Client UX/policy is not an Electron routing fallback.

Electron `ProviderWorker` writes stream events through the shared BackendOS
stream append surface and then acknowledges completion. The Extension has its
own background/content-script relay/harvest mechanics, but the authoritative
consumer-visible task/stream state remains BackendOS-owned in both cases.

## 9. Cancel, reset, retire and model discovery

These operations are intentionally asymmetric today.

| Operation | Console/Extension | Electron |
|---|---|---|
| `provision_worker` | Implemented via Extension SSE | Implemented via lifecycle API |
| `cancel_task` | No normalized HostDriver implementation | Implemented; exact active `task_id` and optional provider ownership are validated |
| `reset_session` | No normalized HostDriver implementation | Implemented only for default provider instances |
| `retire_worker` | Implemented as durable BackendOS `RETIRE` + SSE delivery | Implemented; default instance resets, spawned instance stops/unregisters/disposes |
| `get_models` | No normalized HostDriver implementation | Endpoint implemented; Gemini currently enumerates model + effort menu text, while DeepSeek currently returns `[]` |

The base driver raises `HostDriverOperationUnsupported` where no cross-host
contract exists. This is intentional. A future caller must not catch that error
and silently invoke Electron code for an Extension tab (or vice versa) merely to
make both columns look symmetrical.

The live 2026-11-01 audit in
`docs/ELECTRON_LIVE_CDP_GEMINI_DEEPSEEK_AUDIT_2026-11-01.md` confirms this
asymmetry against the real Electron profile. Gemini's current menu probe also
returns thinking-effort labels as if they were models, so the presence of the
endpoint must not be described as a normalized model contract yet.

### Default Electron tab versus spawned Electron tab

Retirement is deliberately different inside the Electron lane itself:

- Default provider tab: retire means reset the session/view in place; the stable
  provider slot remains present.
- Spawned provider tab: retire means stop the worker, settle/cancel an active
  task if necessary, unregister the exact registration incarnation, dispose the
  browser surface and remove the instance.
- Resetting a spawned Electron worker is rejected; spawned workers are retired,
  not reset in place.

## 10. Context rotation and replacement

Context compaction/rotation is a cross-layer case where host ownership must be
preserved explicitly.

`StreamOrchestrator.prepare_context_rotation()` reads the current concrete tab
from `SwarmEngine`, then selects the HostDriver from that tab's persisted
`registration_kind`:

```text
current concrete tab
        |
        v
resolve current physical owner
        |
        v
same HostDriver provisions replacement
        |
        v
shared bootstrap enqueue to replacement
        |
        v
activate replacement route in that host's cache only
        |
        v
retire old tab through the same HostDriver
```

The replacement bootstrap goes through the shared enqueue contract. Physical
retirement does not: Extension uses durable `RETIRE`; Electron calls its host
lifecycle API. The bootstrap payload therefore must not grow an
Extension-specific retirement marker to control Electron lifecycle.

Worker/hub reuse follows the same rule: a concrete worker may be reused only if
the selected HostDriver confirms `owns_registered_tab()`. Cross-lane reuse is a
contract violation even when the numeric tab ID happens to be reachable.

## 11. Heartbeat, stale cleanup and stale events

Both lanes heartbeat into the same BackendOS registry. `SwarmEngine` owns the
stale-tab TTL/reaper and removes expired registrations independently of whether
Chrome/Electron performed a fast unregister.

The host-side behavior differs:

- Extension background maintains browser-tab registration/unregister state and
  retries/flushes pending unregister/provision correlation across MV3 lifecycle
  interruptions.
- Electron `ProviderWorker` keeps a registration incarnation and worker lease,
  re-registers if BackendOS reports the worker missing, and reconciles an active
  browser turn against BackendOS job state. If BackendOS has already removed the
  task, Electron stops the provider surface and releases the lease without
  emitting a late synthetic success.
- Electron provider events are fenced by lease/task/epoch state so stale page
  events cannot consume a newer worker lease. A renderer/surface failure can
  quarantine the worker rather than leave it eligible as idle.

These are host-side reliability mechanisms around one shared BackendOS task
state, not duplicate job authorities.

## 12. UI/focus behavior

The Console/Extension lane uses normal browser tabs/windows and the Extension's
popup/dashboard/PiP controls.

Electron owns a separate host window and managed provider views. Its ChatGPT
browser wrapper explicitly prevents an upstream `reveal()` or
`setSurfaceActive(true)` call from making the ChatGPT surface visible while the
user is on another Electron tab. This focus guard is Electron UX behavior and
must not be moved into shared BackendOS routing code.

Default Electron provider tabs are stable UI slots. Closing/resetting a default
slot resets its session; spawned tabs are removable worker instances. That UI
lifecycle mirrors the host lifecycle distinction described above.

## 13. Failure semantics that must remain different

### Console/Extension

- Manual Client quarantine is explicit and prevents silent fallback.
- A missing target can recover to a newly reconnected manual Client, then to
  Extension auto-provision when enabled.
- Durable retirement survives temporary absence of an Extension provisioning
  connection until the old tab unregisters.

### Electron

- Unsupported provider: `400 unsupported_electron_provider`.
- No matching idle provider worker: `503 electron_provider_unavailable`.
- Missing lifecycle token: `503 electron_host_token_missing`.
- Non-loopback lifecycle URL: `503 electron_host_url_not_loopback`.
- Host transport unavailable: `503 electron_host_unavailable`.
- Provider/task mismatch on cancel/reset is rejected rather than rerouted.
- Surface/runtime failure can quarantine the exact worker; recovery is a host
  lifecycle/supervisor concern, not an Extension fallback.

## 14. Development rules derived from the trace

1. **Shared behavior belongs in the shared data plane.** Prompt formatting,
   enqueue metadata, job persistence, idempotency and stream semantics must not
   be copied into two host implementations.
2. **Physical browser behavior belongs to the owning host.** Extension tab
   creation/retirement stays in the Extension path; Electron BrowserWindow,
   `WebContentsView`, CDP/provider adapters and lease state stay in
   `external_electron`.
3. **An existing tab's `registration_kind` beats current settings.** Feature
   toggles choose new work, not migration of existing work.
4. **No cross-lane fallback.** An Electron route failure must remain visible;
   it cannot silently consume a manual Client/Extension worker. Extension
   recovery cannot silently provision Electron.
5. **Keep caches isolated.** Extension uses `cached_tab_id`; Electron uses its
   provider-scoped cache.
6. **Preserve incarnation identity.** Registration/unregister changes must keep
   `registration_id` fencing so delayed teardown cannot delete a newer worker.
7. **Preserve same-host replacement.** Context rotation, hub/worker reuse and
   physical retirement must stay inside the current tab's ownership domain.
8. **Do not manufacture API parity.** If `cancel/reset/models` are unsupported
   on Extension HostDriver, expose that fact until a real normalized contract is
   designed and tested.
9. **Electron OFF must stay clean.** A standard launch with
   `BACKENDOS_ELECTRON_AUTO_START=0` must not need the Electron host or Electron
   driver import for normal Console work.
10. **Test shared changes on both lanes.** A shared pipeline change can break
    Electron and Extension even when only one browser implementation was edited.

## 15. Source-of-truth map

BackendOS:

- `bridge_core/hosts/__init__.py` — runtime gate and HostDriver selection.
- `bridge_core/hosts/base_driver.py` — stable host boundary and unsupported
  operation semantics.
- `bridge_core/hosts/extension_driver.py` — Extension route, provisioning,
  recovery and durable retirement.
- `bridge_core/hosts/electron_driver.py` — Electron provider-strict route and
  authenticated lifecycle adapter.
- `bridge_core/pipeline/kernel_dispatcher.py` — shared enqueue and 404 recovery
  orchestration.
- `bridge_core/pipeline/stream_orchestrator.py` — shared stream behavior,
  context rotation and same-host reuse.
- `swarm_engine.py` — shared registry, queue/persistence, heartbeat, stale reaper,
  incarnation fencing and task state.
- `swarm/endpoints.py` — shared registration/pending/heartbeat/unregister/stream
  surfaces and Extension provisioning SSE endpoints.
- `start_all.bat`, `start_backend.bat`, `backend_os_supervisor.py` — runtime
  eligibility and optional Electron supervision.

Sibling Electron runtime:

- `external_electron/src/host-lifecycle.js` — provision/cancel/reset/retire/models
  semantics.
- `external_electron/src/provider-worker.js` — worker lease/state machine,
  heartbeat, pending-task polling, reconciliation, stream completion and
  quarantine.
- `external_electron/src/backend-client.js` — shared BackendOS protocol adapter;
  registers workers as `registration_kind=electron`.
- `external_electron/src/main.js` — provider instances, UI tab lifecycle and
  authenticated lifecycle HTTP surface.
- `external_electron/src/codex-browser-host.js` — ChatGPT view/focus guard.
- `external_electron/runtime_assets/providers/<snapshot>/` — pinned Gemini/DeepSeek
  provider scripts consumed by Electron. Electron runtime must not read the live
  `Chrome_Extension` checkout; Extension changes reach Electron only through an
  explicit versioned snapshot refresh with contract/provenance verification.

Stable Extension runtime:

- `Chrome_Extension/background.js` — Extension registration/heartbeat,
  pending-task polling, stream relay, provisioning SSE, durable `RETIRE`,
  unregister/provision correlation and browser-tab lifecycle.
- `Chrome_Extension/dist/{gemini-dom-module.js,sniffer-injected.js,deepseek_prompt_injector.js,deepseek_stream_monitor.js,deepseek_main_world_inject.js}`
  is the deliberate source for future Electron provider-asset snapshot updates,
  but is not an Electron runtime dependency.

## 16. Verification status for this document

This comparison was traced from the current source boundaries listed above.
The documentation change itself does not claim a new live provider result.

- **VERIFIED:** static ownership/routing/lifecycle behavior described above is
  represented by current source.
- **VERIFIED:** shared data-plane versus host-specific lifecycle separation is
  explicit in `BaseProviderHostDriver`, `KernelDispatcher`, `SwarmEngine` and
  context-rotation code.
- **VERIFIED:** launcher-OFF + stale Electron/Hub settings preserve the
  Extension route at HostDriver, PromptBuilder and default MCP-surface
  boundaries.
- **VERIFIED:** the focused current matrices completed **50**, **74**, and **43**
  passing tests respectively; Python compilation and BackendOS
  `git diff --check` pass.
- **NOT RUN in the original documentation-only trace:** real-account browser
  E2E was not part of the original comparison. A later Gemini/DeepSeek live CDP
  audit is recorded separately in
  `docs/ELECTRON_LIVE_CDP_GEMINI_DEEPSEEK_AUDIT_2026-11-01.md`; it does not
  retroactively change the evidence scope of this section.
