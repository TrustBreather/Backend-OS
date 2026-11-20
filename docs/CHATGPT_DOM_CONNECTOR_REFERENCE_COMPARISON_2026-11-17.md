# ChatGPT DOM Connector Selection — BackendOS vs. codex-chatgpt-web 6.1.17

**Date:** 2026-11-17 (ICT)  
**Scope:** Read-only comparison of connector selection and recovery, not an implementation decision.  
**Evidence status:** Source-level mechanisms **VERIFIED**; relative live reliability **NOT VERIFIED**.

## Decision and boundaries

The optional `codex-chatgpt-web/6.1.17/full` reference **does automate the ChatGPT DOM**. It is therefore a relevant reference for BackendOS's default Electron `electron_dom` lane, even though the two lanes have separate ownership and interaction mechanisms. Its observable source includes additional defenses against an unhydrated connector menu, a stale connector catalog, keyboard highlight ambiguity, and replacement of the Lexical composer after connector selection.

These defenses are **plausible explanations**, not a demonstrated root cause for the user's observation that the reference runtime fails less often. No controlled side-by-side live workload, failure-rate measurement, or natural `connector_row_missing` reproduction against both runtimes was performed for this comparison. Do not describe the reference as *proven more reliable*.

The existing BackendOS MCP **deferred client-tool results** contract is **out of scope** and must remain unchanged. This audit concerns **pre-send connector menu and composer state**, not MCP tool-result delivery or the turn broker. Do not copy vendor files or switch the default transport to `codex_runtime` on the strength of this document.

## Provenance and source boundaries

- **BackendOS:** `C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated`; branch-specific HEAD observed `b371b91` during this trace. Existing unrelated `.time_watermark` and `bridge_settings.json` changes are preserved.
- **Electron owner:** `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron`; `main` at `99f74eb` (`fix(chatgpt): bounded recovery for missing connector row`), committed before this comparison, **not pushed**. Scope of that commit: `src/providers/chatgpt-dom.js`, `src/providers/chatgpt-surface.js`, `tests/contract.test.js`, `tests/live-chatgpt-tool-continuation-case.js`.
- **Read-only reference:** `external_electron/third_party/codex-chatgpt-web/6.1.17/full/`; its `provenance.json` identifies upstream tag `v6.1.17`, commit `860fa576eb47d9e20d7d8289235bfea94392d2fd`. Compared source: `src/adapters/chatgpt-web/browser-worker.ts`. Supporting source tests: `tests/browser-worker-contract.test.ts`.
- **Architecture authority:** [`ELECTRON_CHATGPT_PROVIDER_INDEPENDENT_RUNTIME.md`](ELECTRON_CHATGPT_PROVIDER_INDEPENDENT_RUNTIME.md) distinguishes default `electron_dom` from optional `codex_runtime`; [`CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md`](CODEX_CHATGPT_WEB_UPSTREAM_SYNC_6_1_17.md) records vendor provenance.

File references and line numbers below are **relative to their respective Electron or reference root**, not to the BackendOS repository. They are source observations at the snapshot above, not live traffic measurements.

## Evidence-backed mechanism comparison

| Boundary | BackendOS Electron `electron_dom` | Reference `6.1.17/full` | Interpretation |
|---|---|---|---|
| Mention trigger | `chatgpt-surface.js:667-685` inserts **`@${connectorName}`** through CDP `Input.insertText` after native composer clear; the configured name in the reported setup is `backend os`. | `browser-worker.ts:167-169,3351-3382` uses Playwright `composer.pressSequentially("@codex", { delay: 25 })` and separately searches for the exact configured app name. | Different native-editing event path and search seed could change mention-menu hydration/visibility. Which works better in this ChatGPT UI is **NOT VERIFIED**. |
| Bounded retries | `chatgpt-surface.js:673-718` makes at most **two** attempts; retries only on `connector_row_missing`, when script cleanup and native cleanup both succeed; waits 150 ms. | `browser-worker.ts:3372-3425` permits **three** complete mention triggers, waiting up to 2.5 seconds for the exact row each time. | A second or third complete trigger may overcome a temporary menu hydration miss. Longer budgets can also increase latency. |
| Stale catalog recovery | No catalog reload is part of the committed missing-row retry path (`chatgpt-surface.js:667-733`). | `browser-worker.ts:3409-3418,5327-5385` classifies a menu showing *other* rows but not the target as potentially stale, then reloads the page and prepares the surface once. Only eligible **new-chat**, **non-multipart**, **local-tools** requests use this route. The three-trigger budget persists across refresh. | This is a concrete **additional recovery branch** in the reference; it is *not* a general retry for missing menus or retained conversations. No evidence yet that this branch matches the user's actual failure. |
| Row activation | `chatgpt-dom.js:976-995,1077-1108` waits up to 3.5 seconds for one matching row, rejects duplicates, and calls `row.click()`, then checks the selected pill. | `browser-worker.ts:3428-3482` requires exactly one matching row, moves keyboard highlight using `ArrowDown` if needed, activates with `Enter`, reacquires the active composer, and checks the selected connector pill. | The reference explicitly addresses its documented hidden 1×1 Chromium viewport and Lexical subtree replacement. This may be useful for a similar observed failure, but is not automatically preferable in the BackendOS viewport. |
| Connector identity and state | `chatgpt-dom.js:957-985,1099-1117` accepts connector-specific attributes plus DOM text/label matching, checks uniqueness, and fails closed on missing/duplicate pill. | `browser-worker.ts:3234-3255` requires exact `data-keyword` or `app-mention-display-name` identity on visible connector elements, rejecting duplicates; `3355-3368` clears a restored draft before attaching another request. | Reference identity validation is narrower. Both paths already enforce a selected-pill precondition; adopting narrower checks requires verifying current ChatGPT DOM variants, not assuming text fallback is wrong. |
| Cleanup and prompt integrity | `chatgpt-dom.js:995-1020` clears composer and verifies empty text / no pill; `chatgpt-surface.js:690-713` requires confirmed cleanup before retry. | `browser-worker.ts:293-350,3303-3335,3483-3493,3511-3561` has a 5-second bounded cleanup, verifies empty editor/no pill, escalates cleanup failure to persistent browser-state error; `3210-3231` verifies complete prompt text before send. | The reference explicitly models failed cleanup as a different error class. BackendOS's committed path also fails closed; **absence of an equivalent recovery guarantee is not established**. |

### Tests that clarify intent (source inspected, not executed in this comparison)

`6.1.17/full/tests/browser-worker-contract.test.ts` contains focused cases for exact pill identity (`1380+`), reacquiring a replaced composer (`1413+`), keyboard highlight before Enter (`1500+`), first-menu hydration miss (`1571+`), stale catalog / unavailable connector fail-closed behavior (`1875+`), and cleanup following cancellation (`2049+`, `2146+`, `2204+`). Those tests describe source-level intended invariants; they do **not** establish a production failure rate.

BackendOS Electron includes connector missing-row recovery and fail-closed tests at `external_electron/tests/contract.test.js:5489+` and `5532+`. Earlier live CDP evidence for commit `99f74eb` includes successful recovery from a **simulated** 4.1-second row disappearance and failure without send after a **simulated** 12-second disappearance; the natural intermittent trigger remains unproven. Do not use these simulated cases as a comparative A/B benchmark.

## What is useful to investigate next (no production change authorized by this audit)

1. **Measure the same boundary on both lanes.** For a repeatable session, capture timestamped event markers without raw prompts/secrets: composer focus; mention command; menu hydration; visible row titles/count; exact-row match; chosen row highlight; click/Enter; selected pill identity; prompt attachment; send acceptance; cleanup. Attribute each trace to transport, commit, ChatGPT account/session, viewport, fresh/retained chat and runtime process.
2. **Isolate variables:** compare `Input.insertText("@backend os")` with sequential keyboard events and a short `@` search seed; separately evaluate one-time catalog refresh, keyboard activation, and composer reacquisition. Use bounded tests with the same connector name and session conditions. A smaller failure count without exposure denominators is not evidence.
3. **Keep failure semantics and state protection.** Any eventual patch must require exactly one matching connector, confirm the pill and full prompt **before send**, abort on duplicate/mismatch, propagate cancellation, and prove composer cleanup before retry. Verify that a reload cannot erase user-owned drafts or persisted side effects; never retry a prompt after ambiguous submission acceptance.
4. **Regression acceptance:** first reproduce the naturally failing trace or a sanitized equivalent fixture; then test `incremental state → menu/representation transition → pre-send validation → terminal/consumer-visible outcome`, including healthy, slow hydration, stale catalog, absent row, duplicate row, cleanup failure, cancellation, and retained-chat paths. Compare failure-path outcomes and latency, not just successful tool callbacks.

## Acceptance accounting for this documentation-only trace

- **VERIFIED:** Temporary Electron commit `99f74eb` exists, with exactly the four files listed above; the local Electron worktree was clean after the commit. Reference source uses DOM automation and implements the mechanisms and bounds cited above. The BackendOS default source uses a separate CDP/DOM selection path.
- **NOT VERIFIED:** Which mechanism explains the reported lower incidence in the reference; live A/B error rate; whether catalog refresh would cure the actual `connector_row_missing` event; any production behavior change after this audit.
- **NOT RUN:** Reference runtime replay, reference test execution, live post-comparison E2E test, changes to MCP deferred client-tool handling.
- **No code changes / no adoption:** This document is an evidence-based comparison and test proposal only. Its creation is not a signal to port the reference or change `electron_dom` semantics.
