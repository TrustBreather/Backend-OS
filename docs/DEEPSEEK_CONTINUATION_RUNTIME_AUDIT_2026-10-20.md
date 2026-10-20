# DeepSeek Continuation Runtime Audit — 2026-10-20

## Scope

This report records the cross-repository audit of the successful runtime
artifact below and the current Continue/fallback contract. It is an audit
record, not a claim of live browser coverage for every provider failure mode.

```text
Artifact:
C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated\.gpt-agent\swarm\streams\deepseek_8eb25fb9-c067-4a3e-9a19-26f36e550838_1792503132265.ndjson
SHA-256:
A27605B6C9A59979026A6503D96F2ABBC95B1B4CFA7E398FE98A30212E2DA187
```

The artifact has four records for one `stream_id` and one `task_id`: three
`snapshot` records followed by one `done` record. The snapshots carry thinking
and native tool-call delta data. The terminal record has `is_fallback=false`,
no `continuation_failed`, and no replacement stream ID. This is a normal
completed provider stream and does not reproduce the earlier Continue race.

## Authoritative flow

```text
client prompt/tool result
  -> BackendOS dispatches a task
  -> Extension polls /v1/swarm/pending_tasks
  -> Extension injects the task into the DeepSeek page
  -> DeepSeek /api/v0/chat/completion SSE
  -> page-world monitor captures partial/terminal data
  -> isolated provider bridge normalizes the logical stream
  -> worker stream/messaging sends STREAM_SYNC
  -> background forwards /v1/swarm/streams/append
  -> this BackendOS appends task/provider stream events
  -> stream orchestrator tails the events
  -> client SSE receives parser-ready text or a safe terminal event
```

When DeepSeek shows Continue, the continuation branch is:

```text
Continue UI
  -> MAIN-world React native-event shim or bounded DOM pointer fallback
  -> action_id correlation is armed before the handler runs
  -> DeepSeek /api/v0/chat/continue SSE
  -> the same monitor capture path as /completion
  -> replacement stream_id is acknowledged
  -> logical stream state joins the replacement stream to the original task
  -> STREAM_SYNC snapshot/delta reaches BackendOS
```

The Extension owns DOM/provider interaction and request capture. BackendOS
does not click Continue and must not infer provider UI state from text. BackendOS
owns task identity, retry lease, stream persistence, parser state, client SSE
termination, and late-event handling.

## Backend contract checked

- `kind="retrying"` is control metadata. It starts or preserves the bounded
  retry lease and is never emitted as assistant content.
- `kind="snapshot"` and `kind="done"` clear the retry lease for a replacement
  stream and continue through the normal parser path.
- `kind="continuation_failed"` is a terminal control event. BackendOS closes
  the current client stream with a safe provider-continuation failure and does
  not parse incomplete thinking as executable tool content.
- The terminal failure is task-scoped. Late provider snapshots cannot silently
  attach to a newer task or client stream.
- Think-only fallback remains a separate, explicit `is_fallback=true` path. It
  is used only when no task-scoped Continue was observed and the adapter has a
  complete candidate to send to the parser.

## Cleanup audit result

No obsolete BackendOS runtime branch was found that can be removed safely from
this evidence:

- The retry lease and `continuation_failed` terminal path have different
  semantics and must remain separate.
- The parser reset on a think-only fallback is required because the fallback
  candidate can replace an already opened incremental `<think>` representation.
- The stream append endpoint is the single persistence boundary for Extension
  `STREAM_SYNC`; duplicating provider-specific Continue logic in BackendOS
  would violate the provider boundary.
- Historical reports and issue prompts containing old markers are retained as
  provenance and are not imported or executed by the runtime.

The corresponding Extension cleanup is limited to terminology: both
`/completion` and `/continue` are logged/classified as a DeepSeek chat stream.
This removes a misleading label without changing the protocol.

## Repository state at audit time

```text
BackendOS:
  branch: main
  commit: 93800568ec8a4eb8ee6810cd534c5f5ccab42ea1
  code changes for this audit: none

Chrome Extension:
  branch: feature-native-grammar-toggle
  commit: 5a83946747dc7e904124e86082f33675769a7c4b
  current Continue/fallback implementation: pushed
```

## Verification classification

```text
VERIFIED:
  - artifact identity and four-record shape
  - normal stream terminal classification
  - BackendOS continuation contract source and tests
  - Extension focused regression suite and background simulation

NOT VERIFIED:
  - a fresh live browser reproduction of every DeepSeek HTTP-error variant
  - clean-machine or production release behavior
```

No raw prompt, cookie, token, or full chat transcript is copied into this
report.
