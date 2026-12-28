# Test Server shard seconds

Fork tests' `Test Server` jobs (one shard; six in a split release run, `.github/fork-test-timings.md`) run the server's test files with upstream's
`vp run test:cached`, one vitest process per file. Upstream cuts the shards with
`apps/server/src/testUtils/weightedShardSequencer.ts` and its table `shardWeights.json`. That table
lacks most fork files (about 480 of 690), and each missing file counts 0.6 s while the real median
is about 2.9 s. So one shard ran about 290 s while the others ran about 180 s.

`.github/scripts/fork-server-shards.cjs` cuts the same file list (upstream's own vitest discovery)
the same way, longest first onto the lightest shard, ties by name. It uses
`.github/fork-server-test-seconds.json` for the weights and prints one shard's files, and the Test
step passes exactly those files to `test:cached`. Upstream's files are not changed.

## Pull requests: `--changed=<commit>`

On a pull request the step passes `--changed=<base>` and the script prints only the shard's files the change
reaches: those vitest's own `--changed` picks (by imports), plus every test that imports a file counted as changed
because it opens a changed file by path. The script finds those reads in every code file under `apps/server` and
`packages` (oxc's parser), from `import.meta.url`/`dirname`/`filename` and `__dirname`/`__filename`:

- a fixture, a recorded transcript or a source read as text: the reader counts when that file changes;
- a script it starts (`bin.ts`, `acp-mock-agent.ts`): also when what the script imports changes. For production
  code that starts a script (`DocumentText.ts` starts `bin.ts`, the whole server), that case runs only the tests
  that import it themselves;
- a folder (a path with a part worked out at run time): when anything under it changes;
- a path the scan cannot tell: the reader counts on every change, unless the script's `DECLARED_READS` names the
  folders it reads.

The Test and Test Web jobs use the same scan. They run `vitest --changed`, then on shard 1 the files
`--readers <package folder> --changed=<base>` prints: that package's tests that open a changed file by path, so a test
that reads a whole `src` folder runs for every change in it. There a script a test starts counts only when that script
itself changes.

`apps/server/src/fork/serverTestReads.test.ts` pins the scan. A read the scan cannot see (a path made from
`process.cwd()`, or from a value another module hands in) is not followed; Fork tests full runs every file.

## What the table holds

- `files`: each file's cost in seconds, keyed relative to `apps/server` as upstream's table is. A
  file's cost is vitest's `Duration` for its process: start, import and tests. It is the median over
  the Test Server jobs of the green pushes to main listed in `runs`.
- A test file the table doesn't have yet (a new test) counts as the table's median.
- An entry for a file that is gone is ignored.
- If the table is missing, not JSON, empty, not in seconds, or has a negative or non-number time,
  the split is exactly upstream's: its table, with 0.6 s for a missing file. The job log warns why.

To see the split without running anything:

    node .github/scripts/fork-server-shards.cjs --plan 6

## Refresh

A split release run keeps its own copy of this table current (`.github/fork-test-timings.md`); this is
the committed starting point.

When the shards' Test step times drift apart, refresh the table from the Test Server logs of the
last green pushes to main. Save them first (`gh` with read access to the Actions logs):

    dir=$(mktemp -d)
    for run in $(gh run list -w fork-tests.yml -b main -e push -s success -L 5 --json databaseId -q '.[].databaseId'); do
      for job in $(gh api "repos/{owner}/{repo}/actions/runs/$run/jobs?per_page=100" \
          -q '.jobs[] | select(.name | startswith("Test Server")) | .id'); do
        gh api "repos/{owner}/{repo}/actions/jobs/$job/logs" --allow-escape-sequences > "$dir/$run-$job.log"
      done
    done
    node .github/scripts/fork-server-shards.cjs --refresh --logs "$dir"

The script itself never calls `gh`: fork scripts reach it only through `fork-gh-guard.sh`.
The same logs always give the same file. Commit it in a PR of its own. The table and the script are
never fork-owned (`!` in `.github/fork-owned-paths.txt`), so that PR runs Test Server with the new
split.
