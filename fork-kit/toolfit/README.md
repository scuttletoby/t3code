# toolfit: the project tool-fit report

At project start, and again when work gets stuck, an agent writes one **tool-fit report**: every way agents will see
and measure their results, each rated with evidence, the existing tools it checked, and the custom tools it proposes
with cost and benefit. The owner then decides only the real decisions. [SKILL.md](SKILL.md) is how an agent writes it;
this file is the format. Like the review kit it installs nothing: run it from a checkout of the fork.

| Command         | What                                                                                                  |
| --------------- | ----------------------------------------------------------------------------------------------------- |
| `check REPORT`  | names every problem with the report, one line each (exit 1); prints nothing when it holds (exit 0)    |
| `render REPORT` | the owner's short read in Markdown: the loops, then the decisions waiting on the owner, then the rest |
| `issues REPORT` | one JSON line `{"id", "title", "body"}` per approved proposal with no issue yet, to file with `gh`    |

`render` and `issues` check first and print nothing for a report that does not hold. A file that cannot be read or is
not JSON exits 2. Python standard library only, no network.

```
python3 -I fork-kit/toolfit/toolfit.py check fork-kit/toolfit/report.example.json
```

## The format (version 1)

One JSON object; a key the format does not know is refused, so a typo cannot drop a field silently.
[report.example.json](report.example.json) is a full example.

| Key         | What                                                                 |
| ----------- | -------------------------------------------------------------------- |
| `version`   | `1`                                                                  |
| `project`   | the repository, `owner/name`                                         |
| `date`      | the day it was written, `YYYY-MM-DD`                                 |
| `trigger`   | `kickoff` (project start) or `stuck` (work got stuck)                |
| `stuck`     | the signal that started a `stuck` run (only then, and then required) |
| `loops`     | the loops and their ratings, below                                   |
| `checked`   | the existing tools looked at before proposing anything, below        |
| `proposals` | the custom tools proposed, below (may be empty)                      |

**`loops`**: at least one entry for each of `build`, `test`, `run`, `see`, `measure` and `reach` (reach real users or
data). A loop with two ways in has two entries and counts as its better one.

| Key        | What                                                                                |
| ---------- | ----------------------------------------------------------------------------------- |
| `loop`     | one of the six                                                                      |
| `how`      | how agents do it today (required unless the rating is `missing`)                    |
| `rating`   | `missing`, `manual` (a person does a step), `slow` or `good`                        |
| `evidence` | what a reader can check: a run and its time, a file, an issue that waited, a search |

**`checked`**: each existing tool looked at (MCP servers, CLIs, test harnesses, upstream's own tools).

| Key       | What                                                   |
| --------- | ------------------------------------------------------ |
| `name`    | its name, unique in the report (proposals refer to it) |
| `kind`    | `mcp`, `cli`, `harness`, `upstream` or `other`         |
| `where`   | where it lives (optional)                              |
| `loops`   | the loops it could serve                               |
| `verdict` | `fits` (use it), `partly` or `no`                      |
| `note`    | what it does or lacks for this project                 |

**`proposals`**: each custom tool proposed.

| Key          | What                                                                                                                 |
| ------------ | -------------------------------------------------------------------------------------------------------------------- |
| `id`         | a short slug, unique in the report                                                                                   |
| `title`      | one line, also the issue title; unique in the report (case and spacing aside)                                        |
| `kind`       | `bridge`, `bot`, `probe`, `visual-diff`, `replay` or `other`                                                         |
| `loops`      | the loops it closes: while `approved` is `null`, none of them may already be rated `good`                            |
| `considered` | names from `checked` it was weighed against: at least one, none whose verdict is `fits`, each sharing a loop with it |
| `cost`       | `{"size": "small" \| "medium" \| "big", "note": "what it takes"}`                                                    |
| `benefit`    | one line                                                                                                             |
| `decision`   | `owner` or `agent`; a `medium` or `big` tool is always the owner's                                                   |
| `approved`   | `null` (not decided yet), `true` or `false`                                                                          |
| `issue`      | `null`, or the issue number once filed; only an approved proposal has one                                            |

A later run starts from the last report: a decided proposal stays as the record (its loop may be `good` by
now), and a tool that comes back keeps its first proposal rather than a new id, so `issues` never drafts it twice.

Every text field must say something and stays under 600 characters (names 80, titles 100): the report is a short
read, and longer evidence belongs in a linked file.

The last step of [`fork-adopt project apply`](../adopt/README.md) checks and renders the kickoff report, or points
the agent at the kickoff instructions when evidence still needs to be collected. Running it automatically on the
"stuck" signals of the loop detector remains in [#860](https://github.com/scuttletoby/t3code/issues/860).
