# Provider Response Wait Policy

## Purpose

`provider_response_wait_timeout_ms` controls how long a client request may
remain open **without real browser-provider output**. It is a response-wait
policy, not a provider retry mechanism.

This policy exists primarily for Gemini and other providers that may spend a
long time producing their first visible stream snapshot. It must not synthesize
Continue/Regenerate actions or send a `retrying` stream event.

## Dashboard values

The BackendOS Dashboard reads capabilities from `GET /v1/bridge_settings` and
saves the selected value through `POST /v1/bridge_settings`.

| Dashboard choice | Persisted `provider_response_wait_timeout_ms` |
| --- | ---: |
| 120 sec | 120,000 |
| 300 sec | 300,000 |
| 600 sec | 600,000 |
| 900 sec | 900,000 |
| MAX | 1,800,000 (30 minutes) |

The default is 120 seconds, preserving the historical BackendOS no-progress
window. The server clamps manual/API values to a finite range of 15 seconds to
30 minutes.

`MAX` means the largest supported **inactivity** window. It is not an infinite
request lifetime: actual provider `snapshot`, `delta`, or `done` events reset
the inactivity clock.

## Provider scope

The selected Dashboard provider controls which UI card is visible, while the
BackendOS stream path resolves the actual routed tab provider.

| Routed provider | Client wait window | DeepSeek retry window |
| --- | --- | --- |
| DeepSeek | Inactive; uses legacy 120s no-progress fallback | Active, including existing retry lease semantics |
| Gemini | Active | Inactive |
| Other non-DeepSeek browser provider | Active | Inactive |

The setting is retained when the Dashboard switches to DeepSeek so it is ready
when a Gemini/non-DeepSeek provider is selected again. It does not affect a
DeepSeek-routed stream.

## Stream lifecycle

```text
request enters PromptBuilder
  -> response-wait value is snapshotted into PipelineContext
  -> task is dispatched to the browser tab
  -> StreamOrchestrator resolves the tab provider
       DeepSeek     -> legacy no-progress + independent retry lease
       non-DeepSeek -> configured response-wait window
  -> SSE sends transport keepalive comments every 15 seconds
  -> only real provider snapshot/delta/done resets the response-wait clock
```

SSE keepalive is intentionally not provider progress. Treating it as progress
would let a dead provider retain a task indefinitely.

The active Extension background process no longer blindly clears a busy tab
after five minutes. While a tab is busy, it reconciles the exact `task_id` with
`/v1/swarm/jobs/status` every five seconds. It releases the local busy/session
state only when BackendOS reports that exact task as finished or missing. A
network/5xx status failure fails closed and preserves the busy lock.

The provider content-session idle TTL also retains a task-bound tab until the
task-correlated `CLEAR_SESSION` message arrives. This prevents a long Gemini
wait from being killed locally before BackendOS has made the terminal decision.

## Timeout and late-event integrity

On a response-wait timeout, BackendOS writes a durable `timeout` terminal fence
to the authoritative task stream before cleanup. `jobs.manager` treats `done`,
`continuation_failed`, and `timeout` as terminal stream kinds.

`/v1/swarm/streams/append` writes the task stream before provider/alias mirrors.
If that task stream is already terminal or rejects a duplicate, the provider
POST is returned as `ignored` and no orphan mirror event is written. This
prevents a late Gemini response from reopening or polluting a client task that
has already received its terminal timeout.

Normal terminal cleanup remains task-ID guarded, so a late completion cannot
clear a newer task assigned to the same tab.

## Compatibility and rollout

An Extension connected to an older BackendOS source does not see
`provider_response_wait_capabilities`; the wait slider disables itself instead
of claiming a local-only setting was applied.

To activate this feature after source update:

1. Restart BackendOS from the updated source.
2. Reload the Chrome Extension.
3. Reload or re-register the Gemini/non-DeepSeek provider tab.
4. Select the desired Client wait window before starting a new request.

The setting is snapshotted per new request. Changing it does not rewrite an
already active stream deadline.

## Verification matrix

The regression suite covers:

- settings defaults, malformed input, clamping, GET/POST capabilities;
- prompt snapshot propagation;
- stream and non-stream wait expiration;
- DeepSeek retry remaining separate from generic wait;
- durable timeout fence and late-event suppression;
- exact task completion/cleanup ordering;
- Dashboard visibility for Gemini versus DeepSeek, including failed-save
  rollback;
- Extension busy-state reconciliation for active, missing, finished, and
  status-error tasks;
- task-bound content-session TTL retention.

Live browser Gemini E2E remains a separate operational gate. It must capture a
real request through `silent wait -> snapshot/done` after the user-owned
BackendOS process and Extension are reloaded.
