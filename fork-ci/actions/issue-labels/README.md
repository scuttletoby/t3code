# issue-labels

Runs the fork kit's label tool ([fork-kit/labels](../../../fork-kit/labels/README.md)) from a workflow, so a project's
issue labels follow GitHub's own links and agent claims without anyone setting them. The output goes to the job
summary; the step fails when the tool refuses (a label the repository lacks, a broken config) or GitHub fails.

- **`status`** puts `size:big` on an open issue with sub-issues (in place of another size), and `status:blocked` on
  one while an issue that blocks it ("blocked by") is open; it takes `status:blocked` off once all of them are closed.
  With required groups in the config it also puts `status:needs-labels` on an issue that lacks one of them and takes
  it off once each has a label.
- **`stale`** takes off each agent claim (`status:in-progress` with its claim comment) older than `hours` that no open
  pull request mentions.
- **`sync`** creates the config's labels the repository lacks and fixes their colour and description; it never
  deletes.

Each is a dry run unless `apply` is `true`, and each reads before it writes, so a second run changes nothing and a run
cut off half-way is finished by the next. A `status:blocked` or `status:in-progress` that a person put on with no link
or claim comment behind it is left alone.

| Input     | Default                    | Meaning                                                                 |
| --------- | -------------------------- | ----------------------------------------------------------------------- |
| `command` | (required)                 | `status`, `stale` or `sync`                                             |
| `apply`   | `false`                    | `true` writes                                                           |
| `config`  | `.t3code/issues.json`      | the project's issues config with its `labels` section, in the checkout  |
| `repo`    | `${{ github.repository }}` | `owner/name`                                                            |
| `hours`   | `24`                       | `stale`: the age of a claim that goes                                   |
| `token`   | `${{ github.token }}`      | reads issues; with `apply` writes labels and comments (`issues: write`) |

No outputs. Run `sync` once (by hand, from a reviewed dry run) before `status`: `status` refuses to put on a label the
repository does not have.

On issue events, not a timer: each run reads every open issue, so any event also catches up on the links that
start no run (a new sub-issue or "blocked by" link). The fork's own workflow is
[fork-issue-labels.yml](../../../.github/workflows/fork-issue-labels.yml) (with the owner-questions action). `stale`
releases agent claims, which only tools that claim need.

```yaml
on:
  issues:
    types: [opened, edited, closed, reopened, labeled, unlabeled, transferred]
permissions:
  issues: write
concurrency:
  group: issue-labels
jobs:
  labels:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@<sha>
        with:
          sparse-checkout: .t3code/issues.json
          sparse-checkout-cone-mode: false
      - uses: scuttletoby/t3code/fork-ci/actions/issue-labels@<release sha> # ci/vN
        with:
          command: status
          apply: true
```

Claims are made by the agent tooling (`labels.py claim` and `release`, see the kit's README), not by this action.
