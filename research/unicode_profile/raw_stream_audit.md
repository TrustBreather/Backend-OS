# Raw Stream Audit for the Unicode Grammar Profile

Date: 2026-10-15

## Scope and privacy boundary

This audit read the local NDJSON stream corpus without printing prompt,
tool-argument, path, token, or result payloads. It used deterministic sampling:

- 320 of 12,551 stream files;
- approximately 20.8 MB;
- 11,134 NDJSON records;
- final text reconstructed from stream deltas where a done record existed.

The stream directory was not modified.

## Observed corpus facts

| Signal | Sample result |
|---|---:|
| Files with done records | 319/320 |
| Native tool-open lines | 1,682 |
| Standalone tool-close lines | 1,701 |
| Blocks recovered by current boundary helper | 1,674 |
| Blocks rejected by current Beta parser | 554 |
| CData open/close count mismatch in final reconstructed text | 12 files |
| Possible unclosed tool structures | 5 files |
| Unicode proposed markers found in sample | 0 |
| Current ASCII batch scope marker occurrences | 1,655 |
| Current ASCII object-scope marker occurrences | 739 |
| Current Beta item marker occurrences | 36 |

The marker counts are diagnostic, not token counts.

## Current Beta failure categories

The 554 parser failures in the sample clustered as:

| Parser error family | Count |
|---|---:|
| Bare plus or markdown-like item where Beta requires plus-equals | 521 |
| Expected assignment/scope statement but received bare text | 24 |
| Unclosed object scope | 9 |

The dominant pattern was structurally simple:

    @@ or @@+
    + item

where the active Beta contract expects:

    @@ or @@+
    += item

This is evidence that the current Beta grammar has a model-facing ambiguity or
anchoring problem around item markers. It is not evidence that Unicode markers
will automatically fix the model behavior.

## Design implications for the proposed profile

### 1. Unified item marker is a plausible response to the dominant failure

The proposed fullwidth plus gives scalar and object arrays one visible
item-start concept. That directly targets the 521 bare-plus failures. However,
the raw corpus contains zero proposed Unicode markers in the sample, so there
is no evidence yet that the target model will reliably emit fullwidth plus
instead of ASCII plus.

Required next evidence: model-generation benchmark comparing Beta plus-equals
with Unicode plus, including copy fidelity and retry rate.

### 2. Unicode does not remove scope-state risk

The sample contains unclosed/mismatched tool and object structures. The new
profile still needs strict LIFO state handling:

- scope underflow must reject;
- end-of-input with open scopes must reject;
- a new item at the current level must close the previous object-item context;
- nested array closure must return to the parent item;
- partial snapshots must not be treated as final execution input.

The isolated prototype covers the first structural cases, but not production
incremental scanner state.

### 3. Full Unicode CDATA increases boundary risk

The sample contains final reconstructed texts with CDATA open/close count
mismatches. Some are likely prompt/context or multiple-block artifacts rather
than direct parser failures, so they need per-block provenance before being
called production bugs. Nevertheless, replacing ASCII CDATA with fullwidth
corner delimiters would require all boundary/recovery layers to agree on the
active delimiter.

Recommendation: benchmark Variant 1 first:

    fullwidth array markers + existing ASCII <![CDATA[...]]>

Only evaluate Variant 2 after a profile-aware boundary and draft-recovery
adapter exists.

### 4. Raw streams show a need for error classification

The same sample mixes:

- partial snapshots;
- completed tool blocks;
- examples/raw blocks;
- malformed model output;
- multiple tool blocks;
- feedback continuations.

A future research harness must distinguish these states before measuring parse
success. Counting all raw snapshots as independent final attempts would
overstate failures.

## Research decision

The raw corpus supports investigating a unified item marker, but it does not
support promoting Unicode markers or Unicode CDATA yet.

Current decision:

1. Keep Beta production unchanged.
2. Use Variant 1 as the next model benchmark.
3. Keep Variant 2 research-only until boundary/draft/streaming evidence exists.
4. Treat the current 521 bare-plus failures as the baseline problem to beat.
5. Do not claim a profile improvement from marker count or character width
   alone.
