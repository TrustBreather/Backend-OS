# Beta Tool List Probe

## Input contract

The probe used the four tools from the supplied Beta sample:

- run_command;
- fs_list;
- fs_read;
- fs_search.

The prototype did not invoke any tool or touch the filesystem outside the
research report output.

## Result

| Case group | Result |
|---|---:|
| Valid tool-call cases | 5/5 |
| Invalid/malformed cases rejected | 3/3 |
| Tool names covered | 4/4 |
| Array parameters in the supplied tool list | 0 |
| Production profile registered | No |

Covered valid shapes:

- run_command with ASCII CDATA;
- run_command with Unicode CDATA;
- fs_list scalar/boolean fields;
- fs_read integer/boolean fields;
- fs_search scalar/boolean fields.

Rejected cases:

- missing tool-block close;
- unknown fs_list field;
- wrong fs_read boolean type.

## Important limitation

The supplied tool list contains no array-valued parameter. Therefore it cannot
validate the central proposed grammar behavior:

- path=＠;
- ＋ scalar/object item;
- ＋＠ nested array item;
- － LIFO closure.

The generic array/object/nested-array corpus in corpus.json covers syntax
shape, but the tool-list probe marks array coverage as NOT_COVERED. A real
schema with an array parameter is required before claiming the proposed
profile works for an actual tool contract.

## Design consequence

The profile should not be exposed through this tool list as proof of array
support. The current evidence validates scalar assignments, ASCII/Unicode
CDATA framing, tool boundary closure, and simple schema rejection only.
