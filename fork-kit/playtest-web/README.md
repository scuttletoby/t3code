# playtest-web: a playtest adapter for web projects

A general [playtest adapter](../../docs/fork/playtest.md) for any project with a hot-reload dev server (`next dev`,
`vite`, ...). A person tries the app while an agent changes it, round by round: `claim` starts the project's dev
server on the session's worktree, on a free port of the project's range; a round needs no rebuild (the server
reloads the worktree itself), so `push` only checks the claim and starts the server again if it stopped; `renew`
keeps the claim; `release` stops the server and frees the port. Nothing in the kit names a project: its facts are in
a file the owner writes on the host ([Project file](#project-file)).

Linux (it reads `/proc`). Plain Python 3 standard library.

## Install

From a commit on the fork's protected `ci-release` branch, with the shared bootstrap, as root:

```sh
sh fork-kit-bootstrap.sh --kit playtest-web --repo OWNER/FORK --sha RELEASE_SHA
```

It installs `/usr/local/bin/playtest-web` (and `/usr/local/sbin/playtest-web-install`: `self-check`, `uninstall`);
see [common/README.md](../common/README.md#the-installer) for what every kit's installer does. It writes no
project file. `uninstall` is refused while a playtest's dev server runs; it leaves the project files.

## Project file

`/etc/fork-kit/playtest-web/<project>.json`, written by the owner as root (root-owned, not writable by group or
others, no link on the way: the same rules as the [machine file](../common/README.md#the-machine-file)). An agent
can change neither it nor the settings that name it, and nothing is read from the worktree but the files the dev
server itself serves. [project.example.json](project.example.json):

```json
{
  "version": 1,
  "command": [
    "/usr/bin/pnpm",
    "exec",
    "next",
    "dev",
    "--hostname",
    "127.0.0.1",
    "--port",
    "{port}"
  ],
  "ports": { "from": 4100, "to": 4109 },
  "envFile": "/home/t3/.config/playtest-web/example.env",
  "targets": ["web"],
  "leaseMinutes": 30,
  "readySeconds": 90
}
```

| Key            | Default  | What                                                                                                                                                                                                               |
| -------------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `command`      | required | The dev server: its program by full path (never a bare name: the `PATH` and the worktree are the agent's), then its arguments; `{port}` in any argument is the claim's port. Run in the worktree, without a shell. |
| `ports`        | required | `{"from": N, "to": M}`, 1024 to 65535, at most 1000 ports: one per session at a time. A port something else listens on is skipped.                                                                                 |
| `envFile`      | none     | `NAME=value` lines given to the server (read as data, never by a shell). Outside the worktree, a plain file owned by root or the user T3 runs as, not writable by group or others. The server also gets `PORT`.    |
| `targets`      | any      | The targets an agent may ask for (`playtest` tool `start`); any other is refused (exit 10).                                                                                                                        |
| `leaseMinutes` | 30       | 5 to 1440. How long a claim lives without a renew: then the server stops and the port is free, with no T3. Set the playtest `renewMinutes` well under it.                                                          |
| `readySeconds` | 60       | 1 to 600. How long `claim` (and a `push` that starts the server again) waits for the server to answer on its port; then it fails with the end of the server's log.                                                 |

## The steps

In **Settings → Fork → Playtest sessions** (or the project's own `projectOverride.playtest`), with the project's
name:

```json
{
  "enabled": true,
  "claim": {
    "argv": ["/usr/local/bin/playtest-web", "claim", "--project", "example-app"],
    "timeoutSeconds": 120
  },
  "renew": {
    "argv": ["/usr/local/bin/playtest-web", "renew", "--project", "example-app"],
    "timeoutSeconds": 60
  },
  "push": [
    {
      "name": "serve",
      "argv": ["/usr/local/bin/playtest-web", "push", "--project", "example-app"],
      "timeoutSeconds": 120
    }
  ],
  "release": {
    "argv": ["/usr/local/bin/playtest-web", "release", "--project", "example-app"],
    "timeoutSeconds": 60
  }
}
```

| Step      | Exit 0                                                                       | Exit 10                                                                                                               |
| --------- | ---------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| `claim`   | the server listens on its port; the same session again: nothing changed      | every port of the range is in use, the target is not one of `targets`, or the session's claim is for another worktree |
| `renew`   | the expiry moved forward (never back), also while the server is down         | the session holds no claim (released, or it expired)                                                                  |
| `push`    | the claim is this session's and this worktree's, and the server runs (again) | the session holds no claim, or its claim is for another worktree                                                      |
| `release` | the server is stopped and the port free; also with no claim, and run again   | (never)                                                                                                               |

Any other exit is a failure (a bad project file, a server that does not listen in `readySeconds`, a server that
listens beyond loopback or beside another program on its port, a lock another step held for 30 s, a server that
did not stop: the claim is then kept so the next `release` finds it). `push` is the guard and goes first; a project
that needs more per round (a database migration) adds its own step after it, an installed script of its own, never a
command from the worktree.

`push` prints the server's address, `url: http://localhost:<port>/`, which the agent sees in the round's answer.
`playtest-web status --project NAME` lists the project's claims on the machine (session, address, running, minutes
left, worktree).

## Opening it

The server listens on the T3 host's `localhost:<port>`. Open `http://localhost:<port>/` in T3's browser: the
agent with `preview_open`, the person from the thread's browser. On web and mobile the tab is streamed from the
host; on desktop it loads locally through the preview tunnel, and the port can be forwarded from the thread's
**Servers** list or **Forwarded ports** ([remote access](../../docs/user/remote-access.md#browser-on-a-remote-environment)).
So it works from any linked device, and the port never has to be open on the network: give the server
`--hostname 127.0.0.1` (or its tool's option) where it would listen on every address. The kit checks it: the server
is ready when a process of the claim listens on the port, and only on loopback (`127.0.0.1`, `::1`); a server that
listens on another address (`0.0.0.0`, `::`), or another program on the same port, fails `claim` (or `push`) and is
stopped.

## How it holds up

The steps follow [What every step must survive](../../docs/fork/playtest.md#what-every-step-must-survive):

- **Its own session.** `claim` starts a small supervisor (`playtest-web supervise`, this kit's code) with `setsid`,
  output to a log of its own, so it outlives the step's process group and holds none of the step's output open. The
  supervisor starts the dev server in the worktree and stays with it.
- **A mark, not a pid.** Every process of a claim carries a random mark in its environment
  (`PLAYTEST_WEB_CLAIM`). "Running" and "stop" look for that mark among the user's processes, so a reused pid,
  another project's server or a child that left the process group is never mistaken; nothing is killed by name. A
  signal goes through a handle on the process (a pidfd), taken before the mark is read again, so a pid given to
  another process between the look and the signal gets nothing, and "stopped" waits on those handles. A daemon the
  dev server starts (a build daemon, a file watcher) carries the mark too and stops with it.
- **Its own environment.** The supervisor runs with the step's environment; the env file reaches only the server,
  so nothing in it (`XDG_STATE_HOME`, `HOME`) moves the supervisor's state folder. The server stops when its
  supervisor ends (killed), so the lease never has nobody to end it.
- **One lock per project.** Every step and the supervisor change claims only under
  `<state>/<project>/lock`, so a step a crashed T3 left running and the `release` that follows never both act.
  Claims are files, `<state>/<project>/claims/<session>.json` (`<state>`: `$XDG_STATE_HOME/playtest-web`, else
  `~/.local/state/playtest-web`), written whole and renamed into place; the server's log is beside them in `logs/`.
- **It expires by itself.** The supervisor stops the server and frees the port once `leaseMinutes` pass with no
  renew (T3 gone, the machine asleep and back); the next `claim` also ends an expired claim it finds. A claim is
  removed only once its server stopped: an end whose stop failed keeps the record (and its mark) and is tried again.
- **One port, one claim.** A port is picked under a lock of all the user's projects and is never one another
  project's claim names, so two projects whose ranges meet never start on the same port.
- **Old state.** A claim of another session is never taken over: the next port is used, or `claim` exits 10. A
  record that does not read (a hand edit) counts as no claim; one with a field of the wrong kind counts as expired
  (its server, found by its mark, is stopped), so it never blocks the project. A server that died between rounds
  keeps its port (`renew` says so); the next `push` starts it again.
