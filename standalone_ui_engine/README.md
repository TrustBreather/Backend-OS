# Backend-OS UI Engine Standalone Snapshot

This directory is a source snapshot of the Universal GUI Runtime pieces that are ready to evolve outside the larger kernel.

## Included

- `ui_computer_use/`: U-DOM models, perception, geometry parser, safety, execution, verification, seek/heal, action chain, and engine planner/orchestrator.
- `browser_bridge/`: deterministic browser/CDP DOM grounding and browser scroll bridge.
- `ui_automation/`: local screenshot, OCR, UIA, and input simulation adapters used by the engine.
- `api/routers/ui.py`: REST tool surface for observe/find/click/type/wait/verify/scroll/window/seek/heal/surface/action_chain/engine.
- `mcp_sse_router.py`: current MCP tool schema and dispatch adapter snapshot.
- `jobs/`: artifact/event helpers required by perception and API logging.
- `tests/`: unit, engine, browser bridge, real UI, and multi-app matrix harnesses.

## Notes

This snapshot intentionally preserves the current deterministic architecture:

- Development follows `PROJECT_ARCHITECTURE_RULES.md` and
  `UI_ENGINE_ANTI_DRIFT_PLAYBOOK.md`.
- LLM-facing actions use `snapshot_id + ref_id`.
- Relative `rx/ry` is only used inside resolved surfaces/elements.
- No production tool path requires raw screen coordinates from the LLM.
- Browser DOM/CDP fails closed when DevTools is unavailable.
- Planner/scorer/verifier stay separate from endpoint-specific shortcuts.

The MCP router still imports broader kernel tools for non-UI commands. When this snapshot becomes a separate repo, split the UI MCP schema/dispatch from the generic filesystem/terminal/job handlers.

## Useful Environment Variables

- `BROWSER_CDP_PORTS`: comma/range list of CDP ports, default `9222-9249`.
- `BROWSER_CDP_COMMAND_TIMEOUT`: CDP command/WebSocket timeout, default `0.75`.
- `BROWSER_CDP_DISCOVERY_TIMEOUT`: `/json` endpoint discovery timeout, default `0.18`.
- `BROWSER_CDP_SCAN_BUDGET`: implicit CDP scan budget, default `1.75`.
- `BROWSER_CDP_NEGATIVE_CACHE_SECONDS`: short cache when no CDP endpoint is found, default `3.0`.
- `BROWSER_CDP_POSITIVE_CACHE_SECONDS`: cache for a known-good CDP port, default `30.0`.

## Verification Commands

Run from this `standalone_ui_engine/` directory:

```powershell
python -m unittest tests.test_browser_bridge tests.test_engine tests.test_engine_generality tests.test_vnext_runtime
python -m uvicorn app:app --host 127.0.0.1 --port 3210
python -u tests\test_ui_v2_real.py --url http://127.0.0.1:3210
python -u tests\test_ui_multi_app_matrix.py --url http://127.0.0.1:3210 --required-only
```

The standalone `app.py` mounts only the UI engine REST/MCP surface plus the
minimal `/health`, `/v1/jobs`, and swarm ping/SSE endpoints needed by the real
UI test harness.

From the parent kernel repo, equivalent checks are:

```powershell
python -m unittest tests.test_browser_bridge tests.test_engine tests.test_engine_generality tests.test_vnext_runtime
python -u tests\test_ui_v2_real.py --url http://127.0.0.1:3210
python -u tests\test_ui_multi_app_matrix.py --url http://127.0.0.1:3210 --required-only
```
