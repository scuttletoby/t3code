# root-cause

Does a bug-fix pull request say what really went wrong, and name the test that proves it? Briefs and the review skill
ask agents to fix the real cause, not one case of it; this action checks that the pull request body at least says
which cause it fixed and where, so a reviewer can judge it. In `report` mode (the default) it only warns; in `require`
mode it fails the step, so a project can make it a required check.

## Use

Run it on `pull_request`, with `edited`, `labeled` and `unlabeled` among the types so an edited body or a changed
label is judged again. It needs no checkout: it reads the pull request, its linked issues and its changed files
through the API. [`root-cause-caller.example.yml`](root-cause-caller.example.yml) is a whole caller workflow:

```yaml
permissions:
  pull-requests: read # the body, labels and changed files
  issues: read # the linked issues
steps:
  - uses: scuttletoby/t3code/fork-ci/actions/root-cause@<release sha> # ci/vN
    with:
      mode: report # or require
```

| Input    | Default                       | What it is                                                                    |
| -------- | ----------------------------- | ----------------------------------------------------------------------------- |
| `mode`   | `report`                      | `report` warns and never fails; `require` fails the step; `off` reads nothing |
| `labels` | `bug,type:bug`                | the bug labels, comma-separated, case ignored; replaces the default list      |
| `title`  | `\bflak(?:y\|e\|es\|iness)\b` | a linked issue whose title matches (case ignored) is a flaky-test issue       |
| `pr`     | the event's pull request      | the pull request number                                                       |
| `repo`   | `github.repository`           | only this repository's issues count as linked                                 |
| `token`  | `github.token`                | reads the pull request and the issues                                         |

| Output    | Value                                                                                       |
| --------- | ------------------------------------------------------------------------------------------- |
| `status`  | `not-a-fix`, `ok`, `lacking` or `could-not-read`                                            |
| `missing` | the parts the body lacks, a JSON array (names below)                                        |
| `issues`  | the numbers that made it a bug fix (the pull request's own for its own label), a JSON array |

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
- `cause location`: the Cause names no place in the code, as `path/file.ext:line` or a GitHub link ending in `#L42`;
- `regression test`: no Regression test part, or an empty one;
- `test file`: the part names no test file (a path with a `test`, `tests`, `__tests__` or `spec` folder, a name such as
  `x.test.ts`, `test_x.py`, `x_test.go`, or `FooTest.java`);
- `test not changed`: none of the test files it names is among the pull request's changed files (a shorter path that
  ends one of them counts).

## State

Nothing is stored. Every run reads the pull request, its linked issues and its changed files as they are now, so a
fixed body or a removed label clears the report on the next run, and the example's concurrency group cancels an older
run. A read that fails (other than a linked number with no issue) is `could-not-read`, never a pass: `require` fails
it. Bad arguments and an unforeseen error fail in `require` mode and warn in `report` mode.

Only fixed part names, issue numbers and label names reach the log, the job summary and the outputs; no body text does.

## Not checked yet

Whether the named test really fails on the base commit, and whether the fix reaches the cause rather than one case of
it, are later parts of the root-cause work (the second is a review lens question).

## Test

`python3 fork-ci/actions/root-cause/root_cause.test.py` (needs PyYAML).
