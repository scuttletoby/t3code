# services: a project's always-on services, declared by the owner, run as systemd units

A project's small always-on helpers (a mail watcher, a website, a bot) are declared in one root-owned file per
project. `fork-services install` turns each into a systemd unit that restarts on failure and logs to the journal;
each crash-and-restart is reported to a T3 thread through [unit-watch](../unit-watch/README.md); `fork-services list`
shows every service of the machine, its state and its health. Part of
[#994](https://github.com/scuttletoby/t3code/issues/994) (S2). The cross-machine inventory and the T3 panel (S5) read
`fork-services list --json`.

It names no project: projects supply only their declaration.

## Declarations

`/etc/fork-kit/services/<project>.json`, written by the owner as root (root-owned, not writable by group or others,
no link on the way: the same rules as the [machine file](../common/README.md#the-machine-file)). **Never read from a
project's checkout:** what an agent commits there never becomes a unit, least of all a root one. A project keeps a
template in its own repository, and the owner copies it here after reading it. [project.example.json](project.example.json):

```json
{
  "version": 1,
  "services": {
    "web": {
      "scope": "system",
      "user": "app",
      "command": ["/usr/bin/node", "/srv/app/server.js", "--port", "8080"],
      "workingDirectory": "/srv/app",
      "envFile": "/etc/fork-kit/services/app.env",
      "restartSeconds": 5,
      "health": {
        "command": ["/usr/bin/curl", "-fsS", "http://127.0.0.1:8080/health"],
        "timeoutSeconds": 10
      }
    }
  }
}
```

| Key                | Default    | What                                                                                                  |
| ------------------ | ---------- | ----------------------------------------------------------------------------------------------------- |
| `scope`            | (required) | `system` (the system manager, `User=user`) or `user` (that user's own manager, which needs lingering) |
| `user`             | (required) | who it runs as                                                                                        |
| `command`          | (required) | the program by its full path, then its arguments; taken word for word (no shell, no `%` or `$`)       |
| `workingDirectory` | none       | a full path                                                                                           |
| `envFile`          | none       | `KEY=VALUE` lines systemd reads at start: where secrets go, root-owned like the declaration           |
| `restartSeconds`   | 5          | how long systemd waits before it starts a crashed service again (1 to 3600)                           |
| `health`           | none       | `command` (full path) and `timeoutSeconds` (10, 1 to 60): exit 0 means healthy                        |

Project and service names are lower-case letters, digits and `-` (up to 40). `install` also refuses a service whose
program (or health program) someone other than root or its own user could change, an env file that is not
root-owned, and a system unit while the machine file names no `notifyUser` (below).

## Units

`fork-svc.<project>.<name>.service`, in `/etc/systemd/system/` or `/etc/systemd/user/` (with `ConditionUser=`, so only
its user's manager runs it): `Restart=on-failure`, the health command as `ExecStartPost=` (a service that fails it at
start counts as a crash), and an `ExecStopPost=` that reports the stop. The unit's first line says the kit wrote it.
**A unit the kit did not write is never overwritten or removed**, a link neither: `install` refuses the whole project
and says which file is in the way.

`install` writes and loads units; it starts and restarts nothing. A changed unit of a running service says so:
`fork-services restart` makes it use the new one.

## Commands

```sh
fork-services install [PROJECT ...]      # as root; every project when none is named
fork-services uninstall PROJECT [NAME]   # as root: stop, disable and remove the kit's units
fork-services start PROJECT NAME         # enable --now: it comes back after a reboot
fork-services stop PROJECT NAME          # disable --now: it stays stopped
fork-services restart PROJECT NAME
fork-services status PROJECT NAME
fork-services list [--json]
fork-services logs PROJECT NAME [-n N]
```

A system service is controlled as root. A user service is controlled as its user, or as root (through
`systemctl --user --machine=USER@`). `status` and `list` read anyone's; a manager this caller cannot reach is state
`unknown` with the reason, never left out. They run the health command of each running service now, as the caller.

`list --json` (schema `fork-services/1`) is the stable answer for the inventory: `machine` and, per service,
`project`, `name`, `unit`, `scope`, `user`, `declared` (`false`: left over; `null`: its declaration cannot be read),
`installed`, `upToDate` (the unit is what `install` would write now), `state` (`running`, `starting`, `stopping`,
`stopped`, `failed`, `not-installed`, `unknown`), `activeState`, `subState`, `enabled`, `restarts` (systemd's count
since the unit was loaded), `since`, `health` (`ok`, `failing`, `not-checked` when not running, `none`),
`healthDetail` and `problem`; plus `problems`, the declarations that cannot be read. Keys are only ever added.

## Crash reports

Each run that stops without success (`$SERVICE_RESULT` is not `success`: an exit code, a signal, a core dump, a
timeout, a failed health check at start) runs `fork-services hook`, which sends **one** message per stop through
`unit-watch note` to unit-watch's thread, and prints it in the journal. A stop someone asked for, or a program that
ends well, sends nothing. Nothing polls: the report comes from the stop itself. A service that keeps crashing until
systemd's start limit stops it is `failed`, which unit-watch reports as every failed unit.

A user service's hook runs as its user, with that user's unit-watch settings. A system service's hook runs as root
(`ExecStopPost=+`) and sends the note as the machine file's `"services".notifyUser`, the user T3 and unit-watch run
as. A note that cannot go out (T3 down) stays in unit-watch's outbox and goes with its next scan; the stop never fails
because of it.

## Settings

The machine file's `"services"` section ([fork-kit/common/README.md](../common/README.md)), optional:

| Key                                    | Default                                     | What                                           |
| -------------------------------------- | ------------------------------------------- | ---------------------------------------------- |
| `notifyUser`                           | none                                        | who a system service's crash report is sent as |
| `machineName`                          | the host name                               | the name in the report and in `list --json`    |
| `systemctl`, `journalctl`, `unitWatch` | `/usr/bin/...`, `/usr/local/bin/unit-watch` | absolute paths                                 |

## Runs again, stops half-way, old or empty state

- **Again:** `install` writes only what differs, byte for byte, and reloads a manager only when it wrote one of its
  units or systemd says it still has an old one (`NeedDaemonReload`, not loaded): a second run changes nothing.
  `uninstall` of what is gone says so; `start` and `stop` again are no-ops in systemd.
- **Half-way:** each unit is written to a temporary file beside it and renamed over (systemd ignores the `.tmp`
  name); the reload comes last. A run stopped before its reload is reloaded by the next `install`, because systemd
  says the unit needs it. `uninstall` stops a unit before it removes the file, and keeps the file when the stop
  fails, so a running service is never left without its unit.
- **Old or empty:** no declarations folder is an empty list. A service taken out of its declaration (or a whole
  declaration removed) is listed as left over and keeps running; only `uninstall` stops and removes it. A declaration
  that cannot be read is a `problem` in `list`, and its units stay as they are.

## Install

As root, from a release commit (fork-kit/common/bootstrap.sh):

```
sh fork-kit-bootstrap.sh --kit services --repo OWNER/FORK --sha RELEASE_SHA
```

It installs `/usr/local/bin/fork-services` (and `/usr/local/sbin/fork-services-install`: `self-check`,
`uninstall`); see [common/README.md](../common/README.md#the-installer). It writes no declaration and no unit.
`uninstall` is refused while a unit `fork-services install` wrote is there (its `ExecStopPost=` runs this kit's
code): `fork-services uninstall PROJECT` first. Crash reports need [unit-watch](../unit-watch/README.md) installed
and set up for the user they go out as.

## Limits

- `Restart=on-failure`: a program that exits 0 by itself is not started again and sends no report; `list` shows it
  `stopped`. Exit non-zero on a failure.
- The health check at start runs once, inside systemd's start timeout: a service that needs time to come up has a
  health command that waits (`curl --retry`).
- Only the program is checked: an argument that names a script in a folder an agent can write gives that agent the
  service. Keep what a service runs out of checkouts.
- A report needs T3 running to reach the thread; until then it is in the journal and unit-watch's outbox.
