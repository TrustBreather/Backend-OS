# Compatibility line-number prompts — investigation and fix

Status: **RESOLVED — newline-content line-number contract verified; live client/browser parsing not run**

Date: 2026-10-20

## Follow-up: structured tool-result line references (2026-11-10)

The earlier prompt-level line-prefix contract is superseded. The current
contract numbers content from its actual newline boundaries; it does not number
the generated prompt envelope or depend on a particular result schema.

The authoritative fix walks serialized result values and plain text with one
generic transform. It adds only the number (`1`, `2`, `3`, ...) after literal
`\\n` tokens; actual LF/CRLF/CR content is left untouched. It does not add a
pipe, padding, or separator, and does not inspect tool names/field names/envelopes.
Blank literal lines remain unchanged while the counter advances across them.
Structured results are serialized first and then annotated, while provenance
prevents `PromptBuilder` from processing the serialized result a second time.
Native frame markers and grammar delimiters remain unchanged.

`clean_user_message()` no longer calls `strip()`: preserving leading/trailing
content is part of this boundary contract, so line-reference generation cannot
silently remove an actual newline or spaces from the payload before annotation.

## Scope

This issue covers the `Compatibility: Add line numbers to tool prompts` feature
across both repositories:

- BackendOS: `C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated`
- Chrome Extension: `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension`

The Extension owns the Dashboard control and sends the setting to
`POST /v1/bridge_settings`. BackendOS owns the prompt transformation and is
the only layer that inserts newline-content numbers.

No raw user prompt, token, cookie, or chat transcript is stored in this report.

## Acceptance contract

1. With `inject_line_numbers=true`, text containing literal `\\n` delimiters
   receives the corresponding number immediately after each non-blank token
   segment; actual newline content remains unchanged, blank literal lines
   remain unchanged, and the prompt/result envelope is not prefixed as a whole.
2. The original content and line ending remain lossless for the supported
   `LF`, `CRLF`, blank-line, Unicode, and trailing-newline cases. A final
   newline does not create a fictitious extra content line.
3. Prompt content that happens to look like retired Telegram metadata, such as
   `[Telegram ...]` or `[message_id: N]`, is preserved as ordinary content and
   is numbered only when its own text contains newline boundaries.
4. `inject_line_numbers=false` leaves the cleaned content unnumbered.
5. The Extension reads the backend value exactly: only an explicit `false`
   disables the toggle; an absent value keeps it enabled. A change posts the
   boolean value without coercing it to a string.
6. Native tool-result frame markers and delimiters remain unnumbered, while
   line markers may appear inside decoded payload values without changing the
   parser/wire representation.
7. `N` is relative to each decoded multiline text value. It is not the absolute
   line number of the complete provider prompt, which may contain system
   instructions, tool guidance, QA text, or pending injections.

## Runtime/data-path trace

```text
Extension Dashboard checkbox
  -> GET /v1/bridge_settings
  -> POST /v1/bridge_settings { inject_line_numbers: boolean }
  -> bridge_core/settings_manager.py normalization/persistence
  -> OpenAI request message history
   -> MessageNormalizer selects the last content/tool-result frame, numbers decoded multiline text, and serializes structured results
   -> PromptBuilder.clean_user_message() (outer-whitespace normalization only)
   -> `PromptBuilder` applies the same newline-content transform to plain text and leaves normalized envelopes unchanged
  -> ctx.final_prompt
  -> KernelDispatcher enqueue payload.text
  -> provider tab receives the prompt
```

The Extension does not independently renumber text. This prevents a browser
side transformation from disagreeing with the authoritative BackendOS prompt
payload.

## Baseline investigation

The previous implementation used a prompt-level `1:` prefix helper. It is no
longer used by prompt assembly. The current helper operates on the text/value
being sent and only emits markers when it sees actual newline content; system,
tool, QA, pending, and native-frame wrappers are not numbered as a whole.

The structured-result boundary is handled before serialization, so escaped
newline sequences are not mistaken for prompt-level line boundaries and the
surrounding structure remains unchanged.

The chaos matrix covered:

| Case | Result before fix |
|---|---|
| Single line | Correct |
| LF and CRLF | Correct |
| Blank and leading-blank lines | Correct |
| One or two trailing newlines | Correct; no fictitious final line |
| Unicode marker-looking text | Correct; content unchanged except prefix |
| Telegram-looking header/footer | Legacy cleanup removed or partially retained it; this was the retired integration residue |
| Pending/system wrapper | `1` correctly remained relative to turn content, not absolute prompt line |

The concrete defect was:

```text
raw:     Telegram header + first line + second line + "[message_id: 7]  "
actual:  1: first, 2: second, 3: [message_id: 7]
expected: 1: first, 2: second
```

Because the footer regex was anchored directly after `]`, trailing spaces,
tabs, or line endings prevented metadata removal. An agent could consequently
receive a shifted/extra content line and patch the wrong line. The follow-up
cleanup removes this transport-specific behavior entirely instead of extending
the legacy parser.

## Patch

### BackendOS

- Added the generic newline-content transform and kept the old helper out of
  prompt assembly.
- Reduced `clean_user_message` to generic outer-whitespace normalization.
- Removed the retired Telegram-specific header/footer stripping and
  `extract_sender_info` prompt identity injection.
- Updated `tests/test_line_number_compatibility.py` to prove Telegram-looking
  text is preserved and numbered as ordinary user content.

### Chrome Extension

- Clarified the Dashboard copy so users know that `<n>` refers to the
  turn/tool-content block, not the complete system-wrapped prompt.
- Added `tests/line-number-compatibility.test.js`, which executes the actual
  Dashboard script in jsdom and verifies the GET/POST toggle contract plus the
  visible UI contract.

No change was made to the existing user-owned `bridge_settings.json`; its
current `inject_line_numbers=false` value remains preserved. The setting can be
re-enabled from the Dashboard when the client parser supports the markers.

### Telegram compatibility boundary

The current BackendOS and Extension repositories contain no active Telegram
bot, endpoint, dependency, token configuration, or service. The cleanup does
not remove unrelated provider `message_id` fields, such as DeepSeek stream
metadata; it removes only the old prompt-side Telegram interpretation.

## Verification evidence

### BackendOS

- `\.venv\Scripts\pytest.exe -q tests/test_line_number_compatibility.py`
  → **16 passed**, including a deterministic 256-case chaos matrix and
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
`1: ⟶tool_result` is absent and the frame markers remain parseable.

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
| 3. Telegram-looking text is preserved as ordinary numbered content | **VERIFIED** | Backend helper and PromptBuilder integration tests |
| 4. OFF leaves cleaned content raw | **VERIFIED** | New PromptBuilder OFF integration case plus existing fast-path/settings coverage |
| 5. Extension GET/default/POST boolean contract | **VERIFIED** | Actual `dashboard.js` jsdom test, 3 passing subtests |
| 6. Unicode frame parser representation preserved | **VERIFIED** | Existing `test_native_tool_result_frames.py` focused suite |
| 7. Relative rather than absolute wrapper-line semantics documented | **VERIFIED** | Prompt-builder source trace, Dashboard copy, issue contract |

## Remaining limits

- **NOT RUN:** a live browser/provider client session with line numbering
  enabled. This task verifies the payload and Dashboard contract; it does not
  prove every third-party client accepts `<n>:` markers.
- **NOT VERIFIED:** a live agent patch operation that consumes a real file
  payload and applies an edit at a referenced line. The filesystem/tool
  line-number APIs are separate from this prompt-prefix feature.
- **NOT VERIFIED:** release/build artifact provenance for a packaged Extension;
  the source worktree tests were run directly.
- **INTENTIONAL BREAKING CHANGE:** clients that still depend on the retired
  `[Telegram ...]` transport envelope will now see that envelope as ordinary
  prompt content. Such a client must migrate or remain on an older release.

## Workspace safety

Pre-existing dirty files in both repositories were preserved. The original
line-number change and this numeric-marker follow-up are committed separately;
unrelated local changes remain unstaged. No runtime restart, browser
automation, or destructive operation was performed for this format change.

## Follow-up verification

- `pytest -q tests/test_line_number_compatibility.py` -> **25 passed**.
- `pytest -q tests/test_native_tool_result_frames.py tests/test_tool_result_grammar_reminder.py` -> **28 passed**.
- `pytest -q tests/test_manual_prompt_fastpath.py tests/test_context_compaction_turns.py tests/unit/test_openai_bridge_settings.py` -> **63 passed**.
- `pytest -q tests/test_aecon_matrix.py tests/test_aecon_deep_matrix.py` -> **301 passed**.
- `py_compile` for all changed Python source/tests -> **PASS**.
- `git diff --check` for the changed line-number files -> **PASS**.
- Live browser/provider replay and packaged-artifact verification remain **NOT RUN**.
