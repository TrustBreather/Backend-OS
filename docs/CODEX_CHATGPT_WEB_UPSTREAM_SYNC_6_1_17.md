# codex-chatgpt-web Upstream Sync Audit — 6.1.13 → 6.1.17

**Status:** CURRENT / AUTHORITATIVE — runtime sync implemented and locally verified
**Date:** 2026-10-31
**Architecture authority:** [`HOST_DRIVER_ARCHITECTURE.md`](HOST_DRIVER_ARCHITECTURE.md)

This document records the completed `codex-chatgpt-web` `6.1.13 → 6.1.17`
runtime sync, the upstream changes that mattered to BackendOS, the compatibility
seams required by the Electron wrapper, and the remaining live verification
gate. The stable BackendOS + Chrome Extension data plane remains unchanged;
Electron stays optional behind the HostDriver boundary.

The active ChatGPT runtime is now the self-contained vendored `6.1.17` bundle.
Normal development, testing, and runtime startup do **not** require a separate
upstream source checkout.

## 1. Canonical provenance

### 1.1 Operational runtime authority

The runtime and local source authority is:

```text
C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\third_party\codex-chatgpt-web\6.1.17\full
```

Its `provenance.json` pins:

```text
repository: https://github.com/miuuyy/codex-chatgpt-web.git
tag:        v6.1.17
commit:     860fa576eb47d9e20d7d8289235bfea94392d2fd
version:    6.1.17
```

The vendor was materialized from the committed `v6.1.17` tree through a clean
Git archive snapshot and built with Bun `1.4.0`. Development dependency caches
were excluded from the vendor; the production runtime bundle and its runtime
dependencies were retained. Canonical tracked-source parity after materializing
the vendor is `TRACKED=349`, `MATCHED=349`, `MISSING=0`, `MISMATCH=0`.

Future audits should use the pinned ref/commit plus the vendored provenance
manifest. They do not need to locate or trust any external working-tree copy.

### 1.2 Previous runtime and rollback

The prior runtime remains present only as a rollback snapshot:

```text
C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron\third_party\codex-chatgpt-web\6.1.13\full
```

Do not copy its historical hidden launcher edits into `6.1.17`. The active
`6.1.17` launcher source matches the committed upstream tag; BackendOS-specific
continuation/focus/warning/lifecycle behavior lives outside `third_party`.

Canonical tag identities used by this audit:

```text
v6.1.13 = 6f43747eb5585ca623c0617e729826dfd680c5b7
v6.1.17 = 860fa576eb47d9e20d7d8289235bfea94392d2fd
```

## 2. Exact delta: v6.1.13 → v6.1.17

Fresh committed-tree comparison reports:

```text
50 commits ahead
118 changed files
91 modified
26 added
1 deleted
5303 insertions
2781 deletions
```

After excluding tests, docs, README/TROUBLESHOOTING and CI-only files, 59
changed production files remain. The largest integration-relevant areas are:

| Area | Changed production files | Why it matters to BackendOS Electron |
|---|---:|---|
| `src/adapters/chatgpt-web/` | 14 | Browser send/stream, model selection, retry, compaction, MCP and environment behavior. |
| `launcher/electron/` | 10 | BrowserHost and managed-runtime lifecycle/ownership. |
| `src/chatgpt-ui/` | 5 new modules | Centralized ChatGPT DOM/UI contracts and model-picker observations. |
| `src/responses/` | 2 | Native context/parser behavior. |
| other `src/` | 14 | Session, config, setup, doctor and server behavior. |
| `launcher/src/` | 6 | Product launcher UI; much of this is not required by BackendOS runtime. |

The newer version is not assumed to be better merely because it is newer.
Changes are classified below by the invariant they improve and by whether that
invariant belongs to upstream, the BackendOS wrapper, or neither.

## 3. Current vendor is not a pristine v6.1.13 Git snapshot

This is the most important provenance correction from the fresh audit.

Comparing all 324 files tracked by canonical tag `v6.1.13` with the current
vendored tree produced:

```text
tracked by v6.1.13: 324
matched:             315
missing:               6
mismatched:            3
```

The six missing files are GitHub repository metadata/workflows and do not
belong to the packaged runtime:

```text
.github/ISSUE_TEMPLATE/bug-report.yml
.github/ISSUE_TEMPLATE/config.yml
.github/PULL_REQUEST_TEMPLATE.md
.github/actionlint.yaml
.github/workflows/ci.yml
.github/workflows/release.yml
```

The three mismatches are:

```text
.gitignore
launcher/electron/main.cjs
launcher/tests/renderer-wiring.test.cjs
```

`.gitignore` is packaging-only. The other two are material: the vendored
`launcher/electron/main.cjs` contains local route-lifecycle behavior that is in
neither canonical `v6.1.13` nor `v6.1.17`:

- production startup calls `connectBridgeRoute()` rather than the upstream
  `connectBridgeRoute({ recoveryOnly: true })` behavior;
- normal launcher shutdown calls
  `restoreBridgeRoute("launcher-shutdown")` before browser teardown;
- the vendored renderer-wiring test asserts the corresponding behavior.

These changes may be valid BackendOS integration requirements, but keeping them
inside `third_party` makes provenance ambiguous and makes a clean upstream
upgrade dangerous. The target architecture is therefore:

```text
immutable committed upstream snapshot
        +
BackendOS-specific wrapper/lifecycle policy in external_electron/src/*
```

Do not carry these two hidden patches forward by editing the `6.1.17` vendor.
First express the required route lifecycle in the BackendOS-owned wrapper and
contract tests; then replace the vendor with a clean committed snapshot.

### 3.1 Distance from v6.1.17

For scale only, comparing the current `6.1.13` vendor against all 349 files
tracked by `v6.1.17` gives:

```text
matched:   225
missing:    32
mismatch:   92
```

These numbers include docs/tests/packaging files and are **not** a count of
runtime defects. They show that this is a real upstream upgrade, not a small
patch bump. New runtime-relevant files include `src/chatgpt-ui/*` and
`src/adapters/chatgpt-web/stream-diagnostics.ts`.

## 4. What should be synchronized

### A — SYNC NOW as part of one clean upstream 6.1.17 runtime update

These changes directly improve correctness or managed-runtime safety and should
come from the clean upstream snapshot rather than be reimplemented ad hoc:

| Upstream change | Evidence in v6.1.13→v6.1.17 | BackendOS impact |
|---|---|---|
| Centralized ChatGPT UI contracts | `30e7ad9` creates `src/chatgpt-ui/{composer,model-picker,observations,turns}.ts` and removes selector duplication from session code. | Reduces DOM-contract duplication and gives one upstream place to track UI drift. |
| Exact model-family selection | `89f0ead` hardens explicit picker selection. | Avoids selecting an adjacent/ambiguous model row. |
| Inline model-control support | `2f0936b` recognizes the newer reasoning control through `data-composer-navigation-target` + `data-selected-reasoning-effort`. | Directly overlaps the old-model-control alias currently injected by `codex-browser-host.js`. |
| Positive Luna capability evidence | `9c3633c` refuses to infer Luna merely from a missing picker and requires a verified Think control. | Prevents a UI drift from silently corrupting the model catalog. |
| Rendered turn identity + stream diagnostics | `b6043e0` validates that the exact turn token is uniquely visible and adds stream lifecycle diagnostics. | Reduces cross-turn binding mistakes and improves failure provenance. |
| Delayed-final handling | `ffe041f` treats missing generation controls as uncertain idle state and extends the upstream completion inactivity bound. | Prevents premature failure when ChatGPT finalizes late. Outer BackendOS deadlines must still be coordinated; see category B. |
| Retry after delivery/staging failures | `e1780b1` scopes delivery-timeout evidence to the bound response and disables unsafe retry when tool side effects/results may still be unresolved. | Critical duplicate-side-effect protection. |
| Multipart compaction ceiling | `f9325c9` budgets staged compaction against the actual model/transport token ceiling instead of the old single-message byte cap. | Important when Bigger Context/native compaction is enabled. |
| Managed-runtime ownership failure | `0a8f233` stops/restricts owned runtime recovery after state-persistence failure and refuses unsafe cleanup without ownership evidence. | Direct lifecycle safety improvement for the embedded managed runtime. |
| Connector-navigation failure visibility | `1a0e893` moves home navigation into the connector-verification error boundary. | Turns an otherwise opaque navigation failure into actionable evidence. |
| Current localized Think observation | `dc29540` recognizes the newer localized Think sprite. | Reduces UI-locale fragility. |

The upstream Electron/dependency update (including the Electron `42.11.3`
change in this range) should be consumed only as part of a validated upstream
bundle. Do not cherry-pick the package version without rebuilding/verifying the
matching launcher/runtime artifact and origin/HID/USB behavior.

### B — ADAPT at the BackendOS wrapper boundary; do not copy blindly

1. **Native route ownership.** Move the two current hidden vendor changes
   (startup route connect and shutdown route restore) into a BackendOS-owned
   runtime/lifecycle wrapper with contract tests before switching the vendor.
   The required behavior is a BackendOS integration policy, not upstream source.

2. **DOM compatibility shim.** `external_electron/src/codex-browser-host.js`
   currently aliases old composer/model/send selectors. `v6.1.17` now owns a
   dedicated UI-contract layer and supports the new inline model control.
   After the clean upgrade, test upstream selectors first and remove each local
   alias only when a fixture/live observation proves it is redundant. Do not
   remove the whole shim in one step.

3. **Timeout hierarchy.** Upstream now tolerates a much longer quiet interval
   for delayed finals. BackendOS request/worker/watchdog timeouts must either be
   >= the intended upstream observation window or intentionally terminate first
   with a distinct, observable owner. Avoid two independent timers reporting
   the same turn as different failures.

4. **Full-mode MCP transport budget.** `53b6050` caps long command polling so a
   single MCP invocation cannot exceed the transport deadline. Keep this when
   Full mode is enabled, but do not let upstream Full/MCP ownership replace the
   BackendOS Client-owned tool loop or Hub owner/gate contracts.

5. **Compaction/environment state.** `760ab5a` preserves Full Access workspace
   roots added after compaction. Keep it in the upstream native/Codex profile;
   do not duplicate it into the shared BackendOS/Extension data plane.

### C — KEEP as BackendOS-specific behavior

These behaviors solve integration contracts that upstream does not own:

- `CodexChatGPTSurface.activeThreadByTab` and `is_new_tab` continuation mapping;
- `stripUpstreamLocalToolsWarning()` while relaying real response deltas;
- `BrowserHostWithDomCompat.reveal()` / `setSurfaceActive()` focus-steal gate
  based on the BackendOS active tab;
- HostDriver registration ownership and authenticated loopback
  provision/reset/cancel/retire/models lifecycle;
- BackendOS connector display-name synchronization;
- OpenAI/MCP/native-grammar tool metadata and stream normalization at the
  BackendOS adapter boundary;
- BackendOS-specific provider tabs and Gemini/DeepSeek CDP workers.

Do not move these into upstream merely to reduce the number of local files.
Decoupling means the vendor stays generic while the integration policy stays in
the wrapper/driver that owns it.

### D — DROP / DEPRECATE gradually after the 6.1.17 sync proves replacement

Candidates for deletion are local workarounds now plausibly superseded by
upstream, not stable BackendOS contracts:

- old model-control/composer/send DOM aliases that `v6.1.17` observes natively;
- duplicated capability/model probes if the upstream capability probe exposes
  all evidence the wrapper needs;
- any compatibility workaround that existed only for the historical `6.1.13`
  launcher once the equivalent `6.1.17` path is directly covered by wrapper
  tests;
- duplicate stream/session diagnostics that add no BackendOS-specific state
  after upstream stream diagnostics are exposed at the wrapper boundary.

Deletion criterion: remove one workaround only after a regression test would
fail without the replacement on the old path and pass through the new upstream
boundary. "New upstream has similar code" is not sufficient evidence.

### E — IGNORE for BackendOS unless a later requirement explicitly needs it

Do not pull upstream product surface into BackendOS merely because it changed:

- session-reminder overlay/view and launcher presentation work;
- general launcher localization/help/product UX;
- installer/release/CI-only changes;
- Temporary Chat product policy unrelated to the selected BackendOS runtime
  contract;
- upstream dev-chat/doctor UI functionality with no runtime dependency;
- generic upstream MCP/full-product features that would duplicate the
  BackendOS owner/tool-control plane.

If one of these becomes a transitive runtime dependency of a clean upstream
bundle, vendor it as upstream data; do not expose it as a BackendOS feature by
default.

## 5. Executed sync sequence

### Phase 0 — provenance/docs correction — COMPLETE

- Canonicalize the new Git upstream path and exact tag/commit.
- Correct old zero-drift assumptions without deleting historical evidence.
- Record the hidden `6.1.13` vendor patches.
- Keep runtime/source behavior unchanged.

### Phase 1 — remove hidden vendor policy — COMPLETE

- The historical `6.1.13` launcher drift was not copied forward.
- BackendOS-owned runtime/HostDriver wrappers remain the integration boundary.
- Contract tests assert the wrapper-facing runtime behavior outside
  `third_party`.

### Phase 2 — add an immutable 6.1.17 vendor snapshot — COMPLETE

- Added a new versioned directory without mutating `6.1.13`.
- Materialized from committed `v6.1.17` / exact SHA.
- Built the matching launcher/runtime from the clean snapshot with Bun `1.4.0`.
- Generated `provenance.json` and retained the production runtime dependencies.
- Verified `349/349` canonical tracked source files match the tag exactly.

`6.1.13` is intentionally retained as a rollback path until live stability is
proven and the user explicitly authorizes cleanup.

### Phase 3 — switch the Electron integration to 6.1.17 — COMPLETE

The sync updated every version-bearing consumer together, including:

```text
external_electron/src/config.js
external_electron/src/codex-runtime.js
external_electron/tools/build-codex-vendor-manifest.js
external_electron/tests/contract.test.js
external_electron/tests/codex-runtime-bundle.js
external_electron/tests/codex-managed-runtime-fixture.js
external_electron/README.md
external_electron/third_party/codex-chatgpt-web/6.1.17/...
```

The runtime consumes only the self-contained versioned vendor snapshot. It does
not resolve a development checkout.

Two upstream contract changes required explicit wrapper compatibility updates:

- saved-chat APIs/IPC were migrated to Temporary Chat naming:
  `useTemporaryChats`, `getUseTemporaryChats`, `setTemporaryChats`, and
  `launcher:temporary-chats`;
- the `v6.1.17` renderer emits `launcher:session-reminder-visible`; BackendOS
  does not instantiate the upstream `SessionReminderView`, so the integrated
  shell acknowledges that IPC as a no-op to avoid an orphan view while keeping
  renderer startup compatible.

### Phase 4 — delete obsolete compatibility code one seam at a time — OPTIONAL / ONGOING

Start with model-control aliases because `v6.1.17` has explicit native coverage.
Then evaluate composer/send aliases, duplicate probes and diagnostics. Preserve
BackendOS focus gating, continuation mapping, warning normalization and
HostDriver ownership unless a separate requirement removes them.

### Phase 5 — authenticated live canary and rollback decision — NOT RUN

Local/fixture gates now pass. A real authenticated ChatGPT path remains the
separate live gate before declaring real-account stability.
Correlate BackendOS request ID, Electron tab/thread identity, upstream browser
turn/stream terminal and client-visible terminal. Keep the `6.1.13` rollback
snapshot available until the new path is proven under the required live cases.

## 6. Verification matrix for the runtime sync

| Gate | Required evidence |
|---|---|
| Provenance | **PASS** — committed `v6.1.17` / exact SHA recorded; canonical source parity `349/349`, no dirty-worktree source input. |
| Vendor integrity | **PASS** — pristine committed launcher source in `6.1.17`; historical `6.1.13` hidden launcher edits were not propagated. |
| Upstream UI contracts | Model-picker, inline-control, capability/Luna, Think/localization and turn-binding tests pass. |
| Retry safety | Delivery-timeout case with outstanding tool side effect is non-retryable; safe pre-commit staging failure remains retryable. |
| Stream lifecycle | Normal final, delayed final, cancellation, DOM rebind and stream diagnostics produce one authoritative terminal. |
| Compaction | Multipart ceiling and retained workspace/goal/task context tests pass where those modes are enabled. |
| Managed runtime | State-write failure, restart/recovery, shutdown and owned-process cleanup tests pass. |
| Electron host | **PASS** — `npm run check`; contract `57/57`; behavior `7/7`; runtime-bundle, browser-host, managed-runtime, provider, BackendOS endpoint and public-chat fixtures all pass. Runtime-bundle log reports `codex-chatgpt-web 6.1.17` and clean daemon exit. |
| BackendOS isolation | HostDriver regression matrix proves Electron OFF remains Extension-only and existing `registration_kind` ownership survives toggles. |
| Live ChatGPT | **NOT RUN** — authenticated real-account turn 1/turn 2/model/cancel/error/restart matrix remains outstanding. |
| Workspace | `git diff --check`; no unrelated vendor/source drift; no orphan test processes/ports. |

The exact command inventory may evolve with the source tree, but each gate must
exercise the observable property above. A source compile or one happy-path turn
does not substitute for the matrix.

## 7. Rollback and anti-drift rules

1. Never edit a versioned `third_party/codex-chatgpt-web/<version>/full` tree to
   carry BackendOS policy. Put integration behavior in BackendOS-owned wrapper
   code.
2. Runtime/provenance must not depend on an external upstream checkout. Use the
   vendored manifest plus its pinned tag/commit; any future refresh must again
   materialize from committed Git objects.
3. Never replace the existing vendor directory in place. Add the new version,
   switch one version selector, and keep the old version until verification is
   complete.
4. Never split `SwarmEngine`/`KernelDispatcher` into Electron-specific queue or
   persistence copies during this sync. The HostDriver boundary remains the
   architecture authority.
5. Never remove a local compatibility workaround solely because upstream looks
   newer. Remove it only after the replacement path is exercised and the
   BackendOS-specific invariant is still true.
6. Never import upstream Full/MCP product ownership into the stable Extension
   path. Electron OFF must continue to behave as the historical BackendOS +
   Extension baseline.

## 8. Acceptance accounting

- **VERIFIED:** active Electron ChatGPT runtime/vendor is `6.1.17`, pinned to
  `v6.1.17` / `860fa576eb47d9e20d7d8289235bfea94392d2fd`.
- **VERIFIED:** the vendor was built from committed source with Bun `1.4.0` and
  canonical tracked-source parity is `349/349` with zero missing/mismatch.
- **VERIFIED:** all version-bearing Electron consumers point to `6.1.17`.
- **VERIFIED:** the active vendor contains pristine committed upstream launcher
  source; historical hidden `6.1.13` launcher patches were not propagated.
- **VERIFIED:** Temporary Chat API/IPC compatibility and
  `launcher:session-reminder-visible` compatibility are covered by the Electron
  contract suite.
- **VERIFIED:** `npm run check`, contract `57/57`, behavior `7/7`, runtime
  bundle, browser-host, managed-runtime, provider, BackendOS endpoint and public
  chat fixtures pass on the synced source. The runtime-bundle fixture observes
  release `6.1.17` at runtime rather than only in source text.
- **VERIFIED after one corrective rerun:** the first final `provider-fixture`
  run exposed an internal Electron viewport inconsistency: inactive provider
  views used `1280×900` bounds while `resizeViewport()` received the host-window
  dimensions (`1226×...` in that run). `src/main.js` now derives one
  `targetBounds` object and passes the same width/height to both the
  `WebContentsView` and provider renderer. The provider fixture and public-chat
  fixture both pass after that correction. This issue was in the Electron
  wrapper/view lifecycle, not in the vendored `6.1.17` upstream source.
- **VERIFIED:** current BackendOS architecture keeps shared state in
  `SwarmEngine`/`KernelDispatcher` and host-specific routing/lifecycle behind
  HostDriver/wrapper boundaries; the ChatGPT vendor sync did not fork the shared
  data plane.
- **VERIFIED:** normal runtime/development has no dependency on a separate
  upstream checkout.
- **NOT RUN:** authenticated real-account ChatGPT browser E2E for `6.1.17`.

Accordingly, the correct current status is **vendored `6.1.17` runtime sync
implemented and locally verified; authenticated live ChatGPT E2E still pending**.
