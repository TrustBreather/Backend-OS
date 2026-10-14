# Unicode Profile Research Contract

This is a research contract, not a production wire contract.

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
| path=｢ | Open Unicode multiline value | Any valid field context in Variant 2 |
| standalone ｣ | Close Unicode multiline value | A Unicode multiline value is open |

Variant 1 keeps the existing ASCII CDATA delimiters and changes only array
markers. Variant 2 uses the Unicode multiline delimiters and requires a
profile-aware boundary/recovery implementation.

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

- No production profile registration.
- No settings/UI exposure.
- No AECON Unicode codec.
- No model/tokenizer claim without target-tokenizer evidence.
- No schema inference from marker shape; schema validation remains a separate
  production boundary.
