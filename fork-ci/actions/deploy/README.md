# deploy

A composite action that runs **the general deploy flow** for one version: build, migrate, install, smoke test, tag.
The project gives only its adapter commands (how to build, migrate, put a version live, smoke-test it, roll it back,
tag it) in a config file. The order, the journal and the rollback rules are the action's.

- **A failed migrate, install or smoke test always rolls back.** The project's `rollback` runs at once, told which
  version to leave (`DEPLOY_VERSION`), which to go back to (`DEPLOY_PREVIOUS`: the last version that passed its smoke
  test, empty before the first) and why (`DEPLOY_REASON`). Result `rolled-back`, exit 1.
- **A failed build changes nothing.** `build` must not touch the live system, so nothing is rolled back
  (`build-failed`).
- **A failed tag keeps the version.** The version passed its smoke test and stays live; `tag-failed` says so.
- **A run stopped half-way is rolled back by the next one.** Before `migrate`, `install` or `smoke` starts, the
  journal marks the version's rollback as pending. A run that is killed, cancelled or loses its machine leaves that
  mark, and the next run (or a `mode: recover` step) runs the rollback before it does anything else.
- **A failed rollback blocks new work.** It stays pending (`rollback-failed`); every later run tries it again first
  and deploys nothing new until it passes. So `rollback` must be safe to run again.
- **One deploy at a time.** A flock in `state-dir` keeps two runs of one live system apart: a second run exits 75
  (`busy`) and runs nothing. A killed holder frees the lock at once.
- **Timeouts.** A step over its `timeouts` entry is stopped and counts as failed. A stopped step, and a cancelled
  run, get SIGTERM on the step's whole process group, then SIGKILL 30 s later.

It needs Linux, bash and Python 3 (standard library only). `state-dir` must outlive the job: a folder on the
self-hosted runner's machine that every deploy of the same live system passes.

## Usage

Pin a release commit by its full SHA, never a commit of main ([why](../../README.md#pinning)):

```yaml
jobs:
  deploy:
    runs-on: [self-hosted, example-deploy]
    concurrency: example-production # queue runs; the action's lock only refuses a second one
    steps:
      - uses: actions/checkout@<sha>
      - id: deploy
        uses: scuttletoby/t3code/fork-ci/actions/deploy@<release sha> # ci/vN
        with:
          config: .github/deploy.json
          state-dir: /srv/example/deploy-state
          version: ${{ github.sha }}
      # A cancelled run left its rollback pending: run it now rather than at the next deploy.
      - if: cancelled()
        uses: scuttletoby/t3code/fork-ci/actions/deploy@<release sha> # ci/vN
        with:
          config: .github/deploy.json
          state-dir: /srv/example/deploy-state
          mode: recover
```

The config, in the project's repository:

```json
{
  "version": 1,
  "steps": {
    "build": "./deploy/build.sh",
    "migrate": "./deploy/migrate.sh",
    "install": "./deploy/install.sh",
    "smoke": "./deploy/smoke.sh",
    "rollback": "./deploy/rollback.sh",
    "tag": "git tag \"release-$DEPLOY_VERSION\" && git push origin \"release-$DEPLOY_VERSION\""
  },
  "timeouts": { "smoke": 600 }
}
```

`build`, `install`, `smoke` and `rollback` are required; `migrate` and `tag` are optional. Each command runs as
`bash -eo pipefail -c COMMAND` in the job's folder. A key, a step or a field this release does not know is refused
(exit 2), so a newer config's limit never reads here as absent. A timeout is a whole number of seconds, 1 to 86400.

| Input       | Default    | Meaning                                                                    |
| ----------- | ---------- | -------------------------------------------------------------------------- |
| `config`    | (required) | the project's deploy config                                                |
| `state-dir` | (required) | the folder of the journal and the lock on the machine; made if missing     |
| `version`   | (empty)    | `run`: the version to deploy, 1 to 128 of `A-Z a-z 0-9 . _ + -`            |
| `mode`      | `run`      | `run` deploys `version`; `recover` only runs a rollback a run left pending |

| Output    | Value                                                                                                                                    |
| --------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| `result`  | `deployed`, `build-failed`, `rolled-back`, `rollback-failed`, `tag-failed`, `nothing`, `busy`, `interrupted`, `bad-input` or `bad-state` |
| `version` | the version the result is about (for a pending rollback: the version rolled back)                                                        |
| `reason`  | one line: what happened and what was rolled back                                                                                         |

Every step gets `DEPLOY_STEP`, `DEPLOY_VERSION`, `DEPLOY_PREVIOUS`, `DEPLOY_REASON` (rollback only) and
`DEPLOY_STATE_DIR`.

Exit codes: 0 deployed (`recover`: the pending rollback passed, or none was pending); 1 a step failed (the result
says which, and whether it was rolled back); 2 bad config or inputs; 71 the journal cannot be used; 75 another deploy
holds the lock; 128+N signal N stopped the run (its rollback stays pending). With 2, 71 and 75 nothing ran.

## The journal

`state-dir/deploy.json` holds the last version that passed its smoke test, the step a run is in, and a pending
rollback. Each write is a whole new file renamed over the old one, so a kill leaves the old journal or the new one.

- **Runs again:** a run of a version that is already live deploys it again (every step runs). A run after a failed
  one starts with that run's pending rollback, if any.
- **Stops half-way:** killed during `build`, nothing is pending. Killed during `migrate`, `install`, `smoke` or the
  rollback, the rollback is pending. Killed during `tag`, the version stays (its smoke test passed) and the next run
  says the tag may be missing.
- **Existing, old or empty state:** no journal is a first deploy. An empty, broken or newer-version journal is exit
  71 (`bad-state`) and nothing runs, because whether a rollback is pending is then unknown: a person checks the live
  system, then fixes or removes the file.

## Moving from a project's own deploy script

Split the script into the adapter commands above, make `rollback` safe to run twice, and point `state-dir` at a
folder that survives runs. The first run has no journal, so its `DEPLOY_PREVIOUS` is empty: a rollback then has
nothing recorded to go back to, and should restore what the old script would have.

## Outside a workflow

```sh
python3 -I deploy.py run --config FILE --state-dir DIR --version V [--github-output]
python3 -I deploy.py recover --config FILE --state-dir DIR [--github-output]
```

## Tests

```sh
python3 fork-ci/actions/deploy/deploy.test.py       # real processes: the flow, kills, signals, timeouts, the lock
python3 fork-ci/actions/deploy/deploy_laws.test.py  # law tests: kills before or after every step and journal write
```
