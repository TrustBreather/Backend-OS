# PCP Connector Template (v68-compatible)

This is a copy/paste starter for adding a new peripheral connector.

## What you get
- `manifest.yaml`: manifest-driven capability definitions (verbs) + schemas + evidence contracts.
- `template_support.py`: host-pack implementation used by `connector_action` steps.

## How it runs (v68 runtime)
1) LLM/GPT Action calls `/v1/devices/{id}/exec` with `verb_id` and `parameters`.
2) Backend checks the manifest capability exists.
3) `connector_runtime.executor` reads `implementation.steps` for the capability.
4) Each step is either:
   - `cmd_run` / `fs_write` / `fs_read` / `fs_list` -> compiled to kernel PlanStep and executed via `execute_plan()`
   - `connector_action` -> calls a Python function from `runtime.entrypoint`.

## Copy to create a new connector
1) Copy `connectors/template_device` -> `connectors/<your_connector>`
2) Edit `manifest.yaml`:
   - `id`
   - `device_class`
   - `runtime.entrypoint` (can use relative .py path like `connectors/<name>/support.py` or module name like `connectors.<name>.support`)
   - `capabilities` (verb_id, schemas, evidence, risk, steps)
3) Implement the functions referenced by `connector_action spec.action` inside your entrypoint .py
4) Add conformance tests and run them (or exercise via API).

## Notes
- v68 executor compiles: `cmd_run`, `fs_write`, `fs_read`, `fs_list` ✅ (all fixed)
- v68 supports both legacy signature `function(args)` and new PCP v1 signature `action(ctx, req)` ✅ (fixed)
- `verb_id` is now properly passed to connector_action context ✅ (fixed)
- Manifest loader has hardening (anti symlink/path escape/size limit) ✅ (fixed)

## Example Usage

See `examples/requests.json` for example API requests.
