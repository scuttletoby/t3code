# checkout-cleanup: agent checkouts that are over, deleted once a day

Agents make git worktrees and scratch clones and leave them. `checkout-cleanup` deletes one only when it is over
**and** nothing in it is only there. Linux, WSL, macOS and Windows; Python 3.9 or later and git, nothing else.

It fills the gap between two older tools. T3's own **Settings → Worktrees → Cleanup** takes worktrees its threads
know, and only lists clones and worktrees no thread knows. The [cleaner](../cleaner/README.md) frees many kinds of
disk space, on Linux, for the GitHub repositories its machine file lists. Where either one already covers a folder,
leave that folder out of `roots` here.

```sh
checkout-cleanup run --dry-run [--config FILE]   # print what a run would delete and why the rest stays; changes nothing
checkout-cleanup run [--config FILE]             # delete, log, warn on low disk
```

## When a checkout goes

A checkout is a folder with a `.git`, at most `depth` levels below a root. It goes only when **all** of this holds;
every other one is printed with the reason it stays.

| Must hold          | How it is read                                                                                                                                                                                                            |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| its thread is over | every T3 thread that works in it was settled, archived or deleted `days` or more ago, has no run under way and no enabled scheduled task; no T3 project lives in it                                                       |
| it is not in use   | no file in it changed and no git command worked in it for `days` (also when the thread is known); no process has its working folder in it (on Windows: it can be renamed)                                                 |
| no changes         | `git status` is empty, no file is hidden from it, no merge or rebase is unfinished, and every ignored file is one a build makes again (`regenerable`): an ignored `.env` keeps it                                         |
| all pushed         | a remote on another machine has every commit of every branch and tag **right now** (`git ls-remote`, not the stale `origin/x`). GitHub's answer holds pull request heads, so a branch deleted after a squash merge counts |
| no stash           | clone: no stash entry. Worktree: none made on its branch                                                                                                                                                                  |
| nobody needs it    | no worktree hangs off it, no clone in the roots borrows its objects, it is not locked, has no submodule and no other git folder inside                                                                                    |
| it may be deleted  | strictly inside a configured root, reached through no link, owned by this user, no mount in it, no `KEEP` file, and it holds neither the home folder nor T3's data                                                        |

**A worktree** shares its repository: deleting it leaves every branch, tag and stash there, so only its own `HEAD`
must be pushed. **No answer means keep**: a T3 database, a remote or a folder that cannot be read keeps what it was
asked about.

## Settings

The `checkout-cleanup` section of the [machine file](../common/README.md), or the same shape in a file given with
`--config` (Windows needs this: the machine file is not read there). [The example](checkout-cleanup.example.json):

| Key           | Default                                    | Meaning                                                                                                                                 |
| ------------- | ------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------- |
| `roots`       | required                                   | `[{ "path", "depth" }]`: the only folders anything is deleted in; `depth` 1 to 5 (2). One that is, or holds, the home folder is refused |
| `days`        | `2`                                        | 2 or more                                                                                                                               |
| `t3Databases` | `["~/.t3/userdata/statev2.sqlite"]`        | where T3 keeps its threads (read only). Each pattern must find a file, or everything is kept; a machine without T3 says `[]`            |
| `regenerable` | `node_modules`, `dist`, `.venv`, ...       | names of ignored files and folders that may go; setting it replaces the list (`REGENERABLE` in the tool)                                |
| `minFreeGB`   | `50`                                       | warn under this much free space                                                                                                         |
| `diskPaths`   | the home folder's disk; in WSL also `C:`   | the disks to look at. A WSL distro's disk is a file on `C:`, so that is the one that fills up                                           |
| `stateDir`    | `~/.local/state/fork-kit/checkout-cleanup` | the lock and `cleanup.log`                                                                                                              |

The low-disk warning (`low-disk`) and what needs a person (`needs-a-person`) go to the log, and through the machine
file's [alert channel](../common/README.md#the-alert-channel) when there is one (with `--config`: that file's own
`alert` section).

## Every day

```sh
python3 fork-kit/checkout-cleanup/bin/checkout-cleanup-user-install [--config FILE]     # Linux, WSL, macOS
py -3 fork-kit\checkout-cleanup\bin\checkout-cleanup-user-install --config FILE         # Windows
```

As the user whose checkouts these are, never root. It does a dry run first and installs nothing when the settings are
refused, copies the tool to `~/.local/share/fork-kit/checkout-cleanup`, and starts it daily: a systemd user timer, a
launchd agent or a scheduled task. A day missed while the machine was off runs at the next start. On Linux and WSL a
user timer runs only while the user is logged in, unless `loginctl enable-linger` is on. Run it again to update;
`--uninstall` removes the job and the copy. When the job cannot be started (a user manager that is masked or not
running), it takes back every file it wrote: a first install leaves nothing, a later one the job and copy as they were.

**A pc-agents machine** masks the agent's user manager, so no user timer runs there: turn on `checkoutCleanup` in the
kit's machine file instead ([pc-agents: Checkout cleanup](../pc-agents/README.md#checkout-cleanup-opt-in)).

**A Windows PC with WSL** is several machines: install it in each distro for that distro's folders, and on Windows for
the folders on its drives. A root on a Windows drive is refused inside WSL, because git and T3 there see neither the
Windows worktrees nor the Windows threads. Space freed inside a distro returns to Windows only when its disk file is
sparse or compacted.

## What happens when ...

- **it runs again:** what went is gone; the rest is judged anew. A second run at the same time is refused.
- **it stops half-way:** a delete first renames the checkout to `.checkout-cleanup-deleting-<name>` beside it and looks
  once more. A change seen there puts it back. A run killed after that leaves the renamed folder, which is never read
  as a checkout again: every run names it and exits 1 until a person deletes it.
- **a root is missing or empty:** named and skipped; the other roots run.
- **a worktree is broken** (its repository is gone, or it was copied or moved by hand): named and kept, always.
- **T3's database is missing, unreadable or of an unknown layout:** every checkout stays, exit 1.
- **a remote gives no answer** (offline, no login, repository gone): its checkouts stay, exit 1.

Exit 0: done. 1: something could not be read, failed, or is half deleted. 2: refused, nothing deleted.

## Limits

- A commit that was amended, rebased or reset away and is on no branch does not keep a checkout; agents rewrite
  commits all the time. A clone's copy of it goes with the clone.
- T3's own snapshots of a thread's files (`refs/t3/`) go with a clone; its thread is over by then.
- A clone outside the roots that borrows objects from one inside (`git clone --shared`) is not seen.
- Agents that work in a folder T3 was not told about count as "no thread known": only the `days` without a change
  protect such a checkout while they are idle.

## Tests

```sh
python3 -I -B fork-kit/checkout-cleanup/tests/cleanup.test.py
python3 -I -B fork-kit/checkout-cleanup/tests/install.test.py
```
