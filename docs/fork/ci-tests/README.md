# Fork script tests: where each one runs

Fork only. Every test file under `.github/scripts`, `fork-ci` and `fork-kit` (`*.test.*`, subfolders
included) is listed once, and [`.github/scripts/fork-ci-tests.cjs`](../../../.github/scripts/fork-ci-tests.cjs)
checks the list:

- A test some file runs by name has its line in
  [`.github/fork-ci-tests.txt`](../../../.github/fork-ci-tests.txt): `<test> run by <file>`, then a
  Python test's format. That file must name the test's path (not one of upstream's workflows: they are
  disabled in the fork). A fork test is run by `fork-tests.yml` (`run by .github/workflows/fork-tests.yml`:
  its own runs); any other `run by` only where `RUN_ELSEWHERE` in `fork-ci-tests.cjs` names it. Such a test
  is added together with the workflow step that runs it.
- Every other test, which Fork tests runs in a part by extension, has its own entry file here, named by
  the test's path plus `.txt`: `fork-kit/heavy/tests/facts.test.py` is
  `docs/fork/ci-tests/fork-kit/heavy/tests/facts.test.py.txt`, and `.github/scripts/fork-x.test.py` is
  `docs/fork/ci-tests/.github/scripts/fork-x.test.py.txt`.

One file per test, so two pull requests that add tests never edit the same lines
([#1390](https://github.com/scuttletoby/t3code/issues/1390)). The folder is here, not under `.github`,
because every Fork tests job that runs a part already checks out `docs/fork/`, and a path under
`.github/<folder>/` is a gate path (`.github/fork-pr-queue.json`): every pull request that adds a test
would need the gate's lenses. `.github/fork-ci-tests.txt` stays where it was because the kit root job's
sparse checkout holds only it and `fork-kit/`, and both of that job's tests are `run by` lines.

## What an entry file holds

One line, the rest of the test's line after its path (`#` comments and blank lines aside). An empty
file says nothing more. It never says `run by`: that test's line is in `.github/fork-ci-tests.txt`.

- Empty: run by Fork tests (`fork-kit/` in the kit job, `fork-ci/` and the fleet walls' in the action
  job, the rest in the workflows job), by extension (sh, py, cjs, mjs, js).
- `~<seconds>s`: the same, with its usual time on CI: the longest start first, and a part split into
  shards (`FORK_CI_TEST_SHARD`) is split by them. Tests without one start first and count as 10 s. A
  test over 30 s without one, or far from its weight (more than 30 s and more than 1.5 times or under
  two thirds, after allowing for the runner's speed), gets a warning with the weight to write. It never
  fails the run: one slow runner can cause it.
- Then, for a Python test only and always, its format: `unittest` (its tests are unittest tests,
  counted through `fork-ci-unittest.py`) or `ok lines` (it prints ok lines, below). The runner judges
  it by this word alone: a unittest test that wrote no plan line, or an ok-lines test without its end
  line, counts nothing. A test the runner does not run (upstream's, run by a plain step) is not judged
  by its word: `fork-ci-tests.test.cjs` checks the word against its source.

For example `~45s unittest`, `ok lines`, or nothing.

A test's own `fork-ci:` comment lines say more (the runner reads them):

- `fork-ci: run [as root] [with <NAME>_TESTS=value ...] [only <TestClass>[.<test_method>]]`: an own run,
  by `fork-ci-tests.cjs --run <test>` in `fork-tests.yml`; it may skip no test.
- `fork-ci: may skip <test>`: its run in a part skips this test (`Class.test_method`,
  `module.Class.test_method` for a test of a module it loads, or an ok-lines test's skip name), one line
  each: it must skip exactly the named ones (`fork-contracts.test.py` pins them all).
  Such a test always runs in the tooling job; every other test of that job may run in the workflows job
  instead (`plannedMoves` in `fork-ci-tests.cjs`), and does in a pull request that adds or changes it.

## Refresh the weights

When a run warns that its tests took more than 1.5 times their weights, or several tests get a weight
note, write all weights anew from the records of the newest 60 green runs (this needs `gh` with read
access to Actions):

    dir=$(mktemp -d)
    for run in $(gh run list -w fork-tests.yml -s success -L 60 --json databaseId -q '.[].databaseId'); do
      gh run download "$run" -D "$dir/$run" \
        -p 'fork-test-records-workflows-*' -p 'fork-test-records-tooling_tests-*'
    done
    node .github/scripts/fork-ci-weights.cjs --records "$dir"

- Never pick a weight by hand from one run: runners differ by half. The command takes each test's
  median over the runs, after dividing every job's times by that job's speed. It works the speed out
  from the records, not from the old weights: measured against those, an error all weights share looks
  like a slow runner and stays.
- The same records give the same weights. One within 3 s or a tenth of the measured time stays.
- A test measured fewer than 3 times keeps what it has, and the command names it. A record it cannot
  read is left out and named. With fewer than 20 jobs it writes nothing.
- It prints the measured seconds of the tests with a step of their own; `SERIAL` in `fork-ci-tests.cjs`
  holds those by hand.

## The rules

- Each run leaves a record that fork-ci-result checks: a listed test with no record, or one that ran no
  test, skipped a test it does not name, or did not skip one it names, fails.
- Every test is counted by its own outcome: Python through `fork-ci-unittest.py` (a class or module skip
  counts each test in it, and a test its source defines that no run loaded is a skip by name; a unittest
  test that never reaches its first run or its end counts nothing), node through
  `fork-ci-node-counts.cjs` (a file that reports no test of its own, or stops half-way, counts nothing);
  an ok-lines test (sh, or Python with "ok lines": `ok <what>`, `FAIL <what>`, `skip <name> [why]` on
  stdout) ends with "all passed: <n> ok, <n> skipped" (its own count), else it counts nothing. Its count
  is trusted: one that prints a matching end line and stops before its other checks passes, so a new
  Python test is best a unittest test.
- A present test that is not listed fails. A listed test that is not present yet is a note; one that was
  present and then deleted fails (remove its entry with the test).
- Any other file here (one not ending in `.txt`, one with more than one line or a `run by`, or a test
  listed both here and in `.github/fork-ci-tests.txt`) fails every part, and so does a line in that file
  without `run by`.

## An open pull request that still adds a line to the old list

Until #1390 every test had its line in `.github/fork-ci-tests.txt`. A pull request from before that which
adds or changes a line there most likely conflicts with `main` in that file (nearly every line moved
here). Merge `main`, keep `main`'s file, and write each line the pull request added or changed as its
test's entry file here: `fork-kit/x/tests/y.test.py ~40s unittest` becomes
`docs/fork/ci-tests/fork-kit/x/tests/y.test.py.txt` holding `~40s unittest`. A `run by` line stays in the
file. If such a line merges without a conflict, every Fork tests part fails on it with a message that
names its entry file.
