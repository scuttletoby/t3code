# Tooling tests

Fork only. Tests of the fork's tooling (`.github/scripts/`, `fork-ci/`, `fork-kit/`) follow the app's rules in
[15_testing.md](../internals/15_testing.md). They add these, which hold for any project's tooling tests:

- **Extend before you add.** A new input is a row in the existing table, a new outcome an assertion in the existing
  case. Write a new case only when none covers the behaviour.
- **One test per behaviour**, at the lowest layer that fails on `main`: not one per review finding, repro or fix
  round. A review finding becomes a row in the case that covers that behaviour.
- **Name a test after its behaviour**, never after a pull request, issue or round (`Pr1234Round2Test`,
  `repro_1234_r2.py`, `Issue99Test`). [`fork-test-names-check.cjs`](../../.github/scripts/fork-test-names-check.cjs),
  run by Fork checks, refuses new ones; today's are listed in `.github/fork-test-names.json`, whose allow list may
  only shrink.
- **No hand-written mutants in test files** (a copy of the code under test with a planted bug, as `RedCheck` classes
  do): planting bugs is a mutation job's work ([mutation-report](../../fork-ci/actions/mutation-report/README.md)
  reports its kill rates). Show failing-first in the pull request instead: plant the bug in the code, run the test,
  say what failed. A table of bad inputs a checker must refuse (a broken workflow, a bad config) is an ordinary case,
  not a mutant. Today's `RedCheck` classes stay until a mutation job covers their module.
- **A test that duplicates another** (the same behaviour through another entry point, or a repro script beside the
  case that asserts the same lines) is folded into it or deleted.
- **In review**, flag new test bloat and name the fix: fold it into the existing case or table, delete it, or keep
  one layer.

Today's tests are cleaned up one file per pull request ([#1493](https://github.com/scuttletoby/t3code/issues/1493)).
Each keeps every behaviour covered: it shows the file's kill rate, or a planted bug that fails, before and after.

A project that uses this kit points its own test doc here, and runs the check on its own tooling with its own
config: `node fork-test-names-check.cjs --config <its config> <base> <head>`, where the config names its `roots` and
its `allow` list (`--list` prints a first one).
