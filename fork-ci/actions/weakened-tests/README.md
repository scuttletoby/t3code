# weakened-tests

Which **existing** tests does this pull request delete, skip or weaken? The action lists them in the job summary,
checks the pull request body for a "why" line for each one and comments if any are missing. It only reports: the
step never fails, whatever it finds or whatever goes wrong. Making it a gate later is the owner's decision.

Agents write most of the code here, and they can change existing tests in the same pull request as the code, so a
green run proves less than it seems. This action makes those changes visible to the review (the tests lens) without a
person having to spot them.

## Use

Run it on `pull_request`, after a checkout with `fetch-depth: 0` (it needs the base, the head and their merge base).
[`weakened-tests-caller.example.yml`](weakened-tests-caller.example.yml) is a whole caller workflow:

```yaml
permissions:
  contents: read
  pull-requests: write # read the body, post and edit the comment
steps:
  - uses: actions/checkout@<sha>
    with: { fetch-depth: 0, persist-credentials: false }
  - uses: scuttletoby/t3code/fork-ci/actions/weakened-tests@<release sha> # ci/vN
```

Listen to `edited` too (the example does), so a body edit that adds a "why" updates the comment. Give the workflow a
`concurrency` group per pull request without `cancel-in-progress`, so two runs never both post a first comment.

| Input            | Default                                       | What it is                                                         |
| ---------------- | --------------------------------------------- | ------------------------------------------------------------------ |
| `config`         | `.github/weakened-tests.json`                 | the project's config, read at the base commit; optional file       |
| `base`, `head`   | the event's `pull_request.base/head.sha`      | the change is `merge-base(base, head)..head`                       |
| `path`           | `.`                                           | where the repository is checked out, relative to the workspace     |
| `pr`, `repo`     | the event's pull request, `github.repository` | where the comment goes                                             |
| `token`          | `github.token`                                | reads the pull request, posts and edits its comments               |
| `comment`        | `true`                                        | `false`: only the job summary and the outputs                      |
| `comment-author` | `github-actions[bot]`                         | the login the token comments as; only its marked comment is edited |

| Output        | Value                                                                                       |
| ------------- | ------------------------------------------------------------------------------------------- |
| `status`      | `ok`, `could-not-read`, or `refused` (git-clean refused the checkout: nothing was checked)  |
| `count`       | items listed; empty when the change could not be read                                       |
| `missing_why` | listed items the body gives no why for; empty when the change or the body could not be read |

A pull request from a fork gets a read-only `github.token`: the comment then fails with a warning and the job summary
still has the report.

## What it lists

Files with zero deleted lines get no rows, even if an insertion adds a skip decorator. The action checks whether
every original line still occurs in order, including duplicates. New tests can still be destinations for moves.
If a test moves to a file with only additions and loses an assertion, the row names the source file.

For each test that exists on the base side of a test file the pull request changes (a new test is never listed):

- **deleted**: gone from its file, and no test of the same name was added in another file the change touches (a
  moved test is compared where it went);
- **skipped or disabled**: a `skip` pattern matches more often in the test than before (`@Disabled`, `assumeTrue(`,
  `@pytest.mark.skip`, `xfail`, `it.skip`, `xit(`);
- **focused**: a `focus` pattern matches more often (`it.only`): the other tests in the file stop running;
- **assertion removed or changed**: a line that matches an `assert` pattern is gone or different (whitespace aside;
  the old line is shown);
- for the file itself (test name `(file)`), a skip or focus added outside any test (`pytestmark`, a class-level
  `@Disabled`, `describe.skip`), an assertion lost from a helper or module code, or a side that is not UTF-8
  (**could not read this file**).

A test includes the decorators or annotations immediately above it. All lines outside tests are compared together
as the file's own lines, including helpers before, between and after tests. Git pairs renamed files for comparison.

- Python stops at the next statement at the same or a smaller indentation. Python's tokenizer keeps multiline
  strings and continued lines together, including multiline decorators.
- Java stops at the matching method brace. Node stops at the matching parenthesis of the test call, including
  callbacks with expression bodies. Both ignore delimiters in quoted strings and comments.
- Other configured languages use matching braces. If no pair is found or Python cannot tokenize the file, the
  fallback uses physical indentation. A test never extends into the next recognized test.

A body line that names a listed test as a whole word counts as its "why". Write quotes as they appear in the
test name, for example `reads "x"` for `it("reads \"x\"", ...)`. For `(file)`, use the file's path or name.

## Config

Optional, read from the base commit. Each language has `files` (globs from the repository root, as in docs-scope:
`**/` any folders, `*` within a name) and regular expressions (Python syntax, multi-line mode): `test` (each needs a
`(?P<name>...)` group naming the test), `before` (lines above a test that belong to it), `skip`, `focus` and `assert`.
A file belongs to the first language whose `files` match, the defaults first.

```json
{
  "languages": {
    "java": { "skip": ["@Flaky\\b"] },
    "kotlin": {
      "files": ["**/src/test/**/*.kt"],
      "test": ["@Test\\s+fun\\s+`?(?P<name>[^`(]+)`?\\s*\\("],
      "before": ["^\\s*@"],
      "skip": ["@Disabled\\b"],
      "assert": ["\\bassert\\w*\\s*\\("]
    }
  },
  "max_bytes": 10000000
}
```

- An entry for a default language (`java`, `python`, `node`) **adds** its patterns to the defaults; a new name is a
  new language and needs `files` and `test`.
- `max_bytes` (default 10 000 000): the most bytes of test files (both sides) the action reads; more is "could not
  read".
- Unknown keys, wrong types, a pattern that does not compile and a `test` pattern without `name` make the report
  "could not read" (a typo must not drop a rule quietly).

The defaults are in `DEFAULT_LANGUAGES` in [`weakened_tests.py`](weakened_tests.py): Java (`**/src/test/**/*.java`,
`*Test.java`, `*Tests.java`, `*IT.java`; `@Test`, `@ParameterizedTest`, `@RepeatedTest`), Python (`test_*.py`,
`*_test.py`, `*.test.py`, files under `tests/` and `test/`; `def test*`), Node (`*.test.*`, `*.spec.*`, `__tests__/`
for js, jsx, ts, tsx, mjs, cjs, mts, cts; `it(` and `test(` with a string name).

## Runs again, stops half-way, old state

- The comment starts with `<!-- fork-ci weakened-tests -->`; the action edits the oldest such comment by
  `comment-author` and never another login's. A re-run with the same result edits nothing; a new push or a body edit
  that changes the result edits the same comment.
- Only a run whose `head` is the pull request's current head writes the comment. A run for an older head (a manual
  re-run of an old run, a run whose head a push replaced while it ran) writes only its job summary and warns "comment
  left alone"; the newer head's run, which the concurrency group starts after it, writes the comment. A pull request
  that cannot be read, or an empty head on either side, leaves the comment alone too, with a warning. A `head` input
  that is not the head's full SHA (a short SHA, or `github.sha`, the merge commit, on `pull_request`) never gets a
  comment; its warning names why.
- The change is computed afresh on every run from the base and the head, so a force push is compared with the base
  again; a test that a later push restores drops off the list and the comment says none are left.
- If all rows have reasons or there are no rows, the action writes the summary and outputs without creating a
  comment. It still updates an existing report, including one from an older version whose rows have all gone.
  Stopping before the write leaves the previous comment intact. The next run reads what was actually posted.
- **Could not read** (a commit missing from the checkout, no merge base, a git error, a bad config, test files over
  `max_bytes`, an unexpected error) is said in the comment and the summary, never shown as an empty list. A failure to
  read the body, list the comments or post is a warning; the step still passes.
- **Refused:** the first thing the step runs is fork-ci git-clean's check of the checkout (`../git-clean/README.md`).
  When it refuses (a `.git` an earlier job left, an absolute `path`), no git runs, `status` is `refused`, and an
  existing report comment is replaced by a note that this head was not checked (no comment is posted when there is
  none). The step still passes.

## Why a pull request cannot loosen it

The script runs from the action's own folder at the SHA the caller pins, and the config is read from the base commit,
never the checkout: a pull request that edits the config is judged by the base's patterns. As with every fork-ci
action, a `pull_request` run uses the workflow file from the pull request, so pin only release commits
([`fork-ci/README.md`](../../README.md#pinning)).

## Limits

Detection is line-based. A change only on a continuation line of an assertion can be missed. Tests sharing a
line cannot be separated, and language-specific syntax such as JavaScript regular expression literals can confuse
delimiter matching. Add patterns in the config for test names the defaults miss.

A Java test is found through at most 20 annotations between `@Test` and the method, with string arguments on one line
and one level of nested parentheses, so a PR's own file cannot make the patterns backtrack for minutes.

## Tests

`weakened_tests.test.py` builds real git repositories and runs against a fake `gh`. It runs in the fork's CI
(listed in `docs/fork/ci-tests/`): `python3 fork-ci/actions/weakened-tests/weakened_tests.test.py`.
