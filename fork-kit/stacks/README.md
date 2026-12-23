# stacks: named Docker compose stacks on one host, with port leases, holds and a stale finder

A project's tools start on-demand container stacks (a test network, a website preview) by name. This kit gives each
stack a lease on a block of host ports that no other stack on the host has, one command at a time per stack (a
hold), a teardown that leaves no container, volume or network behind, and a list that marks stale stacks. It names no
project: the caller passes the stack's name, compose file and port offsets; the host's facts live in the machine file.

Part of [#994](https://github.com/scuttletoby/t3code/issues/994) (S3a, S4). The reaper (S6) and placement, GPU and
previews (S7) come later.

Used from a checkout of the fork for now: `python3 -I -B fork-kit/stacks/bin/stacks ...`, a link to it, or
`import stacks` with `fork-kit/stacks/lib` on the path. No installer yet.

## Python

```python
st = stacks.Stacks(root, prefix, port_base, block, max_stacks)   # or stacks.cli.from_machine_file()
with st.hold(name, owner):                  # StackBusy at once, naming the holder, if another command holds it
    lease = st.acquire(name, {'web': 0, 'db': 3})   # the same lease again for a known name; else a free block
    # docker compose -p lease['project'] -f <compose file> up -d, publishing lease['ports']
    st.teardown(name)                       # containers, volumes and networks gone; the lease stays
    st.release(name)                        # teardown, then the lease gone
st.list()                                   # every stack and orphan: lease, containers, busy, heldBy, stale
st.in_use()                                 # [(name, why)] of held or running stacks: the host is busy
```

`Stacks(..., owner_alive=fn)` marks a stack stale when `fn(owner)` is `False`. `Stacks(..., optional=[service])`
names services that come and go (a helper started per run): stopped or gone, they never make a stack stale, and
they alone do not count as running. `host_lock(what)` runs one step at a
time on the host (a memory check and the start after it). `hold(name, owner, token)` and `held_with(name, token)` /
`join(name, token)` let a command the holder runs act under its hold.

## Command

```sh
stacks list [--json]
stacks get NAME
stacks acquire NAME --port web=0 --port db=3 [--owner O]   # prints the lease
stacks teardown NAME [--stop-seconds N]
stacks release NAME [--stop-seconds N]
stacks hold NAME [--owner O] -- COMMAND ...               # stacks commands COMMAND runs act under the hold
stacks busy [--json]                                     # is a stack held or running here? (free/v1)
```

Exit codes: `0` done, `2` refused or failed (the reason on stderr), `75` busy (another command holds the stack).

## Busy for idle restarts

`stacks busy` answers by [free/v1](../common/FREE.md): exit `75` and a reason naming the stacks while one is held
(leased or not) or leased with all its containers running; `0` otherwise. A stale stack (nothing runs, a stopped
container, an orphan) is free. A damaged lease is busy, as whether it runs cannot be told; so is anything it cannot
read (a state root or lock folder it cannot list, a machine file it refuses, a Docker that fails): `cannot tell: ...`.
A host with no state root yet, or with no `stacks` section (or no machine file), runs no stacks and is free. Docker is
asked only about leases nobody holds, so a host without stacks never wakes it.

[stacks-busy](../common/free/stacks-busy) is the free script for it: name a root-owned copy in update-policy's
`busyScripts` (or a desk's `freeCommand`). It asks the Docker its caller reaches (as root: the system one); stacks on
a rootless Docker are not seen as running there, so list that user in update-policy's `containerUsers` too.

## The machine file

The `stacks` section of `/etc/fork-kit/machine.json` (macOS: `/Library/Application Support/fork-kit/machine.json`),
written by the owner as root ([fork-kit/common/README.md](../common/README.md)):

```json
"stacks": { "stateRoot": "/var/lib/fork-stacks", "prefix": "stack-", "portBase": 42000, "block": 20, "maxStacks": 8 }
```

| Key         | What                                                                                                         |
| ----------- | ------------------------------------------------------------------------------------------------------------ |
| `stateRoot` | Leases and holds. Owned by the user who runs docker; every caller on the host runs as that user.             |
| `prefix`    | Compose project prefix (default `stack-`): a stack's project is `prefix + name`; `list` finds orphans by it. |
| `portBase`  | First host port of block 0. Block N is `portBase + N*block` to `+block-1`.                                   |
| `block`     | Ports per stack; a caller's port offsets must be below it.                                                   |
| `maxStacks` | Blocks on the host.                                                                                          |

## State

- **A lease** is `<stateRoot>/<name>.json`, `{"schema": "stack-lease/1", "name", "project", "slot", "ports",
  "owner", "created"}`, written by tmp+fsync+rename. A block is leased only when every port in it is free.
- **A hold** is an flock on `<stateRoot>/.locks/<name>.lock`: the kernel drops it when its process ends, however it
  ends. `<name>.holder` beside it says who and since when, and is only believed while the lock is held.
- **Again:** `acquire` of a known name returns the same lease; `teardown` and `release` are idempotent.
- **Half-way:** a teardown cut off leaves the lease, and the stack shows as stale until the next one finishes;
  containers, volumes and networks without a lease show as orphans by their compose project label.
- **Old or empty:** a missing `stateRoot` is created at the first `acquire`. A lease file that does not parse, has
  another schema or names a project outside this host's `prefix` is damaged: its port block is unknown, so no new lease is made and the kit never deletes it (tear
  the stack down, then remove the file by hand).

Stale (`list`): an orphan, a damaged lease, an owner that has ended, a lease with nothing running, or a lease whose
containers are not all running. A held stack is never stale.

## Tests

```sh
python3 -I -B fork-kit/stacks/tests/stacks.test.py
```
