# Unicode Batch LLM-Output Simulation

This report is deterministic protocol simulation, not a claim that a local
model was invoked. Each case represents an output the model could emit; the
runner performs native boundary extraction, Unicode-profile parsing, and the
existing tool-schema shape gate. No tool is executed.

## Result

| Metric | Result |
|---|---:|
| Profile | unicode_batch_v1 |
| Cases | 14 |
| Expected outcomes matched | 14/14 |
| Canonical valid calls | 7 |
| Expected rejects | 7 |
| Tool blocks parsed in the two-call case | 2/2 |
| Fullwidth CDATA payload containing markers and ::: | pass |
| NFKC ASCII-lookalike output | reject |
| Tool execution | none |

## Covered valid model shapes

- scalar command with fullwidth CDATA;
- scalar array;
- empty array;
- object array;
- nested array;
- object array containing a nested array;
- two independent tool blocks;
- marker-like payload inside fullwidth CDATA.

## Covered rejection shapes

- ASCII @, +, - lookalikes;
- bare ASCII plus item;
- missing fullwidth scope close;
- unknown field;
- scalar item where the schema requires an object;
- NFKC-normalized lookalike output.

The simulation validates the protocol boundary and schema gate. It does not
measure model tokenization, semantic tool choice, latency, or real provider
stream timing. Those remain separate evidence gates.
