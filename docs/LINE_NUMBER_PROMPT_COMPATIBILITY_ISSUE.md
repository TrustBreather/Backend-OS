# Compatibility line-number prompts — investigation and fix

Status: **RESOLVED LOCALLY — verification complete for the covered contract; live client/browser parsing not run**

Date: 2026-10-20

## Scope

This issue covers the `Compatibility: Add line numbers to tool prompts` feature
across both repositories:

- BackendOS: `C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated`
- Chrome Extension: `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension`

The Extension owns the Dashboard control and sends the setting to
`POST /v1/bridge_settings`. BackendOS owns the prompt transformation and is
the only layer that inserts `L1:`/`L2:` markers.

No raw user prompt, token, cookie, or chat transcript is stored in this report.

## Acceptance contract

1. With `inject_line_numbers=true`, each preserved line in the cleaned
   turn/tool-content block receives a 1-based `L<n>:` prefix.
2. The original content and line ending remain lossless for the supported
   `LF`, `CRLF`, blank-line, Unicode, and trailing-newline cases. A final
   newline does not create a fictitious extra content line.
3. Telegram transport headers and `[message_id: N]` footers are metadata, not
   content, and therefore are not assigned line numbers. Whitespace around a
   footer must not change that result.
4. `inject_line_numbers=false` leaves the cleaned content unnumbered.
5. The Extension reads the backend value exactly: only an explicit `false`
   disables the toggle; an absent value keeps it enabled. A change posts the
   boolean value without coercing it to a string.
6. Unicode tool-result frames remain unnumbered because adding `L<n>:` to the
   reserved frame markers would change the parser/wire representation.
7. `L<n>` is intentionally relative to the cleaned turn/tool-content block.
   It is not the absolute line number of the complete provider prompt, which
   may contain system instructions, tool guidance, QA text, or pending
   injections before the turn input.

## Runtime/data-path trace

```text
Extension Dashboard checkbox
  -> GET /v1/bridge_settings
  -> POST /v1/bridge_settings { inject_line_numbers: boolean }
  -> bridge_core/settings_manager.py normalization/persistence
  -> OpenAI request message history
  -> MessageNormalizer selects the last content/tool-result frame
  -> PromptBuilder.clean_user_message()
  -> `PromptBuilder` calls `add_line_numbers()` when enabled and not a Unicode frame
  -> ctx.final_prompt
  -> KernelDispatcher enqueue payload.text
  -> provider tab receives the prompt
```

The Extension does not independently renumber text. This prevents a browser
side transformation from disagreeing with the authoritative BackendOS prompt
payload.

## Baseline investigation

The existing implementation in `bridge_core/utils.py` used
`splitlines(keepends=True)`, which was correct for the tested line-boundary
cases. The prompt builder also intentionally numbers only the turn content,
then adds system/pending wrapper text around it. That is correct for the
relative-line contract above and avoids making a model's file reference depend
on the size of the system prompt.

The chaos matrix covered:

| Case | Result before fix |
|---|---|
| Single line | Correct |
| LF and CRLF | Correct |
| Blank and leading-blank lines | Correct |
| One or two trailing newlines | Correct; no fictitious final line |
| Unicode marker-looking text | Correct; content unchanged except prefix |
| Telegram header/footer | Header removed; footer failed when trailing whitespace followed it |
| Pending/system wrapper | `L1` correctly remained relative to turn content, not absolute prompt line |

The concrete defect was:

```text
raw:     Telegram header + first line + second line + "[message_id: 7]  "
actual:  L1: first, L2: second, L3: [message_id: 7]
expected: L1: first, L2: second
```

Because the footer regex was anchored directly after `]`, trailing spaces,
tabs, or line endings prevented metadata removal. An agent could consequently
receive a shifted/extra content line and patch the wrong line.

## Patch

### BackendOS

- Made the `add_line_numbers` contract explicit in its docstring.
- Kept `splitlines(keepends=True)` unchanged because it is the correct
  lossless line-boundary operation for the covered prompt content.
- Hardened `clean_user_message` so a `[message_id: N]` footer is removed with
  surrounding horizontal/CRLF whitespace before line numbering.
- Added `tests/test_line_number_compatibility.py` with a parameterized chaos
  matrix and the metadata regression case.

### Chrome Extension

- Clarified the Dashboard copy so users know that `L<n>` refers to the
  turn/tool-content block, not the complete system-wrapped prompt.
- Added `tests/line-number-compatibility.test.js`, which executes the actual
  Dashboard script in jsdom and verifies the GET/POST toggle contract plus the
  visible UI contract.

No change was made to the existing user-owned `bridge_settings.json`; its
current `inject_line_numbers=false` value remains preserved. The setting can be
re-enabled from the Dashboard when the client parser supports the markers.

## Verification evidence

### BackendOS

- `\.venv\Scripts\pytest.exe -q tests/test_line_number_compatibility.py`
  → **15 passed**, including a deterministic 256-case chaos matrix and
  PromptBuilder integration cases.
- Existing focused baseline before the patch:
  `\.venv\Scripts\pytest.exe -q tests/test_manual_prompt_fastpath.py tests/test_native_tool_result_frames.py tests/unit/test_openai_bridge_settings.py`
  → **46 passed**.
- Full unit suite after the patch:
  `\.venv\Scripts\pytest.exe -q tests/unit` → **107 passed, 11 warnings**.
  The warnings are existing unknown-mark/deprecation warnings and did not fail
  the run.
- `git diff --check` → **PASS**.

The existing Unicode frame regression remains relevant: its test asserts that
`L1: ⟶tool_result` is absent and the frame markers remain parseable.

### Chrome Extension

- `node --test tests/line-number-compatibility.test.js`
  → **3 passed, 0 failed**.
- `node --check dashboard.js` and `node --check background.js`
  → **PASS**.
- Existing provider injection-order and provider-registry contracts:
  **2 passed, 0 failed; 88 registry cases verified**.
- Comprehensive provider simulation:
  `node tests/run-tests.js` → **25/25 assertions passed** across DeepSeek,
  Gemini, and ChatGPT adapter contexts.
- `git diff --check` → **PASS**, with only the pre-existing `manifest.json`
  LF/CRLF warning.

The jsdom run prints the existing environment warning that
`HTMLMediaElement.pause()` is not implemented; it does not affect the three
line-number assertions and the test exits 0 with no unhandled async activity.

## Acceptance accounting

| Criterion | Status | Evidence |
|---|---|---|
| 1. 1-based markers on each cleaned content line | **VERIFIED** | Backend parameterized test, 8 content variants plus 256 deterministic chaos cases |
| 2. Preserve line content/endings and no fictitious trailing line | **VERIFIED** | Backend LF/CRLF/blank/trailing-newline assertions |
| 3. Metadata never numbered with surrounding whitespace | **VERIFIED** | Backend Telegram/message-id regression test |
| 4. OFF leaves cleaned content raw | **VERIFIED** | New PromptBuilder OFF integration case plus existing fast-path/settings coverage |
| 5. Extension GET/default/POST boolean contract | **VERIFIED** | Actual `dashboard.js` jsdom test, 3 passing subtests |
| 6. Unicode frame parser representation preserved | **VERIFIED** | Existing `test_native_tool_result_frames.py` focused suite |
| 7. Relative rather than absolute wrapper-line semantics documented | **VERIFIED** | Prompt-builder source trace, Dashboard copy, issue contract |

## Remaining limits

- **NOT RUN:** a live browser/provider client session with line numbering
  enabled. This task verifies the payload and Dashboard contract; it does not
  prove every third-party client accepts `L<n>:` markers.
- **NOT VERIFIED:** a live agent patch operation that consumes a real file
  payload and applies an edit at a referenced line. The filesystem/tool
  line-number APIs are separate from this prompt-prefix feature.
- **NOT VERIFIED:** release/build artifact provenance for a packaged Extension;
  the source worktree tests were run directly.

## Workspace safety

Pre-existing dirty files in both repositories were preserved. No commit, push,
runtime restart, browser automation, or destructive operation was performed by
this investigation.
