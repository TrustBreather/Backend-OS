# BackendOS Geckon Terminal Animation

This folder owns the BackendOS Windows Terminal background animation and its source frames.

## Flow order

```text
01 boot_sleep
  → 02 eye_wake
  → 03 signal_rising
  → 04 ready
  → 05 processing
  → 06 idle
  → 05 processing
  → 06 idle
```

| File | State | Meaning |
|---|---|---|
| `00_source_geckon.png` | Source | Original Geckon artwork used as the visual identity reference. |
| `01_boot_sleep.png` | Boot | BackendOS is dormant before startup work begins; eyes and circuits are dim. |
| `02_eye_wake.png` | Eye wake | Initialization begins; one eye and a few tail nodes activate. |
| `03_signal_rising.png` | Signal rising | Tunnel/MCP startup signal travels from the tail toward the body. |
| `04_ready.png` | Ready | BackendOS, MCP, and public tunnel are ready; the circuit is connected. |
| `05_processing.png` | Processing | A live request/data stream is moving through the circuit path. |
| `06_idle.png` | Idle | The service is waiting; only a small heartbeat/node remains active. |
| `07_backendos_terminal_states.gif` | Composed animation | GIF assembled from the numbered state frames above. |

## Rollback assets

`rollback/` contains the previous static/high-contrast and simple-pulse variants. They are retained for reversible terminal configuration changes.

## Windows Terminal consumer

The user-level Windows Terminal settings point to:

```text
assets/backendos_terminal_animation/07_backendos_terminal_states.gif
```

The settings file is outside this repository at:

```text
C:\Users\NCO\AppData\Local\Packages\Microsoft.WindowsTerminal_8wekyb3d8bbwe\LocalState\settings.json
```

The animation is a visual state-flow loop; it is not currently synchronized to live backend events. A future state-aware implementation can use these numbered PNGs as explicit startup/ready/processing/error assets without redesigning the mascot.
