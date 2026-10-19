# Unicode Grammar Profile Research Report

Date: 2026-10-15

## Result

Decision: EXPERIMENTAL_OPT_IN; do not promote the profile to stable/default.

The isolated prototype passed the structural corpus:

| Evidence | Result |
|---|---:|
| Valid cases | 10/10 |
| Invalid cases rejected | 7/7 |
| ASCII/Unicode CDATA boundary cases | 2/2 |
| Concatenation split positions | 50/50 |
| Experimental profile registry | Registered opt-in |
| Production Beta changed | No |
| Target tokenizer benchmark | NOT_RUN |

## Unicode evidence

Markers under test:

| Marker | Code point |
|---|---|
| ＠ | U+FF20 |
| ＋ | U+FF0B |
| － | U+FF0D |
| 「 | U+300C |
| 」 | U+300D |

NFC preserves the marker string. NFKC changes it to ASCII/lookalike output:

    ＠＋－「」
    NFKC -> @+-「」

Therefore the future production boundary must not apply NFKC before parsing.

## What passed

The isolated prototype represents:

- scalar arrays;
- object arrays;
- nested object arrays;
- nested arrays;
- empty arrays;
- direct scalar assignments;
- Variant 1 ASCII CDATA;
- Variant 2 Unicode CDATA;
- multiline array items;
- marker-like payload inside CDATA;
- scope underflow/overflow rejection;
- item-outside-scope rejection;
- unterminated CDATA rejection;
- ASCII lookalike rejection.

Boundary checks confirmed that ::: inside a recognized CDATA payload does not
close the outer tool block. All possible concatenation split positions for the
representative block produced the same result after reassembly.

## Limits and non-claims

The active virtual environment has no tiktoken, transformers, tokenizers, or
sentencepiece package. No claim about token savings, model preference, copy
fidelity, or hallucination reduction is made.

The isolated prototype does not execute tools. The experimental production
adapter now covers native boundary scanning and Unicode draft recovery, but
this report still does not prove tokenizer efficiency, semantic model quality,
or a fresh live provider-stream run.

## Decision

Keep Beta and the established ASCII-boundary profiles unchanged. The
Unicode inner grammar remains experimental, and production `unicode_frame_v1`
is available only as an opt-in profile using `⟶tool <name>`,
`⟶checkpoint`, and `⟶# <label>`, all closed by standalone `⟵`. Do not promote it until a target tokenizer/model benchmark and a fresh
live provider-stream run are available.

## Production baseline provenance

Current source baseline: 6d24b6c plus the uncommitted experimental adapter.

The focused Standard/Beta/profile/stream/draft/AECON regression suite passed
174 tests with the experimental adapter present; the dedicated Unicode profile
matrix passed 28 tests. The deterministic LLM-output simulation passed 14/14
without executing tools. The full repository collection remains blocked by a
pre-existing missing dist_armored client_config fixture.
