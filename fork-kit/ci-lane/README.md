# ci-lane: the own CI lane, in shadow beside Actions

Issue #1157, phase 2 of the staged design (option C). The fork's own tests (`.github/scripts`, `fork-ci`,
`fork-kit`) already have a runner (`.github/scripts/fork-ci-tests.cjs`), a test list and per-test records. This kit
runs those same calls for every trusted head on fleet machines, inside the fleet's walls, and posts one
**non-required** check per head (`fork-ci-own` by default) from a CI App of its own. Actions stays the engine and
the required check; the lane only runs beside it until the parity report says it gives the same answers, no slower.

Plain Python 3 standard library. Linux; the jobs run through the fleet launcher (`.github/scripts/fork-fleet-launch.sh`).

## One plan, two runners

`.github/fork-ci-plan.json` names every `node .github/scripts/fork-ci-tests.cjs ARGS` call of Fork tests: its part
name, the job and step it is in, the job's check name (`{shard}` for a matrix shard) and its shards.
`.github/scripts/fork-ci-plan.test.py` fails when the plan and the workflow differ in any call, so the lane can never
run another set of tests than Actions. A part with `"lane": false` stays on Actions and says why (root, a systemd
user manager, a `--run` call: the lane runs file-list calls only). The lane reads the plan **at the commit it
tests**; a commit without one, or with one this kit cannot read, is not run (`neutral`: Actions counts).

The plan test reads every step whose `run` names `fork-ci-tests.cjs`: a call in any other form than
`node .github/scripts/fork-ci-tests.cjs ARGS` (another path, node flags, two lines) is an error, not skipped. So is
anything else that could change the call: step keys other than `name`, `env` and `run`; step env other than
`FORK_CI_TEST_RECORDS` (its one value) and `FORK_CI_TEST_SHARD`; a job's `env`, `defaults`, `container` or
`services`; a workflow-wide `env` or `defaults`. Words before the call (`VAR=value node ...`) are allowed only on a
`"lane": false` part.

## What one tick does

`ci-lane tick`, one at a time (a lock in the state folder):

1. **Collect.** For each running job, the launcher's `lane-result`: `done` is judged (below); `error` (its setup
   failed: no checkout, a tool missing, so no test ran) and `gone` (the machine died, the unit was removed, or it was
   stopped) are **lost**, as is an answer that names another whole commit than the head (the unit name holds only its
   first 12 hex); still running past its lease (`leaseMinutes`, 40 by default) is stopped and lost. A launcher that
   cannot answer leaves the job to its lease.
2. **Heads.** One GraphQL call: the default branch's tip and the 100 open pull requests updated last, with each
   pull request's author. Only trusted heads count (see "Who may run code here" below).
3. **Superseded.** A head that is no longer a head (a new push to its branch, a closed PR, a new tip) has its running
   jobs stopped and its check completed as `cancelled`. With more than 100 open PRs, a head that only fell off the
   list is left alone.
4. **New heads** (at most 3 a tick, the default branch first): who pushed it (the trust rule); GitHub's check runs
   of our App on the commit; then the plan at that commit; then the check is posted `in_progress`; only then are its
   jobs queued.
5. **Start** queued jobs, up to `maxJobs` at once, the default branch first: the launcher's `lane-start`. A start
   refused three times is lost.
6. **Finish.** A head with a failed job gets `failure` at once (its other jobs run on, for the parity report). A head
   whose jobs are all final gets its verdict on its check and moves to the history.
7. **Parity.** Up to 2 finished heads a tick get the Actions side (below).

A rate limit ends the tick at once: no later GitHub call of that tick, and no parity reads.

Every key is the commit, `<part>:<shard>` and the run; the launcher's unit is
`lane-<commit:12>-<part>-<shard>-<run>`. A commit can get up to 3 checks of ours (a **generation** each: a head
cancelled because it stopped being a head, then a head again, gets a new check), each with an attempt and its one
retry, so run = 2 × (generation − 1) + attempt, 1 to 6. No name is ever started twice by the lane.

### Who may run code here

The lane runs code on fleet machines itself, so it applies the fleet's own trust rule (`.github/fork-fleet.json`
at the default branch's tip, read once per tip; `trusted.actors`, `trusted.workflows`, `trusted.pushBranches` and
the upstream sync tag prefix):

- A pull request counts only if it is from a branch of this repository **and** its author is a trusted actor.
- Before a head is planned, a run of a trusted workflow on that commit (event `push` or `pull_request`) must show
  who pushed it: its `actor` and `triggering_actor` trusted, its head repository this repository, a push only to a
  trusted push branch, and the commit not one the upstream sync tagged (`fork-follow/synced/<sha>`). A head that
  fails is refused (`REFUSED`, remembered, not asked again). A head with no such run yet waits and is asked again
  after 2 minutes.
- A trust file that cannot be read, or one of another repository, plans nothing and supersedes nothing that tick.

### What the check can never claim

- `success` needs, for **every** planned job of the head: a job this lane started itself, exit 0, and a records file
  (`fork-ci-tests.cjs`'s) of **this** commit (all 40 characters), this part (`job` is `lane-<part>`), this call
  (`call.parts` exactly the plan's args) and shard, and this run (`run_attempt`), in which the owed tests are unique
  and every one has exactly one result, and each result passes `fork-ci-tests.cjs`'s own record rules (status 0, a
  test count, at least one test run, its skips exactly the declared ones, none failed). Every field is checked with
  its exact type (`true` is not 1). Anything less, or a records file that cannot be read at all, is `failure`, never
  a crash.
- The check is posted `in_progress` before any job starts, so a crash leaves "not passed", never a pass.
- A real test failure is `failure`; a lost retry of another part never hides it.
- A lost job gets **one** retry (attempt 2); lost again, Actions counts for that part and the head is `neutral`,
  never `success`. Each such loss is an `ALERT` line.
- Only check runs of the configured App (`appId`) with this name on this commit count as this lane's own.
- Before any verdict or cancel, the lane reads its check on GitHub: a check that is already completed with another
  conclusion keeps it (`KEPT`). So a journal restored from before a posted `failure` can never turn it into
  `success`, and a posted failure stays a failure when its head goes.
- `checkName` may not be a required check of the commit: the lane reads `required_checks` and `head_check` of its
  `.github/fork-pr-queue.json` (without that file or key: `fork-ci-result`, `head_check`) and refuses a head whose
  required checks include it, or whose file it cannot read, posting nothing on it. A plan whose Actions checks
  include it runs nothing.

## Runs again, stops half-way, old or empty state

- **Runs again:** a tick that finds nothing new posts and starts nothing. A finished head (in the history, or with a
  completed check on GitHub) is never run again.
- **Stopped half-way:** the journal is written (to a temporary file, then renamed) after each plan, each start,
  each early failure, each verdict and at the end of the tick.
  - Stopped before the check was posted: the head is planned again next tick; nothing ran.
  - Stopped after a start but before its save: the next tick's start of that name is refused (the unit is there);
    `lane-result` shows it running, done or `error` for this very commit, so the lane adopts it (its lease from
    then) and never starts it twice.
    A refused start with no unit of that name counts as a try; after three the job goes to its one retry under a
    new name.
  - Stopped after `lane-result` read a done job but before the journal: the launcher kept that answer, so the
    next tick gets the same one, not `gone`.
  - The journal lost while jobs ran: the next tick finds our `in_progress` check and asks the launcher for each
    job's units of that check: an attempt 2 unit, else an attempt 1 unit (one of another commit is none). Running:
    kept. Done: judged (so a failure stays a failure). `error`: lost (attempt 1: the retry; attempt 2: Actions).
    Neither (`gone`: never started, removed, or stopped by the lane): the one retry. A unit the lane stopped (its
    lease out, its head superseded) is `gone`, never `done` (see the launcher's side), so a rebuild never judges a
    stopped unit as a failure, or as a pass. A retry whose own unit was started and stopped is refused by name three
    times and falls back to Actions (`neutral`), as with the journal. A posted early failure is a completed check:
    kept, nothing runs again.
    A unit no `lane-result` reads again (an older attempt's, a cancelled check's) ends at its `RuntimeMaxSec`, and
    the launcher lets go of it an hour after it ended (at once if its answer is kept), so it does not hold its runner
    user for good. Each `lane-start` does that first, as prune does, so it happens even on a host whose pools are
    stopped and never prune.
  - A verdict that GitHub refused is posted again next tick. A cancel GitHub refused stays `cancelling` and is tried
    again each tick; if the head is a head again it is cancelled, then planned again as a new generation; after 5
    refusals it is an `ALERT` and let go.
- **Installer:** safe to run again (same release: nothing changes) and to stop at any step (the next run ends it);
  the timer units are only written once the release they run is the one in use, never enabled by it, and a unit
  file this kit did not write is refused and kept.
- **Existing or old state on GitHub:** a completed check of ours that is not `cancelled` means the head is finished:
  nothing runs again. A `cancelled` one (a closed and reopened PR, a branch pushed back to an older commit) gets a
  new check, up to 3 per commit.
- **Old or empty journal:** a missing, broken or other-version journal is read as empty. Only **open** heads are
  rebuilt from GitHub (as above); the history is not, so the parity report and its phase 3 gate start again from
  zero. A check belongs to one commit, so it cannot meet a newer head.

## Parity report

`ci-lane parity [--json]` compares each finished head's jobs with the Actions step that runs the same call (the
plan's `check` and `step`, in the newest complete run of the plan's workflow on that commit). passed = `success`,
failed = `failure`; a job that fell back to Actions, or a step that was skipped, cancelled or is missing, is not
compared. The Actions side is the newest run (by id) of the plan's workflow on that commit; while it is not complete
the head waits. A difference the config's `explained` names (`"<commit>:<part>:<shard>": "why"`) is explained. The
report counts heads whose every part was compared apart from partly compared, uncompared and waiting heads, and
lists the parts lost on the lane and the parts not on Actions. The phase 3 gate counts **fully compared heads** only:
200 of them, no unexplained difference, and the lane's median part time not over Actions'. Actions' side costs two
calls per head; a head whose run is not complete is looked at again every 15 minutes, at most 12 times.

Two differences that come from the method, not the lane (both keep the gate at "not yet", never a false ready):

- **Time:** the lane's time runs from its start to the tick that collects it (checkout, sandbox, up to a minute of
  polling); Actions' is the test step alone.
- **Commit:** Actions tests a pull request's merge commit with its base; the lane tests the head commit. A
  difference can come from the base.

## Status rows

`ci-lane status --json` prints one row per job of each open head (commit, what, part, attempt, state, start, time,
note), for a CI view.

## Config

`~/.config/ci-lane/config.json` of the service user that runs the timer (`$XDG_CONFIG_HOME` if set; `--config`):

```json
{
  "version": 1,
  "repo": "OWNER/REPO",
  "mode": "shadow",
  "checkName": "fork-ci-own",
  "appId": 123456,
  "auth": { "ghAs": "/usr/local/bin/gh-as" },
  "launch": ["/usr/bin/sudo", "-n", "/opt/fork-fleet/fork-fleet-launch.sh"],
  "maxJobs": 2,
  "leaseMinutes": 40,
  "explained": {}
}
```

- `mode`: `shadow`, or `off` (nothing runs; Actions counts for everything). Phase 3 adds the required verdict.
- `appId` and `auth.ghAs`: the CI App (Checks write; Actions, Contents and Pull requests read; this repository only),
  through the gh-apps kit's `gh-as`, so its key stays root's: this user, the jobs and the agents never read it.
- `checkName`: never a required check of the commit under test (that head is refused; see above).
- `launch`: the fleet launcher's argv (with `sudo -n`, as the dispatcher runs it).

**A gh-apps host of its own.** gh-apps lets every user in `agent_users` use every App of the host, and allows one
App per repository. So the lane runs on a host whose `/etc/gh-apps/config.json` has only the lane's service user in
`agent_users`, with the CI App as the only App of this repository. Each tick checks that (`ERROR host`, exit 2,
nothing called otherwise): an agent on that host could post a green check as the CI App.

State: `~/.local/state/ci-lane/` (`$XDG_STATE_HOME`; `--state-dir`): `state.json` (open heads, the last 500 finished
ones for parity) and `lock`. Exit codes: 0 fine, 1 a pass with errors (each logged), 2 a config problem.

## The launcher's side

The lane calls three verbs of the fleet launcher (`.github/scripts/fork-fleet-launch.sh`, installed by the desk kit
as `/opt/fork-fleet/fork-fleet-launch.sh`), as root through `sudo -n`:

- `lane-start NAME`, stdin exactly `FORK_LANE_SHA=<40 hex>`, `FORK_LANE_PART=<part>`, `FORK_LANE_SHARD=<i>/<n>`,
  `FORK_LANE_ATTEMPT=<run, 1 to 6>`, and NAME exactly `lane-<sha:12>-<part>-<i>-<run>`: starts the job in the same
  walls as a runner job, through the same one `systemd-run` (a free runner user of its own, its network namespace,
  sandbox and limits, `RuntimeMaxSec`), and returns once it started. No runner and no template: an empty copy, and
  the lane job (the launcher's `LANE_JOB`, written root's into the unit's own root, so nothing a runner user can
  write decides what runs) makes an anonymous checkout of that commit from the launcher's `LANE_REPO` (launch.conf:
  the lane names a commit, never where it comes from), reads the plan at that checkout and runs that part's call
  with `FORK_CI_TEST_SHARD`, and `FORK_CI_TEST_RECORDS` in the copy with `GITHUB_RUN_ID=lane` (the records need
  one), `GITHUB_JOB=lane-<part>` and `GITHUB_RUN_ATTEMPT=<run>`. It exits 100 only when that call exited 0, 101 when
  it never ran it (`git`, `python3` or `node` missing, the fetch or checkout failed, no such lane part or no
  `fork-ci-tests.cjs` at that commit), anything else 1 to 99, so the unit always ends `failed` and systemd keeps it
  (`CollectMode=inactive`), with its exit, and ends whatever the job left running. The whole commit is kept beside
  the job, root's, for `lane-result`. A NAME that exists (its unit loaded, its copy, or the answer `lane-result`
  kept) is **refused** (exit non-zero, nothing started or replaced); the lane counts that as a refused start, or
  adopts the unit when `lane-result` shows it there (Stopped half-way, above). A start that fails after it made the
  copy removes it again. First, under the launcher's lock, it does prune's work for lane units (below).
- `lane-result NAME`: one JSON line, `{"state": "running", "sha": S}`, `{"state": "gone"}`,
  `{"state": "error", "sha": S, "why": "setup"}` (exit 101: no test ran), or
  `{"state": "done", "sha": S, "exit": N, "records": {...} or null}`. S is the whole commit `lane-start` checked;
  the lane takes an answer as its job's only when S is that job's head. N is the exit as systemd saw it, from
  outside the job: 0 only for the job's pass code with no timeout, OOM kill or signal; 128 + the signal for a
  killed job. The exit is read before root kills what is left of the job and the answer is kept before the unit is
  let go, so nothing depends on how systemd shows a unit after that. The records are read by root only once nothing
  of the job is left, and only from one plain `.json` file of the runner user's own in the copy's `out` folder (no
  link, no second name, dotfiles counted), at most 8 MiB, that parses as an object; else `null` (judged `failed`).
  Root reads them through file descriptors (each folder and the file opened without following a link, the file
  without blocking, and checked on the open file itself), so a runner user who swaps a file for a link or a FIFO
  meanwhile gets `null`, never root's file and never a hang. The answer is kept root's (`RUN_DIR/NAME.result`,
  written whole to a new file and renamed into place) before the unit is let go (`reset-failed`), so a lane that
  stopped before writing its journal gets the same answer again, not `gone`; prune removes it a day later.
  A unit that `stop NAME` ended answers `{"state": "gone"}`, never `done` (systemd would show it as exit 143): a
  stopped job has no result, and after a lost journal the lane must read it as lost (its one retry), not as a
  failure. Its NAME is still refused by `lane-start`: `stop` keeps that `gone` as its answer (unless `lane-result`
  kept one already), for the same day.
- `stop NAME` (the launcher's existing verb): for a lane job, also lets go of a unit that had ended, and keeps its
  answer `gone` (above). A NAME that begins `lane-` must be a whole lane job name, and no runner's NAME may begin
  `lane-`, so the lane's `stop lane-*` can stop no runner.

A lane job holds its runner user from its start until `lane-result` read it (or `stop`). The dispatcher's pools and
the lane draw from the same `RUNNER_USERS`, so give the host at least the pools' slots plus `maxJobs` of them. The
host's `/usr` (the jobs' view) needs `git`, `python3` and a Node the fork's scripts run with: a lane job sets up
nothing itself, and one whose tools are missing is `error` (lost, so Actions counts for that part), which the
parity report shows.

## Install

As root, with the bootstrap (`fork-kit/common/bootstrap.sh`): `--kit ci-lane --repo OWNER/REPO --sha RELEASE_SHA
[--timer | --no-timer]`, or `ci-lane-install install --source KIT_FOLDER --sha RELEASE_SHA [--timer | --no-timer]`.
It copies the kit into `/usr/local/libexec/ci-lane/versions/<sha>/`, links `/usr/local/bin/ci-lane`, and with
`--timer` writes the user units `ci-lane.service` and `ci-lane.timer` (a tick every 2 minutes) in
`/etc/systemd/user/`. Written is not enabled: nothing runs until the service user enables the timer itself. Safe to
run again and to stop at any step; `uninstall` removes it all (the users disable the timer first).
`--no-timer` and `uninstall` remove the unit files, but a user manager that loaded the timer already keeps it
running until it is told: as that user, `systemctl --user disable --now ci-lane.timer` (the installer prints it),
or `systemctl --user daemon-reload` once the files are gone. Until then it ticks on: after `--no-timer` the kit is
still installed and each tick runs (set `mode: "off"` first to stop it doing anything); after `uninstall` each tick
fails to start and runs nothing.

The owner's steps, in this order:

1. The CI App (Checks write; Actions, Contents and Pull requests read; this repository only), its key in the gh-apps
   kit, and `gh-as` allowed for the service user.
2. On the fleet host: the launcher release with these verbs (the walls pin moves with it),
   `LANE_REPO=https://github.com/OWNER/REPO` in `/etc/fork-fleet/launch.conf`, and enough `RUNNER_USERS` (above).
3. A service user with no other rights, and a sudoers rule for it that allows exactly these three (no `SETENV`,
   no other verb, so the lane can start, read and stop lane jobs only):
   `ci-lane ALL=(root) NOPASSWD: /opt/fork-fleet/fork-fleet-launch.sh lane-start lane-*,
   /opt/fork-fleet/fork-fleet-launch.sh lane-result lane-*, /opt/fork-fleet/fork-fleet-launch.sh stop lane-*`
   (one line; `ci-lane` the service user). The launcher checks the whole NAME of each itself.
4. The kit with `--timer`, that user's `~/.config/ci-lane/config.json` (Config, above), `loginctl enable-linger`
   for it, then as it: `systemctl --user daemon-reload && systemctl --user enable --now ci-lane.timer`.

To stop the lane: `mode: "off"` in the config (the next tick does nothing), or disable the timer. Jobs that run keep
their lease; a done one keeps its runner user until a tick reads it, or by hand
`sudo /opt/fork-fleet/fork-fleet-launch.sh stop NAME`.

## Not here yet

- Creating the CI App and its installation, the sudoers rule, and enabling the timer (owner steps, above).
- Phase 2b check: `workflows` includes `.github/scripts/fork-fleet-refresh.test.py`, which needs a systemd user
  manager (`systemd-run --user`); it must run, not skip, inside the fleet sandbox before that part counts.

## Tests

`python3 -I -B fork-kit/ci-lane/tests/<name>.test.py`: `lane` (the tick on a fake GitHub and launcher, the trust
rule, the verdict rules with a RedCheck, the state question, the host check), `parity`, `parts` (the plan reader,
the gh-as client, the launcher contract, against the launcher's own text), `install` (the installer and its units,
with a RedCheck), and `.github/scripts/fork-ci-plan.test.py` (the plan against the workflow). The launcher's verbs:
the `Launcher` class of `.github/scripts/fork-fleet.test.py` (`lane` tests, on a fake systemd) and its `LaneJob`
class (the job itself).
