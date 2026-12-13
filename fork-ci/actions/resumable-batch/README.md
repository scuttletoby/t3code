# resumable-batch

A composite action for a long list of checks (a mutation run, a review of many sentences): it **runs them part by part,
keeps every finished part, and after a stop runs only what is missing**. A cancelled job or a full time limit costs the
part that was running, not the hours before it. A runner that dies also costs what was finished since the state folder
was last saved off it.

- **A result counts only for what it was made from.** A part's key is the hash of six versions (source, tests, inputs,
  runtime, tool, rubric) and of the command. When one changes, the old result is **stale**: reported by the name of the
  version that changed, never counted, and run again.
- **Four groups, never mixed.** A case is settled, surviving, stale or unknown, each with its own number and list.
  `complete` is `true` only when nothing is stale or unknown.
- **An interrupted batch ends with the same report.** The report holds no times and nothing about which run did what.
  Resumed after any stop, it has the same bytes as a run that never stopped, as long as the checks give the same
  outcomes and the checkout is as it was. An edit that a stopped command left is refused, not checked
  ([The command](#the-command)).
- **Bounded scratch.** Each part gets an empty folder with a size limit, removed when the part ends, also on a
  cancel. What a killed run left is removed by the next run on that machine.

It needs Linux and Python 3.11 or newer (standard library only).

## Usage

Pin a release commit by its full SHA, never a commit of main ([why](../../README.md#pinning)). The action reads and
writes a folder; the workflow brings it back and keeps it:

```yaml
permissions:
  contents: read
  actions: read # to read the last run's artifact
concurrency: # one batch at a time: two at once would each keep only their own parts
  group: my-batch
  cancel-in-progress: false
steps:
  - uses: actions/checkout@<sha>
  - name: Bring back the finished parts
    env:
      GH_TOKEN: ${{ github.token }}
    run: |
      id=$(gh api "repos/$GITHUB_REPOSITORY/actions/artifacts?name=my-batch&per_page=100" --jq '
        [.artifacts[] | select(.expired | not) | select(.workflow_run.head_branch == "main"
          and .workflow_run.head_repository_id == .workflow_run.repository_id)][0].workflow_run.id // empty')
      if [ -n "$id" ]; then gh run download "$id" --name my-batch --dir "$RUNNER_TEMP/batch"; fi
  - id: batch
    uses: scuttletoby/t3code/fork-ci/actions/resumable-batch@<release sha> # ci/vN
    with:
      config: .github/my-batch.json
      state: ${{ runner.temp }}/batch
      stop-after: 300 # under the job's own limit, so the step below still runs
  - if: always()
    uses: actions/upload-artifact@<sha>
    with:
      name: my-batch
      path: ${{ runner.temp }}/batch
      overwrite: true
```

This saves the state once, at the end of the job. A runner that dies before that step loses every part this job
finished; the next job starts from the last upload. `stop-after` with a shorter time bounds that loss.

**Bring back only a state your own trusted runs wrote.** A stored result is believed: whoever can write the state can
write a pass. The filter above takes runs of this repository's `main` only. On a self-hosted runner the state can be a
folder that stays on the machine instead, if no untrusted job runs there.

The action needs the checkout at the workspace root (`actions/checkout` without `path`): its first step is the
[git-clean](../git-clean/README.md) check, which refuses a missing `.git` and a git config `actions/checkout` does not
write, before the tool runs git there.

| Input        | Default    | Meaning                                                                          |
| ------------ | ---------- | -------------------------------------------------------------------------------- |
| `config`     | (required) | the config, a path in the checkout                                               |
| `state`      | (required) | the folder of finished parts; made when missing                                  |
| `mode`       | `run`      | `status` runs no case and reports what the state holds for the checkout of now   |
| `scratch`    | (empty)    | where scratch folders are made; empty: `$RUNNER_TEMP`, else the temporary folder |
| `stop-after` | (empty)    | start no new part after this many minutes (the running one goes on)              |
| `report`     | (empty)    | write the report here as JSON                                                    |

| Output                                     | Meaning                                                                      |
| ------------------------------------------ | ---------------------------------------------------------------------------- |
| `complete`                                 | `true` only when every case has a current result; compare with `== 'true'`   |
| `settled`, `surviving`, `stale`, `unknown` | the number of cases in each group; together they are all cases of the config |

The step exits 0 when the batch is complete (a surviving case is a number to read, not a failure), 1 when cases are
stale or unknown, 2 for a bad config, a state that cannot be written or a checkout that a stopped command left changed,
75 when another run holds the state folder or the checkout, and 128+N when signal N stopped it. After a 2 or 75 the
outputs are empty and there is no report: a run removes the report of an earlier one when it starts.

## The config

```json
{
  "version": 1,
  "run": ["python3", "tools/mutate.py"],
  "key": {
    "source": { "files": ["src/**/*.py", "!**/__pycache__/**"] },
    "tests": { "files": ["tests/**/*.py"] },
    "inputs": { "files": ["mutants.json"] },
    "runtime": { "command": ["python3", "--version"] },
    "tool": { "files": ["tools/mutate.py"] },
    "rubric": { "value": "none" }
  },
  "outcomes": { "killed": "settled", "timeout": "settled", "survived": "surviving" },
  "scratch_mb": 2048,
  "part_minutes": 60,
  "parts": [{ "id": "parser", "cases": ["line 12: < to <=", "line 40: + to -"] }]
}
```

- **`key`** names all six versions, each as one of: `files` (patterns from the working directory, read in order; one
  that starts with `!` takes files out; a pattern that matches nothing is an error, so a renamed folder is noticed),
  `command` (its output; run again before and after each part, so keep it quick) or `value` (text; write `"none"` for a
  version the batch does not have). A part may have its own `key` with some of them, so a change to one file makes one
  part stale.
- **`outcomes`** says what each word of the command means, `settled` or `surviving`. A word it does not name is
  unknown. It is not in the key: naming a word later needs no new run.
- **`parts`**: the unit that is kept or lost. Make one a few minutes long. A case's id must mean the same check for as
  long as the key is the same; put what defines it (a list of planted bugs, the sentences) in `inputs`. New cases of a
  finished part run alone; cases that were taken out are no longer counted.
- **`scratch_mb`** (default 2048) bounds a part's scratch, looked at about once a second and at its end.
  **`part_minutes`** (default none) ends a part that hangs. A part over either limit is unknown.

A project with many parts generates this file in a step before.

## The command

It runs once per part, in the working directory, with these variables:

| Variable       | Meaning                                                                                  |
| -------------- | ---------------------------------------------------------------------------------------- |
| `BATCH_PART`   | the part's id                                                                            |
| `BATCH_CASES`  | a JSON file: the list of case ids to check now (only the missing ones)                   |
| `BATCH_RESULT` | where to write `{"cases": {"<id>": {"outcome": "<word>", "what": "any other details"}}}` |
| `TMPDIR`       | its scratch folder                                                                       |

The result is taken only when the command exits 0, names no case it was not asked for, and none of the six versions
changed while it ran. A command that edits the checkout must put it back, or its part is refused and no later part
starts.

**A command that edits the checkout must also put it back on SIGTERM.** A stop, a limit, or the next run after a SIGKILL
ends it with SIGTERM and, 2 seconds later, SIGKILL. SIGTERM skips a Python `finally`, so handle the signal. When an edit
is left all the same, every later run and `status` in that checkout exits 2 and names the files, until they are as in
the commit that is checked out (`actions/checkout` does that by default), or as they were when that commit is still the
one checked out. A file git does not track must be as it was. The tool restores nothing itself. It knows from
`.git/.resumable-batch-running.json` (at the root of the checkout when `.git` is not a folder), there from a run's
first command to its end, with the files' hashes and the commit; the clean and reset of `actions/checkout` leave it, so
an edit that the killed run's command makes after the next checkout is still refused. If the files are right as they
are, delete it. A checkout that is deleted and cloned again loses it.

A case the command leaves out, or gives a word `outcomes` does not name, is asked again by the next run; its other cases
are kept. Details of a surviving case are in the report.

Processes the command leaves in its process group are ended with it. One that starts a session of its own is not found.
After a SIGKILL of the tool its command goes on alone, and the state, the checkout and the scratch stay held until the
next run ends it. A process the command started without handing on its open files (Python's `subprocess` does not) holds
none of them. Only scratch under `TMPDIR` is bounded and removed.

## When it runs again, stops half-way, or meets old state

- **Runs again:** a complete batch starts no command and writes the same report.
- **Stops half-way:** SIGTERM and SIGINT end the running part, remove its scratch and still write the report (the rest
  is unknown). After a SIGKILL the killed run's command may still be at work, or hang, in the checkout. The next run
  finds it through `/proc`, sees that its run is dead, ends it, and goes on from the finished parts. It is never ended
  while its run is alive: then the new run exits 75. It also exits 75 when it cannot see or end who holds the lock
  (another user, another container). A finished part is written under a temporary name and renamed, so it is whole or
  not there.
- **Copied state:** a run holds the checkout too (the git checkout around the working directory, else that directory), so
  state in another folder does not let two runs work in one checkout, and neither can two batches.
- **Old or empty state:** no folder means every case is unknown. A stored file that is cut, empty or of another format
  costs only its own part. Results of parts the config no longer has are kept and not counted; delete the state folder
  to drop them, but not while a run or a killed run's command is at work. A `.lock` file that was left behind, also by
  another machine, holds nothing: the lock ends with the processes that hold it.

## Examples

Both are synthetic, and the tests run them through the action's own step:

- [`examples/mutation`](examples/mutation/batch.json): planted bugs in a small module; one survives.
- [`examples/review`](examples/review/batch.json): sentences held to a rubric, one input file per part.

```sh
cd fork-ci/actions/resumable-batch/examples/mutation
python3 -I ../../resumable_batch.py run --config batch.json --state /tmp/batch --report /tmp/report.json
```

[mutation-report](../mutation-report/README.md) reads its own result format: turn the report into it in the project,
and only when `complete` is `true`, so a half-done module never gets a score.

## Tests

```sh
python3 fork-ci/actions/resumable-batch/resumable_batch.test.py
```
