# `server.activityProbe`

Default: `false`, which leaves the machine as upstream's. Decided in [#2955](https://github.com/scuttletoby/t3code/issues/2955).

When enabled, local programs can read active thread titles and command descriptions without signing in.

Lets a program on the same machine ask the running server "is T3 busy?" without touching its data:
`GET /api/fork/activity` answers with the running, queued and waiting turns, pending approvals and
questions, background tasks and running terminal commands, counted as the automatic updater counts
them, and `quiet: true` only when all are zero. It writes nothing and needs no sign-in, so it answers
only a program on this machine: a peer whose address is loopback or one of this machine's own
interface addresses, whose request carries no proxy headers (a Tailscale Serve or tunnel request) and
no browser markers (`Origin`, `sec-fetch-site`, `sec-fetch-dest`, a `sec-fetch-mode` other than Node's
`cors`, or a `Host` that is neither loopback nor one of this machine's own IP addresses). The caller
is checked first: every other caller gets a plain `404 Not Found` that names neither the setting nor
the fork, whether the probe is on or off. Off, a local caller gets a 404 that says so, which the
reader reports as `off`.

Limits:

- A TCP-level forward to a local address adds no headers and lets its client choose the `Host`, so it
  looks local: `ssh -L`/`-R`, `tailscale serve --tcp`, socat, editor port forwarding. Whoever can open
  one can already reach this machine's local addresses.
- The reader asks the server on the bound address recorded in `server-runtime.json` only when that
  address is loopback or belongs to one of this machine's own network interfaces (never an external
  address), falling back to `127.0.0.1` otherwise. If a server's recorded interface address disappears
  from this machine and nothing listens on loopback, the reader reports `unreachable`.
- **Advisory, not a gate an agent cannot pass.** The reader takes the port and the pid from
  `server-runtime.json`, which anything running as the T3 user can rewrite, agents included, and the
  `pid` in the answer is the server's own claim. An agent can point the reader at a port of its own
  that answers `quiet: true` with T3's pid, and the reader exits 0. The pid check only catches a
  port another program reused by accident. A gate that must hold against agents has to take the port
  and pid from a source agents cannot write (passed in by a root-owned caller, or a root-owned
  file), or check that the listening socket on that port belongs to that pid (on Linux: the socket
  inode for the port in `/proc/net/tcp` and `/proc/net/tcp6` against the links in `/proc/<pid>/fd`).

Switch on in `settings.json`: `"activityProbe": true` (read on every request, no restart). The
program to call is `t3 __fork-report --base-dir <home> --activity`: it finds the server from the
home's `server-runtime.json`, asks it, prints one line of JSON (`quiet`, then `reason`, then `state`:
`quiet`, `busy`, `stopped`, `off`, `unreachable` or `unknown`) and exits 0 only for `quiet`. Every
other state exits 1, so a quiet check that runs it fails closed: a server still starting (it answers
nothing until it accepts commands), stopping, gone, too old to know the route, or with the probe off
counts as busy. Only `quiet` and `busy` come from the server; `stopped` means no live process holds
the home. A quiet check wraps it in a script with no arguments, for example
`exec /path/to/t3 __fork-report --base-dir /path/to/home --activity`; the go-live kit's
`t3-golive-quiet` is one ([fork-kit/golive](../../../fork-kit/golive/README.md#quiet-command)).

The answer's `activity.busyThreads` lists the threads that hold work (thread id, its four counts,
and `openBackgroundTasks`; same probe version: the fields were added, none changed).
`openBackgroundTasks` is the background work open now on any of the thread's provider sessions, even
while a turn runs or is queued; `backgroundTasks` is never below it, so a build an older session still
runs after the turn settled keeps the thread busy and listed. Each entry also carries the thread's
`title` and `backgroundWork` (the first five pieces of its open background work, each a `kind` such
as `command`, `monitor`, `subagent` or `tool` and a shortened `description`), and the reader's busy
`reason` names the first threads that hold T3 and what they run (`...; held by "title" (id): 1
background task: command "..."`), so a wait that cannot end (a command waiting for this very switch)
is seen at once ([#2627](https://github.com/scuttletoby/t3code/issues/2627)).

Tasks delegated to another machine (`delegate_task` with a target environment) do not make T3 busy:
they run there, a restart does not stop them, and the next start follows each again and brings its
result to its parent, also when it ended while T3 was down or that machine is offline at the start.
They are counted apart in `activity.remoteDelegates` (and per thread), never in `backgroundTasks`; a
quiet reading mentions them. A build older than this counts them as background tasks, so it stays
busy as before.
With `--always-on-threads <id,id>` the reader leaves those threads' running, queued and waiting
turns and pending requests out, for an orchestrator that is always on and would otherwise keep T3
busy for ever, but only for a thread whose `openBackgroundTasks` is 0; every terminal command still
counts. A server too old to list its threads or their open work, or a busy reason the counts do not
explain, stays busy then.
