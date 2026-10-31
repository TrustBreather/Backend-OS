# Client stream and worker lifecycle contract

This document records the distinction between the normal external client
response path, the Extension side-car stream, external worker harvest, and
Hub/worker delegation. These paths must not be conflated in future changes.

For physical provider-host routing/lifecycle, this document is subordinate to
[`HOST_DRIVER_ARCHITECTURE.md`](HOST_DRIVER_ARCHITECTURE.md). Sections that
describe Extension SSE are the legacy Extension lane, not a generic rule that
Electron work must be provisioned through the Extension.

## Normal client chat

An external OpenAI-compatible client may call:

```json
{
  "model": "backend-os-browser",
  "messages": [{"role": "user", "content": "..."}],
  "stream": false
}
```

The client does not need to consume SSE. Internally, however, the browser
provider still reports progress through the Extension side-car stream:

```text
client POST /v1/chat/completions (stream=false)
  → BackendOS enqueues a normal chat task with submit_enabled=false
  → Extension sends provider snapshot/delta events
  → Extension sends terminal done event
  → BackendOS returns one OpenAI JSON chat.completion response
```

For `stream=true`, the same task stream is exposed to the client as SSE and
ends with `finish_reason=stop` and `data: [DONE]`.

The persisted task stream is the authoritative result source for normal chat.
The non-stream adapter reads the terminal `done` event from that stream after
the internal stream completes. It must not require
`swarm_engine.external_results` for this path.

## `submit_enabled=false` is not external harvest

Normal chat tasks deliberately use `submit_enabled=false`.

This means:

- the task is completed by the guarded stream completion ACK;
- `complete_stream_task()` clears the exact task metadata;
- the normal chat path does not call `/v1/swarm/external/harvest`;
- the normal chat path does not populate `external_results`;
- the worker is not retired merely because the response is complete;
- a late provider snapshot cannot reopen a terminal task because the persisted
  stream terminal guard rejects it.

The external harvest path is separate. It is used by explicit external/one-shot
worker jobs with `submit_enabled=true` and a matching
`/v1/swarm/external/harvest` handoff. Do not make normal chat depend on that
store or route.

## Auto-provision versus worker-initiated sub-agent

These are different mechanisms:

### Auto-provision

`auto_provision_on_missing=true` is a BackendOS routing fallback. If a client
request has no compatible registered provider worker, BackendOS first resolves
the physical host lane. Provisioning then stays inside the owning HostDriver:

- Extension lane: `ExtensionHostDriver` uses the historical
  `POST /v1/swarm/tabs/provision` / Extension SSE contract.
- Electron lane: `ElectronHostDriver` uses the authenticated loopback
  `POST /v1/lifecycle/workers/provision` contract.

There is no silent cross-host fallback if Electron provisioning fails.

This is not a worker sub-agent request. It is a client-to-provider routing
fallback and is provider-scoped by `preferred_provider`/worker metadata.

### Manual popup Client precedence

The popup's `registration_kind="client"` is an explicit singleton primary V1
route in the legacy Extension lane, not merely an idle-worker preference.
While that registration is still
healthy and not retiring, every tab-blind `backend-os-browser` request stays
on that browser tab even when it already has a current task. The per-tab FIFO
queue serializes the next V1 request after the current stream reaches its
task-ID-guarded terminal completion.

`preferred_provider` is therefore used only when there is no healthy manual
Client and no compatible legacy bridge worker. A temporarily busy Client must
not cause a request to move to another registered worker or to provision a
new provider tab.

If that manual Client times out before a provider stream is created,
BackendOS quarantines the route with the distinct `stream_timeout` fence. A
later tab-blind V1 request returns `503 MANUAL_CLIENT_QUARANTINED`; it does
not reuse the known-bad browser tab and does not auto-provision a different
provider conversation. The same guard applies to an explicit
`backend-os-tab-{id}` model route, so it cannot bypass quarantine. The
recovery is deliberate: restore the provider UI, then use popup
**Disconnect → Register**. The unregister clears the timeout fence, and the
new registration becomes the primary route again.

Planned context rotation remains a separate `context_rotation` fence and
retains its existing replacement/fallback lifecycle. A stale or unregistered
Client similarly does not hold the route after existing lease cleanup removes
it. This policy does not add a new cache-liveness probe; the authoritative
enqueue and existing heartbeat/worker-discovery cleanup remain responsible
for liveness.

### Hub hijack and native-worker scope

The manual-Client routing policy does not alter healthy Hub/worker delegation:

```text
Client → Hub → launch_as_worker or client delegation → Worker
      → worker terminal harvest → Hub continuation
```

`registration_kind="client"` survives the parent tab's role-only
Client-to-Hub registration. Native `launch_as_worker` still provisions or
reuses its worker directly, and a delegated-worker stream timeout still
cancels/quarantines the worker rather than the Hub. Consequently, the manual
Client `stream_timeout` fail-closed response applies only when the popup-owned
primary tab itself timed out; it does not replace the delegated worker's
recovery lifecycle.

One existing concurrency rule remains unchanged: while a Hub has an active
worker hijack, the internal route maps Hub turns to that worker. Independent
simultaneous V1 conversations are not isolated by this policy and require a
separate concurrency contract if they must be supported.

### Worker-initiated sub-agent

A worker can request a child worker only by emitting the native
`launch_as_worker` tool call. That path remains gated by the existing
`native_sub_agent_enabled` and prompt/tool policy. A normal terminal `done`
event, non-stream response conversion, or stream completion ACK does not call
`launch_as_worker` and does not create a child worker.

The Hub also does not invent a child task when a worker has not emitted the
delegation tool. The delegation tests cover the positive tool-call path and
the disabled/ordinary-worker paths separately.

## Provider isolation for live tests

The procedure below records the legacy Extension-lane live-test workflow. For
Electron-host tests, provision/retire through `ElectronHostDriver` and assert
`registration_kind="electron"`; do not force an Electron worker through the
Extension SSE path.

When testing a provider live, stale workers from another provider can make a
request appear to succeed while it actually ran in the wrong browser tab.
The test sequence must therefore be:

1. Set `preferred_provider` to the provider under test.
2. Unregister/retire stale workers from other providers.
3. Provision the target provider through the connected Extension.
4. Verify `/v1/swarm/workers` has the expected `provider` and
   `stream_external_enabled=true`.
5. Verify the persisted stream ID and `tab_id` belong to that provider worker.
6. Run both `stream=false` and `stream=true` before switching providers.
7. Restore the original provider setting and retire test workers.

## Live evidence recorded on 2026-10-24

- DeepSeek was provisioned through the real Edge Extension SSE path.
- Before the fix, DeepSeek `stream=false` returned HTTP 500 even though the
  persisted stream had a terminal `done` result. This reproduced twice.
- The fix changed only the normal non-stream result source to the terminal task
  stream. It did not change `submit_enabled`, external harvest, or worker
  delegation.
- After the fix, DeepSeek `stream=false` returned `DS_JSON_FIXED_OK` with
  `finish_reason=stop`; DeepSeek `stream=true` returned `DS_STREAM_FIXED_OK`
  and `[DONE]`.
- Gemini was then isolated by removing stale DeepSeek workers and setting
  `preferred_provider=gemini`. Persisted streams used `gemini_*` IDs and the
  Gemini worker tab, not a DeepSeek tab.
- Gemini `stream=false` returned `GEMINIISOLATEDJSON_OK`; Gemini `stream=true`
  returned `GEMINIISOLATEDSTREAM_OK` and `[DONE]`.
- Test workers were retired/unregistered and `preferred_provider` was restored
  to `deepseek` after the matrix.

## Source and test owners

- Normal response conversion: `bridge_core/pipeline/stream_orchestrator.py`
- Stream completion lifecycle: `swarm_engine.py` and
  `swarm/endpoints.py:/v1/swarm/streams/complete`
- External harvest lifecycle: `swarm/endpoints.py:/v1/swarm/external/harvest`
- Worker delegation policy: `launch_as_worker` handling in
  `stream_orchestrator.py` and `native_sub_agent_enabled` settings
- Regression test for the terminal-stream fallback:
  `tests/test_nonstream_terminal_stream_fallback.py`
