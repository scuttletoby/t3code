# board-sync

Keeps a GitHub Project (v2) board and the repository's issues in step with the work, on the GitHub event itself. No
timer: a board that is brought up to date once a day is out of date the rest of it. Off unless the project's
`.t3code/issues.json` has a `board` section.

| Event                                   | What changes                                                                                                                                                                                                                                                                                          |
| --------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| issue opened, reopened, (un)labelled    | its card is added if missing; Status and the other configured fields follow its labels                                                                                                                                                                                                                |
| pull request opened, edited, relabelled | its card (`pullRequests.add`); the issues it names get their card and move to the working status                                                                                                                                                                                                      |
| pull request merged                     | its card goes (`pullRequests.onMerge`); every issue it fixes that is still open is closed with a comment naming it (what GitHub's own closing misses: another base branch, a form it does not read); every issue it names gets `- MM-DD: #PR merged (title)` in its "Current state"; their cards move |
| pull request closed unmerged            | its card goes (`pullRequests.onClose`); the issues it named follow the same status rule as a merge                                                                                                                                                                                                    |
| issue closed                            | its card goes, or moves to Done (`issues.onClose`)                                                                                                                                                                                                                                                    |

An issue "named" by a pull request: a line of its body in [issue-state](../issue-state/README.md)'s forms (`Fixes #N`,
`Part of #N: ...`) or one of GitHub's own closing references. "Fixes": a clear `Fixes #N` line or a GitHub closing
reference. An issue with the owner-question label (`ownerLabel`) is never closed by it, only named in the log; nor is
one a person reopened after the merge.

For **cards only**, `Part of #N` and `Fixes #N` anywhere in a title also count. A title alone never closes an issue
or adds a "Current state" line. On close or merge, an open issue goes from `working` to `new` unless another open,
trusted pull request names it or it has `status:in-progress`. Mapped status labels still take precedence. A status
set after the close survives a rerun, except where a label or `labelOnly` controls it. The comparison uses the Status
field's update time and the pull request's close time. Changes in the same second count as preceding the close.
After a run sets an issue's card to `working`, it reads the open pull requests once more: when the last one closed in
the meantime, it takes the card back to `new`, unless someone has moved it since.

Only a pull request from a branch of the repository whose author has write access (`OWNER`, `MEMBER`,
`COLLABORATOR`) moves, closes or edits the issues it names. A fork or an author without write access gets its own
card only. Backfill skips adding missing fork cards. Its text is not trusted: anyone can open a pull request on
an existing branch, and a body can be edited after the merge. The author check is GitHub's author association: in an
organization, `MEMBER` is any member and a `COLLABORATOR` may have read access only, so it fits a user-owned repository
or an organization whose members and collaborators all write. A pull request opened by an app or a bot is never trusted.

## Runs again, stops half-way, old state

Every run reads the item as it is now (never the event's copy) and writes only what differs, so:

- **Again:** the same event twice, or a rerun, writes nothing the second time. Adding a card that exists returns it;
  the fixed comment carries a marker (every comment page is read) and is not posted twice; a "Current state" section
  that has the pull request's own `: #N merged` line gets no second one. An issue reopened after the merge stays open.
- **Half-way:** a run that stopped after the comment and before the close is finished by the next run of the same pull
  request or issue (the marker stops a second comment). A card added without its fields gets them on the next event of
  that item.
- **Old or empty state:** an item without a card gets one on its next event; one without a Status gets the label one or
  the new one. A dropped event (concurrency keeps one pending run) is caught by the next event of the same item, and
  `backfill` once catches up a whole board (a new board, or an outage). Archived cards and other repositories' cards are
  never touched. A board whose pages do not add up to its own count is never backfilled from. A label status is reset
  only for a label taken off after the status was last set, unless listed in `labelOnly`. Missing or transferred
  items are skipped. Rerun a failed close by pull request number to recompute its issues.
- **A broken board token** (expired, scope taken away): the issue side of the pull request (closes, lines) is done
  first; the run is red afterwards. Each issue is tried on its own: one that always fails (locked, a body too long)
  makes the run red but never stops the others.

GitHub refusing a call for load is tried again with a growing pause, at most six times, then the run fails red. Load is
read from GitHub's own signals only: the HTTP status (429, 5xx, a 403 rate limit), a GraphQL `RATE_LIMITED` error or
GitHub's fixed "Something went wrong while executing your query" timeout, or no answer at all; never from user text.
A missing project in the response gets the same retry budget. After the last attempt the other cards share the
failure. A comment is never posted again without the marker check first, and a
body write is never sent again with the text read before the pause: it is read and planned again.

One limit: GitHub has no compare-and-set for an issue body, so a person or another tool (issue-state's merge, a second
merge naming the same issue) that writes the body in the same second can undo the "Current state" line, or have its own
edit undone. The run reads the body right before each write, which keeps that window to about a second. Likewise an
issue run and a pull request run can set the same card's Status seconds apart (the later one wins), and a status label
taken off while a run is setting its status can leave that status on the card until someone changes it.

## Workflows

Use a secret-free relay for open and edit events. Its `workflow_run` looks up all pull requests for the head
repository owner and branch, then checks the exact repository, branch and SHA. A reused branch can have several pages.
For closes use [`pull_request_target`](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request_target)
because a conflict can suppress `pull_request`. Remove `closed` from the relay to avoid processing a close twice.

Allow the board workflow in the repository's Actions event policy. Keep the environment restricted to the default
branch. Use a fixed trusted checkout and pin the action to the full release commit. Pass only the numeric pull request
number to `command: pr`. Never check out a pull request ref or evaluate its text in a shell. The generic `event`
command still refuses both pull request event types.

```yaml
# .github/workflows/board-pr.yml
name: board-pr
on:
  pull_request:
    types: [opened, reopened, edited, labeled, unlabeled]
permissions: {}
jobs:
  relay:
    runs-on: ubuntu-latest
    steps:
      - run: echo "board-sync will read this pull request"
```

```yaml
# .github/workflows/board.yml (default branch main)
name: board
on:
  issues:
    types: [opened, reopened, closed, labeled, unlabeled]
  workflow_run:
    workflows: [board-pr]
    types: [completed]
  pull_request_target:
    types: [closed]
  workflow_dispatch:
    inputs:
      issue:
        description: Issue number to sync
        required: true
        type: string
permissions:
  contents: read
  issues: write
  pull-requests: read
concurrency:
  group: board-${{ github.event.issue.number || inputs.issue || github.event.pull_request.number || github.event.workflow_run.head_sha }}
  cancel-in-progress: false
jobs:
  sync:
    if: github.ref == 'refs/heads/main' && (github.event_name != 'workflow_run' || github.event.workflow_run.event == 'pull_request')
    runs-on: ubuntu-latest
    environment: board
    steps:
      - uses: actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803 # v6.1.0
        with:
          ref: refs/heads/main
          persist-credentials: false
          sparse-checkout: .t3code/issues.json
          sparse-checkout-cone-mode: false
      - uses: scuttletoby/t3code/fork-ci/actions/board-sync@<sha> # ci/vN
        with:
          command: ${{ github.event_name == 'pull_request_target' && 'pr' || github.event_name == 'workflow_dispatch' && 'issue' || 'event' }}
          number: ${{ github.event.pull_request.number || inputs.issue || '' }}
          board-token: ${{ secrets.BOARD_TOKEN }}
```

An issue closed with the workflow token starts no `issues` run. Give that job `actions: write` alongside its existing
permissions. After a successful close, dispatch the board with the same token in `GH_TOKEN` and the issue number in
`ISSUE`.

```sh
gh workflow run board.yml --repo "$GITHUB_REPOSITORY" --ref main -f issue="$ISSUE"
```

## Token

The workflow token reads and writes the issues. The board needs its own, as `board-token`:

- **A user-owned project:** a classic personal access token with the `project` and `repo` scopes, made by the owner of
  the project. Fine-grained tokens, GitHub Apps and the workflow token cannot reach a user's project. Such a token can
  write every repository of its owner, so save it as an **environment** secret (for example `BOARD_TOKEN` in an
  environment `board` whose deployment branches are the default branch only), not a repository secret: a workflow on
  any other branch then cannot read it. `workflow_run` and `issues` runs are on the default branch, so they get it.
  Each run of a job with an environment adds an entry to the repository's Deployments list (no harm, some noise).
- **An organization project:** a GitHub App token or a fine-grained token with the organization's Projects permission.

An empty `board-token` (the secret is missing) skips the board with a warning; the issue side still runs. In Actions an
empty repository `token` is a red run: a `gh` login stored on a self-hosted runner never stands in for either token.

## Backfill

Once, for a new board or after an outage, with a token or login that can write the project:

```sh
python3 fork-ci/actions/board-sync/board_sync.py backfill --repo OWNER/NAME --config .t3code/issues.json --dry-run
```

It reads the whole board and every open issue (and pull request, with `pullRequests.add`) first, refuses to write from a
partial read, then adds what has no card, sets its fields, and applies the closed and merged rules to this repository's
cards. Running it again changes nothing. Outside Actions, without `BOARD_TOKEN` in the environment it uses the `gh`
login.

**Finished work too:** `--done-days 30` also adds every issue closed and pull request merged (not from a fork) in the
last 30 days that has no card, in the done status with its other fields from its labels, so a board that starts now
still shows the last month's finished work. Only where the rule is `done` (`issues.onClose`, `pullRequests.onMerge`);
a pull request closed unmerged is not finished work. Archived cards stay archived (a board's auto-archive is not undone).
The lists are read newest-updated first and stop at the first item updated before the window; an item that changes
while the pages are read can be missed and is picked up by a rerun. With an Actions `workflow_dispatch`, the inputs are
`command: backfill` and `done-days: 30`.

Writes go in groups of 20 items. Before each group it reads the board token's GraphQL budget: under `--budget-floor`
points left (default 3300 of 5000, at most two thirds of the token's own limit; 0 is off) it waits once for GitHub's
reset, then goes on. That token's budget is shared with every other tool that uses it. A run stopped half-way is
finished by the next one.

## API cost

Measured with GraphQL `rateLimit { cost }` on a board of about 1,650 cards (17 pages):

| Run                               | Board token                                      | Repository token                          |
| --------------------------------- | ------------------------------------------------ | ----------------------------------------- |
| `backfill` (with `--done-days 7`) | 1 point for the project, 1 per page of 100 cards | 1 per page of 100 issues or pull requests |
| an issue event                    | 1 (the project and the card in one call)         | 1                                         |
| a pull request event              | 1, then 1 per issue it names                     | 1 per item                                |

A card's values are read by name, only the fields the config manages (`fieldValueByName`), not as a list under each
card: GitHub counts a list under each of 100 cards as 100 more requests, which doubled the cost of a page. The project
is asked for as a user's and as an organization's in the same call. Writes go 20 to a call.

The table covers base reads. A relay adds one repository REST call per 100 branch matches. A direct close skips
that lookup. When a close or a stale `labelOnly` status needs the other open pull requests, the run shares one
repository GraphQL call per 100 open pull requests (at least one). Backfill reuses its open list when enabled.
These calls include closing references and can cost multiple points. Label history, issue edits and card writes
are additional.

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
      "labels": { "status:blocked": "Blocked", "status:needs-owner-decision": "Needs owner" },
      "labelOnly": ["Needs owner", "Blocked"]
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

`status.labelOnly` defaults to `[]`. List options from `status.labels` that must have a matching label. Without
one they become `working` when an open trusted pull request names the issue, otherwise `new`. Other label options
use label history to preserve manual changes. An empty status or `done` on an open item resets to `new` or
`working`. An open pull request promotes `new` to `working`.

`issue_comment` events are read too: a tool that
changes labels with the workflow token starts no `issues` event, so a step after it in the same job brings the card in
step. Unknown keys, field or option names the
project lacks, and fields that are not single select are config errors (a red run, never a silent skip).

Run the tests: `python3 fork-ci/actions/board-sync/board_sync.test.py`.
