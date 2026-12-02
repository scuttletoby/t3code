# root-cause

Does a bug-fix pull request say what really went wrong, and name the test that proves it? Briefs and the review skill
ask agents to fix the real cause, not one case of it; this action checks that the pull request body at least says
which cause it fixed and where, so a reviewer can judge it. In `report` mode (the default) it only warns; in `require`
mode it fails the step, so a project can make it a required check.

## Use

Run it on `pull_request`, with `edited`, `labeled` and `unlabeled` among the types so an edited body or a changed
label is judged again. It needs no checkout: it reads the pull request, its linked issues, its changed files and the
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

| Input    | Default                       | What it is                                                                    |
| -------- | ----------------------------- | ----------------------------------------------------------------------------- |
| `mode`   | `report`                      | `report` warns and never fails; `require` fails the step; `off` reads nothing |
| `labels` | `bug,type:bug`                | the bug labels, comma-separated, case ignored; replaces the default list      |
| `title`  | `\bflak(?:y\|e\|es\|iness)\b` | a linked issue whose title matches (case ignored) is a flaky-test issue       |
| `pr`     | the event's pull request      | the pull request number                                                       |
| `issue`  | the `issues` event's issue    | re-run the checks of the open pull requests that link it (no `pr` then)       |
| `repo`   | `github.repository`           | only this repository's issues count as linked                                 |
| `token`  | `github.token`                | reads the pull request, issues and contents; re-runs runs for `issue`         |

| Output    | Value                                                                                        |
| --------- | -------------------------------------------------------------------------------------------- |
| `status`  | `not-a-fix`, `ok`, `lacking` or `could-not-read` (with `issue`: `rerun` or `could-not-read`) |
| `missing` | the parts the body lacks, a JSON array (names below)                                         |
| `issues`  | the numbers that made it a bug fix (the pull request's own for its own label), a JSON array  |
| `rerun`   | with `issue`: the pull requests whose run was re-run, a JSON array                           |
| `failed`  | with `issue`: the pull requests whose re-run failed, a JSON array                            |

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

Only fixed part names, issue numbers and label names reach the log, the job summary and the outputs; no body text does.

## Not checked yet

Whether the named test really fails on the base commit, and whether the fix reaches the cause rather than one case of
it, are later parts of the root-cause work (the second is a review lens question).

## Test

`python3 fork-ci/actions/root-cause/root_cause.test.py` (needs PyYAML).
