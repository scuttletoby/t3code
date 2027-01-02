# issue-state

Keeps issues true without anybody remembering it. A pull request body says what it does to issues, a check fails or
warns when it does not (`check`), and merging it updates those issues (`merge`). Off unless the project's
`.t3code/issues.json` has a `state` section. GitHub only.

## What a pull request writes

One line per issue, best under a heading (a line anywhere in the body counts, as `Fixes #N` does for GitHub):

```markdown
## Issues

Part of #12: done S1, S3
new: one line for work this found
Fixes #15
```

| Line                            | Merging it                                                                                |
| ------------------------------- | ----------------------------------------------------------------------------------------- |
| `Fixes #12` (`Closes` etc.)     | the whole issue is finished: every open step is ticked, GitHub closes it                  |
| `Part of #12: done S1, S3`      | ticks these steps with `(#PR)`; closes the issue when no step is left                     |
| `new: one line`                 | adds a step with the next free number and `(from #PR)` to the issue in the line above it  |
| `Part of #12: nothing finished` | nothing (a `new:` line below it still counts)                                             |
| `Part of #12: what is done`     | for an issue without a state block: one short comment (the pull request's title, if bare) |
| `No issue: why`                 | nothing                                                                                   |

An issue without a state block is one single step: `done S1` there is words like `what is done`, and only `Fixes`
closes it.

A line counts only when it is one of these forms from start to end. A list mark, bold and a full stop are fine, and so
are more words after the form in brackets, after a full stop or `;`, or after a dash between spaces: they are a comment
(`Part of #12: done S1 (the parser). S3 is next` ticks S1 only). Words straight after it (`done S1 in code`) and a
second issue on the line are not. `new:` stands directly below its issue's line or after a `;` in it, never in a
comment.

- **Unclear:** a line that starts like a form and goes on differently, a `new:` in another place or in backticks, or two
  lines that contradict each other. The check fails with the line and the form to write. Merged anyway, nothing is
  ticked, added or closed for that issue; one comment there says why.
- **`Fixes #N` inside other text** is not read, but GitHub itself may close #N for it. The check names it: reword it, or
  give it its own line.
- Links in code (a block indented by four spaces too), HTML comments and other repositories do not count
  ([root-cause](../root-cause/README.md) has the one reader of links).

**A revert** is a pull request like any other: `Part of #12: nothing finished` and `new: S1 again, #123 was reverted`.
Numbers are never reused, so S1 keeps its tick as history and the issue, if it was closed as completed, opens again.

## The state block of an issue

An issue with more than one step has one block, at the top of its body. People and tools edit the same text:

```text
<!-- issue-state -->
**State**
- [x] S1 What is done, in one line (#123)
- [ ] S2 What is left, in one line
<!-- applied: #123 -->
<!-- /issue-state -->
```

Every box needs its own step number. The `applied` line is the merge job's memory: a pull request in it is never worked
in again, so a tick somebody takes off stays off. Leave that line in. An issue without a block is one single step.

## Config

```json
{
  "state": {
    "mode": "require",
    "requireFrom": 1800,
    "mergedSince": "2026-12-07"
  }
}
```

| Key              | Default                                    | Meaning                                                                                     |
| ---------------- | ------------------------------------------ | ------------------------------------------------------------------------------------------- |
| `mode`           | `report`                                   | `report` warns, `require` fails the check                                                   |
| `requireFrom`    | `1`                                        | the first pull request number `require` fails; older ones only get the warning              |
| `mergedSince`    | (required)                                 | the day you switch it on: pull requests merged before it are never worked in                |
| `ownerLabel`     | `status:needs-owner-decision`              | an issue with this label is never closed by the job, and the check refuses `Fixes` for it   |
| `exemptBots`     | `dependabot`, `renovate`, `github-actions` | these bots' pull requests pass the check and change no issue (their text is not about them) |
| `exemptBranches` | none                                       | the same for head branches that match one of these globs (an upstream sync)                 |

An unknown key or a wrong value fails both commands.

## Kinds of machines

For a project whose product runs on several kinds of machines. With a `machines` section beside `state`, the same check
wants one line per kind in the body of every pull request that changes something a person can use:

```markdown
## Machines

- Windows PC: works: the new unit test passed on windows-2025, opened by hand on Windows 11
- Mac: refuses: "This needs macOS 15 or newer."
```

`works` needs how it was proven (three words or more), `refuses` the sentence the person sees, in quotes. A kind without
its line, an empty line, "not tried" and "later" are lacking. The check cannot tell a true proof from an invented one.

```json
{
  "state": { "mode": "require", "mergedSince": "2026-12-07" },
  "machines": {
    "kinds": ["Windows PC", "Mac"],
    "from": 120,
    "free": ["evals/*"]
  }
}
```

| Key     | Default    | Meaning                                                                          |
| ------- | ---------- | -------------------------------------------------------------------------------- |
| `kinds` | (required) | the names of the kinds, as the lines start                                       |
| `from`  | `1`        | the first pull request number it counts for; an older one is not judged at all   |
| `free`  | none       | more paths that are documentation, tests or CI here (globs; `*` crosses folders) |

Whether the section is needed is read from the changed files, never from the body. Free everywhere: `*.md`, `*.mdx`,
`docs/`, `.github/` and test files. `state`'s `mode`, `requireFrom`, `exemptBots` and `exemptBranches` count here too. A
list of changed files that GitHub does not give is `could-not-read`.

## Use

Two workflows: the check only reads, and the job that writes never starts on a pull request event, so it runs only the
default branch's code.

```yaml
on:
  pull_request:
    types: [opened, edited, reopened, synchronize]
concurrency:
  group: issue-check-${{ github.event.pull_request.number }}
  cancel-in-progress: true
jobs:
  issues:
    runs-on: ubuntu-latest
    permissions: { contents: read, issues: read, pull-requests: read }
    steps:
      - uses: actions/checkout@<sha>
        with:
          sparse-checkout: .t3code/issues.json
          sparse-checkout-cone-mode: false
      - uses: scuttletoby/t3code/fork-ci/actions/issue-state@<release sha> # ci/vN
        with:
          command: check
```

```yaml
on:
  push:
    branches: [main]
  schedule:
    - cron: "23 */6 * * *"
concurrency:
  group: issue-state # one at a time: two runs could both post a comment
  cancel-in-progress: false
jobs:
  merge:
    runs-on: ubuntu-latest
    permissions: { contents: read, issues: write, pull-requests: read }
    steps:
      - uses: actions/checkout@<sha>
        with:
          sparse-checkout: .t3code/issues.json
          sparse-checkout-cone-mode: false
      - uses: scuttletoby/t3code/fork-ci/actions/issue-state@<release sha> # ci/vN
        with:
          command: merge
```

Inputs: `command` (`check` or `merge`), `config`, `pr` (the event's), `dry-run` (`merge` only: prints, writes nothing),
`repo`, `token`. Output: `status` of `check` (`ok`, `lacking`, `could-not-read`, `not-checked`). To make it block a
merge, require the check job in the branch rules.

The check also lists open issues whose text names a changed file by its full path and that the body does not name, at
most 5. That list only warns, and an error while making it does not change the result.

`check --body-file FILE` (`-`: stdin) judges a body that is not on GitHub yet, with `--pr N` for an existing pull
request or `--head BRANCH` for a new one (`exemptBranches`; a new one counts as past `requireFrom`). It reads GitHub
in one query at most and skips the changed-files list. `--files-from FILE` (`git diff --name-only -z`) gives a new
pull request's files for the Machines section; without it, that section is left to CI. agent-guards'
`issues-named-guard` runs it, from the clone's main, when an agent writes a pull request body, so a body the check
refuses is refused before it costs a CI round.

## State

Nothing is stored outside the issues. Each `merge` run reads all pull requests merged into the default branch in the
last 7 days and does what is not done yet.

- **Runs again:** a pull request in the `applied` line is skipped, and a comment is posted once per pull request and
  reason.
- **Stops half-way:** tick, new step, `applied` line and closing are one write per issue, so an issue is done or not
  done. The next run does the rest. One issue's failure does not stop the others; the run ends red.
- **A body edited meanwhile:** the body is read again and planned again right before the write. GitHub has no
  conditional write, so an edit within that last moment (one request) is overwritten; the issue's edit history has it.
  The other way round, somebody saving an old copy over the job's write, is repaired by the next run.
- **When it closes:** only for a clear `Fixes`, or when this pull request itself ticked the last open step. Never because
  a step is unknown, gone or was ticked before.
- **A block it cannot read, an unknown step, no step named:** never guessed. One comment on the issue says so.
- **Steps that came or changed after the merge** are not ticked, because the pull request cannot have meant them (read
  from the issue's edit history; a text GitHub no longer has counts as no step). One comment names them. A `new:` step of
  an earlier pull request in the same run is such a step too.
- **An issue created after the merge** is left alone: the pull request named a number that was no issue yet.
- **Closed:** still ticked. It opens again only for a `new:` step, and not when it was closed as not planned or
  duplicate. **Reopened** after the merge: not closed again, and `Fixes` ticks nothing.
- **Moved, deleted (also while it runs), or a pull request's number:** left alone and named in the log.

A body can be edited after the merge. From an author without write access only the body as it was merged counts.
An unreadable answer from GitHub is `could-not-read`, never a pass: `require` fails it.

Cost: a check is about 5 GraphQL queries, a merge run about 3 per 100 merged pull requests plus two requests per issue
it changes.

## Test

`python3 fork-ci/actions/issue-state/issue_state.test.py`
