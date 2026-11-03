# Base `7e53120f` Console/Extension vs Electron Isolation Audit

**Status:** CURRENT IMPLEMENTATION AUDIT — focused Console/Extension parity boundaries are **VERIFIED**; live browser E2E remains **NOT RUN**.
**Date:** 2026-11-01
**BackendOS base:** `7e53120f6e52be8fa840febca17c8c01d59f084d`
**Audited HEAD:** `eeccf8e9c95a90bb193f930bf5ca92abf7b28b7b`
**Branch:** `codex/electron-cdp-browser-host-g0-g2`

This document is the current source-of-truth for the isolation refactor against
base `7e53120f...`. It distinguishes the behavior now proven by source/tests
from the runtime cells that still require a real browser/provider replay.

### 2026-11-01 implementation update

The previously identified cross-lane leaks have now been corrected without
forking the shared BackendOS data plane:

- `PromptBuilder` resolves the effective host lane before applying ChatGPT Hub
  continuation policy. `chatgpt_hub_enabled=true` is therefore inert on an
  Extension route, including when persisted settings are stale and
  `BACKENDOS_ELECTRON_AUTO_START=0`.
- `ExtensionHostDriver` no longer contains the Electron-only
  `chatgpt_electron_required` provider restriction. Its target-selection order
  remains the base route order.
- Extension worker discovery now excludes only registrations explicitly owned
  by Electron. Legacy/missing registration kinds remain Extension-compatible.
- The default MCP tool surface exposes Hub delegation tools only when the
  effective route is Electron and Hub is enabled. An explicit MCP Hub profile
  remains an intentional caller override.
- Shared queue, persistence, idempotency, stream state and metadata remain in
  `SwarmEngine`/shared pipeline code; no duplicate Electron data plane was
  introduced.

Focused verification after these corrections:

```text
Host/Hub/route regression                  50 passed
Host + Hub + manual route + stream retry   74 passed, 2 pre-existing Pydantic warnings
Legacy openai_bridge + context rotation    43 passed
py_compile                                 PASS
git diff --check                           PASS
```

## 1. Required behavior contract

The compatibility contract is asymmetric:

1. **Console / Chrome Extension mode is the baseline.** With Electron runtime
   opt-out, observable behavior must match the stable BackendOS + Extension
   behavior represented by base `7e53120f...`, except for separately accepted,
   host-neutral fixes that are demonstrated not to change that lane's contract.
2. **Electron is an alternate physical host lane.** Enabling Electron may reuse
   host-neutral BackendOS primitives such as request models, task IDs, queue
   persistence and stream artifacts, but must own its route policy, provider
   discovery, browser lifecycle, retry/recovery and physical worker control.
3. **No cross-host policy leakage.** Electron policy must not change Console /
   Extension selection, provisioning, cache semantics, stream timeout handling,
   retirement or continuation behavior when Electron is disabled. Extension
   policy must likewise not become an implicit Electron fallback.
4. **A feature flag is not sufficient isolation.** It is not enough for
   `get_route_mode_for_settings()` to return `extension`; the complete observable
   Console path must preserve baseline semantics after that choice.

## 2. Git evidence against the requested base

Commands used:

```powershell
git diff --shortstat 7e53120f6e52be8fa840febca17c8c01d59f084d..HEAD
git diff --shortstat 7e53120f6e52be8fa840febca17c8c01d59f084d
git diff --name-only 7e53120f6e52be8fa840febca17c8c01d59f084d
git log --oneline --reverse 7e53120f6e52be8fa840febca17c8c01d59f084d..HEAD
```

Observed state:

```text
base -> HEAD:         86 files, +18,408 / -577
base -> working tree: 96 tracked files, +19,111 / -874
untracked files:      additional; not counted by git diff --shortstat
```

The delta is therefore not an Electron-only side module. It changes several
historically shared BackendOS paths:

| Shared path | Base -> HEAD delta | Isolation significance |
|---|---:|---|
| `openai_bridge.py` | `+103/-219` | Primary route/cache/provision seam was replaced by HostDriver delegation. |
| `bridge_core/pipeline/prompt_builder.py` | `+101/-1` | Route mode and ChatGPT Hub continuation logic execute before dispatch. |
| `bridge_core/pipeline/kernel_dispatcher.py` | `+99/-70` | Missing-target recovery is now delegated by host route. |
| `bridge_core/pipeline/stream_orchestrator.py` | `+225/-50` | Context rotation, worker provisioning and retirement became host-aware. |
| `swarm_engine.py` | `+157/-2` | Registration ownership metadata and lifecycle semantics changed. |
| `swarm/endpoints.py` | `+129/-117` | Registration, retirement and pending-task projection now use host ownership. |
| `mcp_core/mcp_executor.py` | `+240/-3` | MCP worker lifecycle became HostDriver-aware. |
| `bridge_core/settings_manager.py` | `+48/-0` | Electron route/lifecycle settings are normalized in shared settings. |

This blast radius means parity must be proved at behavior boundaries, not by
checking only whether the Electron module was imported.

## 3. Current route gate: useful but insufficient

`bridge_core/hosts/__init__.py` currently implements a launcher fence:

```text
BACKENDOS_ELECTRON_AUTO_START=0 -> route_mode = extension
electron_browser_host_enabled=false -> route_mode = extension
```

This is correct as a **host selection gate**, but it does not prove baseline
behavior because `extension` now means `ExtensionHostDriver`, not the original
base implementation.

Current local configuration observed during this audit:

```text
.env:
  BACKENDOS_ELECTRON_AUTO_START=1

bridge_settings.json:
  auto_provision_on_missing=true
  preferred_provider="gemini"
  electron_browser_host_enabled=false
  electron_provider_mode="electron"
  chatgpt_hub_enabled=true
```

`start_backend.bat` initializes `BACKENDOS_ELECTRON_AUTO_START=0` and then
reloads that key from `.env`. Therefore a Console-parity runtime test must use a
real `.env` value of `0`; a stale persisted `electron_provider_mode="electron"`
must be observationally irrelevant in that mode.

## 4. Previously proven divergence and current correction

### 4.1 `ExtensionHostDriver` now preserves the base resolver contract

Base `openai_bridge.get_target_tab_id()` contained the historical route order:

```text
cached primary route
-> manual Client
-> quarantined manual-Client check
-> idle bridge worker
-> Extension auto-provision
```

The resolver is now a compatibility extraction of the base order. The former
Electron-product restriction that rejected `preferred_provider="chatgpt"` from
the Extension resolver has been removed. The only deliberate additional filter
is physical ownership: a worker explicitly registered as `electron` cannot be
selected by the Extension lane.

That ownership filter does not redefine a legacy registration. `None`,
`client`, `worker`, `hub`, and other historical non-Electron kinds remain owned
by the Extension driver. Tests cover manual Client precedence, legacy/missing
registration kinds, generic worker fallback, auto-provision, explicit provider
preference, cached cross-host rejection, and Electron-worker exclusion during
discovery.

### 4.2 `PromptBuilder` Hub behavior is now route-gated

`PromptBuilder.build_final_payload()` now determines the effective host lane
before any ChatGPT Hub continuation correlation. Hub behavior is enabled only
when both conditions are true:

```text
effective route == electron
chatgpt_hub_enabled == true
```

The regression fixture uses the exact stale combination that previously leaked
behavior (`electron_provider_mode=electron`, `chatgpt_hub_enabled=true`) while
the launcher forces `BACKENDOS_ELECTRON_AUTO_START=0`. The request remains on
the Extension lane, does not deliver the pending tool result through the Hub
broker, and uses the ordinary target resolver.

After target selection, the concrete tab's persisted `registration_kind` still
becomes authoritative for physical ownership. This is intentional: settings
choose new work; an existing tab stays on the host that registered it.

### 4.3 Shared recovery and stream lifecycle remain host-aware by design

`KernelDispatcher` and `StreamOrchestrator` now resolve HostDrivers for:

- missing-target recovery;
- context-rotation replacement provisioning;
- replacement-route activation;
- retirement;
- delegated worker provisioning and reuse.

This is broader than a single route-selection abstraction, so compatibility was
also re-run through the existing 404 recovery/quarantine and context-rotation
fixtures. The Extension path retains manual-Client recovery before
auto-provision, fail-closed quarantine, durable Extension retirement, and the
context-rotation bootstrap/replacement parser contract. Electron replacement
uses its own route cache/lifecycle driver.

### 4.4 Registration metadata is now behavior-bearing

`registration_kind` is persisted by `SwarmEngine` and consumed by shared
endpoints/pipeline code. That can be retained as host-neutral ownership metadata,
but only under these rules:

- absence/legacy values must preserve baseline Extension behavior;
- Electron ownership must be explicit (`registration_kind="electron"`);
- stale/malformed Electron metadata must not migrate ordinary Extension work;
- host ownership may select a physical lifecycle implementation, but must not
  silently change unrelated prompt/parser/tool policy.

### 4.5 Residual Electron references in shared core are intentional contracts

A repository scan after the correction still finds the word `electron` in a
small number of shared files. These references are not provider implementation
leakage:

- `SwarmEngine` / API schema: the explicit `registration_kind="electron"`
  ownership value;
- `PromptBuilder` and `mcp_sse_router`: the effective-route gate that prevents
  Electron-only Hub policy from running on Console/Extension;
- `StreamOrchestrator`: normalized provider-host terminal/failure reason codes
  consumed by the shared stream state machine;
- shared endpoint/watchdog/MCP code: dispatch to a HostDriver after a concrete
  tab owner is known.

The shared core does not perform Electron provider discovery, DOM/CDP control,
provider-specific route fallback, or Electron lifecycle HTTP calls directly.
Those responsibilities remain behind `ElectronHostDriver` and the sibling
Electron runtime.

## 5. Runtime trace from the Console/Extension lane

The retained supervisor log
`.gpt-agent/supervisor/backend.stderr.log` contains both a successful and a
failed Extension request from the audited runtime period. These are historical
runtime fixtures for regression analysis; they are not a fresh post-patch E2E.

### 5.1 DeepSeek request completed

Request `req-5f312829`, tab `1048902170`, provider `deepseek`:

```text
18:34:47 auto-provisioned Extension tab 1048902170
18:34:47 prompt trace / enqueue created
18:34:49 status=assigned_stuck while stream was being created
18:34:53 stream completion ACK cleared=True
18:34:53 Stream DONE
```

This proves the Console/Extension route can still complete some requests. It
does **not** prove full parity with base.

### 5.2 Gemini request failed before any stream existed

Request `req-b2d874c2`, tab `1048902195`, provider `gemini`:

```text
18:37:19 auto-provisioned Extension tab 1048902195
18:37:19 prompt trace / enqueue created
18:37:22..18:39:10 repeated assigned_stuck + stream missing
18:39:14 Stream was not created before the worker became unavailable
18:39:14 timeout cleanup ACK HTTP 200
18:39:14 tab 1048902195 quarantined
```

This is a real regression fixture candidate. Current evidence locates the
visible failure at the Extension worker/provider submit-or-stream boundary, but
does not yet prove which source change caused it.

## 6. Separate pre-existing Extension defect: capability URL duplication

`Chrome_Extension/background.js` returns a controller URL ending in
`/v1/swarm`, but its `UPDATE_CAPABILITIES` handler appends another
`/v1/swarm/tabs/.../capabilities` segment. The resulting request shape is:

```text
/v1/swarm/v1/swarm/tabs/{tab_id}/capabilities
```

`git blame` attributes that handler to:

```text
e26d3b1da53220fbf846f4021f45da1a56740366
2026-08-10
feat(vision): Swarm Vision Worker - Dashboard UI + dynamic capability reporting
```

Therefore this URL bug predates the current Electron HostDriver refactor. It
must be fixed/tested separately if in scope. There is currently **no direct
evidence** that this capability 404 is the root cause of `req-b2d874c2`; do not
merge the two diagnoses.

## 7. Target boundary for the correction

The next refactor should use this ownership model:

```text
                    OpenAI / MCP / internal callers
                               |
                               v
                     HOST-NEUTRAL BACKENDOS CORE
        request normalization / prompt / queue / persistence / stream
                               |
                    stable HostRuntime contract
                      /                    \
                     /                      \
        BASE/EXTENSION LANE                ELECTRON LANE
        canonical legacy behavior          alternate implementation
        Extension SSE/browser tabs         managed workers/CDP/IPC
        baseline cache/recovery             provider-scoped cache/recovery
```

Allowed shared primitives:

- canonical request and response models;
- task/job IDs and correlation;
- queue/persistence/idempotency storage;
- host-neutral stream append/complete primitives;
- host-neutral tool schemas and MCP/OpenAI conversion;
- explicit immutable ownership metadata.

Forbidden shared coupling:

- `if electron...` branches that change baseline prompt/tool/parser semantics;
- Electron provider availability checks inside the Console resolver;
- Extension SSE provisioning as an Electron fallback;
- Electron lifecycle calls from a legacy/unknown registration;
- a shared route cache containing both Extension and Electron workers;
- stale Electron settings affecting Console behavior after runtime opt-out;
- a ChatGPT Hub behavior flag changing ordinary Console semantics merely
  because it remains persisted from an earlier Electron run.

## 8. Acceptance matrix before implementation can be called clean

| Criterion | Expected observable result | Current status |
|---|---|---|
| Console launcher opt-out | `BACKENDOS_ELECTRON_AUTO_START=0` forces new work through Extension and lazy Electron driver stays unloaded | **VERIFIED at host-selection/import, PromptBuilder and MCP-surface boundaries; live `/v1/chat/completions` E2E NOT RUN** |
| Stale Electron settings | `electron_provider_mode=electron`, `chatgpt_hub_enabled=true` cannot activate Electron/Hub semantics when Electron runtime is opted out | **VERIFIED by regression tests** |
| Base route parity | Cache → manual Client → quarantine → idle worker → auto-provision matches base outcomes/errors | **VERIFIED for resolver contract by base source comparison + legacy/current regression tests** |
| Base recovery parity | Missing tab, quarantine, context rotation and replacement preserve Extension semantics | **VERIFIED for focused 404/quarantine/context-rotation fixtures; live failure replay NOT RUN** |
| Legacy registration compatibility | Missing/legacy `registration_kind` remains Extension-owned | **VERIFIED** |
| Electron isolation | Electron route uses Electron-owned worker discovery/provision/cancel/reset/retire and does not fall through to Extension discovery | **VERIFIED by focused source/contract tests; live provider E2E outside this patch** |
| Cache isolation | Extension cache/discovery cannot select Electron workers; Electron rotation does not mutate Extension cache | **VERIFIED** |
| Gemini runtime regression | Reproduce `req-b2d874c2` class failure and identify whether submit, worker lifecycle or stream relay is the first broken boundary | **VERIFIED failure exists; root cause NOT VERIFIED** |
| Capability URL defect | Correct path is emitted and contract-tested without coupling it to Electron refactor | **VERIFIED defect; fix NOT APPLIED** |

## 9. Implemented correction sequence

The correction was deliberately kept as independent, reversible steps rather
than another broad rewrite:

### Phase A — Freeze base behavior as executable tests — DONE for focused scope

Create regression fixtures/tests from base `7e53120f...` for:

- cached target selection;
- manual Client priority while busy;
- idle generic worker fallback;
- no-worker auto-provision;
- auto-provision disabled error;
- missing target between resolve and enqueue;
- stream timeout/quarantine/recovery;
- context rotation and retirement;
- explicit `backend-os-tab-*` routing.

The existing `tests/unit/test_openai_bridge_settings.py` suite already contains
the majority of these base compatibility cells, including 404 recovery and
quarantine. New HostDriver tests add cross-host cache/discovery and stale-setting
coverage. `tests/test_context_compactor.py` exercises the replacement parser
boundary.

### Phase B — Make Console mode a compatibility implementation — DONE

`ExtensionHostDriver` remains the compatibility adapter. Electron-specific
ChatGPT eligibility was removed from it; Electron registrations are excluded
solely as a physical-ownership invariant.

### Phase C — Push Electron behavior completely behind its lane — DONE for the identified leaks

Electron keeps its own:

- provider validation;
- worker discovery;
- route cache;
- provision/cancel/reset/retire/models control;
- browser/session lifecycle;
- provider DOM/CDP transport.

Shared code dispatches physical lifecycle through the HostDriver after owner
resolution. Hub continuation and default Hub MCP surface are now gated by the
effective Electron route, so stale Electron flags no longer alter the ordinary
Console lane.

### Phase D — Fix independent Extension defects separately — OPEN / OUTSIDE THIS PATCH

Repair and test the duplicate `UPDATE_CAPABILITIES` URL as its own patch. Then
re-run the Gemini failure reproduction. Only after that evidence should the
Gemini `assigned_stuck` root cause be attributed.

## 10. Verification after this patch

Completed local verification:

```text
1. Stale-settings + launcher-OFF route/Hub regression: PASS.
2. HostDriver/MCP/Client/stream focused matrix: 74 PASS.
3. Legacy `openai_bridge` route/recovery + context rotation matrix: 43 PASS.
4. Python compilation for the touched BackendOS modules/tests: PASS.
5. BackendOS `git diff --check`: PASS.
```

Still outside the evidence of this patch: a fresh real Console DeepSeek/Gemini
browser replay, fresh Electron provider E2E, and the independent Extension
capability-URL repair. Historical runtime traces remain regression references,
not proof for the current source.

## 11. Current conclusion

For the focused architecture boundary audited here, the repository is now clean
enough to continue development with the intended invariant:

```text
Electron OFF -> base-compatible Console/Extension lane
Electron ON  -> separately owned Electron physical-host lane
shared queue/persistence/stream data plane -> one implementation
```

This is a **local contract claim**, not a live-provider release claim. The
remaining Gemini `assigned_stuck` reproduction and the pre-existing Extension
capability URL defect are separate runtime issues and must not be attributed to
the HostDriver isolation refactor without new evidence.
