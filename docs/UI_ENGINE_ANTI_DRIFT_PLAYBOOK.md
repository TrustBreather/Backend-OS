# UI Engine Anti-Drift Playbook

This is a project rule for any Codex/IDE work that changes the Backend-OS UI engine.
The goal is to keep the engine moving toward a universal, deterministic computer-use
runtime instead of drifting into app-specific scripts, keyword traps, or brittle
coordinate automation.

This playbook extends `docs/PROJECT_ARCHITECTURE_RULES.md`. Apply the project-wide
contract-first, boundary-first, test-gated rule first, then apply the UI-engine
specific constraints below.

## Core Identity

The UI engine is a deterministic grounding and execution runtime for LLM computer-use.
It converts real desktop/browser UI into U-DOM snapshots, lets the LLM reason over
`snapshot_id + ref_id`, executes actions through backend-controlled primitives, and
verifies state transitions.

The engine must remain:

- U-DOM first.
- Snapshot/ref-id based.
- Deterministic by default.
- Safety-gated before execution.
- Verified after execution.
- Recoverable through stale detection, observe, wait, heal, and trace.
- Compatible with REST and MCP schemas.

## Non-Negotiable Contracts

1. Public LLM-facing actions must prefer `snapshot_id + ref_id`.
2. Raw screen `x/y` must not be introduced as a normal production tool path.
3. Relative `rx/ry` is allowed only inside a resolved element, surface, canvas, or region.
4. Observe must return structured U-DOM with roles, labels/text, rects, actions, source,
   confidence, and stable identifiers where possible.
5. Every mutating action must have preflight validation and a verification path.
6. Stale snapshots must fail closed and instruct the caller to observe again.
7. High-risk actions must require confirmation or a valid policy token.
8. REST, MCP, OpenAPI/schema models, and tests must stay aligned.
9. Browser DOM/CDP must fail closed when unavailable. Never emit mock clickable targets.
10. Test fixes must improve the engine contract, not special-case the current test screen.

## Drift That Is Forbidden

Do not add or approve changes that:

- Click, type, drag, or scroll by raw coordinates from the LLM as the primary path.
- Detect a specific app, window title, test string, or DOM text only to pass a case.
- Add keyword shortcuts in orchestrator/router code that bypass planner, safety, execution,
  verification, or trace.
- Turn the engine into a collection of per-app scripts.
- Hide failures by returning `OK` without real grounding, execution evidence, or verification.
- Add VLM/YOLO/OmniParser as a hard dependency for the core path.
- Use OCR text alone as authority when UIA/DOM/geometry evidence contradicts it.
- Change schemas in REST without updating MCP/OpenAPI/tests.
- Treat screenshots as enough proof when ref-id, bbox, or state verification is missing.
- Introduce global sleeps or retry loops to mask coordinate, stale, overlay, or focus bugs.

## Allowed Generalization

These are allowed when they are generic and tested:

- Small intent vocabularies such as click/type/find/observe verbs in planner or scorer.
- Role/action mappings based on UIA, DOM, accessibility, geometry, or surface semantics.
- Configurable budgets, timeouts, caches, and performance guards.
- Browser, UIA, OCR, and geometry adapters that fail closed and report confidence/source.
- App-family handling only when based on stable platform contracts, not a single test title.

Intent words are not forbidden by themselves. They become forbidden when they bypass the
normal candidate pipeline or encode a test/app-specific answer.

## Required Development Flow

Before changing engine behavior:

1. Read the current flow across perception, models, planner/scorer, executor, verifier,
   safety, router, MCP schema, and tests.
2. Identify which layer owns the behavior. Do not patch the wrong layer for convenience.
3. State the invariant being preserved: grounding, safety, stale handling, verification,
   recovery, logging, performance, or schema compatibility.

When implementing:

1. Keep changes close to the owning layer.
2. Prefer general signals: role, action, source, confidence, rect, topology, DOM/UIA state,
   geometry, focus, and verified state changes.
3. Add tests that would fail for the bug class, not only for the observed example.
4. Preserve backward compatibility unless the task explicitly authorizes a breaking change.
5. Keep standalone snapshot files in `standalone_ui_engine/` updated when core UI engine
   source is intentionally copied for independent development.

Before accepting:

1. Run relevant unit tests.
2. Run focused real UI tests for the changed endpoint/category.
3. For broad behavior changes, run the full real UI suite and multi-app matrix.
4. Check that latency did not regress into blocking scans, sleeps, or retries.
5. Confirm no result JSON, screenshots, bytecode, or transient artifacts are committed.

## Minimum Test Expectations

Use the narrowest set that covers the change, then expand with risk:

- Unit: `python -m unittest tests.test_browser_bridge tests.test_engine tests.test_engine_generality tests.test_vnext_runtime`
- Focused real: `python -u tests\test_ui_v2_real.py --url http://127.0.0.1:3210 --category <category>`
- Full real: `python -u tests\test_ui_v2_real.py --url http://127.0.0.1:3210`
- Matrix: `python -u tests\test_ui_multi_app_matrix.py --url http://127.0.0.1:3210 --required-only`

Expected baseline should remain zero failures, with skips only for documented environment
conditions.

## Review Checklist

Reject or revise the change unless all answers are yes:

- Does the LLM still operate through U-DOM/ref-id rather than raw coordinates?
- Does the change work across app classes, not only one title/string/component?
- Does planner/scorer own intent logic, executor own input, verifier own result checks,
  and router/MCP only expose the contract?
- Are stale, overlay/focus, high-risk, and ambiguous-target paths still fail-closed?
- Is there evidence from tests or screenshots/state checks for real UI behavior?
- Are REST/MCP/OpenAPI/schema surfaces consistent?
- Is the standalone UI engine snapshot still representative if core files changed?
