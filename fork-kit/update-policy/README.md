# update-policy: restart only when idle, at the quiet hour, by role; a daily baseline and exposure check

Linux machines install security updates by themselves (`unattended-upgrades`). Some updates (a kernel, libc) need
a restart. `unattended-upgrades`' own `Automatic-Reboot` restarts at a fixed time whatever runs then: long agent jobs
and containers that do not come back by themselves are cut off. This kit takes restarts over:

- **dev** and **personal** machines restart at their quiet hour when an update needs it, **only when idle**; busy,
  they look again every few minutes until the quiet window ends, then report "restart pending" through the alert
  command and try again the next night;
- a machine that runs its own **CI runners** can hold them: while a restart is pending they take no new jobs from
  shortly before the window, so the running jobs end and the machine gets idle ([below](#the-hold));
- **live** machines never restart by themselves: a needed restart raises an alert (at once, then once a day at the
  quiet hour) and is done by hand in a planned window;
- **alerts as they happen** (below): a spike of failed ssh logins, a new listening port, a full disk and a missed
  backup reach the alert channel when they start, not at the next daily check;
- a **daily baseline check** compares the machine with the policy and prints (and alerts) only what drifted;
- a **daily exposure check** (off unless turned on) compares the installed packages with the distribution's
  security data, CISA's Known Exploited Vulnerabilities list and EPSS, and reports only what needs action;
- **needrestart never restarts a job that is still running** ([below](#needrestart)).

Debian or Ubuntu with systemd and cgroup v2 (`/run/reboot-required`, `apt-config`, logind's inhibitor locks);
without cgroup v2 the machine always counts as busy. Plain Python 3 standard library (3.9 or
later, for `zoneinfo`); nothing to install but the kit.

## Commands

| Command                    | What                                                                                            |
| -------------------------- | ----------------------------------------------------------------------------------------------- |
| `update-policy tick`       | one tick of the restart policy; `update-policy.timer` runs it every 5 minutes, as root          |
| `update-policy idle`       | looks only: `idle`, or one `busy:` line per reason; exit 0 idle, 75 busy (`--json` too)         |
| `update-policy baseline`   | the daily check: prints only drift and alerts with it; exit 0 none, 1 drift                     |
| `update-policy booted`     | after a boot (`update-policy-boot.service`): says once that the kit's restart came back         |
| `update-policy hold`       | what `update-policy-hold.service` runs ([the hold](#the-hold)); `release` ends it               |
| `update-policy status`     | the role, the window, a pending restart and what the last ticks saw                             |
| `update-policy exposure`   | the daily exposure check (below): prints only what needs action; exit 0 none, 1 any             |
| `update-policy test-alert` | one test alert (`test`) through the alert channel; says which one took it; exit 0 sent          |
| `update-policy logins`     | follows sshd's journal and alerts a spike of failed logins (`update-policy-logins`)             |
| `update-policy tmp-aside`  | early in a boot only: the old `/tmp` goes aside in one step ([below](#the-temp-folder-at-boot)) |
| `update-policy tmp-trash`  | after the boot: deletes what `tmp-aside` moved, at idle priority                                |

Run them as root: they read every user's cgroups, containers and sockets. Everything they say goes to stdout,
which is the journal under the units (`journalctl -u update-policy`).

## What one tick does

1. Every tick: apt's effective `Unattended-Upgrade::Automatic-Reboot` (`apt-config dump`) must be false, since the
   kit owns restarts. Anything else (a later `apt.conf.d` file or `/etc/apt/apt.conf` that wins over the kit's, or
   apt's settings that cannot be read) is an alert `apt-restarts` at once, then once a day while it stays.
2. A pending restart (`/run/reboot-required`) is dated by when this boot first saw it, kept in the state: the
   file's own time is new each time a package that needs a restart rewrites it.
3. Outside the quiet window (`quietHour` for `windowMinutes`, in `timeZone`), or with no restart pending: nothing
   more.
4. Role `live`: one alert `live-restart-pending` at the first tick that sees a restart pending in this boot, at
   any hour, with the packages from `/run/reboot-required.pkgs`; then one per window, from the window after that
   one. Never a restart.
5. Roles `dev` and `personal`: once every `retryMinutes`, it looks at the idle facts (below).
   - **Idle:** it writes why to the journal and to the state file (`restart pending since ... for linux-image-...;
     idle in the quiet window 05:00-07:00 Europe/London (role dev)`). As the very last step it reads the block
     locks on shutdown or sleep again: one taken since the look (or locks it cannot read) stops the restart, with one
     `restart-failed` alert. Then `systemctl reboot`. What is left is the time between that read and systemd
     starting the shutdown, well under a second: a lock taken in it is too late. `--check-inhibitors=yes` is not
     used: it also refuses while another user is logged in, and logged-in sessions are no reason to wait (they do
     not count as busy).
   - **Busy:** the reasons go to the journal (`busy, so no restart now (next look in 15 min ...): user 1000: 2 T3
     agent scope(s) running ...`).
6. The first tick after a window that ended with the restart still pending after a busy look sends one alert
   `restart-pending` (with the last busy reasons and the next window). A window with no look (the machine was off)
   sends none.
7. At most one restart per window: none when the machine booted inside the window already, or a restart was asked
   for in it. A restart that is stopped (a new lock) or refused by systemctl is logged and alerted
   (`restart-failed`) once, never tried again in a loop. A restart asked for that did not come (the tick was killed
   after it wrote the state, or systemctl said yes and nothing happened) is seen 10 minutes later by the boot id,
   still the same: one `restart-failed` alert. One such alert per window, never two for the same restart.

8. Every tick, whatever the role and the hour: the watch (see [Alerts as they happen](#alerts-as-they-happen)).

After a boot, `update-policy booted` writes `back up: booted ..., N min after the restart asked at ...` to the
journal when the last restart was the kit's, and alerts `back-up` when `alertOnBoot` is on.

## The hold

A CI runner with a queue starts its next job a second or two after the last one, so a look every `retryMinutes`
never finds the machine idle, night after night. With `runners` in the machine file, the tick starts
`update-policy-hold.service` `holdMinutes` before the window while a restart is pending (roles `dev` and `personal`):

- it stops each runner's unit in the moment between two jobs (no `Runner.Worker` process in the unit). GitHub's
  runner cannot be told to finish its job and then stop, and a plain `systemctl stop` cancels the job. A running job
  is never cut off: a runner whose job lasts longer than the window stays up, and the machine stays busy;
- the jobs in the queue go to other runners or wait;
- the normal idle look then restarts the machine, and the runners' units start with the boot (they must be enabled);
- with no restart by the end of the window, or a restart that was refused or did not come, it starts them again. It
  starts only what it stopped itself.

What is left: a job that GitHub hands over in the fraction of a second between the check and the stop is cancelled.
Taking the runner's labels off on GitHub would close that gap, but needs an admin token on the machine, and a restart
while GitHub cannot be reached would leave the runner without its labels; a stopped unit is up again after any boot.
`holdMinutes` should be at least as long as the runners' longest job.

Agents, `heavy` jobs and containers that are not a runner's are not held: they still count as busy.

## Idle

The machine is idle when none of these is true. Anything it cannot read counts as busy ("cannot tell: ..."): a
folder or process it cannot read, a tool that fails, no `busctl`. Text that comes from users (inhibitor reasons,
container names, a script's answer) is escaped to one line, so it cannot forge a journal record or an alert line.

- **No cgroup v2** at `/sys/fs/cgroup` (cgroup v1 or hybrid): agents and heavy jobs cannot be counted, so always
  busy.
- **T3 agents:** a scope with a process in it below any user's systemd manager that T3 made for an agent: a scope
  right below an `app-t3code*` slice, or a `t3code-*.scope` anywhere below the manager (the rule of
  [heavy facts](../heavy/README.md)).
- **T3 without agent scopes:** T3 turns its agent scopes off when it has no systemd user manager (a system
  service, no `XDG_RUNTIME_DIR`, a failed `systemd-run` probe); its agents are then its plain children, and no
  slice shows them. Then any of these is busy, unless it runs under its user's manager with an `app-t3code*` slice
  there (scopes on: its agents are counted as scopes):
  - a T3 server, however it was started: the `t3` binary or npm's `t3` link (by name or by `/proc/<pid>/exe`);
    any argument that is T3's server entry (`apps/server/dist/bin.mjs`, `apps/server/src/bin.ts`,
    `apps/server/scripts/dev.ts`, relative ones resolved against the process's own folder; in a package named
    `t3` also `dist/bin.mjs`), which covers `node apps/server/dist/bin.mjs`, `npm start`, npm's global install,
    `bun run src/bin.ts` and the desktop app's server (Electron running as node); a package runner (`npm`,
    `pnpm`, `bun`, `yarn`) starting a package named `t3`;
  - a process with T3's environment markers (`T3CODE_HOME`, `T3CODE_PORT`, `T3CODE_THREAD_ID` in
    `/proc/<pid>/environ`: the server's, inherited by its agents);
  - an agent CLI (`claude`, `codex`, `opencode`, ...) below such a server.

  So a T3 server with scopes off makes the machine busy as long as it runs, idle or not: such a machine rarely
  restarts by itself and sends `restart-pending` instead. That is intended (a running turn is never cut off);
  run T3 with a user manager (scopes on) for nightly restarts. A shell that exports `T3CODE_HOME` counts too.

- **heavy jobs:** a scope with a process in it in a user's heavy slice (`heavySlice`), or a live ticket in that
  user's heavy queue (`/run/user/<uid>/heavy-queue/<slice>/`, held by a running or waiting `heavy --kind` job).
- **Containers and VMs** (less the names `ignoreContainers` matches: `*` and `?`, a database that always runs, say):
  - Docker: the system one (unless `systemDocker` is false) and the rootless one of each user in `containerUsers`
    (`/run/user/<uid>/docker.sock`, asked as that user, never as root); each only while its `dockerd` runs, so a
    socket-activated `docker.sock` is never woken (that would start containers with `restart: always`);
  - Podman (rootless and system) and CRI-O: each running container has a `conmon`; its name is read from it;
  - incus and LXD (`incus list` / `lxc list`, while `incusd` / `lxd` runs), classic LXC (`lxc-ls --running`);
  - libvirt (`virsh -c qemu:///system list`, while `libvirtd` or `virtqemud` runs).
- **Inhibitor locks:** a `block` lock on `shutdown` or `sleep` (logind). This is the one standard way for any job
  to say "do not restart now"; it is read again right before the restart:

  ```
  systemd-inhibit --what=shutdown --mode=block --who=mutation-tests --why="hours left" ./run-mutation-tests
  ```

  `delay` locks (`unattended-upgrade-shutdown` holds one all day) do not count, and neither do logged-in sessions
  (a desktop left logged in, an open ssh session).

- **A CI job:** a `Runner.Worker` process in the unit of one of `runners`. A unit that does not exist counts as
  busy ("cannot tell"), so a wrong name is seen.
- **Package manager at work:** `apt`, `apt-get`, `aptitude`, `dpkg` or `unattended-upgrade` running.
- **Busy scripts:** each of `busyScripts` is a [free/v1 script](../common/FREE.md) (absolute path, root's, no
  arguments, 3 seconds); any answer but "free" is busy. `fork-kit/common/free/busy-while-running` is one to copy;
  `fork-kit/common/free/stacks-busy` makes held or running [stacks](../stacks/README.md#busy-for-idle-restarts) busy.

`update-policy idle` shows what a tick would see now.

## Machine file

The `update-policy` section of `/etc/fork-kit/machine.json` ([common](../common/README.md)): the facts of one
machine. `role`, `quietHour` and `timeZone` have no default: without them (or with any key the kit does not know)
the file is refused, and a refused file never restarts anything (the tick logs it at most once an hour while a
restart is pending; `baseline` reports it).

```json
{
  "version": 1,
  "update-policy": {
    "role": "dev",
    "quietHour": "05:00",
    "timeZone": "Europe/London",
    "windowMinutes": 120,
    "retryMinutes": 15,
    "alertOnBoot": false,
    "containerUsers": ["agent"],
    "systemDocker": true,
    "ignoreContainers": ["dev-db"],
    "heavySlice": "heavy.slice",
    "busyScripts": ["/usr/local/lib/busy/game-running"],
    "runners": [
      { "unit": "ci-runner.service", "user": "agent" },
      { "unit": "ci-runner@2.service" }
    ],
    "holdMinutes": 45,
    "baseline": {
      "ports": ["tcp/22@100.64.0.0/10", "udp/41641", "tcp/3773@100.64.0.0/10"],
      "ignoreLoopback": true,
      "diskPercent": 90,
      "diskPaths": ["/", "/srv"],
      "pendingDays": 3,
      "backups": [{ "path": "/var/lib/example-backup/last-ok", "maxHours": 26 }],
      "subvolumes": ["/home/agent/agent-work"]
    },
    "logins": { "failures": 10, "minutes": 10 }
  }
}
```

| Key                       | Default         | What                                                                                  |
| ------------------------- | --------------- | ------------------------------------------------------------------------------------- |
| `role`                    | required        | `dev` or `personal`: restarts when idle in its window; `live`: never restarts, alerts |
| `quietHour`               | required        | `HH:MM`, local time in `timeZone`                                                     |
| `timeZone`                | required        | an IANA name (`Europe/London`, `UTC`); the window follows its daylight saving time    |
| `windowMinutes`           | 120             | how long the window lasts (5 to 720)                                                  |
| `retryMinutes`            | 15              | how often it looks again while busy (5 to 240; the timer ticks every 5 minutes)       |
| `alertCommand`            | `[]`            | this kit's own alert command; `[]` (none): the machine's alert channel (below)        |
| `alertOnBoot`             | `false`         | also alert `back-up` after the kit's restart                                          |
| `containerUsers`          | `[]`            | users whose rootless Docker counts                                                    |
| `systemDocker`            | `true`          | the system Docker's containers count                                                  |
| `ignoreContainers`        | `[]`            | container names (`*`, `?`) that never count                                           |
| `heavySlice`              | `"heavy.slice"` | the heavy kit's slice name                                                            |
| `busyScripts`             | `[]`            | free/v1 scripts (absolute paths); any answer but free is busy                         |
| `runners`                 | `[]`            | this machine's GitHub runners: `unit`, and `user` for a unit of that user's systemd   |
| `holdMinutes`             | 45              | how long before the window [the hold](#the-hold) starts (0 to 240)                    |
| `baseline.ports`          | `null`          | the listening ports allowed (below); `null`: no port check                            |
| `baseline.ignoreLoopback` | `true`          | listeners on 127.0.0.0/8 and ::1 are never drift                                      |
| `baseline.diskPercent`    | 90              | a disk of `diskPaths` fuller than this is drift                                       |
| `baseline.diskPaths`      | `["/"]`         | the disks it looks at                                                                 |
| `baseline.pendingDays`    | 3               | a restart pending longer than this is drift                                           |
| `baseline.sshUsers`       | `["root"]`      | users whose ssh login from outside is checked with `sshd -T -C` (Match blocks)        |
| `baseline.backups`        | `[]`            | `{"path", "maxHours"}`: a stamp file a backup touches when it ends well, and its age  |
| `baseline.subvolumes`     | `[]`            | folders that must each be a btrfs subvolume of their own (below)                      |
| `logins.failures`         | 10              | failed ssh connections (2 to 10000) within `logins.minutes` that make one alert       |
| `logins.minutes`          | 10              | the window of the failed-login count (1 to 1440)                                      |
| `exposure.*`              |                 | the exposure check: see its section                                                   |

**The alert command** is the machine's [alert channel](../common/README.md#the-alert-channel) (the machine
file's `"alert"` section, which every kit that alerts shares), unless `alertCommand` names one of this kit's own:
that one wins, so a file from before the channel works as before. With neither, alerts go only to the journal,
and the baseline check says so every day. `"alertCommand": []` used to mean "the journal only, on purpose"; it now
means "use the shared channel", and there is no way to turn alerts off for this kit alone. `update-policy test-alert` (as root) sends one alert, event `test`,
through the same command and says which one took it: run it after writing the machine file.

To post to a private issue through [gh-apps](../gh-apps/README.md), give the App permission to comment there.
Use the absolute wrapper path, name the repository explicitly (the working directory is `/`) and pass the body on
stdin. Replace the repository and issue number with a destination approved for host details.

```json
{
  "alertCommand": [
    "/usr/local/bin/gh-as",
    "--repo",
    "OWNER/REPO",
    "gh",
    "issue",
    "comment",
    "42",
    "--body-file",
    "-"
  ]
}
```

The wrapper uses the configured App without a personal login. It can also be called from an existing alert
script running as an authorized agent user. Have the script return the wrapper's exit status. Check delivery
with `update-policy test-alert` and `update-policy status`. A failed tick stays visible as `lastAlertError` even
if another alert in that tick succeeds. A later successful delivery clears it. Login, exposure and test alerts
report their own last failure until their next successful send. Running the test twice posts twice.

It gets the text on stdin and `UPDATE_POLICY_EVENT` (`restart-pending`, `live-restart-pending`, `restart-failed`,
`apt-restarts`, `back-up`, `drift`, `exposure`, `login-failures`, `new-port`, `disk-full`, `backup-missed`, `test`) and `UPDATE_POLICY_HOST` in a plain environment, with the
channel's names of the same (`FORK_KIT_ALERT_KIT` is `update-policy`, `FORK_KIT_ALERT_EVENT`,
`FORK_KIT_ALERT_HOST`); it runs as root from `/`, for at most the channel's `timeoutSeconds` (60 with
`alertCommand`), and all the alerts of one run together for at most 150 s (75 s for `exposure-alert`, which runs
under the exposure unit's 90 s stop limit), well inside the units' 5 minutes: alerts that hang still leave the tick
time to save that they failed and to restart. An alert with nothing left of that is not sent and counts as failed. Exit 0 is sent. A failure goes to the journal and fails the
command. The baseline also checks the tick and login alert records. **No secrets in its arguments:**
every user can read a running program's arguments in `/proc`. Put a token in a root-only file (mode 600) that the
command reads; an argument that looks like one (`ghp_...`, `github_pat_...`, `sk-...`, `xox...-`, a long hex or
base64 run) is refused. Without a machine file there is no alert command either: a broken file is only logged
(the tick, hourly while a restart is pending) and reported by `baseline` (exit 1).

**Ports** are `PROTO/PORT`, `PROTO/LOW-HIGH`, either with `@ADDRESS` or `@NETWORK` (`tcp/22`, `udp/32768-60999`,
`tcp/3773@100.64.0.0/10`, `tcp/8080@127.0.0.1`). Without an address an entry allows the port on every address. A
listener on every address (`0.0.0.0`, `::`) needs an entry without one (or `@0.0.0.0/0`, `@::/0`). TCP counts when
it listens, UDP when it is bound and unconnected. The check sees the host's own network namespace only: a port
published into a container through DNAT (Docker with `userland-proxy: false`) or a listener inside another
namespace is not seen.

## needrestart

After each upgrade, unattended-upgrades' apt hook runs `needrestart`, which restarts the services that still use an
old library or program. A `Type=oneshot` service (a long upload, a backup) is "activating" for as long as its job
runs: a restart then kills the job, and `systemctl restart` waits until the new run ends, holding apt's and dpkg's
locks all that time (no package installs, `apt-daily.service` fails after its hour's wait).

With `--timer` the kit writes `/etc/needrestart/conf.d/zz-update-policy.conf`. needrestart reads it as Perl when it
starts; it asks systemd once which services are activating
(`systemctl list-units --type=service --state=activating`) and puts each on needrestart's `blacklist_rc`, so they
are left out of its list in every mode (list-only `needrestart -r l -b` too). No unit names in it: every job that
runs then. Daemons that run (`active`) are restarted as before. When systemd cannot be asked (no `systemctl`, an
error, no answer in 30 s) it adds nothing and needrestart keeps its defaults; it never stops needrestart. A job that
starts after needrestart read its config, or a daemon that is still starting then, is not covered (the daemon keeps
the old library until its next restart). The file is written where needrestart is not installed too, so a later
install starts with it.

## The daily baseline check

`update-policy baseline` (`update-policy-baseline.timer`, daily around 08:00) prints one line per drift and
nothing else; exit 1 when there is any, and the alert command gets the lines (`drift`). It checks:

- `unattended-upgrades` is installed; `APT::Periodic::Update-Package-Lists` and `Unattended-Upgrade` are on
  (apt's own booleans: `false`, `no`, `off`, `disable`, `without` and `0` are off); `apt-daily.timer` and
  `apt-daily-upgrade.timer` are enabled; an `Allowed-Origins` or `Origins-Pattern` entry takes the distribution's
  own security pocket (`<codename>-security`, or `label=Debian-Security`): Ubuntu's ESM `-apps-security` and
  `-infra-security` lines alone do not count;
- the restart policy is the kit's: apt's effective `Unattended-Upgrade::Automatic-Reboot` is false; the kit's
  units are installed and enabled (`installed but disabled, not enabled` otherwise); `update-policy.service` and
  `update-policy-boot.service` did not fail their last run; the last alert went out;
- no restart has been pending for more than `pendingDays` days (since this boot first saw it);
- no listening port outside `baseline.ports` (with the program that holds it);
- ssh allows no password login: `sshd -T` says `passwordauthentication no`, and not keyboard-interactive with PAM,
  for every connection and, with `sshd -T -C user=USER,host=outside.invalid,addr=203.0.113.1`, for each of
  `sshUsers` connecting from outside, so a `Match` block that turns passwords back on is seen (no sshd: nothing
  checked);
- no disk of `diskPaths` fuller than `diskPercent`;
- no backup of `baseline.backups` missed: its stamp file is there and not older than `maxHours`;
- each folder of `baseline.subvolumes` is a btrfs subvolume of its own (below), and no `<folder>.new` or
  `<folder>.old` is beside it;
- `update-policy-logins.service` runs (not only enabled), and its last alert went out;
- the machine has an alert channel (the `"alert"` section, or `alertCommand`): without one, every alert, this
  check's own included, goes only to the journal.

A fact it cannot read is drift ("cannot read ..."), never a pass; a check that breaks is one such line, and the
others still run.

**Subvolumes kept out of snapshots.** A btrfs snapshot (btrbk, snapper) takes one subvolume; a subvolume inside it
is left out. A machine that snapshots `/home` every hour keeps throwaway folders out that way (agent worktrees and
their `node_modules`): deleting an hourly snapshot full of short-lived files stalls the whole disk. Such a folder
keeps that only while it is a subvolume: a tool that deletes it (an unprivileged `rm -rf` removes a subvolume on
current kernels) and makes the folder again puts the next files back in the snapshots, silently.
`baseline.subvolumes` names them; a folder is one when its inode is 256 and its device number is not its parent's
(btrfs gives every subvolume its own). Drift: missing, a link or file, a plain folder, or a `<folder>.new` or
`<folder>.old` beside it (a conversion that stopped half-way). The kit makes and converts nothing: a folder in use
cannot be swapped under the programs that work in it. Make a new one with `btrfs subvolume create <folder>` as
its owner; convert a plain one only when nothing uses it (`btrfs subvolume create <folder>.new`,
`cp -a --reflink=always <folder>/. <folder>.new/`, compare, `mv <folder> <folder>.old`, `mv <folder>.new <folder>`,
then remove `<folder>.old` after one good run).

## Alerts as they happen

The daily baseline check is the reminder; these say it when it starts. Each goes through the alert channel with an
event of its own, so the channel's command can route them (to a phone, say).

| Event            | When                                                                                | Seen by               |
| ---------------- | ----------------------------------------------------------------------------------- | --------------------- |
| `login-failures` | `logins.failures` ssh connections fail within `logins.minutes`; at most one an hour | the journal, at once  |
| `new-port`       | a listener outside `baseline.ports` (no list: no check)                             | the tick, every 5 min |
| `disk-full`      | a disk of `diskPaths` fuller than `diskPercent` (one alert while it fills)          | the tick, every 5 min |
| `backup-missed`  | a stamp of `baseline.backups` older than `maxHours`, or missing                     | the tick, every 5 min |

**Failed logins** come as events: `update-policy-logins.service` follows sshd's journal (`journalctl --follow`,
`sshd`, `sshd-session` and `sshd-auth`, as root). A failed connection is one sshd process that logs a failed method,
an unknown user, a close or disconnect before it logged in, or too many tries; its several lines count once. The
alert names the addresses (sshd's own, from the end of the line: a user name the client chose cannot forge one) and
how many each tried; never the user names. At start it reads the last `logins.minutes` again, so a restart does not
cut a spike in two; the time of the last alert is kept in `/var/lib/update-policy/logins.json`, so a restart does
not send it twice either. When journalctl ends, systemd starts the follower again a minute later; a machine file it
cannot use stops it for good (exit 78: the unit stays failed, and the baseline check says so) until it is fixed and
the unit restarted.

**Ports, disks and backups** have no event to follow (a port that opens, a disk that fills, a backup that does not
come), so the tick, which runs every 5 minutes anyway, looks at them. Each finding is alerted the first time a tick
sees it; while it stays, the daily baseline check repeats it. One that goes away and comes back within a day of its
alert is not alerted again (a disk going over and under its limit, a port a program opens now and then). The program
that holds a port is looked up only for a port not alerted yet. A check that breaks is one `cannot read` alert; the
others and the restart policy still run.

**A backup** is judged by a stamp file its job touches when a run ends well (for a systemd unit:
`ExecStartPost=/usr/bin/touch /var/lib/example-backup/last-ok`). A run that fails is the
[unit-watch](../unit-watch/README.md) kit's to tell at once; this sees the run that never came.

Elsewhere in this kit: **a security update waiting more than 3 days** is the exposure check's `security fix waiting`
line (`exposure.fixWaitingDays`, daily, on with `exposure.enabled`); **a restart pending on a live machine** is the
tick's `live-restart-pending`, at once.

## The daily exposure check

`update-policy exposure` (`update-policy-exposure.timer`, daily around 07:00; on with `exposure.enabled`) answers
"is anything installed here, or the running kernel, exploited in the wild, or waiting for a security fix?" It prints
one line per thing that needs action (one per CVE on KEV, one per source package with a waiting fix; at most 40, the
rest counted on a last line and kept in the report), ranked KEV first then by EPSS; exit 1 when there is any line,
and the alert command gets the lines (`exposure`). To run it by hand: `systemctl start update-policy-exposure.service`
and `journalctl -u update-policy-exposure` (as root on the unit's cache it refuses: it would leave root-owned files
there; `--cache DIR` for a cache of your own).

| Line                                                                          | When                                                                                                                                  | Action                |
| ----------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- | --------------------- |
| `KEV CVE-… is exploited in the wild: SOURCE VERSION (PKGS): update to FIXED`  | a CVE on CISA's KEV list affects an installed version (or the running kernel: `and restart`) and a fixed version is out               | update                |
| `KEV CVE-… is exploited in the wild and has no fix yet: mitigate or watch: …` | the same, with no fixed version                                                                                                       | mitigate, watch       |
| `security fix waiting N day(s): SOURCE VERSION (PKGS) -> FIXED: CVE-…`        | a source package has a security fix out, and a CVE's EPSS is at least `epssMin` or the fix has waited longer than `fixWaitingDays`    | update                |
| `cannot check: …`                                                             | a feed that could not be downloaded, read or that holds far fewer entries than before; no data source; packages that cannot be listed | look; never all clear |
| `drift: …`                                                                    | a cached feed older than `staleDays`; an ignore entry past its date                                                                   | look                  |
| `kernel: not checked (why)`                                                   | a note, in every report where the running kernel could not be judged (a WSL or custom kernel, no data); no finding                    | none                  |

A fix that needs Ubuntu Pro (an `esm` version) says so. A CVE without a fix that is not on KEV is not shown (Ubuntu
lists thousands as "might be affected"); neither is a waiting fix below the thresholds (unattended-upgrades installs it
the next night). The "waiting" days count per CVE and package from the first run that saw it, kept in the cache's
state: a newer fix does not restart them, and neither does a run without usable data.

**Installed** packages come from `dpkg-query`: installed, held, and those whose files are on disk though dpkg did not
finish (half-installed, unpacked, half-configured, triggers) all count; a status it does not know is `cannot check`.
Versions are compared in dpkg's own order.

**The kernel** is judged by the running one only (`uname -r`), never by other kernels, headers or modules that are
installed:

- Ubuntu: the OVAL file's own kernel tests (each kernel flavour's release pattern, and its fixed version). The flavour
  is the source package of the running kernel's `linux-modules-<release>`; a release that no flavour matches (a WSL,
  mainline or custom kernel), or several match and the packages do not say which, is the note `kernel: not checked`;
- Debian: the running kernel's `linux-image-<release>` (from `linux-signed-*`) is matched as the source `linux` the
  OVAL file names; none installed is the note.

A kernel line says `and restart`, and its waiting days count per kernel flavour, so booting a newer kernel that is
still behind keeps them. Livepatch is not read: a kernel CVE that a live patch already covers still shows until the
restart (the restart policy's planned window on a live machine).

**Data**, each downloaded at most once a day into `/var/cache/update-policy-exposure/`, with a size cap
(`maxFeedMb`), a timeout (`timeoutSeconds`), the server's ETag / Last-Modified, https only (a redirect to anything
else is refused) and a sha256 of the stored copy (a copy that does not match is no copy):

- the distribution's OVAL file: Ubuntu's `com.ubuntu.<codename>.cve.oval.xml.bz2` (security-metadata.canonical.com)
  or Debian's `oval-definitions-<codename>.xml.bz2` (debian.org), by `/etc/os-release` (`ovalUrl` to use another
  copy). Debian writes "no fixed version" as "less than 0:0", and uses the same form for some entries it judged not
  to affect the release, which the file cannot tell apart: such a KEV line says "has no fixed version listed by
  Debian" and that an ignore entry is the way out when it does not apply;
- CISA's KEV JSON (`kevUrl`);
- FIRST.org's daily EPSS file (`epssUrl`, about 3 MB): every CVE's score, so nothing about this machine is sent
  anywhere. The OVAL URL names the release codename; that is all a server learns.

**A feed that changed** never reads as all clear. A download goes to a temporary file and is read by its own reader
before it replaces the kept copy; it is refused, the old copy kept and the reason a `cannot check` line, when:

- it is not the format (an OVAL test kind, state operation, object or variable the reader does not know; fewer than
  90% of its package tests naming a package; no `vulnerabilities` list; no `cve,epss,percentile` header);
- it holds fewer entries than an absolute floor (OVAL 1,000 package advisories, KEV 500, EPSS 100,000), or under half
  the kept copy's (the OVAL file's package advisories and kernel entries each on their own, so a big loss of one is
  not hidden by the other). A feed that really shrank for good is accepted once it reads cleanly with the same
  smaller counts on 3 days in a row; that day says `drift: … the feed shrank … accepted`;
- it is larger than `maxFeedMb`, or than `maxXmlMb` once decompressed, or one entry holds over 500,000 elements.

The OVAL file is read as a stream, every finished entry is dropped, and of the kernel entries only those of the
running kernel are kept (a real file: about 265 MB for noble, 375 MB for jammy). A kernel entry it cannot read (its
version or the pattern that reads `uname -r`) is a format error too. The unit has `MemoryHigh=768M`, `MemoryMax=1G`
and low CPU and IO weights, so a hostile feed cannot take the machine's memory. A fault in the check itself is a
`cannot check` report, never a missing one.

Other package systems (rpm, apk) fit in as one more entry of `ECOSYSTEMS` in `lib/updatepolicy/exposure.py`: their
installed list, version order and data source.

**It runs as no one in particular:** the unit uses systemd's `DynamicUser=` (a user made for the run, the cache
folder its only writable place); only the alert step after it (`update-policy exposure-alert`, `ExecStopPost=+`)
runs as root, so the alert command can read a root-only file. It needs no secret.

| Key                       | Default | What                                                                                            |
| ------------------------- | ------- | ----------------------------------------------------------------------------------------------- |
| `exposure.enabled`        | `false` | run the check (the timer runs either way; off, it does nothing)                                 |
| `exposure.epssMin`        | 0.1     | a waiting fix with a CVE at this EPSS or above is shown at once                                 |
| `exposure.fixWaitingDays` | 3       | a waiting fix is shown once it has waited longer than this (as this check first saw it)         |
| `exposure.staleDays`      | 3       | a cached feed older than this is drift                                                          |
| `exposure.maxFeedMb`      | 64      | the size cap of one download                                                                    |
| `exposure.maxXmlMb`       | 1024    | the size cap of the OVAL file once decompressed                                                 |
| `exposure.timeoutSeconds` | 60      | the timeout of one request                                                                      |
| `exposure.ovalUrl`        | `""`    | another `https://` copy of the distribution's OVAL file                                         |
| `exposure.kevUrl`         | `""`    | another `https://` copy of the KEV JSON                                                         |
| `exposure.epssUrl`        | `""`    | another `https://` copy of the daily EPSS file (gzip CSV)                                       |
| `exposure.ignore`         | `[]`    | `{"cve": "CVE-…", "reason": "…", "until": "YYYY-MM-DD"}`: not shown until that date, then drift |

**Runs again, stops half-way, old or empty cache, a feed format change:**

- runs again the same day: no download (once a day), the same lines; the next day only a changed feed is
  downloaded. Two runs at once: the second finds the cache's lock held and does nothing; the report is written
  before the lock is let go;
- stops half-way (a timeout's SIGTERM runs no cleanup): every write goes to a temporary file and is renamed whole;
  the next run first removes temporary files a killed run left. A stop between a copy and its meta leaves a copy that
  does not match its checksum: no copy, so `cannot check` until the next download;
- old or empty cache: no copy is `cannot check` (never all clear); a broken meta or state starts again from empty (a
  waiting fix is then dated from today); a copy older than `staleDays` is still read and is drift. A cache of the
  first format is taken over: its per-CVE EPSS file is removed and its waiting days are kept;
- a feed format change: see "A feed that changed": the old copy stays and the line names the feed.

## The temp folder at boot

Ubuntu empties `/tmp` at every boot (`D /tmp` in `/usr/lib/tmpfiles.d/tmp.conf`): `systemd-tmpfiles-setup.service`
deletes it file by file, and the boot waits for it, with no network, no ssh and no CI runner until it is done. A
`/tmp` of two million entries on a hard disk took an hour. So a restart this kit makes would take the machine away
for as long as its `/tmp` is big.

`update-policy-tmp-aside.service` runs early in the boot, after the local filesystems and before
`systemd-tmpfiles-setup.service`. It renames the old `/tmp` in one step to
`/var/lib/update-policy/tmp-trash/<time>-<boot id>` (same filesystem) and makes a new `/tmp` with the old one's
mode and owner; tmpfiles then finds it empty. `update-policy-tmp-trash.service` deletes the trash after the boot
(`Type=exec`, so the boot never waits for it), at idle CPU and disk priority, without following a link a user left
in it. `/tmp` is still empty after each boot, as before.

`tmp-aside` takes `/tmp` only while nothing of this boot can use it: it refuses (exit 2) once
`systemd-tmpfiles-setup` ran in this boot, so running it by hand on a live machine does nothing. It leaves `/tmp` in
place, and tmpfiles empties it as before, when `/tmp` is a mount point (a tmpfs) or holds one, is a link, is empty,
or the rename fails (the trash folder on another filesystem): it never makes a boot slower. Proof without a
restart: `systemctl show -p Before update-policy-tmp-aside.service` names `systemd-tmpfiles-setup.service`, and
`update-policy tmp-aside` on the running machine says `refused`.

Keeping `/tmp` small in the first place is the job of whatever writes to it and of
[fork-cleaner](../cleaner/README.md) (`tmp` and `agent-scratch`); this only keeps a big one from holding the boot.

## Install

As root, from a commit on the fork's protected `ci-release` branch (the shared
[bootstrap](../common/bootstrap.sh) refuses anything else). Placeholders in CAPITALS. Write the machine file's
`update-policy` section (and its `"alert"` section) first.

```
curl -fsSL https://raw.githubusercontent.com/FORK_OWNER/FORK/RELEASE_SHA/fork-kit/common/bootstrap.sh -o /root/fork-kit-bootstrap.sh
sh /root/fork-kit-bootstrap.sh --kit update-policy --repo FORK_OWNER/FORK --sha RELEASE_SHA --timer
update-policy status && update-policy idle; update-policy test-alert; update-policy baseline
```

`--timer` takes restarts over in an order that never leaves the machine with neither policy:

1. it writes the system units `update-policy.service` and `.timer` (every 5 minutes),
   `update-policy-baseline.service` and `.timer` (daily), `update-policy-exposure.service` and `.timer` (daily),
   `update-policy-boot.service` (once after each boot), `update-policy-logins.service` (all the time),
   `update-policy-hold.service` (started by the tick only) and `update-policy-tmp-aside.service` and
   `update-policy-tmp-trash.service` ([the temp folder at boot](#the-temp-folder-at-boot))
   to `/etc/systemd/system/`, runs `systemctl daemon-reload`, enables and starts the three timers, enables the boot
   units and the follower and restarts the follower, so it runs the release just installed. If that fails, it stops
   there: unattended-upgrades' own restarts still apply;
2. only then it writes `/etc/needrestart/conf.d/zz-update-policy.conf` ([needrestart](#needrestart)) and
   `/etc/apt/apt.conf.d/zz-update-policy`: `Unattended-Upgrade::Automatic-Reboot "false";`.
   Its name sorts after the numbered files, so it wins over an `Automatic-Reboot "true"` there
   (`50unattended-upgrades`, a hand-made `99-reboot`); not over a later file (`zzz-local`) or `/etc/apt/apt.conf`,
   which apt reads last. Updates still install as before;
3. it reads apt's effective value (`apt-config dump`) and **fails** while it is not false, naming the cause; remove
   that line and run again. `--force` installs anyway (the tick then alerts `apt-restarts` once a day).

A file at one of those paths that the kit did not write (its first line says so) is refused, never overwritten.
Files: `/usr/local/libexec/update-policy/versions/<sha>/` (code, with `MANIFEST.sha256`), the link `current`,
`/usr/local/bin/update-policy`, `/usr/local/sbin/update-policy-install`, `/etc/update-policy/config.json` (only
whether `--timer` is on) and `installed.tsv`; the tick's state in `/var/lib/update-policy/`.
`update-policy-install self-check` reports drift of the installed files. Upgrade: the bootstrap with the new sha.
`uninstall` stops the follower first (its code is in use while it runs, and uninstall refuses code in use), and
starts it again when it refuses for another reason.

**Every release, by itself:** give the machine's [fork-align](../gardener/README.md#fork-align-every-repository-and-machine-on-the-latest-release)
section a `kits` entry, so its hourly root timer installs each new release and judges it by the self-check (and puts
the one before back when that fails):

```json
{
  "dir": "update-policy",
  "args": ["--kit", "update-policy", "--timer"],
  "selfCheck": ["update-policy-install", "self-check"]
}
```

## Turn it off

- **Failed-login alerts only:** `systemctl disable --now update-policy-logins.service`; the daily baseline check
  reports it.
- **For a while** (no restarts, and no alerts but failed logins): `systemctl disable --now update-policy.timer`. Restarts then stop
  altogether (unattended-upgrades still does not restart by itself); the daily baseline check reports the timer
  `installed but disabled, not enabled`.
- **Back to unattended-upgrades' own restarts:** the bootstrap with `--no-timer` (or `update-policy-install install
  --source /usr/local/libexec/update-policy/current --sha CURRENT_SHA --no-timer`). It removes the apt and
  needrestart files first, so unattended-upgrades' own `Automatic-Reboot` and needrestart's own restarts apply again,
  then stops, disables and removes the units.
- **Remove:** `update-policy-install uninstall`: the same, then the code, the state and the exposure cache.

## Runs again, stops half-way, old or empty state

- **Runs again:** the installer changes nothing when nothing changed (it enables the units again, which systemd
  takes as a no-op). Two ticks at once: the second finds the lock (`/var/lib/update-policy/lock`) held and does
  nothing. In one window, looks wait `retryMinutes`, and each alert is sent once (`apt-restarts` once a day).
- **Stops half-way, installer:** the shared steps (any step, then run again). The units are written and enabled
  before the apt file, so a stop in between leaves unattended-upgrades' own restarts on; a failed `systemctl` or an
  apt value that is not false fails the run before it is recorded, and the next run finishes it.
- **Stops half-way, tick:** killed before it writes the state: nothing happened, the next tick looks again. Killed
  after it (or systemctl said yes and no restart came): no second restart in that window, and 10 minutes later the
  same boot id is one `restart-failed` alert; the next window tries again.
- **Stops half-way, hold:** however the hold service ends (killed too), systemd runs `update-policy release` after it;
  a release that fails fails the tick, and every tick tries it again. Killed while a restart is still due, the next
  tick starts it again. The record of what it stopped is written before each stop and lives in `/run`: a machine that
  was off or restarted has none, and its runners are up (they are stopped, never disabled). A record that cannot be
  read starts every runner of the machine file. During a shutdown nothing is started. With the timer turned off the
  hold still ends with the window. Uninstall and `--no-timer` end it.
- **Old, broken or missing state:** read as empty and said in the journal; the worst it costs is one more look or
  one more alert, and a pending restart dated from the file's time once. A restart already made in this window is
  still known from the boot time.
- **needrestart:** not installed: its file is written anyway and read once it is. An older file of the kit is
  replaced on the next install; one someone else wrote at that path (even empty) is refused and kept; one changed by
  hand is drift in `update-policy-install self-check` until the installer runs again. It is read anew at every
  needrestart run, so nothing is kept from one run to the next.
- **Existing unattended-upgrades config:** kept as it is; only `Automatic-Reboot` is overridden while `--timer` is
  on, and checked on every tick. The kit never turns updates on or off; the baseline check reports when they are
  off.
- **No machine file, or no section:** the tick restarts nothing and logs the reason (at most once an hour while a
  restart is pending); `idle`, `status` and `baseline` say so and exit 1. With `--timer` on, unattended-upgrades
  does not restart either, and no alert can go out (the alert command is in that file): fix the file, or install
  with `--no-timer`.
- **The watch and the follower:** what the watch alerted is kept in the state (`watch`: each finding and when);
  lost state costs at most one more alert per finding. The follower's `logins.json` holds only the time of its last
  alert; lost, a spike still in the window when it starts again can be one more alert. One follower at a time
  (`logins.lock`): a second one started by hand finds it held and ends.
- **Clock and time zone:** the window is computed in `timeZone` on every tick, so a daylight saving change or a
  machine clock in UTC moves nothing. A start time the clock skips moves later by the gap; one it passes twice is
  the first.
- **Boot, stops half-way:** a boot that stops after `tmp-aside` renamed `/tmp` but before it made the new one gets
  `/tmp` from tmpfiles (`D /tmp`); the trash keeps what was moved, and the next `tmp-trash` deletes it. A
  `tmp-trash` stopped half-way (shutdown) goes on after the next boot.

## Tests

`tests/*.test.py`, run with `python3 -I -B fork-kit/update-policy/tests/NAME.test.py` from the repository root:
fake cgroups, `/proc`, sockets and programs in a temporary folder, a fixed clock; `exposure.test.py` reads small
recorded cuts of Ubuntu's and Debian's OVAL files and of the KEV list (`tests/fixtures/`) through a fake web. No root,
no systemd, no network. Each file ends with a red check that breaks each rule in a copy of the code (or the
installer) and shows its test then fails. What every kit's installer does is tested in
[kit_install.test.py](../common/tests/kit_install.test.py); `install.test.py` covers this kit's own files;
`needrestart.test.py` loads the needrestart file with a copy of needrestart's loader (needs `perl`) and, where
needrestart is installed, with needrestart itself, both with a fake `systemctl`.
