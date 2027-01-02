# merge-conveyor: the merge conveyor's fast lane, which merges every green ready pull request at once

`merge-fast.sh` is the fast lane of the merge conveyor. Each run merges every green pull request that has the ready
label. The conveyor judges the first red result immediately, once per head and set of failed runs. It never reruns
failed jobs. Related or unexplained failures stay red for the writer. With the bypass enabled, a full run can
merge when every failure is unrelated or reserved for the nightly audit. The conveyor records the evidence in a
pull request comment and files a follow-up issue for each check.

A failed setup step, cancellation, timeout or startup failure can explain an infrastructure failure in a non-test
job. A missing failed step alone proves nothing. A test that did not run stays red. A pull request that has only
run the cheap tier still needs its one head run.

A ready one that can merge only after main's newest commits (GitHub refused it as behind, or its head run cannot run
on its old workflow file) gets GitHub's update branch, a clean merge of main, and no label; one that can merge as it is
is never updated.
Its rules are written at the top of [`merge-fast.sh`](merge-fast.sh).
[`merge-hold-lib.sh`](merge-hold-lib.sh) is the hold check that it shares with the conveyor's other scripts, and
[`newest-checks.jq`](newest-checks.jq) reads the newest run of each check.

The scripts are general. Every project fact comes from the project's config file, `.github/merge-conveyor.json` (the
fork's own: [`.github/merge-conveyor.json`](../../.github/merge-conveyor.json)):

| Key                                                             | What                                                                                                                     |
| --------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------ |
| `repository`, `baseBranch`                                      | The repository and the branch that pull requests merge into.                                                             |
| `ownerOnly`, `owners`                                           | In a public repository (`true`), only authors that match the `owners` regex take the lane.                               |
| `labels.ready` / `first` / `hold`                               | The merge switch, the label that merges first, and the labels that keep a pull request out.                              |
| `labels.deferred` / `bypassed`                                  | Put on after a merge (review deferred to the nightly audit) and after an owner bypass.                                   |
| `labels.followUp` / `followUpExtra`                             | The label used to find follow-up issues for bypassed checks, plus any other labels those issues get.                     |
| `workflows.pullRequest`                                         | The pull request workflow. Its head run (inputs `ref` and `head`) posts `checks.fullResult`.                             |
| `workflows.baseNightly`                                         | The base branch's full run, compared with when a check is red.                                                           |
| `workflows.movesBase`                                           | The workflow that moves the base branch. Merges wait while it runs.                                                      |
| `checks.result` / `fullResult` / `minimum` / `aggregates`       | The result checks, the fewest checks a complete head has, and the regex of the result checks that are judged via others. |
| `checks.testJobs` / `never`                                     | Jobs that are never counted as infra failures, and checks that are never bypassed (a secret scan).                       |
| `checks.night` / `nightSteps` / `nightTestSteps` / `nightTests` | Checks, steps and tests that only run at night: they never block a merge.                                                |

A missing file, a missing key or a bad value (an empty name, or a regex that does not compile) stops the run before
it reads anything: nothing is merged, and it exits 1.

## Install on the conveyor host

The host's conveyor (its timer, lock and lane switch) runs `merge-fast.sh` from a copy of this folder taken at a
release commit. It sets two variables:

- `MF_CONFIG`: a copy of the project's `.github/merge-conveyor.json` from its default branch. Replace this copy when
  the file changes.
- `MF_DIR`: the conveyor's state folder (`conveyor.log`, `review-deferred.jsonl`, and the per-pull-request records).
  Keep the folder it already uses. The nightly audit reads `review-deferred.jsonl` there. The conveyor still
  reads verdicts from `merge-fast-reruns` and ignores old `rerun` entries. No migration is required.

Optional: `MF_MAX`, `MF_HEAD_RUNS`, `MF_SLEEP`, `MF_CU_BIN` and `MF_CU_CONFIG` (the header of `merge-fast.sh` says
what each does). A thin adapter at the path the conveyor runs is enough:

```sh
#!/bin/sh
MF_CONFIG=<config copy> MF_DIR=<state folder> exec bash <this folder>/merge-fast.sh
```

Scripts that source `merge-hold-lib.sh` set `MH_DIR`, `MH_REPO` and `MH_WORKFLOW` (`workflows.movesBase`). Without
them, every check holds.

## API reads

The scripts read GitHub through `gh`. Each round reads the pull request list once, then judges every pull request
from its row. A pull request is only read again right before a merge call, or before a head run is dispatched (a
head run is the full suite, so it is worth one light read to never start one on a head that moved), and once after
GitHub refused a merge (whether it is behind). The base
branch's tip is read once until a merge moves it. The base branch's jobs and each failed job are read once per run.

## Tests

`bash fork-kit/merge-conveyor/tests/merge-fast.test.sh` and `tests/merge-hold.test.sh` use a fake `gh`, so nothing real
is read, labelled or merged. Every run uses the fork's config, unless a test passes another one.
