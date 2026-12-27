# pc-agents: run T3's agents on a Windows PC (in a WSL2 distro of their own) or a plain Linux box, walled in

A PC can take agent work from another T3 (a linked environment, with **Full access**). Full access runs as the PC
T3's user, so the link is not the wall: the distro is. This kit makes a fresh WSL2 distro into that wall and runs
T3 in it as `agent`, a user with no sudo, under a root-owned system unit. Everything that holds the wall is root's,
so the agent cannot undo it. The same kit sets up a plain Linux box too (the machine file's `platform`, see
[Plain Linux box](#plain-linux-box-platform-linux)); the table is the WSL2 one:

| Wall                    | What the kit does                                                                                                                                                                                                                                                                                                                                                       |
| ----------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| No Windows files        | `/etc/wsl.conf`: `[automount] enabled=false`, `mountFsTab=false`; the unit also hides `/mnt` (an empty read-only folder in its place), `/run/WSL`, `/tmp/.X11-unix`, `/usr/lib/wsl` (but for its GPU folders, read-only, with `gpu`) and `/run/tailscale` (the Tailscale daemon's socket)                                                                               |
| No Windows programs     | `[interop] enabled=false`, `appendWindowsPath=false`; WSL's binfmt handler masked                                                                                                                                                                                                                                                                                       |
| No way out of the user  | one login user (`agent`), in no group but its own, no sudo rule, login shell `/usr/sbin/nologin`; the distro's default user is `root`, not `agent`; cron, at, ssh and the agent's systemd user manager (`user@<uid>.service`) masked, so no login, linger or user unit of the agent runs anything outside T3's unit                                                     |
| A sandboxed unit        | `t3code-agents.service` (system unit, `User=agent`): `ProtectSystem=strict`, only `/home/agent` writable, no `AF_VSOCK` (Hyper-V sockets to Windows), io_uring off, no namespaces, `PrivateDevices`, `MemoryMax`, `CPUQuota`                                                                                                                                            |
| No LAN, no Windows host | twice, nftables for the agent's uid and the unit's `IPAddressDeny=`: private, link-local, CGNAT and multicast ranges blocked but for `allow` and the linking `peers`, so the private addresses of the Windows host, the home network and the tailnet are out of reach; public addresses go through (the home's own public address too: see Limits)                      |
| Own localhost           | the unit (and `pc-agents as-agent`) runs in a network namespace of its own (`NetworkNamespacePath=/run/netns/pc-agents`), linked to the host by a veth pair: the agent's `localhost` is its own, any port (builds, test servers), so servers of other distros and of the host on `localhost` are out of reach; only T3's port is forwarded in, from `peers` and `allow` |
| Locked T3 settings      | `/etc/t3code/policy.json` (managed policy): linked environments on, updates off (`limits.updates`), Connect, webhook tasks and browser cookie import off, `maxRuntimeMode` and your `lockedSettings` locked; T3 itself is root's (under `/opt/pc-agents/t3`)                                                                                                            |
| Checked, not trusted    | `pc-agents check` runs before every start of T3 (the unit refuses to start on a failed wall) and every 2 minutes (a failed wall stops T3; a check that cannot run or crashes stops it too)                                                                                                                                                                              |

`pc-agents check` is the fleet's walls check for this machine's OS (`.github/scripts/fork-fleet-walls.py` with
`fork-fleet-walls/wsl2` or `fork-fleet-walls/linux`, from the same release, not a copy; the check tells the OS itself,
and its `platform` wall fails when that is not the machine file's `platform`) plus this kit's own walls:

- every file above is root's, mode 644 and exactly what the kit writes (and recorded in the root-owned
  `/etc/pc-agents/installed.tsv`);
- nothing overrides the kit's units: no drop-in or other copy in any folder systemd reads (`system.control`,
  `system.attached`, the generators, `/run`, `/usr/lib`, prefix drop-ins like `t3code-.service.d`), and
  `systemctl show` agrees (the kit's file, no drop-in, no pending reload, T3 and both timers enabled);
- the masks are in place, no user lingers, the agent has no systemd user units, the walls and update timers run;
- `agent` is the only login user (WSL2; on a plain box it is the kit's, see below), its login shell is `/usr/sbin/nologin`, and no sudo rule (`/etc/sudoers`,
  `/etc/sudoers.d`) names it, its group or uid, or every user (but for allow-listed helpers, `sudoHelpers`);
- no container engine's root socket (`/run/docker.sock`, `/var/run/docker.sock`, containerd's, podman's) is the
  agent's, in the agent's group or open to every user (being in the `docker` group is already refused above);
- the kit's code (`/opt/pc-agents`, the release folder it runs) and T3's runtime are root's, and T3's `t3` is the one
  setup installed (its hash is in the record). Setup downloads the release itself (the files `scripts/install.sh`
  takes, checked against `SHA256SUMS`), unpacks it with no links out of its folder and makes it root's alone, never
  running any of it; it installs again a runtime an older setup left otherwise;
- no Windows drive is mounted (WSL2);
- GPU access is what the machine file's `gpu` says (`check` names it, on or off), T3's unit says the same, and the
  running T3 sees no GPU device node the setting does not give; on a plain box with `gpu` on and no NVIDIA driver
  loaded, `check` only notes it (T3 still runs; see "GPU access");
- the loaded firewall tables (`inet pc_agents`, `ip pc_agents_nat`) are the ones from the kit's `firewall.nft`: `pc-agents load-firewall` saves the file's hash
  and what the kernel then lists, and any later change, or an older file left loaded, differs;
- T3 runs in the agent's own network namespace (`/run/netns/pc-agents`, a namespace that is not the host's), which
  `pc-agents load-firewall` makes with its veth link (`pca-host` 169.254.211.1, `pca-agent` 169.254.211.2) and the
  host's IPv4 forwarding; a T3 left in another namespace (the host's, after an upgrade, or an old one) fails it;
- the default gateway (the Windows host, or a plain box's router) is in a blocked range, and no `allow` or `peers` entry lets it through;
- no T3 runs that started before setup's last change: while setup's marker `/etc/pc-agents/restart-pending` is there
  (see "Runs again" below), a T3 process started before the time in it fails this wall, and so does a marker or a
  start time it cannot read. So the 2-minute check stops a T3 that a stopped or failed setup left running with old
  files, and `pc-agents as-agent` refuses meanwhile. Setup's own first check skips it.

The fleet's `mounts`, `sockets` and `userns` walls are
about the CI launcher's job units, so they are not reported here; the unit's own sandbox is checked instead (it must
be the kit's file, byte for byte, with no drop-in).

Linux (WSL2 or a plain box; systemd, Debian or Ubuntu) only. Python 3 standard library only.

## Config

The kit reads the `pc-agents` section of the machine file `/etc/fork-kit/machine.json` (root-owned, see
[common](../common/README.md)). Example (made-up values):

```json
{
  "version": 1,
  "pc-agents": {
    "organization": "Example home lab",
    "t3Version": "0.1.9",
    "t3ReleaseBaseUrl": "https://github.com/example/t3code/releases/download",
    "port": 3773,
    "maxRuntimeMode": "full-access",
    "lockedSettings": {},
    "memoryMax": "8G",
    "cpuQuota": "400%",
    "nameservers": ["1.1.1.1", "9.9.9.9"],
    "peers": ["100.101.102.103/32"],
    "tailscaleTag": "tag:pc-agents"
  }
}
```

| Key                      | What                                                                                                                                                                                                                                                                                                      |
| ------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `organization`           | the name the managed policy shows in T3's settings                                                                                                                                                                                                                                                        |
| `t3Version`              | the exact T3 version (the linking T3's), 0.1.7 or newer (see below); its release files, as `scripts/install.sh`'s                                                                                                                                                                                         |
| `t3ReleaseBaseUrl`       | where that version's release files are (`T3CODE_RELEASE_BASE_URL` of `scripts/install.sh`)                                                                                                                                                                                                                |
| `port`                   | T3's port (`T3CODE_PORT`); the Tailscale ACL opens it to the linking T3 only                                                                                                                                                                                                                              |
| `agentUid`               | the `agent` user's uid (default 1100; not 1000, the first user of every other distro, see Limits)                                                                                                                                                                                                         |
| `maxRuntimeMode`         | the highest runtime mode T3 allows (`full-access` for a linked PC)                                                                                                                                                                                                                                        |
| `lockedSettings`         | more T3 settings to lock, `{path: value}`, only ones `t3Version` knows (`agentSlots.…`: a fork build), see below                                                                                                                                                                                          |
| `memoryMax`, `cpuQuota`  | the unit's `MemoryMax` and `CPUQuota`                                                                                                                                                                                                                                                                     |
| `nameservers`            | 1 to 3 public DNS servers for `/etc/resolv.conf` (WSL's own one is on the blocked Windows host)                                                                                                                                                                                                           |
| `allow`                  | optional: private networks the agent may still reach (CIDR list); empty by default; never the Windows host                                                                                                                                                                                                |
| `devPorts`               | optional, `keepUserManager` only: the TCP ports the agent's own servers outside T3's unit (its user units, rootless Docker's published ports) serve on, `LOW-HIGH` (default `4100-4199`); T3 reaches them at `169.254.211.1` (the host's end of the link). Inside T3's unit every port is the agent's own |
| `peers`                  | the linking T3's Tailscale address(es) (CIDR list, 1 to 16): the only private addresses the unit talks to                                                                                                                                                                                                 |
| `tailscaleTag`           | the tag this PC's Tailscale node gets (`tag:name`)                                                                                                                                                                                                                                                        |
| `autoUpdate`             | optional: `{"enabled": true, "follow": "OWNER/NAME"}` installs that fork's new releases by itself (see "Automatic updates"); off by default                                                                                                                                                               |
| `gpu`                    | optional: `true` lets the agents use the PC's GPU (CUDA): `/dev/dxg` and, read-only, `/usr/lib/wsl/lib` and `/usr/lib/wsl/drivers`; on a plain Linux box NVIDIA's device nodes (see "GPU access"); off by default                                                                                         |
| `platform`               | optional: `wsl2` (the default, so a machine file from before the key reads as before) or `linux` (a plain Linux box, see below)                                                                                                                                                                           |
| `sudoHelpers`            | optional: up to 8 commands the agent may run through sudo, as the sudo rule names them (see "Plain Linux box"); none by default                                                                                                                                                                           |
| `agentUser`, `agentHome` | optional: the agent user's name and home (default `agent` and `/home/agent`; the home is `/home/NAME`), to adopt a user the box already has (see "Adopting an existing user")                                                                                                                             |
| `sudoRules`              | optional: up to 16 more sudoers lines that may name the agent, each word for word as the file has it (see "Adopting an existing user"); none by default                                                                                                                                                   |
| `keepUserManager`        | optional, `linux` only: `true` leaves the agent's systemd user manager unmasked, so its linger and rootless Docker keep working; the agent can then run code outside the unit, and no sudo rule may name it (see "Adopting an existing user"); off by default                                             |
| `caretakerReport`        | optional: the caretaker reporter, a kit unit that sends the agent's worktree list and pins to the caretaker's machine every minute (see "Caretaker reporter"); none by default                                                                                                                            |
| `checkoutCleanup`        | optional: `true` runs [checkout-cleanup](../checkout-cleanup/README.md) on events as the agent, under T3's walls, with the agent's own settings (see "Checkout cleanup"); off by default                                                                                                                  |
| `giveWay`                | optional: `{"cpuQuota": "50%"}` caps T3 and its agents while someone plays on this PC, see [Give way](#give-way-opt-in)                                                                                                                                                                                   |

`t3Version` must be 0.1.7 or newer: older releases have no managed policy, so they would run with none of the kit's
locks and with updates on. A 0.1.7 pre-release counts as older (some 0.1.7 nightlies were built before the policy),
and a pre-release of a later version as that version. This fork's stable build of a release (`0.1.7-fork.1`) counts
as that release, its nightlies as pre-releases. Setup and `check` refuse the older ones, naming the key. (`t3 pair`,
step 10, came earlier.)

Every T3 setting can be locked through `lockedSettings`, the fork's own settings (`agentSlots`, `usagePacingGate`,
`usagePacing`, `waitFor`, ...) too: the managed policy locks any key of the server settings, upstream's or the fork's
(`apps/server/src/policy/managedSettings.ts`), and a test proves it for the fork's keys. Lock one field per dotted
path (`agentSlots.maxPerMachine`), or give a whole setting (`agentSlots`) or one record entry
(`providerInstances.codex-work`) as an object holding every field: T3 takes an object only as a complete value. The kit
refuses what is cheap to tell (a field of a provider instance, an object deeper than a record entry, the kit's own
setting, a blank `organization`); T3 refuses the rest, like a field inside a setting that can be empty (lock the
whole setting), says why in its log (`journalctl -u t3code-agents`) and does not start; setup shows that line and
T3's exit status (77: a policy it cannot apply). A
policy may name only settings the installed `t3Version` knows: T3 does not start on a setting it lacks, so the fork's own
settings (`agentSlots`, ...) need a fork build, and `automaticUpdates` a version that has it (the kit turns updates
off through `limits.updates` on every version). Releases that exit 77 on a policy they cannot apply are not restarted
(`RestartPreventExitStatus=77`); T3's own exit on `SIGTERM` (130, a stop) is not a failure
(`SuccessExitStatus=130`), and T3 still comes back after one that was not systemd's stop, an agent's `kill` or `pkill`
in the unit (`RestartForceExitStatus=130`; systemd never restarts after `systemctl stop`). A kit from before these
lines changes the unit once, so the next setup restarts T3 once. On any
other exit the unit gives up after 5 starts in 10 minutes (`StartLimitBurst=5`). Setup clears that count
(`systemctl reset-failed`) before it starts T3, so running it again within the 10 minutes still starts T3.

A wall that fails stops T3, and nothing starts it again by itself: fix what `pc-agents check` names (or run
`pc-agents setup` again), then start it as root: `systemctl start t3code-agents.service` (its own start runs the
check first and refuses on a failed wall). If it says `start request repeated too quickly`, run
`systemctl reset-failed t3code-agents.service` first.

## Owner steps (once per PC, WSL2)

Commands are for Windows PowerShell unless a step says otherwise. `<distro>` is a name of your choice (for example
`t3-agents`); `<fork>` is the fork's `OWNER/NAME`, `<sha>` a commit of its `ci-release` branch.

1. **Make a fresh distro** (not the CI one, not your own): `wsl --install -d Ubuntu-24.04 --name <distro> --no-launch`.
2. **Write the machine file** inside it as root: `wsl -d <distro> -u root`, then
   `mkdir -p /etc/fork-kit && nano /etc/fork-kit/machine.json` (the example above, your values), and leave with `exit`.
   Always open this distro with `-u root`. If a window ever asks you for a new user name and password (Ubuntu's
   first-launch setup), that makes a login user, which setup refuses: remove it as root (`userdel -r <name>`) or
   start again from step 1. The kit makes `root` the default user, so this cannot happen after step 4.
3. **Run the setup** as root:
   `wsl -d <distro> -u root -- sh -c 'curl -fsSL https://raw.githubusercontent.com/<fork>/ci-release/fork-kit/pc-agents/bootstrap.sh -o /root/pc-agents-bootstrap.sh && sh /root/pc-agents-bootstrap.sh --repo <fork> --sha <sha>'`.
   The bootstrap comes from the protected `ci-release` branch itself, not from `<sha>`, so it is a reviewed one; it
   refuses a `<sha>` that is not on that branch before it downloads or runs anything of it.
   The first run writes everything, then says a wall does not hold (Windows' drives are still mounted) and does
   not start T3.
4. **Restart the distro** so `wsl.conf` applies: `wsl --terminate <distro>`.
5. **Run the setup again** (the same command as step 3). Now every wall holds and T3 starts. It prints the next step.
6. **Join Tailscale** with the tag (as root in the distro): install it
   (`curl -fsSL https://tailscale.com/install.sh | sh`), then `tailscale up --advertise-tags=<tag> --accept-dns=false`
   (keep the kit's public nameservers; MagicDNS is on the tailnet, which the agent cannot reach) and open the link it
   prints in a browser on any machine. The linking T3's Tailscale address is already in `peers` (step 2's file needs
   it; setup refuses a file without it); if that address changes, edit the file and run step 3 again. The ACL is
   below.
7. **Log in to Claude as the agent:** never open a shell as `agent` (`wsl -u agent` would start the agent's own
   session, outside T3's walls). Run each command through the kit instead, which runs it as `agent` under the same
   walls as T3 (a transient system unit, `systemd-run`):
   `wsl -d <distro> -u root -- /opt/pc-agents/current/sbin/pc-agents as-agent -- sh -c '<the install command from Claude Code's docs>'`,
   then the same with `-- claude`; open the link it prints in your browser. The kit runs the command through `env`
   with the agent's `PATH` (`/home/agent/.local/bin` first), so a bare `claude` is found there, and with only
   `HOME`, `T3CODE_HOME`, `PATH` and `SHELL` set. Codex: its browser login waits on `localhost` port 1455 in the
   agent's own network namespace, which your browser cannot reach: use its device-code login instead, the same with
   `-- codex login --device-auth` (`codex login --help` names it).
   If Claude says its managed settings failed to load, do not continue without them: no guard hook would run in any
   session. Leave it and run `pc-agents check`; the `managed-settings` line names the cause. `EACCES` on `/mnt/c` means
   the unit is from a kit before #1771: run step 3 with a newer `<sha>`. A file under `/etc/claude-code` the agent
   cannot read: make it readable (folders 755, files 644). Then start `claude` again.
   After the login restart T3, which looks for providers only when it starts:
   `wsl -d <distro> -u root -- systemctl restart t3code-agents` (its start runs the check first).
   Every agent of this T3 runs as `agent`, in the one home, so a tool installed there once is every agent's: install a
   project's toolchain (Node, its package manager) the same way, through `as-agent`, before the first agent needs it.
   Setup installs the system libraries they need (`libatomic1`, without which Node does not start, and `unzip`).
8. **Log in to GitHub as the agent:** install `gh` (as root, from GitHub CLI's docs), then
   `wsl -d <distro> -u root -- /opt/pc-agents/current/sbin/pc-agents as-agent -- gh auth login --with-token` and paste
   a fine-grained token for the agents' repos into that window only. With automatic updates on, the token must not
   have Contents, Actions or Workflows write on the followed fork, nor belong to an account that can bypass its
   `main` branch protection: with them, an agent could publish a release this PC installs (see "Automatic
   updates"). It waits without a prompt: paste the token,
   press Enter, then Ctrl+D. Then give the agent a git identity (its commits fail without one):
   `wsl -d <distro> -u root -e /opt/pc-agents/current/sbin/pc-agents as-agent -- git config --global user.name '<name>'`
   and
   `wsl -d <distro> -u root -e /opt/pc-agents/current/sbin/pc-agents as-agent -- git config --global user.email '<email>'`,
   with a name of your choice and an address that is no one's private one, for example the token account's noreply
   address (`<id>+<login>@users.noreply.github.com`, shown in its GitHub email settings). `-e`, not `--`: wsl runs
   the line without root's shell, so the value reaches git as typed (a name with an apostrophe is `'O''Brien'` in
   PowerShell). Run again, they only set the same values again.
9. **Keep the distro running:** WSL stops a distro soon after its last window closes, and does not start one when
   Windows starts. A logon task of your own (no administrator needed) keeps this one running while you are logged
   in. In PowerShell, as yourself (the same task as the desk starter's, `fork-kit/desk/windows/start-desk.ps1`):
   ```powershell
   $a = New-ScheduledTaskAction -Execute 'conhost.exe' -Argument '--headless wsl.exe -d <distro> -u root --exec sleep infinity'
   Register-ScheduledTask -TaskName 'pc-agents <distro>' -Action $a -Trigger (New-ScheduledTaskTrigger -AtLogOn -User ([Security.Principal.WindowsIdentity]::GetCurrent().Name)) -Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries) -Force
   Start-ScheduledTask -TaskName 'pc-agents <distro>'
   ```
   `conhost.exe --headless` shows no window. Running it again replaces the task. A distro set up before this step
   only needs these lines; nothing in the distro changes. To remove it:
   `Unregister-ScheduledTask -TaskName 'pc-agents <distro>' -Confirm:$false`.
10. **Pair, then link from the other T3:** this PC's T3 is walled from the Windows host on purpose, so a browser on
    this PC cannot open it, nor make a pairing code there. Make the code from the command line (PowerShell):
    `wsl -d <distro> -u root -- /opt/pc-agents/current/sbin/pc-agents pair`. It runs T3's own `t3 pair` as the
    agent under the walls, the T3 of `t3Version` that the unit starts
    (`/opt/pc-agents/t3/runtime/versions/<t3Version>/t3`; when setup has not installed that one yet, it says so: run
    step 3 again), and prints a token that expires in 5 minutes; for longer:
    `wsl -d <distro> -u root -- /opt/pc-agents/current/sbin/pc-agents pair --ttl 15m`. The token stays in this
    PowerShell window's scrollback, usable by anyone who sees it until it is used or expires: give a long `--ttl` only
    knowingly, and close the window once linked. The address it prints is the distro's own, not one to link. A kit
    without `pair` (older than this step):
    `wsl -d <distro> -u root -- /opt/pc-agents/current/sbin/pc-agents as-agent -- /opt/pc-agents/t3/runtime/versions/<t3Version>/t3 pair`
    (an upgrade leaves the old version's folder there, so name yours). In the other T3: Settings → Environments →
    Linked environments → Link, with this PC's tailnet DNS name (MagicDNS: `http://<name>.<tailnet>.ts.net:<port>`;
    `tailscale status` there shows the name), the token, and **Full access**. Not its tailnet IP address: T3 refuses
    to link a plain-http IP address.

Run step 3 again for a new release or a changed machine file (and steps 4 and 5 if it asks); T3 restarts only when
something changed. To remove everything: `wsl --unregister <distro>`.

## Claude Code's managed settings

The guard hooks reach Claude Code through root's `/etc/claude-code` (`managed-settings.json` and the drop-ins in
`managed-settings.d/`). On WSL, Claude Code first looks for a Windows policy folder,
`/mnt/c/Program Files/ClaudeCode`. "No such file" there and it goes on to `/etc/claude-code`; "permission denied" and it
loads no managed settings at all, so no hook runs (#1771). So on WSL2 the unit puts an empty read-only folder over
`/mnt` (`TemporaryFileSystem=/mnt:ro`), with `gpu` on or off: Windows' drives and WSL's own mounts stay hidden, also one
mounted while T3 runs, and the agent can neither write nor mount there. A plain Linux box keeps `/mnt` in
`InaccessiblePaths=`: Claude Code does not look there outside WSL.

`pc-agents check` does the same look-ups as the agent's user, inside the running T3's own view of the files, and its
`managed-settings` wall fails (so the 2-minute check stops T3) when the Windows folder gives anything but "no such
file", or when `/etc/claude-code`, its `managed-settings.json` or a drop-in is there and the agent cannot read it. It
starts no Claude Code and uses no network. No `/etc/claude-code`, or no Claude Code: nothing to load, no failure. With
no T3 running (its own start runs the check first) it reads `/etc/claude-code` from outside the unit and leaves the
Windows folder to the next check, at most 2 minutes later.

## Automatic updates (opt-in)

Off by default: T3 stays on `t3Version` until you change it. To have the kit follow the fork's releases by itself, add
to the `pc-agents` section of the machine file (as root)

```json
"autoUpdate": { "enabled": true, "follow": "<fork>" }
```

with `t3ReleaseBaseUrl` set to `https://github.com/<fork>/releases/download`, and run step 3 once more (it writes and
starts the update timer; a kit older than this one needs that run anyway). To turn it off, set `"enabled": false`:
the timer still runs, says it is off and does nothing; no setup run is needed.

T3 still cannot update itself (`limits.updates` stays off, T3 stays root's): root does what you would do.

- **Who approves a release:** nobody by hand, so the kit takes only what the fork's own release workflow built from
  its protected `main`. Each release archive must have a GitHub build attestation (Sigstore, made by
  `actions/attest-build-provenance` in `fork-release.yml`) that the kit checks itself, with no other program and no
  network trust beyond the bundle: the certificate chains to Sigstore's public-good Fulcio authority (pinned in
  `lib/sigstore-trust.json`), was issued by GitHub Actions' token issuer to a GitHub-hosted runner of `<fork>`, for
  the workflow `.github/workflows/fork-release.yml` on `refs/heads/main` (called from `fork-release.yml` or
  `fork-follow.yml`; names compared exactly, letter case too, but for the GitHub owner and repository name, which
  GitHub matches in any case), the signature is in Rekor's log (its promise signed by the pinned Rekor key) while the
  certificate was valid, and the signed statement names the archive's file name and SHA-256. `SHA256SUMS` must name
  the same SHA-256. `fork-release.yml` itself refuses to publish a stable-track release from a commit that is not on
  `main`, so the fork's release branch (fork-follow's series branch, `FORK_SERIES_BRANCH`) must be `main`. The chain
  is checked against the pinned root alone, never the distro's CA certificates, which needs OpenSSL 3 (Debian 12,
  Ubuntu 22.04 or newer): an older one refuses every release. A release that fails any of this is refused, nothing of
  it is kept, and it is not downloaded again (an alert says so). Its attestations not read (a GitHub error) is not a
  refusal: it tries again next hour.
- **What that leaves an agent:** an agent with a token that can push to a branch of the fork, open pull requests or
  run its own workflows cannot make an archive this check takes: its workflows run from other refs or other files,
  and `main` is protected. It **can** if its token can write to `main` (Contents write, or an admin bypass of the
  branch protection) or start and change workflows on `main` (Actions write, Workflows write): so the agent's token
  must have none of those on the followed fork (step 8). Whoever can merge to `main` decides what every PC that
  follows the fork runs.
- **Never run as root:** root downloads, checks and unpacks the release (no links out of its folder, no hard links,
  nothing outside it), and makes it root's alone; it never runs any of it. T3 runs it, as `agent`, in its unit.
- **When:** `pc-agents-update.timer` runs `pc-agents auto-update` (root, the installed kit) every hour at a random
  point in a 20-minute window, and 10 minutes after the distro starts. `systemctl start pc-agents-update` runs it now.
- **What:** the fork's latest release (`https://github.com/<fork>/releases/latest`, read as JSON, as `install.sh`
  does, outside the API's rate limit): GitHub's latest is a published full release, never a draft or a pre-release.
  It must be on the stable track (`vX.Y.Z`, `vX.Y.Z-fork.N`, or a nightly the fork rebuilt as
  `vX.Y.Z-nightly.D.N.fork.N`), and newer than `t3Version` (semver order).
- **From where:** only from a finished setup (no restart marker), a running T3 and every wall holding. It downloads
  the new version first, into its own folder, checks it as above, then makes it root's alone; the running T3 is
  untouched.
- **Quiet point:** then it waits until T3's unit runs no process but T3 and its own programs: every process in the
  unit's control group counts (an agent's provider session, a terminal, a tool it started, also one that left T3's
  process group or session; provider sessions end after 30 idle minutes). Busy, it tries again next hour; it never
  stops work. A process that cannot be read counts as busy. An update that waits 7 days (`QUIET_WAIT_DAYS`) is an
  alert, and the run exits 1 until it switches.
- **Database:** with T3 stopped, it copies T3's state database (`/home/agent/.t3/userdata/state*.sqlite*`, regular
  files of `agent` only, no links followed) to `/var/lib/pc-agents/db-backup` (root's alone), so a rollback can put
  back the database as the old version left it.
- **Switch:** it writes `t3Version` in the machine file (a copy of the file first, `machine.json.bak`; the new file in
  one rename; only that value changes), runs the same setup as step 3 from the installed kit (no new kit code is
  downloaded: kit updates stay yours), and checks that T3 says it is ready (`T3 Code server is ready.` in this run of
  its unit's journal; a request sent before that can wait minutes for an answer), then answers on its port as the
  new version (`/.well-known/t3/environment`), within 3 minutes, and that every wall holds. Where the journal cannot
  tell (systemd's own entry for this run's start is not in it: journald keeps nothing, or rotated it away; or
  `journalctl` fails), T3's answer alone decides, as before. While the run's start is there and T3 has printed
  nothing yet, no request goes out.
- **Rollback:** when the new version does not come up, `t3Version` goes back (the `.bak` from before the switch is
  kept); if T3's unit ran the new version, T3 is stopped, the database as it is then (with its `-wal` and `-shm`) is
  copied to `/var/lib/pc-agents/db-replaced-<UTC time>-<version>` (root's alone, named in the alert, never removed
  by the kit: nothing written on the new version is lost) and only then the database copy is put back (files the
  new version added are removed); a database T3 never opened as the new version stays as it is. Setup runs again
  and the old version is checked the same way. The new version's folder is removed, so a later try downloads it
  again. When T3 itself did not start or answer on it, that release is marked `failed` and not tried again; a
  newer one is. Any other failure (setup failing for another reason, a wall) is tried again the next hours, 3 times
  (`SETUP_TRIES`), then marked `failed` too.
- **Old versions:** after a good update (saved first), T3 version folders past the newest three are removed, never
  the running one or the one before it; a `failed` version takes no place among the three. Each is moved aside in
  one rename, then removed, and its line leaves the record.
- **Alerts:** a refused release, a rollback, T3 found not running, or a 7-day wait leaves an alert in the journal.
  Every later run prints it (`ALERT ...`) and exits 1, so `systemctl --failed` lists `pc-agents-update`, until an
  update succeeds or you clear it. Also a run that could do nothing because of an error (a bad machine file, a failed
  download, an unreadable release) exits 1; GitHub's rate limit (403, 429) and server errors only wait.
- **Clearing:** `wsl -d <distro> -u root -- /opt/pc-agents/current/sbin/pc-agents auto-update --clear` removes the
  alert, the wait and every release not to try again (`failed`, `refused`, retries): the next run tries the latest
  release again. Do it after you fixed the cause (or the fork published a fixed release).
- **Where to look:** `/etc/pc-agents/auto-update.json` (root's) holds the switch under way, the alert, the releases
  not to try again (`failed`, `refused`, `retry`) and the last result; every run says what it did in
  `journalctl -u pc-agents-update`.
- **Its inputs are root's:** the machine file, the journal, the release over HTTPS and its attestation, T3's own
  answer, and the control group's process list. Setup and the update take one lock (`/run/pc-agents/setup.lock`):
  never two at once. If the timer fires during setup or an update, it logs the skip and waits for the next
  timer. A second setup or an explicit `--clear` still reports the busy lock. Setup clears the update service's
  previous failed state and preserves its journal and the saved update result.
- **Only from the fork it installs from:** with `autoUpdate` on, setup, `check` and the update refuse a
  `t3ReleaseBaseUrl` other than the followed fork's downloads, naming both. With it off, the attestation is not
  checked (the version is yours to pick, step 3), only `SHA256SUMS`.

## GPU access (opt-in)

Off by default: the unit hides `/usr/lib/wsl` (WSL's GPU libraries and the Windows driver store) and its private
`/dev` has no `/dev/dxg` (WSL2's channel to the Windows GPU driver). For agents that run GPU jobs (local model serving,
translation, fine-tuning), add to the `pc-agents` section of the machine file (as root)

```json
"gpu": true
```

and run step 3 again (setup writes the unit and restarts T3). Then the unit (and so `as-agent`) has, in place
of `/usr/lib/wsl` in `InaccessiblePaths=`, these lines, and nothing else of it changes:

| Line                                                        | Why                                                                                                                                                                                                                                                                                 |
| ----------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `TemporaryFileSystem=/usr/lib/wsl:ro`                       | an empty read-only folder over `/usr/lib/wsl`: anything else WSL puts there stays hidden                                                                                                                                                                                            |
| `BindReadOnlyPaths=-/usr/lib/wsl/lib -/usr/lib/wsl/drivers` | read-only: `lib` holds what CUDA programs load (`libcuda.so.1`, `libdxcore.so`, `libd3d12*.so`, `nvidia-smi`; WSL's `/etc/ld.so.conf.d/ld.wsl.conf` names it), `drivers` the Windows GPU driver store, where NVIDIA's driver keeps the rest (`libcuda.so.1.1`, `nvcubins.bin`, ...) |
| `BindPaths=-/dev/dxg` and `DeviceAllow=/dev/dxg rw`         | `PrivateDevices=yes` stays: it leaves `/dev/dxg` out of the unit's `/dev` (the bind puts this one node back) and closes the device policy (the allow opens this one device); every other device stays out                                                                           |

A `-` path that is missing is skipped, so T3 still starts on a PC whose WSL has no GPU (`check` names each of
`/dev/dxg`, `/usr/lib/wsl/lib` and `/usr/lib/wsl/drivers` that is missing; GPU jobs fail until it is back). The driver
store is Windows' driver files (no user files); the agent reads them, it cannot change them. Those reads are not the
whole of it: `/dev/dxg` is a direct line into the Windows host's GPU kernel driver (`dxgkrnl`), which handles the
agent's requests in Windows' kernel. So with `gpu` on, a compromised agent can attack more of Windows than the
read-only driver files: a bug in that driver is reachable from the sandbox. GPU jobs themselves (one at a time, when to
turn it off) are the owner's rule, not the kit's. To turn it off, set `"gpu": false` (or remove it)
and run step 3 again: the unit is the default one again, byte for byte, and T3 restarts under it.

`pc-agents check` says `GPU access is on` or `off`, and fails (so the 2-minute check stops T3) when T3's unit says
otherwise than the machine file (the file was changed and setup not run again) or has only some of the lines.
It also looks into the running T3's own `/dev` (as root, through `/proc/<T3's pid>/root`) and fails when T3 sees a
GPU node the setting does not give (`/dev/dxg` or an NVIDIA node with `gpu` off, an NVIDIA node on WSL2, `/dev/dxg`
on a plain box): restart T3. While setup's restart is pending, the `restart` wall judges that T3 instead.
To see it work: `wsl -d <distro> -u root -- /opt/pc-agents/current/sbin/pc-agents as-agent -- /usr/lib/wsl/lib/nvidia-smi`.

**On a plain Linux box** (`"platform": "linux"`) the same `"gpu": true` gives NVIDIA's device nodes instead, and
nothing else: never `/dev/dxg` or `/usr/lib/wsl` (the box has neither; its driver's libraries and `nvidia-smi` are
in `/usr`, which the unit already reads). The unit gets these lines after its `InaccessiblePaths=` line; off, the
unit is byte for byte the one from before the setting reached plain boxes:

| Line                                                                                                                                        | Why                                                                                                                                                              |
| ------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `BindPaths=-/dev/nvidia0 ... -/dev/nvidia15 -/dev/nvidiactl -/dev/nvidia-modeset -/dev/nvidia-uvm -/dev/nvidia-uvm-tools -/dev/nvidia-caps` | puts each NVIDIA node the box has into the unit's private `/dev` (`PrivateDevices=yes` stays); a missing one is skipped                                          |
| `DeviceAllow=/dev/nvidia0 rw` ... one per node above, and `DeviceAllow=char-nvidia-caps rw`                                                 | opens just those devices; `/dev/nvidia-caps` (MIG access files, root's alone by default) is a folder, so it is opened by the driver's `nvidia-caps` device class |

The list is fixed (the first 16 cards), not read from `/dev` when setup runs: the driver makes some nodes only on
first use, and a unit that changed with them would fail its file wall each time one appears. So a node made later
(a driver installed after setup, `nvidia-uvm` on first use) needs no setup run, only a T3 start after it is there.
`check` with `gpu` on names the nodes the box has. When no NVIDIA driver is loaded or it has not made its nodes (no
`/dev/nvidiactl` or no `/dev/nvidia0`; say a reboot after a kernel update the driver failed to rebuild for), that is
a note, not a failure: T3's start, setup and the automatic update go on, and only GPU jobs fail. The note names both
ways out: install the driver (`ubuntu-drivers install` on Ubuntu) and reboot, or set `"gpu": false` and run setup.
A headless box's driver makes its nodes only on first use, so enable `nvidia-persistenced`, which makes them at
boot, before T3 starts; nodes made after T3 started are only a note too (`check` names a node T3 started before:
restart T3 to give it to the agent). With the driver loaded, `check` also notes a missing `/dev/nvidia-uvm` (CUDA
needs it; load it at boot: `nvidia-persistenced`, or a root `nvidia-modprobe -u -c=0` at boot, then restart T3) and
cards past the 16th. What still fails: a running T3 that sees a node the setting does not give, and unit lines that
differ from the setting. As on WSL2, the nodes are a direct line into the GPU's kernel driver: with `gpu`
on, a bug in NVIDIA's driver is reachable from the sandbox. To see it work: run `nvidia-smi` as the agent, the way
"Plain Linux box" below runs `claude` (as root, through the kit's `as-agent`).

## Tailscale tag and ACL

The PC's node is tagged, so it is not you: it gets no access of its own, only what the ACL grants. Grant one thing,
the linking T3 reaching T3's port here, and nothing from the PC:

```json
{
  "tagOwners": { "tag:pc-agents": ["autogroup:admin"], "tag:orchestrator": ["autogroup:admin"] },
  "grants": [{ "src": ["tag:orchestrator"], "dst": ["tag:pc-agents"], "ip": ["tcp:3773"] }]
}
```

With no grant whose `src` is `tag:pc-agents`, the PC starts no connection into the tailnet; and the agent's uid cannot
reach any tailnet address anyway (100.64.0.0/10 and `fc00::/7` are dropped for it). Replies to the linking T3 are
allowed (connection tracking).

## Caretaker reporter (opt-in)

The caretaker (`fork-kit/caretaker`) deletes a branch only when every agent machine has reported that no checkout uses
it. On a pc-agents machine the agent may not have user units (the `user-units` wall) and its uid cannot reach the
tailnet, so the kit runs the reporter itself. In the machine file's `pc-agents` section:

```json
"caretakerReport": {
  "name": "<machine name>", "host": "<caretaker's IPv4>", "port": 2222, "user": "<user there>",
  "hostKey": "ssh-ed25519 AAAA...",
  "globs": ["~/.t3/worktrees/*/*", "~/.t3/projects/*", "~/projects/*"],
  "pinNames": ["/opt/pc-agents/[0-9a-f]*"]
}
```

`hostKey` is the caretaker's ssh host key, as its known_hosts line has it after the host. `globs`, `pins` and
`pinNames` are `caretaker report`'s (absolute or `~/`, the agent's home). `gid` (optional, default 1199) is the
reporter's group. `from` (optional) lists the addresses the caretaker sees this machine's reports come from (its
tailnet address): the printed pin line then has `from="..."`, so a copied key is no use from anywhere else.

**Order:** first install and set up a kit release that knows `caretakerReport`, then add it to the machine file and
run `pc-agents setup` straight away. The walls check every two minutes fails closed and stops T3: an older kit
refuses the unknown key, and a new kit fails the `report`, file and `units` walls until setup has made them.

Setup then:

- makes the group `pc-agents-report` with that gid (refused, nothing changed, when another group has that gid or the
  group has members) and the key `/etc/pc-agents/report/key` (root's, mode 0600). An older kit's key (0640 for the
  group, read by an ssh of the agent's uid, so maybe copied from a core dump) is replaced by a new one: replace its pin;
- copies the caretaker into the release folder and writes `pc-agents-report.service` (oneshot, as root with only
  `CAP_SETUID CAP_SETGID`, the caretaker's host alone, the agent's home read-only, everything on its command line from
  the machine file, never from the agent's own `~/.config/caretaker/report.json`) and `.timer` (every minute);
- prints the line that pins the key to `caretaker receive NAME` in `authorized_keys` on the caretaker's machine.

Root sends the reports (`caretaker report --gather-as AGENT:pc-agents-report`): it reads the list and pins through a
`caretaker` run as the agent's uid with that group alone, so `git` (`worktree list`, `for-each-ref`; global and system
git config off) never runs as root on the agent's checkouts, and the key and the ssh client stay in root's processes.
The agent cannot read the key, signal or trace them, or get a core dump of them (a process of its own uid that
crashes gives it one, ptrace blocked or not; the reading process holds no key). The agent is never in the group (the
`agent` wall), so it cannot trace or change the reading process either; it can stop a run (its own uid). Root's
socket passes the firewall like every non-agent one; the unit's `IPAddressAllow` keeps it to the caretaker's host.

What is left to trust is git on the agent's checkouts: if a checkout's own config made git run code, that code (the
agent's uid and the group, no key) could change the reports this machine sends. A forged worktree list can hide a
branch the agent already can delete itself; a forged empty pins list could let the caretaker delete a kit tag this
machine runs on (the pins are root's files under `/opt/pc-agents`, but they travel through the same reading process).
The `report` wall checks the group and the key; the `units` wall the two units. Changing only the reporter's settings
does not restart T3 (its files are not T3's). Remove `caretakerReport` and run setup: the units and known_hosts go
(the key and the group stay, so turning it on again needs no new pin).

## Checkout cleanup (opt-in)

[checkout-cleanup](../checkout-cleanup/README.md) deletes the agent's finished checkouts, on the event that makes one
over. Its own installer is for a user that runs it itself; here the kit masks the agent's user manager. So the kit
runs it: `"checkoutCleanup": true` in the machine file's `pc-agents` section, then `pc-agents setup`. Setup copies the
tool into the release folder and writes `pc-agents-checkout-cleanup.service`: the release's copy (`run`: every
checkout of the agent, by the same live rules as an event), as the agent under T3's own walls (only its home
writable, its network namespace and firewall), only while T3 runs and stopped with it. There is no timer: the
machine's event sources start the service (`systemctl start pc-agents-checkout-cleanup.service`, as root) when a
thread ends or a pull request closes; setup removes the daily `.timer` an earlier kit wrote. Like the reporter, it is set up after a kit release that knows the key (an
older kit refuses it), and its files do not restart T3; the file, `drop-ins` and `units` walls check them.

Its settings are the agent's own, `~/.config/fork-kit/checkout-cleanup.json` in the agent's home, in the machine
file's shape (a `checkout-cleanup` section, and an `alert` section for its alert channel; the
[example](../checkout-cleanup/checkout-cleanup.example.json)), owned by the agent: an agent in T3 can write them.
See what a run would delete (`<home>`: `agentHome`, `/home/agent` by default):

```sh
pc-agents as-agent -- /usr/bin/python3 -I -B /opt/pc-agents/current/checkout-cleanup/bin/checkout-cleanup run --dry-run --config <home>/.config/fork-kit/checkout-cleanup.json
```

Until they are there, every run refuses (exit 2), deletes nothing, and the unit fails (`systemctl --failed`, and
unit-watch's alert where it runs). Its log is the tool's own, under the agent's home. Remove the key and run setup:
the units go, the settings and the log stay.

## Running heavy on WSL

On WSL the T3 service delegates memory control below its own cgroup. Use systemd with `DelegateSubgroup`
support (as on Ubuntu 24.04) and cgroup v2. T3 and the agents start in `heavy-agents`, leaving the service
root empty. [heavy](../heavy/README.md#inside-a-delegated-service) can put jobs in sibling groups. Only this
service's subtree is writable. The service's own CPU and memory limits remain root's, including changes by
`giveWay`. Stopping T3 ends every job. The agent's user manager stays masked. No Docker service is needed.

After updating the kit, rerun setup and check the walls. Install heavy separately without a user timer.
From a T3 terminal, check `heavy --self-check`, `heavy facts --fresh` (full tier), `heavy queue --json` and
`heavy --kind test -- cat /proc/self/cgroup`. The last path must be under the same service's `heavy.slice`.
The separate `as-agent` helper has no delegation. Plain Linux units are unchanged.

## Give way (opt-in)

For a PC its people also play on: `"giveWay": { "cpuQuota": "50%" }` in the machine file's `pc-agents` section (less
than `cpuQuota`), then `pc-agents setup`, after a kit release that knows the key (an older kit refuses it). The PC's
reporter ([pc-in-use](../pc-in-use/README.md)) starts `pc-agents give-way` in the distro as root and writes to it
whether someone plays. Unless the answer is `free` (so also for 2 minutes after a game: `settling`), T3's unit and every `as-agent` unit are held to that CPU share;
nothing is paused or stopped. The cap is set in the running units' control groups (`cpu.max`), so the unit files and the
walls stay as they are. The 2-minute walls check sets it too: for a T3 that started since, and when a reporter that had
connected went silent (`unknown` caps too). Take the key out and the next report or walls check gives the full share
back. The reader exits when it sees the key is gone. While it stays off, the reporter backs off to one try every
2 minutes.

On a kit upgrade, setup switches to the complete new kit before ending the old reader. The Windows reporter connects
again on its own. A fresh `free` report gets another 150 seconds before it goes stale, enough for the reporter's
longest retry delay and two sends. The first new report restores the usual 60 seconds. A game or its settling time
still counts across the change.

While no reporter has connected since the distro started, T3 has its full `cpuQuota`, and the check says so in its
journal every 2 minutes (`journalctl -u pc-agents-walls`): nothing would ever lift a cap set then. The price is that
after a start of the distro in the middle of a game, T3 is not capped until the reporter connects, up to 2 minutes.

**Its own slice.** T3's unit and the `as-agent` units run in `pcagents.slice`, not in `system.slice`. Before WSL 3.1 all
distros of a PC share one control group tree, and the systemd of another distro that starts takes the CPU controller
out of `system.slice`: `giveWay` and `cpuQuota` were then both gone, and a restart of T3 did not bring them back. That
systemd does not know `pcagents.slice`. The first start of T3 in the new slice can still come up without its cap when
another distro is running, so the 2-minute check sets `cpuQuota` again too, also without `giveWay`.

## The file cache goes back to Windows while make-room holds the PC

A WSL distro keeps the files it read in memory. Linux calls that memory free, but Windows does not have it. WSL's
`autoMemoryReclaim` (`[experimental]` in `.wslconfig`: `dropCache`, the default, `gradual` or `disabled`) gives it back
only once the distro is idle, and one with agents hardly ever is. A change to that setting works only after WSL has
stopped completely (`wsl --shutdown`, which ends every distro), so the kit neither sets nor needs it.

Instead, while [`slot-filler make-room`](../slot-filler/README.md#make-room) holds this T3 (its drain file says so), the
2-minute walls check drops the clean file cache (`drop_caches`, all distros of the PC share it). No job stops for that
and nothing is lost; the next reads come from the disk. It needs no setting and does nothing on a plain Linux box. How
much Windows then has back shows in `make-room`'s last line, which reads the Windows side.

## Memory for wsl.exe

Every `wsl.exe` call from Windows opens a new Hyper-V socket into the VM, and the VM's kernel needs one 512 KB
contiguous block (order 7) for it. Agents fill the VM's memory cap with file cache; with only the kernel's default
reserve free (about 0.1 % of memory) compaction often cannot make such a block, the socket is not opened and
`wsl.exe` fails after 30 s (`Wsl/Service/0x8007274c`; the VM's `dmesg` shows `page allocation failure: order:7` in
`vmbus_alloc_ring`). On WSL2 the kit therefore writes `/etc/sysctl.d/60-pc-agents-vm-memory.conf`:

| Setting                       | Kernel default | Kit | What                                                           |
| ----------------------------- | -------------- | --- | -------------------------------------------------------------- |
| `vm.watermark_scale_factor`   | 10             | 200 | kswapd keeps about 2 % of memory free (file cache goes sooner) |
| `vm.compaction_proactiveness` | 20             | 50  | background compaction keeps large free blocks                  |

`vm.*` is one setting for the whole VM (every distro). systemd-sysctl applies the file at each start of this
distro, and setup sets both values in the running kernel on every run (so a run stopped after the write, or a value
another distro's root changed, is right again after the next run). T3 does not restart for it. A later file in
`/etc/sysctl.d` (by name; `99-sysctl.conf` is `/etc/sysctl.conf`) that sets the same key wins at boot until setup runs
again. The file is the kit's like the others: an edit fails the walls check, and setup refuses a file of that name
it did not write (move it away to go on). A plain Linux box gets neither (its memory is the owner's).

## Plain Linux box (`"platform": "linux"`)

A machine of its own (a spare PC or laptop, a VM) with systemd and Debian 12 or Ubuntu 22.04 or newer. Here no
distro is around the agent: the box is also yours, so the kit walls in one user, `agent`, and leaves the rest of
the box as it is. Same kit, same files and walls, but for these:

| On WSL2                                                                                | On a plain Linux box                                                                                                                                                                                                                                                                               |
| -------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/etc/wsl.conf`, the interop binfmt mask, the `automount` wall                         | none of them                                                                                                                                                                                                                                                                                       |
| `agent` is the only login user                                                         | your own users stay; `agent` must be the kit's: its uid (`agentUid`), home `/home/agent`, its own group as its primary group and no other group, no login shell                                                                                                                                    |
| cron, at and ssh masked                                                                | left running for you; the agent cannot use them: it has no login shell, sshd refuses it (`DenyUsers agent` in `/etc/ssh/sshd_config.d/pc-agents.conf`, the `ssh` wall checks sshd reads that folder), and in T3's unit `crontab` and `at` cannot write (`ProtectSystem=strict`, `NoNewPrivileges`) |
| other homes read-only (`ProtectHome=read-only`)                                        | other homes are not there at all (`ProtectHome=tmpfs`, only `/home/agent` bound in)                                                                                                                                                                                                                |
| the kit writes `/etc/resolv.conf` with `nameservers`                                   | the box's `/etc/resolv.conf` stays yours; T3's unit sees the kit's `/etc/pc-agents/resolv.conf` (the same `nameservers`) in its place, since the box's own stub (`127.0.0.53`) is on the agent's blocked localhost                                                                                 |
| hidden: `/mnt` (empty), `/run/WSL`, `/usr/lib/wsl`, `/tmp/.X11-unix`, `/run/tailscale` | hidden: `/mnt`, `/media`, `/run/media` (your drives), `/tmp/.X11-unix`, `/run/tailscale`, `/run/docker.sock`, `/run/containerd`                                                                                                                                                                    |
| `gpu`: `/dev/dxg` and WSL's GPU folders                                                | `gpu`: NVIDIA's device nodes (see "GPU access"); with it on and no NVIDIA driver loaded, `check` only notes it                                                                                                                                                                                     |
| the gateway wall: the Windows host                                                     | the gateway wall: the router                                                                                                                                                                                                                                                                       |

**Sudo helpers.** A sudo rule for the agent fails the `sudoers` wall, on both kinds, but for one exact form: the
line `agent ALL=(root) NOPASSWD: <command>[, <command>]` in `/etc/sudoers` or `/etc/sudoers.d`, every command named
word for word in `sudoHelpers`, and each helper's file and every folder above it root's alone. No other user, group,
uid, alias, run-as or tag on the line, no wildcard, no `ALL`, none of sudoers' special characters in an argument
(`:` `=` `,` `\` `!`: an unescaped `:` starts another host spec on the same line), and no `Defaults` line for the
agent or for a helper.
sudo lets a command named without arguments run with any, so list the arguments too (`"/usr/local/sbin/agent-gpu on"`),
or `""` for none (`"/usr/local/sbin/agent-gpu \"\""`). A rule the kit finds is kept as it is, never widened; one
wider than this is a failed wall, which you fix (the kit never edits a sudo rule). Inside T3's unit sudo does not run
at all (`NoNewPrivileges`), and the agent has no login, so the helper is yours to run for it, not the agent's. That
holds only while the agent has no way to run code outside the unit: with `keepUserManager` it has one, so setup
refuses `sudoHelpers` and `sudoRules` together with it, and any sudo rule for the agent then fails the wall.

**Adopting an existing user.** A box whose agent user already exists under another name, home or uid (one that
ran T3 or rootless Docker before the kit) is adopted with `agentUser`, `agentHome` (`/home/NAME`) and `agentUid`.
The user must still be the kit's in every other way (its own group as its primary group and no other, a home of
its own: a folder of its uid that no other user has as home, since `useradd` keeps the owner of a home that is
already there and T3's unit binds it read-write); setup keeps it and takes its login shell away, as for an `agent`
made by hand, and refuses anything else before it writes. Set these keys before the first setup: changed later,
setup starts T3 on the new user's home, while the database stays in the old home and the old user stays. To move
an agent that is set up, stop T3 (`systemctl stop t3code-agents.service`), copy `<old home>/.t3` into the new home
(owned by the new user), change the keys, and run setup. Two more keys open what the walls would otherwise fail,
and only on the owner's word:

- `sudoRules`: sudoers lines the `sudoers` wall passes as they are (blanks and a trailing comment aside), in one
  form only: `<agentUser> HOST=(RUNAS) [TAG:]... COMMAND[, COMMAND]`, HOST `ALL` or a host name, RUNAS `ALL` or
  user names, tags that keep sudo's environment (no `SETENV`), each COMMAND an absolute path with plain arguments
  (no wildcard, no `ALL`, none of sudoers' special characters, as for helpers). No alias of any kind and no
  `Defaults` line (a `Defaults!` line for a listed command fails the wall, as for a helper): an alias is defined somewhere the wall does
  not compare (a `User_Alias` for the agent still fails, and with it the rules written for it). Like a helper, a
  listed rule passes only while each command's file and every folder above it are root's alone. Every other line
  that names the agent still fails, as does any line once it differs from the list.
- `keepUserManager: true` (`linux` only): `user@<agentUid>.service` is not masked (setup removes a mask an earlier
  run made), the agent's own linger file and user units pass the `linger` and `user-units` walls (another user's
  linger still fails), and T3's unit binds rootless Docker's socket (`/run/user/<agentUid>/docker.sock`) and
  starts after the agent's user manager. Only the socket: the rest of that folder holds the user manager's own
  sockets. **What it opens:** the agent can then run code outside T3's unit, as its own uid: through Docker (its
  containers), and through what its user manager reads from its home (user units, `environment.d`, Docker's own
  configuration), which the agent writes. There the agent is walled only as an ordinary unprivileged user of the
  box and by the agent firewall (it matches the uid); the unit's other walls (`NoNewPrivileges`, hidden paths,
  `MemoryMax`, `CPUQuota`, `IPAddressAllow`) do not hold. The agent firewall stops only new outgoing connections
  (it lets established ones through), so a listener the agent opens there (a user unit, a published Docker port)
  answers anyone who can reach the box on the LAN or the tailnet; inside the unit its own network namespace and
  `IPAddressAllow` stop that. So no sudo rule may name the agent with this key (setup
  refuses `sudoHelpers` and `sudoRules` with it), and the `masks` wall says so on every check. Docker restarted
  (or started after T3) makes a new socket that T3's unit sees only after T3's next restart.

Without these keys every file is as before, byte for byte, on both kinds of machine.

**Docker.** Rootless Docker (yours, its socket under `/run/user/<your uid>`) is out of the agent's reach: that
folder is yours alone, and `ProtectHome=tmpfs` empties `/run/user` in T3's unit too. A rootful engine's socket must be root's and its group's alone (mode 660) and the agent in no
group but its own; the unit hides `/run/docker.sock` and `/run/containerd` as well.

**Steps**, as root on the box (`sudo -i`); `<fork>` and `<sha>` as in the WSL2 steps:

1. **Write the machine file:** `mkdir -p /etc/fork-kit && nano /etc/fork-kit/machine.json`, the example above with
   your values and `"platform": "linux"` in the `pc-agents` section (an `agentUid` that no user of the box has).
2. **Run the setup:**
   `curl -fsSL https://raw.githubusercontent.com/<fork>/ci-release/fork-kit/pc-agents/bootstrap.sh -o /root/pc-agents-bootstrap.sh && sh /root/pc-agents-bootstrap.sh --repo <fork> --sha <sha>`.
   One run is enough: every wall holds and T3 starts (no restart, no second run). An `agent` user that is not the
   kit's is refused before anything is written; a wider sudo rule, an open Docker socket or an sshd that does not
   read `sshd_config.d` fails a wall, and T3 does not start: fix what it names and run the setup again.
3. **Join Tailscale** with the tag: install it (`curl -fsSL https://tailscale.com/install.sh | sh`), then
   `tailscale up --advertise-tags=<tag> --accept-dns=false`, as in WSL2 step 6. If the box is already on the tailnet
   as you, the tag makes it a tagged node: your own logins to it then go through the ACL too.
4. **Log in to Claude, Codex and GitHub as the agent** as in WSL2 steps 7 and 8, each command as root on the box:
   `/opt/pc-agents/current/sbin/pc-agents as-agent -- claude` (and the others). Never `su agent` or `sudo -u agent`:
   that runs outside T3's walls.
5. **Pair, then link from the other T3:** `/opt/pc-agents/current/sbin/pc-agents pair` and link as in WSL2 step 10.

The box runs T3 from its start (the unit is enabled): no logon task. Run step 2 again for a new release or a changed
machine file; T3 restarts only when something changed.

**The way back** (as root): `systemctl disable --now t3code-agents.service pc-agents-walls.timer pc-agents-update.timer`,
`nft delete table inet pc_agents`, `nft delete table ip pc_agents_nat`, `ip netns delete pc-agents` (its veth pair goes with it),
on a plain box that did not forward IPv4 before `sysctl -w net.ipv4.ip_forward=0` (Docker and the like need it on), then remove the kit's
files (`/etc/systemd/system/t3code-agents.service`, `pc-agents-network.service`, the two timers and their services, the mask `/etc/systemd/system/user@<agentUid>.service`, `/etc/ssh/sshd_config.d/pc-agents.conf`, `/etc/t3code`, `/etc/pc-agents`,
`/opt/pc-agents`, `/var/lib/pc-agents`), run `systemctl daemon-reload` and `systemctl try-reload-or-restart ssh.service`,
and `userdel -r agent` (its home and everything the agents left in it). `/etc/fork-kit/machine.json` is shared with
the fleet's other kits: remove its `pc-agents` section, or the file if nothing else uses it.

## Runs again, stops half-way, meets old or empty state

- **Again:** every file is compared before it is written; an unchanged file is not touched, and T3 restarts only
  when a file, the release or the T3 version changed (not the reporter's, the cleanup's or the VM memory file, which T3 does not run with). The VM
  memory values are set in the running kernel on every run. The tests run the setup twice and find no change.
- **Stopped half-way:** each file is written whole (a new file, then one rename). Before and after every change
  (and after a T3 install, and once more right before its restart), setup writes the root-owned marker
  `/etc/pc-agents/restart-pending` with this boot's id and the time (`CLOCK_MONOTONIC`, the clock of systemd's
  `ExecMainStartTimestampMonotonic`, which no clock change moves). It is removed only after T3 restarted and stayed
  up for 15 seconds (the same process, active, no automatic restart). So a run stopped anywhere, or a failed T3
  install, leaves the marker, and the next good run restarts T3 even when it has nothing left to write. Meanwhile
  the `restart` wall fails while the T3 that runs started before the marker's time, so the 2-minute check stops it
  (an old T3 never keeps running under new files and a passing check). A run stopped during setup's own restart or
  its 15 seconds leaves a T3 started after the marker: the wall passes, and the next run restarts it once more. A
  marker of an earlier boot passes (every T3 now started after it); one an older kit wrote, with no time in it,
  fails until setup runs again. A T3 that starts and then exits within the 15 seconds is reported (`T3 did not
  start or stay up`), and the marker stays. The record
  (`/etc/pc-agents/installed.tsv`) holds a file's old and new hash while it is replaced, so a run stopped right after
  a write, followed by an edit of the machine file, is not mistaken for a hand edit.
- **The agent's network namespace:** `load-firewall` (setup, `pc-agents-network.service` before every T3 start and
  restart, and T3's own start) keeps what holds and fixes what is missing: a namespace that is gone (a distro
  restart), not one, or any it did not make itself (the host's own by `ip netns attach`, another's; it keeps the one
  it made in `/run/pc-agents/netns.made`) is made again, a veth pair whose agent end is gone is made again (a stale host end removed first), and addresses,
  links, the default route and IPv4 forwarding are set (`replace`: the same every time). A new namespace marks a
  restart pending, so a T3 still in the old one restarts; until then the `network` wall fails. systemd joins the
  namespace once, as a start of T3 begins, so the unit's last step before T3 compares T3's namespace with the one at
  `/run/netns/pc-agents` and fails that start when they differ; `Restart=` then starts T3 in the new one. Upgrading from a kit
  without the namespace restarts T3 once (its unit changed). A `pc-agents-network.service` that fails leaves T3 down
  only where the namespace is missing; T3's `Restart=` then tries again, the network unit first. **Downgrading** to a
  kit without the namespace: first `nft delete table ip pc_agents_nat`, `ip netns delete pc-agents`,
  `rm /etc/systemd/system/pc-agents-network.service` and `systemctl daemon-reload` (as root). A kit of #2143 made
  a host-bound `/run/netns/pc-agents` the agent's, and set the default route there: on such a host check
  `ip route` and put the host's own default route back.
  The older kit replaces only `table inet pc_agents`, so a DNAT left behind would send T3's port into the empty
  namespace, and T3 could not be reached. A new T3 version is installed by
  root after the new firewall is loaded, so a slow or failed download never leaves the old firewall in place.
- **Timeouts and signals:** every program setup runs has a time limit (30 minutes for T3's download, 15 for
  `apt-get`); past it the whole process group is stopped and setup says so. Run it again. Ctrl-C, `SIGTERM` or
  `SIGHUP` (a closed window) stop setup the same way, the running download's whole group too.
- **GPU access:** setup run again with `gpu` unchanged changes nothing; turned off again, the unit is the default one
  byte for byte and T3 restarts, so the paths and the device are hidden again; a unit from an older setup (no
  setting) stays exactly as it is, and so does writing `"gpu": false`. The unit is written whole, so a stop half-way
  leaves the old unit or the new one, never a mix (and the `restart` wall stops a T3 that still runs under the old).
  On a plain box the same holds; the unit lists NVIDIA's nodes without reading `/dev`, so a driver missing at setup
  or gone later (a note: setup, T3's start and the automatic update all go on) or added later changes no file: once
  it is loaded, a T3 restart gives the agent the nodes. A machine file without `platform` or `gpu` reads as before
  (`wsl2`, off).
- **Caretaker reporter:** run again, nothing changes and the key stays (it is pinned on the caretaker's machine). A
  stop while the key is made leaves `key.new` (made again) or a new `key.pub` without `key` (both made again); the key's
  owner and mode are set on every run. Turned off, an earlier run's units are stopped and removed when they are the
  kit's (the record says so); a hand-written unit of the same name is left alone.
- **Checkout cleanup:** run again, nothing changes; each unit is written whole, so a stop half-way leaves the old or
  the new one, never a mix, and the next run finishes. Turned off, the units are stopped and removed when they are the
  kit's (the record says so). Turned on over an earlier kit, its daily timer is stopped and removed (the record says
  it is the kit's) and the service stays. No settings yet: the job refuses with exit 2 and deletes nothing. A user
  timer an earlier `checkout-cleanup-user-install` left in the agent's home fails the `user-units` wall: the current
  installer, run once as the agent, removes it.
- **Managed settings (#1771):** a kit from before the `/mnt` change gets the new unit at its next setup, and T3 restarts
  once. While that restart is pending, the `managed-settings` wall does not judge the Windows folder in the T3 still
  running under the old unit (the `restart` wall judges that T3), so setup restarts it instead of taking it down. An
  `/etc/claude-code` the agent cannot read is refused before anything is written, and T3 runs on. Setup with an older
  `<sha>` writes the older unit and check together, and restarts T3 once.
- **Start limit:** a rerun within 10 minutes of five failed starts still starts T3 (`systemctl reset-failed` first).
- **An older kit's distro:** an `agent` made with a login shell gets `/usr/sbin/nologin` (`usermod`), once.
- **Packages:** setup installs `nftables`, `libatomic1` and `unzip` when `dpkg` does not list one as installed (held
  counts as installed; a distro set up by an older kit gets the two new ones at its next run; no T3 restart for
  them). It installs them after it writes its files, so `apt-get` resolves through the machine file's `nameservers`
  as they are now, and before it loads the firewall. A package install stopped half-way (`dpkg --audit` names it, or
  `/var/lib/dpkg/updates` holds a file named all digits, which `apt-get install` refuses on as well) is finished first
  (`dpkg --configure -a`, run only then). `apt-get` and `dpkg` run under `LC_ALL=C`, so a lock reads the same in
  every language. Nothing asks a question: a changed config file is kept and
  debconf takes its defaults. A lock another `apt-get` or `dpkg` holds (apt-daily on a new distro) is waited for, up
  to 5 minutes a step: `apt-get` waits for dpkg's lock itself, and setup runs `dpkg`, `apt-get update` and
  `apt-get install` again while they fail on the locks they take without a wait. A failed step stops setup, naming
  the command to run (for a lock still held, to wait for the other one); the files it wrote stay, and when one of them
  changed what T3 runs with, the walls check's `restart` wall fails (and the 2-minute check stops T3) until setup runs
  again to the end, as after a failed T3 download. A distro restart in between starts T3 again with the new files and
  firewall, without the packages.
- **The automatic update:** the same latest release again is a no-op ("up to date"), and so is a release refused or
  failed before. It saves its journal before each step that changes what T3 runs with. Stopped before the machine file
  changed (in the download, at the quiet point), the next run starts over, quiet point included; a download cut
  half-way (a folder without its `t3`, a `.staging-` or a removal's `.removing-` folder) is removed and downloaded
  again. Stopped after T3 was stopped for the database copy, or after the machine file changed (in setup, before the
  check), the next run finishes the switch, even with `autoUpdate` turned off meanwhile: if T3 runs again by then (a
  distro restart, or setup started it), it first waits for a quiet point again, and a T3 that ran the old version
  again gets a fresh database copy; cut 3 times, it rolls back instead (counted as a retry, not a `failed` release),
  after that quiet point too. Stopped in a rollback, the next run finishes the rollback: if T3 runs again by then, at
  a quiet point; the database is put back once (again only when a distro restart started the new version). Meanwhile
  the walls check stops a T3 that no longer matches the machine file, as after any setup stopped half-way. A machine
  file you changed meanwhile ends that switch: the update leaves it to you. No journal yet, an unreadable one (taken
  as empty), values of the wrong kind in it (left out, named), a bad machine file, no latest release or a GitHub
  error: it does nothing and says so.
- **A distro that is not fresh:** refused before anything is written, with the reasons: another login user, an
  `agent` with another uid or in another group, a file the kit would write that it did not write (or that was
  edited since, for example a hand-written `wsl.conf` or `policy.json`), a cron, at or ssh unit where the kit masks
  one. A fresh distro's own `wsl.conf` (systemd only) and WSL's generated `resolv.conf` are replaced.
- **Old releases:** each release has its own folder under `/opt/pc-agents/`, switched by the `current` link; old ones
  stay (small) until the distro is removed. A T3 that an older kit installed in the agent's home is left there and
  no longer run (the unit runs root's copy under `/opt/pc-agents/t3`).
- **Unsafe folders:** setup refuses a distro whose `/`, `/opt`, `/opt/pc-agents`, `/etc`, `/etc/systemd`,
  `/etc/systemd/system`, `/etc/pc-agents` or `/etc/t3code` is not root's alone.
- **No or a broken machine file:** setup and check refuse, naming the key; the unit does not start.
- **A machine file from before `platform`:** read as `wsl2`, so a WSL2 distro gets the same files byte for byte and
  T3 does not restart. A `wsl2` file on a plain box (or `linux` in WSL2) fails the `platform` wall, naming the key.
- **A plain Linux box:** each run reloads sshd (`try-reload-or-restart`: none running is fine), so a run stopped
  right after writing `pc-agents.conf` is finished by the next. An `agent` user made by hand is kept when it is the
  kit's (its uid, home and own group, then its shell narrowed to `nologin`), refused otherwise; a sudo rule is kept
  as it is and checked, never widened or removed; Docker is checked, never changed. Your own users, crontabs, sshd
  and mounts are left alone.

## Limits

- **One VM for all distros (WSL2).** WSL2 runs every distro in one VM: one kernel, one network namespace, one memory cap.
  The firewall table is therefore global and matches the agent's uid in every distro (keep `agentUid` apart from
  the other distros' users), and so are the kit's veth pair and IPv4 forwarding (`ip_forward=1`: the VM then routes
  between its interfaces for whoever sends it packets for elsewhere; on WSL2 that is only Windows itself). The
  agent's `localhost` is its own network namespace's, so other distros' localhost servers are out of its reach, and
  WSL forwards nothing the agent serves to Windows' `localhost`, and Windows' own connections to the distro come
  from a blocked range: T3 is reached over Tailscale and from `peers`.
  Global kernel switches (user namespaces, sysctls) are left alone: the unit closes them for T3 instead (except
  the two memory settings in [Memory for wsl.exe](#memory-for-wslexe), which are the VM's own). Another
  distro's root can drop or change the global nft table: the check sees it within 2 minutes and stops T3, and the
  unit's own `IPAddressDeny=` (per cgroup, not global) holds meanwhile. Abstract unix sockets belong to the network
  namespace, so the agent's are its own too.
- **IPv4 only out of the namespace:** the agent reaches the internet over IPv4 (masqueraded as the host), so the
  machine file needs at least one IPv4 nameserver; T3 is reached on the host's IPv4 addresses (Tailscale's too).
  The DNAT that forwards T3's port in sits in a table of its own, `table ip pc_agents_nat`: `fib` in an `inet`
  table needs `nft_fib_inet`, which WSL2's kernel lacks.
  Where a forward chain drops by default (rootful Docker, `ufw`; on WSL2 also Docker in another distro, which
  shares the network stack), add accept rules for `pca-host` both ways, or the agent has no network; `pc-agents
  check` notes such a chain (nft's; iptables-legacy's are not seen). `peers` needs at least one IPv4 address: T3's
  port is forwarded in over IPv4 only, and IPv6 `allow` entries now matter only to the agent's user manager
  (`keepUserManager`).
- **IPv4 forwarding is turned on for the whole host** (`ip_forward=1`): the agent's traffic is routed out through
  it. On a plain box with more than one network (two NICs, a VPN) and a forward policy that accepts, the box then
  routes between them for whoever sends it packets for elsewhere. Add a forward drop for traffic that is not
  `pca-host`'s if that matters (Docker, libvirt and Tailscale subnet routes need forwarding; the kit leaves them be).
- **The policy binds an honest T3:** it is T3 that applies the locks. The kit makes sure the T3 that runs is the one
  root installed (root-owned under `/opt/pc-agents/t3`, its hash recorded and checked), not one the agent could
  change. An agent can still start its own programs (even its own copy of T3) inside the unit: those ignore the
  policy, but stay inside every other wall.
- **Public internet is open** to the agent: the firewall blocks private ranges, not the public internet (GitHub's
  and Anthropic's addresses are many and change). Add an outbound proxy if that matters. That includes the home's
  own public address: a router that loops it back (hairpin NAT) lets the agent reach its admin page, if the router
  serves it there, and every port-forwarded device of the home. Forward no ports to devices the agent must not
  reach, and keep the router's admin page off the public side.
- **Shared with root's programs in this distro:** the system D-Bus (`/run/dbus`, its own access rules decide),
  `/dev/shm` (mode 1777; others' files keep their modes). `NETLINK_SOCK_DIAG` and abstract unix sockets are the
  agent's own network namespace's, not the distro's.
- **DNS** goes to the public `nameservers` only. A `systemd-resolved` stub (`127.0.0.53`), which may resolve LAN
  names through Windows, is out of reach: it listens on the host's localhost, not the agent's.
- **Terminals:** what the agent prints in a terminal can use escape codes, such as OSC 52, which some terminals turn
  into a write to the Windows clipboard. `pc-agents as-agent` runs with `--pty`, so the owner steps' output reaches
  your terminal that way too. Do not paste from the clipboard blindly after watching agent output.
- **Runs only while you are logged in:** the logon task (step 9) keeps the distro running while you are logged in
  and the PC is awake. Logging out, sleep, a Windows restart or `wsl --shutdown` stop T3 (the linking T3 sees this
  PC offline); the task starts it again at your next logon. Without the task, T3 stops soon after the last WSL
  window closes.
- **No namespaces in the unit** (`RestrictNamespaces=yes`): provider sandboxes that need them (bubblewrap) do not
  run; the distro is the sandbox, so use full access.
- **Tailscale, Claude Code and `gh` are yours to install** (steps 6 to 8): their installers and logins need you.
  Claude Code and logins go through `pc-agents as-agent`, never a shell as `agent`.
- **Automatic updates trust the fork's `main`:** whoever can merge to it, or change its release workflow, decides
  what the PC runs; the agent's token must have no Contents, Actions or Workflows write on the followed fork, and no
  admin bypass of its branch protection (step 8). A release that starts and answers but has a bad change stays (only
  one that does not come up is rolled back). An agent can keep an update waiting by keeping processes alive under T3
  (it cannot make one happen; after 7 days that is an alert). A process started between the quiet check and the
  stop (a few seconds: the window while setup starts) is stopped with T3. After a run stopped mid-switch, T3 may
  stay down until the next run (hourly, and 10 minutes after the distro starts). The database copy is the one from
  right before the switch: what T3 writes on the new version before a rollback is not in the database the old
  version runs on, only in the `db-replaced-` folder (yours to merge back or remove; the kit never prunes them).
- **Sigstore's keys are pinned** (`lib/sigstore-trust.json`): when Sigstore rotates its Fulcio root or Rekor key, or
  GitHub's attestations move to another log format, every new release is refused (an alert on every PC). Then
  install a kit with the new keys (step 3 again) and run `pc-agents auto-update --clear`.
- **No uninstall** but removing the distro; the distro holds nothing else. A plain box: by hand ("The way back").
- **A plain box is shared with you:** the walls hide your homes (all of `/home` but the agent's, `/root`,
  `/run/user`), `/mnt`, `/media` and `/run/media`, and keep the agent off your users and LAN. The rest of the
  system, `/srv`, `/opt`, `/var` and any other mount included, is only read-only (`ProtectSystem=strict`): files
  there that anyone may read, the agent may read too, so keep private files under a home or those mount folders. The
  kernel, `/dev/shm` and the system D-Bus are shared with your programs, as with other
  distros in WSL2. Not yet tried on a real plain box when this was written: the tests use a fake box.
- **No code hash manifest yet:** the kit's code is checked for root ownership and its written files byte for byte,
  but the code files are not hashed (T3's `t3` is). The bootstrap duplicates the heavy kit's (a shared bootstrap is
  a follow-up).

## Tests

```
python3 -I -B fork-kit/pc-agents/tests/setup.test.py
python3 -I -B fork-kit/pc-agents/tests/check.test.py
python3 -I -B fork-kit/pc-agents/tests/update.test.py
python3 -I -B fork-kit/pc-agents/tests/linux.test.py
```

A fake distro in a temporary folder (`PC_AGENTS_ROOT`, refused for root; `tests/fake_distro.py`), with fake
`useradd`, `usermod`, T3's installer, `systemctl` (it keeps which units are enabled and running, their main process
and start time, a start limit, and a T3 that dies a moment after it starts), `systemd-run` (a bare command is looked
up in the caller's `PATH`, as the real one does), `nft`, `ip` and `nsenter` (a namespace is a file; a started T3 is in
the one there then) and `curl` (a release list, and T3's answer as the version its unit started): every file and mode, a second run changes nothing, a run
stopped at every write finishes on the next and restarts T3, an upgrade stopped at every write fails `check` until
setup runs again, `SIGTERM` and `SIGHUP` end the download too, each kind of foreign distro is refused, and each wall
fails on its own when its part is taken away. `gpu`: off leaves the unit byte for byte as before the setting existed
(its hash is pinned, on both kinds), on adds only its lines (on a plain box only NVIDIA's nodes, never WSL's), off
again and an older setup's unit change nothing else, `check` refuses a unit that differs from the setting, a plain
box with `gpu` on and no NVIDIA driver (or one gone after setup) only notes it (setup, T3's start and the automatic
update go on), a restart marker from an earlier boot hides no node, and a running T3 that sees a GPU node the
setting does not give. The automatic update: off does nothing; only a newer published full release on the stable
track is taken; it waits while T3 runs an agent's process; a version that does not come up is rolled back and not
tried again; a run again changes nothing; a run stopped before or after the machine file, in setup, before the check or in a rollback is finished or rolled back; no journal, a bad one, a bad machine file, an
empty release list or an API error do nothing and say so; old versions are pruned to three; one run at a time.
A fake plain Linux box (`linux.test.py`): one run serves, a run again changes nothing, a run stopped half-way is
finished, the WSL steps are skipped and every other wall holds, a hand-made agent, a sudo rule (allow-listed or
wider), a Docker socket and sshd's config are checked, and an old machine file still reads as `wsl2`.
`checkoutCleanup`: its units run the release's copy as the agent under T3's walls, the walls check them, a run again
changes nothing, the copy refuses without settings, and off removes them.
`apps/server/src/policy/managedSettings.forkKeys.test.ts` proves the managed policy locks the fork's settings.
