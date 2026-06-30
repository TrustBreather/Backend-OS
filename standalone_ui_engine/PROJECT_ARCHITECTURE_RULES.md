# Project Architecture Rules

This standalone snapshot follows the same project rule as the parent Backend-OS
kernel. Keep this file with the snapshot so independent development does not
lose the contract-first, boundary-first, test-gated architecture.

## Core Principles

- Contract-first: public REST, MCP, OpenAPI, model, file, and event contracts
  define how modules communicate.
- Boundary-first: behavior belongs to the module that owns the domain, not to
  the caller that happens to expose it.
- Test-gated: behavior changes must include tests that cover the bug class or
  feature contract before they are accepted.
- Deterministic by default: avoid hidden heuristics, app-specific shortcuts,
  keyword hacks, and state-changing bypass paths.
- Fail-closed: ambiguous, stale, unsafe, or unverifiable operations must stop
  with a structured error and `suggested_next`.
- Backward compatible: existing public contracts stay valid unless a breaking
  change is explicitly versioned.

## Standalone Module Ownership

- `api/routers/ui.py` owns HTTP routing and public REST compatibility.
- `mcp_sse_router.py` owns MCP tool exposure and dispatch only.
- `ui_computer_use/**` owns perception, grounding, planning, scoring, safety,
  execution, verification, trace, recovery, stale handling, surfaces, and action
  chains.
- `browser_bridge/**` owns deterministic browser/CDP discovery and DOM/browser
  grounding.
- `ui_automation/**` owns OS input, screenshot, OCR, UIA, and local desktop
  adapter primitives.
- `jobs/**` owns job state, artifacts, event logging, and durable execution
  metadata.
- `tests/**` owns regression, contract, integration, real UI, and governance
  coverage.

## Required Rules

1. Cross-module communication must use public APIs, schemas, events, or stable
   adapter interfaces.
2. REST, MCP, schema models, and tests must be updated together when a public UI
   tool surface changes.
3. No production path may rely on raw screen coordinates from the LLM as the
   normal control interface.
4. No module may add app-specific shortcuts, keyword hacks, or test-string
   branches to bypass planner, scorer, safety, executor, verifier, trace, or
   recovery.
5. Breaking changes require an explicit versioned contract and compatibility
   notes.
6. State-changing actions need preflight, safety classification, fail-closed
   handling, trace, verification, and recovery guidance.
7. Errors need stable codes and `suggested_next` when the caller can recover.

## Required Development Flow

Before code, name the behavior owner, affected public contracts, preserved
invariants, and tests to run. After code, report files changed, contracts
changed, tests run, residual risk, and why unrelated modules remain unaffected.

Preflight in the parent kernel must run `tools/check_project_architecture.py` as
a required gate so standalone snapshots do not drift from public UI contracts,
error recovery contracts, or REST/MCP boundary rules.
