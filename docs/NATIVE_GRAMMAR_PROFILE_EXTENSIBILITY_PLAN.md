# Native Grammar Profile Extensibility Plan

Status: Phase 1-3 implemented; third grammar profile not yet registered

Owner: BackendOS Bridge / Chrome Extension

Baseline audited: BackendOS c08ba38; Chrome Extension dbc992d

Last audited: 2026-10-15

## 1. Objective

Make adding a native grammar profile after Standard and Beta predictable, reviewable, and reversible.

The target is not merely to add another string such as gamma. A new profile must remain consistent across:

- persisted settings and validation;
- dashboard display and selection;
- system-prompt/schema rendering;
- native parsing and error messages;
- stream, harvest, recovery, and non-stream paths;
- AECON output compression syntax;
- worker handoff and QA compatibility boundaries;
- tests, provenance, migration, and rollback.

The implementation must keep use_native_grammar_batch_mode orthogonal to the profile. A profile chooses the grammar dialect; Batch ON/OFF chooses whether the batch/scope productions are enabled for the active user request.

## 2. Current evidence and baseline

### 2.1 Repositories

| Repository | Branch | Current remote | State |
|---|---|---|---|
| BackendOS | main | c08ba38 | Pushed; unrelated local dirty files preserved |
| Chrome Extension | feature-native-grammar-toggle | dbc992d | Up to date; only pre-existing untracked artifacts remain |

The profile plan is intentionally scoped to the two repositories above. No history rewrite, force push, or destructive cleanup is part of this plan.

### 2.2 Current runtime settings

The audited local configuration is:

    {
      "use_native_grammar_protocol": true,
      "use_native_grammar_batch_mode": false,
      "native_grammar_syntax_version": "beta"
    }

This means the active request should use Beta direct grammar, not Beta batch grammar.

### 2.3 Current profile authority

The canonical profile constants and allowlist are in bridge_core/settings_manager.py:

- NATIVE_GRAMMAR_SYNTAX_STANDARD = "standard";
- NATIVE_GRAMMAR_SYNTAX_BETA = "beta";
- _NATIVE_GRAMMAR_SYNTAX_VERSIONS contains only those two values;
- normalize_native_grammar_syntax_version() converts unknown values to Standard.

The last behavior is the main extensibility risk: an unsupported future profile is silently downgraded instead of rejected with provenance-preserving feedback.

### 2.4 Current prompt path

bridge_core/prompt_formatter.py currently:

1. reads native_grammar_syntax_version;
2. normalizes it;
3. computes native_grammar_is_beta;
4. selects Standard-vs-Beta branches;
5. independently passes use_native_grammar_batch_mode into schema rendering.

The prompt has shared headers/footers, but the core profile selection is still represented by is_beta and if beta else Standard branches.

### 2.5 Current parser path

bridge_core/parsers.py uses the normalized version to compute is_beta. Standard and Beta behavior is spread through parser transitions, including:

- CDATA closure rules;
- array item markers;
- implicit versus explicit scope termination;
- nested object-array behavior;
- error messages.

The recent batch fix added a shared allow_batch policy gate. The user-request stream paths pass the setting through normal, harvest, recovery, and non-stream parsing. This is the correct separation for Batch ON/OFF, but the profile dialect itself remains binary Standard/Beta.

### 2.6 AECON boundary: downstream result normalization

AECON is not the native tool-call parser. bridge_core/pipeline/message_normalizer.py invokes it after tool results have been merged, when output compression is enabled. Its job is to reduce repeated paths, aliases, repeated lines, and error text before the result is placed back into the model context.

The old implementation had one hidden coupling: message_normalizer.py passed native_grammar_syntax_version into bridge_core/aecon.py, and the path-factorization helper treated the request profile as its output codec:

- Standard-style factorization used @@+ path = ..., + ..., and no explicit @@end;
- Beta-style factorization used @@+ path = ..., += ..., and @@end.
- Unicode profiles were incorrectly forced through the Beta branch, even though their prompt contract says to emit complete item values and not use prefix/suffix factoring.

Therefore AECON is a downstream compatibility boundary, not a primary profile-selection dependency. A new profile does not automatically require a new AECON implementation. It requires an AECON review:

1. If the compressed representation is profile-neutral, decouple it from the active grammar profile and keep one stable codec.
2. If the model-facing compressed representation intentionally follows the active grammar, register an explicit AECON codec/capability and test it separately.
3. Pure path lists in every registered profile use the separate `path_base_v1` codec. When the native grammar protocol is enabled, Standard/Beta/Unicode Batch v3 use an ASCII `:::tool_result ... :::` result boundary; Standard/Beta use ASCII `<![CDATA[...]]>` values while Unicode Batch v3 uses its Unicode `「...」` multiline values. Unicode Frame v4 alone uses `⟶tool_result ... ⟵`; `path_base=...` is always before the result field. Standard/Beta retain AECON `@@common_prefix`/`@@aliases` metadata before `result_json` rather than dropping it into an undeclared envelope. Native-protocol-off callers retain legacy JSON compatibility. The codec keeps at least one directory component in each relative item and does not use request grammar markers as a replacement for the result boundary.
4. Never let an unknown profile silently select an AECON format by falling through to Standard.

### 2.7 Current Extension path

Chrome_Extension/dashboard.html contains exactly two profile options: Standard and Beta.

dashboard.js also hard-codes the two-value mapping:

- loading maps beta to Beta and every other value to Standard;
- saving accepts Beta or Standard only;
- toast text is selected with a Beta-vs-else ternary.

Therefore an unknown backend profile can be displayed as Standard without the user being told that a downgrade occurred.

### 2.8 Compatibility boundaries

bridge_core/pipeline/worker_handoff.py and bridge_core/qa_tools.py call the shared parser with its compatibility default. This is intentional for now:

- worker handoff must accept an in-flight task if the dashboard profile changes after dispatch;
- QA is an internal protocol boundary rather than the ordinary dashboard request path.

The future profile design must make this compatibility policy explicit rather than accidentally inheriting it from a parser default.

## 3. Audit verdict

### Verified

- Standard and Beta currently share the native parser implementation.
- Batch ON/OFF is now a separate policy from the active profile in the user-request stream path.
- Prompt, parser, feedback, recovery, harvest, and non-stream paths are covered by the current batch enforcement change.
- Draft-token feedback is independent of the profile and remains appended after grammar/schema guidance.
- The current two-profile behavior has regression coverage.

### Not extensible enough yet

Adding a third profile by adding only a new persisted value is unsafe. The value would be silently normalized to Standard or treated as Standard by at least one of these layers:

- settings validation;
- parser dialect selection;
- prompt/schema rendering;
- AECON formatting;
- dashboard hydration and save logic.

The current design is acceptable for two profiles but is not clean enough for a third profile without a registry/capability layer.

### 3.1 Implementation delivered in this work

The first extensibility slice is now implemented without inventing a third grammar:

- bridge_core/native_grammar_profiles.py is the canonical Standard/Beta registry and capability descriptor;
- settings read paths preserve the legacy safe fallback, while explicit profile writes reject unknown IDs with a stable error code;
- GET /v1/native_grammar/profiles exposes safe profile metadata to the local Extension;
- parser, prompt, orchestrator, and AECON selection resolve through the registry instead of importing the Beta constant directly;
- Batch remains orthogonal and is disabled automatically for a future profile whose metadata does not support it;
- the Extension selector can render backend-provided profile metadata and retains a Standard/Beta fallback for older BackendOS builds;
- the current Standard/Beta prompt, parser, draft, stream, timeout, and AECON contracts remain covered by regression tests.

This makes adding a profile that reuses an existing dialect a registry-plus-contract change. A genuinely new grammar still requires a dedicated dialect adapter and its contract tests.

## 4. Design principles for the refactor

1. One canonical profile registry. The valid IDs, labels, lifecycle status, implementation kind, and capabilities must have one authority.
2. Unknown is not Standard. An unsupported explicit value must be rejected or surfaced as an unavailable profile. Silent downgrade is prohibited for user-selected values.
3. Profile and Batch are orthogonal. A profile describes the dialect. Batch mode describes whether batch productions are enabled for the request.
4. Use capabilities, not profile-name checks. Code should ask whether the profile requires explicit scope termination or uses a particular item marker, rather than asking whether the profile is named Beta.
5. Keep syntax-specific code behind an adapter. A genuinely new grammar may need a new parser/prompt/AECON adapter; it must not be scattered through unrelated orchestration code.
6. Preserve persisted-key compatibility. Keep native_grammar_syntax_version as the persisted key during the first migration unless a separate migration is justified.
7. Make fallback explicit. Compatibility fallback for old in-flight work must be passed as a named policy, not inferred from a default argument.
8. Ship a profile as a contract. No profile is selectable until prompt, parser, feedback, AECON, UI, tests, and rollback evidence exist.

## 5. Proposed target architecture

### 5.1 New profile registry module

Add a focused module such as bridge_core/native_grammar_profiles.py containing a NativeGrammarProfile descriptor with:

- id;
- label and version label;
- lifecycle status: stable, experimental, or disabled;
- implementation/adapter kind;
- capability set.

The registry should expose:

- get_native_grammar_profiles() for API/UI metadata;
- resolve_native_grammar_profile(value) for strict internal resolution;
- normalize_legacy_profile_value(value) only where backward compatibility explicitly requires it;
- capability queries for parser, prompt, and AECON behavior.

The exact class shape is open for implementation review. The invariant is that profile selection is centralized and profile-name conditionals are not repeated across modules.

### 5.2 Settings contract

Keep the existing persisted key:

    native_grammar_syntax_version

Change validation behavior in a controlled migration:

- missing key -> configured default Standard;
- supported value -> retain exactly the canonical ID;
- explicit unsupported value -> reject the settings update with a clear validation error, or return an unavailable-profile response without rewriting it to Standard;
- legacy Standard/Beta values -> remain backward compatible.

The settings endpoint should expose available profile metadata without exposing implementation internals or secrets.

### 5.3 Prompt adapter

Refactor profile-specific prompt generation behind an adapter boundary:

    common policy/header/footer
            + profile prompt adapter
            + batch policy
            + tool schema projection

The current Standard/Beta prompt content must remain semantically compatible unless a deliberate profile change is being implemented. The first refactor should move behavior without changing grammar.

### 5.4 Parser adapter

Keep one public parse contract, but resolve the profile explicitly:

    parse_grammar_to_json(
        block_body,
        profile=profile,
        allow_batch=allow_batch,
        compatibility=compatibility_policy,
    )

If Standard and Beta can be represented by a shared state machine with capabilities, use that. If a future profile has genuinely different grammar, dispatch to a profile adapter rather than adding another global is-profile Boolean.

### 5.5 AECON boundary and optional codec

Do not make every native grammar profile own an AECON implementation. First decide whether AECON's compressed result representation should be stable and profile-neutral. That is the preferred design because AECON is downstream result normalization, not tool-call parsing.

If a future profile intentionally requires profile-specific compressed markers, expose that as an explicit optional codec:

    profile -> optional aecon_codec

The codec must be selected through the profile registry, not with is_beta/else Standard. AECON output must be tested independently from tool-call parsing because it is model-facing data, while remaining clearly separated from the request grammar contract.

The selected `path_base_v1` codec is deliberately narrower than the legacy envelope. It only accepts a pure list of absolute paths and moves the common base to the parent directory when necessary to preserve directory context. Standard/Beta render `path_base` before a profile-appropriate `result`/CDATA payload; Unicode profiles render it before their Unicode result payload. For Standard/Beta object results, legacy AECON aliases remain loss-preserving metadata outside `result_json`, with the compressed `@@<id>` values retained inside that result payload. Mixed text, file-content tools, non-path values, and payloads that do not become smaller remain explicit result data.

### 5.6 Orchestrator propagation

Resolve the profile once at the request boundary, then pass the resolved profile through:

- initial prompt construction;
- stream parser;
- schema validation feedback;
- harvest parser;
- attached CDATA recovery;
- non-stream parser;
- AECON result formatting.

The orchestrator should retain orchestration/lifecycle responsibility only. It should not become a profile switchboard containing syntax rules.

### 5.7 Extension metadata flow

Preferred design:

    GET /v1/bridge_settings
    GET /v1/native-grammar/profiles
            ↓
    render options from returned metadata
            ↓
    POST canonical profile ID

The Extension must:

- preserve an unknown profile value visibly as unavailable rather than silently selecting Standard;
- disable selection when the backend reports the profile unavailable;
- show status and description from backend metadata;
- keep the Batch child toggle tied to Native protocol, not to a specific profile name.

If adding a new endpoint is too broad for the first phase, use a shared static metadata table in both repositories as a temporary step, but record that as transitional duplication with a removal issue.

## 6. Implementation phases

### Phase 0 — Contract freeze and baseline

- Record current Standard/Beta prompt outputs and parser behavior as golden fixtures.
- Record current AECON Standard/Beta outputs.
- Record current Extension settings round-trip for both profiles.
- Confirm current commit provenance before editing.

Exit gate: existing Standard/Beta behavior is reproducible from tests and fixtures.

### Phase 1 — Introduce registry without behavior change — COMPLETED

- Added the profile registry and resolver.
- Registered Standard and Beta with their current capabilities.
- Kept native_grammar_syntax_version unchanged.
- Added registry tests and unknown-value tests.
- Did not add the third profile.

Exit gate: all existing tests pass and prompt/parser/AECON outputs are unchanged for Standard/Beta.

### Phase 2 — Replace binary profile branching — BASELINE IMPLEMENTED

- Parser, prompt, AECON, and orchestrator now resolve the profile through the registry.
- Current dialect branches are selected by descriptor capabilities rather than importing the Beta profile ID in each module.
- Compatibility defaults for worker handoff and QA remain unchanged and are documented.
- Full adapter extraction for a genuinely new dialect remains the next implementation slice.

Exit gate: no production source path uses profile == beta as the general dispatch mechanism, except inside the registry/adapter definition and migration tests.

### Phase 3 — Make settings/UI profile-aware — COMPLETED

- Explicit settings writes reject unsupported profile IDs.
- A dedicated read-only metadata endpoint exposes profile options and capabilities.
- The Extension renders options from backend metadata with an older-backend fallback.
- Beta-vs-else profile selection logic was removed from the Extension save path.
- Batch OFF toast now describes direct assignments without claiming Standard when Beta is selected.

Exit gate: a backend profile ID cannot silently appear as Standard in the UI.

### Phase 4 — Add the new profile

- Define the new profile grammar contract before implementation.
- Specify Standard/Beta compatibility and any migration boundaries.
- Implement the new adapter/renderer/parser behavior.
- Add the profile to the registry only after all gates are present.
- Keep the profile hidden or disabled until its release gate passes.

Exit gate: the new profile passes the full matrix and has an explicit rollback path.

### Phase 5 — Runtime and release verification

- Restart or reload BackendOS and Extension from the exact verified commit.
- Verify settings round-trip through the local API.
- Run prompt capture, valid tool calls, invalid grammar feedback, draft recovery, AECON, worker handoff, and restart/recovery scenarios.
- Verify artifact provenance if a packaged executable is used.

Exit gate: source tests, runtime evidence, and packaged-artifact provenance agree.

## 7. Test matrix

Every registered profile must cover at least:

| Dimension | Required cases |
|---|---|
| Native protocol | OFF / ON |
| Batch mode | OFF / ON |
| Profile | every registered profile |
| Stream mode | streaming / non-stream |
| Grammar result | valid direct / valid batch / invalid marker / malformed close |
| Recovery | closed CDATA / incomplete CDATA / attached terminator / stale partial snapshot |
| Feedback | parser / schema / recovery / unclosed block |
| Drafts | no draft / one draft / multiple drafts / expired / wrong owner / wrong tool |
| Output | AECON disabled / enabled; Standard/Beta/new profile formatting |
| Compatibility | legacy worker handoff / profile change during in-flight task |
| Settings | missing / supported / unknown / malformed type / round-trip |
| UI | load / select / save / backend rejects / unavailable profile |

Critical invariants:

1. Unknown explicit profile is never silently treated as Standard.
2. Prompt and parser resolve the same profile for one request.
3. Batch OFF rejects batch markers while accepting direct indexed assignments.
4. Batch guidance does not remove or overwrite draft-token offers.
5. A stale response from one profile cannot overwrite a newer profile selection.
6. A profile change does not reinterpret an already-dispatched worker handoff unexpectedly.
7. AECON never emits syntax that the active parser/prompt contract does not declare; path-base compression preserves directory context, profile-specific result frames keep compression metadata outside `result_json`, and only Unicode Frame v4 uses the Unicode outer result boundary `⟶...⟵`.

## 8. Migration and compatibility

### Persisted settings

Do not rename the persisted key in the first implementation. Existing values standard and beta remain valid.

For explicit unknown values, prefer a rejected update with a stable error code over silent normalization. If a compatibility fallback is required for old clients, log the downgrade and expose the effective profile separately from the requested profile.

### In-flight workers

An already queued worker must retain the profile/grammar contract it was provisioned with, or the handoff must explicitly declare that it accepts both supported wire forms. A dashboard selection change must not retroactively reinterpret an in-flight stream.

Recommended metadata for a queued job:

    {
      "grammar_profile": "beta",
      "batch_mode": false,
      "contract_revision": "..."
    }

The exact persistence location is an implementation decision, but ownership and restart behavior must be documented before coding.

### Rollback

- Keep Standard as the safe default.
- Do not rewrite existing Standard/Beta settings during deployment.
- Disable a new profile through registry status before removing its implementation.
- Preserve the old adapter until no persisted or in-flight contract depends on it.
- Roll back by reverting the profile registry/adapter commit, not by deleting user settings or resetting history.

## 9. Release gates

The new profile is not selectable or advertised as stable until all of these are true:

- source and tests are committed;
- prompt/parser/AECON contract tests pass;
- settings rejects unknown IDs correctly;
- Extension round-trip is verified;
- stream and non-stream runtime tests pass;
- draft/recovery and timeout cleanup pass;
- worker handoff compatibility is verified;
- packaged artifact provenance is known if applicable;
- rollback procedure is tested or explicitly marked not run.

compiled, tests pass, local runtime pass, and release-ready remain separate claims.

## 10. Open decisions before implementation

1. Is the third profile a genuinely new grammar dialect, or an alias/capability variant of Beta?
2. Should unknown profile writes return HTTP 400, or return a structured unavailable-profile response while preserving the previous setting?
3. Should profile metadata be embedded in /v1/bridge_settings or exposed via a dedicated read-only endpoint?
4. Must profile selection be persisted per global bridge, per tab, or per queued job?
5. Does the new profile require a new AECON representation, or only a new prompt/parser dialect?
6. Which legacy in-flight workers must continue accepting both Standard and Beta?

No implementation should begin until these decisions are answered by source/contract evidence or an explicit product choice.

## 11. Current verification record

Before this plan was created:

- Backend batch enforcement commit c08ba38 was pushed to origin/main.
- Extension branch feature-native-grammar-toggle was checked and reported Everything up-to-date at dbc992d.
- Native/prompt/timeout/draft regression suite: 106 passed.
- Native syntax profile tests: 6 passed.
- Python compilation and git diff --check: passed.

The plan itself is research documentation. It does not claim that a third profile has been implemented or that the current architecture already satisfies the target extensibility contract.

### 11.1 Implementation verification after the research baseline

The first implementation slice described in section 3.1 is now present in the working tree:

- profile registry and capability metadata;
- strict profile-write validation with HTTP 400 for an unsupported explicit ID;
- read-only profile metadata endpoint;
- resolver use in parser, prompt, AECON, and stream orchestration;
- metadata-driven Extension profile selection with an older-backend fallback;
- capability-aware Batch child toggle;
- regression coverage for registry metadata and settings API rejection.

The third grammar dialect is intentionally not implemented. The remaining work for a genuinely new dialect is the adapter contract described in Phases 2 and 4.

### 11.2 Matrix completion audit

The current Standard/Beta matrix is covered as follows:

| Contract | Evidence |
|---|---|
| Native OFF x Batch OFF/ON x Standard/Beta | Prompt matrix tests confirm legacy JSON/XML behavior and ignore native-only batch/profile syntax |
| Native ON x Batch OFF x Standard/Beta | Prompt emits direct grammar and parser accepts indexed assignments while rejecting batch markers |
| Native ON x Batch ON x Standard/Beta | Prompt emits the correct Standard plus dialect or Beta plus-equals/explicit-scope dialect |
| Parser feedback | Invalid batch grammar queues internal feedback for both Standard and Beta |
| Draft recovery | Existing closed/incomplete/attached CDATA tests preserve draft-token reuse |
| Settings | Unknown/disabled profiles reject strict writes; string toggle values do not become truthy |
| AECON | Every profile uses path-base for pure path lists; native Standard/Beta output keeps `@@common_prefix`/`@@aliases` before profile-specific `result_json`, Unicode output uses its own frame/delimiters, and native-protocol-off callers retain legacy JSON compatibility |
| Extension | Metadata load, selector round-trip fallback, capability-aware Batch child state, and JavaScript syntax check |

Latest baseline verification: 185 relevant tests passed, Python compilation passed, Extension JavaScript syntax check passed, and diff checks passed. The Unicode Frame AECON follow-up additionally passed 171 focused tests and a direct frame replay; live backend reload/runtime E2E remains outside this source-level matrix and is not claimed here.

### 11.3 Unicode profile research deliverables

Research-only artifacts remain under research/unicode_profile/ and are not
imported by production code:

- contract.md defines the marker/state/error contract;
- corpus.json contains valid and invalid cases;
- prototype.py is an isolated parser/boundary oracle;
- benchmark.py produces report.json;
- report.md records the decision and evidence.

Current research result:

- valid cases: 10/10;
- invalid cases rejected: 7/7;
- ASCII/Unicode CDATA boundary cases: 2/2;
- concatenation split checks: 50/50;
- NFC preserves markers;
- NFKC changes them to ASCII/lookalike forms;
- tokenizer benchmark: NOT RUN because no target tokenizer package is installed.

The research parser remains RESEARCH_ONLY. Separately, the production registry
now exposes an opt-in `unicode_frame_v1` profile that reuses the Unicode Batch
inner grammar and changes only the outer native tool boundary to
`⟶tool <name>` / standalone `⟵`. Its checkpoint and raw/example boundaries are
`⟶checkpoint` / `⟶# <label>` with the same standalone `⟵` close. Standard,
Beta, and `unicode_batch_v1` retain the established `:::tool`,
`:::checkpoint`, `:::#`, and `:::` markers. The new profile remains
experimental until fresh provider-stream and tokenizer evidence exists.

The frame prompt's EBNF treats `⟶checkpoint` as the schema-declared control
tool alternative of `NativeOpen`, gives multiline CDATA and raw examples
separate payload productions, and orders multiline/array assignments before
the broad single-line assignment production. This mirrors the runtime
boundary and Unicode parser priority without adding an inline delimiter form.

### 11.4 Raw stream audit

The local raw stream corpus was sampled read-only by
research/unicode_profile/raw_stream_audit.md:

- 320 of 12,551 NDJSON files;
- approximately 20.8 MB and 11,134 records;
- 554 current-Beta parser failures in recovered tool blocks;
- 521 failures were bare-plus/markdown-like items where Beta expects plus-equals;
- 24 were bare text at a statement boundary;
- 9 were unclosed object scopes;
- no proposed Unicode markers appeared in the sample.

This supports testing a unified item marker, but does not prove Unicode
generation quality. The report separates partial/context snapshots from final
delta-reconstructed text and keeps raw payloads out of the evidence.

### 11.5 Supplied Beta tool-list probe

The objective tool list was tested in isolation for run_command, fs_list,
fs_read, and fs_search:

- valid cases: 5/5;
- malformed/invalid cases rejected: 3/3;
- ASCII and Unicode CDATA cases for run_command pass;
- no production tool was invoked;
- the supplied list has zero array-valued parameters.

Therefore the tool-list probe validates scalar/CDATA/schema boundaries but
cannot prove the proposed array marker contract. That limitation is recorded in
research/unicode_profile/tool_list_report.md; an actual array-valued tool
schema is required before promoting the profile.
