# deploy

A composite action that runs **the general deploy flow** for one version: build, migrate, install, smoke test, tag.
The project gives only its adapter commands (how to build, migrate, put a version live, smoke-test it, roll it back,
tag it) in a config file. The order, the journal and the rollback rules are the action's.

- **A failed migrate, install or smoke test always rolls back.** The project's `rollback` runs at once, told which
  version to leave (`DEPLOY_VERSION`), which to go back to (`DEPLOY_PREVIOUS`: the last version that passed its smoke
  test, empty before the first) and why (`DEPLOY_REASON`). Result `rolled-back`, exit 1. The two are never equal: a
  failed redeploy of the version that is live goes back to the good version before it (empty when none passed before
  it), and that one is then the last good version.
- **A failed build changes nothing.** `build` must not touch the live system, so nothing is rolled back
  (`build-failed`).
- **A failed tag keeps the version.** The version passed its smoke test and stays live; `tag-failed` says so.
- **A run stopped half-way is rolled back by the next one.** Before `migrate`, `install` or `smoke` starts, the
  journal marks the version's rollback as pending. A run that is killed, cancelled or loses its machine leaves that
  mark, and the next run (or a `mode: recover` step) runs the rollback before it does anything else.
- **A failed rollback blocks new work.** It stays pending (`rollback-failed`); every later run tries it again first
  and deploys nothing new until it passes. So `rollback` must be safe to run again.
- **One deploy at a time.** A flock in `state-dir` keeps two runs of one live system apart: a second run exits 75
  (`busy`) and runs nothing. A killed holder frees the lock at once; what its step left running is the next rule's.
- **Nothing starts while an earlier step may still run.** Each step runs in a new session. Its processes are every
  process of that session (also those that tools such as GNU `timeout` or `set -m` move to a new process group) and
  every process that still carries the step's `DEPLOY_STEP_ID` (also one that left the session with `setsid`). A
  step is over only when none of them is left. A step over its `timeouts` entry, and the step of a run that gets a
  signal (a cancel), get SIGTERM on each of its processes, then SIGKILL 30 s later, and the rollback starts only once
  none is left. A process a step leaves behind after its command ends is stopped the same way and the step counts as
  failed. So a service a step starts must be started by the service manager (`systemctl`), or in its own session
  and without the step's id: `setsid env -u DEPLOY_STEP_ID ./service`, not `cmd &` and not a plain `setsid cmd &`.
  When a process will not end even 10 s after SIGKILL, nothing more runs: `step-running`, exit 73, its rollback stays
  pending.
- **What the action cannot see.** A process that leaves the session and drops `DEPLOY_STEP_ID` (`setsid env -i`, a
  daemon that clears its environment) is outside the step, and so is work a step hands to something else: `ssh host
  ./migrate`, `docker exec` or `docker compose run`, `systemctl start` of a oneshot unit. Stopping the local client
  does not stop that work. Making it cancel-safe is the adapter's job: tie the far side to the client's life (for
  example `ssh -t`, which hangs up the remote command with the connection, or `docker run` without `-d`), or make
  `rollback` first wait for, or stop, what such a step started.
- **A killed run's step is stopped by the next run.** A run that is SIGKILLed (the OOM killer, the runner's last
  step of a cancel, a lost runner process) cannot stop its step, so the journal records each step's session (its id,
  its leader's start time, the machine's boot and the PID namespace) before the step's command starts (the command
  waits behind a gate until then, and never starts if the run dies first). The next run, or `recover`, first stops
  that step's processes if any still run (SIGTERM, SIGKILL 30 s later, then waits until none is left) and only then
  rolls back. It knows they are that step's by the session leader (same pid and start time) or by `DEPLOY_STEP_ID`.
  A session id that another process took after the step's session was gone is not the step's. When processes of the
  session are there but the leader is gone and none carries the id (they cleared their environment, or run as
  another user, as under `sudo`), they are not touched: `step-running`, exit 73, nothing runs, and a person checks
  them ([the way out](#exit-73)). After a restart of the machine, or in another PID namespace (a restarted
  container), the recorded session is ignored.
- **A journal that cannot be written** (a full disk, a read-only folder) stops the run: `journal-failed`, exit 74.
  When the journal on disk has a rollback pending that has not run yet, it runs in that run first, and the result
  says whether it passed. Its session leader keeps the deploy lock open while the rollback's command runs, because
  its session may not be recorded: if that run is killed too, later runs are `busy` until that command has ended.
  The command itself, and a service it starts, never get the lock. The journal may still say the rollback is
  pending, so the next run runs it again (one more reason `rollback` must be safe to run twice).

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
      # A cancelled run left its rollback pending: run it now rather than at the next deploy. The runner SIGKILLs
      # the cancelled step about 10 s after the cancel, which can be inside its 30 s grace; recover then stops what
      # is left of that step's process group (up to 30 s more) before it rolls back, so give it that time.
      - if: cancelled()
        timeout-minutes: 15 # the grace, plus your rollback's own time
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
`bash -eo pipefail -c COMMAND` in the job's folder, in a new session. No step's command gets the deploy lock. A key,
a step or a field this release does not know is refused (exit 2), so a newer config's limit never reads here as
absent. A timeout is a whole number of seconds, 1 to 86400.

| Input       | Default    | Meaning                                                                    |
| ----------- | ---------- | -------------------------------------------------------------------------- |
| `config`    | (required) | the project's deploy config                                                |
| `state-dir` | (required) | the folder of the journal and the lock on the machine; made if missing     |
| `version`   | (empty)    | `run`: the version to deploy, 1 to 128 of `A-Z a-z 0-9 . _ + -`            |
| `mode`      | `run`      | `run` deploys `version`; `recover` only runs a rollback a run left pending |

| Output    | Value                                                                                                                                                                      |
| --------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `result`  | `deployed`, `build-failed`, `rolled-back`, `rollback-failed`, `tag-failed`, `nothing`, `busy`, `step-running`, `journal-failed`, `interrupted`, `bad-input` or `bad-state` |
| `version` | the version the result is about (for a pending rollback: the version rolled back)                                                                                          |
| `reason`  | one line: what happened and what was rolled back                                                                                                                           |

Every step gets `DEPLOY_STEP`, `DEPLOY_VERSION`, `DEPLOY_PREVIOUS`, `DEPLOY_REASON` (rollback only),
`DEPLOY_STATE_DIR` and `DEPLOY_STEP_ID` (how this run and a later one know the step's processes: leave it in the
environment of the step's work, and take it out of a service's: a process that carries it is part of the step).
In the flow's steps `DEPLOY_PREVIOUS` is the version live before this run (for a redeploy, the same version); in
`rollback` it is the version to go back to, never `DEPLOY_VERSION`.

Exit codes: 0 deployed (`recover`: the pending rollback passed, or none was pending); 1 a step failed (the result
says which, and whether it was rolled back); 2 bad config or inputs; 71 the journal cannot be used; 73 a step's
processes would not end, or an earlier run's step may still run and is not confirmed as that step (its rollback stays
pending); 74 the journal cannot be written (the result says what was rolled back); 75 another deploy holds the lock;
128+N signal N stopped the run (its rollback stays pending). With 2, 71 and 75 nothing ran, and with 73 nothing ran
after the step that would not end.

### Exit 73

`step-running` says which session it is about. The journal's `run.session.sid` is that session's id.

1. Look at its processes: `ps -o pid,user,lstart,args -s SID`, and the ones that left it with the step's id:
   `grep -l "DEPLOY_STEP_ID=ID" /proc/[0-9]*/environ` (ID is `run.session.id`).
2. If they are the step's (a step whose processes will not end, or that cleared their environment), stop them, then
   run again: the next run sees nothing left and runs the pending rollback.
3. If they are not the step's (another program reused the number), set `"run": null` in `state-dir/deploy.json`,
   keep `pending_rollback` as it is, then run again. Do not edit the journal while a deploy runs (the lock tells:
   `flock -n state-dir/deploy.lock true` fails while one does).

## The journal

`state-dir/deploy.json` holds the last version that passed its smoke test and the one before it, the step a run is
in (with its session), and a pending rollback (with the version it goes back to). Each write is a whole new
file, fsynced, renamed over the old one, and then the folder is fsynced, so a kill or a power loss leaves the old
journal or the new one. A temp file a killed write left is removed by the next run.

- **Runs again:** a run of a version that is already live deploys it again (every step runs). A run after a failed
  one starts with that run's pending rollback, if any.
- **Stops half-way:** killed during `build`, nothing is pending. Killed during `migrate`, `install`, `smoke` or the
  rollback, the rollback is pending. Killed during `tag`, the version stays (its smoke test passed) and the next run
  says the tag may be missing. In every case the next run first stops the killed run's step if it still runs.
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
python3 fork-ci/actions/deploy/deploy.test.py       # real processes: flow, kills, signals, timeouts, sessions, lock
python3 fork-ci/actions/deploy/deploy_laws.test.py  # law tests: kills, steps that outlive their run, failed writes
```
