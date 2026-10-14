# Unicode Grammar Profile Research

Status: research-only; not registered in production.

This directory evaluates the proposed third grammar profile without changing
the Standard/Beta runtime contract.

## Proposed representation

    ＠ U+FF20  array scope open
    ＋ U+FF0B  item open
    － U+FF0D  nearest array scope close

Two CDATA variants are measured:

- Variant 1: Unicode array markers with the existing ASCII
  <![CDATA[ ... ]]> framing;
- Variant 2: Unicode array markers plus ｢ ... ｣ framing.

The prototype keeps :::tool, standalone :::, ASCII =, dotted paths, schema
validation boundaries, and tool execution outside this research adapter. It
uses LIFO scope closure and does not implement prefix factoring.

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

The isolated prototype is not imported by bridge_core, is not exposed by the
profile registry, and cannot execute tools. Passing this research corpus does
not prove model-generation quality, schema correctness against every tool, or
production streaming safety.

## Promotion gate

Do not register either Unicode variant until:

1. a tokenizer/model benchmark is available;
2. provider stream tests cover split markers and split CDATA boundaries;
3. production boundary and draft-recovery adapters are implemented and tested;
4. Standard/Beta regression remains green;
5. the measured result meets the acceptance thresholds in
   docs/NATIVE_GRAMMAR_PROFILE_EXTENSIBILITY_PLAN.md.
