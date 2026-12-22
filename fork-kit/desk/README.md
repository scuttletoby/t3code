# desk: a desktop's side of a fork fleet desk pool

Turns a Linux machine (or WSL2 on Windows) into one pool of the fork fleet: the desk agent dials out to the
always-on host over ssh, and the dispatcher there starts one-job runners on this machine through it. Everything
the fleet runbook ([.github/fork-fleet.md](../../.github/fork-fleet.md), "The desktop's side") lists by hand,
done by one installer, with a PASS/FAIL check and an uninstall.

## From nothing to a working pool

1. The project: a desk pool entry in its fleet config ([fork-fleet.md](../../.github/fork-fleet.md), "The desk
   link", has a made-up one), released to its protected release branch.
2. The always-on host, once: host step 3 of the runbook ("The fleet files") again, from a main commit of the
   project's repository that has the pool entry (another project points that step's `base` at its own repository;
   it installs the desk link, the seed tool and the key tool); then the desk-link user and its socket
   folder, and one dispatcher unit for the pool ("The desk link").
3. The desktop: the machine file below, then the install (on Windows: [the starter](#windows-wsl2)).
4. The always-on host: add the key the install printed, with `fork-fleet-desk-key.py add POOL`.
5. The desktop: `desk-install check` says ALL PASS. The dispatcher has no "link is up" line: the pool works
   when its first job starts a runner on this machine (the dispatcher logs `RUNNER: started for JOB, attempt N`).
   A pool that was left alone for more than one pass logs `fork-fleet: pool POOL answers again, after N passes left
   alone` when it comes back; one missed pass then an answer logs nothing.

## The machine file

The facts of this machine go in the `desk` section of `/etc/fork-kit/machine.json` (root-owned; see
[common](../common/README.md)). Made-up example:

```json
{
  "version": 1,
  "desk": {
    "pool": "pc",
    "host": "fleet-host.example",
    "hostKey": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI...",
    "slots": 2,
    "reserveMb": 4096
  }
}
```

`pool` must be a pool in the fleet config that is installed (the release's own has `pc`; a project's
`--fleet-config` has its own pools); `host` and `hostKey` are the always-on host and its ssh host key
(on that host: `cat /etc/ssh/ssh_host_ed25519_key.pub`, without the comment). Optional: `port` (22), `user` (`fleet-desk`), `slots` (1, at most 8; one
runner user each), `reserveMb` (memory the launcher keeps free for the owner), `netBase` (`10.N`, the runners' network,
default `10.204`: pick another when this machine's network already uses it), `freeCommand` (a free/v1 script,
[FREE.md](../common/FREE.md): `fits` then also needs it to answer free; the kit installs an example as
`/opt/fork-fleet/free-memory`; default none, the memory rule alone), `jobMemoryMaxMb`, `jobMemoryHighMb` and
`jobCpuQuota` (each job's MemoryMax, MemoryHigh and CPUQuota in percent, 100 = one CPU: the launcher's
`JOB_MEMORY_MAX_MB`, `JOB_MEMORY_HIGH_MB` and `JOB_CPU_QUOTA`; default none, the launcher's own: MemoryMax is then
(MemTotal - `reserveMb`) / `slots` and a job sees every CPU, so set them from a measured job's peak, not the slot count).
Install checks them against this machine's MemTotal, read as the launcher reads it, and refuses by key name, writing
nothing: a `reserveMb` under `slots` x max (a job may grow to its max, and the reserve covers that), a `reserveMb` +
the biggest `memory_mb` a desk pool holds (4096: `pc`'s `job_memory_mb` keeps lint and build off it) above MemTotal (no job could start), or a high above the max each
job gets (the given max, else the launcher's (MemTotal - `reserveMb`) / `slots`; `reserveMb` unset is the launcher's 2048).

## Install, check, uninstall

As root, from the fork's protected release branch:

```sh
sh bootstrap.sh --repo OWNER/REPO --sha RELEASE_SHA [--fleet-config /path/to/project/fork-fleet.json]
sh bootstrap.sh --repo OWNER/REPO --sha RELEASE_SHA --release-fleet-config   # back to the release's own
/opt/fork-fleet/desk-install check        # every line PASS, then ALL PASS
/opt/fork-fleet/desk-install uninstall
```

The jobs need `python3-yaml` on the desktop (workflow reads in `job-changed` and the fork's tests); the Windows
starter installs it, on a plain Linux desktop install it yourself. `check` has a `pyyaml` line for it. The rest
the project's jobs need (this fork's: [fork-fleet.md](../../.github/fork-fleet.md), "What jobs need on the host")
neither the kit nor the Windows starter installs: install it on the desktop (in the distro on WSL2) before the
pool takes a job, or those jobs fail there.

`--fleet-config` is the project's fleet config (its pools); without it the release's own is used. It must be in a
folder only root (or you) can write; a link is followed, and the folders of both the link and the file it names are
checked. The project's is kept in `/etc/fork-fleet/fleet-config.json` and the choice is
recorded before any file is swapped, so a later install of a new release keeps it, even after a stopped run;
`--release-fleet-config` goes back to the release's own. Install prints the desk key's public half: add it on
the always-on host with `fork-fleet-desk-key.py add POOL`. The first runner template is made in the background by
the refresh timer; `check` says FAIL for `template` until it is there.

`check` only reads: the installed files against their manifest (text, root owner and mode), the folders' and the desk
key's (both halves) modes and root owner (not a link), the project's fleet config against the installed one, each
unit against the release's (header plus `/opt/fork-fleet/units/UNIT`, mode and root owner), a restart a stopped
install still owes, systemd drop-ins that change the kit's units, every wall of this OS (`fork-fleet-walls.py
describe`), the agent's settings, the units (and the seed service's last result), the template, the settings files
against the machine file (text, mode and root owner), the runner users (each must exist, have no login shell, a
locked password, a uid other than 0, its own group only (the main group is the group named after the user, and no
other), no home that is there (`/nonexistent`) and no line in `cron.allow`/`at.allow`; and it names a user the kit
made that a smaller `slots` no longer uses) and IPv4 forwarding.

A `fork-runner-N` user made by hand before the install is used, but only when it passes the same checks (no login
shell, locked password, uid not 0, its own group only, no home that is there, not in an allow file; the launcher
refuses uid 0 and more than one group at each job start, and install and `check` also refuse a main group that is
not the user's own, such as gid 0 from `useradd -g 0`): otherwise install refuses before changing anything and
names the fix (`usermod -s /usr/sbin/nologin`, `passwd -l`, `gpasswd -d`, `usermod -d /nonexistent`). A
`/opt/fork-fleet`, a folder in it (`template`, `units`, `fork-fleet-walls`, and any other the installed manifest
names), `/etc/fork-fleet` or desk key (either half) that is a link or not owned by root (a hand setup) is refused the
same way, not followed or fixed. The folders above them (`/opt`, `/etc`, `/etc/systemd/system`) are not checked:
they are the system's, root-owned on a stock system, and a user who could write them could already change what root
runs; keep them root's. One install or uninstall runs at a time (a lock on
`/etc/fork-fleet`, which only root can open); a second one is refused.

The seed timer (`t3code-fleet-seed.timer`) fetches the pool's warm caches, if its fleet config lists any, into
`/var/lib/fork-fleet/seeds`, which jobs see read-only ([fork-fleet.md](../../.github/fork-fleet.md), "Seeds").
A torn seed is tried again after about 1, 2, 4, 8, 16, then 24 hours (up to an hour later: the timer's random delay),
or at once when the host offers another copy, but that only once per wait (a host that remakes the seed every hour
still meets the back-off: the next wait doubles, but runs from the last try that waited, not from the early try), so
a fix made right after another new copy waits for that doubled wait, up to 24 hours; one torn on every try for more than a day makes each run that reads the host's list exit
1, so `check` shows the seed service's last run as failed (a run that cannot write the record, a full disk, exits 1
too). `/var/lib/fork-fleet/seeds/.torn.json` names it and the host's reason (jobs can read that file
too); a run without the host's list leaves it as it is and exits 0, so a host that stays down shows in `check` only
as seeds that age out.

## A Linux desktop (not WSL)

The same install, as root on the desktop itself. What the Windows starter does inside its distro is yours to do:

- **The system.** systemd as PID 1, kernel 5.8 or newer, `/sys/fs/cgroup` cgroup2 only, not in a container: the
  `linux` walls ask for these and more, install fails naming the wall that refuses, and `check` lists every wall.
- **The fleet's packages.** On Debian or Ubuntu: `apt-get install python3 python3-yaml nftables iproute2 curl
  ca-certificates openssh-client tar` (the starter's list); elsewhere the same tools.
- **The jobs' packages.** As above: the project's list, by hand.
- **Its networks.** `netBase` (default `10.204`, a /16) must be a range this machine does not use: `ip -4 route`
  shows its LAN, Docker bridges, VPN and libvirt networks.
- **Its firewall.** The kit brings its own nft table and, where Docker runs, its two rules in Docker's
  `DOCKER-USER` chain. Another firewall that drops forwarded traffic, such as ufw once enabled (its
  `DEFAULT_FORWARD_POLICY` is `DROP`) or firewalld (on by default on Fedora), drops the runners' traffic too, and
  jobs fail at their first download. Prove it after the install and after every firewall change with `check-net`,
  run on the desktop (the link never carries it), as in the runbook's host step 6: the URL line must say ok. When
  it does not, let that firewall forward traffic from and to the runners' links (`ffh-*`). That opens nothing more
  to jobs: the kit's own table rejects their private and this machine's addresses first, a reject is final in
  nftables, and `check-net`'s HOST:PORT lines prove it.
- **Sleep.** While the desktop sleeps or is off its pool is down and `route` sends its jobs elsewhere. A job that
  was running loses its runner; in `auto` mode the sweep re-runs that run on GitHub-hosted runners, as for any
  lost runner.
- **Boot.** The kit's units start at boot, with nobody logged in: there is nothing like the starter's logon task.

## Windows (WSL2)

[windows/start-desk.ps1](windows/start-desk.ps1) does the Windows side and then this kit inside one WSL2 distro.
Save the machine file on Windows, then in a normal (not administrator) Windows PowerShell window:

```powershell
powershell -ExecutionPolicy Bypass -File start-desk.ps1 -Repo OWNER/REPO -Sha RELEASE_SHA -MachineFile machine.json
```

It prints the PC's facts and asks before it changes anything; the question lists each `.wslconfig` key it will
change, old value -> new. Before the question it checks the machine file and
`-FleetConfig` exist and refuses a WSL 1 distro of that name (`wsl -l -v`; WSL 1 runs no systemd:
`wsl --set-version DISTRO 2` first). A distro of that name that the script did not make
is named in the question (its whole `/etc/wsl.conf` is replaced) and must be confirmed by typing its name. Then: the
distro (`-Distro`, default `fork-desk`, Ubuntu 24.04, installed with `--version 2`; a run stopped while installing it
leaves a mark in `%LOCALAPPDATA%\fork-desk`, so the next run asks no takeover question, and a broken one names
`wsl --unregister DISTRO`); `.wslconfig`'s `[wsl2]` memory cap (`-MemoryGB`, default
half the RAM, WSL's own default, never under 4 GB: the PC stays its person's, since WSL's page cache fills the VM up
to its cap and is slow to give it back; one that leaves Windows under 2 GB is refused; without `-MemoryGB`, a lower
one already there, set by hand, is kept (one under 4 GB is raised to 4 GB), and a higher one is lowered, so a
higher cap stays only while `-MemoryGB` is given on every run; one
WSL cannot read, such as `26 GB` or `26gb`, is rewritten, since WSL would run on half the RAM), swap (`-SwapGB`, 4), NAT and DNS tunnelling, for every WSL distro (read and written as UTF-8 without a
BOM; a dated copy of the old file is kept, other keys and sections stay; a section header is read as WSL reads it,
so a line WSL rejects, such as `[ wsl2 ]`, starts no section and the key under it is not taken as set; values too: the first line of a key is the one WSL uses, a `# comment` after a value and quotes are dropped, and a line ending in `\` goes on to the next, so a key there is part of that value; a merge WSL would not read as the question says (a lone CR between keys, or a `\` at the very end of the file) is refused and nothing changes; an old `networkingMode` or `dnsTunneling`
line under `[experimental]`, the form before WSL 2.0 that can still win over `[wsl2]`, is removed, and the check
FAILs while one is there; the question lists each change, old -> new, and the file is written only when it lists one,
so "no change" means the file is left alone); the distro's own settings the WSL2 walls
ask for (`/etc/wsl.conf`: systemd on, no Windows drives, programs or PATH; its own `/etc/resolv.conf`; WSL's binfmt
handler masked); one `wsl --shutdown` when one of these changed or the running WSL does not have them yet (PID 1 not
systemd, interop live, Windows drives mounted, `wsl.conf` changed after PID 1 started as far as the VM's clock tells
(`/proc/1/stat` and `btime`; unreadable means restart; the clock skips the PC's sleep, so this alone can miss a change,
hence the mark below), `.wslconfig` newer than the running WSL, more memory than the cap, not NAT, or a `.wslconfig`
or `wsl.conf` change whose shutdown is still owed: one mark in `%LOCALAPPDATA%\fork-desk` for every distro, like
`.wslconfig` itself, written before either change and removed after the shutdown, because WSL's uptime skips sleep),
so a run stopped before its shutdown restarts next time (every WSL distro and Docker Desktop stop); the packages the fleet needs; the
machine file and `-FleetConfig`, if given; this kit's bootstrap; a logon task that keeps the distro running while
the owner is logged in. Last, `desk-install check` and the Windows side's own PASS/FAIL lines (the `[wsl2]` keys);
any FAIL or error exits 1. Safe to run again. `-Uninstall` (needs no `-Repo` or `-Sha`) runs `desk-install uninstall` in the distro, stops and removes the logon
task and names the first `.wslconfig.bak-*` (the file before the first run); the distro and `.wslconfig`
stay (`wsl --unregister DISTRO` removes the distro), and so does an owed shutdown's mark.

Known limits: the `DISTRO.made` mark is per distro name; a run stopped inside `wsl --install`, then that distro
removed by hand and a distro of the same name made by hand, would skip the takeover question once (the mark is gone
after the next run's settings step). The PowerShell parts are tested only where `pwsh` is installed; the in-distro
parts run in the tests on a fake root.

## Runs again, stops half-way, old or empty state

- **Again:** files, settings and units that did not change are not rewritten (a file in `/opt/fork-fleet`, a
  setting or a unit whose mode or owner was changed, or that is a link or a FIFO, is written again as root's (a FIFO is never opened; one at a unit
  path is refused as not the kit's); the folders'
  modes are set back; a linked or foreign-owned folder or key is refused, above), and the agent is not stopped or
  restarted (a restart would end a job it is starting). After a change it is restarted. The agent reads its settings
  only when it starts, so before the first change the record gets a restart-pending mark, cleared after the
  restart: a run stopped in between restarts the agent on the next run. The mark is also set before a new fleet
  config choice is saved, so a run stopped between saving the choice and the swap fails `check` until the next run.
- **Stopped half-way:** the next install ends it. A new release is staged in `/opt/fork-fleet/.kit-stage-*` and
  checked first (gate loads with the fleet config, the pool is in it, `bash -n`, the walls know this OS); a release
  that fails is never installed. Files are renamed in one by one while the agent and the refresh timer are stopped,
  the walls file that pins the launcher (`fork-fleet-walls/linux`) last: a stop before it leaves the old pin, so
  a new launcher fails the walls until the next run ends the swap, and no older walls file meets a newer pin.
  That order alone still lets a new `wsl2` meet an old `linux` (launcher unchanged), so the walls also hold their
  own files to the manifest: `fork-fleet-walls.py`, the launcher, the two files the launcher reads beside itself
  (`fork-fleet-job-paths.txt`, `free_contract.py`) and every file of `fork-fleet-walls/` must be what
  `MANIFEST.sha256` records, none more and none fewer, or they exit 2 and no runner starts. The manifest is written
  only after the last rename (and after the files a release drops are removed), so every mix of those files a stop
  leaves is refused, also after a reboot, until the next run ends the swap. (The kit's other files, such as the
  agent or the gate, are not held to the manifest by the walls; `check` compares them.) A file in
  `fork-fleet-walls/` that the new manifest does not name (one the last release had and this one drops, one a stopped
  install of another release left, or a backup; install says which) is removed by the next install when it is a plain file of root; a link, folder, FIFO or a file of another
  owner is never followed or removed: install names it and fails, and so does `check`, until it is removed by hand.
  After the swap, install runs the installed walls (`fork-fleet-walls.py os`) and fails (exit 1, before the agent
  is enabled, started or restarted; an agent that was already running stays up, but its walls refuse every job) if
  they refuse, naming why, so an install never says "installed" while runners cannot start. `SOURCE` is
  written last, so `check` reports a half-done swap. Users are recorded in `/etc/fork-fleet/desk-kit.json` before they are
  made, so uninstall removes them even after a stop.
- **Old record:** a record that names a project's fleet config while neither `/etc/fork-fleet/fleet-config.json`
  nor the installed copy is there is refused with the fix (`--fleet-config FILE` or `--release-fleet-config`).
- **Old install:** a launcher, `launch.conf`, `desk.conf`, desk key, unit, or a systemd drop-in for one of the kit's
  units (`UNIT.d/*.conf`, also the dash-prefix forms) that this kit did not write is refused before anything changes.
  The type-wide `service.d/` and `timer.d/` folders are not checked: they hold the distribution's defaults for every
  unit (refusing them would refuse a stock system), and only root can write them. Remove the older (by hand) install first, the runbook's steps in reverse.
- **Empty:** `check` before an install says FAIL and writes nothing; `uninstall` with no record does nothing.

Uninstall stops every runner (through the launcher, then `systemctl stop` for any left). While one still runs it
stops there and changes nothing else: the `fork_fleet` nft table, users and record stay; run it again. Then it
removes every `fork-fleet-*` namespace and `ffh-*` link, the nft table, the kit's units, the files of its manifest,
the template, runner copies and seeds, its settings and key, the users it made, and `cron.deny`/`at.deny` when the kit
made them (otherwise the lines it added, for every runner user, also one that was there before). The record goes
last. Anything else in its folders (a file the kit did not make, a drop-in) is kept and named. IPv4 forwarding
stays on until the next reboot.

## Why one flat folder

The other kits keep one folder per version behind one link. The desk agent refuses a launcher or walls file whose
folder path has a link in it (so nobody can point it elsewhere), and every fleet default names `/opt/fork-fleet`, so
this kit installs flat there: changed files are renamed in, a manifest records each hash.
