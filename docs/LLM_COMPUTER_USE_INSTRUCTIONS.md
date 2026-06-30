# LLM Computer-Use Instructions

These instructions are intended for the LLM when utilizing the UI Computer Use (V2) capabilities of this Backend OS. 
When interacting with the desktop or applications, strictly adhere to these rules:

Engine development must follow the project-wide rule in
`docs/PROJECT_ARCHITECTURE_RULES.md` and the UI-specific anti-drift rule in
`docs/UI_ENGINE_ANTI_DRIFT_PLAYBOOK.md`.

1. **Always call `ui.observe` first.**
   Before taking any action, always start by observing the current state of the screen.

2. **Never guess coordinates.**
   Do not use raw x,y coordinates or legacy coordinate-based tools (`ui.click`, `ui.click_text`) unless absolutely necessary as a last resort.
   
3. **Prefer `ui.click_element` over `ui.click`.**
   Use `ui.click_element` with the `snapshot_id` and the specific `ref_id` returned from `ui.observe`.

4. **Use `snapshot_id` + `ref_id`.**
   Rely on the structured representation. Identify the element's `ref_id` from the latest `ui.observe` payload.

5. **Handle `STALE_SNAPSHOT`.**
   If an action fails with `STALE_SNAPSHOT`, immediately call `ui.observe` again to get the fresh UI state and new `ref_id`s.

6. **Handle `AMBIGUOUS_TARGET`.**
   If a target is ambiguous, do not guess or click blindly. Ask the user for clarification or choose a more specific `ref_id` based on `nearby_text` and context.

7. **Verify after writing/acting.**
   After write actions (click, type), use `ui.wait_condition` or `ui.verify` to confirm the action succeeded or the screen state transitioned properly.

8. **Safety First: Never submit/send/delete/pay without explicit user confirmation.**
   High-risk actions require confirmation. If you encounter a `NEEDS_CONFIRMATION` status, ask the user to verify before proceeding.

9. **Typing text securely and reliably.**
   Use `ui.type_text` with `strategy="clipboard_paste"` (the default) especially for Vietnamese text, special characters, or multi-line strings. If typing passwords or sensitive information, ensure `is_sensitive=true` to prevent logging.
