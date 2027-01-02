# heavy: run builds and tests in a capped slice, and stop what they leave behind

`heavy <command>` runs a command inside a systemd user slice with a memory limit (a "heavy" slice, so a build or a
test server cannot starve the rest of the machine), in a scope of its own. When the command ends, every process it
left running in that scope is stopped, and heavy says so on stderr:

```
heavy: stopped 3 leftover processes (sleep, java)
```

Nothing is printed when nothing was left. The line is there so a leak is seen and fixed where it starts (a test
that forgets its background job, a server a script never stops), instead of piling up for hours.

Linux with systemd and cgroup v2 only. Python 3 standard library only.

## Inside a delegated service

A service with a masked user manager can run the same commands. Set `Delegate=memory`,
`DelegateSubgroup=heavy-agents`, a finite `MemoryMax` and `PrivateTmp=yes` on the service. When using
`ProtectControlGroups=yes`, allow writes only under the service's cgroup. See [pc-agents](../pc-agents/README.md)
for the WSL setup. Install the kit without user slice or timer options. Leave the user manager masked.

The service root stays empty. T3 and its agents share `heavy-agents`. Each command enters a new group under the
sibling `heavy.slice` before it executes. The slice shares the service's hard memory ceiling. The service limit
covers T3 and the jobs together, even if a process changes a child limit. User slice unit files apply only to the
user manager. The queue lives in the service's private temporary directory. The full tier reads job use and the
room left under the whole service cap. Agents sharing one group have no individual scope measurements.

Run `heavy --self-check`, `heavy facts --fresh` and `heavy queue --json` inside the service. The one-file
installer's `check --user` checks the delegation from outside without running anything as that user.
A missing controller, a busy service root or an unlimited service refuses work. Repeating a check or starting
another job reuses the slice. A killed wrapper's guard stops its job. Run `heavy sweep --json` inside the
service to inspect orphan jobs. The sweep uses the configured stop rules only within that slice. Stopping the
service ends even kept jobs and drops the private queue.

## Use

| Command                      | What happens                                                                                       |
| ---------------------------- | -------------------------------------------------------------------------------------------------- |
| `heavy <command> [args...]`  | runs the command in `heavy-<name>-<random>.scope` in the slice; stops leftovers when it ends       |
| `heavy --wait S <command>`   | the same; waits at most S seconds (without it: no limit) for the capacity rule first (below)       |
| `HEAVY_KEEP=1 heavy <cmd>`   | the same in `heavy-keep-<name>-<random>.scope`, but leftovers keep running (a daemon)              |
| `heavy --self-check`         | checks config, slice, installed files and waiting jobs; warns on another `t3-capacity`             |
| `systemctl --user stop UNIT` | stops what `HEAVY_KEEP=1` kept (the name is in heavy's message)                                    |
| `heavy sweep [--dry-run]`    | one leftover sweep (below); the user timer runs it every 5 minutes                                 |
| `heavy sweep --json`         | looks only: what a sweep would stop or report, as JSON                                             |
| `heavy leftovers`            | looks only: each leftover older than a limit, with its owner and age (below)                       |
| `heavy docker-label`         | the owner label for a container a test starts (below)                                              |
| `heavy --kind K <cmd>`       | waits in the memory queue until the job fits, then runs it (`--mb`, `--wait`, `--stall`, `--step`) |
| `heavy queue [--json]`       | what the memory queue runs and holds, its figures, and the capacity rule's answer for a new job    |
| `heavy reservation [--json]` | from inside a heavy command: what the queue holds for the job it runs in (below, **Nested**)       |
| `heavy waits [--days N]`     | minutes waited for memory per day (`--json` too); `--shadow`: what `capacity.mode` `real` would do |
| `heavy --measure K <cmd>`    | runs it as usual and records its peak memory under the kind K (below)                              |
| `heavy capacity ...`         | the front of the machine's capacity check: a kind becomes its measured MB (below)                  |
| `heavy -- <command>`         | runs a program named like a heavy command, `status` or a flag                                      |

Use `heavy queue` or `heavy queue --json` for status. Heavy refuses `status`, unknown flags and bare names it
cannot find on `PATH` before waiting for capacity. To run a program called `status`, use `heavy -- status`.

The command gets the same folder, environment, stdin, stdout, stderr and open files. heavy exits with the command's
exit code, or dies of the same signal (a shell sees `128+N`), so scripts and `make` see what they saw before. The
environment is exactly the caller's (Python's own locale change is not passed on), plus `HEAVY_SCOPE`, the name of
the scope (a test can label what it starts with it), and `HEAVY_MARKS`, which folders heavy reads the notes of
`heavy docker-label` from (as device:inode).
For commands started on tmpfs or btrfs, heavy sets `pnpm_config_store_dir` to pnpm's usual store on disk
(`$PNPM_HOME/store`, else `$XDG_DATA_HOME/pnpm/store`, else `~/.local/share/pnpm/store`), unless the caller chose a
store in the environment. Without it pnpm can put its store at the root of a tmpfs (`/dev/shm/.pnpm-store`, gigabytes of memory
that removing the worktree leaves behind, later swapped out); with it pnpm copies into the worktree's
`node_modules`, which go with the worktree. A stray store that is already there is the leftover sweep's (below).

On btrfs, pnpm's hard link probe can put a separate store inside each checkout's `node_modules`. Heavy also sets
`pnpm_config_package_import_method=clone-or-copy` there unless the caller chose a store or import method in the
environment. Reflinks work across subvolumes on the same filesystem. A failed clone falls back to copying.
Heavy only passes settings. The installer creates a missing store and can rebuild `node_modules` on a store change.

For installs outside heavy (including automatic worktree setup and `fork-clone`), set the same defaults once per
btrfs user with pnpm 11 or later. Check existing settings first. To keep a different shared store, export
`pnpm_config_store_dir` with that absolute path in the environment that starts both kinds of installs.

```sh
pnpm config set --global store-dir "${PNPM_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/pnpm}/store"
pnpm config set --global package-import-method clone-or-copy
```

Signal settings are the caller's too: SIGPIPE and SIGXFSZ are
back to the default, so a writer into a closed pipe ends as before. Only `HEAVY_KEEP=1` makes a `heavy-keep-*`
scope (a command named `keep` gets `heavy-keep_-<random>.scope`), so the leftover sweep can tell kept ones apart.

**Signals.** When heavy gets INT, TERM, HUP or QUIT, the command gets it too: from the terminal (Ctrl-C reaches
both) or from heavy (when someone sent it to heavy alone; a signal sent to the whole process group, as `timeout` or
a shell's `kill %1` do, reaches the command once). heavy then waits up to the grace time (30 s by default, so a
command that handles Ctrl-C, a REPL or a server saving its data, has time) for the command, and stops the whole
scope (TERM, then KILL after the grace time again) and removes its containers. A second signal stops it at once. A
command that handles the signal and exits keeps its own exit code. USR1 and USR2 are passed on. If heavy is killed
with `kill -9`, the command is killed with it (as before, when heavy and the command were one process), and heavy's
**guard** stops the rest of the scope (below).

**Everything it started.** When the command ends, and after a signal to heavy, heavy stops every process left in its
scope: children, double-forked daemons (`setsid`, `nohup`, `( cmd & )`) and anything else in it, since they all stay
in the scope's cgroup. Then it removes the Docker containers the command labelled as its own (`heavy docker-label`,
below) with their anonymous volumes, and says so: `heavy: removed 1 leftover container (test-db)`. Only a container
whose owner label names this user and this exact scope is touched; others, and containers without the label, never.
heavy asks Docker only after a run that labelled a container (`heavy docker-label` leaves a note for the scope in
`/run/user/<uid>/heavy/labelled/`, a folder only this user can write; when that note cannot reach heavy, because
`/run/user` is full or a sandbox has a `/run/user` of its own, in `~/.local/state/heavy/labelled/`, which heavy
reads too; the home is `$HOME`, else the password database's, and only one this user owns and no one else can
write (not `/`, and not in a folder someone else could swap it in: one not root's or this user's, or one others can
write that is not sticky), so heavy run as root with a user's `HOME` (`sudo -E heavy ...`) or `HOME=/tmp` uses
root's own home and never makes a root-owned folder in the user's; `~/.local` must be a real folder (not a link, even to a folder
of the user's: kept fail-closed) of the user's that no one else can write; an older heavy run as root with your
`HOME` may have left a root-owned `~/.local` or `~/.local/state`, and a umask of 002 a `~/.local` of mode 775
(heavy then skips it and says so):
`sudo chown "$USER:" ~/.local && sudo chown -R "$USER:" ~/.local/state && chmod go-w ~/.local` gives them back;
heavy tells `docker-label` which folders it reads in `HEAVY_MARKS`; without either folder heavy asks after every
run), so a run with no containers costs no `docker ps`. Before heavy starts a stopped job again (`--restartable`) it
always asks: a missing note proves nothing. No Docker, or none this user can reach (a
rootless Docker through `docker context use` counts as reachable): nothing to do, nothing said. Docker down: one
line (`could not remove the containers of ...`); the leftover sweep looks again. `HEAVY_KEEP=1` keeps the scope's
containers with it, unless heavy was stopped by a signal. When systemd cannot stop the scope, heavy stops what is
left itself: TERM only to a process still in the scope (checked through a pidfd, so a pid that ended and was reused
by another process is never hit; without pidfds, before Linux 5.3 or Python 3.9, no TERM and no grace wait, only
a 1 s look for processes that end anyway), then
the kernel's `cgroup.kill` (it also kills a `sudo` or setuid process the command started in its scope, which a plain
kill could not reach: the scope is the job's own). Without `cgroup.kill` (before Linux 5.14) the KILL goes through a
pidfd too; what is still running then is named, and the leftover sweep looks again.

**The guard.** heavy starts a small helper (named `scope-guard`) in a unit of its own under the systemd user manager
(`scope-guard-<the job's scope>.scope`), outside the scope and outside heavy's caller's unit, in a session of its own,
that waits for heavy. Its environment is the caller's without `RUNNER_TRACKING_ID`, so neither a stop of the caller's
unit (an agent's stop kills what is left after 10 s) nor a CI runner's end-of-job kill of every process with that
variable takes it down with heavy (#2605, #2624). Where its unit cannot be made it runs in heavy's cgroup as before.
When heavy's own unit is being stopped, heavy passes the signal on and leaves the scope's stop to the guard at once
(TERM now, KILL after the grace time), so the caller stops in time. When the command outlives that time, the guard
kills it, sends the other processes in the scope one TERM and kills what is left a second later. If the guard is
gone, heavy keeps the grace time and the clean-up itself. It is not heavy's child (a double fork), so a
kill of heavy's process tree (`pkill -9 -P`, a tool that walks children) misses it. The command refuses to start
when heavy is already gone. heavy tells the guard
"done" after its own clean-up, and ends only once the guard has ended. When heavy goes away without that (`kill -9`,
a crash, an out-of-memory kill), the guard does heavy's clean-up: it stops the scope and removes its containers, and
prints `heavy: heavy was killed: stopped 2 leftover processes (sleeper)`. It ignores the signals heavy handles (a
terminal's Ctrl-C, a service stop's TERM) and a kill of heavy's process group, holds no file of heavy's but stderr
(so a pipe after heavy ends once it is done), and is never in the scope it cleans. Not for `HEAVY_KEEP=1` (a kept
scope outlives heavy on purpose) or a nested heavy (the outer one has a guard). Only a kill of the guard too
(`kill -9` on both, by pid) leaves the scope; the leftover sweep finds it then.

**Capacity first.** Before the command starts, heavy asks the machine's capacity rule itself (`heavy facts
--fresh`, below: the same answer as `t3-capacity`), so a job started right after a NOT OK (`check ; test`, or a
check whose exit code nobody read) still waits. A job without `--kind` waits until the rule says free for one job
of the rule's `unknownKinds.job`; heavy says why every time that changes and once a minute (`heavy: waiting for
capacity: ...`) and waits until it fits; a wait that has not fitted after 2 h is sent once to the machine's alert
channel (`fork-kit/common/alert.py`, kit `heavy`, event `wait-stuck`; queued jobs too) and goes on. With `--wait S` it gives up after S seconds with exit 76 and `heavy: gave up after waiting
... for capacity`, without running the command. A queued job (`--kind`) asks it in the queue (below). Not asked: a
nested heavy (the outer one holds the room). Anything but a clear "free" (busy, no answer within 5 s, a broken
answer) is not free. It is one check with `t3-capacity`'s (`lib/heavy_facts.py` `checked`), so a NOT OK holds 20 s
for the same question in heavy too, whichever of them read it (below). Two waiters without `--kind` are admitted one
at a time: each asks under the user's queue lock, and one told free keeps the lock until `heavy facts` can count
its new scope (at most 5 s), so both never take the same room. Until that scope is there, a note in the queue folder
(`s-<scope>`, live while its heavy holds it) makes `heavy facts` count the job with its whole cost, so an agent start
or `t3-capacity` asked in that moment does not take its room either (#3367). While it runs, a job without `--kind` owes
`unknownKinds.job`'s whole cost (3072 MB with the shipped rule) less what it uses, and that debt refuses other
callers: a wrapper that runs tests or builds passes its kind (`heavy --kind test ...`, a sub-kind like `test.unit`
too), and its command does not gate itself on `t3-capacity` again (`until t3-capacity N; do sleep ...; done` inside
the job): heavy already waited, so the command runs directly (Facts: Asked from inside its own heavy job). A kit whose `heavy facts` can never answer (the
capacity rule not installed with it, a broken `heavy` section of the machine file) refuses at once (exit 1, `heavy:
the capacity check cannot run: ...`) instead of waiting `--wait` for nothing; a broken `heavy.queue` section is a
warning, and the wait goes on with the default queue settings (a queued job is refused, as its admission needs
them). The machine file's `heavy.queue.capacityCheck: false` turns it off.

**Never uncapped.** On the user manager path, heavy refuses (exit 1, the reason on stderr, the command not run) when the systemd user
manager cannot be reached, when the slice has no unit file (systemd would make an empty one up on the fly, with no
limits), or when the slice has neither `MemoryMax` nor `MemoryHigh`.

**Nested.** `heavy` inside a `heavy` command runs the inner command in the outer scope; the outer heavy cleans it
up and prints the one line. With `HEAVY_KEEP=1`, the inner one gets a scope of its own (outside the outer one).
`HEAVY_KEEP` is in the command's environment, so commands it starts that also use heavy keep their leftovers too.

A nested command's own `--kind` and `--mb` are dropped, so a build wrapper may want to know what the outer job holds:
`heavy reservation --json` prints
`{"v": 1, "inHeavy": true, "scope": "heavy-sh-1a2b3c4d.scope", "kind": "build", "reservedMb": 2048, "why": null}`.

| Answer                                    | Meaning                                                                                                            |
| ----------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| exit 0, `reservedMb` a number             | the outer job is a queued one and holds that much: run at once                                                     |
| exit 0, `inHeavy` true, `reservedMb` null | it holds nothing (`why` says why): check the capacity once                                                         |
| exit 0, `inHeavy` false                   | a `heavy` started here is not nested and waits by itself                                                           |
| any other exit, nothing on stdout         | no answer, which is not "nothing reserved": an older heavy (127 inside a heavy job), or systemd did not answer (1) |

It reads the caller's own cgroup (the test of a nested run), then the queue's live tickets, without the lock. Never
`HEAVY_SCOPE`, which every heavy job has, queued or not, and which a process that left the scope (`systemd-run
--scope`) keeps. Only an admitted ticket that names the scope and that a process still holds counts. The job ended,
its ticket gone or of another version, the queue folder missing, empty, unreadable or not this user's alone:
`reservedMb` is null. Under `HEAVY_KEEP=1` a queued job's kept scope holds its reservation until its command ends; one
started inside another heavy job has a scope of its own and holds nothing. A heavy from before #2869, asked outside a
heavy job, takes the word for a program and may wait for capacity first: ask it under a `timeout`.

**Lock order.** Never wait in heavy (plain or `--kind`) while you hold a lock that a heavy job may wait for. An
admitted job keeps its reservation and its place under the rule's job ceiling until its command ends, also while
that command waits for your lock. So your wait for capacity counts the very jobs that wait for you, and neither side
moves until a time limit ends one of them. heavy cannot see your lock. Take heavy first and your lock inside the job
(a queued build's wrapper does this), or give the lock back while heavy waits, as a `t3-capacity` loop that gives
back its slot on each NOT OK does.

## Memory queue

One queue for every heavy job of a user on the machine (CI jobs, agent builds, test servers), instead of a fixed
number of build slots: `heavy --kind <name> [--mb N] <command>` reserves the memory the job needs and starts it only
when that fits; the others wait in order. Without `--kind` a job does not queue: it waits only for the capacity
rule (Capacity first, above), and still counts (its real use is in the slice's figures, and `heavy facts` counts
its scope as a job).

- **What a job reserves:** `--mb` (the project's start value for the kind), else the kind's start cost in the
  capacity rule (`test` or `test.unit`: `job-test`'s 768 MB, `build`: 2048 MB), else 3072 MB (a kind the rule does
  not know: `unknownKinds.job`; a kind whose cost adds a declared size, `job-server`; a rule that cannot be read),
  raised by what the kind has used. While a queued job runs, heavy samples its scope's memory every second and once
  more when the command ends; the highest sample of every run (or, when higher, its need from the kernel's
  `memory.peak`) goes into the kind's history (`peaks.json`, last 20 runs), failed and OOM-killed runs too (they
  often peak highest). The reservation is the **booked peak** of those (next point) x 1.15, rounded up to 128 MB, never below the
  start value, at most the capacity rule's `learnedBounds.maxPercent` of it (400 %: 4x; `heavy` says when this
  clips a run's value, pass `--mb` then), and a learned value at most the budget minus `vmReserveMb`. That last cap
  keeps one run that leaked (and hit the slice's `memory.high`) from learning a value at or above the budget, which
  could then only run while the slice is near empty and so never while plain `heavy` jobs run: the kind would give
  up with 76 again and again and never record a lower peak. It is the one case where the reservation can be below a
  real peak; the slice's `memory.high`/`memory.max` still catch a real overrun. A start value above the budget stays
  as set.
  Kinds and start values are project facts: they live in the project's config, which passes them as
  `--kind`/`--mb`; without `--mb` the shared rule's figure holds, so a light job does not hold 3072 MB (which
  `heavy facts` and `t3-capacity` count as its floor). `heavy facts` and `t3-capacity` count a job at least at its
  capacity-rule kind's start cost, whatever its `--mb` (`--mb` only raises it), and a kind the rule does not know (nor a dotted `A.B` of one) as
  `unknownKinds.job`, 3072 MB, on purpose (unknown kinds fail closed). `heavy` says so in one line when `--mb` is below
  that floor; a project that measured a light job names its kind after a known one (`test.pitest`, not `pitest`).
- **Booked peak (#2850):** the highest of the last 5 runs, or the 90th percentile (nearest rank) of the last 20 if that
  is more. One outlier no longer holds its memory for 20 runs, only for the next 5. A need that really grows is
  booked from the next run on. A size that at least 3 of the last 20 runs reach stays booked. With fewer than 10 runs
  the percentile is the highest run, so a young history books as before. A failed or stopped run counts like any
  other. The queue and the capacity rule use one function (`heavy_queue.booked_peak`).
  - The price: a kind with no steps that mixes small and big commands (`test`, `test.unit`) books too little for a
    big one that comes less than about once in 10 runs. Give the big one its own `--step`.
  - To go back: `"booking": "highest"` in `heavy.queue` books the highest of all 20, as before. It counts from the
    next job on, for the queue and the capacity rule, and changes no history file.
  - Not covered: a hold's starts (`--hold --containers`) still book the highest of their last 20, and what a running
    job can still grow ("Giving back") is still judged by its whole measured history.
- **Dotted sub-kinds (`A.B`):** a queue kind may have dot-separated segments (lower-case letters, digits, `_`, `-`,
  each segment starting with a letter or digit, at most 40 chars; leading/trailing dots and empty segments are
  refused). It keeps its own peak history in `peaks.json` (and `measured.jsonl` / `waits.log`) under its full name
  `A.B` (never inheriting `A`'s or a sibling `A.C`'s peak), while `heavy facts` resolves its capacity-rule kind by
  exact match first and then the longest matching dotted job-kind prefix (`test.unit` and `test.unit.fast` resolve to
  `job-test`; an unknown base `nosuch.sub` or a malformed name fails closed to `unknownKinds.job`). Existing flat keys
  in `peaks.json` continue working unchanged.
- **One kind, many steps:** a kind that many small commands share (every light CI step under one `ci-light`
  kind with `--mb 1536`) would make each of them wait for room for its largest one. So each job also has a
  **step**: `--step KEY` (letters, digits, `_ . : -`, at most 80), else the script file it runs in a
  git checkout, as `file:<repository>:<script>` (for example `file:shop:engine.test.js`), whatever its other
  arguments. A step keeps its own last 20 peaks in `peaks.json`, next
  to its kind's (every run still goes into the kind's history too). A step's peak is the job's need from the
  kernel's `memory.peak` (a new high can reveal a spike between samples), at least the highest sample.
  Once one of a step's last 20 runs exited 0 by itself with such a figure, that step reserves its own booked peak
  x 1.15, rounded up to 128 MB, **below the start value too**, with the same `maxPercent` and budget caps; a new step, or one
  with only failed or stopped runs (they may have ended before their real peak) or runs without `memory.peak` (an
  older kernel, a `HEAVY_KEEP=1` job), gets the kind's reservation as its first-run default. Those runs still raise a
  step. A step that peaked at 300 MB then reserves 384 MB and starts at once in 970 MB of room, where the shared
  1536 MB would wait. At most 200 steps per kind are kept (the least recently run go first). The capacity rule
  charges the job by the same step (#2650, "Capacity rule" below), so it is not charged its kind's largest job
  there either. Things to know:
  - The key is never made from the command line (kits before #2850 hashed it, so nearly every run was a step of its
    own; such a history moves to the job's step the next time that command ends). Two runs of one script share a
    history with different arguments too, so a `file:` step counts only from 4 runs on. Inline code (`sh -c ...`), a
    command with no script and a script outside every checkout have no step: the kind's value. A caller that runs such
    a job again and again names it: `heavy --kind build --step app:jar -- ./gradlew jar --deadline 1767000000`.
  - A step that is usually small and sometimes big (a cache hit vs a cold run) drops to its small value after 5
    small runs, unless 3 of its last 20 were big, and its next big run reserves too little. Give the big
    case its own `--step` (for example `build:cold`).
  - A step that has learned a value ignores a later, higher `--mb` (that only moves its `maxPercent` cap). To start
    one step over (after an out-of-memory kill, or a raised start value), give it a new `--step` key (`engine:2`):
    it starts from the kind's value again, and the old key ages out of the 200.
- **Sampling limits:** a spike shorter than a second can be missed, and a job that is killed for memory is seen at its
  last sample, not at the moment it was killed. That is why a kind's reservation keeps a margin and never drops
  under the start value: set the start value from a real peak, not a typical run. A step may drop under it because
  it learns only from a successful run with a kernel high-water mark. The booked peak covers a
  spike for 5 runs once one run sees it. See [Measured need](#measured-need-and-the-capacity-front) for the sampling limits.
- **When it fits:** reservation <= budget - used - owed, and <= MemAvailable - `vmReserveMb` - owed, the slice is
  not under memory pressure, and swap free is at least `swapFreeMinMb` or, short of that, the machine's memory
  pressure level is ok by the capacity rule (the level `heavy facts` and t3-capacity give, with its hold-down: one
  rule, no limits of the queue's own; low or full swap without memory pressure is cold pages of idle processes, not
  a reason to wait, and asks no memory on top). Swap is a machine-wide state, so with low swap the machine's level
  counts, not only the slice's pressure, also with `capacityCheck` false; low swap with no level (heavy facts did
  not answer), or a meminfo without a SwapFree or MemAvailable figure, waits (a wrong admit is the worst outcome).
  Only a job that would start asks the level, never every waiter on each look: with `capacityCheck` on it is the
  level in the capacity check's own answer (one `heavy facts` run under the queue lock for both), with it off one
  `heavy facts` run of its own. Skipped on a machine without swap. budget
  = the slice's `memory.high` (else `memory.max`, else `budgetMb`) minus `headroomMb`; used = the slice's memory
  that cannot simply be given back, plus its swap (see "Used memory of a cgroup" below); owed = for each admitted job,
  the part of its reservation its scope and its labelled containers have not used yet (so a job that has not grown
  yet still holds its room, and one that has is counted once; containers: below). Not counted: memory other tools
  have promised but not used yet, and plain `heavy` jobs before they grow (their real use is in `used`). A machine
  that has its own check for that sets `admitCommand`.
- **Capacity rule:** after the queue's own rule says yes, the job must also be free by the machine's capacity rule
  (`heavy facts --kind <kind> --step <step> --mb <reservation> --fresh`; a fresh reading, so a job admitted a second
  ago counts). Not free is not now, as for the admit command (below: the job keeps its place, the jobs behind it keep
  no room for it). `capacityCheck: false` turns it off. The rule charges a job its kind's start value, raised to the
  kind's learned peak (the kind's booked peak x 1.15). A job whose step has learned (#2650: the
  queue's own rule above, one function, `heavy_queue.step_runs`) is charged its step's own booked peak x 1.15
  instead, never under the kind's start value (the floor the queue may go under, the rule does not), at most
  `learnedBounds.maxPercent` of it: when it asks, and while it runs (its ticket names its step), so later asks count
  it the same way. A build kind that one 3458 MB run taught 4096 MB charges its usual 615 MB step the start value
  again. No step, a step that has not learned, an unreadable `peaks.json`, an older heavy's file (no steps) or ticket
  (no step): the kind's value, as before. A NOT OK held for a kind and MB (the 20 s hold) holds every step of it.
- **Admit command (optional):** `admitCommand` is a program and its arguments (`{mb}` becomes the reservation),
  asked after the queue's own rule says yes, under the queue's lock. Exit 0 admits the job; any other exit, or no
  answer within `admitTimeoutSeconds` (its process group is then killed), means not now: the job keeps its place
  and asks again on the next look. Its last output line is shown as the reason. Its output is read with a deadline:
  a command that exits but leaves a process holding its output open is not now too (that process group is
  killed). The refusal goes into the job's ticket: until it is admitted, the jobs behind it do not keep its room for
  it, so a later job that fits (and that the command admits) starts; once it is reserved it holds them by the
  pass-limit rule below, as any job that does not fit. `heavy queue --json` shows the setting
  (`settings.admitCommand`), so a caller can tell whether the machine's own check already runs here.
- **Order.** Jobs marked `--first` go before all other waiters, then jobs marked `--next`. After them come CI jobs
  together with jobs that have waited `ciFirstSeconds` (30 min), then the remaining jobs. Each group goes by
  arrival. Setting `ciFirstSeconds` to 0 puts everyone after the `--next` group in arrival order.
- **When a person is waiting.** List exact kind names in `heavy.queue.firstKinds`, for example
  `"firstKinds": ["server.wake"]`. The default is an empty list. Use
  `heavy --first --kind server.wake --mb 8000 -- wake-command` for a person and omit `--first` for an automatic
  wake. Heavy refuses an unlisted kind immediately. Listing `server` does not allow `server.wake`.
  The flag reserves the job immediately. By default all running jobs keep running. Memory, pressure, capacity
  and class limits still apply. The reservation belongs to the waiting ticket. A timeout or death releases the place and
  a repeat call gets a new place. `heavy queue` and the wait log show the origin as `first`.
  Existing version 1 tickets keep their places within their group. An older reader counts a new ticket as an
  ordinary job. Update the kit before adding the setting, since old versions reject unknown machine keys.
- **A deploy's jobs (#3132).** A deploy that must wake a server before it can deliver waited its whole hour behind
  CI and every job older than 30 minutes. List the exact kinds in `heavy.queue.nextKinds` (default `[]`), for
  example `["server.wake"]`, and run `heavy --next --kind server.wake --mb 8000 -- wake-command`.
  - It goes after every `--first` job, also one that comes later, and before everyone else. It is reserved from
    its first look. While a running queued job's end would make room for it, no later job passes it except
    `--first` ones, in every `heavy.capacity.mode`. A large one therefore keeps room empty until it fits: list only
    kinds a deploy waits for.
  - It never asks a running job to stop. Memory, pressure, capacity and class limits apply as to any job.
  - On a kind that is not listed (or with no list) `--next` does not count: the job waits as an ordinary job and
    heavy says so. A deploy must not fail over a machine's setting, and the job gains nothing by asking. `--first`
    is refused there instead, because it may stop other jobs. `--next` with `--first` or `--restartable` is a
    usage error.
  - A kit from before `--next` refuses the option (exit 2). A caller that must work with both looks for `--next`
    in `heavy --help`. Update the kit before adding the setting, and remove the setting before going back.
  - `heavy queue` and the wait log show the origin as `next`. The ticket stays version 1. A waiter of an older kit
    in the same queue ranks it with CI jobs, by arrival, so the new rank holds against everyone only once the
    waiters from before the update have left. Two `--next` jobs go by arrival. A timeout or death releases the
    place.
- **Letting disposable jobs give way.** Set `heavy.queue.restartableKinds` to an exact list, for example
  `["test.measure"]` (default `[]`). Run `heavy --restartable --kind test.measure -- measure-command` only if
  starting over is safe, including after a partial run. Use a dedicated kind. Heavy refuses CI, build and deploy
  kinds and classes, CI runners, kept or nested scopes and combining the flag with `--first`. It cannot tell
  what an arbitrary script does. Keep builds, deploys, PR tests and anything that changes persistent data out
  of these jobs.
  - Only the leading `--first` waiter can request stops, in its own queue. It counts measured scope use toward
    the slice and adds the job's validated containers for the machine. An unused reservation cannot justify a
    stop. It credits jobs already ending, then marks the fewest jobs that cover both shortfalls, or none if
    they cannot. The mark grants no memory. Admission still waits for the normal checks on fresh readings.
  - Heavy writes the requests together under the queue lock. Each job's own heavy sees its ticket, scope and
    start time, sends TERM, gives the command its normal grace period and cleans up as usual. A command already
    ending finishes its cleanup. Only exact scope labels permit container removal. A process label is for
    accounting only. With a Docker client, heavy always asks it before the new start. If cleanup cannot be
    confirmed, heavy fails instead of starting another copy.
  - After cleanup the same heavy takes a fresh ticket, waits again (including any `--wait` or `--stall` limit)
    and runs the command from the beginning in a new scope. `HEAVY_RESTART_COUNT` is `0` initially, then `1`
    and `2`. After two stops the job runs to completion. An external stop cancels the restart.
  - A waiter killed before publishing the marks stops nothing. Published marks survive the waiter. A stale
    mark cannot target a new run, and a ticket without the opt-in remains protected. An empty queue needs
    no recovery. Update the kit before adding the new key.
- **Passing a waiting job.** A job that does not fit lets later jobs that fit pass until it is reserved.
  Jobs without `--first` or `--next` become reserved after `passLimitSeconds` (10 min on the monotonic clock) or after
  `passLimitJobs` later jobs (10) pass them (#2742). A reservation holds later jobs only while queued jobs run (or are
  about to) whose end would make room for it, by the queue's figures and, for a job the capacity check refused, by
  that check's own: the end of the running queued jobs (each its reservation, or its use when that is more) must
  cover the MB the check found short on its last look (`capShortMb` in its ticket). A job that would not fit even
  with every queued job ended (other programs, such as agents, use the memory) does not hold the queue; later jobs
  keep passing it (#2742: a 7680 MB job the machine's memory held, beside agents, held seven jobs that fitted for
  half an hour). Each waiting heavy counts the later jobs admitted while it waits (`passed` in its ticket: it alone
  writes its ticket); its waiting line, its board entry and `heavy queue` say how often it was passed and when it is
  reserved. Every slice's jobs share the machine's memory: a job that the capacity check or the admit command refused
  and that is reserved is not passed by a job of another slice, nor by a job without `--kind`, while a queued job runs
  in any of the user's slices (#2624; with none running, the capacity rule's first-job floor admits it).
  **In `heavy.capacity.mode` `real` (#2850) a later job that fits now may still pass a reserved one, but only room
  the reserved job could not use anyway.** The ticket sequence fixes which jobs arrived before the reserved
  one, even when they started while it waited. A later job can pass if the reserved job will still fit once those
  earlier running jobs end, even with every passer still running. This must hold for both the queue budget and
  the capacity check. The earlier jobs must cover the shortfall (`capShortMb`) plus any passers admitted since
  that figure (`shortAt`). Only jobs already running at that check count toward the shortfall. No new arrival
  can join the set of earlier jobs, so repeated passes cannot keep extending the wait. Never past `--first`
  or `--next`, past a job larger than the budget, or past one the admit command refused without a figure. While no
  queued job runs,
  later jobs let a job go first that the capacity check or the admit command refused beside the last one, until it is
  refused with none running (a 20 s hold of that check is no such refusal), for 30 s at most.
- **One tiny job per reservation (#2805).** The optional `heavy.queue.tinyPass` setting accepts `"off"` (default),
  `"log"` or `"on"`. Start with a full day on `"log"`. Check `heavy waits --tiny --days 1 --json` before choosing
  `"on"`. There is no automatic switch. Use `"off"` to stop new passes. Existing processes keep their settings.
  - At most one job with a reservation up to 256 MB may pass at a time in this slice. Allow 1,024 MB for it,
    including any learned charge or minimum. Keep every earlier share and class place, and require room for
    every reservation beside that allowance once the running jobs end. Only a known budget shortage can be
    covered, using running jobs in this slice alone. The real capacity check must still admit the job at normal
    pressure and within that allowance. There is no exception for another slice, a custom admit command,
    low swap, mixed ticket versions or modes, `--first`, `--next` or a job that must run alone.
  - The queue issues one credit per ticket and consumes each affected reservation's credit under lock before
    a pass. A missing or damaged credit closes the exception. A crash partway through can lose a credit.
    A fresh queue starts empty. No duration history is needed. A long run keeps its ordinary charge and
    prevents another pass. A change in outside load or a larger actual demand can still affect a later start.
  - Log mode leaves admission unchanged. It uses the last budget refusal for a proposal without issuing a
    speculative capacity check that could set a shared hold. It keeps one proposal outstanding until that
    ticket leaves. The private rotating `tiny-passes.jsonl` records ticket IDs, order, blockers, shares,
    pressure, class settings, starts and ends. The report uses the actual duration at the proposed start.
    `earlierSeconds` sums estimated savings on completed proposals. `possibleDelays` counts reservations whose
    start would overlap without the full allowance left. In on mode it counts reservations still waiting
    alongside the passer after the original running jobs ended. These are warnings, not causal measurements.
    Missing starts, ends or prices count as `unknown`, including a ticket that gave up. Check those and changes
    in pressure before enabling. Update the kit before adding this key because older readers reject it.
- **CI priority (#2673).** A job without `--first` or `--next` counts as CI only when heavy runs in a CI runner's job
  (`GITHUB_ACTIONS=true` and any non-empty `RUNNER_TRACKING_ID`, `GITHUB_RUN_ID` or `RUNNER_NAME`, so wrappers that
  strip `RUNNER_TRACKING_ID` to avoid runner job-end `SIGKILL` still count) **and** its caller is outside every T3
  agent scope (an `app-t3code*` slice or a `t3code-*.scope`: a command an agent runs cannot leave its cgroup by setting
  a variable);
  its ticket then says `origin: ci`. CI can pass an ordinary job even after its pass limit until that job has waited
  `ciFirstSeconds`. At that point its earlier arrival and reservation count against CI too, so steady CI traffic
  cannot keep it waiting forever. The wait log names each job's `origin` (`first`, `next`, `ci` or `other`). Why
  30 min: the waits of the last days were p90 10.5 min, p95 17 min, p99 34 min (all jobs, 2506 admissions); above
  the 10 min pass limit, so an agent's job between 10 and 30 min does not hold CI, and about where only the 1-2 %
  slowest waits are today.
- **Larger than the budget:** such a job runs alone: once it is first, nothing else of the queue runs, the slice
  uses no more than the headroom, and the machine has the whole budget free (MemAvailable - `vmReserveMb`). The
  other checks (pressure, swap, admit command) hold for it too.
- **Waiting** is a poll of the real figures every `pollSeconds` (2 s). heavy prints the reason and the position
  when they change and once a minute, for example
  `heavy: waiting for memory: typecheck needs 3072 MB, room 1108 MB (budget 4608 MB, used 3500, reserved not yet
  used 0, available 9000); position 1 of 2, waited 1m00s`. Without `--wait` it waits until the job fits. After `--wait` seconds — or after `--stall`
  seconds with no improvement in queue position or available room (at least 64 MB above the best room seen, to ignore
  background jitter) — it gives up with exit 76 and the line `heavy: gave up after waiting ...` on stderr (naming
  `stalled` when `--stall` triggered), releases its ticket, and does not run the command. A command that
  exits 76 by itself has no such line: a caller that must tell them apart reads stderr. INT, TERM or HUP while
  waiting end it as they would end the command.
- **The queue's lock is never waited on without an end:** a lock held by a stuck process ends the wait with exit 76
  after `--wait` seconds (at least 5, and 2 h at most, also without `--wait`), and `heavy queue` and saving a peak after 30 s plus `admitTimeoutSeconds`
  when an admit command is set (longer than one admit command can hold the lock). A wait that ends during a try for
  the lock names the refusal of its last look first, then the lock (#3132). A finished job deletes its ticket
  without the lock. INT, TERM and HUP stay blocked while heavy waits in the queue and are taken only between looks,
  never while it holds the lock; once a job is admitted they stay blocked until heavy waits on the command, so one
  that comes in between stops heavy before the command starts, with one line. After a stop signal heavy tries for
  the lock only 2 s (the wait-log line, the peak), so a second Ctrl-C ("stop now") never waits on the queue. The
  admit command is the one thing run under the lock, and `admitTimeoutSeconds` bounds it.
- **Minutes waited:** each admission, give-up and stop is one JSON line in `~/.local/state/heavy/waits.log`
  (what it holds and how long it stays: [The log files](#the-log-files)); `heavy waits` sums it per UTC day (jobs, minutes waited, longest wait, give-ups, minutes per kind). That figure
  decides whether a machine needs more memory.
- **Nested:** a `heavy --kind` inside a heavy command does not queue again: the outer job holds the memory.
- **Limits:** the queue is per user and slice. It does not cap a job at its reservation (a job that grows past it
  is still counted, in `used`). Jobs without `--kind` take no place in it: they wait only for the capacity rule, so
  a steady stream of them can keep a large queued job waiting until it gives up (exit 76). Give such jobs a
  `--kind` when they must wait in order.

### Queue settings

The optional `queue` object in the machine file's `heavy` section; without the file or the key the defaults hold:

```json
{
  "version": 1,
  "heavy": {
    "queue": {
      "headroomMb": 512,
      "vmReserveMb": 1024,
      "pressureFull10": 5,
      "pressureSome60": 10,
      "passLimitSeconds": 600,
      "passLimitJobs": 10,
      "tinyPass": "off",
      "booking": "recent",
      "firstKinds": [],
      "nextKinds": [],
      "restartableKinds": [],
      "ciFirstSeconds": 1800,
      "pollSeconds": 2,
      "budgetMb": 0,
      "swapFreeMinMb": 1024,
      "admitCommand": [],
      "admitTimeoutSeconds": 20,
      "capacityCheck": true,
      "classes": {}
    }
  }
}
```

`budgetMb` 0 means the slice's limit; `swapFreeMinMb` 0 turns the swap check off; `capacityCheck` false: heavy
does not ask the capacity rule before a job starts; `admitCommand` `[]` means none
(else a list of strings; the first is an absolute path to a program, for example
`["/usr/local/bin/my-check", "--need", "{mb}"]`). An unknown key or a bad value is refused (heavy then runs no
queued job; the message names the key). Install the release with the queue before you add the key: an older sweep
refuses it.

**Classes: N jobs of a kind at once.** `classes` lets the machine say how many jobs of a group of kinds run at once
and how much memory each starts with, so a project can drop its own build-slot lock and run its builds as
`heavy --kind <kind> -- <build>`:

```json
"classes": {
  "build": { "kinds": ["gradle", "npm-build"], "maxJobs": 2, "mb": 6144 },
  "e2e": { "kinds": ["browser-test"], "maxJobs": 1 }
}
```

- `kinds` (required): the `--kind` names in the class; a kind is in one class at most. Jobs without `--kind`, and
  kinds in no class, are not counted. A dotted sub-kind (`gradle.app`) is in its longest listed prefix's class
  (`gradle`) unless it is listed itself. So a class's `mb` and `maxJobs` hold for the sub-kinds of its kinds too:
  where sub-kinds ask their own `--mb` (`build.gradle.deploy` below `build.gradle`, a job that only holds a place
  below `gradle`), leave `mb` out (the class then only counts) or list them in a class of their own, one by one
  (`gradle.fork-a` is not below a listed `gradle.fork`: its dotted parts are `gradle` and `fork-a`).
- `maxJobs` (default 0, no count cap): a job of the class starts only while fewer than `maxJobs` jobs of the class
  run or wait ahead of it and fit. Memory still decides too: a class with room left waits when memory is short.
  A waiter whose class is full keeps no room and holds nobody (not even past the pass limit): jobs of other
  classes pass it, and it goes first among its class once a place frees.
- `mb` (default 0, the job's own `--mb`): the start reservation of the class's kinds on this machine, used instead
  of `--mb`. A measured run still raises it, as for any kind.
- No `classes` key, or `{}`: no count cap, the queue works as before. A bad entry (an unknown key, a kind in two
  classes, `maxJobs` not a whole number) is refused in one line naming it, and no queued job runs.
- `heavy queue` prints one line per class (running, waiting, the cap); `--json` has them under `classes`.
- The count comes from the live tickets, so a job that dies, is killed or ends with a reboot frees its place at
  the next look, and a rerun counts again from what runs now. Lowering `maxJobs` stops nothing that runs: new jobs
  of the class wait until fewer run. A garbled ticket counts in no class (its memory still counts).

### Used memory of a cgroup (#2732)

Every place that reads how much of a cgroup's memory is in use (the container root and a box's limits in the shared
reader `capacityReadings.ts` / `lib/capacity_readings.py`, the user-slice and manager caps of `heavy facts`, the
queue's slice, job scopes and containers, the measured need) reads it one way, `cgroup_held` (`cgroupHeldBytes`):
`memory.current` less what the kernel can take back:

- all of the clean file cache: `inactive_file` and `active_file` less what is mapped, dirty or being written back
  (that file cache is never free);
- all of `slab_reclaimable` (dentries and inodes).

That is how the kernel's own MemAvailable counts the machine (#2773): it holds back only min(half, the low
watermark) of page cache and of reclaimable slab, tens of MB (83 MB on a 16 GB machine), which the capacity rule's
margin covers. A cgroup's cache is taken back when the cgroup reaches its own memory.high or memory.max, so a
user slice with a cap fills with it while the machine is calm. #2732 counted half of the active cache and half of
the slab as used ("the kernel keeps up to half back", a misreading of that min): a user slice of 9216 MB with
3.4 GB of slab, most of it left by ended agents, read 2 GB fuller than the kernel has it, and its jobs waited 40
minutes while the machine had 12 GB available. Before #2732 the caps counted only `inactive_file` as free.

Old or missing state: a `memory.stat` without one of `active_file`, `file_mapped`, `file_dirty`, `file_writeback`
counts the active cache as held, one without `slab_reclaimable` (older kernels, cgroup v1) the slab: the reading of
before, never more room. No `inactive_file` line or no `memory.current`: the use is unknown (busy in `heavy facts`;
all of `memory.current` is held in the queue).

### Every user's waiting jobs (#2732)

Each user's queue folder is closed to others, so `heavy queue` of one user said "no queued jobs" while another
user's jobs had waited half an hour. A waiting heavy also puts its job on a board every user reads,
`/run/heavy-waiting/` (heavy-install makes it: root's, sticky, mode 1777, so each user can put and remove only its
own entries; `/etc/tmpfiles.d/heavy.conf` makes it again at each boot): one file `<uid>-<pid>.json` with the kind,
MB, since when and the reason it waits (never its command line), how often later jobs passed it and why it is
reserved (#2742: `passed`, `reserved`; an entry of an older kit has neither), renewed with each waiting line and
removed when it is admitted, gives up or stops. `heavy queue` lists other users' entries (`other users' waiting
jobs: N`, each with user, kind, MB, age and reason; `--json`: `others`). An entry counts only when it is a plain
file of the user its name says and that user's process of its pid still runs and started before the entry was
last written (a pid used again later is not it); one of a process that is gone is skipped, and its own user's next
waiting heavy or `heavy queue` removes it (a waiter killed with -9 cannot remove its own; the board is empty after a
boot). No board (an older install):
nothing is put, and `heavy queue` says other users' waiting jobs cannot be seen. A job waits on two limits, and its
waiting line names the one that holds it: `held by heavy.slice budget` (the queue's own slice) or `held by the
machine's available memory`, and in the capacity rule's reason `held by the memory cap of <user slice>` or the
machine's (above). Jobs without `--kind` (they wait for the capacity rule alone, with no ticket) are not on the
board.

### A job's containers count as its use (#2698)

Docker starts a container in a cgroup of its own (rootless Docker's `user.slice/docker-<id>.scope` under the
user's manager, rootful Docker's `system.slice/docker-<id>.scope`), never in the job's scope. Its memory is gone
from the machine's available memory at once, while the job's scope uses a few MB: the job's whole reservation
counted as "reserved, not yet used" on top, so its memory was counted twice and other jobs waited for room that was
there (one measured job: 3072 MB reserved, 11 MB shown in use, its container 1.67 GiB).

A container labelled with the job's scope counts toward the job's memory use. For `heavy docker-label --owner-pid`,
heavy also counts the container while the labelled process is in the job's scope or a child cgroup. The user and
process start time must match. Only a scope label lets heavy remove a container when the job ends.
While the command runs, its heavy looks up the cgroups of those that run every 10 s, once the scope is noted as
labelled (a run that labelled nothing never asks Docker), and notes them in
`/run/user/<uid>/heavy-queue/<slice>/c-<scope>.json`. The queue (owed, `heavy queue`'s `using N MB (M in its
containers)`), the capacity rule (the job's demand in `heavy facts`) and the job's peak count their memory as the
job's. Label every container a job starts:

```
docker run -d --label "$(heavy docker-label)" mariadb:11
```

**heavy labels a `docker run --rm` it runs itself** (#2707): when heavy's command is itself `docker [global
options] [container] run --rm ...` in the foreground (also a nested `heavy docker run --rm ...` inside another heavy
job: the outer job's label), heavy puts `--label fork-kit.heavy.owner=<its scope>` just after `run`, never among the
image's own arguments, and notes the scope as `heavy docker-label` does; the caller changes nothing. Only such a
container lives exactly as long as the command, so only it is labelled: heavy removes a labelled container when its
command ends, and `-d`, `docker create` or a run without `--rm` (kept stopped for `docker logs` or `docker cp`) would
lose their container. A command that already labels its container (`--label`/`-l` with heavy's key, or a
`--label-file`, which heavy cannot read) and one heavy cannot read (an option it does not know) are left as written.
Containers started any other way (a script, a test, a compose file: `docker compose up` has no label option, and
`compose run` cannot label the services it starts) still need the label from their caller.

| Case                                                                 | What happens                                                                                                    |
| -------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| a container without the label, or with another scope's               | not the job's: counted as before (its memory in the machine's reading, the job owes all)                        |
| a job without containers                                             | no note, no Docker call (one stopped to start again: a check before the new start)                              |
| a container that outlives its job (`HEAVY_KEEP=1`, a failed removal) | the job's note goes when it ends: the container's memory is in the machine's reading only, counted once         |
| a `--hold` job's containers named with `--containers` (below)        | what those started since use comes off the hold; they run on when it ends, heavy never removes them             |
| `heavy docker run --rm`, its docker CLI killed (container runs on)   | labelled by heavy: removed when the job ends, or by heavy's guard after a `kill -9` of heavy                    |
| `HEAVY_KEEP=1 heavy docker run --rm ...`; Docker missing for heavy   | not labelled by heavy (a kept scope's containers are not the job's; no Docker: nothing to count)                |
| Docker missing, stopped or slow (5 s per call)                       | only previously seen scope labels keep their credit until the next successful lookup                            |
| the container's pid ended and was reused                             | only a cgroup that names the container's id counts: nothing credited                                            |
| a noted cgroup that is the job's scope, part of it or above it       | not counted again                                                                                               |
| containers already running when this version is installed            | a job started by the older heavy writes no note: counted twice until it ends, as before                         |
| an install stopped half-way, or an older heavy beside this one       | an older reader ignores the notes (counted twice, the safe side); a note is written whole by rename             |
| heavy killed with `-9`                                               | the note stays while the job's processes hold its ticket; the next note written drops notes whose heavy is gone |
| a run with containers and a step                                     | its peak includes them; it never lowers its step (no high-water mark covers them)                               |

### The queue runs again, stops half-way, or meets old or empty state

- **A waiter or a job dies** (any way, `kill -9` too): each job holds an exclusive `flock` on its own ticket file
  in `/run/user/<uid>/heavy-queue/<slice>/` for its whole life. The kernel drops the lock with the process; the next
  look (under the queue's lock) deletes tickets nobody holds. Nothing can stay reserved for a process that is gone.
- **Runs again:** a new ticket gets the next place after the live ones; a finished job deletes its ticket.
- **Reboot / empty state:** `/run/user/<uid>` is empty after a reboot; the folder is made again (mode 700, refused
  when it is not the user's own). A missing wait log or peak history starts empty.
- **Old or garbled state:** a live ticket that cannot be read (garbled, or another version's) counts as admitted at
  3072 MB, with a note in `heavy queue`. A broken `peaks.json` starts a new history; one written by a newer heavy is
  neither used nor changed. Links and other files in the folder are not followed. A `peaks.json` without steps (an
  older heavy's, which also drops them when it writes the file) or with a garbled step: those steps get their
  kind's value again until they run once more, the safe side (never less than before steps were learned).
- **A step's charge in the capacity rule (#2650) across an install:** a ticket written by an older heavy has no
  step, and an older heavy asks without `--step`: both are charged their kind's value, as before, until they end.
  A job queued or running across the install keeps the step in its ticket, so the new `heavy facts` charges it its
  step as soon as it reads it. A half-written `peaks.json` is a broken one (above): every job is charged its kind's
  value.
- **The kit is replaced while jobs wait (#2886):** a waiting heavy keeps the code it started with, but each look
  asks the `heavy facts` of the kit `current` names at that moment (none, or one without `bin/heavy`: its own), so
  it keeps its ticket and its place through any number of installs, and a machine-file key the new kit added is
  read by a kit that knows it. Before #2886 a waiter asked its own kit, which refused the new key at every look.
  Waiters started by a kit from before #2886 still do, until they end. After a rollback, a newer waiter asks the
  older `heavy facts`, which may refuse an option it does not know: an error, as below.
- **The capacity check gives an error instead of an answer** (no answer in time, a crash, an unknown machine-file
  key): never a start, and the job holds nobody: no pass limit or `--first` reservation while it does, so jobs that
  fit start beside it. Its ticket keeps the error; `heavy queue` shows it under the job, `heavy facts` in its notes
  and `heavy --self-check` as a problem. Each also names a waiter whose heavy runs another kit than the one
  installed (a ticket of a kit from before #2886 names no kit: an older one).
- **A step stops half-way:** a run heavy stopped, or one that failed, only ever raises its step; only a run that
  exited 0 can lower it, so a step timeout or a Ctrl-C a few seconds in never teaches a small peak. When heavy
  stops a command that is still running, it writes the peak before it stops the scope, so a heavy that is killed
  during the stop (a CI runner's KILL a few seconds after its TERM) still leaves the run that raises its step.
- **Two callers at the same instant:** taking a place and every admission happen under one `flock` on the queue's
  `lock` file, so two callers always get two places, in order. `peaks.json` is one file per user for every slice:
  a run's peak is written under the queue's lock and the `peaks.lock` next to the file, so two jobs of two slices
  that end together keep both records when both run this kit or a newer one. An older kit in another slice takes
  neither lock: a write that overlaps one of its writes can lose one record, and its own rewrite drops every step.
  Either way the result lands on the kind's value, the safe side.
- **heavy itself is killed** (`kill -9`) after its job was admitted: the command inherits the ticket's lock, so the
  job keeps its reservation until the processes it started are gone, which heavy's guard sees to at once. (Those
  processes have one more open file than before: the ticket; the guard holds none.)
- **Stops half-way through a write:** `peaks.json` is written to `<file>.<pid>.tmp` and renamed;
  a failed write removes its temporary file, and the next writer removes ones whose process is gone.
- **The admit command's program is missing** (removed or not yet installed): settings still load, `heavy queue`
  works and marks it, and jobs the queue's own rule holds keep waiting. A job that reaches the admit command stops
  with exit 1 and a line naming the program, and does not run: without its check it must not start, and waiting
  `--wait` for a program that may never come back would hide the fault. Fix the program or remove the setting.
- **The capacity rule gives no answer** (`heavy facts` broken, slow, or the machine file broken): not free, so
  the job waits and gives up after `--wait` with exit 76, the reason in the last waiting line. Never a start on a
  missing answer. A kit or machine on which it can never answer free (the rule not installed, a broken machine
  file, the Basic tier from the machine's cgroups: no cgroup v2, neither a user manager nor `user.slice`, or a heavy
  slice that cannot be listed) refuses at once with exit 1 and a line saying why, instead of waiting `--wait` for
  nothing.
- **A live ticket that cannot be read** names no scope, so its job's scope is counted again as a job without
  `--kind`: counted twice, the safe side.
- **The admit command hangs, or its leftover holds its output:** not now after `admitTimeoutSeconds` (or 1 s after
  it exited); its process group is killed and the job asks again on the next look.
- **One leaky run of a kind:** its peak counts (failed runs too), but the learned value is capped at the budget
  minus `vmReserveMb`, so the kind is still admitted while other jobs use the slice.

## Measured need and the capacity front

Before an agent starts a build, a test run or a server it asks the machine's capacity check whether there is room
(`<check> 1536 && start`). The number it asks for was a guess per kind of job. `heavy --measure` writes down what
each run really used, and `heavy capacity` turns a kind name into an amount from those runs. The rule is to fail
toward asking for more: the amount never goes below the kind's floor (by default its old fixed number), and big
runs, stopped ones included, always count.

**Recording.** `heavy --measure <kind> <command>` (and `heavy --kind <kind> ...`, which queues; `--measure` there
names another kind for the record) looks at the job's scope every second while it runs (every 0.2 s until the
scope is seen). Each look reads `memory.current`, `memory.peak` (the kernel's high-water mark since the scope
began) and `used` (what the queue counts, including swap, after subtracting reclaimable cache and slab using
`memory.stat`). The job's **need** is at least the highest `used`. The first time heavy sees a new high, it also
counts `used + max(0, memory.peak - memory.current)` at that look. If a later look sees the same high and less
cache, the drop adds nothing. With no matching sample, heavy keeps the full new high. When the command ends one
line is appended to `~/.local/state/heavy/measured.jsonl` (the home folder comes from the password database, not
`$HOME`; `HEAVY_STATE_DIR` names another absolute folder for `--measure`, for tests):

```
{"at":"2026-11-21T10:00:00Z","code":0,"end":"exited","kind":"node-tests","needMb":1180,"peakMb":1210,"seconds":84.2,"usedMb":930,"v":1}
```

`end` is `exited` (the command ended by itself) or `stopped` (heavy was signalled and stopped it); `code` is the
command's exit code (negative: the signal it died of; `null` when heavy stopped a command that was still running,
since the record is written before the scope stop), so fast failures can be told apart later. A nested heavy and
`HEAVY_KEEP=1` record nothing. A failed write is one `heavy:` line on stderr, never a failed job. The fields that
name and explain the job are in [The log files](#the-log-files).

**Job soft limits (#2850).** `heavy.queue.softLimit` defaults to `"shadow"`. Each measured job writes
`softLimit` in its normal row with the mode, group, number of earlier qualifying runs, `limitMb`, `over` and
`overMb`. Compare the scope's own `needMb` with that limit. A tie is zero over. Unknowns are null. A job that
ends before a single sample logs the unknown result on stderr and adds no unusable row to the history.

The limit is the nearest-rank 95th percentile of the same kind and group in the recent measured history plus
150 MB for file cache. Five successful exits with a measured need are required. The first success of each
kind in a Git checkout trains the first-run group across checkouts. Later starts there use the repeat group.
A hash of the Git directory path, device and inode identifies a checkout without logging the path. Outside
Git there is a separate untracked group. Missing or rotated-out evidence of a prior success means first run
again. Old rows lack a checkout group and may count evicted cache in need. They do not train these limits.

Only `"real"` passes `MemoryHigh` when systemd creates the command's own transient scope. The delegated
service without a user manager stays in shadow. Each active limiter checks its own scope every second.
After a high event and 50 ms of cumulative full memory stall it lifts the limit for the rest of the run.
Unreadable counters after two seconds also lift it. A failed runtime change gets a one-second timeout and
another try at the next sample. The log includes high events, stall time, lift reason, time and failed attempts
where applicable. A reload retains the unit property. Changing kits or settings leaves running scopes with
their original monitor until exit. The guard still cleans up if heavy dies. No hard limit, signal, freeze or
change to job reservations is part of this trial. **Agents and containers outside the scope are not limited.**

**What the need can miss** (the margin is the only cover for these):

- growth after the last look: the scope's files fail with `ENODEV` as soon as its last process ends, so up to one
  second at the very end of a job;
- a spike between looks below an earlier high that included cache. The kernel reports only the lifetime high.
  Likewise, cache that grows and drops between looks can look like a spike if it sets a new high.
- a spike followed by growth of droppable file cache before the next look: the need subtracts the cache held at
  that look, so it is short of the spike by the cache that grew after it (`memory.peak` counts anon memory and
  file cache together; the kernel keeps no peak of anon memory alone);
- on a kernel without `memory.peak` (before 5.19), any spike shorter than one second (the need is then `used`);
- memory outside the scope: the agent that runs the command, and anything the command starts outside heavy.

`"measure": "used"` uses the sampled `used` alone (misses every spike shorter than a second), `"measure": "peak"`
the kernel's peak (never misses a spike while the scope lives, but counts file cache too, so an IO-heavy job's
peak grows towards the slice limit).

**The capacity front.** `heavy capacity --kinds FILE --check PROGRAM [--] [<kind> | <MB>] [args...]` runs the
check `PROGRAM` (absolute path) with the caller's arguments, except that a first argument that is a kind becomes
its amount in MB:

- **none, an empty one, or a whole number:** the check gets the same arguments (an empty one stays empty, so a
  check's own default still applies), and the kinds file is not even read;
- **a kind of the kinds file:** its amount (below), then the other arguments;
- **any other word:** nothing runs, exit 2 (a typo must not reach a check that would read it as 0).

The amount of a kind:

1. its runs: the last `recentRuns` (at most 1000) records of the kind, **stopped runs too** (a run that was stopped,
   often for growing, needed at least what it had);
2. the **highest** figure of those runs, plus `marginPercent`, rounded up to `roundMb` (the highest, not a
   percentile: two big runs among 48 small ones are the ones the check must leave room for);
3. never below the kind's **floor** `minMb` (default: its `fallbackMb`), and never below its `fallbackMb` while it
   has fewer than `minRuns` runs (no runs: the `fallbackMb`);
4. at most the kind's `maxMb` (default twice its `fallbackMb`), so one runaway run cannot block a kind for good.

So by default a kind's amount only ever rises above its old fixed number; a project that trusts its measurements
lowers a kind's floor on purpose (`"minMb": 2048`), and a few tiny or mis-tagged runs still cannot pull it below that.

**Agent kinds.** When the ask starts an agent (a writer that will run `npm test`), the measured command is not
everything that starts: the agent itself (a few hundred MB, outside heavy) is never in a scope. Mark such a kind
`"agent": true`; its floor is then its `fallbackMb` and cannot be set lower (the kinds file is refused), because no
run can show that the agent needs less. Its measured runs only raise it. A kind that nothing runs under heavy (a
read-only reviewer) is `"measured": false`: it always gets its `fallbackMb`, and `--show` says so.

The front reads the history of the user that runs it, or the folder `--state-dir DIR` names; it never reads
`HEAVY_STATE_DIR`, so a test setting that leaks into an agent's shell cannot size real starts. The check runs with
`HEAVY_CAPACITY_KIND` (the kind, or empty) and `HEAVY_CAPACITY_FRONT=1`; its stdout and exit code are heavy's. A
check that calls the front again (`HEAVY_CAPACITY_FRONT=1` already set) is refused, exit 2.
`heavy capacity --kinds FILE --show [--json] [<kind>...]` prints each kind's amount and how it was reached.

**Two histories, two questions.** The queue's `peaks.json` (above) decides when a queued job starts inside
heavy.slice; `measured.jsonl` decides what the capacity check is asked before an agent starts something. Neither
reads the other, so the same kind name can have two figures: the queue's for its reservation, the front's for the
check. Nothing picks one over the other.

**The kinds file** is the project's, not the kit's: its own file, or the `"capacity"` object of a larger project
config. Example ([capacity-kinds.example.json](capacity-kinds.example.json)):

```json
{
  "version": 1,
  "marginPercent": 20,
  "minRuns": 5,
  "recentRuns": 50,
  "roundMb": 128,
  "measure": "need",
  "kinds": {
    "review": { "fallbackMb": 1024, "agent": true, "measured": false },
    "node-tests": { "fallbackMb": 1536, "agent": true },
    "gradle-build": { "fallbackMb": 3072, "minMb": 2048, "maxMb": 6144 }
  }
}
```

Only `version` and `kinds` (each with `fallbackMb`) are required; the other values are the defaults shown. An
unknown key, a wrong type or a value out of range refuses the file (exit 2 for a kind; a plain number still works).

**Switching a machine to it** (owner): see the pull request that added this section for paste-ready steps. In
short: install, write the kinds file, put a front script between the agents' capacity command and the check, and
only then let agents ask by kind. **Going back is the other order:** first agents ask with numbers again, then the
front goes. A check reached without the front gets a word: a `sh`/`dash` check aborts on it (fails closed, every
start waits), a `bash` check reads it as 0 (fails open). A check should therefore refuse a first argument that is
not a whole number itself, for example as its first line:

```sh
case "${1-}" in *[!0-9]*) echo "NOT OK: '$1' is not a number of MB (a kind needs the capacity front)" >&2; exit 2 ;; esac
```

### The history runs again, stops half-way, or meets old or empty state

- **First run, no history:** every kind gets its `fallbackMb` until it has `minRuns` measured runs.
- **Missing or unreadable history** (gone, a folder or a link in its place, no permission): missing is the first
  run; unreadable is not trusted, and every kind gets its `fallbackMb`. Never 0.
- **Corrupt history:** a line that is not a record of this version is skipped. More than one such line and more
  than 1 in 10: the whole history is not trusted (fallback for every kind) until rotation drops the bad lines.
- **Two writers at once:** each record is one `write` of one line to a file opened with `O_APPEND`, so lines of
  jobs that end at the same instant never mix and none is lost, also while the file gets a new name.
- **A writer cut off half-way** (a line with no newline): the next writer starts on a new line, so only the cut
  line is lost.
- **A job killed before it records** (heavy killed with -9): no line, and the history is as before; the guard
  still stops the scope. A job stopped by a signal to heavy is recorded as `stopped` and counts.
- **Runs again forever:** rows go by age ([The log files](#the-log-files)). A reader takes the newest pieces that
  hold 2,000 lines, at most the last MiB of each, so 60 days of rows cost a start nothing.
- **A read during a rotation:** the reader opens the current file, then the older ones, then checks the current
  name is still the file it opened; if a rotation came in between it reads again (at most 5 times, then the
  history is not trusted: fallback), so it never sees one file twice or misses one.

## The log files

In `~/.local/state/heavy/`, one JSON object per line (`lib/heavy_history.py`):

| File                     | Stays at least | A row                                                |
| ------------------------ | -------------- | ---------------------------------------------------- |
| `measured.jsonl`         | 60 days        | one run of a `--kind` or `--measure` job             |
| `waits.log`              | 60 days        | one admission, give-up or stop of a `--kind` job     |
| `agent-growth.jsonl`     | 30 days        | the agents above their usual use, at most every 15 s |
| `growth-decisions.jsonl` | 14 days        | the capacity rule's two answers to one start check   |
| `tiny-passes.jsonl`      | 14 days        | the tiny pass trial                                  |
| `capacity-shadow.jsonl`  | 14 days        | both capacity modes' answers to one job              |

**How long.** A full file gets a new name with the time of its last row (`measured.jsonl.20261226T085801Z`; the
newest one is also `measured.jsonl.1`, one file with two names, for readers that know only that). It goes once that
last row is too old. No row is rewritten and no size drops one, with one exception: a guard for the disk (256 MiB
of old pieces per log, 512 MiB for the 14 day ones; 60 days of the first two are 10 to 25 MB each). When it takes
a piece early it first writes that down in `history-dropped.jsonl`. `heavy waits` then prints a `WARNING`, and
`heavy waits --json` has it under `history.dropped`, beside each log's size and how far back it goes. Where it
cannot be written down, nothing is dropped.

**Joining.** `id` is one heavy call: the same in its `waits.log` row and its `measured.jsonl` row. A job that gave way
and started again (`--restartable`) keeps it, with `attempt` 1, 2 on the later rows and `gaveWay` on the run that was
ended. A call that gave up or was stopped while it waited has its wait row only.

**What a row holds.** No command line, argument, environment value or path, only these names:

- wait rows: `refused`, for each reason the looks that ended with it and the seconds it held the job:
  `memory`, `queue` (its place: jobs ahead of it take or keep the room), `pressure` (memory pressure), `cpu` (the CPU
  brake), `cores` (the sum of the jobs' cores), `class`, `count` (the ceiling), `hold` (a NOT OK of the last 20 s),
  `command` (the admit command), `lock` and `unknown`. `lastRefusal` is there when it never got in.
- measured rows: `job` (the program's name), `step`, `project` (the repository's name, from its origin remote) and
  `commit` (HEAD of the folder heavy was called in; it does not show uncommitted changes), `cpuS` (processor
  seconds of the job without its containers), `peakAtS` (seconds until it first held 95 % of the most it ever held),
  `endMb` (what it held at the last look before its end), and, when containers it labelled were seen, `containersMb`
  (the most they held together) and `mostMb` (the most of both together). No `containersMb` says that none was seen,
  not that there was none: a container without the label cannot be told from anyone else's.

A field that is not known is left out. Rows of older kits have none of these.

## Leftover sweep

heavy cleans up after its own command, also when it is killed (its guard, above). Some things still escape: a scope
whose heavy and guard were both killed, test runs started without heavy, and Docker containers without the owner
label (the Docker daemon starts them, so they are never in heavy's scope). `heavy sweep` finds them. A user timer
(`heavy-sweep.timer`, installed with `--sweep-timer`) runs it every 5 minutes for each user who enables it. It only
ever looks at the processes and containers of the user it runs as.

It finds:

1. **Processes whose owner is gone:** reparented to the user manager (or pid 1), not the main or control process
   of a unit, not in a `knownUnits` unit, not in a live heavy scope, older than `minAgeSeconds`, and busy (over
   `busyCpuPercent` in a one-second sample) or long-lived (older than `longLivedSeconds`). One whose **own
   command** matches a `testPatterns` entry is **stopped**, with what it started in its own unit (TERM, then KILL
   after 5 seconds). All others are **only reported**. A command line matching `ignorePatterns` is left out
   altogether.

   The own command is the program and, for an interpreter (python, node, java, a shell, ...), its script, module,
   jar or `-c` text; for a wrapper that runs one command (`timeout`, `env`, `nohup`, `xvfb-run`, ...), the wrapper
   plus that command's own part. Other arguments are never matched: `claude -p "run pytest"` or `vim a.test.py` is
   not test-shaped, `python3 -m pytest -x` and `bash run.test.sh` are, and a Gradle test worker is matched by its
   main class (`GradleWorkerMain`), not by `gradle`.

   Never stopped, whatever their command line: a session leader or terminal multiplexer (tmux, screen, sshd,
   zellij, a login shell `-bash`, an interactive shell with no script; it can host other sessions), and a heavy
   whose scope is live (heavy itself detached with `nohup heavy ... &` or `setsid`, at any age). When a stopped
   process started one of these, or a process in another unit, that one is left alone with everything below it.

   **A busy test detached without heavy** (`nohup python3 -m pytest &`, `setsid ./run.test.sh`) is stopped once
   it is older than `minAgeSeconds` (10 minutes by default) and stopping is on. Run long tests under heavy, or
   in a unit listed in `knownUnits`.

2. **Heavy scopes whose heavy is gone:** stopped as a whole (as heavy itself would have done). A scope kept with
   `HEAVY_KEEP=1` is never stopped; its busy or long-lived processes are reported. heavy names kept scopes
   `heavy-keep-<name>-<random>.scope` and all others never so (a command named `keep` gets `heavy-keep_-...`).
   A scope that holds a session leader or multiplexer (`heavy tmux`) is only reported.
3. **Empty heavy scopes** (a heavy killed while it started): stopped. One that holds only another user's
   processes is only reported.
4. **Docker containers** with the owner label (below) of this user whose owner is gone: **removed** with their
   anonymous volumes (`docker rm -f -v <full id>`; never a short id, which Docker would first read as a name).
   A container labelled under a kept scope (`HEAVY_KEEP=1 heavy ./db-up.sh`, which exits and leaves the scope
   empty) is **only reported**: remove it by hand when done. Running containers without the label are **only
   reported**, never touched, unless their name matches `knownContainers`.
5. **A pnpm store left in memory:** `.pnpm-store` at the root of a tmpfs (`/dev/shm/.pnpm-store`, which an install
   in a worktree there leaves behind when the worktree is removed; heavy now points pnpm at its store on disk, above)
   that is this user's is **removed** when none of the user's processes has a file or folder in it (open files,
   working folder, mapped files: what `lsof` shows) and none runs pnpm on that tmpfs (pnpm opens store files one at
   a time); just before the delete it looks again. One in use is **only reported**; another user's, or a link, is
   left alone. A delete stopped half-way leaves part of the store, which the next sweep removes; pnpm refetches what
   a store lacks.

   **A pnpm store on disk** at the root of a local filesystem (pnpm puts one there for a checkout on a filesystem
   other than its usual store's, such as a disk image of worktrees) is **pruned** (`pnpm store prune`, which keeps
   every file a checkout still links) when at least `storePruneMiB` of it is linked by no checkout, under the same
   in-use rule. Pruning never removes the store: it is what lets the next checkout there hard-link instead of copy.
   pnpm links only within one mount point, even across bind mounts of the same filesystem, so a checkout reached
   through a bind mount gets its own store at that mount's root; each is pruned on its own. An install that starts
   during a prune can miss a file; running it again fetches it.

Before every signal it checks that the pid still belongs to the same process (start time and user, through a
pidfd), so a reused pid is never hit. It never touches itself or the processes that started it.

It also removes the old notes of `heavy docker-label` (above) whose scope is gone, which heavy and its guard both
killed with -9, or a kept scope that ended, leave behind (in `~/.local/state/heavy/labelled/` they would stay for
good): only an empty file named like a heavy scope that systemd did not list when the sweep began, and that was
already `minAgeSeconds` old then, in a folder heavy itself would use (`labelled/`, `heavy/` and the base each a
real folder of the user's that no one else can write). A live run's note stays.

Each sweep appends to `<report>/sweep.log` (rotated at 1 MiB) and writes a short `<report>/last-report.txt`.
The report folder must be a folder of the sweep's user that no group or other user can write (not a link); else
the sweep refuses. The log, the report and the journal show only a process's own command (above), with the
number of other arguments, and mask anything that looks like a secret (`--token=***`, `PASSWORD=***`, a URL's
password, `ghp_...`-shaped words). Inline code (`sh -c`, `fish --command`, `python3 -c`, `node -e`, `perl`/`ruby -e`,
`php -r`/`-B`/`-R`, and bundled forms such as `bash -lc`, `sh -ec`, `python3 -uc`, `node -pe`, `perl -lne`, `perl -Fx -lane`,
`perl -0777ne`, also behind `timeout`, `stdbuf` or `env -S`) shows only its length (`python3 -c [39 chars]`). For a
shell, whose first word is a program, it also shows that word when it looks like a program name and the code has more
than one word (`bash -lc [mysql ... 35 chars]`). A short password in it (`-phunter2`, `-u admin:hunter2`, code that
is one word) is never shown, and fish's `-C` code is left out with the other arguments. A command line that nests
wrappers or `env -S` more than 8 deep is not read: it shows only its program and is only reported. Container names, images and
bad labels are cut to 60 characters and masked the same way:

```
heavy sweep 2026-01-01T12:00:00Z, stopping: 2 processes stopped, 1 containers removed, 1 reported
  stopped: pid 4012 python3 (25m old, cpu 97%, unit app.service): python3 -m pytest (+1 args) (+1 it started); busy; test-shaped ('pytest')
  removed: container 3f2a9c1b7d4e test-db (mariadb:11, 3h10m old, running); owner pid 3990 is gone
  report only: pid 5120 java (3h0m old, cpu 140%, unit app.service): java -jar server.jar; busy and long-lived; not test-shaped
```

**Look only: `heavy leftovers`.** Names everything above that is older than a limit, each with its owner and
age, and stops, removes and writes nothing (no log, no report, no lock), so a capacity check or a person can run it
before a heavy job, as often as wanted:

```
$ heavy leftovers --older-than 1h
heavy leftovers 2026-01-01T12:00:00Z: 2 older than 1h0m, look only, default rules (no heavy.sweep settings)
  would stop heavy-pytest-0a1b2c3d.scope (3h0m old): its heavy is gone; 2 processes
  report only: container 3f2a9c1b7d4e old-db (mariadb:11, 1d5h old, running); no owner label
```

`--older-than` takes seconds or `30m`, `2h`, `1d`; the default is `minAgeSeconds`. One limit for all: an idle
leftover is named as soon as it is older than the limit (the sweep waits for `longLivedSeconds` before it counts
an idle one). The owner is the unit a process runs in, the heavy scope itself, or a container's owner label (`no
label` for one without). `would stop` and `would remove` say what a sweep with stopping on would do; the rest is
only reported. It works without the `heavy.sweep` settings (the defaults, which have no `testPatterns`) and
refuses a broken machine file like the sweep. `--json` gives `{"v": 1, "olderThanSeconds", "defaults", "items":
[{"kind", "action", "owner", "ageSeconds", "why", ...}], "notes"}` (an empty scope has `"ageSeconds": null`).

**Dry run first.** Until the owner sets `"stop": true`, a sweep stops and removes nothing and says what it would
do (`would stop`, `would remove`). `heavy sweep --dry-run` does the same whatever the setting. Read a few reports,
add what is yours to `knownUnits`, `knownContainers` or `ignorePatterns`, then turn stopping on.

### Sweep settings

The sweep reads the `heavy` section of the machine file (`/etc/fork-kit/machine.json`, see
[common/README.md](../common/README.md)), key `sweep`. No file, no `heavy` or `sweep` section, an unknown key, a
wrong type or a newer `version`: the sweep checks and stops nothing, prints why, and exits 1. An empty `sweep`
object uses the defaults below (a dry run that reports).

| Key                | Default                      | What                                                              |
| ------------------ | ---------------------------- | ----------------------------------------------------------------- |
| `stop`             | `false`                      | `true`: stop and remove; `false`: dry run                         |
| `minAgeSeconds`    | `600`                        | younger processes, scopes and containers are left alone (>= 60)   |
| `longLivedSeconds` | `7200`                       | older than this counts as long-lived (>= 60)                      |
| `busyCpuPercent`   | `20`                         | more CPU than this (100 = one core) counts as busy                |
| `report`           | `~/.local/state/heavy-sweep` | folder for `sweep.log`, `last-report.txt` and the lock            |
| `knownUnits`       | `[]`                         | unit name globs whose processes are never touched                 |
| `knownContainers`  | `[]`                         | container name globs never touched or reported                    |
| `testPatterns`     | `[]`                         | regular expressions; a match on the own command = test-shaped     |
| `ignorePatterns`   | tmux, screen, login shells   | regular expressions on the whole command line; a match = left out |
| `storePruneMiB`    | `1024`                       | prune a pnpm store on disk once this much of it is unlinked       |

The default `ignorePatterns` are `^(tmux|screen|SCREEN)( |:|$)` and `^-` (a login shell). The code never stops a
session leader or multiplexer anyway; the patterns also keep them out of the report. A list of your own replaces
the default, so keep these two in it.

### Owner label for test containers

A test that starts a Docker container labels it with its owner, so the sweep can remove the container once the
owner is gone (and leaves it alone while the owner runs):

```
docker run -d --label "$(heavy docker-label)" mariadb:11
```

`heavy docker-label` prints `fork-kit.heavy.owner=<owner>`; `--value` prints only the value (for an API such as
Testcontainers' `withLabel("fork-kit.heavy.owner", value)`). The owner is the heavy scope when the test runs
under heavy (heavy passes the scope name to the command as `HEAVY_SCOPE`), else the calling process with its
start time. The scope is the one `heavy docker-label` runs in (its own cgroup): a process that left heavy's scope
(`systemd-run --scope` from inside the command) still has `HEAVY_SCOPE` but gets the process owner, since heavy
would remove its container when the scope ends (or is refused under a shell, which exits at once: pass
`--owner-pid`, below); `HEAVY_SCOPE` counts only when the cgroup cannot be read. A
container whose label names another user is never touched. Under heavy, heavy itself removes
the container when its command ends or heavy is killed (above); the sweep is for a label with an owner pid and for
a scope whose heavy and guard are both gone.

**Setup scripts outside heavy.** The owner must be the process that lives as long as the container is in use:
the test, not a setup script, Makefile line or `npm` script that starts the container and exits (the sweep
would then remove it under the running test). So outside heavy, `heavy docker-label` refuses (exit 1) when its
caller is a shell or a script runner (`sh`, `bash`, `make`, `env`, `npm`, ...), and prints nothing: `--label ""`
then makes `docker run` fail, so no container starts without an owner (with `--value`, check the exit code: an
empty label value is accepted by Docker, and the sweep only reports such a container, and only while it runs). A
setup script names the test process with `--owner-pid PID` (`--pid` is the same), for example a script the test
runs as its child:

```
docker run -d --label "$(heavy docker-label --owner-pid "$PPID")" mariadb:11
```

`--owner-pid` refuses a process of another user (the sweep sees only its own user's processes and would count
the owner as gone).

### The sweep runs again, stops half-way, or meets old or empty state

| Case                                                                       | What happens                                                                  |
| -------------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| two sweeps at once                                                         | the second finds the lock held, says so, does nothing, exits 0                |
| a sweep killed half-way                                                    | what it did is in the log; the next sweep finds the rest and finishes         |
| a pid reused before the stop                                               | the start time differs: not signalled, reported as reused                     |
| a container already gone                                                   | reported as already gone, not a problem                                       |
| no Docker, or the daemon down                                              | a note in the report; processes are still swept                               |
| `heavy leftovers` with no machine file, no section or no `sweep` key       | the defaults; it only looks                                                   |
| `heavy leftovers` run again, or while a sweep runs                         | the same answer (no lock, no state of its own); never in the sweep's way      |
| no machine file, a broken one, no section, an unknown key, a newer version | refused with the reason; nothing checked or stopped; exit 1                   |
| the timer fires before the file exists                                     | the same refusal, every 5 minutes, until the owner writes it                  |
| the systemd user manager unreachable                                       | refused; nothing stopped                                                      |
| a scope that does not stop                                                 | its processes are stopped one by one; any still running is a problem (exit 1) |
| a report folder that is a link, a file, another user's or group-writable   | refused; nothing checked or stopped                                           |
| a detached heavy (`nohup heavy ...`) of any age, its scope live            | never stopped or reported                                                     |
| an install stopped half-way, or a rollback to a release without the sweep  | the timer is written only after the new release is in use, and runs the       |
|                                                                            | sweep of the release in use; a release without one skips it (below)           |

## Facts: may one more piece of work start?

`heavy facts [--kind KIND [--step KEY] [--pending KIND=N,...]] [--mb MB] [--fresh]` answers with one free/v1 object
(`fork-kit/common/FREE.md`): exit 0 free, 75 busy, anything else not available (`--step` charges the asked job by its
step, "Capacity rule" above; without `--kind`, or a name outside `--step`'s letters, it is a usage error, exit 2).
It runs the capacity rule (`packages/shared/src/capacity`, installed
as `capacity/` next to the kit; `lib/capacity_rule.py` is the kit's evaluator of it and passes the same vectors as
the TypeScript one) on a ledger read from the kernel. Memory, swap, PSI, cores and container limits (the cgroup
root's `memory.max` and `cpu.max`) come from `lib/capacity_readings.py`, the port of the shared reader that runs the
same `capacity-readings.json` cases. A busy answer for memory says what holds it: `held by the memory cap of
/user.slice/user-1001.slice (9216 MB, 2290 MB of it free)` when a cap the work starts under leaves less room than the
machine, else `held by the machine's available memory` (#2732). Pieces: heavy's live queue tickets (admitted jobs
with their scope's demand;
waiting ones are counted only; every ticket is a job: of the rule's kind for its name, `build` is `job-build`,
else of a kind the rule does not know, `unknownKinds.job`, never an agent), heavy's scopes in the slice with no
live ticket (jobs without `--kind`: each one job of `unknownKinds.job` with its scope's demand, counted once; one
whose heavy is gone, each of its processes' parent being in the scope, pid 1 or the user manager, is no job and owes
nothing: its memory is in the machine's reading, and the leftover sweep stops it; never a `heavy-keep-*` scope), T3's
agent scopes (every scope right below an
`app-t3code*.slice` of the user manager, whatever its name, an escaped label too; a `t3code-*.scope` elsewhere
below the manager counts as well, with a note; no kind label yet, so each counts as a writer), and the same two
of every other user, read from their user managers' cgroups (so a CI runner under its own user sees this user's
work, and the other way round). A listed scope with no process left (`cgroup.events` says `populated 0`; systemd
can keep such a scope active, as it did with hundreds of tmux panes' `tmux-spawn-*.scope` below one agent slice)
counts nothing, with one note giving the number; a missing or unreadable `cgroup.events` still counts it, and a live
ticket owes its cost however its scope reads. Learned job costs come from the queue's `peaks.json`; a job owes its kind's cost, or
heavy's own reservation for it (its `--mb` or learned peak) when that is more (the rule counts a piece's declared
size as a floor of its cost). The object adds `fits` (how many more of each kind would start, one
after another, up to the group's ceiling), the memory budget, the queue and notes.

- **--kind K:** does the rule admit one piece of K (`agent-writer`, `job-build`, heavy's own `build`, or a dotted
  job sub-kind like `test.unit`, which maps to `job-test` and uses its own `peaks.json` entry). **--mb
  MB** alone: does the rule admit one job that costs exactly MB, without the job floor (below); with --kind, the piece
  declares MB (a floor of its cost) and the rule alone decides, its job floor too: while no other job runs, one job may start above the free budget when
  the machine stays above the severe line with every debt paid, or, at level ok, when its whole cost fits above the
  margin, all that is reserved and not used, and the two largest agent debts (#1762). A job beside running ones may
  also start above the free budget at level ok: it leaves the same, what those jobs owe, and each agent's usual use
  (half its kind's start cost) too. MB alone gets the room of a job beside running ones, with the same ceiling and
  cores, so beside a running job it answers as `--kind job-default --mb MB` and heavy do for a job of that cost. Two
  differences: a kind's own cost is a floor (a `job-default` never asks for less than its 3072 MB or its learned peak),
  and MB alone never gets the job floor: not at level elevated, not down to the severe line, and not the first job's
  room, so while no job runs it still leaves each agent's usual use. That floor lets one job in because it then counts as the running job; what asks with MB alone
  (an agent start, a plain command) does not, so every asker would get it. `freeMb` always counts every debt, so it can be below 0 in a free answer. The queue is per user and another
  user's job counts once its scope exists, so two users who ask at the same moment can both get their first job in.
- **Asked from inside its own heavy job** (a command heavy runs asks `t3-capacity 3072` before it starts a test
  server, say): the caller's cgroup (`/proc/self/cgroup`; never `$HEAVY_SCOPE`, which a process that left the scope
  still has) is a scope heavy made in this user's heavy slice, the scope itself: the same test heavy uses for a
  nested run (one rule in two copies, checked to agree), so heavy's own start check is never given a job's room. A
  cgroup below the scope gets nothing (a `heavy` started there is not nested and runs its own check). For an ask of
  the job group (MB alone, or a `job-*` kind: work it starts there is part of that job) its own job is neither a
  live piece nor owed, so what the job still holds (its cost less its use) counts toward the ask: a job admitted
  with 2048 MB that asks for 3072 needs about 1024 MB more, not 5120. An ask up to what it still holds (MB alone, or
  a `job-*` kind's cost) is free at level ok however the other pieces' debts stand, as far as the machine really has
  that memory above the margin and the reservations' holds (#1683): heavy admitted the job with that room and its
  command could use it without asking, so when other pieces overdraw the free budget (agents a floor let in, say),
  the job is never told to wait for its own room while its unused debt refuses everyone else (`freeMb` is then that
  room). Only those debts: the job ceiling and the job cores still refuse it (#1694). One past it needs only the
  difference from the room the rule
  gives a job. A `job-*` kind asks the rule, its
  job floor too, which counts the other jobs only: from inside the only running job such an ask may start above the
  free budget, as one from outside may while no job runs (by the two largest debts too, so not always above the severe
  line with every debt paid). A cached reading that does not count its job yet is read again. The object adds `ownJob`
  (`scope`, `heldMb`; `heldMb` null when the machine could not be read) and a note; t3-capacity's 20 s hold keys it
  on that scope, and t3-capacity says on stderr `t3-capacity: already admitted by heavy as <scope>: run the command
  directly (...)`: the gate inside the job is not needed, heavy waited for capacity before the job started. Not for an agent kind (a new agent never runs in the job's scope), not for a scope the readings do
  not count (ended, another tool's cgroup).
  Two processes in one scope each see the same held room, as two callers outside see the same free room: the check
  is not a booking. A job that starts two servers starts them one after another (each asks once its first one is
  running), or asks once for the sum.
- **T3 down or not installed:** no agent scopes, still an answer from the kernel.
- **--pending KIND=N,...** (with `--kind`, #2523): starts the caller has allowed that run nowhere yet, N of each
  kind (at most 16 kinds, N up to 999). The ask also costs each of them at its own kind's price: the cost one ask of
  that kind alone is charged here (an agent's: its project's learned cost, else the machine-wide one, else its start
  cost; a job's: its learned peak, else its start cost; a kind the rule does not know: `unknownKinds.job`). So three
  pending writers and a writer asked cost four writers, never one (`--mb` alone would be a floor of the one piece's
  cost). `--mb` with it stays the asked piece's own declared size. The sum is never above the rule's largest machine
  (a larger declared size would be dropped as a unit slip). `memory.costMb` is the whole charge, `memory.pendingMb`
  the pending part. `fits` does not count them. Every answer says `"accepts": ["pending"]`; a kit before it refuses
  the option (usage, exit 2).
- **T3's slot gate asks it too** (#882 D8): in `agentSlots` `enforce` mode (and beside the gate in `observe`), each
  agent start T3's own rule lets through also needs `heavy facts --kind <kind> --mb <its cost> --pending <its pending
  starts>` from `current/bin/heavy` (run from `/`, 5 s) to answer free: the pending starts are what T3 counts that the
  kit cannot see yet (starts that show no run, held slots, the rest of a batch). T3 passes `--pending` only once an
  answer of this kit said `accepts`; before that (a kit before #2523, or T3's first ask after a start) it passes their
  sum with the asked piece as `--mb`, priced at the kit's learned costs as below, as a T3 before #2523 did at its own;
  a kit that refuses `--pending` anyway (one replaced by an older one) is asked again at once in that form. T3's own
  rule prices agents at the kit's learned costs (`heavy facts --kind K`'s `memory.costMb`, read at most once a minute
  in the background, at most 5 minutes old; a kind without one: T3's own learned cost). No answer: T3's own rule
  decides, with a warning, and T3 does not ask again for 30 s (docs/fork/settings/server.agentSlots.md, "The host kit").
- **Tiers:** full with cgroup v2 and a systemd user manager. Machine with cgroup v2 and `user.slice` but no user
  manager of the caller's (a CI runner's user without lingering or a login session): it has no agents or heavy
  jobs of its own, every user's are counted as usual, and so are other people's reservations (`tier: "machine"`, a
  note, and the reason says "machine-wide numbers"). Its limits:
  - It reads only each person's default `~/.config/t3-capacity/reserve.d`, not a `T3_CAPACITY_RESERVE_DIR` they
    set for themselves, unless the machine file names their folder (`heavy.capacity.reserveDirs`, #844: then that
    folder in place of the home's, which is how a home closed to others is read).
  - It reads the people of `/etc/passwd` with a UID from `UID_MIN` to `UID_MAX`, and anyone with a `user.slice`
    session. Not read: root and system users (below `UID_MIN`), people known only through NSS (LDAP, sssd) who have
    no session now, homes that are `/` or not absolute, and, for a person with no session now, a home behind an
    automount trigger (`autofs`) that is not mounted: reading it on every call would mount every home. Their
    reservations count again from their next login (then the home is mounted). A mount table that cannot be read
    or is longer than 4 MiB (a note), or a `user.slice` that cannot be listed (sessions cannot be known, a note):
    every home is read, as before. Mount points and homes are compared as the file system names them, so a
    non-ASCII home (`\303\274` in the mount table) matches its mount.
  - Each `.conf` there must be a plain file: a link (stow-style dotfiles) is refused and makes the tier Basic.
  - A person's `reserve.d` it cannot read (a home closed to others, mode 750 or 700), or a user with a session but
    no home it can find, makes it Basic.
  - A caller that is not root cannot see another person's working folders, so their reservations hold their whole
    size, and their agents' debts are counted too. That is stricter than a caller with a user manager, never looser.

  macOS (`tier: "macos"`, a note): no cgroups and no PSI, so the system's own tools answer: available memory from
  `vm_stat` (free, inactive and speculative pages), the OS memory pressure level from
  `sysctl kern.memorystatus_vm_pressure_level` (normal ok, warn elevated, critical severe), swap not counted (its
  files grow on demand). This user's T3 agents come from `ps -A -E` (T3 starts each agent with `T3CODE_THREAD_ID`
  and all it starts inherit it): one writer per thread id, its demand the RSS of its processes added up. Other
  users' work and reservations cannot be seen there (a single-user Mac has none). CPU load comes from
  `os.getloadavg()` and the core count from `os.cpu_count()`. When `vm_stat`, the pressure level, `ps`, CPU load
  or core count gives no answer (a hang is cut off after 2 s), the tier is Basic: never free. Installed per user,
  without root ([macOS, per user](#macos-per-user-install-user)); heavy jobs need systemd and do not run there.

  Without cgroup v2, or without both a user manager and `user.slice` (Basic), agents and other users' work cannot
  be counted, so the answer is never free and every `fits` is 0 (a note says why). An other user's folder that
  exists but cannot be listed is Basic too. heavy's own check refuses at once where the machine's cgroups make it
  Basic (Memory queue, above), as no wait would change them.

- **Agent costs are learned:** each reading of the caller's own machine keeps, in `agent-runs-v4.json` (heavy's state
  folder, beside its peaks), the highest demand (anon + shmem + swap from `memory.stat`, never `memory.peak`,
  which counts file cache) of each live agent scope whose unit names its kind: `t3code-claude-writer-<8 hex>.scope` or `...-light-...`. T3 names a unit so only
  for an agent's own scope whose slot its gate started with a kind (`delegate_task`'s role), which are the runs
  the server learns from; `packages/shared/src/capacity/agent-units.json` is the one list of agent names and tags
  both read. A live tagged scope owes its own kind's cost whatever is asked (a light agent the learned light cost); a terminal, the
  preview browser, a shared (Codex) or untagged agent scope owes as a writer but is never a run of a kind.
  **Untagged agents (#1816):** an agent's own scope without a kind (`t3code-claude-<8 hex>.scope`: an orchestrator,
  the assistant, a thread a person started) keeps its runs in `agent-runs-untagged.json` (the same format and rule,
  a file of its own, so no kit ever mixes them into the tagged writers' cost). Once its project has 10 such runs in
  the window, an untagged agent there owes what they give; until then its project's writer cost, as before (one
  measured case: two orchestrator threads charged 3072 MB each, the learned cost of the project's writers that run
  tests and builds, while they used about 250 MB, held both kept growths, 5376 MB). A scope that is surely gone becomes one finished run of its kind, and writers and light agents
  are learned apart, so light runs never lower the writer cost. As in T3's gate, a run whose readings span less
  than 30 s (read once, a failed start) counts only when it used more than its kind's cost, and never lowers it. Each kind costs what T3's own agent learning
  gives for its runs (the p95 of the runs that ended in the last 24 hours: the top 5 % left out, at least one run,
  x 1.15, rounded up to 128 MB; so one huge run never sets a cost, and an old spike stops pricing agents after a
  day; the start cost until 10 runs in that window and when there is none, then never below half of it, never above
  4x it; one shared case file, `agent-learning.json`, checks both). Each run keeps when it ended; the runs of an
  older `agent-runs.json` have no time, so they count as old (its live scopes are kept). Each run also keeps
  `peakS`, the seconds from its first reading to the reading that saw its peak (#1816: how long agents take to reach
  their peak; neither learning nor the rule reads it). It is as fine as the readings are frequent; a
  scope a kit before it followed keeps none unless its peak rises again. **Growth at once (#1816 item 6):** a reading also writes,
  at most every 15 s, one line to `agent-growth.jsonl` beside it: `{"atS", "agents", "tagged", "growMb", "untagged",
  "otherGrowMb", "agentsMb", "availableMb", "level", "waiting", "usedMb", "starting"}`, the live agents, the tagged ones, how far each tagged one is above its
  kind's usual use (largest first, at most 8), the same for the untagged ones (lines before them have neither: their
  growth was not seen), the demand of the agents' slices and the machine's MemAvailable. The log covers every
  user's agents counted by capacity. Each slice counts once, with scope demand for agents outside it or when
  the slice reading is missing. Only this user's own agents teach the kit their costs. When one exceeds its
  charge, `overshoots` lists up to eight of this user's agents by excess, with `tagged`, `demandMb`, `chargeMb`
  and `top`. The latter lists up to three processes by anonymous, shared-memory and swapped MB combined.
  Each has a short kernel name, `mb` and `child` (its parent was in the same scope). Shared pages can count
  more than once. Exited or unreadable processes can leave an empty list. No arguments or paths are logged.
  Older rows and samples without an overshoot omit the field. An incomplete reading
  has an `agentError` and null measurements, so it breaks the growth history until readings resume. A successful
  scan with no agents records zero. What agents start outside
  their scope (Docker containers, `systemd-run` units) is in none of these (kept 30 days: [The log files](#the-log-files)). A run's peak has no duration, so the runs cannot show how many agents are above their
  usual use at the same time; these lines do, and that number is what `growthRoom.agentsPerKeptGrowth` should
  follow. `usedMb` is what all agents use, each counted up to its charge: `heavy.capacity.mode` (below) measures
  their growth together from it. `starting` is how many of the agents were younger than 10 minutes. Each run also keeps `ranS`, how long it ran (#2850). **Per project (#882):** each run also
  keeps its agent's `project`, an opaque key (a hash, never a path) of the working folder of the scope's first
  process (the agent; T3 starts it in its thread's folder), a git worktree counted as its main checkout. A project with at least 10 runs in
  the window costs what its own runs give (the same rule); any other project, an agent whose folder cannot be read
  and a run of a kit before this one cost the machine-wide value as before, never one learned from fewer runs. Each
  live agent then owes its own project's cost, so the growth room (one in three) holds the largest growths of the
  agents really alive, each by its own project, and a new agent costs its caller's project's (the agent scope
  `t3-capacity` or `heavy facts` runs in), else the machine-wide one. Since v4 (#2641) the runs live in
  `agent-runs-v4.json`: a kit before it (a job started before an update, a test of an old version) keeps writing
  `agent-runs.json` and dropped every key it did not know there, so the projects never lasted while both ran. The
  first v4 reading starts its file from `agent-runs.json` (read, never changed), so the learned costs carry over; a
  kit before v4 then learns from its own readings only (its old runs leave its 24 hours, so it falls back to the
  start cost, never lower). Each kit also keeps the keys of runs and live scopes it does not know (short names with
  plain values, at most 8 per entry), so a later addition needs no new file. Two
  readers at once record a run once: under the file lock a scope that is no longer followed is followed again
  only while its cgroup is still there. Growth between two readings, or after a scope's last one, is not seen; a
  scope whose `memory.stat` cannot be read teaches nothing, so the cost stays as it was. Other users' agents cost
  the start cost, never a learned one (the rule's `unlearned` piece): this user's runs are no evidence about
  theirs. A missing or broken `agent-units.json` learns nothing and says so in one note. A fresh machine, a missing, broken, older
  or newer file all cost the start value; a newer file is never overwritten; a run that stopped half-way leaves
  the old file whole; a busy lock skips one reading's learning.
- **Unreadable signals** (PSI, a box with a live piece but without its `memory.pressure`, or with no folder at
  all) give "elevated", never "ok"; a missing MemAvailable or a container limit that cannot be read gives busy for
  every kind. A box with no live piece of its own passes no box pressure (as the server's observer). A piece whose
  `memory.stat` is cut short or broken owes its whole cost.
- **Reservations:** files `~/.config/t3-capacity/reserve.d/*.conf` (or `$T3_CAPACITY_RESERVE_DIR`), lines
  `<MB or kind> <absolute folder> [until=END] [ttl=DUR] [idle=DUR]` (END: a date `2026-12-24`, held through that
  UTC day, or an ISO time `2026-12-24T18:00Z`, an offset turned into UTC; DUR: `90s`, `30m`, `2h`, `1d`), for
  example `1536 /srv/example/app/ until=2026-12-24`. **Every reservation ends** (a temporary one once stayed 13 days
  and nobody was told): at its `until=` or `ttl=`, whichever is first, else (a line in the older format, without
  either) 7 days after its file was last written. Past its end it holds nothing, and `t3-capacity` prints one line
  on stderr (so it shows with `> /dev/null` too) `t3-capacity: reservation <file>:<line> expired: ...; it holds
  nothing: delete the line (or give it a new until=)`. A bad `until=` or `ttl=` is a note and the line ends as
  without it (7 days after its file was written): never for good, never at once. A file written "in the future" (a
  clock that went back) holds, its default end counted from that time. Ends past the year 9000 are that year. A
  kind
  in place of MB (`build /x/app/`) is sized by the rule's cost of one piece of it, learned from heavy's peaks for a
  job kind (an unknown name: the job default), so the room kept follows what that work really used. `ttl=` ends the
  line DUR after its file was last written (the writer touches the file to keep it). `idle=` lets it hold nothing
  once no process of its user works in its folder (or below it, in a deeper reservation's folder too) and its file
  was not written for DUR; it applies only where
  those processes can be seen (the caller's own reservations, or any for root), else the line holds. A bad
  `idle=` or another word after the folder is a note and the line holds as without it. The folder matches itself and what is below it, with or without a
  trailing `/`, never a sibling sharing its first letters (`/x/app` is not `/x/app-x`); its real path (links
  resolved) matches too. A reservation holds back its MB less what its user's processes working in that folder
  already use, and less what agents and heavy jobs with a process working there still owe the rule (their cost
  less their demand, `owedMb`): that room is already held as their debt, so it is counted once (one idle 300 MB
  agent under a 1536 MB reservation holds 1536 MB in all, not 1536 + 768 - 300). Each process counts toward one
  reservation only (the deepest folder that holds it, then the first by file name), and a piece's debt is split
  over its processes by their use, so with two or nested reserved folders nothing is taken off twice. A caller working
  inside the folder (its real working folder) is not held back by its own reservation. Ended, broken or unreadable
  lines (and a reservations folder that is there but cannot be read) hold nothing and give a note. A folder that no
  longer exists still holds until the line ends (the gate stays on the safe side); the daily reminder names it.
  **Reminder:** `t3-capacity` names each reservation that holds now with its end (the one line and `--long`, below),
  and the [gardener](../gardener/README.md)'s `reservations` check lists them in the daily report: active ones,
  ones ending within 2 days, expired, broken and unreadable ones, missing folders and files written in the future.
  `t3-capacity --reservations` prints the listing it reads (one JSON object: `dir`, `at`, `defaultDays`, `entries`
  with `file`, `line`, `state` active, expired, ignored or unreadable, `mb` or `kind`, `folder`, `until`, `endsAt`,
  `endsFrom` until, ttl or default, `folderMissing`, `fileTimeFuture`; `notes`); it only reads, exit 1 when it
  cannot. Every person's reservations count in the full tier too (as in the machine
  tier, above), so one person's reservation holds against another person's work; in the full tier one that cannot
  be read (a home closed to others, as most are by default) is a note, not "never free": make
  `~/.config/t3-capacity/reserve.d` and the folders above it readable to others for it to be seen, or the owner
  names an open folder for them in `heavy.capacity.reserveDirs` (below).
- **Holds (machine file):** a cgroup outside the user managers, such as a CI runners' slice, is not in the ledger.
  `heavy.capacity.holds` names such cgroups; one that uses more than `inUseFromMb` (anon + shmem + swap) keeps its
  budget (its `memory.max`, or `budgetMb` when it has none) less the RAM it uses (anon + shmem: `memory.max` limits
  RAM only, so swap is left out), as a reservation named by its `label`, for every user except its own (`users`).
  Not there (its folder does not exist: `ENOENT` or `ENOTDIR`): nothing runs in it. Its folder cannot be looked at
  (any other error, such as `EACCES` on a folder above it): there but unreadable, its whole `budgetMb` is held, with
  a note. There without a memory controller (no `memory.stat`): its whole `budgetMb` is held,
  with a note. Its use cannot be read: the whole budget is held, with a note. A reservation file named like a hold
  (`<label>.conf`) gives a note; both hold.
- **Holds of a user manager's slice (#949):** a hold may also name a slice in a user's own systemd manager,
  `user.slice/user-<uid>.slice/user@<uid>.service/<name>.slice` (a "CI light" slice for small tooling steps; nested
  slices such as `.../ci.slice/ci-light.slice` too), with the same `inUseFromMb` / `budgetMb` rule: while it is
  busy every other caller keeps room for what it can still grow to. Not there (or its user manager is not; only
  `ENOENT` or `ENOTDIR`): idle. There but unreadable (a folder above it or in it that cannot be entered or listed,
  as its user can `chmod` the folders below its manager; no memory controller; a `memory.stat` that cannot be read; a
  read error): it fails closed and holds its whole budget, with a note, as an unreadable hold outside `user.slice`
  does. One that is, holds or is in heavy's slice or T3's agent slices (`app.slice`, `app-t3code*`, a
  `t3code-*.scope`) holds nothing, with a note: those are counted in the ledger already.
- **Cache:** `/run/user/<uid>/heavy-facts-v<version>-<hash>.json`, one file per kit version and settings (slice,
  queue, reservations folder, user, holds), so two callers of one user with other settings, or an old and a new
  kit, never share one and each one's hold-down steps down on its own (or one file, `$HEAVY_FACTS_CACHE`), 0600,
  read again after 5 s (`--fresh`: now). A user without `/run/user/<uid>` (no user manager) uses
  `heavy-facts-<uid>/` in the temporary folder (`$TMPDIR`, else `/tmp`, never the working folder), made 0700. When
  that one is a link, another user's or open to others (someone took the name first), or there is no temporary
  folder this user can write, it uses `~/.cache/heavy-facts-<host>-<machine>/` (made 0700; `<machine>`: the
  first 16 characters of `/etc/machine-id`, else of the boot id, so two machines of one home and host name never
  share it; the previous kit's `heavy-facts-<host>/` is never read or removed) with a note, if the home (`$HOME`,
  else the password database's) is this user's, no one else can write it, and no folder above it lets someone else
  swap it (one not root's or this user's, or one others can write that is not sticky like `/tmp`). None of these: no
  cache (a note). The folder is opened once without following a link, and every cache and hold file is reached
  through that open folder, so one swapped for a link after its check is never followed. Pressure levels carry from it (at most
  5 minutes old) so calm must last before a level drops, and a level goes up from "ok" to "elevated" only on a
  second elevated reading at least 25 s after the first (`elevatedConfirmSeconds`; any reading closer to the first,
  a cached one or a burst of calls, is the same sample; unreadable and severe still go up at once). Without a cache folder, with a cache file that is there
  but cannot be used (broken, from the future, other settings in `$HEAVY_FACTS_CACHE`), or with no file of its own
  yet but another cache file of this user's written in the last 5 minutes beside it (another version, as once after
  an update, or other settings), nothing carries, so the call starts "elevated" (only the rule's floors admit; never
  straight to "ok"). Cache files of other settings or versions older than 5 minutes are removed.

- **Pressure changes** go to `pressure.jsonl` beside `agent-growth.jsonl`. A fresh sample that changes a
  group's level records the time in milliseconds, group, old and new levels, and the signal that decided it.
  A step down records the completed recovery timer. The log uses the standard history rotation and never
  feeds admission decisions.

Two thin callers come with it:

- `bin/t3-capacity [--kind KIND] [--long] [MB]`: **one line** by default (#1150), the answer first, so nobody pipes
  it to see the answer: `OK: free=..MB need=..MB available=..MB swapfree=..MB disk=..GB` or `NOT OK: <why> (free=..MB
  need=..MB available=..MB swapfree=..MB disk=..GB)`, ` held=..MB` after available= when reservations hold memory back (#1151; the kit reads reserve.d itself, so
  no wrapper is needed, and a wrapper that prints its own line makes it two), free= is the one budget every asker
  gets (#882 S7: available less the margin, what jobs owe, the agents' usual use and the growths kept, and the
  reservations; on the first job's room a budget refusal names its terms in `<why>`), ` notes=<n>` at the end when there
  are notes, and last ` reservations=<name>:<MB>MB/until-<end>` (`<name>:own/until-<end>` for the caller's own),
  comma-separated, at most 6 and then `+<n>`, naming each reservation that holds now with its end (a reminder that
  it is there); the numbers are the long output's. Each expired reservation is one more line on stderr (above).
  `--long`'s `reservations:` line gives each one's end too: `name:1536MB(using 0,holding 1536,until 2026-12-24)`,
  `name:own(until 2026-12-24)`. `-h`/`--help` prints its use (exit 0). `--long` gives the older host check's output (first line `available=..MB swapfree=..MB
  load=..`, available less the rule's whole reservation hold, `reserved=` what admitted jobs and agents may still
  grow into (so `available - reserved` counts each once), last line `OK` or `NOT OK: why`, exit 0 or 1), now
  from `heavy facts`. MB defaults to 3072. **Disk floor (#982):** the first line ends with `disk=<GB>GB`, the free
  disk of the work filesystem (`heavy.disk.path`, the home folder by default; what this user may still write). Under
  `heavy.disk.floorGb` (25 GB by default; 0 turns it off: the disk is not read at all and the first line ends with
  `disk=off`) it is NOT OK, and the reason is in the first line too (`disk=12GB<25GB`) as well as the last
  (`NOT OK: disk: 12 GB free on /home/u, under the floor of 25 GB (heavy.disk.floorGb)`, the memory's reason after it when that is NOT OK as well). A disk it cannot read
  (`disk=?`) or a broken `heavy.disk` is NOT OK too, naming it. The disk is read on each call: no hold, no cache. The installer links `/usr/local/bin/t3-capacity` to it, so the command
  has one source, the release in use (a host's own plain copy there only with `--replace-t3-capacity`: Install,
  below); `heavy --self-check` warns when the `t3-capacity` found on PATH is another copy (its readings can differ:
  an older copy, for one, counts no reservations). **A NOT OK holds 20 s** for the same question (kind and MB): an
  OK read within that time is `NOT OK: held: ...`, so a check that flips between OK and NOT OK within seconds never
  lets work start just before it turns NOT OK again (the time starts at each NOT OK read from the machine; a held
  answer does not extend it, and askers who read one cached NOT OK start it from that reading, not each from its
  own now). A caller working in a reservation's folder (that reservation does not hold it back, so it reads more
  free memory) has its own question: a NOT OK read outside it does not hold it. **The line of waiters:** with many
  askers one of them read nearly every dip, so a question whose free memory hovered at its need stayed held for
  good (the workspace host 11-28: `t3-capacity 3072` NOT OK for 10-20+ minutes with ~7 GB available), and the first to ask
  after 20 s without one got in, not the one waiting longest. Each caller that is held or told NOT OK now keeps a
  place in that question's line, named by its cgroup (one agent's commands all run in its `t3code-*.scope`, so an
  agent has one place however often it asks; a place is kept 30 minutes after its last ask). Callers that share
  one cgroup (commands not run in their own `t3code-*.scope`, such as those of one shared service unit) share one
  place: one turn ends the wait of all of them, so none starves, but their order among themselves is not kept. A
  held question still
  lets one waiter in, at most once per 20 s: the first in line of those that asked in the last 90 s (one that is
  away blocks nobody and keeps its place), once it has waited 20 s itself, on a reading that is free now and at
  least 5 s after the last NOT OK (never the dip's reading or the one next to it: the ask and the reading both,
  since a cached reading can be 5 s older than the ask). Its OK says why in a note
  (`held, but this caller's turn: ...`) and is its one turn: asked again, it is at the back. A held caller's
  reason names its place (`place 2 of 5 in line, waited 40 s`). A turn that cannot be written is not given, a
  caller without a cgroup to name it or past a full line (64 places) is held as before, and a question that is not
  held is OK for everyone, as before. heavy's own check before a job holds the same way (Capacity first, above). It is kept
  in `t3-capacity-hold.json` in heavy facts' cache folder, read and written under `t3-capacity-hold.lock` (two NOT
  OKs at once are both kept; a lock that stays taken 2 s: the answer without the hold, with a note, and no
  turn, so two callers never both take one: the one whose turn it is asks again); one that
  cannot be read (broken, another owner's, a link, open to others) holds 20 s from when it last changed and is
  written again, and when it cannot be written either (a folder it may not write) it holds no longer than that; a
  time in the future (the clock went back) holds and starts again, and where it cannot start again (nothing can be
  written) it does not hold, with a note, so no hold lasts past 20 s (a place's times and a turn's start again
  too, so no turn comes from the future); no cache folder: no hold, with a note. The line is kept in the same file
  (`turns` and `waiting` beside `busy`, still version 1: an older kit reads its hold from it and drops the line,
  which then starts again); a line that cannot be read (broken, too long) is a file that cannot be read: it holds
  and gives no turn. Its times are wall-clock times, and beside them it keeps the boot clock (`clock`: this boot's
  id, `CLOCK_BOOTTIME` and the wall time of the write), so a wall clock that stepped since then (seen: 7.5 s back
  under load) moves every time in the file by that step: a step back no longer drops another question's NOT OK,
  and a step forward no longer ends holds early. Without it (an older kit's file, another boot's, no boot clock
  here) the wall clock alone counts, and any question's time in the future starts again now.
- `bin/agent-slots` (not linked onto PATH: a host wires it in itself): a Claude Code hook (UserPromptSubmit, Stop)
  for orchestrator sessions: free agent slots are the smaller of the process limit and the machine's `fits` for
  its kind. The running agents and the limit are T3's slot gate's own count (`server.agentSlots`), read by
  `fork-kit/common/t3_slot_count.py` (the reader agent-guards' hook uses too, #849) from this machine's T3 home
  (`$T3CODE_HOME`, else `~/.t3`), or the `userdata/server-runtime.json` that `t3_server_state` in its config names;
  a stale or unreadable count falls back to the process count and the line says why (no T3 home and nothing named:
  the process count, quietly). `--help` prints its usage: heavy-install's self-test starts each of the three commands of a new copy
  (`bin/heavy`, `bin/t3-capacity`, `bin/agent-slots`) with it before the copy is switched in.

A `heavy facts` that does not answer within 5 s (it is killed), fails or prints something else is never free for
either caller.

**CPU brake (#1047).** Memory alone admitted a build on a machine whose every core was taken by work outside heavy
(containers its user had started). The rule's `cpu` (`capacity-rule.json`) brakes one more job: busy when the
CPU pressure (`some avg10`) is at least `pressureSomeAvg10Pct` (80). The pressure is the machine's
(`/proc/pressure/cpu`), or in a container with a CPU limit (the cgroup root's `cpu.max`) the container's own
(`cpu.pressure` there): the host can be busy while the container's share is free. Only where no pressure is read
does the 1-minute load decide, at `loadPerCorePercent` (150) of the host's online CPUs (from `/proc/loadavg` and
`/sys/devices/system/cpu/online` on Linux, or `os.getloadavg()` and the machine's CPU count where those files do not
exist, as on macOS; the load is the host's; it counts tasks waiting for I/O too, so it never overrides a pressure
reading). A hold-down keeps it on while the
slower `some avg60` stands at `pressureSomeAvg60Pct` (60) or more, so one calm moment in a busy minute does not
release it (stateless: both averages come from the same read). It brakes every start (#882 S7: CPU is its own
signal, and the busy part of this machine was its CPU, not memory): jobs, MB alone and agents; every `fits` is then 0,
and the reason names the reading (`NOT OK: cpu pressure 93% (some avg10; the brake is 80%)`). A missing or
broken CPU PSI or load brakes nothing on Linux (the memory rule still decides); on macOS a missing or unreadable CPU
load or core count drops the tier to Basic (never free). The shared TypeScript evaluator does not read
`cpu`: it brakes the kit's callers (`heavy`, `t3-capacity`) only. A cache from an older
kit is not read (cache version 5), so the first call after an update starts "elevated", as after any update.

**A job's own slice (`T3_CAPACITY_BOX`, #1711).** With the user manager (full tier) the caps a caller works under
are the manager's and the slices above it, so a job that runs in a slice of its own with a memory limit (a CI
runner's `ci-light.slice`) was told OK for what fits the machine but not its slice. Such a job sets
`T3_CAPACITY_BOX=<slice>` (the slice's unit name). `heavy facts` then finds that slice among the caller's own cgroups
(`/proc/self/cgroup`, the deepest folder of that name, in a user manager or the machine's tree) and, per call like
the caps (the cache is the machine's), judges twice: the machine exactly as without the setting (its own total, margin,
level and CPU brake), and the slice. Only room in both is OK, so the setting can only make an answer stricter. The
slice's judgement:

- **Memory:** the available memory is held to the least room left under the `memory.max` / `memory.high` of the slice
  and of every slice above it (a full `ci.slice` stops `ci-light.slice`; use less clean cache, as for the caps), with
  the margin of the smallest of those limits.
- **CPU:** a job is braked on the highest `cpu.pressure` (`some avg10`) of the same slices and the machine, by the CPU
  brake's own limit (above). Agents are not.
- **Cannot be checked: busy for every kind**, and the reason says why: a name that is not a slice's (`ci-light`,
  `../x.slice`, set but empty), a slice the caller does not run in, no `/proc/self/cgroup`, a cgroup folder or memory
  file that is missing or unreadable, a broken `cpu.pressure`. Only a kernel with no `cpu.pressure` files leaves the
  CPU to the machine's reading (a note says so). `heavy` refuses a wrong name or a slice it cannot see at once
  instead of waiting its `--wait`.

The answer's numbers are those of the judgement that refuses, else of the one with less free memory. A NOT OK holds
20 s for callers that name the same slice only (`:box=<slice>` in the hold's question).

**Containers outside heavy.** A heavy job's labelled containers count as its use (#2698, Memory queue above). Any
other container's memory is counted where it is used: the machine's available memory (and a container's own
`memory.max`, read as the reader's container cap) already leaves out what every container holds now. What a container may still grow into is not: most have no limit, and their cgroups sit in places that differ
by engine (rootful Docker's `system.slice/docker-<id>.scope`, rootless Docker's under its user's manager, Podman's
`libpod-*`, Kubernetes' `kubepods`), so no cheap and general read gives a budget. To keep room for them, give their
slice a hold (`heavy.capacity.holds`, below) where it is one fixed cgroup outside the user managers, or a
reservation (`reserve.d`) for their work folder.

**Swap trend, per read.** Swap is "filling" when its free MB fell by more than `swapFillingMb` (64) since the last
read. That limit is per read, not per second: `heavy facts` reads at most every 5 s (its cache) and carries the last
reading up to 5 minutes, the T3 server reads every 30 s and on each ask, so swap that fills slowly can be "filling"
for one and not for the other. A machine with the kit from before the swap trend keeps the old swap rule until
`heavy-install` runs again from a newer source.

### Facts run again, stop half-way, or meet old or empty state

- **No user manager** (no `/run/user/<uid>`): Machine tier, and the cache in the temporary folder, so the level
  carries and can reach "ok" as with one.
- **Runs again:** within 5 s the cache answers; two callers in the same second both answer and leave one valid
  cache (each writes its own temporary file and renames it).
- **Stops half-way:** a temporary cache file is left; the next run removes ones older than a minute.
- **Old, empty, broken or foreign cache** (another owner, group or other access, a link, a time in the future, an
  unknown key or version (an older kit's cache: version 2 without each reservation's `owedMb`, version 3 with piece
  caps in the machine tier), or written with
  other settings: slice, queue or reservations folder): read again from the kernel. A cache that cannot be written
  gives a note.
- **Asked from inside its own job** (#1683): the cache keeps the machine's pieces, and which one is the caller's
  own is decided per call from its `/proc/self/cgroup`, so a caller inside a job and one outside read the same
  cache and each gets its own answer; their 20 s holds have different keys (`:job=<scope>`), so neither one's
  NOT OK holds the other. A job that ends while its caller reads: from a reading that still counts it the caller
  gets its room (the caller is one of its processes, so the job is still running); from one that does not, the
  outside answer. No `/proc/self/cgroup`, cgroup v1, a scope gone or not counted, a cache of an older kit without
  scopes: the outside answer. `$HEAVY_SCOPE` is never read here (stale after `systemd-run --scope`, or set by
  another user's heavy), so it can give nothing.
- **Cost file** (`peaks.json`) missing, empty or broken: the rule's start costs, with the queue's note.
- **Reservation file cut short** (its writer stopped half-way): its whole lines hold, the cut line is a note.
  A reservation whose processes are all gone still holds all its MB (the room is kept for them), until its
  `until=` end, its `ttl=` or `idle=` time, 7 days after its file was written when it has neither, or until the
  line is removed. A writer that stopped renewing its file (killed, crashed) leaves a line with `ttl=` that ends by
  itself; one without it ends at the default end. A line in the older format (no `until=`) keeps working: it
  ends 7 days after its file was last written, so one written long ago is expired at once (one stderr line says
  so); `touch` the file or give it an `until=` to keep it.
- **Reservations, empty or broken:** an empty file, or only comments, holds nothing; a line that is not `<MB or
  kind> <absolute folder> ...` holds nothing and is a note (never read as a smaller size); a file that is not
  UTF-8 text holds nothing and is a note. Two `t3-capacity` runs at once only read reserve.d (nothing writes
  there), so they read the same reservations.
- **Machine file** missing, or without `heavy` or `capacity`: no holds. Broken (not JSON, an unknown key, a wrong
  value, a `user.slice` cgroup that is not a user manager's slice, a label twice, a cgroup in or the same as another
  hold's, more than 8 holds, a `reserveDirs` folder that is not absolute, a user there twice, more than 8 of them,
  writable by others): `heavy facts` gives no answer, so
  `t3-capacity` says `NOT OK` naming the key. A changed file is read again at once (the cache key holds it).

### Settings: the machine file's `heavy.disk`

```json
"heavy": { "disk": { "floorGb": 25, "path": "~" } }
```

| Key       | Default | What                                                                                   |
| --------- | ------- | -------------------------------------------------------------------------------------- |
| `floorGb` | 25      | `t3-capacity` is NOT OK with less free disk than this (GB); 0: no floor, disk not read |
| `path`    | `~`     | a folder on the work filesystem (absolute, or `~` / `~/...`: the caller's home folder) |

Runs again: each call reads the disk afresh, so a freed disk is OK on the next call. Old or empty state: a machine
file without `disk` gets the defaults; the sweep, the queue and `heavy facts` accept the key and leave it to
`t3-capacity`.

### Settings: the machine file's `heavy.capacity`

Optional, in `/etc/fork-kit/machine.json` (`fork-kit/common/README.md`):

```json
"heavy": {
  "capacity": {
    "growthBlocks": false,
    "mode": "reserve",
    "holds": [
      { "label": "ci-slice", "cgroup": "ci.slice/ci-runners.slice", "users": ["ci-*"] },
      { "label": "ci-light", "cgroup": "user.slice/user-1000.slice/user@1000.service/ci.slice/ci-light.slice" }
    ],
    "reserveDirs": [{ "user": "owner", "dir": "/var/lib/t3-capacity/owner/reserve.d" }],
    "ceilings": { "agent": 24, "job": 8 }
  }
}
```

**Growth trial.** Once the updated kit is installed, set `heavy.capacity.growthBlocks` to JSON `true` to limit
the sum of selected agent growth debts to two 2560 MB blocks. The selected sum can be smaller. Jobs still owe
their full remaining debt and agents still owe their usual use. The first job still checks the original whole
debts for its special allowance. The margin, pressure brakes and other checks still apply.

Remove the key or set it to `false` to undo the trial. Only literal `true` enables it. A bad value leaves it off.
An unreadable or partial machine file still prevents admission because it can hide other safety settings.
Replace the file atomically. Each capacity check reads it again, including while a job waits. A prior refusal
can still hold a start for 20 seconds. Running jobs keep their reservations. T3's observer uses the uncapped
rule because it does not read the kit's machine file.

Every answered `heavy` start check writes both capacity decisions to `growth-decisions.jsonl` in the same
state directory as `waits.log`. Compare `admit` and `owedMb` with `otherAdmit` and `otherOwedMb` for the
same reading. `on` identifies the active rule. These are before the hold and optional admit command.
Rows stay 14 days ([The log files](#the-log-files)). Checks stopped by the queue before it asks for
capacity have no comparison. Only real queued admissions get a `trialOnly` marker in the wait log.

Run `heavy waits --growth --days 2` (optionally `--json`) for today and yesterday UTC. The report counts
finished waits including stops and give-ups, their median, nearest-rank p95 and maximum in seconds, and starts
with a comparison. Older admissions still count towards starts and waits. `trialOnlyStarts` counts admissions
while enabled that the uncapped rule would have refused. The existing agent recorder supplies the latest
and peak queue lengths and estimates job pressure time by carrying a level to the next sample only across
gaps of at most 30 seconds. Compare `observedS` with the requested span. Missing intervals and short spikes
are unknown. `earlyoomKills` counts confirmed process exits in the readable earlyoom journal. Missing
sources show as unknown. Log rotation can shorten coverage.

**One amount for all agents: `mode` (#2850).** Today's rule holds room for each agent up to its usual use and two or
more whole growths, about 8 GB for ten agents that use 1.4 GB. The new rule holds one measured amount for all of
them (packages/shared/src/capacity/README.md, "One amount for all agents").

| `mode`    | Who decides  | Extra                                                                              |
| --------- | ------------ | ---------------------------------------------------------------------------------- |
| `reserve` | today's rule | nothing worked out, nothing logged (the default; any other value is `reserve` too) |
| `shadow`  | today's rule | works out both answers and logs them                                               |
| `real`    | the new rule | logs both answers; today's rule while there is no amount; running jobs give back   |

The setting is read at every check, so the way back is `reserve` (or `shadow`): it counts for the next check. T3 takes the rule from
the kit's answer (`agentGrowth` in `heavy facts`) within about a minute, and never starts what the kit refuses. The
slot filler asks `t3-capacity`, so it has the mode's answer without a setting.

- **What is held back** (#3427): `memory.owedParts` in `heavy facts` splits `owedMb`: `agentsMb` (of which
  `unreadAgentsMb` for agents not read yet), `newAgents` (how many are younger than 10 minutes), `jobsMb` and the 8
  largest `jobs` (`kind`, `mb`, `useMb`). `availableMb` = `marginMb` + `agentsMb` + `jobsMb` + `holdMb` + free; it is null
  when the machine could not be read. `t3-capacity --long` prints the same as `held back: ...`.
- **Zero shared growth.** `heavy.capacity.zeroAgentGrowth` defaults to false. Literal `true` replaces the measured
  curve with `[{"agents":1,"mb":0}]`, even with no history. Only `mode: "real"` decides by it. Shadow compares
  it and reserve ignores it. The job limit and this setting are independent. Unread agents still owe their
  start cost. The margin, job debts and pressure brake stay. Update the server reader before opting in, since
  older servers reject a zero point and fall back to per-agent growth. Remove the new keys before rolling
  back to a kit that does not know them.
- **Giving back (mode `real`, #2850).** A running job no longer holds its whole charge for its whole life, only what it
  can still grow at its age (the rule's `owesMb`, packages/shared/src/capacity/README.md), in the capacity check and
  in the queue's own figures alike. Only runs in `measured.jsonl` that exited 0 count. The rule uses the job's step
  once it has 5 such runs, else its kind. A job with no successful measurements keeps its charge until it exits.
  For work outside the job's scope, use `heavy --hold --kind build.holder --mb 3072 -- command` with the
  size the work needs. Keep the command alive until the work ends. The queue holds that amount even after
  20 minutes and even with past successful runs. The holder's own size never trains the history. This needs
  an outer, non-kept scope without `--step`, `--measure` or `--restartable`. Older readers ignore the ticket
  flag, so use a dedicated kind with no successful measurements while updating the kit.
  **Name the containers a hold is for** (#2467), for example servers that start and stay up:
  `heavy --hold --containers com.docker.compose.project=NAME --kind server.wake --mb 9100 -- command` (any
  `LABEL=VALUE` the containers carry). Without it heavy cannot know what runs for the hold, so the memory the servers
  already use is counted a second time until the command ends: heavy says so when the job starts, and `heavy queue`
  and the notes of `heavy facts` and `t3-capacity --long` while it runs. With it, every 10 s, what those containers
  use comes off the hold. Only containers started after the hold began count: `--mb` is for what still has to start.
  A start that is half up keeps the rest, a container that stops gives its part back to the hold, and the end of
  the command (a crash too) frees it. Two holds with the same label never both count one container. Docker out of
  reach, or no such container: the whole amount stays held. The label must not be heavy's own (`heavy docker-label`):
  heavy removes those containers when the command ends. Ask `heavy --help` for `--containers` first where an older
  kit may be installed: it refuses the option.
  **What such a hold books** (#3427): `--mb` until five of its last 20 starts ended with exit 0, then the most the
  containers of any of those 20 needed (their use, and the kernel's `memory.peak` for a spike between two looks) x 1.15
  rounded up to 128 MB, at least half of `--mb` (`learnedBounds.minPercent`) and raised at most to the budget less
  `vmReserveMb`. heavy says so when it starts. The label and `--mb` name the history (`hold:...` in `peaks.json`), so
  another size or label learns anew. A start that stopped half-way used too little and can still exit 0: the other
  starts and the floor cover it. Without Docker, containers, or a readable history it stays at `--mb`.
  The capacity rule adds 512 MB to every server kind (`job-server`'s `startMb`, for what a server uses beside its
  declared size), so a hold of 8588 MB asks for 9100.
  At age A the job can still reach the highest peak (`needMb`) of the runs whose peak came after A (`peakAtS` where a
  row has it, else the run's whole length, since a peak never comes after the end), x 1.15 rounded up to 128 MB as
  every learned charge, less what it uses now. With 1 to 4 successful runs, the job holds its whole charge for
  20 minutes, then nothing. The same applies with 5 or more successes when the job is past every peak, is a server
  charged by its declared size or has labelled containers. By 20 minutes, 95 % of the measured runs that used 1 GB
  or more on the always-on host had ended and so had peaked. A job just admitted, or not read yet, holds its whole
  charge, so starts in a row never share one room. What protects the machine when a job grows after it gave its part
  back: the margin stays (no start ever takes available memory below it), the pressure level refuses every start once
  memory runs short, and the newest admitted job marked `--restartable` (a kind in `queue.restartableKinds`) gives way
  once available memory has stayed under the margin for 5 s (`<unit> giving way to tight memory`): it is requeued as
  for `--first` and starts again when there is room. One at a time: the next one waits until that one has left. A job
  that is not restartable is never stopped by this; earlyoom stays the last resort.
- **The amount** is worked out from `agent-growth.jsonl` at most every 10 minutes (`agent-growth-amount.json`): for each
  number of agents with 2 hours of readings in the last 7 days, the p99 of how much all agents together grew in the
  next 10 minutes. More agents never hold less than fewer. Above the highest measured number it rises in proportion to
  the count: were each further agent to grow like the measured ones, all at once, that is what they would need.
  Proportion is the safe side (growth that is not all at once adds up to less), and it ends by itself once the
  machine has run that many agents for 2 hours.
- **While agents start** (`byStarting` in the answer and in the kept file, #2523): the p99 of the same growth over the
  readings of the last 7 days with at least that many agents younger than 10 minutes, for each number with 2 hours of
  such readings. New agents then share the one amount, which is at least that much. With more new
  agents than the highest measured number it is that number's amount in proportion, never above what the further ones
  owe whole (#3427). Those not read yet owe their whole cost, as all new ones do before there is a measurement. Lines of a kit before `starting` take the number from the runs still on file (`ranS`); a run no longer
  there makes it too low, which only raises the amount of fewer. So an update counts at once. Linux only, like the
  recorder: on macOS and Windows nothing is measured and new agents owe their whole cost.
- **No amount, so today's rule:** less than a day of readings with agents in them, a recorder that sees no agents
  (#2841), or agents that never grew. Each user reads their own log. `heavy facts`
  and `t3-capacity --long` say so in a note.
- **The shadow log** `capacity-shadow.jsonl`: a line when today's rule refuses a job (again every 10 minutes), when the
  new rule would have started it, and when it later started for real. In mode `shadow` the kit keeps the starts it
  would have made (`capacity-shadow-starts.json`), and each holds its charge for its kind's usual run time (the median
  in `measured.jsonl`, for agents their runs' `ranS`; 1 hour while unknown) or until today's rule lets the job in. So
  a second waiting job is judged beside the first, never against the same free memory. One heavy process is one job.
  An agent start has no name of its own: per caller, kind and size one is counted at a time.
- **The query:** `heavy waits --shadow --days 1` (`--json` for all fields): jobs refused, how many the new rule would
  have started, and for each start the lowest available memory of the 15 minutes after it, then the same less all
  charges held at that moment. `underMargin` and `underSevere` count those that went below the margin and the severe
  line. `unknown`: the recorder had no reading then, or the 15 minutes are not over.
- **Runs again:** a job that asks again is still one start, also after its time is over. **Stops half-way:** files are
  written whole or not at all, the lock ends with its process, half-written log lines are skipped. **Old or empty
  state:** missing, broken or future files are worked out again (the amount) or start empty (the starts held). Lines
  of a kit before `usedMb` count with their agents' whole use less what is above the largest charge.
- **Order:** install the kit on the machine first, then set the key: an older `heavy facts` refuses an unknown key and
  gives no answer.

**`ceilings` (#882 S7):** this machine's safety stop for a broken reading, in place of the rule's `ceilings` (each
key optional, a whole number 1 to 256). Not a limit: memory, pressure and CPU decide. Set it where the machine has
room for more than the rule's numbers, or less on a small one; a bad value is a note and the rule's number holds.

| Key in a hold | Default  | What                                                                             |
| ------------- | -------- | -------------------------------------------------------------------------------- |
| `label`       | required | the name in `reservations:` (lower-case letters, digits, `_ . -`; at most 40)    |
| `cgroup`      | required | its folder below the cgroup root; below `user.slice` only a user manager's slice |
| `inUseFromMb` | 1024     | held only while it uses more than this                                           |
| `budgetMb`    | 6144     | its budget when its `memory.max` is `max`, cannot be read or is not there        |
| `users`       | `[]`     | user name patterns (`fnmatch`) whose own budget it is: never held back from them |

A slice in a user's systemd manager (#949), here a "CI light" slice of user 1000 that its own steps may use:

```json
"holds": [
  {
    "label": "ci-light",
    "cgroup": "user.slice/user-1000.slice/user@1000.service/ci-light.slice",
    "inUseFromMb": 64,
    "budgetMb": 2048
  }
]
```

Give the slice a `MemoryMax=` (its `memory.max` is the budget; `budgetMb` only when it has none) and a small
`inUseFromMb`, so a light step counts as busy as soon as it runs. Never heavy's slice or T3's agent slices, and
never a slice that holds heavy's slice (heavy's slice `ci-heavy.slice` is inside `ci.slice`, so a hold of `ci.slice`
holds nothing): those are counted already, and such a hold holds nothing, not even the other work in it, with a
note. Pick a slice beside heavy's slice instead.

A user manager's hold needs every kit copy on the machine at this version or later: an older copy refuses any
`user.slice` hold, so its `heavy facts` gives no answer and its `t3-capacity` says `NOT OK` (fails closed, so it is
safe, but those callers stop starting work until they are updated).

At most 8 holds, none in another's cgroup (it would hold the same room twice). The sweep and the queue accept the
`capacity` key and leave it to `heavy facts`.

**`reserveDirs` (#844, #800 item 2):** a person's reservations in a folder others can read, for hosts whose homes
are closed to others (mode 750 or 700, Ubuntu's default). For that person (`user`, a name) the folder `dir`
(absolute) is read in place of their home's `~/.config/t3-capacity/reserve.d`, by every caller and in every tier but
basic: a CI runner's user without a user manager then keeps the room the owner reserved and stays in the machine
tier instead of "never free". The owner's tools write their reservation files there (`T3_CAPACITY_RESERVE_DIR` set
to it, or both); the owner's own calls read it as their own (a caller working inside a reserved folder is not held
back), once when it is also their `T3_CAPACITY_RESERVE_DIR`. Make the folder and the ones above it readable to
others, and writable only by the owner: a file in it holds as that person's, whoever wrote it (only ever more
room held). Not there: nothing held. There but not readable: never free in the machine tier, as a closed home was.
A user name not in the password database: its folder holds for every caller, with a note. At most 8, one per
user.

## Settings

`/etc/heavy/config.json` (written by the installer):

```json
{ "version": 1, "slice": "heavy.slice", "grace_seconds": 30 }
```

`HEAVY_CONFIG` names another file; `HEAVY_SLICE` and `HEAVY_GRACE` override one value (tests use them;
`HEAVY_SYSTEMCTL` names another systemctl). Without a config file the defaults above apply. `grace_seconds` is how
long a command gets after a signal, and leftovers after TERM, before KILL. If the last check of the scope fails (an
overloaded host: systemctl errors or times out), heavy says it could not check for leftovers, never nothing.
heavy tells a signal sent to its whole process group from one sent to heavy alone with a small helper
process named `grp-sigprobe`. When a service manager stops a service that heavy runs in, it signals each process
of that service one by one; the command, in its own scope, then gets TERM only when the grace time ends.
The limits live in the slice unit, not here: either a unit you already have
(for example `~/.config/systemd/user/heavy.slice`), or one the installer writes to `/etc/systemd/user/` when given
limit options. A user's own unit in `~/.config/systemd/user/` wins over the one in `/etc/systemd/user/`.

## Files on the host

| Path                                                       | What                                                                      |
| ---------------------------------------------------------- | ------------------------------------------------------------------------- |
| `/usr/local/bin/heavy`                                     | link to `current/bin/heavy`                                               |
| `/usr/local/sbin/heavy-install`                            | link to `current/sbin/heavy-install`                                      |
| `/usr/local/bin/t3-capacity`                               | link to `current/bin/t3-capacity`                                         |
| `/usr/local/libexec/heavy/versions/<sha>/`                 | the code of one release, with `MANIFEST.sha256` (root 755)                |
| `/usr/local/libexec/heavy/current`                         | link to the release in use (switched in one step)                         |
| `/usr/local/libexec/heavy/replaced/`                       | a plain `/usr/local/bin/heavy` from before the kit, put back on uninstall |
| `/usr/local/libexec/heavy-kept/`                           | a plain `/usr/local/bin/t3-capacity` (a host's copy), put back likewise   |
| `/etc/heavy/config.json`                                   | slice name and grace time                                                 |
| `/etc/heavy/installed.tsv`                                 | every installed path with its link target or hash (`--self-check`)        |
| `/etc/systemd/user/<slice>`                                | only with limit options: the slice unit                                   |
| `/etc/systemd/user/heavy-sweep.{service,timer}`            | only with `--sweep-timer`: the leftover sweep (each user enables it)      |
| `/etc/systemd/user.conf.d/heavy-core-limit.conf`           | only with `--core-limit`: the core dump cap of every user's manager       |
| `/etc/tmpfiles.d/heavy.conf`, `/run/heavy-waiting/`        | every user's waiting jobs (#2732): the board, made at each boot           |
| `/etc/fork-kit/machine.json`                               | written by the owner, never the kit: sweep and queue settings             |
| `~/.local/state/heavy-sweep/`                              | each user's sweep log, last report and lock                               |
| `/run/user/<uid>/heavy-queue/<slice>/`                     | the memory queue: its lock and one ticket per queued job (tmpfs)          |
| `~/.local/state/heavy/`                                    | the queue's peak history (`peaks.json`) and the log files (above),        |
|                                                            | each with older pieces and a `.lock`                                      |
| `/run/user/<uid>/heavy-facts-*.json`                       | `heavy facts`' 5 s cache (tmpfs), one per version and settings            |
| `/tmp/heavy-facts-<uid>/heavy-facts-*.json`                | the same, for a user without `/run/user/<uid>` (no user manager)          |
| `~/.cache/heavy-facts-<host>-<machine>/heavy-facts-*.json` | the same, when the temporary one is taken or cannot be written            |
| `<that folder>/t3-capacity-hold.json`                      | `t3-capacity`'s 20 s hold of a NOT OK and its line of waiters             |
| `~/.config/t3-capacity/reserve.d/*.conf`                   | each user's reservations for `heavy facts` and its callers                |

## Install (owner, as root)

`RELEASE_SHA` is a commit on the fork's protected `ci-release` branch; the bootstrap refuses anything else. Every
merge to main that changes `fork-kit/` makes a new release commit, so the newest one is the head of `ci-release`.

```
sha=$(git ls-remote https://github.com/FORK_OWNER/FORK refs/heads/ci-release | cut -f1) && curl -fsSL "https://raw.githubusercontent.com/FORK_OWNER/FORK/$sha/fork-kit/heavy/bootstrap.sh" -o /root/heavy-bootstrap.sh && sh /root/heavy-bootstrap.sh --repo FORK_OWNER/FORK --sha "$sha"
```

It prints the sha, the hash of the download and every installed path. Add `--slice NAME`, `--grace SECONDS`, or
`--memory-high 5G --memory-max 6G --swap-max 1G --cpu-weight 40` to have it write the slice unit (then each user runs
`systemctl --user daemon-reload`). Or add `--memory-auto` instead of `--memory-high`/`--memory-max` to have the
installer work both out from the machine (below). Add `--core-limit 1G` to cap every user's core dumps ([Core dump
cap](#core-dump-cap---core-limit-size)). Add `--sweep-timer` to install the leftover sweep's user units (each user then
runs `systemctl --user daemon-reload && systemctl --user enable --now heavy-sweep.timer`; `--no-sweep-timer`
removes them again). Upgrade: the same line again. Remove:
`/usr/local/sbin/heavy-install uninstall` (puts an old plain `/usr/local/bin/heavy` and `/usr/local/bin/t3-capacity`
back). Check: `heavy --self-check` (as the user: config, slice and files, and a warning when `t3-capacity` on the
user's PATH is not the kit's) or `heavy-install self-check` (files only).

`/usr/local/bin/t3-capacity`: with nothing there, or the kit's link, the installer links it. A plain file there is a
host's own copy, which the host's scripts may read or compare: the installer leaves it as it is and says so (in a
note and again in its closing `installed release` line), until it is run once with `--replace-t3-capacity` (it
keeps the copy in `/usr/local/libexec/heavy-kept/`, links the kit's, and later runs keep the link without the
option). A link there that the kit did not make is left alone the same way; with `--replace-t3-capacity` it is
refused (remove it by hand first: there is no file to keep). A host whose own installer wrote that copy first changes it to stop writing
that path and to run `heavy-install` (or check that the path is the link to
`/usr/local/libexec/heavy/current/bin/t3-capacity`): a copy over the link would land in the release's own folder
(`heavy-install self-check` then says `changed since install`), and one written beside it and renamed over it puts
a plain copy back (`heavy --self-check` says the link differs and warns about the copy).

**A user's own `t3-capacity` wrapper** (one in `~/.local/bin`, first on PATH, that read `reserve.d` before the kit
did): the kit reads the same files with the same meaning (`<MB> <folder>`, a caller's own reservation does not
hold it back) and now gives every line an end, so the wrapper only gets in the way (a second line, and no ends).
To retire it: keep a copy (`mv ~/.local/bin/t3-capacity ~/t3-capacity.wrapper.bak`), `hash -r`, check that
`command -v t3-capacity` is `/usr/local/bin/t3-capacity` and that `heavy --self-check` no longer warns, and point
anything that names the wrapper's path (a slot filler's `command`, a script) at `/usr/local/bin/t3-capacity`. Its
`reserve.d` stays where it is: lines without `until=` end 7 days after their file was written.

The Linux root installer keeps old versions by default. Preview with
`heavy-install prune-versions --keep-newest 3`. The [shared retention policy](../common/README.md#preview-and-limit-installed-versions-on-linux)
covers one-time cleanup, automatic cleanup via `/etc/heavy/keep-newest`, rollback and running jobs.
A job launched through the `heavy` link can keep every version until the job exits.

## macOS, per user (`install-user`)

A Mac has no systemd, so it gets `heavy facts` and `t3-capacity` only (the macos tier, Facts above), installed by
the user who runs T3 there, without root or sudo. List it in fork-align's `userKits` (`{ "dir": "heavy" }`, [gardener,
macOS](../gardener/README.md#macos-per-user-gardener-user-install)) and it is installed and follows each release. By
hand, from a release commit's tree (`RELEASE_SHA` as above), it stays on that release:

```
sha=RELEASE_SHA; d=$(mktemp -d) && curl -fsSL "https://codeload.github.com/FORK_OWNER/FORK/tar.gz/$sha" | tar -xz -C "$d" && python3 -I -B "$d"/*/fork-kit/heavy/bin/heavy-user-install; rm -rf "${d:?}"
```

`bin/heavy-user-install` is `heavy-install install-user` with the release taken from the tree's folder name.

It copies the release into `~/.local/libexec/heavy/versions/<sha>/` (this user's files, writable by no one else;
the same manifest and self-test as root's install), switches `~/.local/libexec/heavy/current` to it and links
`~/.local/bin/heavy` and `~/.local/bin/t3-capacity` to it (put `~/.local/bin` on PATH). A file or link there that
the kit did not make is refused: move it away first. T3 on macOS reads the kit at
`~/.local/libexec/heavy/current/bin/heavy` (its `capacityTier`, so a slot filler elsewhere sends writers there).
Check: `heavy-install self-check-user`. Remove: `heavy-install uninstall-user`. Runs again: the same release is
kept as it is, a newer one is copied beside it and switched to; a run that stopped half-way leaves a `.tmp-*`
folder the next run removes, and the old release stays in use until the switch. The new copy is started by its own `#!`
line first, as T3 starts it. The release used before stays for a way back (`ln -sfn` the link `current` to its folder,
with a hold on `kit:heavy` or the next release switches forward again), and so does one that another link beside
`current` names; older ones are removed. Linux and Windows are refused. Old or missing: no kit there is
tier `none` (no writer goes there); an older kit answers `basic` (never free) or, from #2181 until #2656's fix,
dies on load (T3 reads tier `unknown`): no writer goes there either way until this one replaces it.

**Rule: the job rules stay off on a machine whose `heavy` runs no jobs.** That is a Mac (`heavy facts` only), Windows
and a Linux host without systemd. `ruleGuard.testJobs`, `typecheckJobs` and `renderJobs` send an agent's command to
`heavy`; here `heavy` cannot run it, so with such a rule on every test would be refused and none could run. The
agent-guards kit asks `heavy` (`heavy reservation --json`) and refuses the setting there, without blocking a test
([Job rules](../agent-guards/README.md#job-rules-and-the-machine), #3444).

## One file (`sbin/t3-capacity-pack`)

`t3-capacity` needs the kit's other files next to it (`bin/heavy`, `lib/`, `common/`, the capacity rule). For a
place without them, a fork-ci sandbox that binds one file at a fixed path or a runner machine where the kit is not
installed, `fork-kit/heavy/sbin/t3-capacity-pack OUT` (also installed by heavy-install as
`/usr/local/libexec/heavy/current/sbin/t3-capacity-pack`, which packs that host's installed kit) writes one Python
file (0755) holding the files heavy-install
copies (its `SOURCE_FILES` below `bin/`, `lib/`, `common/` and `capacity/`). It answers exactly as this source's
installed `t3-capacity` (same arguments, output and exit codes; `--help` is t3-capacity's). Its first run unpacks the
files into `$XDG_CACHE_HOME/t3-capacity-kit/<hash>` (an absolute path, else `~/.cache/...`; 0700, used only when it is
this user's and no other user can write it or a folder above it, sticky ones like `/tmp` aside) and every run starts
`bin/t3-capacity` there. Where that folder cannot be had (a read-only home in a sandbox) it unpacks into a new folder in
`$TMPDIR` for that run and removes it after; where neither works, or the kit cannot be started, one line
`NOT OK: t3-capacity cannot unpack and run its kit (...)` and exit 1. Which slice to check (`T3_CAPACITY_BOX`) and
where a project binds the file stay in that project's own config.

- **Runs again:** every run first compares the unpacked files with the packed bytes (a few ms), then starts them.
- **Old, cut short, damaged or changed copy** (an empty file after a power loss, another file added, another mode):
  never run; it is unpacked again beside it and swapped in. A pack of other files has another hash and folder; the
  older folder stays (under 1 MB; delete `t3-capacity-kit` whenever you like).
- **Stops half-way:** the files are unpacked under a temporary name and renamed, so a killed run leaves at most a
  `.unpack-*` folder, which is never used and which the next run that unpacks removes. A run in `$TMPDIR` removes its
  folder when stopped by SIGTERM or SIGHUP; SIGKILL leaves it to the system's cleaning of that folder.
- **Two callers at once:** one unpacks (it holds a lock on the folder, which the kernel drops when it is killed); the
  other does not wait but uses a folder in `$TMPDIR` for that run.

## One-file install (`sbin/heavy-pack`)

For a machine that cannot fetch the kit itself (a CI runner in a WSL distro that gets its files piped in over ssh),
`heavy-pack [--sha RELEASE_SHA] OUT` writes the whole kit of one release as one Python file (0755): every file
heavy-install installs, packed as `t3-capacity-pack` packs (the same code), and the release sha. Without `--sha` the
sha is the name of the kit's own folder, so on a host with the kit
`/usr/local/libexec/heavy/current/sbin/heavy-pack OUT` packs the release in use there; the same release packs the
same bytes, so a second pack gives the file's sha256. The file is the installer, the check and nothing else: it
runs the kit's own `sbin/heavy-install`, so there is one source and one install path.

```sh
FILE install --memory-auto [--sweep-timer] [--core-limit SIZE] [--replace-t3-capacity]   # as root
FILE check --user <job user>          # read-only, safe while jobs run; exit 0 OK, 1 a problem or drift
FILE sha                              # the release it holds
```

What the machine needs, each refused or reported in one line with what to do: root for `install` (and for
`check --user`); systemd as PID 1 (WSL: `[boot] systemd=true`); cgroup v2 with the memory controller (WSL:
`kernelCommandLine = cgroup_no_v1=all` in `.wslconfig` where the distro mounts v1); `systemctl` and `systemd-run`;
`python3`. For a user-manager install, `check --user` verifies that the manager runs (`loginctl
enable-linger`, or the runner starts `user@<uid>.service`), the memory controller is delegated to it, and as that
user `heavy --self-check` (the slice is loaded and capped: install with `--memory-auto` or `--memory-max`, then that
user's manager reloads or starts again) and `heavy queue --json` (the machine file) pass. No umask is needed: the file
unpacks under 022 and heavy-install sets 022 itself; heavy makes each user's folders 0700 whatever that user's umask.
The machine file is optional: none, or one with no `heavy` section, means the defaults; one that is not valid (an
empty file) is named by `check --user` and refuses queued jobs until it is fixed (the kit never writes it).

- **Runs again:** heavy-install's own rerun (nothing changes for the same release). **Stops half-way:** the
  unpacked folder (in `$TMPDIR`) is removed on any end but SIGKILL; heavy-install switches the release last, so the
  release in use stays until a whole install, and the next run finishes it.
- **An older file or kit:** `check` says `DRIFT` when the release in use is not the file's, or its folder's bytes
  differ from the file's; `install` with the newer file moves it on. A job that runs keeps its release's folder (no
  install removes one). A plain `/usr/local/bin/t3-capacity` (the one-file pack a runner had) stays as it is unless
  `--replace-t3-capacity` (heavy-install keeps it and puts it back on uninstall).

## Memory caps from the machine (`--memory-auto`)

With `--memory-auto` the installer writes the slice's caps from this machine's memory, not from numbers someone
picked, so a fresh install needs no sizes:

- **MemoryMax** = `MemTotal` (`/proc/meminfo`) less the margin t3-capacity keeps free on this machine and less the
  start cost of the agents the capacity rule always lets run (`floors.agent` agents of the `writers.kind` kind), so a
  build in the slice can never take the memory those need. The margin is the kit's own (`lib/capacity_rule.py`
  `_margin`, with the rule loaded and checked by its `shipped_rule`): `margin.minMb`, or `margin.totalPercent` of the
  total when that is more, widened to `noSwapOrNoCapsPercent` of that (rounded up) when the machine has no swap, its
  swap cannot be read, or it has no cgroup v2 (heavy's users run under their own manager, so cgroup v2 gives them the
  piece caps). No number is copied here; a rule the kit's loader refuses (a bool, a fraction, a negative number) is
  refused with nothing written.
- **MemoryHigh** = 90 % of MemoryMax (as the fleet launcher's job units), so the kernel slows a build before it is
  killed.
- **Rounded down to 64 MB**, both, so a `MemTotal` that moves a few MB (a kernel upgrade) leaves the unit as it is.
- Examples with today's rule: 16 GB with swap gets `MemoryMax=13184M` (16384 less a 1638 MB margin and 2 x 768 MB of
  agents is 13210) and `MemoryHigh=11840M`; 8 GB with swap `5632M` and `5056M`; 16 GB without swap `12352M` (margin
  2458 MB) and `11072M`; 8 GB without swap `5120M` and `4608M`.
- **Too small:** under 1024 MB left for the slice (today: under 3584 MB of memory with swap, 4096 MB without) is
  refused, with nothing written: give `--memory-max` there. No `MemTotal` in `/proc/meminfo` is refused the same
  way. A machine that is given less memory later and drops under that refuses every install, upgrades too, until
  fixed caps are given.
- **Follows the machine:** the unit says its caps are automatic (its second line, `# memory caps: auto ...`), and
  every later run (the same upgrade line, without options) works them out again from the memory the machine has
  then: a machine given more or less memory gets new caps on its next install, which says `daemon-reload` when the
  unit changed. Nothing changes when the memory is the same. The unit, not the config, holds the setting, and it is
  written before the config, so a run that stops between the two keeps the new way (automatic or fixed).
- `--swap-max` and `--cpu-weight` can be given with it; later runs keep them (read back from the unit), and a run
  that gives either replaces both (the ones given are the ones kept). `--memory-high` or `--memory-max` turn the
  automatic caps off again (the given numbers stay until changed); the two ways together are refused.
- **A unit someone else wrote** at the slice's path is refused before anything is written, whatever the config says,
  so a refused run never leaves a config that lets a later run overwrite it.
- **Rollback:** an installer from before `--memory-auto` leaves the unit as last written; rolling forward works the
  caps out again.
- **Not seen:** a container's memory limit. t3-capacity counts the smaller of `MemTotal` and the container's cgroup
  limit; this reads `MemTotal` only, so inside a container with a lower limit give `--memory-max` instead.

## Core dump cap (`--core-limit SIZE`)

One crash of a big program (a game editor, a browser) can write a core dump of several GB. On Ubuntu `apport`
writes it to `/var/lib/apport/coredump` whenever the program's soft core limit allows, and keeps the newest five
per user for days; on a btrfs root the snapshots hold it longer still. systemd gives every program soft limit 0
but hard limit unlimited, so any program, script or library that raises its own soft limit (`ulimit -c
unlimited`, `setrlimit`) gets an unlimited dump.

`--core-limit SIZE` (bytes, or a number with `K`, `M` or `G`; `0` allows none) writes
`/etc/systemd/user.conf.d/heavy-core-limit.conf` with `DefaultLimitCORE=0:SIZE`: every program a user's systemd
manager starts keeps soft limit 0 and can raise it to SIZE at most. A dump that would be bigger is not kept
(apport stops writing at the limit and deletes the part). Later runs keep the setting; `--no-core-limit` removes the
file; uninstall removes it too.

- **When it applies:** each user runs `systemctl --user daemon-reload` (the manager reads its `user.conf.d` again on
  a reload). A program started after that gets the cap; a service that already runs (T3, a runner) gets it at its
  next start, and the programs it starts from then on with it.
- **Not covered:** a unit that sets its own `LimitCORE=` (rootless Docker's unit sets `infinity`: apport ignores
  crashes in a container's own mount namespace), login sessions outside the user's manager (`ssh`: PAM's
  `limits.conf`), and system services (`DefaultLimitCORE=` in `/etc/systemd/system.conf.d/`).
- **Someone else's file** at that path is refused before anything is written; without the option it is left alone.
- **Rollback:** an installer from before the cap keeps the file it does not know (and its uninstall leaves it);
  rolling forward reads the SIZE back from the file.

## Runs again, stops half-way, old or empty state

- **Runs again:** every step checks what is there and only fixes what differs; a second run changes nothing.
- **Stops half-way:** the steps run in this order: check, folders, copy, self-test, slice unit, config, switch, links,
  sweep units, core limit, record. A version folder is copied to a temporary name and renamed; a half-copied or
  changed one is made again. The old `/usr/local/bin/heavy` and `/usr/local/bin/t3-capacity` keep working until the
  links step, which copies each to its kept folder before its link replaces it in one rename. The sweep's units are
  written only after that, so a timer never runs before the release it needs is in use. Running the same line again
  finishes the job, and removes a temporary link (`<path>.new-link`) a stopped run left. Uninstall puts each kept copy
  back over the kit's link in one rename (never a moment without the command), then removes what a stopped run left: a
  `.restore` copy, a `.new-link`, a half-kept `heavy-kept/*.tmp`, and `heavy-kept/` once it is empty or its copy is
  back.
- **Rollback:** the timer's service runs `/usr/local/libexec/heavy/current/lib/heavy_sweep.py` (the sweep of the
  release in use, never an older `heavy` without the `sweep` verb), and only when that file exists. Before going
  back to a release without the sweep, run the newer installer with `--no-sweep-timer`; if you did not, the
  timer just does nothing (users run `systemctl --user disable --now heavy-sweep.timer` to clear it). The older
  installer drops the setting from `config.json` but keeps the units; rolling forward again with the usual line
  (without `--sweep-timer`) keeps them and says so. If one of the two units there is not the kit's, that line
  refuses and names the file; remove it, or run with `--no-sweep-timer`.
- **Rollback past `heavy.capacity`:** remove the `capacity` key from the machine file's `heavy` section first; a
  release from before it refuses the whole section (as below).
- **Rollback past `capacity.mode` (#2850):** remove the `mode` key first, for the same reason. The log and the two
  files it leaves in `~/.local/state/heavy/` are not read by an older release.
- **Rollback past `reserveDirs` (#844):** remove the `reserveDirs` key first: an older `heavy facts` refuses an
  unknown key, and then gives no answer (`t3-capacity` NOT OK naming the key). The reservation files in a `reserveDirs` folder are then not read by
  older releases.
- **Rollback past the memory queue:** remove the `queue` key from the machine file's `heavy` section first. A
  release from before the queue does not know it: its sweep refuses the whole machine file and says which key. That
  release cannot be changed from here, so the order is the guard: key out, then the older release.
- **Rollback past the `t3-capacity` link:** the link names `current/bin/t3-capacity`, the form every installer from
  ci/v23 on knows as its own, so a rollback to any of them switches `t3-capacity` together with `heavy`, with no note
  (#1095). The trade-off is a rollback to ci/v20 or older, which has no `bin/t3-capacity`: its install switches
  `current` and the link then points at a missing file (every `t3-capacity N && …` gate fails). So before installing
  ci/v20 or older, run this release's `heavy-install uninstall` first: it puts the host's old copy back (from
  `/usr/local/libexec/heavy-kept/`) or, where there was none, removes the link, and the older release then leaves
  `/usr/local/bin/t3-capacity` alone. If the older install ran first, either line mends it: this release's install
  (rolling forward) or its uninstall. The old copy is kept in `/usr/local/libexec/heavy-kept/`, outside
  `/usr/local/libexec/heavy` and `/etc/heavy`, because an older installer's uninstall deletes those two folders whole
  (and puts the newest file of `replaced/` back as `heavy`). An uninstall from ci/v22 or older does not know the
  `t3-capacity` link, so it leaves it broken: run this release's `sbin/heavy-install uninstall` from its source folder, as root,
  which removes the broken link and puts the kept copy back, or install again.
- **Old state:** a plain-file `/usr/local/bin/heavy` (the one-line wrapper from before) is kept and put back by
  uninstall; a plain `/usr/local/bin/t3-capacity` (a host's own copy) is left alone, or with `--replace-t3-capacity`
  kept and put back by uninstall. A link at `t3-capacity` that points elsewhere is left alone (refused with
  `--replace-t3-capacity`). A link at `heavy` or `heavy-install` that points elsewhere, a folder where the kit
  expects its own, or a slice unit in `/etc/systemd/user/` the kit did not write is refused with a message, never
  overwritten. Config
  values stay unless an option names a new one.
- **Empty state:** a fresh machine installs with the defaults. heavy then refuses to run commands until the slice
  has a unit with a memory limit (install with limit options, or add the unit).

## Tests

`python3 -I -B fork-kit/heavy/tests/queue.test.py`: the memory queue on a fake cgroup tree and meminfo with a fake
clock; real processes where the kernel matters (a waiter killed with -9, a crashed job, two callers at the same
instant). Its red check breaks each admission and clean-up rule and shows the test for it then fails.
`heavy.test.py` runs queued jobs with the real systemd user manager in a private queue folder (`HEAVY_QUEUE_ROOT`,
never the user's live queue): one that runs, one that fails and still leaves its peak, one whose heavy is killed
with -9 (its guard stops the scope, and the reservation ends with it) and one give-up (exit 76). Every heavy it
runs has `HOME`, `HEAVY_STATE_DIR`, `HEAVY_QUEUE_ROOT` and `HEAVY_FACTS_CACHE` in its test folder (checked before
each run), so a measured run never writes the tester's real history (the password database's home).

`python3 -I -B fork-kit/heavy/tests/measure.test.py`: the measured history and the capacity front in temporary
folders (`HEAVY_STATE_DIR`, `--state-dir`), a fake scope folder and a fake check script, no systemd: first run,
missing, unreadable and corrupt history, eight writers at once, a writer and a job killed with -9, rotation (its
re-check, a lock that cannot be opened, a read in the middle of one), the amount rules (stopped runs, the highest
of 50, floors, agent kinds), the kinds file and every refusal. `HEAVY_TEST_KIT=<older fork-kit/heavy>` runs it
against an older kit (the red check). `heavy.test.py` records real runs (`--measure`, a queued `--kind`, nested,
killed with -9) into a temporary `HEAVY_STATE_DIR`.

`python3 -I -B fork-kit/heavy/tests/sweep.test.py`: the sweep on a fake host (a fake `/proc`, fake `systemctl`
and `docker` from `tests/fake_tools.py`, a temporary machine file), no root and nothing real swept. Its red check
breaks each stop and report rule in a copy of the sweep and shows the test for that rule then fails. It also builds
scope names through heavy's own `run()` (`HEAVY_KEEP=1` and a command named `keep`) and checks how the sweep
treats them.

`python3 -I -B fork-kit/heavy/tests/capacity_rule.test.py`: the kit's evaluator against every vector and format
case, and its reader against every `capacity-readings.json` case, of `packages/shared/src/capacity` (the files the
TypeScript tests read); each number of the rule, changed by +1 and changed by -1, turns a vector red. `python3 -I -B fork-kit/heavy/tests/facts.test.py`: `heavy facts`, `t3-capacity` and
`agent-slots` on a fake `/proc` and `/sys` (`HEAVY_FACTS_ROOT`), a temporary queue, home and cache, and fake slow
or failing `heavy` scripts. The test-only settings (`HEAVY_FACTS_ROOT`, `T3_CAPACITY_HEAVY`, `AGENT_SLOTS_HEAVY`,
`AGENT_SLOTS_ALIVE`, `HEAVY_HOLD_CALLER`, `HEAVY_HOLD_NOW_MS`: the hold's clock, never for the live hold file in the default cache folder, and heavy's `HEAVY_CHECK_HEAVY`: the `heavy facts` its capacity check asks) are read only while `HEAVY_TESTING=1` is set too, so one that leaks into a real caller's
environment changes nothing. Its red checks take out of a copy of `lib/heavy_facts.py` the agent-scope count,
unknown kinds as jobs and the folder's trailing `/`, and show the test for each then fails.

`python3 -I -B fork-kit/heavy/tests/install.test.py` (the installer, and the one-file install of `heavy-pack`, on a
fake host in a temporary folder, no root)
and `python3 -I -B fork-kit/heavy/tests/heavy.test.py` (the wrapper with the real systemd user manager and a slice
with a memory limit, `HEAVY_TEST_SLICE`, default `heavy.slice`; it skips without one, and fails instead with
`HEAVY_REAL_TESTS=1`, as in CI). `HEAVY_TEST_BIN=fork-kit/heavy/tests/old-heavy.sh` runs the wrapper tests against
the one-line wrapper from before: every leftover test fails (the red check). With `HEAVY_TEST_BIN` set to the
`bin/heavy` of an older kit (`git archive <commit> fork-kit | tar -x -C <folder>`), the tests of what came later
fail: a heavy killed with -9 (the guard stops a double-forked child and removes a container), a container a test
started, a rerun of the same test after a kill (the same container name), the guard's name, a tree kill of heavy
and its children (the guard is no child), a `kill -9` of heavy's process group (the guard's own session), the
guard ignoring the signals heavy handles, a kept scope that gets no guard, a signal to heavy that removes the
container of a command outliving it (after the grace time and at a second signal), a looser `docker ps` filter
(heavy's own exact label check), Docker asked only after a run that labelled a container, heavy's own label on a
`docker run --rm` it runs (nested too), a stop by hand that
never signals a pid no longer in the scope, a heavy gone before its command starts, and a Docker context. Container tests use
a fake `docker` (`HEAVY_DOCKER`, `tests/fake_tools.py`), never the machine's. Run `heavy.test.py` itself without
heavy: inside a heavy scope the heavy under test would run nested, so it refuses there; every command it runs gets
a heavy scope of its own. Its jobs ask a fake capacity check that answers free at once (`HEAVY_CHECK_HEAVY`, its
hold in the test folder), so no test waits on the tester's busy machine; one test asks the kit's own check, one a
kit copy without the capacity rule (it must refuse within seconds), and two waiters show they are admitted one at
a time. A heavy that does not end in time fails its test with what it said so far, and every later test then fails
at once, so a hang shows in a minute, never at CI's job limit.
