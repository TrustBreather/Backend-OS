# Unicode Grammar Profile Research

Status: experimental profile registered for opt-in testing; Standard/Beta
remain the established production defaults and the Unicode profile is not
promoted to stable.

This directory evaluates the Unicode inner grammar without changing the
Standard/Beta runtime contract. The production registry additionally contains
an opt-in `unicode_frame_v1` profile that reuses this inner grammar and uses
`⟶tool <name>`, `⟶checkpoint`, and `⟶# <label>` with a standalone `⟵` as
the shared outer boundary.

## Proposed representation

    ＠ U+FF20  array scope open
    ＋ U+FF0B  item open
    － U+FF0D  nearest array scope close

Two CDATA variants are measured:

- Variant 1: Unicode array markers with the existing ASCII
  <![CDATA[ ... ]]> framing;
- Variant 2: Unicode array markers plus 「 ... 」 framing.

The research representation keeps `:::tool`, standalone `:::`, ASCII `=`,
dotted paths, schema validation boundaries, and tool execution outside the
grammar parser. It uses LIFO scope closure and does not implement prefix
factoring. The production `unicode_batch_v1` adapter retains that ASCII outer
boundary; `unicode_frame_v1` is the separate experimental boundary adapter.

## Run

From the BackendOS repository root:

    .\\.venv\\Scripts\\python.exe research\\unicode_profile\\benchmark.py --output research\\unicode_profile\\report.json

The benchmark performs:

- valid corpus parse/shape assertions;
- invalid corpus rejection assertions;
- nested LIFO array checks;
- ASCII and Unicode CDATA boundary checks;
- all concatenation split positions for a representative tool block;
- NFC/NFKC codepoint diagnostics;
- tokenizer availability detection.

## Evidence boundary

The active environment does not contain tiktoken, transformers, tokenizers, or
sentencepiece. Therefore the report deliberately marks token-count measurement
as NOT_RUN; character/byte length is not treated as a token benchmark.

The deterministic simulation does not invoke a model or execute tools.
Passing this research corpus and the adapter matrix does not prove tokenizer
efficiency, semantic model quality, or release readiness.

## Promotion gate

Do not promote either Unicode profile to stable until:

1. a tokenizer/model benchmark is available;
2. provider stream tests cover split markers and split CDATA boundaries;
3. production boundary and draft-recovery adapters remain green under fresh
   process/runtime tests;
4. Standard/Beta regression remains green;
5. the measured result meets the acceptance thresholds in
   docs/NATIVE_GRAMMAR_PROFILE_EXTENSIBILITY_PLAN.md.
