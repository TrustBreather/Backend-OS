# Project Architecture Rules

This is the project-wide rule for Backend-OS development. It applies before any
module-specific playbook. The goal is to keep modules independently evolvable
without drifting away from the contract-first, boundary-first, test-gated
architecture.

## Core Principles

- Contract-first: public REST, MCP, OpenAPI, model, CLI, file, and event
  contracts define how modules communicate.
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

## Module Ownership

Every change must identify the behavior owner before code is edited.

- `api/**` owns HTTP routing, request/response translation, status codes, and
  public REST compatibility.
- `mcp_sse_router.py` owns MCP tool exposure and dispatch only. It must not own
  UI perception, planning, execution, verification, or app-specific behavior.
- `schemas/**` and model modules own public payload shape, validation, and
  versioned compatibility.
- `ui_computer_use/**` owns Universal GUI Runtime behavior: perception,
  grounding, planning, scoring, safety, execution, verification, trace,
  recovery, stale handling, surfaces, and action chains.
- `browser_bridge/**` owns deterministic browser/CDP discovery and DOM/browser
  grounding. It must fail closed when browser contracts are unavailable.
- `ui_automation/**` owns OS input, screenshot, OCR, UIA, and local desktop
  adapter primitives.
- `jobs/**` owns job state, artifacts, event logging, and durable execution
  metadata.
- `tests/**` owns regression, contract, integration, real UI, and governance
  coverage. Tests must not encode shortcuts into production behavior.
- `standalone_ui_engine/**` is a copied development boundary for independent UI
  engine evolution and must carry the same project rules when intentionally
  refreshed.

### Provider Host Boundary

Provider/browser routing has an additional hard boundary documented in
`docs/HOST_DRIVER_ARCHITECTURE.md`.

- `SwarmEngine` and `KernelDispatcher` remain the shared authoritative data
  plane for queue, persistence, idempotency, task state, and enqueue metadata.
- Host-specific route policy and physical lifecycle belong in
  `bridge_core/hosts/**`, not in shared core.
- New independent work may select a host from current settings. Once a concrete
  tab is registered, its persisted `registration_kind` is authoritative for
  routing, replacement, QA/child work, cancellation, reset, retirement, and
  other physical lifecycle operations.
- Electron OFF must resolve the Extension lane without importing Electron host
  implementation code.
- Extension and Electron route caches are isolated; a host failure must not be
  hidden by silently falling back to the other host.
- Do not fork the shared queue/persistence state machine into per-host copies to
  make host-specific development easier.

When a behavior spans modules, the public contract should connect the modules.
Do not import another module's internals or patch behavior in a router, adapter,
or test fixture just because it is convenient.

## Public Contract Rules

1. Cross-module communication must use public APIs, schemas, events, or stable
   adapter interfaces.
2. REST, MCP, OpenAPI/schema models, tests, and standalone snapshots must be
   updated together when a public UI tool surface changes.
3. No production path may rely on raw screen coordinates from the LLM as the
   normal control interface.
4. No module may add app-specific shortcuts, keyword hacks, or test-string
   branches to bypass the owning planner, scorer, safety, executor, verifier,
   trace, or recovery layer.
5. Breaking changes require an explicit versioned contract and compatibility
   notes.

## State-Changing Action Rules

Every action that changes external or UI state must have:

- preflight validation before execution;
- safety classification and confirmation handling for high-risk operations;
- fail-closed stale, ambiguous, unavailable, and unsafe paths;
- trace entries with enough evidence to diagnose the attempted operation;
- verify the expected state transition or return a clear unverifiable status;
- recovery guidance through `suggested_next`, observe, wait, heal, retry with a
  fresh snapshot, or an explicit user confirmation path.

## Error Contract

Errors must be structured and actionable.

- Use a stable error code, not only free-form text.
- Include `suggested_next` when the caller can recover.
- Prefer explicit statuses such as stale snapshot, ambiguous target, needs
  confirmation, unavailable adapter, timeout, verification failed, or unsupported
  operation.
- Fail closed when confidence, ownership, safety, or verification is insufficient.
- Do not hide failures by returning success without grounding, execution
  evidence, and verification evidence where the operation requires it.

## Required Development Flow

Before code:

1. Name the module that owns the behavior.
2. Name every public contract affected.
3. Name the invariant being preserved: boundary, backward compatibility,
   safety, stale handling, verification, recovery, logging, performance, or
   schema consistency.
4. Name the tests that will be run.

During code:

1. Keep edits in the owning module and its public contract adapters.
2. Use structured schemas and parsers instead of ad hoc string manipulation when
   a contract exists.
3. Add or update unit, contract, integration, real UI, or regression tests based
   on risk and blast radius.
4. Keep standalone snapshots updated when copied modules are intentionally
   refreshed.

After code:

1. Report files changed.
2. Report contracts changed or explicitly say no public runtime contract changed.
3. Report tests run and any skipped verification.
4. Report residual risk.
5. Explain why the change does not break unrelated modules.

Preflight:

1. `tools/preflight.py` must run `tools/check_project_architecture.py` as a
   required gate before commit or push.
2. The architecture checker must fail closed on missing governance files,
   unsynchronized public UI routes/OpenAPI paths, missing UI error recovery
   contracts, and private cross-boundary imports in REST/MCP adapters.

## Review Gate

Reject or revise a change unless all applicable answers are yes:

- Is the behavior implemented in the owning module?
- Are other modules using public contracts instead of internals?
- Are REST, MCP, OpenAPI, models, and tests synchronized for public surface
  changes?
- Are state-changing actions preflighted, safety checked, verified, traced, and
  recoverable?
- Do errors use stable codes, fail closed, and include `suggested_next` when
  recovery is possible?
- Is backward compatibility preserved or explicitly versioned?
- Do tests cover the feature or bug class rather than one hardcoded example?
- Does the change avoid app-specific shortcuts, keyword hacks, raw coordinate
  control paths, and safety/verification bypasses?
- Does `tools/check_project_architecture.py` pass as part of preflight?
