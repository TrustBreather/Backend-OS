# Unicode Profile Research Contract

This is the contract for the opt-in experimental Unicode Batch inner grammar.
It is not the default wire contract and does not change Standard/Beta behavior.
The production `unicode_frame_v1` profile reuses this inner grammar but has a
separate outer boundary contract: `⟶tool <name>`, `⟶checkpoint`, and
`⟶# <label>`, all closed by a standalone `⟵`.

## Invariants

- Tool boundary remains ASCII :::tool Name and standalone :::.
- Assignment separator remains the first ASCII =.
- Field paths remain ASCII dotted/indexed paths.
- Array structure is independent from scalar/object type; schema remains authoritative.
- Scope closure is LIFO.
- Indentation has no semantic meaning.
- Prefix/suffix factoring is out of scope.
- Unicode markers are not normalized with NFKC.
- Marker-like content inside a closed CDATA value is opaque.

## Marker semantics

| Input | Meaning | Valid state |
|---|---|---|
| path=＠ | Open an array scope | Any assignment context that may contain an array |
| ＋value | Append one scalar item | An open array scope |
| ＋ | Append one object item and enter its field context | An open array scope |
| ＋＠ | Append one nested-array item and enter child scope | An open array whose item is an array |
| － | Close the nearest array scope | At least one open array scope |
| path=「 | Open Unicode multiline value | Any valid field context in Variant 2 |
| standalone 」 | Close Unicode multiline value | A Unicode multiline value is open |

The active experimental profile uses Variant 2 with the Unicode multiline
delimiters and a profile-aware boundary/recovery implementation. Variant 1
remains the lower-risk comparison candidate for tokenizer and provider tests.

## Error contract

The isolated prototype must reject:

- scope close with an empty scope stack;
- end-of-input with an open scope;
- item marker outside an array;
- assignment while the active item is scalar or nested-array data;
- invalid path syntax;
- array depth or item-count limits;
- unterminated CDATA;
- a standalone Unicode CDATA close outside CDATA;
- ASCII lookalike markers when Unicode markers are required.

## Non-goals

- No stable/default promotion.
- No silent fallback from Unicode output to ASCII lookalike markers.
- No AECON Unicode codec.
- No model/tokenizer claim without target-tokenizer evidence.
- No schema inference from marker shape; schema validation remains a separate
  production boundary.
