# checkout-cleanup: agent checkouts that are over, deleted on the event

Agents make git worktrees and scratch clones and leave them. `checkout-cleanup` deletes one only when it is over
**and** nothing in it is only there and nothing uses it. It runs on the event that makes a checkout over (a T3 thread
ended, a pull request closed), not on a timer, and has no wait or age rule. Linux, WSL, macOS and Windows; Python 3.9
or later and git, nothing else (`gh` to ask GitHub about pull requests).

It fills the gap between two older tools. T3's own **Settings → Worktrees → Cleanup** takes worktrees its threads
know, and only lists clones and worktrees no thread knows. The [cleaner](../cleaner/README.md) frees many kinds of
disk space, on Linux, for the GitHub repositories its machine file lists; it now runs only on a low disk (its safety
net), so list its repositories' worktree folders in `roots` here too.

```sh
checkout-cleanup event --thread ID [--config FILE]   # a T3 thread was archived, deleted or settled, or its task ended
checkout-cleanup event --branch NAME [--config FILE] # a pull request from branch NAME was closed or merged
checkout-cleanup event --path FOLDER [--config FILE] # a folder T3 is done with (a worktree it removed, its clone)
checkout-cleanup run [--config FILE]                 # every checkout in the roots (by hand)
... --dry-run                                        # print what it would delete and why the rest stays; changes nothing
checkout-cleanup check [--config FILE]               # only: can it read its settings, its roots and T3's databases (exit 2: no)
```

`event` takes `--thread`, `--branch` and `--path` as often as needed. A thread event checks the thread's own
folders and those of subagents that end with it, including nested subagents. It reads these from T3's current
database. A branch event checks every checkout whose HEAD is on the branch. A path event checks the checkout
at, in or around the folder. `run` judges all checkouts by the same rules. Either command waits for any running
cleanup and finishes any delete an earlier run stopped half-way before judging new checkouts.

## When a checkout goes

A checkout is a folder with a `.git`, at most `depth` levels below a root, whose name matches one of the root's `match`
patterns when it has them. It goes only when **all** of this holds; every other one is printed with the reason it stays.

| Must hold         | How it is read                                                                                                                                                                                                                                                     |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| it is over        | every T3 thread that works in it was settled, archived or deleted, has no run under way and no enabled scheduled task. When no thread knows it: GitHub says a pull request of its branch ended (merged or closed) with its HEAD as head                            |
| it is not in use  | no T3 project lives in it; no open pull request has its branch (asked when its origin is on GitHub and `gh` is here); no process works in it, runs from it, or has a file in it open or mapped (on Windows: it can be renamed); no thread took it during the check |
| no changes        | `git status` is empty, no file is hidden from it, no merge or rebase is unfinished, and every ignored file is one a build makes again (`regenerable`): an ignored `.env` keeps it                                                                                  |
| all pushed        | a remote on another machine has every commit of every branch and tag **right now** (`git ls-remote`, not the stale `origin/x`). GitHub's answer holds pull request heads, so a branch deleted after a squash merge counts                                          |
| nothing dropped   | no commit that only a reflog has: a worktree's own `HEAD` reflog, in a clone all of them ([more](#commits-only-a-reflog-has))                                                                                                                                      |
| no stash          | clone: no stash entry. Worktree: none made on its branch                                                                                                                                                                                                           |
| nobody needs it   | no worktree hangs off it, no clone in the roots borrows its objects, it is not locked, has no submodule and no other git folder inside                                                                                                                             |
| it may be deleted | strictly inside a configured root, reached through no link, owned by this user, no mount in it, no `KEEP` file, and it holds neither the home folder nor T3's data                                                                                                 |

The dependency search includes the configured roots themselves and, within each root's depth, excluded
names, nested checkouts and bare repositories. It skips links and Git internals when walking folders.
Only an outer checkout strictly below a root can go. A checkout that contains a configured root stays.
A clone or worktree stays if another checkout needs a Git directory or object store anywhere inside it.
Unreadable or changing Git paths also prevent removal. A Git folder, object store or lender that is **not there**
stops only the checkouts that hold its path: nobody can lose objects that are already gone. If it appears before the
check ends, the delete stops.

Others may work in the roots during a run. A file saved beside the checkouts changes nothing. A new folder is searched
like the others, and a checkout that another job removes stops nothing. When a Git path that was read changes, a run
searches again, up to three times. A checkout kept only for such a change is no error: the total counts them, and the
next run looks again. When that kept more than half of the checkouts in two runs in a row, it is a problem for a person
(exit 1 and the alert): such a machine never frees its disk.

**A worktree** shares its repository: deleting it leaves every branch, tag and stash there, so only its own `HEAD`
must be pushed. It stays if its registration has private refs or logs besides the `HEAD` reflog, even if the
corresponding ref is gone. **A partial clone** (`--filter`) lacks most commits a remote names. Git would fetch each
missing object it was asked for, so the check lists the repository's own objects once per run and compares with that list.
It can also lack the committed content of a file that is there. Git asks for it when it compares every file again (after
the folder was moved to another disk) under `text=auto` or `core.autocrlf`. So the check first compares each file's own
hash with the index, in a private copy of the index (git 2.41 or later; an older git keeps the checkout, exit 1). A file
that differs from a commit whose content is not there keeps the checkout as a change does, without exit 1.
**No answer means keep**: a T3 database, a remote or a folder that cannot be read keeps what it was
asked about. The one exception is a process: one of another user, or one that ends during the check, shows none of its
files and counts as using nothing.

### Commits only a reflog has

Work dropped by `git reset`, or a detached commit left behind, is on no branch and would go with the checkout. Such a
commit keeps it, and the log names the commit and the file. But an amend, a rebase, a cherry-pick or a squash leaves
such commits too, so one keeps nothing when **every file it changed** lives on in a commit that stays: one a remote
has, or for a worktree one on a branch or tag of its repository. A file lives on when such a commit, made since the
dropped one was written, changed the same file and

- left it exactly the same (or deleted it too), or
- has every line the dropped commit added and none it removed, in the file or in that commit's own change of it.

Anything else keeps the checkout: a line an amend rewrote, a binary or a file over 4 MB that differs, lines that only
changed places, a file whose name changed since, the result of a conflicted merge. An empty reflog names nothing (git
has let go of those commits); a missing or damaged one keeps the checkout.

A commit that the reflog names but git does not find keeps the checkout too, exit 1, and the log names it. Another
repository may have been in that place for a moment, so "not found" does not prove that the commit is gone. If it really
is, look at the checkout and delete it by hand.

## Settings

The `checkout-cleanup` section of the [machine file](../common/README.md), or the same shape in a file given with
`--config` (Windows needs this: the machine file is not read there). [The example](checkout-cleanup.example.json):

| Key             | Default                                    | Meaning                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| --------------- | ------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `roots`         | required                                   | `[{ "path", "depth", "match" }]`: the only folders anything is deleted in; `depth` 1 to 5 (2). One that is, or holds, the home folder is refused. `match` (optional): only checkouts whose own folder name fits one of these patterns (`["wt-*"]`, case counts), for a folder that also holds checkouts nobody may delete. An empty list, an empty name or a path is refused, so a slip never widens a root; without `match` every name counts |
| `githubCommand` | `["gh"]`                                   | the program that asks GitHub (`gh api`, with its own login). Missing: a checkout no thread knows stays, a known one is judged by its threads                                                                                                                                                                                                                                                                                                   |
| `days`          | none                                       | an older setting, read and ignored: there is no wait any more                                                                                                                                                                                                                                                                                                                                                                                  |
| `t3Databases`   | `["~/.t3/userdata/statev2.sqlite"]`        | where T3 keeps its threads (read only). Each pattern must find a file, or everything is kept; a machine without T3 says `[]`                                                                                                                                                                                                                                                                                                                   |
| `regenerable`   | `node_modules`, `dist`, `.venv`, ...       | names of ignored files and folders that may go; setting it replaces the list (`REGENERABLE` in the tool)                                                                                                                                                                                                                                                                                                                                       |
| `minFreeGB`     | `50`                                       | warn under this much free space                                                                                                                                                                                                                                                                                                                                                                                                                |
| `diskPaths`     | the home folder's disk; in WSL also `C:`   | the disks to look at. A WSL distro's disk is a file on `C:`, so that is the one that fills up                                                                                                                                                                                                                                                                                                                                                  |
| `stateDir`      | `~/.local/state/fork-kit/checkout-cleanup` | the lock, `cleanup.log`, the delete journals and `mostly-busy` (the last run kept most checkouts for a change)                                                                                                                                                                                                                                                                                                                                 |

The defaults cover `.ruff_cache`, `.pytest_cache` and `.mypy_cache` even when their own `.gitignore` makes Git
list each entry separately. If you replace `regenerable`, include both the folder name and its contents
(for example, `".ruff_cache"` and `".ruff_cache/*"`). A plain name such as `build` still covers only that entry.

Use `regenerableByRepository` to add ignored build output of a single GitHub repository. Replace
`example/t3code` in the example with the lowercase owner and repository from its `origin`. Each entry is the
literal, case-sensitive path of one folder or one file from the checkout root, with no trailing slash. A folder's
entry covers all it holds, unread; a file's entry covers that file only, never the same name deeper in the tree.
A link at a listed path keeps the checkout. The list requires a single matching GitHub origin URL, checked again after
the rename. Omit the setting for no additions. Older versions refuse the new key.

Git names an ignored folder as one entry, so the tool looks inside one that no rule covers: the checkout may go only
when every file in it is at or below a listed path. With `.data/browser-tests` listed, `.data/notes.txt` keeps the
checkout and is named in the log. Only listed paths count in there, not the names in `regenerable`. An ignored folder
that holds no file keeps nothing, in any repository. A link or a folder that cannot be read keeps the checkout.

Use `notRegenerableByRepository` for the opposite: names of the `regenerable` list that one repository does **not**
make again, such as hand-packed files in an ignored `dist`. There an entry with that name keeps the checkout at any
depth, also inside a folder that may go otherwise (`build/deep/out`, `node_modules/x/dist`), unless it holds no file or
`regenerableByRepository` lists that very path. Each name must be in `regenerable`, so a misspelled one is refused. The
repository is known by the end of its `origin` URL (`owner/repository`, on any host). While the setting is there, a
checkout of any repository with no origin URL, or more than one, stays.

The low-disk warning (`low-disk`) and what needs a person (`needs-a-person`) go to the log, and through the machine
file's [alert channel](../common/README.md#the-alert-channel) when there is one (with `--config`: that file's own
`alert` section).

Before each delete the log gets a line `goes with <checkout>: node_modules/ (812.4 MB), dist/ (3.1 KB), ...`: the ignored
entries that count as made again, as git names them, the 20 largest and a count of the rest. Names and sizes only.

## Install, and the events that run it

```sh
python3 fork-kit/checkout-cleanup/bin/checkout-cleanup-user-install [--config FILE]     # Linux, WSL, macOS
py -3 fork-kit\checkout-cleanup\bin\checkout-cleanup-user-install --config FILE         # Windows
```

As the user whose checkouts these are, never root. The new copy first reads the settings and T3's databases
(`checkout-cleanup check`: no scan of the checkouts) and nothing is installed when it cannot. A root that may not be
opened is only a warning here: the new copy keeps every checkout while it is shut. Then the installer
copies the tool to `~/.local/share/fork-kit/checkout-cleanup`; it starts no timer. The daily job an earlier install
started (a systemd user timer, a launchd agent, a scheduled task) is stopped and its files removed. It prints the
command the machine's event sources run, and the dry run that shows what a run would delete. Run it again to update
(the whole folder is switched at once), or list the kit in [fork-align's
`userKits`](../gardener/README.md#fork-align-every-repository-and-machine-on-the-latest-release) so it follows each
release; `--uninstall` removes the copy.

### Events from T3 Code

The server sends nothing by default. To enable it, set
[`checkoutCleanupCommand`](../../docs/fork/settings/server.checkoutCleanupCommand.md) in the T3 server's `settings.json`
(a server older than that setting reads the environment variable `T3_CHECKOUT_CLEANUP_COMMAND` instead). No restart is
needed. Use the absolute path to Python and the arguments from the installer's command. Leave out `event` and the
selectors. Adapt this example to the paths on the host.

```json
{
  "checkoutCleanupCommand": [
    "/usr/bin/python3",
    "-I",
    "-B",
    "/opt/checkout-cleanup/bin/checkout-cleanup",
    "--config",
    "/etc/fork-kit.json"
  ]
}
```

Include the host's T3 database in `t3Databases`. Try the installer's command by hand with
`--dry-run` to see its output before enabling it. Set it to `[]` to switch it off. T3 runs the program
without a shell from the server state directory. It appends `event` and repeats the following arguments as needed.

| What T3 observes                            | Arguments                                                |
| ------------------------------------------- | -------------------------------------------------------- |
| A thread settles, is archived or is deleted | `--thread=ID` and `--path=FOLDER` when it has a worktree |
| A delegated task ends                       | `--thread=CHILD_ID` on the child's host                  |
| A linked pull request merges or closes      | `--branch=HEAD_BRANCH` from the linked snapshot          |

T3 uses its existing thread and pull request updates. It collects events for one second and runs one command
at a time, with a five-minute limit. Events during a run share one bounded batch. T3 warns if it skips oversized
arguments and warns once per stretch of failed runs. The kit still decides what can go.

Pending events live in memory. A restart can lose a batch. After a restart, a skipped event or a failed command,
the next event naming the same checkout checks it again. Run `checkout-cleanup run` by hand to catch all missed
events, including pull requests T3 never saw. Any later run also recovers interrupted deletes as described below.

**A pc-agents machine** masks the agent's user manager: turn on `checkoutCleanup` in the kit's machine file instead,
and an event starts its service ([pc-agents: Checkout cleanup](../pc-agents/README.md#checkout-cleanup-opt-in)).

**A Windows PC with WSL** is several machines: install it in each distro for that distro's folders, and on Windows for
the folders on its drives. A root on a Windows drive is refused inside WSL, because git and T3 there see neither the
Windows worktrees nor the Windows threads. Space freed inside a distro returns to Windows only when its disk file is
sparse or compacted.

## What happens when ...

- **it runs again:** what went is gone; the rest is judged anew from what is there now. A second run at the same time
  waits for the first, so no event is dropped.
- **it stops half-way:** a delete first writes a journal (`stateDir/deleting/`), renames the checkout to
  `.checkout-cleanup-deleting-<name>` beside it, looks once more (git, reflogs, files, T3's threads read again,
  processes and borrowers), logs which ignored paths go, then marks the journal and removes the folder.
  Both before and after the move, the search for embedded repositories and disks covers the whole
  checkout, including build output beyond the borrower search depth.
  Any event can resume the delete within the original root and current depth and name limits. Recovery
  checks the remaining checkout under today's rules, including its history, files and worktree registration.
  If only the registration remains, Git must still show that its `HEAD` is pushed and that no dropped
  work depends on its reflog. Each history check uses a fixed set of shared branch and tag tips.
  Cleanup compares those tips again before removing the worktree and its registration.
  Recovery checks dependencies at both names. A checkout using the renamed folder
  prevents even a move back, including a registered worktree outside the roots. Once removal may have begun,
  any remainder that fails these checks stays with its journal for inspection (exit 1). A clone
  whose removal stopped inside `.git` often ends like this. It does not hold back the other checkouts.
- **a program opens a file in it during a run:** processes are listed anew right before the rename and right after it, so
  the folder stays or is put back. One that opens a file after that second look keeps an open file without a name.
- **a journal is from an older version:** an intact, unchecked move is put back for fresh judgment. A checked
  move may already be partly deleted. It and its journal stay in place for inspection, with exit 1.
- **a `git fetch` or `git status` runs in a worktree during a run:** the worktree is put back, exit code unchanged, and the
  next run judges it again. This holds until the journal is marked. After that, what is left stays with its journal for
  inspection (exit 1).
- **a thread takes a checkout during a run:** the look after the rename reads T3 again and puts the folder back.
- **another job removes a checkout during a run:** logged as `gone during the scan`, exit code unchanged. Only when the
  folder it was listed in is still there; a missing parent folder or an unmounted disk stays a failure.
- **a root is missing or empty:** the other roots run. If a missing root appears during a run, deletion
  waits for the next run to check it for borrowers. A root that disappears, changes directory identity
  or resolves to a different target also stops deletion. While a root may not be opened, every checkout stays, exit 1;
  `check` names that root and exits 2; the installer names it and goes on.
- **a checkout or a root is a btrfs subvolume** (a folder kept out of snapshots that way): it is renamed and
  deleted like a plain folder; the kernel lets its owner delete an emptied subvolume. A subvolume or mount further
  inside a checkout keeps it.
- **the settings are older or newer than the tool:** settings without `match` work as before. A tool older than `match`
  refuses settings that have it (unknown key, exit 2, nothing deleted): install the new tool before adding it.
- **a worktree is broken** (its repository is gone, or it was copied or moved by hand): named and kept, always. Like a
  clone whose lender is gone, it does not hold back the other checkouts.
- **a worktree has no reflog, or no `logs` folder at all:** kept for that reason, exit code unchanged.
- **T3's database is missing, unreadable or of an unknown layout:** every checkout stays, exit 1.
- **a remote gives no answer** (offline, no login, repository gone): its checkouts stay, exit 1.

Exit 0: done. A checkout kept on purpose is no error: the log names it and the reason. 1: something could not be read
(the log names the path and the cause), failed, is half deleted, or two runs in a row kept most checkouts because
something changed during the check. 2: refused, nothing deleted.

## Limits

- A dropped commit's message, and the order in which it put its lines, count for nothing when its lines live on.
- A commit no reflog names (`git reflog expire`, a deleted branch of a clone that `HEAD` was never on) is not seen.
- A clone is asked by its path for its stash, tags and branches. Another repository in that place during just that step,
  there and back, is not noticed. On Windows no such swap was tried, so it is not proven that one during any other step is
  seen.
- Files a container has open are seen only under the same path, and only when the container's processes can be read.
- T3's own snapshots of a thread's files (`refs/t3/`) go with a clone; its thread is over by then.
- Unregistered borrowers outside the roots or below the configured depth are not seen. The tool rechecks
  the directories, Git pointers and alternates it read, including missing files. Git writers do not take the
  cleanup lock. A Git path written in a container or another system counts as missing when it does not exist here.
  A write after the last check of a file, root or ref can still race a rename or removal.
- Agents that work in a folder T3 was not told about count as "no thread known": such a checkout goes only when GitHub
  says its pull request ended, and a process working in it keeps it.
- `githubCommand` is given the time a git command has (180 s) to answer.

## Tests

```sh
python3 -I -B fork-kit/checkout-cleanup/tests/cleanup.test.py
python3 -I -B fork-kit/checkout-cleanup/tests/install.test.py
```
