# common: code every kit shares

Not a kit of its own: each kit's installer copies these files into its version folder (and lists them in its
`MANIFEST.sha256`), so an installed kit never reads code from outside its own folder.

## The machine file

Kits are public and general; the facts of one machine (unit names, patterns, ages, on/off switches) are not.
They live in one private file per machine, which the owner writes by hand and no tool ever writes:

| OS      | Path                                                 |
| ------- | ---------------------------------------------------- |
| Linux   | `/etc/fork-kit/machine.json`                         |
| macOS   | `/Library/Application Support/fork-kit/machine.json` |
| Windows | `C:\ProgramData\fork-kit\machine.json`               |

The path is fixed: shipped commands have no option or environment variable that names another file.

```json
{
  "version": 1,
  "heavy": { "sweep": { "stop": false, "testPatterns": ["(^|/)pytest( |$)"] } }
}
```

[machine.example.json](machine.example.json) has every key a kit knows today, with made-up values.

Rules (all checked by [machine_file.py](machine_file.py); a kit that finds one broken refuses, names the file and
the reason, and changes nothing):

- **Owned by root**, and neither the file nor its folder writable by group or others. Every folder above it, up
  to `/`, is root-owned and not writable by group or others (a sticky folder such as `/tmp` is allowed), and none
  of them is a link, so nobody but root can swap a folder on the way. These checks exist only on Linux and macOS:
  on Windows the loader refuses a file that is there until they do (one that is not there is simply missing).
- **A plain file of at most 1 MiB, not a symbolic link, in a folder that is not one either.** The loader opens the
  file without following a link and checks the file it opened (owner, mode, kind), not the path, so a file
  swapped in between is caught.
- **Shape:** a JSON object with no key given twice and no deeper nesting than Python's JSON reader takes,
  `"version"` a whole number, one section per kit named after the kit's folder
  (`"heavy"`, ...) and the shared [`"alert"`](#the-alert-channel) section, camelCase keys.
- **Version:** a file newer than the kit knows is refused ("update the kit"); the kit never guesses.
- **Each kit reads `version` and its own section only.** A missing section, an unknown key in it, or a value of
  the wrong type is refused, so a typo is never silently ignored.
- **No secrets.** A key whose name says secret, token, password or private key may only hold `"file:<path>"`.

Write it as root, for example:

```
install -d -m 755 /etc/fork-kit && install -m 644 /dev/stdin /etc/fork-kit/machine.json <<'EOF'
{ "version": 1, "heavy": { "sweep": { "stop": false } } }
EOF
```

## Kits one user installs

`bin/<kit>-user-install` of checkout-cleanup, nightly-audit, gh-cache, caretaker, log-archive, slot-filler and gardener share
[user_kit.py](user_kit.py): the new copy is made and tried beside the installed one, the whole folder is switched in one
step, an error puts every file back, and only a first install starts a systemd timer. log-archive keeps a folder per
version and switches the job instead, so a job never names a file that is not there. gardener (fork-align on a Mac) and
heavy (on a Mac, by its own installer) keep a folder per version and switch the link `current`; of those folders only the
one in use and the one before it stay. fork-align's `userKits` runs all of them for each release on Linux and macOS
([which machines](../gardener/README.md#fork-align-every-repository-and-machine-on-the-latest-release)).

## The alert channel

One command per machine that every kit with something to say runs: the machine file's `"alert"` section, read
by [alert.py](alert.py). A kit that alerts (today [update-policy](../update-policy/README.md), for restarts, drift,
exposure, failed logins, new ports, full disks and missed backups, [cleaner](../cleaner/README.md), for a failed daily run, [heartbeat](../heartbeat/README.md),
when T3 stops answering or its supervisor has an event nobody acted on, [clock](../clock/README.md), when the clock is wrong, and [offsite-backup](../offsite-backup/README.md), when the storage login stops working) uses it unless its own section names a
command of its own (`alertCommand`), which wins, so a file from before the channel works as before. With neither,
the kit's alerts go only to the journal, and the kit's daily check reports the missing channel.

```json
{
  "version": 1,
  "alert": {
    "command": ["/usr/local/bin/notify-owner", "--topic", "machine"],
    "timeoutSeconds": 60,
    "readsFiles": ["/etc/notify-owner/key"]
  }
}
```

| Key              | Default  | What                                                                                             |
| ---------------- | -------- | ------------------------------------------------------------------------------------------------ |
| `command`        | required | a program (absolute path) and its arguments                                                      |
| `timeoutSeconds` | 60       | 5 to 120; then the command is stopped and the alert counts as not sent                           |
| `readsFiles`     | `[]`     | absolute paths of the files the command reads (its secret), so kits can check they can read them |

The command gets the alert's text on stdin and, in a plain environment (`PATH=/usr/sbin:/usr/bin:/sbin:/bin`,
`LANG=C.UTF-8`, nothing else of the kit's), `FORK_KIT_ALERT_KIT` (the kit's folder name), `FORK_KIT_ALERT_EVENT`
(lower case, digits and `-`: the kit's README lists its events; `test` is a test) and `FORK_KIT_ALERT_HOST`. A kit
may add its own names of the same. Exit 0 is sent; anything else is a failed alert, which the kit logs and
reports. **No secrets in its arguments:** every user can read a running program's arguments in `/proc`; an
argument that looks like a token (`ghp_...`, `github_pat_...`, `sk-...`, `xox...-`, a long hex or base64 run) is
refused. Keep the secret in a file the command reads, and name it in `readsFiles`.

**Who runs it.** Each kit runs the command as the user the kit runs as: [update-policy](../update-policy/README.md)
as root, [cleaner](../cleaner/README.md)'s daily timer as a user. So the command and its secret must work for every
kit of the machine that alerts:

- only root-run kits alert: the secret file owned by root, mode 600;
- a user-run kit alerts too: the secret file owned by that user, mode 600 (root reads it as well); or owned by root,
  mode 640, with a group that user is in.

A kit that runs as a user checks this before it relies on it, so a channel it cannot use is found when it is set up,
not at the first failure: `fork-cleaner-install install --timer` refuses (nothing changed) while the command or a
`readsFiles` file is missing or only root can use it, and `fork-cleaner plan` exits 2 and names what to fix while the
user it runs as cannot run the command or read a `readsFiles` file. Without `readsFiles` only the command is checked.

`timeoutSeconds` stops at 120 because kits alert from systemd units with a time limit: an alert that hangs must
not use up a unit's time, or the run is killed before it saves that the alert failed. A kit also caps all the
alerts of one run together (update-policy: 150 s a run, 75 s for its exposure alert); an alert with nothing left
of that is not sent and counts as failed.

A broken section (no `command`, an unknown key, a relative program, a token in it) is refused like any other
section: never taken for "no channel". After writing it, send a test alert through a kit that alerts
(`update-policy test-alert`, as root) and check it arrived; for a user-run kit, also run `fork-cleaner plan` as that
user.

## T3's message route

[t3_api.py](t3_api.py) is the one client of T3's fork routes that host kits call: the session token from a file
only its user can read (mode 600), one JSON call, and `notify(thread, request_id, text)`, which puts one message
into a T3 thread and wakes its agent (`POST /api/fork/delegate/notify`; the same request id is one message, at most
1500 characters). The [slot filler](../slot-filler/README.md) sends its "slots idle" alarm with it and starts its
tasks through it; [unit-watch](../unit-watch/README.md) sends its failed-unit alerts with it, and the
[turn-end-guard](../turn-end-guard/README.md) watchdog wakes a thread whose wait ended after its turn. `alert.redact(text)`
masks what looks like a secret in text quoted from a log before it leaves the machine.

## free/v1

The "is this machine free?" contract, its one reader and example scripts: [FREE.md](FREE.md).

## T3's agent count

[t3_slot_count.py](t3_slot_count.py) is the one reader of T3's own count of running agents (`server.agentSlots`,
from the `agent-slots.json` the server writes beside `server-runtime.json`). `read(runtime_path)` returns
`{'used', 'max'}` (`max` None: no machine limit) or why it is not read (a string): only for the pid in
`server-runtime.json`, under 90 s old, never through a link or a pipe, at most 64 KiB, and it never raises. Both
`agent-slots` hooks (fork-kit/agent-guards and fork-kit/heavy) call it, so they cannot disagree (#849).

## Loader

```python
import machine_file
section = machine_file.read_section('heavy')                  # the fixed path, owner root
sweep = machine_file.fields(section, {'sweep': (dict, machine_file.REQUIRED, None)}, 'heavy')
```

`read_section(kit, path=None, owner_uid=0)` returns the kit's section; `path` and `owner_uid` are for tests only.
`read_protected_text(path, owner_uid=0)` reads another file a kit trusts (a policy file the machine file names)
under the same file-safety rules (root owner, no link, plain file, 1 MiB, UTF-8).
`fields(obj, spec, where)` checks one object against `{key: (types, default or REQUIRED, check or None)}` and fills
in the defaults. All three raise `MachineFileError` with a message that names the file and the key. Plain Python 3
standard library.

## The installer

`kit_install.py` is the installer of the agent-guards, cleaner, clock, delegate-prepare, gardener, golive, heartbeat, playtest-web, schedule-kick, services, turn-end-guard, unit-watch and update-policy kits; each kit's `sbin/<kit>-install` is a small
subclass that names its paths, links, files and modules, and adds its own steps. `install --source FOLDER --sha
SHA`, as root:

1. **check**: refuses, before writing anything, a link path that is not the kit's (a kit may keep a plain old
   file there instead: `KEEP_OLD`), a folder that is a file or a link, a bad `--sha`, a source file that is
   missing or reached through a link, and a release whose `sbin/<kit>-install` or `common/kit_install.py` differs
   from the installer that runs (an installed installer would copy its own file list, not the release's: install
   that release with the bootstrap, which runs the release's own installer);
2. **copy**: the files into `.tmp-*` beside `versions/<sha>/`, read with no link followed, root-owned, with
   `MANIFEST.sha256`; **self-test**: every module imported, and the help of the command and of the kit's own
   installer run from the copy (a copy whose installer cannot load could never be updated or removed by it); then
   the copy is
   swapped in, in one step (`renameat2` exchange; two renames where the filesystem has none). A version folder
   that is whole and matches is kept as it is; one that differs (a stop half-way, an older installer) is made
   again beside it;
3. **switch**: `current` to it in one step; **links**: each of the kit's links in one step; the kit's own steps;
4. **record**: `installed.tsv`, what `self-check` compares.

Safe to run again (nothing changes), and to stop at any step (the next run finishes it); one installer at a time
(`<etc>/install.lock`, `uninstall` too). Old version folders stay by default because a run may still be using one
(installing the same release over a changed copy swaps in the same code). `uninstall` puts back what `KEEP_OLD`
kept last (`replaced/order`) over its link in one step, with the mode and owner the old file had, then removes the
other links, the libexec folder, the installer's own link and the etc folder. Stopped before the libexec folder
goes, it is finished by running it again; stopped while that folder goes, install again with the bootstrap, then
uninstall. It refuses while a process (its command line, with `./`, `../` and doubled slashes resolved) or a
transient systemd unit (systemd-run's unit file: a detached run, a timer still pending) names `<libexec>/` (or its
real path, where a folder above it is a link) or one of the kit's links; this uninstall and the processes that
started it do not count, and a process list it cannot read refuses. The unit folders are opened with no link
followed and never waited on, each step owned by root (or, below `<run>/user/<uid>`, that user) and on one
filesystem; a unit folder or file it cannot read that way refuses. Known limit: `<run>/user/<uid>` itself is that
user's, so where `/etc/fuse.conf` has `user_allow_other` they can mount a FUSE filesystem of their own over it, and
root's `uninstall` can then wait there forever, with both locks held (as it can reading the command line of a
process whose memory is FUSE-backed). It fails safe: nothing is removed yet, and Ctrl-C ends it and frees the
locks. Updates go through the bootstrap.

`bootstrap.sh --kit agent-guards|cleaner|clock|delegate-prepare|gardener|golive|heartbeat|playtest-web|schedule-kick|services|turn-end-guard|unit-watch|update-policy --repo OWNER/REPO --sha SHA [kit options]` checks the commit is on the protected
release branch, downloads exactly that commit and runs the kit's installer; it passes on only the kit's own options.

### Preview and limit installed versions on Linux

The shared installers and the root `heavy-install` keep all releases by default. For example, run
`fork-cleaner-install prune-versions --keep-newest 3` as root to list what would stay and go.
Add `--apply` for one cleanup. For automatic cleanup after each successful install, put the positive
integer alone in `<etc>/keep-newest` (for example `/etc/fork-cleaner/keep-newest`), a regular file owned
by root and writable only by root. Remove that file to turn automatic cleanup off. A bad setting or
failed cleanup prints a warning and leaves the completed install in place.

Each run keeps the newest N folders by modification time, the current release and the last distinct
release recorded in `installed.tsv`. An interrupted switch leaves the old record until installation
finishes. Reinstalling the same release preserves its rollback. For an older record without a rollback,
wait for an upgrade or pass `--keep-sha SHA` for the known rollback on that invocation. Repeat it to
keep additional releases. Each retained folder still pins its release in caretaker.

Only complete, unmodified installer copies qualify. Missing or inconsistent current and rollback state,
an unreadable inventory or failure to inspect running processes or transient systemd units stops cleanup.
The scan checks command lines, working directories, executables, open files and memory maps. A reference
to a specific version keeps it. A command link or `current/` can refer to an older release after a
switch, so an ambiguous reference keeps all versions of that kit. Run cleanup on the host with full
process visibility and avoid starting jobs directly from old folders during cleanup.

Apply takes the installer lock and makes a fresh plan. Each unused folder is renamed out of service
before removal. A later apply finishes an interrupted removal. An install without the setting leaves
published releases alone.

## Tests

`python3 -I -B fork-kit/common/tests/kit_install.test.py` runs the installer contract for every kit that uses
`kit_install.py`, and the bootstrap's options (a fake host in a temporary folder, no root); its red check breaks each
rule in a copy of the engine or the bootstrap and shows its test then fails.
`python3 -I -B fork-kit/common/tests/machine_file.test.py` (temporary files only, no root). Its red check breaks
each file-safety rule in a copy of the loader and shows the test for that rule then fails.

Every guard suite imports [tests/guard_env.py](tests/guard_env.py) before any guard code. An agent runs these suites
inside a T3 thread, and a refusal under test would otherwise ask the owner "Allow this once?" for real.
