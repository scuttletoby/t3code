# Tooling tests

Fork only. The one place for the rules of the fork's tooling tests (`.github/scripts/`, `fork-ci/`, `fork-kit/`)
and of any project that uses its tooling. Other files point here; they do not repeat these rules.

**Baseline: upstream's [15_testing.md](../internals/15_testing.md).** Its rules hold as written: test behaviour
that can break, extend before you add, one layer (the lowest that fails on `main`), failing-first for a bug fix,
and in review name the fix for a bloated test. This page adds only what tooling needs.

## Is this test worth keeping?

Ask before writing a test, and in review: **would its failure mean a real break?** A real break loses or corrupts
data, opens a security hole, breaks the merge or deploy path, or changes what a person sees or can do. Anything
else is a small detail: a message's wording, one more spelling of an input the table already covers, a case a
review round found that the general case already catches.

- A real break gets a test.
- A small detail gets no test of its own. At most it becomes a row in the general case.
- A slow or flaky test that guards a small detail is deleted, or folded into a general case.

## A few core tests per tool

- Each tool has a few reliable core tests: tables of inputs and outcomes, and contract tests of what it promises
  its callers. A new case is a row, not a new test.
- One test per behaviour, not one per review finding, repro or fix round.
- Name a test after its behaviour, never after a pull request, issue or round (`Pr1234Round2Test`,
  `repro_1234_r2.py`). [`fork-test-names-check.cjs`](../../.github/scripts/fork-test-names-check.cjs), run by Fork
  checks, refuses new ones. On a light-lane pull request, which Fork checks skips, the checker's own test
  refuses them: every tooling change selects it. Today's are in `.github/fork-test-names.json`, whose allow list may only shrink.
  An entry is removed in the branch that renames or deletes its name in that file (the check refuses a removal for a
  file the branch leaves alone), and its roots may not shrink. Moving a file means renaming its flagged tests in the
  same branch: the new path's names count as new.
- No hand-written mutants in test files (a copy of the code with a planted bug, as `RedCheck` classes do): that is
  a mutation job's work ([mutation-report](../../fork-ci/actions/mutation-report/README.md)). Show failing-first in
  the pull request instead. A table of bad inputs a checker must refuse is an ordinary case, not a mutant. Today's
  `RedCheck` classes stay until a mutation job covers their module.
- A test that repeats another (another entry point, a repro script beside the case) is folded in or deleted.

## Where a test lives

General tools and their tests live in the fork; a project's own tests live in that project. A project points its
test doc here and keeps only its facts: its own roots and allow list for the check
(`node fork-test-names-check.cjs --config <its config> <base> <head>`; `--list` prints a first allow list).

## Cleanup of today's tests

[#1493](https://github.com/scuttletoby/t3code/issues/1493): one test file per pull request, after checking that no
open pull request touches it, keeping every important behaviour covered (a planted bug fails before and after),
through the normal merge queue.
