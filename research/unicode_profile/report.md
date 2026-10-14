# Unicode Grammar Profile Research Report

Date: 2026-10-15

## Result

Decision: RESEARCH_ONLY; do not register or expose a production profile.

The isolated prototype passed the structural corpus:

| Evidence | Result |
|---|---:|
| Valid cases | 10/10 |
| Invalid cases rejected | 7/7 |
| ASCII/Unicode CDATA boundary cases | 2/2 |
| Concatenation split positions | 50/50 |
| Production registry changed | No |
| Production Beta changed | No |
| Target tokenizer benchmark | NOT_RUN |

## Unicode evidence

Markers under test:

| Marker | Code point |
|---|---|
| ＠ | U+FF20 |
| ＋ | U+FF0B |
| － | U+FF0D |
| ｢ | U+FF62 |
| ｣ | U+FF63 |

NFC preserves the marker string. NFKC changes it to ASCII/lookalike output:

    ＠＋－｢｣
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

The prototype is not imported by bridge_core, does not register a profile,
does not execute tools, does not run production schema validation, and does
not prove incremental provider-stream scanner behavior. Production draft
recovery and native boundary adapters remain unimplemented for the proposed
Unicode profile.

## Decision

Keep Beta as the active production profile. Treat Variant 1 (Unicode batch
markers with existing ASCII CDATA) as the next research candidate because it
isolates batch-marker semantics from CDATA boundary risk. Do not implement
Variant 2 in production until a target tokenizer is available and the
profile-aware native boundary, streaming, and draft-recovery adapters pass the
full acceptance matrix.

## Production baseline provenance

Current source HEAD: 60bd089.

The Standard/Beta/profile/stream/draft/timeout/AECON regression suite passed
185 tests on this HEAD. The research prototype is isolated and does not alter
that production contract.
