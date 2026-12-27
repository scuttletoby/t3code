# clock: one time daemon per clock, and an alert when the clock is wrong

`clock-check`, run every 10 minutes, asks a few public time servers what time it is and alerts once, through the
machine's alert channel, when the clock is more than `limitSeconds` (default 1 s) off. It also checks that the
machine's time daemons are set up for its role. `clock-install` sets up that role: which one daemon owns the clock.
`windows/set-w32time.ps1` makes a Windows host keep its own clock right, which every WSL distro on it follows.

## Why

On one Windows host the Windows Time service (w32time) was set to start by hand (a trigger start that never came),
so the host ran 11 s ahead. Its WSL distros then had four daemons fighting over one clock:

- The WSL kernel (`hv_utils`, implicit time sync) steps the guest clock forward to the host's time when the guest
  is 5 s or more behind. It samples about every 5 s and only ever moves the clock forward.
- `systemd-timesyncd`, which Ubuntu enables in every WSL distro
  (`/usr/lib/systemd/system/systemd-timesyncd.service.d/wsl.conf`), stepped it back to real (NTP) time.
- All distros of one WSL VM share **one kernel and one clock**, so a timesyncd in each distro steps the same clock.

The clock swung by ±11 s and ±22 s and tests that measure time failed in CI. The root fix has three parts:

1. The host keeps real time: w32time starts automatically and has real NTP peers (`set-w32time.ps1`).
2. **Exactly one** daemon owns the VM's shared clock and follows the host (role `owner`, chrony reading the
   Hyper-V clock device); every other distro runs none (role `follower`).
3. A check alerts when the clock drifts over 1 s (`clock-check`), so a stopped w32time is found in minutes.

The kernel's implicit sync alone cannot hold 1 s: it acts only from 5 s behind, never when the clock is ahead, and
a guest drifts by itself (about 6.5 ppm measured, half a second a day).

## Roles

The machine file's `"clock"` section picks the role (fork-kit/common/README.md):

| Role       | Where                                                  | What `clock-install` does                               | What `clock-check` checks                                                       |
| ---------- | ------------------------------------------------------ | ------------------------------------------------------- | ------------------------------------------------------------------------------- |
| `owner`    | One distro per WSL VM (any Hyper-V guest with the PHC) | Runs chrony on its own settings: `/dev/ptp_hyperv` only | chrony active, `Leap status: Normal`, the PHC refclock selected, no net sources |
| `follower` | Every other distro of that WSL VM                      | Stops, disables and masks timesyncd and chrony          | No time daemon running                                                          |
| `system`   | Any other Linux machine, a Mac, or no section at all   | Changes nothing (gives back what the kit masked before) | `timedatectl` says `NTPSynchronized=yes` (Linux; on a Mac the offset only)      |

**One owner per WSL VM.** All distros of one Windows user share one VM. Pick the distro that runs longest (the one
with your services) as the owner and make every other distro a follower. Two owners do no harm (both follow the
same host clock) but waste work; a timesyncd anywhere in the VM is the bug this kit fixes. A distro that is not
running cannot step the clock, so the owner must run whenever the others do: if it may be stopped while another
distro runs, make that other distro the owner instead, or make both owners.

**How the owner runs chrony.** It installs chrony if it is missing (`apt-get update`, then `apt-get install
chrony`; apt removes systemd-timesyncd with it, and the kit masks timesyncd too). It writes its own chrony settings
to `/etc/chrony/fork-clock.conf` and a drop-in `/etc/systemd/system/chrony.service.d/fork-clock.conf` that starts
chronyd with `-f` on that file, with `Restart=on-failure` every 5 s. The packaged `/etc/chrony/chrony.conf` (its
pool sources) is never read and never edited, so package updates, unattended ones too, go through untouched.
The drop-in skips the package's start script on purpose: WSL2 counts as a container there, so Ubuntu's
`chronyd-starter.sh` would add `-x` and chronyd would never set the clock. The owner check reads the running
chronyd's command line and reports one without `-f /etc/chrony/fork-clock.conf`, or with `-x`. A machine that ran
the kit's first layout (#2166: a `conf.d/fork-clock.conf` and its pool lines commented out with `#fork-clock# `)
gets both undone on its next install run, whatever the role: `chrony.conf` is then byte for byte the package's.

**Leaving the owner role in WSL.** Installing chrony removed systemd-timesyncd, so `system` there gives back
nothing that keeps time except chrony on its packaged settings (network pools). For the distro default, reinstall
systemd-timesyncd (`apt-get install systemd-timesyncd`, which removes chrony) or remove chrony.

**Why chrony steps (`makestep 1.0 -1`).** The owner steps the clock whenever it is more than 1 s off and slews
below that. After sleep or `wsl --shutdown` the guest is often seconds or hours behind: slewing 10 s at chrony's
fastest rate (83 ms/s) takes two minutes of wrong time. The kernel and chrony then both step to the same host time,
so they agree instead of fighting, and chrony keeps the clock well inside 5 s, where the kernel never acts.

## Settings

| Key            | Default                                                  | What                                                     |
| -------------- | -------------------------------------------------------- | -------------------------------------------------------- |
| `role`         | `system`                                                 | `owner`, `follower` or `system` (above)                  |
| `limitSeconds` | 1.0                                                      | The largest offset that is fine (0.05 to 60)             |
| `servers`      | `time.cloudflare.com`, `time.google.com`, `pool.ntp.org` | 2 to 10 time servers (host names)                        |
| `unknownRuns`  | 3                                                        | Runs in a row with fewer than 2 answers before it alerts |

Examples (`/etc/fork-kit/machine.json`; a Mac uses `/Library/Application Support/fork-kit/machine.json`):

```json
{"version": 1, "clock": {"role": "owner", "limitSeconds": 1.0}}
{"version": 1, "clock": {"role": "follower"}}
{"version": 1, "clock": {"role": "system"}}
```

## What it checks and tells

Each run asks every server once (SNTP, 3 s timeout each, all at once) and takes the **median** offset of the answers.
A reading over the limit is read again 15 s later in the same run and the second one decides, so the seconds after a
resume, before the clock is stepped, never alert. With fewer than 2 answers the reading is `unknown` (no network, a
firewall): that alerts only after `unknownRuns` such runs in a row, and an unknown run never ends or changes an open
alert. Over the limit, or a role check failing, alerts once per episode (event `clock-wrong`) and exits 1; the first
good run after ends the episode (said in the journal). An episode is its set of reasons (drift, unknown, each role
problem by a fixed name): a drift that changes size, or network sources at other pool addresses, stays one alert. The
alert says how far the clock is behind or ahead of real time. A broken machine file or state alerts once (event
`check-failed`) and exits 2. Without an alert section, episodes are in the journal only. Each run prints one line, for
example:

```
clock-check: offset +0.001 s, 3/3 servers answered, limit 1 s; role owner: chrony leap Normal, selected PHC0; ok
```

`clock-check status` prints the same and changes nothing. To have the daily gardener watch the timer, add
`fork-clock-check.service` to its units check (the gardener's machine-file section).

## Install

**Linux and WSL**, as root, from a release commit (fork-kit/common/bootstrap.sh), after the machine file has the
role:

```
sh fork-kit-bootstrap.sh --kit clock --repo OWNER/FORK --sha RELEASE_SHA
```

It installs `clock-check`, its timer (`fork-clock-check.timer`, every 10 minutes, `Persistent=true`; `--no-timer`
leaves it out) and the role, then prints what changed. To change role, edit the machine file and run
`clock-install install` again. `clock-install uninstall` removes the kit and gives back what it masked. On WSL,
`systemd=true` must be on in `/etc/wsl.conf` (the Ubuntu default).

**macOS**, as root from a checkout of a release commit: `sh fork-kit/clock/macos/install.sh` (a launchd job every
10 minutes; `uninstall` removes it). macOS keeps its own time (`timed`), so the role is always `system`.

**Windows** (the host of WSL distros), in an elevated Windows PowerShell:

```
powershell -ExecutionPolicy Bypass -File fork-kit\clock\windows\set-w32time.ps1
```

It sets w32time to start automatically (no trigger start), peers `time.cloudflare.com,0x9 time.windows.com,0x9`
(`-Peers` overrides), polls them every 1024 s (`SpecialPollInterval`, the `0x9` flags), restarts w32time, forces a
sync and prints the status and one offset reading. It always restarts w32time: a running one may be the one-shot run of
the `SynchronizeTime` task (`sc start w32time task_started`), which stops by itself after its next sync. It exits 1 if
w32time does not still run 10 s after the last step. Not elevated, it changes nothing and exits 1. Run it before giving
any distro the owner role.

It is safe to run again: each step reads first and changes only what differs (the start type only when it is not
Automatic, the trigger start deleted only when there is one, as `sc.exe triggerinfo w32time delete` fails with 87 when
there is none). It waits for a starting or stopping w32time to settle before the restart and for Running after it,
each with a 60 s limit and a clear error. `tests/check-set-w32time.ps1` proves it on a GitHub-hosted Windows runner (workflow
Fork kit Windows, on each pull request that changes `windows/` or that script): a first run, a second run, w32time stopped, running,
stopped half-way (no trigger, start still manual) and settings in but stopped; every run must exit 0 and leave w32time
Running, Automatic, without a trigger and with the kit's peers and poll values.

## The state question

- **Runs again**: the installer writes only what differs, restarts chrony only when its settings changed (or a restart
  is still owed, below) or it does not run, and masks only what is not masked yet; a second run prints nothing
  changed. The check is one step of the same count each run (state in `/var/lib/fork-clock/state.json`, written whole
  or not at all, one check at a time under a lock).
- **Stops half-way**: every install step can be run again. The kit writes the list of units it masks before it
  masks them, so a later role change gives back exactly those. Before it changes or removes either chrony file it
  writes `/etc/fork-clock/chrony-restart-pending`, and removes it only once chrony has restarted and runs (or, as a
  follower, is stopped): a run stopped between the change and the restart restarts chrony on the next run. The check
  saves its state before it sends an alert and marks the alert sent only after: a run stopped in between alerts on the
  next run.
- **Sleep and resume**: the guest wakes behind. The kernel steps it forward and chrony steps it on its next reading
  (every 8 s); the timer is `Persistent`, so a check missed during sleep runs at once. A reading over the limit is
  read again 15 s later and only a second one over it alerts, so a resume does not alert.
- **`wsl --shutdown`**: the VM starts again from the host's time. systemd starts chrony in the owner (followers
  stay masked). If the host clock device appears a little after chrony starts, chrony fails and systemd starts it
  again every 5 s until it is there. Nothing else is kept between boots except files.
- **Windows reboot**: w32time starts by itself (no trigger), syncs, and the VM starts from the host's time.
- **Big existing offset**: the owner steps any offset over 1 s at once (`makestep 1.0 -1`), so the clock is right
  within one chrony reading. If the host itself is wrong, the check alerts: fix the host (`set-w32time.ps1`).
- **Empty or missing machine file** (or no `clock` section): role `system`, which changes nothing, and the check
  runs with the default servers and limit. A broken machine file is refused by the installer and alerted once by
  the check.
- **PHC device missing**: the installer refuses role `owner` before changing anything (not a Hyper-V guest, or a
  kernel without `hv_utils`); pick `follower` or `system`. If the device goes later, a running chrony keeps going
  without a source and the clock runs free: the check alerts on the role (no PHC selected, not synchronised) and on
  the offset once it is over the limit. A chrony started without the device fails, and systemd tries again every
  5 s.

## Limits

- Role `owner` installs chrony with apt (Debian, Ubuntu). Its drop-in starts `/usr/sbin/chronyd $DAEMON_OPTS -f
  /etc/chrony/fork-clock.conf` in place of the package's start command (Ubuntu's `chronyd-starter.sh`, which only
  adds `-x` in containers, and WSL2 counts as one).
- `$DAEMON_OPTS` (from `/etc/default/chrony`; Ubuntu's is `-F 1`) still reaches chronyd. A `-x` put there leaves the
  clock alone, and the owner check reports it (`chrony-args`).
- The owner trusts the host: it follows the Hyper-V clock, not the internet. The check against public servers is
  what catches a wrong host.
- The check needs outbound UDP 123. Behind a firewall that blocks it, every run is `unknown` and it alerts after
  `unknownRuns` runs: open the port or list reachable servers.
- It only tells about the offset; it never changes the clock itself.
