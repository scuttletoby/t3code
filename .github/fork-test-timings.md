# Split release runs and their timing tables

Fork only. A release run (`fork-release.yml`) passes `split_tests` to `fork-tests.yml`: its `Test`,
`Test Web` and `Test Server` jobs then run several shards each, cut by measured seconds, so the
release waits for the longest shard instead of the whole suite on one runner (owner 12-18). Every
other run (pull requests, Fork tests daily, a head run) keeps one shard each, so fleet routing
(`.github/fork-fleet.json`, one shard per job) is unchanged; a release run is always GitHub-hosted.

## The counts

Measured on release runs 49112798067 and 50388319906, which had no cache hits (one shard each):

| Job         | One shard | Split | Per shard | Cut by                                                            |
| ----------- | --------- | ----- | --------- | ----------------------------------------------------------------- |
| Test Server | 25-33 min | 6     | ~6 min    | `fork-server-shards.cjs`, `.github/fork-server-test-seconds.json` |
| Test        | 8-11 min  | 2     | ~5 min    | `fork-test-shards.cjs`, `.github/fork-test-seconds.json`          |
| Test Web    | 8-10 min  | 2     | ~5 min    | `fork-web-shards.cjs`, `.github/fork-web-test-seconds.json`       |

Each shard pays about 1.5-2 minutes of setup (checkout, dependencies, Chromium for Test Web). The
longest server files (about 200 s each, four at once) put a floor of a few minutes on any server
shard: 6 shards come to about 4.3 minutes of tests, 8 to about 3.2. The desktop builds take 12-20
minutes, so past these counts the release gets no faster, and every extra shard is one more job of
the 40 that run at once across all repositories. A split release run adds 8 hosted jobs (5 + 1 + 1
shards and the Timings job). To change a count: the `changes` job's `shards` step.

## Each shard gets each file exactly once

Each shard lists every test file itself (vitest's own discovery, the same commit, so the same list),
weighs it from the table, and cuts the list the same way: longest first onto the lightest shard,
ties by name. A file the table lacks (a test added since the last timings) counts as the table's
median, so it lands in some shard. Test Web passes its files to vitest by path; files whose paths
hold one another (`a.test.ts`, `a.test.tsx`) go to the same shard, since vitest's filter would run
both.

## How the tables stay current

- The `changes` job restores the newest `fork-test-timings-v1-` cache entry (a table that is
  missing or not JSON: the commit's own) and uploads the three tables as the artifact
  `fork-test-timings`. Every shard of the run downloads it over the commit's tables, so all cut by
  the same numbers.
- The `Test timings` job, after every shard passed, reads this run's shard logs, takes each table's
  times with its own `--refresh`, and merges them into the tables the shards used
  (`fork-test-timings.cjs`): a measured file moves half way to its new time, an unmeasured file (a
  cache hit) keeps its time, a file git no longer has is dropped, `runs` keeps the newest five, and
  Test's fitted `model` stays. It saves them under `fork-test-timings-v1-<run>-<attempt>`. It never
  fails the release: without it the next run cuts by the tables this one used.
- The committed tables are only the starting point (and the fallback). Refresh them by hand as
  their own docs say when the cache has been empty for long.
