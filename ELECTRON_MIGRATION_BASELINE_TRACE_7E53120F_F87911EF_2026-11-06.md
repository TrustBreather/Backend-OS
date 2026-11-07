# BackendOS / Chrome Extension -> Electron migration audit

Date: 2026-11-06  
Purpose: authoritative handoff for the next engineering session  
Scope: trace the stable pre-Electron baselines, compare them to the current BackendOS / Extension / Electron implementation, identify confirmed breakage and migration drift, assess architectural correctness and modularity, and record the exact verification state without modifying production source.

---

## 0. Executive verdict

### Short conclusion

The Electron migration is **architecturally directionally correct** and materially safer than a direct copy/fork of the Extension runtime, but it is **not a finished clean-module architecture** and it was **not break-free**.

The strongest conclusions from this audit are:

1. **The two user-specified stable commits are real remote baselines and remain the remote `origin/main` heads in the BackendOS and Extension repositories.**
   - BackendOS remote baseline: `7e53120f6e52be8fa840febca17c8c01d59f084d`
   - Extension remote baseline: `f87911ef7034b59bdcc4018d4a45cfefbb2b3dbf`
   - The current migration work is local and ahead of those remote `main` refs.

2. **BackendOS migration ownership is fundamentally sound.**
   - `SwarmEngine` and `KernelDispatcher` remain authoritative for queue state, persistence, idempotency and external task lifecycle.
   - The new `BaseProviderHostDriver` boundary delegates host-specific routing and physical lifecycle to `ExtensionHostDriver` or `ElectronHostDriver`.
   - Existing tab ownership is resolved from persisted `registration_kind`; new work is resolved from normalized settings.
   - Electron is opt-in and Extension remains the compatibility/default route.

3. **The migration did cause real regressions.**
   Historical fixes after the baseline show that Electron introduced or exposed defects around:
   - orphaned persisted worker tasks after restart;
   - Gemini submit acceptance and terminal harvesting;
   - Gemini `Dừng` / stop-button detection;
   - provider-empty / terminal timing;
   - ChatGPT continuation / MCP deferred result lifecycle;
   - provider routing and lifecycle correlation.
   These are not theoretical; they are visible in the post-baseline commit history and regression tests.

4. **Current focused contract/lifecycle tests pass on the current dirty working trees.**
   - BackendOS focused host/stream/lifecycle suite: **132 passed**.
   - Electron syntax check: **PASS**.
   - Electron provider snapshot provenance verification: **PASS** when invoked with the required Extension repository path.
   - Electron contract suite: **123 passed**.
   - Extension targeted provider/Gemini/runtime suite: **33 passed**.
   - `git diff --check`: **PASS** in all three repositories; only CRLF-conversion warnings were emitted in Extension/Electron working copies.

5. **Electron does not dynamically reuse the current Extension checkout.**
   This is intentional and good for isolation. Gemini/DeepSeek runtime assets are pinned in the Electron repository with source Git blobs and runtime SHA-256 hashes.

6. **There is a concrete current parity risk: the Electron provider snapshot is older than the current Extension Gemini source.**
   - Electron snapshot source commit: `0f36d58770925b70d1fcb14b0b7ed7875a5016ce`.
   - Current Extension local HEAD: `c06b73ced564c50aaa254d7670160d3ce7bd4726`.
   - Among the five pinned Electron provider asset sources, only `gemini-dom-module.js` changed from `0f36d587` to `c06b73c`.
   - Electron has host-side compatibility and terminal-harvest logic that semantically covers most of the newer Extension behavior, but **one source-level gap remains clearly visible**: the newer Extension `waitForAttachmentComposerReady()` deadline/grace behavior is not present in the pinned `0f36d587` Gemini DOM asset and is not overridden by Electron's compatibility patch.
   - This matters most for image/attachment submission edge timing.

7. **Current modularity is improved, but only partial.**
   - BackendOS host ownership is well-separated, but `stream_orchestrator.py` is still a 4,322-line cross-cutting monolith and host drivers still import `openai_bridge` dynamically.
   - Extension has a genuine provider registry and shared worker runtime, but `background.js` remains 2,896 lines.
   - Electron has a provider catalog and provider-specific normalization modules, but `main.js`, `provider-worker.js`, `provider-surface.js`, `config.js`, and `renderer.js` still contain extensive provider-specific branching.

8. **Do not call the migration “live-parity verified” yet.**
   This audit did not run real-account browser E2E against ChatGPT/Gemini/DeepSeek. The code/contract evidence is strong, but live provider parity remains **NOT VERIFIED** in this audit.

### Overall assessment

| Dimension | Verdict | Evidence level |
|---|---|---|
| Baseline provenance | Correct | VERIFIED |
| Migration ancestry | Linear descendant; no history rewrite | VERIFIED |
| Backend host ownership split | Correct direction | VERIFIED |
| Extension backward compatibility default | Preserved | VERIFIED |
| Electron isolation from live Extension checkout | Deliberate and enforced | VERIFIED |
| Electron snapshot integrity | Correct | VERIFIED |
| Extension -> Electron semantic parity | Mostly covered, one known Gemini attachment-readiness drift | PARTIAL |
| Current focused regression suites | Passing | VERIFIED |
| Live provider parity | Not exercised in this audit | NOT VERIFIED |
| Backend modularity | Improved but incomplete | VERIFIED by source structure |
| Extension modularity | Good provider/runtime split; central background still large | VERIFIED by source structure |
| Electron modularity | Partial; catalog extracted but execution remains branch-heavy | VERIFIED by source structure |
| Safe to continue development | Yes, with the P0 constraints in this document | CONDITIONAL |

---

## 1. Audit acceptance criteria

This audit used the following explicit criteria.

### AC-1 — Baseline identity

Confirm the exact two commits supplied by the user exist and reconstruct their position relative to current code.

Expected evidence:
- commit SHA/date/subject;
- remote/local ref state;
- ancestry check.

Status: **VERIFIED**.

### AC-2 — Migration ownership correctness

Determine whether Electron was integrated through a defined host boundary or by duplicating/replacing authoritative BackendOS state ownership.

Expected evidence:
- driver contract;
- production call sites;
- settings/route selection;
- lifecycle ownership.

Status: **VERIFIED**.

### AC-3 — Stable Extension behavior preservation

Determine whether the Extension path remains a first-class compatibility route after Electron migration.

Expected evidence:
- default settings;
- launcher behavior;
- Extension driver path;
- tests.

Status: **VERIFIED** for source/contracts, **NOT VERIFIED** as live browser E2E in this audit.

### AC-4 — Provider migration parity

Trace Gemini, DeepSeek and ChatGPT ownership between Extension and Electron and identify semantic drift.

Status: **PARTIAL**.

Reason:
- source and contract parity were traced in detail;
- real browser account/provider E2E was not run;
- one known Gemini attachment-readiness source drift remains.

### AC-5 — Modularity / ease of development

Assess whether adding/changing providers now occurs behind stable adapters/contracts instead of editing cross-cutting monoliths.

Status: **VERIFIED assessment**: improved but incomplete.

### AC-6 — Current regression state

Run focused tests that exercise routing, lifecycle, terminalization, provider correlation and snapshot provenance.

Status: **VERIFIED** with test evidence in section 14.

---

## 2. Repository locations and current state

### BackendOS

Path:

`C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated`

Current branch:

`codex/electron-cdp-browser-host-g0-g2`

Current local HEAD:

`e16de1306faa8fe9261fe4b9683cc6fd3e3b20b4`

Remote `origin/main`:

`7e53120f6e52be8fa840febca17c8c01d59f084d`

User-specified baseline:

`7e53120f6e52be8fa840febca17c8c01d59f084d`

Therefore:

> BackendOS `origin/main` is still exactly the stable pre-Electron baseline. The current Electron migration lives on a local branch and is not the remote `main` state.

Current BackendOS working tree was already dirty before this audit. This audit intentionally preserved it.

Dirty tracked/untracked areas include:
- launcher/supervisor/settings changes;
- host/pipeline/behavior changes;
- MCP client-tool changes;
- tests;
- MCP-Scanner integration files;
- `agents.md` handover history.

Current tracked dirty diff size observed:

`24 files changed, 1197 insertions, 94 deletions`

plus untracked MCP-Scanner integration files/docs/tests.

### Chrome Extension

Path:

`C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension`

Current branch:

`main`

Current local HEAD:

`c06b73ced564c50aaa254d7670160d3ce7bd4726`

Remote `origin/main`:

`f87911ef7034b59bdcc4018d4a45cfefbb2b3dbf`

User-specified baseline:

`f87911ef7034b59bdcc4018d4a45cfefbb2b3dbf`

Local branch state:

`main [origin/main: ahead 3]`

Therefore:

> Extension `origin/main` is still exactly the stable baseline. The three post-baseline Extension commits are local and unpublished to `origin/main`.

Current dirty tracked diff size:

`4 files changed, 664 insertions, 43 deletions`

plus untracked `.codegraph/`.

The dirty Extension changes are primarily dashboard/provider-availability UI/test work and one generated Rust target dependency artifact.

### external_electron

Path:

`C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron`

Current branch:

`main`

Current local HEAD:

`bcf739223c9c075e7333d5b96c95c68d01bbd7a2`

Remote `origin/main`:

`480f925dd3e49dda757452d8c0c6fe9916814cd6`

Local branch state:

`main [origin/main: ahead 7]`

Current dirty tracked diff size:

`4 files changed, 126 insertions, 22 deletions`

The dirty Electron changes are in:
- `src/backend-client.js`;
- `src/main.js`;
- `src/ui/renderer.js`;
- `tests/contract.test.js`.

These are current dashboard/settings synchronization changes, not baseline migration source.

---

## 3. Remote provenance and why “remote baseline” matters

The two requested commits were verified through the GitHub connector as existing commits in:

- `onmou/backend-os-with-mcp`
- `onmou/BackendOS_Chrome_Extension`

Local Git additionally shows:

```text
BackendOS origin/main = 7e53120f6e52be8fa840febca17c8c01d59f084d
Extension origin/main = f87911ef7034b59bdcc4018d4a45cfefbb2b3dbf
Electron origin/main  = 480f925dd3e49dda757452d8c0c6fe9916814cd6
```

This is operationally important for the next session:

1. The stable baseline is still recoverable directly from remote `main` for BackendOS and Extension.
2. The migration is not yet represented by remote `main`.
3. A future push/merge must not accidentally treat the current large migration branch as already-reviewed remote state.
4. Any release/provenance claim must identify whether it refers to:
   - remote baseline;
   - committed local migration HEAD;
   - current dirty working tree.

An attempted GitHub compare from the baseline to the current local migration heads returned HTTP 404 for at least one current head. This is consistent with the local refs above: the current migration heads are not the remote `main` heads and are not safe to treat as published remote provenance.

---

## 4. Exact baseline commits

### BackendOS stable baseline

SHA:

`7e53120f6e52be8fa840febca17c8c01d59f084d`

Date:

`2026-10-28T19:01:01+07:00`

Subject:

`fix(result): use profile-specific tool result frames`

### Extension stable baseline

SHA:

`f87911ef7034b59bdcc4018d4a45cfefbb2b3dbf`

Date:

`2026-10-28T03:15:51+07:00`

Subject:

`fix(chatgpt): support modern UI composer and bilingual controls`

Commit body explicitly records:
- ProseMirror composer support;
- modern send button selectors;
- Vietnamese `Dừng` stop-label support;
- backward compatibility with legacy selectors/fallbacks.

Both baselines are ancestors of the current local repository HEADs.

No history rewrite or unrelated divergent branch was required to reach the current state.

---

## 5. Change volume since the baselines

### BackendOS baseline -> current committed HEAD

Commit count:

`22`

Diff volume:

`116 files changed, 29259 insertions, 1044 deletions`

This is a major architectural evolution, not a small provider patch.

### Extension baseline -> current committed HEAD

Commit count:

`3`

Diff volume:

`38 files changed, 2955 insertions, 178 deletions`

### Interpretation

Most migration complexity moved into:

1. BackendOS host/lifecycle routing;
2. the separate `external_electron` repository;
3. additional MCP/client-tool orchestration;

not into a large rewrite of the Chrome Extension itself.

That is the correct high-level migration shape: the stable Extension remains available while Electron becomes a separate host implementation.

---

## 6. BackendOS post-baseline migration timeline

Chronological commits after `7e53120f`:

```text
805235b 2026-10-31 refactor(hosts): establish extension/electron driver boundary
7a116d4 2026-10-31 harden(security): detect verifier mutation and stale license state
2664227 2026-10-31 feat(runtime): add exact-process backend electron supervisor
35661c2 2026-11-01 feat(mcp): add OpenAI function adapter contracts
3cf006f 2026-11-01 test(electron): add integration fixtures and probe tools
ab1fbe4 2026-11-01 docs(electron): archive migration evidence and current precedence
603cfea 2026-11-01 fix(grammar): preserve leading-zero scalar strings
3fdad97 2026-11-01 test(hosts): align context rotation with driver boundary
a40cbe9 2026-11-01 fix(api): separate text and media prompt limits
eeccf8e 2026-11-01 fix(repo): normalize gitignore encoding
3cd52e1 2026-11-03 feat(mcp): bridge ChatGPT client tools through deferred MCP
6c23f20 2026-11-03 fix(mcp): complete deferred tool runtime dependencies
852eb7e 2026-11-03 refactor(tools): finish canonical tool-call module migration
5653fb6 2026-11-03 fix(prompt): preserve request-scoped grammar settings
9184255 2026-11-03 test(stream): cover structured tools and provider failures
4b17e46 2026-11-03 docs(architecture): record Electron and MCP ownership traces
b9d532e 2026-11-03 fix(mcp): preserve deferred tool correlation across shared broker reads
8ce6ccd 2026-11-03 refactor(providers): defer Electron provider catalog ownership
91ea241 2026-11-04 fix(mcp): preserve browser tool continuation after stream completion
ab7663b 2026-11-04 fix(mcp): teach client tool dispatch continuation semantics
ec12a59 2026-11-05 fix(electron): clear orphaned worker tasks across restarts
e16de13 2026-11-05 Improve Windows startup UX and TrustBreather branding
```

The first commit, `805235b`, is the architectural pivot.

The later `fix(...)` commits are evidence that migration defects were discovered and corrected after the initial split. This is why the current architecture should be judged from current source/tests, not from the original migration plan alone.

---

## 7. Extension post-baseline timeline

Chronological commits after `f87911ef`:

```text
0f36d58 2026-11-01 fix(gemini): preserve concise decoded stream answers
a84a111 2026-11-03 refactor(providers): self-register extension providers
c06b73c 2026-11-05 fix(gemini): align extension provider runtime contracts
```

Important nuance:

> The stable `f87911ef` Extension was already modularized to a meaningful degree.

At the baseline it already contained:
- `providers/provider-registry.js`;
- provider-specific contracts/adapters;
- shared worker session/messaging/stream runtime modules;
- Gemini / DeepSeek / ChatGPT provider modules.

The post-baseline work improved the architecture rather than creating it from zero.

Specifically:

- `a84a111` removed the hardcoded expectation of exactly three global provider objects and moved toward self-registration/provider metadata.
- `c06b73c` added stronger runtime protocol identity and task lifecycle/terminalization behavior.

---

## 8. Electron repository evolution

Key Electron commits:

```text
8990694 2026-10-29 electron: establish standalone external module
0f20be1 2026-10-29 electron: mirror shared bridge settings in control center
d4f2bf9 2026-10-29 electron: guard Extension routing from ChatGPT coming-soon
e686678 2026-10-29 electron: fence empty Gemini provisional responses
7fcbc6f 2026-10-29 electron: wait for ChatGPT runtime cancellation to settle
300c74a 2026-10-29 electron: align shared vision and wait settings UX
c091a68 2026-10-29 electron: restore provider retry and ChatGPT DOM compatibility
cdd1af5 2026-10-29 electron: detect natural DeepSeek regenerate controls
f30fcb9 2026-10-29 electron: recover ChatGPT pre-submit browser failures
480f925 2026-10-29 electron: stop Gemini on terminal provider failure
1e3b206 2026-10-31 refactor(runtime): adopt vendored ChatGPT Web 6.1.17 host
90b2fd7 2026-11-01 test(chatgpt): add sanitized live diagnostic probes
2713eac 2026-11-03 electron: stabilize provider routing and ChatGPT DOM continuation
166d634 2026-11-03 fix(chatgpt): keep deferred MCP jobs alive on progress
658d7d9 2026-11-03 refactor(providers): centralize Electron provider catalog
a9c15ba 2026-11-05 fix(gemini): harden Electron provider lifecycle and harvesting
bcf7392 2026-11-06 feat(electron): add MCP-Scanner dashboard controls
```

Remote `origin/main` currently stops at `480f925`; the remaining seven commits are local.

---

## 9. Baseline architecture reconstruction

### 9.1 BackendOS at `7e53120f`

The baseline already had the authoritative state model:

- `SwarmEngine.pending_injections`;
- persisted tab registration;
- `registration_kind`;
- `stream_external_enabled`;
- current task payload;
- task retirement markers;
- stream orchestration;
- manual Client registration handling.

What it did **not** have was a general `bridge_core/hosts/` abstraction.

`git ls-tree` at the baseline contains no:

- `bridge_core/hosts/base_driver.py`;
- `bridge_core/hosts/extension_driver.py`;
- `bridge_core/hosts/electron_driver.py`.

Therefore the old architecture was effectively:

```text
OpenAI request / BackendOS API
        |
        v
openai_bridge + pipeline orchestration
        |
        v
Extension-centric worker/tab assumptions
        |
        v
SwarmEngine authoritative queue/state
        |
        v
Chrome Extension physical browser worker
```

The baseline was stable because only one physical host type had to satisfy the routing/lifecycle assumptions.

### 9.2 Extension at `f87911ef`

The Extension baseline already had:

```text
provider contract / registry
        |
        +-- ChatGPT provider adapter
        +-- Gemini provider adapter
        +-- DeepSeek provider adapter
        |
        v
shared worker runtime
  - session
  - messaging
  - stream
  - notify
        |
        v
background.js orchestration
```

But the registry still hardcoded the exact three providers:

```javascript
const providers = Object.freeze([
    global.SWARM_PROVIDER_CHATGPT,
    global.SWARM_PROVIDER_GEMINI,
    global.SWARM_PROVIDER_DEEPSEEK
].filter(Boolean));

if (providers.length !== 3) {
    throw new Error("Expected 3 providers...");
}
```

Role-to-provider fallback was also explicitly hardcoded in the registry.

The baseline shared worker runtime immediately ACKed `INJECT_PROMPT` and only logged asynchronous injection failures. It did not yet have runtime protocol v2 or the later task-bound failure terminalization behavior.

---

## 10. Current BackendOS host architecture

### 10.1 Stable host-driver contract

`bridge_core/hosts/base_driver.py` now states the intended ownership boundary explicitly:

> Queue persistence, idempotency, and external task lifecycle remain authoritative in `SwarmEngine` and `KernelDispatcher`. Host drivers own only host-specific routing and physical browser/worker lifecycle.

This is the correct boundary.

The driver API includes:

- `resolve_target_tab(...)`;
- `owns_registration_kind(...)`;
- `on_registration_transition(...)`;
- `activate_replacement_route(...)`;
- `recover_missing_target(...)`;
- `provision_worker(...)` when supported;
- `retire_worker(...)`;
- `cancel_task(...)`;
- `get_models(...)`;
- `reset_session(...)`.

The base class intentionally refuses operations whose cross-host semantics have not been normalized.

That is preferable to silently pretending Extension and Electron have identical lifecycle APIs.

### 10.2 Route selection

`bridge_core/hosts/__init__.py` owns route selection.

Important current behavior:

1. `electron_browser_host_enabled == false` -> Extension.
2. `electron_provider_mode` selects `extension` or `electron` only when Electron is enabled.
3. `BACKENDOS_ELECTRON_AUTO_START=0` forces new work to Extension even if stale persisted dashboard settings still say Electron.
4. Existing tab ownership is resolved from the tab's `registration_kind`, not from whatever the dashboard happens to say at that moment.
5. `dual_shadow` is accepted by settings normalization but explicitly rejected by the driver selector as unsupported.

This split correctly distinguishes:

```text
new route selection = current policy/settings
existing route lifecycle = persisted registration owner
```

That is an important invariant and should not be removed.

### 10.3 Production call sites

The host-driver boundary is not dead abstraction code.

Observed production call sites include:

- `openai_bridge.py`
  - Extension provisioning compatibility wrapper;
  - driver-based target resolution.
- `bridge_core/pipeline/kernel_dispatcher.py`
  - host-specific missing-target recovery after authoritative enqueue failure.
- `bridge_core/pipeline/stream_orchestrator.py`
  - registration-owner-aware lifecycle;
  - retirement;
  - cancellation/reset paths;
  - ownership fencing across tab rotation.
- `swarm/endpoints.py`
  - registration transition callbacks;
  - physical retirement routed to the owner host.

### 10.4 Current request flow

```text
Client Harness / OpenAI-compatible caller
        |
        v
/v1/chat/completions
        |
        v
PromptBuilder / request normalization
        |
        v
route_mode resolution
        |
        +-----------------------+
        |                       |
        v                       v
ExtensionHostDriver      ElectronHostDriver
        |                       |
        +-----------+-----------+
                    |
                    v
           KernelDispatcher
                    |
                    v
              SwarmEngine
       authoritative queue/state
                    |
                    v
        registered physical worker
                    |
                    v
          provider web runtime
                    |
                    v
          stream / terminal ACK
                    |
                    v
          StreamOrchestrator
                    |
                    v
                client
```

The key correctness property is that the host driver does **not** become a second authoritative queue/state owner.

---

## 11. Migration correctness by boundary

| Boundary | Baseline | Current | Audit verdict |
|---|---|---|---|
| New route selection | Implicit Extension assumptions | Explicit host driver selection | Improved |
| Existing tab ownership | Registration metadata existed | `registration_kind` selects owner driver | Correct |
| Queue persistence | `SwarmEngine` | Still `SwarmEngine` | Preserved |
| Enqueue semantics | Core pipeline | Still core pipeline | Preserved |
| Physical worker open/close | Extension-specific | Driver-owned | Improved |
| Missing-target recovery | Extension behavior embedded in core | Driver recovery hook | Improved |
| Context rotation | Extension-centric | Owner-driver retirement/activation | Improved |
| Cancellation | Core + Extension path | Owner driver | Improved but complex |
| Models/session reset | Host-specific | Driver operations | Improved |
| Default transport | Extension | Extension | Backward compatible |
| Electron enablement | N/A | Explicit opt-in | Safe default |
| `dual_shadow` | N/A | Config value exists but implementation rejects it | Architectural debt |

---

## 12. Extension architecture: baseline vs current

### 12.1 Provider registry improvement

Baseline registry:

- required exactly three predefined globals;
- hardcoded provider count;
- hardcoded role fallback logic.

Current registry:

- reads providers from `SwarmProviderContractV1.listProviders()`;
- validates contracts dynamically;
- uses provider provisioning metadata / role tokens;
- no longer assumes exactly three providers at registry construction time.

This is a real extensibility improvement.

### 12.2 Runtime protocol improvement

Current Extension adds:

`providers/runtime/swarm-worker-protocol.js`

with:

```text
runtime_protocol = 2
runtime_build = swarm-worker-runtime-v2-task-lifecycle
```

PING now proves not only liveness, but compatibility with the expected runtime revision.

This prevents a live-but-stale content runtime from being mistaken for a correct worker.

### 12.3 Injection failure ownership improvement

Baseline behavior:

```text
INJECT_PROMPT
  -> immediate transport ACK
  -> async provider inject
  -> failure only logged
```

Current behavior:

```text
INJECT_PROMPT
  -> immediate transport ACK preserved
  -> capture task binding
  -> async provider inject
  -> definitive failure terminalized through task-bound stream contract
  -> stale failure ignored if task identity changed
```

This is a major lifecycle correctness improvement.

### 12.4 Remaining Extension monolith

Current line counts:

```text
background.js                                  2896
providers/provider-registry.js                  190
providers/runtime/swarm-worker-runtime.js       254
providers/runtime/swarm-worker-session.js       171
providers/runtime/swarm-worker-messaging.js     225
providers/runtime/swarm-worker-stream.js        203
providers/runtime/swarm-worker-protocol.js       39
gemini-dom-module.js                            989
```

`background.js` still contains 51 occurrences of provider names (`chatgpt|gemini|deepseek`).

Therefore the Extension is **provider-modular at the worker/runtime layer**, but **not fully plugin-modular at the background orchestration layer**.

---

## 13. Electron architecture and snapshot provenance

### 13.1 Electron is intentionally independent

Electron README and source make the contract explicit:

- ChatGPT uses a vendored `codex-chatgpt-web` runtime.
- Gemini and DeepSeek use pinned provider assets inside `external_electron/runtime_assets/providers/`.
- normal Electron runtime does **not** read the sibling Chrome Extension checkout.
- `BACKENDOS_EXTENSION_DIR` cannot redirect production provider assets.

This is good architecture for reproducibility and independent development.

### 13.2 Current pinned provider snapshot

Snapshot:

`runtime_assets/providers/chrome-extension-0f36d587/`

Manifest:

`snapshot.json`

Metadata:

```text
schema_version                 = 2
compatibility_baseline_commit = f87911ef7034b59bdcc4018d4a45cfefbb2b3dbf
source_commit                 = 0f36d58770925b70d1fcb14b0b7ed7875a5016ce
source                         = Chrome_Extension/dist
```

Pinned runtime files:

```text
gemini-dom-module.js
sniffer-injected.js
deepseek_prompt_injector.js
deepseek_stream_monitor.js
deepseek_main_world_inject.js
```

The manifest pins:

- source Git blob IDs;
- build input Git blobs;
- runtime SHA-256 hashes;
- build mode (`javascript-obfuscator` or `copy`).

### 13.3 Snapshot verification result

Command:

```text
node tools\verify-provider-snapshot.js "C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension"
```

Result:

```json
{
  "snapshot": "chrome-extension-0f36d587",
  "compatibility_baseline_commit": "f87911ef7034b59bdcc4018d4a45cfefbb2b3dbf",
  "source_commit": "0f36d58770925b70d1fcb14b0b7ed7875a5016ce",
  "provider_files_verified": 5
}
```

Status: **VERIFIED**.

### 13.4 First audit invocation failure

The first `npm run verify:provider-snapshot` invocation failed with:

`Extension repository path is required and must exist`

This was an audit invocation error, not a product defect. The script explicitly requires either:

- CLI argument `process.argv[2]`; or
- `BACKENDOS_EXTENSION_SOURCE_ROOT`.

After reading the script contract and supplying the real Extension path, the verification passed.

---

## 14. Critical Extension -> Electron provider drift trace

### 14.1 Snapshot is not current Extension HEAD

Electron provider snapshot source:

`0f36d58770925b70d1fcb14b0b7ed7875a5016ce`

Current Extension local HEAD:

`c06b73ced564c50aaa254d7670160d3ce7bd4726`

### 14.2 Which pinned provider sources changed?

From `0f36d587` to `c06b73c`, among the five Electron-pinned provider asset sources:

- `gemini-dom-module.js` — changed;
- `sniffer-injected.js` — no relevant source drift in the pinned asset comparison;
- `deepseek_prompt_injector.js` — no drift;
- `deepseek_stream_monitor.js` — no drift;
- `deepseek_main_world_inject.js` — no drift.

So the current snapshot freshness risk is concentrated in Gemini DOM behavior.

### 14.3 Newer Extension Gemini semantics after the Electron snapshot source

The `c06b73c` Extension change includes, among other behavior:

1. stricter `Dừng` / `Ngừng` / `Stop` / `Cancel` / `Halt` send-vs-stop detection;
2. safer Enter fallback while generating;
3. improved attachment composer readiness deadline handling;
4. detailed submit result shape:
   - `success`;
   - `status`;
   - `definitive`;
   - `submissionAttempted`;
5. richer submit-confirmed vs submit-unconfirmed semantics;
6. current `pending-response` / `model-response` DOM terminal fallback;
7. task identity fencing for fallback harvest;
8. runtime v2 lifecycle/terminal delivery semantics.

### 14.4 What Electron already compensates at host level

Current `external_electron/src/provider-surface.js` contains `GEMINI_HOST_COMPAT_PATCH` and task-scoped DOM logic that covers most of the semantic delta without replacing the pinned asset.

Covered behaviors include:

#### Stop control safety

Electron host patch matches:

```text
Dừng
Ngừng
Stop
Cancel
Halt
dung/ngung + contextual phrase
```

and checks targeted stop selectors instead of a blind page-wide generic button scan.

#### Submit acceptance

Electron does not trust `injectAndSend()` success alone.

It uses task-scoped evidence:

- provider busy-state transition;
- current user-query structural advancement;
- task-owned provider transport start;
- current-turn DOM candidate.

#### Current-turn baseline/correlation

Before submit, Electron records Gemini DOM state and a unique turn token.

It then requires advancement relative to that baseline before accepting same-node or virtualized DOM output.

#### Terminal fallback

Electron's `ProviderWorker`:

- polls task-scoped DOM state;
- streams cumulative DOM snapshots;
- waits for post-stop stability;
- does not treat partial text as terminal evidence;
- classifies quota/provider errors separately from assistant output;
- fails closed if no terminal evidence appears before the long terminal deadline.

#### Provisional transport handling

Current Gemini auxiliary `batchexecute` traffic is treated as provisional and cannot claim task ownership by itself.

This is stronger than simply trusting any provider request.

### 14.5 Semantic delta that remains

The newer Extension `gemini-dom-module.js` changed `waitForAttachmentComposerReady()` so that:

- a timer/poll crossing the nominal deadline gets one final event-loop grace turn;
- a composer that became ready near the deadline can still complete the short stability window instead of being rejected immediately.

The current Electron `GEMINI_HOST_COMPAT_PATCH` does **not** override `waitForAttachmentComposerReady()`.

Therefore Electron still executes the older pinned `0f36d587` attachment readiness implementation for the DOM/image path.

This is the clearest remaining source-level parity gap found in this audit.

Risk surface:

- Gemini prompts containing `[3RD_PARTY_IMAGE:...]` bypass the native short-text path and use the DOM helper;
- an attachment composer that becomes ready exactly around the timeout boundary can behave differently between current Extension and Electron.

Current Electron contract coverage includes:

`Gemini in-band image bypasses native text input and submits via image-aware DOM helper`

but it does not, from the evidence inspected here, prove the exact `waitForAttachmentComposerReady()` deadline-edge semantics introduced in `c06b73c`.

Status: **NOT COVERED / P1 parity gap**.

### 14.6 Why the rest of `c06b73c` need not be copied byte-for-byte into Electron

Do not conclude that Electron must blindly upgrade every Extension runtime file.

Some current Extension semantics are deliberately implemented at a different Electron layer:

| Extension behavior | Electron owner |
|---|---|
| worker runtime protocol v2 | Electron lease/worker runtime, not Extension content runtime |
| inject failure terminalization | `ProviderWorker.runTask()` / `failActive()` |
| Gemini DOM terminal fallback | `ProviderSurface` + `ProviderWorker` |
| task identity fencing | Electron active lease + prepared DOM baseline + turn token |
| provider failure classification | `src/providers/gemini.js` |
| stream terminal stability | Electron terminal timer / settle window |

So parity must be evaluated semantically, not by requiring identical code.

---

## 15. Gemini parity matrix

| Behavior | Extension `c06b73c` | Electron current | Result |
|---|---|---|---|
| `Dừng` / stop detection | Yes | Yes, host compat patch | Covered |
| Do not click Stop as Send | Yes | Yes | Covered |
| Do not Enter while generating | Yes | Yes | Covered |
| Task-scoped submit confirmation | Yes | Yes, independent host evidence | Covered |
| Ambiguous submit remains non-terminal | Yes | Yes, recovery window | Covered |
| `pending-response` tracking | Yes | Yes | Covered |
| `model-response` terminal harvest | Yes | Yes | Covered |
| Same-node continuation correlation | Yes | Yes | Covered |
| DOM partial snapshot streaming | Yes | Yes | Covered |
| Late/stale task rejection | Yes | Yes | Covered |
| Empty transport end while still generating | Bounded fallback | Bounded fallback | Covered |
| Provider quota/error classification | Current Extension behavior | Electron provider classifier | Covered by Electron tests |
| Attachment composer near-deadline grace | Newer implementation | Older pinned asset | **Gap** |
| Runtime protocol v2 | Extension-specific | Electron has separate runtime contract | Not required to match byte-for-byte |

---

## 16. DeepSeek parity

The Electron snapshot uses the same pinned Extension source lineage for DeepSeek assets, and the pinned DeepSeek source files did not show the post-`0f36d587` drift seen in `gemini-dom-module.js`.

Electron also adds host-side DeepSeek lifecycle behavior:

- typed thinking/response merge;
- Continue / retry correlation;
- natural regenerate detection;
- exact task cancellation;
- terminal failure preservation.

Electron contract tests specifically pass for:

- retry delay zero override;
- typed field merge;
- Extension retry-boundary reuse;
- matching-stream Continue;
- retry exhaustion / failure closure;
- cancellation gating.

Static/contract parity is strong.

Live browser parity in this audit: **NOT VERIFIED**.

---

## 17. ChatGPT parity is intentionally a different architecture

This is important: Electron ChatGPT should not be judged as a mirror of Extension ChatGPT.

Current Electron ChatGPT ownership is intentionally separate:

```text
Electron
  -> vendored codex-chatgpt-web 6.1.17 host/runtime
  -> Electron DOM connector selection / model controls
  -> BackendOS MCP/client-tool behavior
```

Gemini/DeepSeek use the pinned Extension asset snapshot.

ChatGPT does not.

Therefore:

- the `f87911ef` Extension ChatGPT baseline remains useful as a behavioral reference;
- but source parity is not the architectural goal;
- Electron ChatGPT needs its own contract/live matrix.

Current Electron contract suite passes tests for:

- connector selection;
- ProseMirror whitespace normalization;
- prompt preservation classification;
- model/effort verification;
- prepared model state;
- unsupported grammar rejection;
- client-tool MCP ingress conflict handling;
- deferred MCP terminal watchdog;
- late trace rejection;
- DOM cumulative stream and terminal correlation;
- grouped-turn response correlation;
- abnormal EOF failure semantics.

Live ChatGPT browser/account parity in this audit: **NOT VERIFIED**.

---

## 18. Known migration regressions that already required fixes

The migration should not be described as “nothing broke.” The history demonstrates otherwise.

### 18.1 Orphaned persisted Electron worker tasks

Commit:

`ec12a59 fix(electron): clear orphaned worker tasks across restarts`

Problem class:

- Backend restart persisted stale `current_task_payload` / pending work;
- new Electron incarnation inherited a dead task;
- worker looked permanently busy or became unavailable.

Architecture lesson:

> physical host incarnation must not inherit in-flight ownership whose transport/client belonged to a dead process.

### 18.2 Gemini submit / terminal regressions

Multiple Electron and Extension fixes addressed:

- false busy detection;
- stop-button confusion;
- prompt inserted but not sent;
- response visible in browser but BackendOS returned `provider_empty` or `provider_failure`;
- terminal event arriving before DOM final commit;
- provisional requests incorrectly claiming a generation.

Architecture lesson:

> provider transport activity is not equivalent to task acceptance, and partial text is not equivalent to terminal completion.

### 18.3 ChatGPT deferred MCP continuation

Commits include:

- `3cd52e1` deferred MCP client tools;
- `6c23f20` runtime dependency completion;
- `b9d532e` shared broker correlation;
- `91ea241` browser continuation preservation;
- `ab7663b` continuation instruction semantics.

Architecture lesson:

> MCP dispatch acknowledgement must remain distinct from client tool completion, and call correlation must survive the provider/browser continuation boundary.

---

## 19. Modularity assessment

### 19.1 BackendOS

Current line counts:

```text
openai_bridge.py                              775
bridge_core/pipeline/kernel_dispatcher.py     470
bridge_core/pipeline/stream_orchestrator.py  4322
bridge_core/hosts/base_driver.py              177
bridge_core/hosts/extension_driver.py         472
bridge_core/hosts/electron_driver.py          534
```

Strengths:

- explicit host-driver contract;
- persisted owner vs new-route policy separation;
- Electron lazy import;
- Extension compatibility preserved;
- host-specific physical lifecycle isolated better than baseline.

Weaknesses:

1. `stream_orchestrator.py` is still a major monolith.
2. Electron-specific and Extension-specific failure semantics still appear in core orchestration.
3. `kernel_dispatcher.py` contains explicit Electron client-tool lane logic.
4. Both host drivers dynamically import `openai_bridge`, creating a reverse dependency from the adapter layer back into a large compatibility/orchestration module.
5. Several lifecycle/state helpers still reach into global `swarm_engine` directly.

Assessment:

**3/5 — meaningful architectural split, not yet cleanly decomposed.**

### 19.2 Extension

Strengths:

- provider contracts;
- provider registry;
- self-registration;
- shared session/messaging/stream/protocol runtime;
- provider-specific adapters.

Weaknesses:

- `background.js` is still 2,896 lines;
- provider-name branching remains in central orchestration;
- some provider launch/provision behavior still relies on registry-specific metadata plus compatibility logic.

Assessment:

**4/5 at provider runtime boundary, 2.5/5 at background orchestration boundary.**

### 19.3 Electron

Current line counts:

```text
src/main.js                      1356
src/provider-worker.js           1411
src/provider-surface.js          1220
src/config.js                     388
src/ui/renderer.js                789
src/ui/provider-catalog.js        114
src/providers/gemini.js            51
src/providers/deepseek.js           55
src/providers/chatgpt.js            16
src/providers/chatgpt-surface.js   520
```

Provider-name occurrence counts in generic modules:

```text
src/main.js              100
src/provider-worker.js   230
src/provider-surface.js  193
src/config.js             99
src/ui/renderer.js         58
```

Strengths:

- centralized provider catalog;
- UI clusters can be generated from catalog metadata;
- provider event normalization has provider-specific modules;
- pinned provider asset provenance is explicit;
- host lifecycle/lease object exists;
- tests prove a fourth provider can be described in UI catalog without editing static HTML.

Weaknesses:

1. `ProviderWorker` is still a provider switchboard, not a generic worker shell with per-provider strategy objects.
2. `ProviderSurface` contains large Gemini/DeepSeek provider-specific DOM/submit logic.
3. `main.js` still knows many provider details.
4. `config.js` carries many provider-specific settings.
5. renderer still contains provider-specific behavior despite catalog extraction.

Assessment:

**2.5/5 — metadata/catalog modularized; execution/lifecycle still branch-heavy.**

---

## 20. How hard is adding a fourth provider today?

### Extension

Likely required work:

1. new provider contract/self-registration file;
2. provider adapter/injector/monitor modules;
3. manifest/content-script/resource registration;
4. background compatibility if provider needs special behavior;
5. provider/runtime tests.

The shared worker runtime is reusable.

### Electron

Today a fourth provider still likely requires touching several generic files:

1. provider catalog/config metadata;
2. `WORKER_ADAPTERS` / event normalization;
3. provider-specific event module;
4. `ProviderSurface` if submit/DOM differs;
5. `ProviderWorker` if acceptance/terminal semantics differ;
6. main/UI settings/model discovery paths;
7. tests.

This is why the current Electron architecture is not yet a plugin-style provider system.

### BackendOS

If the new provider behaves like an existing Electron/Extension worker, core changes can be limited.

But if it introduces distinct terminal/cancellation/client-tool semantics, `stream_orchestrator.py` and/or `kernel_dispatcher.py` are still likely to grow provider-specific branches.

---

## 21. Cross-repository ownership model that should be preserved

The next refactor must preserve this ownership table.

| Concern | Authoritative owner |
|---|---|
| OpenAI-compatible request contract | BackendOS API / pipeline |
| Prompt/tool request normalization | BackendOS |
| Queue persistence | SwarmEngine |
| Task idempotency | SwarmEngine / KernelDispatcher |
| Route policy for new work | BackendOS host selector/settings |
| Existing tab physical ownership | persisted `registration_kind` |
| Extension browser lifecycle | ExtensionHostDriver + Extension |
| Electron browser lifecycle | ElectronHostDriver + external_electron |
| Extension provider runtime | Extension provider/runtime modules |
| Electron Gemini/DeepSeek runtime assets | pinned Electron snapshot + Electron host logic |
| Electron ChatGPT runtime | vendored ChatGPT host/runtime |
| Client tool execution | client harness |
| Deferred client-tool correlation | BackendOS broker / request lifecycle |
| Final client stream | BackendOS stream orchestrator |

Any refactor that moves queue/persistence authority into Electron or Extension would be a regression in architecture.

---

## 22. Current dirty working tree and audit interpretation

The repositories were not clean before this audit.

This matters because there are three different code states:

```text
remote main baseline
        !=
current committed local HEAD
        !=
current dirty working tree
```

All test results in this audit exercised the **current dirty working tree**, not a clean checkout of the committed HEAD.

This is useful because it tests what the next session will actually inherit, but it means:

- do not attribute every passing test solely to the last commit;
- do not use these results as release provenance for `e16de13`, `c06b73c`, or `bcf7392` alone;
- before any commit, inspect/stage by file and preserve unrelated user changes.

---

## 23. Verification evidence from this audit

### 23.1 BackendOS focused host/stream/lifecycle matrix

Command:

```text
.\.venv\Scripts\python.exe -m pytest \
  tests/test_electron_provider_host_routing.py \
  tests/test_native_stream_orchestrator.py \
  tests/test_stream_retry_lease.py \
  tests/test_stream_terminal_ordering.py \
  tests/test_stream_timeout_cleanup.py \
  tests/test_swarm_persistence.py \
  tests/test_backend_os_supervisor.py -q
```

Result:

```text
132 passed, 2 warnings in 2.53s
```

Warnings:

Pydantic v2 deprecation for `req.dict()` in `swarm/endpoints.py`.

Classification:

- tests: **PASS**;
- warning is pre-existing technical debt, not a failure in this audit.

### 23.2 Electron syntax validation

Command:

`npm run check`

Result:

**PASS**.

### 23.3 Electron provider snapshot provenance

Correct command:

```text
node tools\verify-provider-snapshot.js "C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension"
```

Result:

**PASS**, 5 provider files verified against declared source blobs/baseline ancestry and local runtime hashes.

### 23.4 Electron contract suite

Command:

`npm run test:contract`

Result:

```text
# tests 123
# pass 123
# fail 0
```

Notable covered properties include:

- generic provider catalog;
- fourth-provider UI description;
- exact worker provision/retire lifecycle;
- reset/cancel ownership;
- ChatGPT Responses/tool schemas;
- ChatGPT text/tool terminalization;
- Gemini provisional event fencing;
- Gemini DOM current-turn correlation;
- Gemini stale response rejection;
- Gemini empty transport recovery;
- Gemini post-stop stability;
- Gemini submit ambiguity/recovery;
- Gemini image DOM path;
- late event fence;
- renderer loss;
- DeepSeek Continue/retry behavior;
- provider asset snapshot hash/provenance enforcement;
- dashboard route/settings behavior.

### 23.5 Extension targeted syntax + runtime/provider matrix

Syntax checked:

```text
providers/provider-registry.js
providers/runtime/swarm-worker-runtime.js
providers/runtime/swarm-worker-protocol.js
gemini-dom-module.js
```

Result: **PASS**.

Targeted tests:

```text
tests/provider-registry.contract.test.js
tests/swarm-worker-runtime-protocol.test.js
tests/swarm-worker-terminal-delivery.test.js
tests/gemini-adapter-terminal-fallback.test.js
tests/gemini-generation-correlation.test.js
tests/gemini-injection-lifecycle-guard.test.js
```

Result:

```text
# tests 33
# pass 33
# fail 0
```

### 23.6 Diff cleanliness

Commands:

```text
git diff --check
git -C <Extension> diff --check
git -C <Electron> diff --check
```

Result:

All exit `0`.

Extension/Electron emitted CRLF conversion warnings for existing working-copy files. No whitespace error was reported.

---

## 24. What the tests do NOT prove

Passing contract/unit tests do not prove all of the following:

1. current live ChatGPT DOM still matches selectors under the user's account;
2. current live Gemini transport/DOM ordering matches fixtures;
3. current live DeepSeek Continue/regenerate controls match fixtures;
4. real account rate-limit banners are all classified correctly;
5. current dirty dashboard settings hydrate correctly under every startup race;
6. the second client request after a real provider turn never hangs under live browser scheduling;
7. image attachment readiness is parity-equivalent between Extension `c06b73c` and Electron's older pinned `0f36d587` Gemini asset;
8. provider behavior remains correct under browser update after this audit.

Those require live E2E/canary evidence.

---

## 25. Current architectural risks ranked

### P0 — Remote/local provenance ambiguity

Risk:

- remote `main` remains the old stable baseline while local repositories contain the migration.

Failure mode:

- next session assumes `origin/main` contains current migration;
- wrong diff/merge/push strategy;
- accidental large unreviewed publication.

Required control:

- always record local HEAD and `origin/main` before commit/push;
- do not merge/push until current dirty scope is partitioned.

### P0 — Live provider parity not yet proven in this audit

Static and contract evidence is strong, but live provider UI is the actual external dependency.

Required control:

- run a bounded provider matrix before declaring migration stable enough to publish.

### P1 — Gemini snapshot freshness / attachment readiness edge

Risk:

- Electron image path still executes older `waitForAttachmentComposerReady()` semantics.

Required action:

Either:

1. refresh the entire pinned provider snapshot from an explicitly selected Extension commit and update provenance; or
2. port only the missing attachment-readiness semantic into the Electron host compatibility layer with a targeted contract test.

Do **not** dynamically point Electron at the live Extension checkout.

### P1 — Backend stream orchestration monolith

Risk:

- provider/host/client-tool/recovery logic continues accumulating in one 4k-line state machine.

Required action:

extract state-machine owners by concern, not arbitrary helper functions.

Recommended seams:

- provider terminal/error policy;
- host lifecycle/retirement;
- client-tool continuation;
- context rotation;
- stream accumulation/terminal ordering.

### P1 — Host drivers depend back on `openai_bridge`

Risk:

- adapter boundary is not truly one-way;
- circular knowledge makes future host additions harder.

Required action:

move the small shared route/provision/cache contract needed by drivers into a stable bridge service/module that both `openai_bridge` and drivers depend on.

### P1 — Electron provider execution is not strategy-based yet

Risk:

- every new provider adds branches to `ProviderWorker` / `ProviderSurface`.

Required action:

introduce a provider execution strategy contract with explicit hooks such as:

```text
prepareTask
submit
acceptanceEvidence
normalizeEvent
harvestCandidate
terminalPolicy
cancel
reset
```

Generic worker lifecycle should call these hooks instead of switching on provider IDs.

### P2 — `dual_shadow` is a dead public configuration value

Settings normalization accepts it, but route selection rejects it.

Choose one:

- implement it with a defined non-authoritative shadow contract; or
- remove it from user-facing/persisted accepted values until implemented.

### P2 — Cross-repo provider parity is manually maintained

The snapshot verifier proves provenance of the chosen snapshot, but not freshness against current Extension HEAD.

Add a read-only CI/audit command that reports:

```text
snapshot source commit
current Extension target commit
changed pinned source files
semantic/test obligations
```

It should report drift, not silently auto-upgrade assets.

---

## 26. Recommended next-session live parity matrix

Do this before broad refactoring.

### Matrix A — Extension route

For Gemini, DeepSeek, ChatGPT where supported by the current Extension architecture:

1. first text request;
2. second request in same provider session;
3. long response with multiple stream snapshots;
4. cancellation mid-generation;
5. provider error/rate-limit path if safely reproducible;
6. worker/tab reset then new request;
7. backend restart with no stale task ownership.

Gemini additionally:

8. image attachment + prompt;
9. repeated image attachment request;
10. response node virtualization/same-node continuation if observable.

### Matrix B — Electron route

Repeat the same provider matrix.

Add Electron-specific checks:

1. exact worker registration/registration_id transition;
2. renderer close/loss;
3. Electron quit then Backend restart;
4. dashboard route toggled Extension -> Electron -> Extension;
5. no zombie worker task after process restart.

### Matrix C — Client harness / tool continuation

For ChatGPT Electron MCP/client-tool lane:

1. no tools;
2. one client tool;
3. multiple client tools;
4. deferred result;
5. result failure;
6. second user turn after tool completion;
7. cancellation while deferred;
8. backend restart should not resurrect an impossible pending continuation.

### Required evidence per case

Capture:

- request/task ID;
- worker tab ID;
- registration ID;
- provider stream/generation ID when available;
- `snapshot` sequence;
- terminal event;
- completion ACK;
- provider visible final answer;
- client visible final answer/error;
- process cleanup state.

Do not count “web page visibly answered” as sufficient if the client did not receive terminal completion.

---

## 27. Recommended modularization sequence

Do not begin with a giant refactor. Preserve the currently passing behavior.

### Phase 1 — Lock contracts with parity fixtures

Before moving code:

1. add a cross-host route/lifecycle fixture using the same logical task sequence for Extension and Electron;
2. add the missing Gemini attachment-readiness edge fixture to Electron;
3. add second-turn same-session fixture for both hosts;
4. capture terminal failure/cleanup invariants.

### Phase 2 — Extract Electron provider execution strategy

Goal:

`ProviderWorker` owns only generic lease/event scheduling.

Provider modules own:

- submit mechanics;
- acceptance rules;
- event normalization;
- terminal recovery;
- provider error classification.

### Phase 3 — Split Backend stream state machine by ownership

Do not create arbitrary utility files.

Extract cohesive state owners:

1. HostLifecycleCoordinator
2. ClientToolContinuationCoordinator
3. ProviderTerminalPolicy
4. ContextRotationCoordinator
5. StreamAccumulator / terminal ordering

Keep `SwarmEngine` authoritative.

### Phase 4 — Remove reverse driver -> `openai_bridge` dependency

Create one narrow service interface for the shared state/cache/provision behavior the host drivers currently pull from `openai_bridge`.

### Phase 5 — Provider contract synchronization

Define a small cross-repo machine-readable provider metadata contract for:

- canonical ID;
- label;
- worker role/tab ID policy;
- capabilities;
- model-discovery capability;
- transport ownership.

Do **not** put provider DOM code in a shared package.

DOM/runtime code should remain independently versioned because Extension and Electron have different lifecycle environments.

---

## 28. Snapshot refresh policy if chosen

If the next session decides to update Electron from Extension `c06b73c` or later:

1. choose the exact Extension commit;
2. build the Extension deterministically using the expected build inputs;
3. copy all five snapshot files into a **new versioned snapshot directory**;
4. never mutate the existing `chrome-extension-0f36d587` directory in place;
5. update `PROVIDER_ASSET_SNAPSHOT`;
6. create/update `snapshot.json` with:
   - compatibility baseline;
   - source commit;
   - source blobs;
   - build input blobs;
   - runtime SHA-256 hashes;
7. run cross-repository verifier;
8. run Electron contract suite;
9. run live Gemini image/text matrix;
10. only then remove the old snapshot if a separate cleanup task authorizes it.

Rollback is then simply selecting the prior immutable snapshot again.

---

## 29. Do not repeat these investigations next session

The following facts are already established unless the repository changes.

### Provenance

- Backend baseline exists and is ancestor of current local HEAD.
- Extension baseline exists and is ancestor of current local HEAD.
- Backend `origin/main` == `7e53120f...`.
- Extension `origin/main` == `f87911ef...`.
- Electron local snapshot source == `0f36d587...`.
- Electron snapshot baseline == `f87911ef...`.
- snapshot source blobs and runtime hashes validate.

### Architecture

- Backend host-driver boundary is live production code, not dead abstraction.
- `SwarmEngine` remains authoritative for queue/persistence.
- existing tab ownership is based on `registration_kind`.
- new route selection is based on settings/launcher policy.
- Extension remains the default/compatibility route.
- Electron does not dynamically read the Extension checkout.

### Modularity

- Extension baseline was already provider-modular; current commits improve self-registration and task runtime protocol.
- Electron provider catalog is centralized, but execution remains branch-heavy.
- Backend host split is useful, but `stream_orchestrator.py` remains a monolith.

### Current drift

- only `gemini-dom-module.js` among the five pinned provider asset source files has meaningful source drift from Electron snapshot source `0f36d587` to current Extension `c06b73c`.
- Electron host-side logic covers most later Gemini semantics.
- attachment-composer deadline/grace behavior remains the concrete uncovered source-level parity item found by this audit.

### Tests already run in this audit

- Backend focused suite: 132 pass.
- Electron syntax: pass.
- Electron snapshot provenance: pass with explicit Extension path.
- Electron contract suite: 123 pass.
- Extension targeted provider/Gemini/runtime: 33 pass.
- diff checks: pass.

---

## 30. Files to read first next session

### BackendOS

1. `ELECTRON_MIGRATION_BASELINE_TRACE_7E53120F_F87911EF_2026-11-06.md` — this file.
2. `bridge_core/hosts/__init__.py`
3. `bridge_core/hosts/base_driver.py`
4. `bridge_core/hosts/extension_driver.py`
5. `bridge_core/hosts/electron_driver.py`
6. `bridge_core/pipeline/kernel_dispatcher.py`
7. `bridge_core/pipeline/stream_orchestrator.py`
8. `swarm/endpoints.py`
9. `swarm_engine.py`
10. `bridge_core/settings_manager.py`

Useful historical docs:

- `docs/HOST_DRIVER_ARCHITECTURE.md`
- `docs/BASE_7E53120F_CONSOLE_EXTENSION_ELECTRON_ISOLATION_AUDIT_2026-11-01.md`
- `docs/ELECTRON_BACKENDOS_DIFF_BEHAVIOR_AUDIT.md`

Treat historical docs as evidence/history, not current authority when source differs.

### Extension

1. `providers/provider-contract.js`
2. `providers/provider-bootstrap.js`
3. `providers/provider-registry.js`
4. `providers/runtime/swarm-worker-runtime.js`
5. `providers/runtime/swarm-worker-session.js`
6. `providers/runtime/swarm-worker-messaging.js`
7. `providers/runtime/swarm-worker-stream.js`
8. `providers/runtime/swarm-worker-protocol.js`
9. `providers/gemini/gemini-adapter.js`
10. `providers/gemini/gemini-sniffer-bridge.js`
11. `gemini-dom-module.js`
12. `background.js`

### Electron

1. `runtime_assets/providers/chrome-extension-0f36d587/snapshot.json`
2. `src/provider-assets.js`
3. `src/provenance.js`
4. `src/config.js`
5. `src/provider-worker.js`
6. `src/provider-surface.js`
7. `src/providers/gemini.js`
8. `src/providers/deepseek.js`
9. `src/providers/chatgpt.js`
10. `src/providers/chatgpt-surface.js`
11. `src/ui/provider-catalog.js`
12. `tests/contract.test.js`

---

## 31. Recommended first concrete action next session

Do **not** start by refactoring the 4k-line orchestrator.

Start with the smallest unresolved parity risk that has direct user impact:

### Task

Prove or repair Gemini attachment readiness parity between:

- current Extension `c06b73c`; and
- Electron snapshot `0f36d587` + host compatibility layer.

### Reproduction fixture

Create a deterministic fixture where:

1. the attachment composer is initially not ready;
2. it becomes ready just before/at the readiness timeout;
3. the event loop delivers the final visibility update after the nominal deadline;
4. the editor remains stable for the required 150 ms window;
5. verify Extension current succeeds;
6. verify Electron current behavior;
7. if Electron fails, patch the host layer or refresh snapshot according to the snapshot policy above.

This is a narrow, evidence-driven next step and avoids broad refactoring before live parity is locked.

---

## 32. Final acceptance accounting

| Criterion | Status | Evidence |
|---|---|---|
| Exact stable BackendOS baseline identified | VERIFIED | GitHub + local Git |
| Exact stable Extension baseline identified | VERIFIED | GitHub + local Git |
| Baselines are ancestors of current local code | VERIFIED | `git merge-base --is-ancestor` exit 0 |
| Remote main vs local migration state recorded | VERIFIED | local origin refs / branch state |
| Backend migration ownership traced | VERIFIED | host driver source + production call sites |
| Extension compatibility/default route preserved | VERIFIED | settings + launcher + driver selection + tests |
| Electron isolation/provenance traced | VERIFIED | snapshot source + verifier + tests |
| Gemini source drift identified | VERIFIED | Git diff `0f36d587..c06b73c` |
| Electron semantic compensation traced | VERIFIED | provider-surface/worker source + tests |
| Exact attachment-readiness parity | NOT VERIFIED / known gap | Electron pinned old helper; no edge fixture run |
| Focused Backend regression suite | VERIFIED | 132 pass |
| Electron contract suite | VERIFIED | 123 pass |
| Extension targeted runtime suite | VERIFIED | 33 pass |
| Live ChatGPT/Gemini/DeepSeek browser E2E | NOT RUN | outside this audit run |
| Architecture fully modular/plugin-ready | NOT TRUE | documented remaining monoliths/branches |
| Source/worktree preserved | VERIFIED | no production source intentionally modified by this audit |

---

## 33. Final engineering judgment

The stable `7e53120f` + `f87911ef` system was simpler because there was only one real browser host boundary. The current system is necessarily more complex because it supports both Extension and Electron and adds ChatGPT-specific MCP/client-tool flows.

The migration's most important architectural decision was correct:

> keep BackendOS authoritative for logical task state and introduce host drivers for physical ownership, instead of making Electron a second state machine that competes with the Extension/core.

That decision should remain.

The main remaining problem is not that the migration is fundamentally wrong. It is that implementation detail has accumulated faster than the abstraction boundaries have matured:

- Backend stream orchestration is too large;
- Electron provider execution is still too switch-heavy;
- snapshot freshness is manual;
- host drivers still reach back into `openai_bridge`;
- live provider UI remains an external moving target.

Therefore the recommended strategy is:

1. lock current behavior with live parity evidence;
2. close the concrete Gemini snapshot gap;
3. then modularize by state-machine ownership seams;
4. only after that consider publishing/merging the migration branch to remote main.

Do not revert to the old baseline architecture merely because it was simpler. The current host-driver ownership model is the better long-term foundation; the next work should reduce coupling around it rather than remove it.

