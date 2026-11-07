# Electron Dashboard 4000 ms Backend Timeout — Root Cause, Fix, and Runtime Verification

Date: 2026-11-06  
BackendOS workspace: `C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated`  
Electron workspace: `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron`  
BackendOS HEAD observed during verification: `e16de1306faa` on `codex/electron-cdp-browser-host-g0-g2`  
Electron HEAD observed during verification: `bcf739223c9c` on `main`

## 1. Problem statement

The Electron dashboard intermittently reported a cluster of apparently unrelated BackendOS failures:

```text
BackendOS request timed out after 4000 ms /v1/bridge_settings
BackendOS request timed out after 4000 ms /v1/swarm/workers
BackendOS request timed out after 4000 ms /v1/native_grammar/profiles
BackendOS request timed out after 4000 ms /v1/system/mcp-ingress
BackendOS request timed out after 4000 ms /v1/mcp_scanner/status
```

The important observation is that several cheap endpoints failed at the same time as the slower optional control-plane probes. Therefore the initial hypothesis "one MCP probe is slow" was insufficient. The 4000 ms limit was the point where the symptom became visible, not the root cause.

## 2. Acceptance criteria

The fix was evaluated against these observable requirements:

1. A normal Electron session with ChatGPT, Gemini, and DeepSeek must not generate an uncontrolled `/v1/swarm/pending_tasks` request storm.
2. Dashboard refreshes must be single-flight; a slow refresh must not overlap the next scheduled refresh.
3. `/v1/bridge_settings` remains the authoritative settings source. Slow MCP/Scanner probes must not make a successfully loaded settings object appear invalid or writable when it is stale.
4. Optional control-plane probes fail independently rather than collapsing the whole dashboard snapshot.
5. A genuinely hung BackendOS must remain visible as a timeout; no infinite loading state or hidden infinite retry is introduced.
6. Under a live three-provider Electron session, the five dashboard endpoints should remain below the existing 4000 ms client timeout in repeated concurrent rounds. Cheap endpoints should normally have substantial headroom.
7. Reducing idle polling must not materially delay first task pickup.
8. Client-harness tool semantics, provider task ownership, streaming ownership, and MCP tool-result continuation semantics must remain unchanged.

## 3. Pre-fix architecture trace

### 3.1 Electron idle polling rate was too aggressive

`external_electron/src/config.js` previously defaulted `BACKENDOS_ELECTRON_POLL_MS` to 100 ms.

With three providers, each idle provider polled its queue roughly ten times per second:

```text
ChatGPT   ~10 GET /v1/swarm/pending_tasks / second
Gemini    ~10 GET /v1/swarm/pending_tasks / second
DeepSeek  ~10 GET /v1/swarm/pending_tasks / second
-----------------------------------------------
Total     ~30 requests / second while idle
```

This was background control-plane traffic, not useful provider output traffic.

### 3.2 `/pending_tasks` crosses the synchronous auth boundary

The request path is:

```text
Electron ProviderWorker.pollTask()
  -> GET /v1/swarm/pending_tasks?tab_id=...
  -> swarm/endpoints.py
  -> _require_auth_async()
  -> auth_dep(...)
  -> auth/session verifier
```

The verifier has its own cached verification and synchronization. A cache refresh may perform license/trusted-time/hardware work. Direct timing of `verify_license_file()` during diagnosis showed approximately 308 ms on the first sampled call, then roughly 17-42 ms on warm calls.

The main problem was amplification: many poll requests could enter the shared executor and then queue behind the verifier's own synchronization. The work itself was not always slow, but the number of waiting jobs multiplied contention.

### 3.3 Auth contention was real, but not the whole root cause

An important corrective finding was that `/v1/bridge_settings` and `/v1/native_grammar/profiles` do not depend on the same explicit swarm auth path, yet they also became very slow during the failure.

Therefore this incident cannot be explained as "auth verification is slow" alone.

### 3.4 Access logging amplified the stall

`/v1/swarm/pending_tasks` was also emitted as a normal Uvicorn access-log line for every poll. Even after reducing the poll interval to 500 ms, three providers still generate about six poll requests per second.

When the launcher stdout is captured or pipe-backed and the consumer is not draining it quickly enough, repeated formatted access output creates backpressure. During diagnosis, even `/health` became slow in that condition. After draining the attached launcher output backlog, the same live process immediately became substantially healthier.

This is strong evidence that stdout/access-log pressure was an additional runtime amplifier. It was not treated as the sole root cause because request-rate and auth/executor contention were independently demonstrated.

### 3.5 Dashboard refresh overlap was checked separately

`external_electron/src/ui/renderer.js` already had a single-flight guard before this fix:

```text
let refreshing = false
refresh():
  if (refreshing) return
  refreshing = true
  ...
  finally: refreshing = false
```

Therefore overlapping renderer refresh loops were not the source of the request storm. A regression contract now protects this behavior explicitly.

### 3.6 `/v1/system/mcp-ingress` does not directly block the event loop

The MCP ingress status path already offloads its synchronous manager status call with `asyncio.to_thread(...)`. It is slower than simple in-memory/file-backed endpoints, but the statement "mcp-ingress blocks the event loop directly" is not supported by source evidence and is intentionally not used as the RCA.

## 4. Reproduction evidence before the fix

An authenticated concurrent probe of the five dashboard endpoints reproduced severe contention before the changes:

| Endpoint | Pre-fix observed latency |
|---|---:|
| `/v1/bridge_settings` | ~16.1 s |
| `/v1/swarm/workers` | ~18.9 s |
| `/v1/native_grammar/profiles` | ~16.3 s |
| `/v1/system/mcp-ingress` | >20 s / probe timeout |
| `/v1/mcp_scanner/status` | >20 s / probe timeout |

Because cheap endpoints were delayed by an order of magnitude at the same time as optional probes, increasing the Electron client timeout from 4 seconds would only have hidden a systemic stall.

## 5. Applied fixes

### 5.1 BackendOS: serialize explicit async auth offload before the thread pool

File: `swarm/endpoints.py`

Added one event-loop-local async single-flight lock around the explicit `asyncio.to_thread(auth_dep, authorization)` call.

Conceptually:

```text
many HTTP poll coroutines
        |
        v
async lock (wait without consuming worker threads)
        |
        v
one auth_dep job enters thread pool
        |
        v
verifier internal cache / lock
```

This preserves the complete authorization check. It does not bypass or cache authorization in the endpoint. It only prevents high-frequency polling from filling the executor with multiple jobs that are all waiting for the same verifier boundary.

Regression test: `test_swarm_auth_async_gate_keeps_parallel_poll_auth_out_of_threadpool` launches eight concurrent callers and verifies that all complete while the blocking auth function has `max_active == 1`.

### 5.2 Electron: reduce idle queue polling from 100 ms to 500 ms

File: `external_electron/src/config.js`

Changed default polling:

```text
before: default 100 ms, floor 100 ms
after:  default 500 ms, floor 250 ms
```

Normal three-provider idle request rate drops from approximately 30 requests/s to approximately 6 requests/s.

The environment override remains supported. Very aggressive values are clamped to 250 ms.

### 5.3 Electron: preserve first-pickup responsiveness

File: `external_electron/src/provider-worker.js`

`startTimers()` now performs one immediate `pollTask()` before starting the periodic interval. This prevents the safer 500 ms steady-state cadence from adding an avoidable initial delay when a worker starts/restarts.

No provider submission, stream harvesting, task terminalization, or client tool continuation semantics were changed by this patch.

### 5.4 BackendOS: compact high-frequency `/pending_tasks` access logging

File: `bridge_core/console_ribbon.py`

`/v1/swarm/pending_tasks` is now included in the existing compact access-log path set.

The compact filter normalizes the path independently of query strings, so polling for tab `910001`, `910002`, and `910003` shares the same aggregation bucket. Instead of printing every idle poll, the console emits a representative line with an aggregate count such as:

```text
GET /v1/swarm/pending_tasks?tab_id=910003  200 OK ×8
```

This changes console observability volume only. It does not drop HTTP requests, modify their responses, or change queue semantics.

### 5.5 Electron dashboard keeps settings authority independent from optional probes

Files: `external_electron/src/main.js`, `external_electron/src/ui/renderer.js`

The current UI snapshot uses `Promise.allSettled(...)` for:

```text
/v1/bridge_settings
/v1/swarm/workers
/v1/native_grammar/profiles
/v1/system/mcp-ingress
/v1/mcp_scanner/status
```

Settings availability is determined only from the `/v1/bridge_settings` result. Optional probe failure does not invalidate a fulfilled settings result.

The host keeps `lastKnownBridgeSettings` only for stale display. The renderer exposes a separate `settings_state.available` flag and disables saving when the authoritative endpoint is unavailable. Therefore stale settings can be shown for continuity without pretending that they are writable/current.

This separation was already present in the current working tree and was verified during this RCA; it was not replaced with a broader timeout or hidden fallback.

## 6. Intermediate runtime evidence

After auth single-flight and 500 ms Electron polling, but before loading the access-log compaction patch, live concurrent rounds improved drastically but were still not reliably below 4 seconds:

| Round | bridge settings | workers | grammar profiles | MCP ingress | MCP Scanner |
|---|---:|---:|---:|---:|---:|
| 1 | 3105 ms | 5882 ms | 3035 ms | 6534 ms | 2981 ms |
| 2 | 1508 ms | 4379 ms | 1506 ms | 5238 ms | 1551 ms |
| 3 | 62 ms | 2176 ms | 3220 ms | 4220 ms | 3272 ms |

This evidence was important: the first two fixes addressed a major bottleneck, but the 4-second failures were not fully resolved yet.

After draining accumulated launcher stdout on that same runtime, latency dropped substantially, which motivated compacting the high-frequency access path rather than increasing the client timeout.

## 7. Final live verification after loading all patches

The BackendOS runtime was restarted from the current source. Startup evidence showed:

- server process started successfully;
- MCP ingress startup reported `provider=openai_tunnel status=ready ready=True`;
- Electron ChatGPT registered at tab `910003`;
- Electron Gemini registered at tab `910001`;
- Electron DeepSeek registered at tab `910002`;
- `/pending_tasks` log compaction was active (`200 OK ×8` summaries were observed).

An authenticated concurrent probe then ran three rounds against all five dashboard endpoints, with `/health` included as a global stall canary.

### Round 1

| Endpoint | Status | Latency |
|---|---:|---:|
| `/health` | 200 | 2997.9 ms |
| `/v1/bridge_settings` | 200 | 2745.7 ms |
| `/v1/swarm/workers` | 200 | 2815.9 ms |
| `/v1/native_grammar/profiles` | 200 | 2706.7 ms |
| `/v1/system/mcp-ingress` | 200 | 3814.1 ms |
| `/v1/mcp_scanner/status` | 200 | 2764.4 ms |

### Round 2

| Endpoint | Status | Latency |
|---|---:|---:|
| `/health` | 200 | 103.0 ms |
| `/v1/bridge_settings` | 200 | 122.3 ms |
| `/v1/swarm/workers` | 200 | 148.5 ms |
| `/v1/native_grammar/profiles` | 200 | 2638.5 ms |
| `/v1/system/mcp-ingress` | 200 | 2623.1 ms |
| `/v1/mcp_scanner/status` | 200 | 2649.8 ms |

### Round 3

| Endpoint | Status | Latency |
|---|---:|---:|
| `/health` | 200 | 3074.5 ms |
| `/v1/bridge_settings` | 200 | 154.0 ms |
| `/v1/swarm/workers` | 200 | 185.2 ms |
| `/v1/native_grammar/profiles` | 200 | 3023.7 ms |
| `/v1/system/mcp-ingress` | 200 | 3996.6 ms |
| `/v1/mcp_scanner/status` | 200 | 3051.9 ms |

All five Electron dashboard endpoints completed below the existing 4000 ms timeout in all three final concurrent rounds.

The result is materially better than the pre-fix 16-20+ second stalls. However `/v1/system/mcp-ingress` reached 3996.6 ms in one round, so this verification proves the current tested runtime condition, not a broad guarantee that ingress status always has comfortable 4-second headroom under arbitrary host load.

## 8. Verification commands and results

### BackendOS focused regression

```powershell
.\.venv\Scripts\python.exe -m pytest \
  tests\unit\test_console_ribbon.py \
  tests\test_electron_provider_host_routing.py -q
```

Result:

```text
50 passed in 9.75s
```

### BackendOS syntax / diff validation

```powershell
.\.venv\Scripts\python.exe -m py_compile swarm\endpoints.py bridge_core\console_ribbon.py
git diff --check
```

Result: PASS.

### Electron contract verification

Executed on the same Electron source state used for the runtime fix:

```text
npm run check                         PASS
npm run test:contract                 126 passed, 0 failed
git diff --check                      PASS
```

Relevant Electron contract coverage includes:

- default 500 ms poll cadence and 250 ms minimum;
- immediate startup poll behavior;
- dashboard refresh single-flight source contract;
- bounded BackendOS settings request timeout behavior.

## 9. Why the 4000 ms timeout was intentionally not increased

Increasing `BackendClient` timeouts would have made the dashboard appear more tolerant while allowing a shared control-plane stall to persist longer.

The existing timeout remains useful because it distinguishes a slow-but-bounded snapshot from a genuinely stalled backend. The fix instead reduced unnecessary load and contention at the source.

If future evidence shows that `/v1/system/mcp-ingress` alone routinely exceeds 4 seconds after the shared-load fixes, the next investigation should focus on its status computation, subprocess/runtime lookup frequency, and safe short-lived caching. The default response should still not be to globally raise every dashboard timeout.

## 10. Contract and compatibility impact

### Unchanged

- `/v1/chat/completions` contract.
- Client-harness `tools[]` ownership and execution semantics.
- ChatGPT MCP `get_tools` / `action` behavior.
- Tool-call/result correlation.
- Provider stream ownership and terminal semantics.
- Swarm queue payload schema.
- Worker tab IDs and registration semantics.
- MCP-Scanner execution/approval semantics.

### Changed

- Electron idle queue polling cadence only.
- Authentication offload scheduling for explicit swarm endpoint auth calls.
- Console access-log presentation for `/v1/swarm/pending_tasks`.

These changes are reversible and do not require persisted-data migration.

## 11. Rollback

If a regression is observed, the changes can be rolled back independently:

1. Remove `/v1/swarm/pending_tasks` from `_DEFAULT_COMPACT_PATHS` to restore one access line per poll.
2. Restore the previous Electron `pollMs` default if a proven task-pickup regression exists.
3. Remove the async single-flight gate to restore prior auth scheduling.

No database or state-file migration is required for any of these rollbacks.

The recommended rollback order is the reverse of the patch order, while retaining runtime measurements. Do not revert all three simultaneously unless evidence requires it, because that would lose the ability to isolate which boundary caused a regression.

## 12. Acceptance accounting

| Criterion | Status | Evidence |
|---|---|---|
| 1. No uncontrolled idle polling storm | VERIFIED | Default changed 100 ms -> 500 ms; live logs show ~500 ms/provider cadence and compact `×8` summaries. |
| 2. Dashboard refresh single-flight | VERIFIED | Existing renderer guard inspected; Electron contract protects `refreshing` single-flight behavior. |
| 3. `/bridge_settings` remains authoritative | VERIFIED | `Promise.allSettled`, independent `settings_state.available`, stale display cache, save disabled when authoritative settings unavailable. |
| 4. Optional probes fail independently | VERIFIED | Snapshot resolves each probe independently via `Promise.allSettled`; settings availability depends only on settings result. |
| 5. True hangs remain visible | VERIFIED | 4000 ms timeout retained; no infinite retry/fallback introduced. |
| 6. Five dashboard endpoints <4000 ms in live concurrent rounds | VERIFIED for this runtime/session | 3/3 final rounds passed. Worst observed MCP ingress = 3996.6 ms. |
| 7. No significant task-pickup regression | VERIFIED at contract/cadence level; live provider submission not exercised | Immediate first poll is explicit; steady-state queue pickup bound is ~500 ms. No real provider task was intentionally submitted for this latency RCA. |
| 8. Client tool/provider stream ownership unchanged | VERIFIED by diff scope and focused contracts | Patches touch polling/auth scheduling/logging only; no tool or stream contract path changed. |

## 13. Remaining risk / follow-up boundary

`/v1/system/mcp-ingress` is still the slowest probe and one final round landed only 3.4 ms below the 4000 ms Electron timeout. This is not a failure in the tested session, but it is a narrow margin.

If the original timeout banner reappears after this patch under a normally drained launcher console, capture a fresh matrix first. If cheap endpoints remain fast while only MCP ingress is slow, investigate ingress status computation specifically. If `/health` and cheap endpoints slow together again, investigate global event-loop/executor/stdout pressure rather than treating individual endpoint timeouts independently.

## 14. Separate out-of-scope lifecycle defect observed during verification

The Windows backend supervisor previously reported a backend stop as successful while `/health` could still return 200 because listener PID discovery was empty. Exact launcher-owned PIDs had to be inspected to distinguish a live old runtime from a successfully stopped runtime.

This is a lifecycle/observability defect in supervisor stop verification. It is documented here because it can invalidate runtime provenance during debugging, but it is separate from the dashboard 4000 ms latency root cause and was not expanded into this patch set.

## 15. Final diagnosis

The timeout cluster was a cross-layer load amplification problem:

```text
100 ms x 3 provider queue polling
        +
parallel auth offload jobs contending around verifier refresh/locking
        +
high-volume access logging / stdout backpressure
        +
normal slower MCP/Scanner status probes
        |
        v
shared BackendOS responsiveness degradation
        |
        v
multiple unrelated dashboard requests exceed the same 4000 ms boundary
```

The implemented fix reduces the unnecessary background load, serializes the expensive auth boundary before the executor, preserves immediate worker startup pickup, and compresses the highest-frequency access logging. The existing 4000 ms timeout is retained so future real stalls remain observable.
