# purpose-map: the purpose and outcome map

A project with guided moments (lesson steps, quest stages, tutorial screens, a quiet pause) keeps one short
**purpose entry** per moment: what the person should notice, feel or decide, what they are meant to do, the help
allowed, what visibly changes, how they recover, a later moment where they do it unaided, and the time allowed. An
agent states the purpose before it changes a moment, and a reviewer can see which moments have none, which point
nowhere and which only say `unknown` yet ([#2034](https://github.com/scuttletoby/t3code/issues/2034)).

The fork stores no entries and parses no project files. The entries live beside the project's own definitions, and a
**project adapter** (a command the project owns) prints them with the real moment IDs and the flow between them, read
through the project's real loader. This tool checks that output with a graph walk and writes one static page for
T3's HTML preview. Like the toolfit kit it installs nothing: run it from a checkout of the fork.

| Command                                                    | What                                                                    |
| ---------------------------------------------------------- | ----------------------------------------------------------------------- |
| `report INPUT [--format html\|md] [--out FILE] [--strict]` | the table and its findings: stdout, or FILE written whole or not at all |
| `check INPUT [--strict]`                                   | one line per finding (`kind: id: what`); nothing when there are none    |

`INPUT` is a file, or `-` for stdin. Python standard library only, no network, no model.

```
set -o pipefail
my-project-adapter | python3 -I fork-kit/purpose-map/purpose_map.py report - --out purpose-map.html
python3 -I fork-kit/purpose-map/purpose_map.py check fork-kit/purpose-map/adapter.example.json
```

## Findings

| Kind          | What                                                                                   | `--strict` |
| ------------- | -------------------------------------------------------------------------------------- | ---------- |
| `drift`       | an entry whose moment ID the adapter no longer lists (removed or renamed)              | fails      |
| `later-check` | a later check that names a missing moment, or one not reachable after this one         | fails      |
| `empty`       | a required field left empty; `unknown` is an honest answer and only counted            | fails      |
| `adapter`     | the adapter's lists disagree: a repeated ID, an edge to an unlisted moment, a key typo | fails      |
| `coverage`    | a moment with no entry yet                                                             | advisory   |

Exit 0 by default; 1 with `--strict` when a finding other than `coverage` is left. Exit 2 when the input cannot be
read, is empty, is not JSON (an adapter that stopped half-way) or is not version 1: nothing is written then, and a
report from an earlier run stays as it was. The same input gives the same bytes, and an unchanged report file is
not rewritten. The page shows a short hash of the input, so a reader can tell which adapter run it came from.

## The format (version 1)

One JSON object with exactly these keys. A version this checker does not read is refused with a message that says
whether the adapter or the fork checkout must change.

| Key       | What                                                                                         |
| --------- | -------------------------------------------------------------------------------------------- |
| `version` | `1`                                                                                          |
| `ids`     | every moment ID the project defines, in the project's order (the report's row order)         |
| `edges`   | the flow, `[from, to]` pairs of IDs: "after" means reachable along them (a loop back counts) |
| `entries` | the purpose entries, below; an empty list when there are none                                |

Moment IDs are the project's own stable plain strings, the same IDs its expected views use. `unknown` and `none` are
words of the format and cannot be IDs.

**`entries`**: one object per moment.

| Key           | What                                                                 |
| ------------- | -------------------------------------------------------------------- |
| `id`          | the moment's ID                                                      |
| `kind`        | `moment` (default) or `pause`: a pause may have a purpose of its own |
| `question`    | what the person should notice, feel or decide                        |
| `action`      | the action meant to follow                                           |
| `help`        | the help allowed (`none` when none is)                               |
| `consequence` | what visibly changes                                                 |
| `recovery`    | how the person gets back after a wrong or missed action              |
| `laterCheck`  | the ID of a later moment where the person does it unaided, or `none` |
| `time`        | the time allowed in seconds, or `none` when the person sets the pace |
| `note`        | optional                                                             |
| `x-...`       | optional project keys, kept by the project and ignored here          |

Every field from `question` to `time` is required for a moment; a pause needs only `question` and `time`. Any of them
may be `unknown`: the report counts those and shows them apart from empty fields, so a gap that is known stays
visible without failing a run.

[adapter.example.json](adapter.example.json) is a made-up flow of a museum audio guide: a welcome, a map hint, a
quiet hall (a pause), the same map step without the hint (the later check), and a goodbye with no entry yet.

## Project side

A project adds the optional purpose fields beside its own stage, task or lesson definitions and an adapter command
that prints this format through its real loader, so the IDs cannot drift from what the project runs. The project
fills the entries; the fork only checks them.

Not built yet: links from entries to matched views and replay moments, and question suggestions.
