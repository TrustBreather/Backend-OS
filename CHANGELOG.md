# Changelog

All notable changes to this project will be documented in this file.

## [v0.1.0-ui-computer-use-p0] - 2026-06-21

### Added
- **UI Computer Use V2** for reliable LLM interaction.
- `ui.observe` endpoint: returns structured textual UI representation with `ref_id`s, combining accessibility tree and OCR.
- `ui.click_element` endpoint: clicks elements using `snapshot_id` and `ref_id` without guessing coordinates.
- `ui.type_text` endpoint: reliably types text, defaulting to `clipboard_paste` strategy for full Unicode and Vietnamese support.
- `ui.wait_condition` endpoint: efficient polling mechanism for various conditions (e.g., text appears, element appears, window active).
- `ui.verify` endpoint: allows verification of UI states before/after actions.
- `ui.scroll`, `ui.focus_window`, `ui.list_windows` endpoints for additional UI control.
- Snapshot caching with 900s TTL.
- Confidence scoring and pre-action validation routines.
- Updated MCP mappings bridging all the new V2 tools.
- V2 schemas and paths added to `openapi_kernel_only.yaml`.
- Passed 77 unit tests covering V2 modules.

### Preserved
- Backward compatibility: old `ui_snapshot`, `ui_click`, `ui_type` etc. endpoints and tools are intact.
