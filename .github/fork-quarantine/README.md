# Quarantine (log only)

A known-flaky fork script test can be quarantined here for a short time, so that its failure would
stop blocking pull requests while its fix is on the way (#1390 tier 3). **Today this is log only:**
`.github/scripts/fork-ci-tests.cjs` reports and records what quarantine would excuse, and the run
still fails. Making it block less needs the record check in `fork-tests.yml` to read the verdict
(a later part).

## An entry

One file per quarantined test, named `<issue>-<a-few-words>.json`, holding exactly:

```json
{
  "test": ".github/scripts/fork-x.test.py",
  "name": "SomeTests.test_something",
  "issue": 1234,
  "since": "2026-11-30T12:00:00Z",
  "until": "2026-12-02T12:00:00Z"
}
```

- `test`: a Python test listed in `docs/fork/ci-tests/` (or `.github/fork-ci-tests.txt`) as `unittest` (only those name each
  failed test).
- `name`: the failed test as the run names it (`Class.test_name`; a subtest counts as its test).
- `issue`: the issue that tracks the fix.
- `since` / `until`: UTC times; `until` at most 48 h after `since`, and `since` not in the future.

An entry that cannot be read fails every part of the runner. An ended entry only warns: remove it.

## When a failure would be excused

Only when all of these hold:

- every failed test of the file has a live entry, and the file failed through its tests alone (no
  time-out, no class or module fixture failure, no failure outside a test);
- the pull request changes neither the test file nor any of those entries (an entry counts once it
  is on the base, so no pull request can excuse its own failure);
- each of those tests was already in the file 7 days ago on the base (first-parent history), so a
  new test, or a new test in an old file, is never quarantined.

Anything the runner cannot tell (no history, a git error, a run that is not a pull request or whose
merge commit cannot be read, so the change it makes is unknown) counts as "still blocks".

Only the test file and the entries count as "changed by the pull request". A pull request that breaks
the script a quarantined test checks (for example `fork-x.py` for `fork-x.test.py`) would get that
real failure excused while the entry is live, up to 48 h. That is how quarantine works; the part that
makes the verdict count should decide on purpose whether to keep it.
