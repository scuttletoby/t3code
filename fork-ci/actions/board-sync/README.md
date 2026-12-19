# board-sync

Keeps a GitHub Project (v2) board and the repository's issues in step with the work, on the GitHub event itself. No
timer: a board that is brought up to date once a day is out of date the rest of it. Off unless the project's
`.t3code/issues.json` has a `board` section.

| Event                                   | What changes                                                                                                                                                                                                                                                                                          |
| --------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| issue opened, reopened, (un)labelled    | its card is added if missing; Status and the other configured fields follow its labels                                                                                                                                                                                                                |
| pull request opened, edited, relabelled | its card (`pullRequests.add`); the issues it names get their card and move to the working status                                                                                                                                                                                                      |
| pull request merged                     | its card goes (`pullRequests.onMerge`); every issue it fixes that is still open is closed with a comment naming it (what GitHub's own closing misses: another base branch, a form it does not read); every issue it names gets `- MM-DD: #PR merged (title)` in its "Current state"; their cards move |
| pull request closed unmerged            | its card goes (`pullRequests.onClose`); the cards of the issues it named are brought in step (a working status stays: a person or another pull request may hold it)                                                                                                                                   |
| issue closed                            | its card goes, or moves to Done (`issues.onClose`)                                                                                                                                                                                                                                                    |

An issue "named" by a pull request: a line of its body in [issue-state](../issue-state/README.md)'s forms (`Fixes #N`,
`Part of #N: ...`) or one of GitHub's own closing references. "Fixes": a clear `Fixes #N` line or a GitHub closing
reference. An issue with the owner-question label (`ownerLabel`) is never closed by it, only named in the log.

## Runs again, stops half-way, old state

Every run reads the item as it is now (never the event's copy) and writes only what differs, so:

- **Again:** the same event twice, or a rerun, writes nothing the second time. Adding a card that exists returns it;
  the fixed comment carries a marker and is not posted twice; a "Current state" section that names the pull request
  already gets no second line.
- **Half-way:** a run that stopped after the comment and before the close is finished by the next run of the same pull
  request or issue (the marker stops a second comment). A card added without its fields gets them on the next event of
  that item.
- **Old or empty state:** an item without a card gets one on its next event; one without a Status gets the label one or
  the new one. A dropped event (concurrency keeps one pending run) is caught by the next event of the same item, and
  `backfill` once catches up a whole board (a new board, or an outage). Archived cards and other repositories' cards are
  never touched. A board whose pages do not add up to its own count is never backfilled from.

GitHub refusing a call for load (rate limit, 5xx) is tried again with a growing pause, at most six times, then the run
fails red. A comment is never posted again without the marker check first.

One limit: GitHub has no compare-and-set for an issue body, so a person or another tool (issue-state's merge, a second
merge naming the same issue) that writes the body in the same seconds can undo the "Current state" line, or have its own
edit undone. The run reads the body right before it writes, which keeps that window to about a second.

## Workflows

Pull request code never runs: a pull request event gets a relay workflow without secrets or a checkout, and its
`workflow_run` (which runs the default branch's workflow) does the work with the tokens. `issues` events always run the
default branch's workflow.

```yaml
# .github/workflows/board-pr.yml: the relay
name: board-pr
on:
  pull_request:
    types: [opened, reopened, edited, labeled, unlabeled, closed]
permissions: {}
jobs:
  relay:
    runs-on: ubuntu-latest
    steps:
      - run: echo "board-sync reads pull request ${{ github.event.pull_request.number }} in its workflow_run"
```

```yaml
# .github/workflows/board.yml
name: board
on:
  issues:
    types: [opened, reopened, closed, labeled, unlabeled]
  workflow_run:
    workflows: [board-pr]
    types: [completed]
permissions:
  contents: read
  issues: write
  pull-requests: read
concurrency:
  group: board-${{ github.event.issue.number || github.event.workflow_run.head_sha }}
  cancel-in-progress: false
jobs:
  sync:
    if: github.event_name == 'issues' || (github.event.workflow_run.event == 'pull_request' && github.event.workflow_run.head_repository.full_name == github.repository)
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          sparse-checkout: .t3code/issues.json
          sparse-checkout-cone-mode: false
      - uses: scuttletoby/t3code/fork-ci/actions/board-sync@<sha> # ci/vN
        with:
          board-token: ${{ secrets.BOARD_TOKEN }}
```

A pull request from a fork of the repository is left to its own events (its card comes from the issues it names when
they change, or from `backfill`).

## Token

The workflow token reads and writes the issues. The board needs its own, as `board-token`:

- **A user-owned project:** a classic personal access token with the `project` and `repo` scopes, made by the owner of
  the project, saved as an Actions secret (for example `BOARD_TOKEN`). Fine-grained tokens, GitHub Apps and the
  workflow token cannot reach a user's project.
- **An organization project:** a GitHub App token or a fine-grained token with the organization's Projects permission.

An empty `board-token` (the secret is missing) skips the board with a warning; the issue side still runs.

## Backfill

Once, for a new board or after an outage, with a token or login that can write the project:

```sh
python3 fork-ci/actions/board-sync/board_sync.py backfill --repo OWNER/NAME --config .t3code/issues.json --dry-run
```

It reads the whole board and every open issue (and pull request, with `pullRequests.add`) first, refuses to write from a
partial read, then adds what has no card, sets its fields, and applies the closed and merged rules to this repository's
cards. Running it again changes nothing. Without `BOARD_TOKEN` in the environment it uses the `gh` login.

## Config

```json
{
  "board": {
    "project": { "owner": "octo", "number": 5 },
    "status": {
      "field": "Status",
      "new": "Todo",
      "working": "In progress",
      "done": "Done",
      "labels": { "status:blocked": "Blocked", "status:needs-owner-decision": "Needs owner" }
    },
    "fields": {
      "Priority": {
        "labels": { "prio:high": "P1 high", "prio:low": "P3 low" },
        "follow": true,
        "keep": ["P0 now"]
      },
      "Area": { "labels": { "plugin:chat*": "Chat", "area:world": "World" }, "default": "Other" }
    },
    "issues": { "onClose": "remove" },
    "pullRequests": { "add": true, "onMerge": "remove", "onClose": "remove" },
    "closeFixed": true,
    "currentState": { "heading": "## Current state", "create": true },
    "ownerLabel": "status:needs-owner-decision"
  }
}
```

| Key              | Meaning                                                                                                                                                                                                        |
| ---------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `project`        | the board: its owner (user or organization) and number                                                                                                                                                         |
| `status`         | the status field (single select) and its `new`, `working` and `done` options; `labels` maps a label (or glob) to an option, the first entry that matches wins                                                  |
| `fields`         | other single-select fields: `labels` as above; `follow` true moves the field when the labels change, false sets it only while empty; `keep` options are never moved (set by hand); `default` fills it if empty |
| `issues.onClose` | `remove` (default `done`) or `keep`                                                                                                                                                                            |
| `pullRequests`   | `add` pull requests to the board (default true); `onMerge` (default `done`) and `onClose` (default `remove`)                                                                                                   |
| `closeFixed`     | close the issues a merged pull request fixes, if still open (default true)                                                                                                                                     |
| `currentState`   | the heading of the section a merged pull request adds its line to (the first heading that starts with it); `create` adds the section on top when missing. `null` or absent: no lines                           |
| `ownerLabel`     | issues with it are never closed by a merge (default `status:needs-owner-decision`)                                                                                                                             |

Status, item by item: a status label sets its option. Without one, an empty status, `done` on an open item, or a label
option whose label was taken off (the item's label history says so: one more read, only in that case) becomes `working`
(an open pull request names the issue) or `new`; `new` becomes `working` when a pull request names it; anything else,
also a label option set by hand without that label ever, stays. `issue_comment` events are read too: a tool that
changes labels with the workflow token starts no `issues` event, so a step after it in the same job brings the card in
step. Unknown keys, field or option names the
project lacks, and fields that are not single select are config errors (a red run, never a silent skip).

Run the tests: `python3 fork-ci/actions/board-sync/board_sync.test.py`.
