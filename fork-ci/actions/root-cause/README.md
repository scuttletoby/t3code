# root-cause

Does a bug-fix pull request say what really went wrong, and name the test that proves it? Briefs and the review skill
ask agents to fix the real cause, not one case of it; this action checks that the pull request body at least says
which cause it fixed and where, so a reviewer can judge it. In `report` mode (the default) it only warns; in `require`
mode it fails the step, so a project can make it a required check. With `prove`, it also runs the named test with the
fix taken out, to show the test fails without it (see [Prove](#prove); that part only warns).

## Use

Run it on `pull_request`, with `edited`, `labeled` and `unlabeled` among the types so an edited body or a changed
label is judged again. Without `prove` it needs no checkout: it reads the pull request, its linked issues, its changed files and the
files its Cause names through the API. [`root-cause-caller.example.yml`](root-cause-caller.example.yml) is a whole
caller workflow:

```yaml
permissions:
  pull-requests: read # the body, labels and changed files
  issues: read # the linked issues
  contents: read # the tree and the file a Cause names
steps:
  - uses: scuttletoby/t3code/fork-ci/actions/root-cause@<release sha> # ci/vN
    with:
      mode: report # or require
```

A label added to a linked issue starts no pull request event. So the example also runs on `issues` (`labeled`,
`unlabeled`) in a second job with `actions: write`: there the action reads the open pull requests, and for each one
whose body links that issue it re-runs this workflow's newest finished `pull_request` run, so the pull request's own
check judges the new label. A run still queued or running then is not re-run: it reads the labels when it gets there,
so one that read them just before the change finishes with the old answer, and the pull request's next event judges
it again. A run waiting for a maintainer's approval (a first-time contributor's) is not re-run either. One failed
re-run does not stop the others: it is a warning and is named in `failed`. GitHub re-runs no run older than 30 days;
such a pull request is judged again at its next push or edit. At most 20 pull requests are re-run for one label
change, and a warning says how many more link the issue. An issue's title edit (a new "flaky") is judged at the pull
request's next event.

| Input     | Default                       | What it is                                                                    |
| --------- | ----------------------------- | ----------------------------------------------------------------------------- |
| `mode`    | `report`                      | `report` warns and never fails; `require` fails the step; `off` reads nothing |
| `labels`  | `bug,type:bug`                | the bug labels, comma-separated, case ignored; replaces the default list      |
| `title`   | `\bflak(?:y\|e\|es\|iness)\b` | a linked issue whose title matches (case ignored) is a flaky-test issue       |
| `pr`      | the event's pull request      | the pull request number                                                       |
| `issue`   | the `issues` event's issue    | re-run the checks of the open pull requests that link it (no `pr` then)       |
| `repo`    | `github.repository`           | only this repository's issues count as linked                                 |
| `prove`   | `false`                       | `true`: run the named test with the fix taken out ([Prove](#prove))           |
| `command` | none                          | with `prove`, the shell command that runs the test files; `{files}` is them   |
| `path`    | `.`                           | with `prove`, a checkout of the pull request's head commit                    |
| `token`   | `github.token`                | reads the pull request, issues and contents; re-runs runs for `issue`         |

| Output       | Value                                                                                        |
| ------------ | -------------------------------------------------------------------------------------------- |
| `status`     | `not-a-fix`, `ok`, `lacking` or `could-not-read` (with `issue`: `rerun` or `could-not-read`) |
| `missing`    | the parts the body lacks, a JSON array (names below)                                         |
| `issues`     | the numbers that made it a bug fix (the pull request's own for its own label), a JSON array  |
| `tests`      | the test files the Regression test part names that the pull request adds or changes, JSON    |
| `proof`      | with `prove`: `fails-on-base`, `passes-on-base`, `could-not-run` or `skipped`; else empty    |
| `load-error` | with `prove`: `true` when the test failed on the merge base only as far as loading           |
| `rerun`      | with `issue`: the pull requests whose run was re-run, a JSON array                           |
| `failed`     | with `issue`: the pull requests whose re-run failed, a JSON array                            |

## Which pull requests are bug fixes

A pull request is a bug fix when it carries a bug label itself, or its body links an issue of the same repository that
carries a bug label or whose title says flaky, flake or flakiness. A link is a closing keyword or "Part of" (`Fixes #12`,
`Closes: #12`, `Part of #12, #13`, `Fixes #12 and #13`, `Resolves owner/name#12`, or the issue's URL after the
keyword). These do not count: a link inside a code block or an HTML comment, a bare `#12` or "See #12", another
repository's issue, a pull request, and a number with no issue (a typo). At most 20 links are read.

## What the body must say

```markdown
**Cause:** what really went wrong, at `apps/server/src/cache.ts:42`.

**Regression test:** `apps/server/src/cache.test.ts`, red on the old code.
```

A part starts at a line that is its label and a colon (`Cause:`, `Root cause:`, `Regression test:` or
`Regression tests:`, bold allowed, case ignored) or at a heading with that name (`## Cause`). It runs to the next
heading or bold label. Text in fenced code blocks and HTML comments is skipped, so a quoted or commented template does
not count. What is missing is named:

- `cause`: no Cause part, or an empty one;
- `cause location`: the Cause names no real place in the code. A place is `path/file.ext:line` or a link to this
  repository ending in `#L42` (`https://github.com/owner/name/blob/<ref>/path#L42`). Its path must be a file the pull
  request changes or a file in the head commit (a shorter path that ends one counts), and its line must be within
  that file as it is at the head, or was on the base for a changed, renamed or deleted file. So `example.com:443`,
  `v1.2:3` and a made-up path are no place. At most 10 places and 10 file reads are looked at;
- `regression test`: no Regression test part, or an empty one;
- `test file`: the part names no test file (a path, or a link to this repository's file, with a `test`, `tests`,
  `__tests__` or `spec` folder, or a name such as `x.test.ts`, `test_x.py`, `x_test.go`, or `FooTest.java`);
- `test not changed`: none of the test files it names is one the pull request adds or changes (a shorter path that
  ends one of them counts; a test file it deletes does not).

## State

Nothing is stored. Every run reads the pull request, its linked issues, its changed files and the files its Cause
names as they are now, so a fixed body or a removed label clears the report on the next run, and the example's
concurrency group cancels an older run. A linked issue's label change re-runs the pull request's check (see Use);
that step is `could-not-read` only when it re-ran nothing and a failure was more than a run older than 30 days. A
read that fails (other than a linked number with no issue, or a Cause path that is no file) is `could-not-read`, never
a pass: `require` fails it. Bad arguments and an unforeseen error fail in `require` mode and warn in `report` mode.

Only fixed part names, issue numbers, label names and the paths of the named test files reach the log, the job
summary and the outputs; no body text does. With `prove`, the tests' output tail does too.

With `prove`, the checkout is reset to its head commit after the runs (also when one stops with an error), and a run
that starts from a checkout with changes of its own refuses (`could-not-run`) rather than reset them. So a second run
starts from the same tree and gives the same answer. A job stopped half-way leaves the checkout with the fix taken
out; `git reset --hard HEAD` brings it back (a CI runner is thrown away anyway).

## Prove

With `prove: true`, the test files in `tests` run in the checkout at `path` (the pull request's head commit; depth 1 is
enough, the action fetches the merge base itself from `origin` with the checkout's own credentials), through the
caller's `command`, whose `{files}` becomes their paths, shell-quoted. They run twice:

1. as they are at the head, the control: a test that fails there proves nothing here (`could-not-run`, its output
   shown; the project's own CI judges the head);
2. with the fix taken out: every changed file that is no test file (the names above, folders such as `tests/`
   included, so a changed fixture stays) is put back as it is at the merge base. A file the pull request adds is
   removed, one it deletes comes back, and a renamed one comes back under its old name. The test files stay as they
   are at the head.

A failure on the merge base is `fails-on-base` (the test proves the fix), a pass `passes-on-base` (a warning: the
test does not need the fix). `skipped` when there is nothing to prove: not a bug fix, no named test file the pull
request adds or changes, or only test files changed (a flaky test fixed in itself). `could-not-run`: git-clean refused the checkout's git config
(below; no git runs then), the checkout is not the head commit or has changes of its own, the merge base could not be read or fetched, the tests ran over 15
minutes (their whole process group is killed), or they fail on the head too. The summary and the log show the last 40
lines of the deciding run's output (in the log between stop-commands markers, so no line becomes a workflow command).

Known limit: a test that fails on the merge base only because it cannot load (it imports a module or a name the fix
adds) counts as failing; such a run is marked `load error` (`ModuleNotFoundError`, `Cannot find module`, a missing
export and the like in its output, not in the head run's) so a reviewer checks that it also fails for the cause.

The proof only warns, in `report` and `require` mode alike: `require` judges the body alone. The command runs the pull
request's code, so the job that proves gets read permissions only; the command gets no token and none of the runner's
files that change later steps (`GITHUB_ENV`, `GITHUB_PATH`, `GITHUB_OUTPUT`, the summary). It runs with `PYTHONDONTWRITEBYTECODE=1`: a
`.pyc` left by the head run would stand in for a same-size fix taken out. Other caches a test runner keeps between
the two runs are the command's to switch off. Fork CI runs it in
`.github/workflows/fork-root-cause.yml`: a body-check job first (no checkout but the action), then the proof job only
when `tests` is not empty.

Before any git call in the checkout, prove runs fork-ci [git-clean](../git-clean/README.md)'s `check --require` on
`path`: a `.git` config that `actions/checkout` does not write (one an earlier job left, which could make git run its
code) is refused with a warning, no git runs and the proof is `could-not-run`; the step still passes. Every git call
then runs with git-clean's safe settings. Without `prove` there is no checkout and no git.

Whether the fix reaches the cause rather than one case of it is a review lens question: a bug fix's result is also
an annotation on its head (a warning as above, or a notice for a complete body and for `fails-on-base`), which the
review kit's lens packet and the nightly audit's lens brief show to the lenses
([review skill](../../fork-kit/review/SKILL.md#root-cause)). Not a fix: no annotation.

## Test

`python3 fork-ci/actions/root-cause/root_cause.test.py` (needs PyYAML).
