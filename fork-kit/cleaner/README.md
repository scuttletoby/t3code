# cleaner: free disk space by rules, and never delete what could be needed

`fork-cleaner` removes what a host no longer needs: finished git worktrees, unused anonymous Docker volumes, old
temp folders, and the scratch folders of agent sessions that are over (after it has copied out the small reports
in them worth keeping). Which folders, which repositories and how many days come from the machine file. What must never go
is in the code and cannot be switched off.

It lives in `fork-kit` because it runs on a machine (not in CI and not inside T3), reads its facts from the
machine file like every kit, and ships with the kits in `ci-release`. `fork-ci` holds only what CI itself runs.

The core, its rules (six that delete, `compress-cold`, `dedupe` and `pack-backups` that delete no content), an [installer](#install) and one [daily timer](#the-daily-timer). While the tools it is
to replace still delete on a host, the timer runs in compare mode: it plans, reports and compares what it would
delete with what they would, and deletes nothing.

| Part         | File                                    | What it does                                                                          |
| ------------ | --------------------------------------- | ------------------------------------------------------------------------------------- |
| config       | `lib/cleaner/config.py`                 | reads the `cleaner` section of the machine file                                       |
| facts        | `lib/cleaner/facts.py`                  | reads the process list, systemd units, git, GitHub and Docker                         |
| guard        | `lib/cleaner/guard.py`                  | the hard refusals: asked about every path, twice                                      |
| rules        | `lib/cleaner/rules.py`                  | `worktrees`, `clones`, `work-folders`, `docker`, `tmp`, `agent-scratch`: what and why |
| idle         | `lib/cleaner/idle.py`                   | `idle`: entries of named folders that nothing changed in                              |
| compress     | `lib/cleaner/compress.py`               | `compress-cold`: cold files replaced by a checked zstd copy                           |
| dedupe       | `lib/cleaner/dedupe.py`                 | `dedupe`: the same bytes in two files become one hard link                            |
| pack         | `lib/cleaner/pack.py`                   | `pack-backups`: old backup folders packed, read back, then removed                    |
| checkpoints  | `lib/cleaner/checkpoints.py`            | `checkpoints`: prune old T3 checkpoint refs while keeping live ones                   |
| `plan`,`run` | `lib/cleaner/engine.py`                 | the two commands, the lock and the log                                                |
| `report`     | `lib/cleaner/report.py`                 | one line: GB per class, and what runs freed                                           |
| `compare`    | `lib/cleaner/compare.py`                | its plan next to the dry runs of the tools it replaces                                |
| `daily`      | `lib/cleaner/daily.py`                  | what the timer runs: compare mode or run mode                                         |
| installer    | `sbin/fork-cleaner-install`, `systemd/` | the version folder, the links, the timer                                              |

## Commands

```
fork-cleaner plan    # prints what a run would delete and what it keeps; changes nothing
fork-cleaner list-work /absolute/root --keep 'archive-*'  # read-only TSV, one direct folder per row
fork-cleaner run     # deletes it; one log line per delete
fork-cleaner report  # one line for the daily report: GB per class, and what runs freed; deletes nothing
fork-cleaner report --out FILE   # the same, appended to FILE before the mark moves
fork-cleaner report --no-mark    # the same, and the mark stays: the next report counts these deletes again
fork-cleaner compare # its plan next to the old tools' dry runs; deletes nothing
fork-cleaner daily   # what the timer runs (cleaner.daily.mode)
```

`list-work` works without adding the root to the machine file. Repeat `--keep` for direct names or shell
patterns. The TSV gives allocated bytes (hard links counted once per folder), newest file change in UTC
(the later of content and inode time, blank for no files), GitHub project when known, type, file count,
common extensions and top names, class and reason. Backslashes, tabs and line breaks are escaped.
A link is counted without following it. An unreadable row stays, its measurements can be partial and the
command exits 1. Treat the list as private because it contains local names.

By default only an empty folder or a verified clean clone unchanged for seven days can be `may go`. Folder changes also
restart that wait. Linked worktrees stay with the worktree rule. Unexplained files are `unclear` and stay.
Listing never writes a log or enables deletion.

`plan` prints each checkout's result as it goes. It writes no file, takes no lock and makes no log. `run` takes
a lock (one run at a time), plans, then checks each item **again** just before its delete. It rereads the files,
git refs, `git ls-remote`, the process list (with command lines and file locks), the mount list, the systemd
unit files, the pull request lists and Docker's list.

Worktrees share one list of local commits and tags for the run. This avoids looking up missing pull request
heads in a partial clone. A local tip newer than the list (other work committed meanwhile) is looked up by itself,
without a fetch. If the list or that look-up fails, or the tip is not there, the checkout stays. The next run builds a
fresh list.

**When GitHub is asked.** The pull request lists of a repository are read once for the plan, and again before
every worktree or clone delete of that repository (never for a temp entry or a volume). Each read is two `gh pr
list` calls (`--state closed`, which lists the merged ones and the ones closed without a merge, and `--state open`,
each `--limit 1000`); gh fetches 100 rows per GraphQL page, so one read costs ceil(closed/100) + ceil(open/100)
GraphQL requests, at least 2 and at most 20. A run that deletes N worktrees
and clones of one repository makes N + 1 reads. With [`mergedBranches`](#merged-branches) on, each clone's branches
take one read for the plan and one before each branch delete. Each item's last check also runs `git ls-remote`
against GitHub. For a clone, each tip left over after checking live refs costs one GitHub commit API request.
The cleaner checks the full SHA and excludes that commit and its ancestors before looking for another tip.
In a temp or scratch folder, a checkout with credential-looking files also needs a live API answer for HEAD.
No answer carries over to the last check or the next run.

**How a delete is done.** A temp entry or a clone is removed through open folder descriptors, one name at a
time, never through a link: the entry must still be the folder (same device and inode) the last check judged,
and every file and folder removed under it must be one the last check walked. A link or another folder swapped
in after the last check is refused with `FAILED ... is not what the last check saw ... nothing removed` (exit
1); something moved into it since stops the delete there (`not there at the last check`, half deleted).
For full clones, approved work folders and agent sessions, the cleaner also checks each entry's inode change
time against the start of the final scan (`changed after the last check`, half deleted). Removing one hard link
changes that time on the remaining names. The cleaner accepts that change only when the link count fell as
expected and the modification time stayed the same. These checks and removal are separate operations.
Concurrent edits to the remaining links can go undetected. Avoid edits and new borrowers during cleanup.
Git removes linked worktrees with `git worktree remove` and leaves their common object store in place.
In every rule's delete (temp, clones, agent-scratch, idle, the folder pack-backups removes),
a folder of this user's that its owner may not read, enter or write (`dr-x------`, as a test or a module cache
leaves, or `dr--------`) gets u+rwx, through a descriptor of the folder just checked and never through a name, so
the names in it can be removed; without it the delete stopped half-way. A folder it cannot even open (`d---------`,
`d-wx------`) gets u+rwx through an O_PATH descriptor of that folder (via /proc/self/fd) when it is still the one
checked. Such a folder at the plan is refused up front (`could not read`: the check cannot see inside it), so nothing
in it is touched. A folder of another owner is never changed. When a delete stops
half-way, the folders it already touched keep the new mode.

It refuses to run as root (exit 2): `~` would then be root's home, and the must-keep paths would miss the
user's own agent folders.

Each line names the path, the rule and the reason:

```
kept /srv/example/worktrees/fix-login (worktrees: open PR: #12)
would delete /srv/example/worktrees/fix-typo (1.2 GB, worktrees: #9 merged 3 days ago, nothing in it that is only here)
  worktrees: would delete 1 worktree (1.2 GB)
  worktrees: kept 1 (800.0 MB): open PR
total: would delete 1 (1.2 GB), kept 1
```

Exit code 0: done. 1: something could not be read or a delete failed (it was kept). 2: wrong command, or no
usable machine file (nothing was done). 3 (`compare` and `daily` only): every step worked, and the compare found
paths only fork-cleaner would delete (see [The daily timer](#the-daily-timer)). There is no `--force` and no
option that names another config file.

The log (`logFile`, private to the user) gets a `deleting X` line before each delete and a `deleted X` (or
`FAILED X`) line after it, a line per delete refused at the last check, and the total of each run. It keeps its
newest `logLines` lines. If the log cannot be opened nothing is deleted; if a line cannot be written the run
stops before the next delete (exit 1). `logFile` must be new, empty or a log the cleaner wrote (a regular file
of the user's own whose first line starts with a UTC time); anything else, a symbolic link included, is never
opened for writing: `plan` and `run` both exit 2 and name it, and nothing (not even the lock) is made next to
it. Its folder is judged as its links resolve. Neither it, nor the lock and journal beside it, may lie in a
must-keep path, and it may not lie in a folder a rule deletes from.

### Half-deleted entries

Before each delete the run also writes the entry to the journal `<logFile>.deleting`, and takes it out again
when the delete ends. A delete that failed part-way, or a run that was killed (power cut, OOM kill) during a
delete, leaves its line there. Every later `plan` and `run` then keeps that path and names it:

```
kept /srv/example/worktrees/old-clone (worktrees: half deleted: since 2026-01-02T03:04:05Z: an earlier run
stopped while deleting it, so it may be partly gone; nothing judges it again until you remove it by hand, move
it away, or (to have it judged again) delete its line from ~/.local/state/fork-cleaner/cleaner.log.deleting)
```

and exits 1, every day, until a person does one of those three things. When the path is gone (removed by hand
or moved away) the next run drops the line by itself. A delete refused before anything was removed leaves no
line: `git worktree remove` found a changed file, git could not say where the worktree's clone is, or the entry
was not what the last check saw. A `git worktree remove` that was killed or failed while deleting ("failed to
delete") does leave its line. The journal line is written (and synced) before the delete starts, and a journal
that cannot be written stops the run before that delete. A journal that cannot be read, or is not a regular
file, stops `run` before any delete; `plan` says so, lists every planned path as `kept ... could not read`
instead of `would delete`, and exits 1.

One exception: an [`agent-scratch`](#agent-scratch) session folder is judged again by the next run, as #466
asked. When every check still passes for what is left (the session is still gone, no lock, nothing in use, no
git work only there) and no file in it changed after the delete began (its journal time), the run finishes the
delete (`finishing the delete an earlier run began at ...`), keeping its journal line until it is done. Otherwise
it stays `half deleted`, with the reason in front: `kept <path> (agent-scratch: half deleted: since ...: session
alive: ...)`.

## The report

`fork-cleaner report` prints one line for the daily report of this host, for example:

```
disk on host-1: worktrees 12.3 GB (could not read 1 worktree: /home/u/work/x (config: exit 128)), all docker
volumes off, temp 0.4 GB (on another disk), agent tool homes 20.1 GB, T3 data could not read
(/home/u/.t3/userdata/x: Permission denied), build caches no rule yet, everything else 139.3 GB (with what could
not be read) (180.2 GB of 250.0 GB used); freed since the last report at 2026-01-02T03:04:05Z 2.1 GB (4 deletes,
1 of unknown size); 2 log lines not understood, skipped
```

(one line; wrapped here). It deletes nothing. The temp class sizes at most `tmp.maxEntries` of the entries the
`tmp` rule takes, so a temp folder of 100,000 test folders is not walked in full every day; past that it says
`temp at least 0.4 GB (2400 more entries not sized: tmp.maxEntries)`, and `everything else` holds the rest.

**Low disk (#982).** When the home folder's disk has less than `report.warnFreeGB` free (60 GB unless the machine
file says otherwise; free is what the user may still write), the line ends with a warning and the five largest
folders directly in the home folder, measured as the classes are (a folder it cannot read in full says `at least`):

```
...; LOW DISK: 41.3 GB free, under 60 GB: largest folders in /home/u: work 80.1 GB, .cache 12.3 GB, .claude 6.0 GB,
.local 2.2 GB, projects 1.0 GB
```

Only then is the home folder walked for it. The warning changes no exit code. The daily report of a host (the
project's own gardener, say) carries the line as it is.

- **The classes** are `CLASSES` in `config.py`, the one list, and each name says what it measures. A rule's class
  is what that rule looks at: `worktrees` (the worktrees and clones of the listed repositories), `temp` (the temp
  entries a pattern takes), `agent scratch` (every session folder of the agent-scratch root, idle or not; `off`
  while the rule is off) and `all docker volumes` (every volume, named ones too: Docker measures them all, and
  the rule takes only unused anonymous ones). A must-keep class is its group of must-keep paths, whole:
  `agent tool homes` (`AGENT_HOMES`: the agent tools' home folders, with transcripts, sessions, settings and
  caches) and `T3 data` (`T3_DATA`). `build caches` has no rule yet. Every rule of `rules.RULES` (the list `plan`
  runs) needs a class; a test fails until it has one. `everything else` is the used space of the home folder's
  disk that no class holds; a class on another disk says `(on another disk)` and is not taken off it.
- **Sizes** are blocks on disk. A link is never followed (it counts as itself), another filesystem or a mount
  point inside is not entered (a bind mount of a folder of the same disk too: the mount list
  `/proc/self/mountinfo` shows it), and each folder and each hard-linked file counts once in the whole report, in
  the first class that reaches it. Docker's volumes are root's, so their size is Docker's own (`docker system df
  -v`); with the `docker` rule off, Docker is not asked (`all docker volumes off`).
- **Could not read:** a class that cannot be read in full (a folder without permission, Docker that gives no
  full answer) says `could not read` and why; the other classes still print, and the command exits 1. A
  worktree that cannot be read (its main repository is gone, say) is named, and the others still count:
  `worktrees 12.3 GB (could not read 1 worktree: <path> (<why>))`, exit 1. A path the sizer cannot walk for a
  path-length or link-depth error (`ENAMETOOLONG`, `ELOOP`, `ENOTDIR`, `EOVERFLOW`) is counted as
  `(could not read N paths: ...)` on its class and carried in `everything else (with what could not be read)`
  without making the report exit 1. A mount list it cannot read is said
  at the end of the line (a bind mount may then be counted twice), exit 1.
- **Freed** adds up the `deleted` lines of the log after the last line the previous report counted. That line is
  kept in the mark `<logFile>.reported`. No log: `freed 0.0 GB`. No mark yet, or a mark it cannot use (it says so
  and exits 1): the whole log counts. When the log was trimmed past that line, every line left is newer and
  counts, but the deletes trimmed away with it were never counted, so the figure says `at least ... GB; log
  trimmed since the last report`. A line it does not understand (an older or newer version's, or a delete without
  a size and rule it knows) is skipped and counted. A line still being written (no line end yet) waits for the
  next report. A log that is not the cleaner's: `freed could not read`, exit 1, and the mark stays.
- **One at a time:** a report holds a lock (`<logFile>.reported.lock`) while it reads the log and moves the mark.
  A second report meanwhile prints `another report is running`, exits 1 and leaves the mark, so no delete is
  counted twice. The mark and its lock are the only files the report writes, and only when the log's folder is
  there.
- **The mark moves only once the line is kept.** With `--out FILE` (an absolute path) the line is appended to
  FILE and synced to disk first; FILE must be a regular file or new (a link, folder or pipe is refused). Only
  then does the mark move (a new FILE's folder is synced too, so its name survives a power cut). When the line
  cannot be written, it is still printed, the mark stays, the command
  says so and exits 1, and the next report counts those deletes again. Without `--out` the mark moves once the
  line is printed. `--no-mark` never moves it (a caller that delivers the line its own way moves it by running
  `report` again with `--out`). The daily timer uses `--out` with `report.log` in its folder. Delivery is at least
  once: a report killed after the line is written and before the mark moves writes those deletes again in the
  next line, so a sum over FILE can count them twice (the mark itself never does).

## What it never deletes

These hold for every rule. A rule can only pick candidates; the guard decides, and no config key takes a line
off this list.

- **Must-keep paths:** the agent tools' homes whole (`~/.claude*` and `~/.codex*`: transcripts, sessions,
  archived sessions, thread databases, logs, settings and logins), the T3 data folders with their databases and
  logs (`~/.t3*/userdata`, and `~/.t3*/dev` of a development build), where other agent tools keep sessions,
  history and logins (`~/.gemini`, `~/.qwen`, `~/.cursor`, `~/.config/Cursor`, `~/.aider*`, `~/.continue`,
  `~/.copilot`, `~/.config/github-copilot`, `~/.codeium`, `~/.kiro`, `~/.amazon-q` and its config and share
  folders, and the config, share (and state) folders of opencode, crush, goose and amp), anything inside one,
  and any folder that holds one. `mustKeep` in the machine file
  adds paths; nothing removes one. A path is compared both as written and as its symbolic links resolve, so a
  must-keep path written through a link still keeps the folder the link leads to.
- **Must-keep names:** a file or folder called `repair-backups` or with `log-archive` in its name, wherever it is,
  and anything that holds one.
- **Anything in use:** a process has its working folder, its root, its program, an open file (also one deleted
  since), a mapped file or a listening socket in it, or names it on its command line, also inside a shell text
  such as `sh -c 'cd "/tmp/my dir" && ./run'` (the path, quoted or with `\ ` before spaces, followed by its end
  or `/`); a systemd unit file names it; a process holds a file lock on it or on something in it; or it is itself
  a lock file (`*.lock`, `lock`, `*.lck`).
- **A `KEEP` file** anywhere in a folder keeps the whole folder. Its first line is the reason shown, with where
  the file is when it is not at the top.
- **Git work that exists only there** (for a temp folder that is or holds a git folder): uncommitted or untracked
  changes, stash entries, worktrees hanging off it, any commit (on a branch, a tag or in a reflog) that no remote
  on another machine has right now, and any tag such a remote does not have under the same name and object
  (annotated and lightweight). The same holds for every submodule repository in the git folder
  (`.git/modules/...`), also one `git submodule deinit` emptied. "Has right now" is asked live with `git
  ls-remote`; the folder's own remote-tracking refs (`origin/x`) go stale and do not count. A remote counts only
  when every URL git really uses for it (after `url.<base>.insteadOf` and `pushInsteadOf`, every URL and every
  push URL) is on another machine: a folder, a `file://` URL, `localhost`, `127.*`, `::1` or this machine's own
  name is not. A remote that cannot be asked means `could not read`. Git never fetches while it is asked: in a
  partial clone a missing object is a missing object, not a download. A `.git` that is a
  symbolic link or anything but a folder or a `gitdir:` file is never passed over: the entry is kept as `could not
  read`. One `.git` is passed over, by the [`tmp`](#tmp) rule only: a `gitdir:` file whose git folder is
  provably gone (an orphaned worktree, see there) names no commit that could still be lost here; every other git
  folder in the entry is judged as above.
- **Unsafe paths:** a symbolic link (never followed, never removed), a root folder reached through a link,
  anything on another filesystem than its root folder or holding a mount point at any depth (bind mounts on the
  same filesystem too: the mount list `/proc/self/mountinfo` is read, and a list that cannot be read means
  `could not read`), anything that is or holds the source of a bind mount seen in any mount namespace whose
  `/proc/<pid>/mountinfo` the user can read (`in use`), anything owned by another user, a socket, pipe or device,
  and anything not directly in a configured root folder.
- **Credential-looking names:** `.env`, `*.pem`, `*.key`, `id_rsa*`, names with `token`, `secret`, `password` or
  `credential` and the like, in temp entries and agent scratch folders. The scan skips Git internals and the
  contents of `node_modules`, `__pycache__` and `.pytest_cache`. In a checkout inside a temp or scratch folder,
  each matching file must match the bytes in HEAD and GitHub must confirm that commit. A matching directory
  needs the same proof for its contents. Ignored, untracked or changed files there keep the folder.
- **No answer means keep.** If the process list, the mount list, a systemd unit, git, GitHub, Docker or the entry
  itself (a folder without read permission) cannot be read in full, what was asked about stays, the line says
  `could not read`, and the command ends with exit code 1. One case is no failure at first: a folder that stays only
  because a process hides what it works in (`hidden process`, see `agent-scratch`).

## The rules

### `worktrees`

For each repository listed in the machine file: the folders directly in `root` that are a git worktree or a full
clone **of that GitHub repository** (by the `origin` URL in the folder's own git config). Other folders in the same
`root` are not looked at. One goes only when all of this holds:

| Kept as                        | When                                                                                                                                                                   |
| ------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `locked`                       | `git worktree lock` was used on it                                                                                                                                     |
| `no branch`                    | HEAD is detached                                                                                                                                                       |
| `no commit`                    | its branch has no commit: deleted under the worktree, or never had one                                                                                                 |
| `open PR`                      | an open pull request has its branch                                                                                                                                    |
| `base branch`                  | it is GitHub's default branch (`git ls-remote --symref`), or a pull request merges into its branch                                                                     |
| `no commits of its own`        | its branch was only made, rebased or moved here, and its tip is in the base or no ended PR's head (fork-kit/common/branch_work.py)                                     |
| `reflog cannot tell`           | as above, but its reflog cannot tell: cut short by expiry, or a reset to `HEAD@{n}` or onto a name like the base (`feature/main`)                                      |
| `reflog cannot tell`           | as `no commits of its own`, but the reflog cannot tell: cut short by expiry, a reset to `HEAD@{n}`, or a reset onto a branch only named like the base (`feature/main`) |
| `no merged PR`                 | no merged pull request, and none closed without a merge, **from this repository** (not a fork) has its branch                                                          |
| `not in the default branch`    | `pushedToDefault` on, no pull request has its branch: GitHub's default branch does not hold HEAD, or is not here                                                       |
| `origin not this repository`   | `pushedToDefault`: an `origin` URL, as written or as git uses it (after `insteadOf`), is not this repository on `github.com`                                           |
| `commits not in the merged PR` | HEAD is not the head of a merged (or closed: `... closed PR`) pull request of that branch, nor inside one                                                              |
| `merged under 24 h ago`        | the pull request merged (or closed: `closed under 24 h ago`) less than `mergedHours` ago (24 or more)                                                                  |
| `branch not listed`            | `branches` is set and the branch matches none of its patterns                                                                                                          |
| `used under 24 h ago`          | in the last `usedHours` (24 or more): a file in it, its HEAD reflog, `HEAD`, `index`, `ORIG_HEAD`, `FETCH_HEAD` or `COMMIT_EDITMSG` changed                            |
| `uncommitted or untracked`     | `git status` shows anything                                                                                                                                            |
| `ignored files`                | a file git ignores is in it that is not build output (see `regenerable`)                                                                                               |
| `hidden from git status`       | a file is marked skip-worktree or assume-unchanged                                                                                                                     |
| `unfinished git operation`     | a merge, rebase, cherry-pick, revert or bisect is under way, or `index.lock`                                                                                           |
| `refs of its own`              | it has `refs/worktree/*`, `refs/bisect/*` or `refs/rewritten/*`                                                                                                        |
| `commits only in its reflog`   | worktree: a commit made with no branch checked out, that no branch ever held                                                                                           |
| `worktrees hang off it`        | clone: git still lists a worktree whose folder is there (anywhere), or locked                                                                                          |
| `stash entries`                | clone: `git stash list` is not empty                                                                                                                                   |
| `commits GitHub does not have` | clone: a branch, tag or reflog names a commit that neither live GitHub refs nor the commit API confirm                                                                 |
| `tags GitHub does not have`    | clone: a tag GitHub does not have with the same name and object                                                                                                        |
| `origin on this machine`       | clone, or `pushedToDefault`: a URL git really uses for `origin` (after `insteadOf`) is a folder or host here                                                           |
| `git: unpushed commits`, ...   | a submodule repository in its git folder (also after `git submodule deinit`) holds work that is only here                                                              |
| `another git folder inside`    | a nested clone or submodule                                                                                                                                            |
| `in use`, `KEEP file`, ...     | every refusal of the list above                                                                                                                                        |
| `could not read`               | git or GitHub gave no full answer; an unreadable merge time or folder; a moved worktree                                                                                |
| `orphaned worktree`            | its `.git` file names a git folder that is gone (main repository removed): kept, but no error (exit 0)                                                                 |
| `unknown parent`               | tmp: its git folder is not there but may be elsewhere (see [`tmp`](#tmp)): kept, but no error (exit 0)                                                                 |

`no commits of its own` says which case it is: the tip is in the base, it is no ended pull request's head, or
there is no base here to compare it with (neither `origin/<default>` nor `<default>`). "In the base" trusts this
folder's own `origin/<default>` and `<default>`: a branch made from another ref (`upstream/main`, a `FETCH_HEAD` of
GitHub's main) whose tip is a merged pull request's head counts as that pull request's work, even when GitHub's main
holds it. Nothing is lost: it still needs that pull request's branch name, a clean tree and every later check, and
the tip is on GitHub.

A pull request closed without a merge finishes its branch's worktree as a merged one does (#982): GitHub keeps
its head (`refs/pull/<n>/head`), and the branch stays in the clone, so the same checks show nothing is only there.
A full clone still goes only when GitHub has every commit in it. The pull request list shows when work ended.
After a branch is deleted or a pull request changes head, GitHub can still confirm the old commit by SHA.
The [merged branches](#merged-branches) step
takes merged pull requests only.

A repository whose work also lands on its default branch by a direct push, with no pull request, sets
`"pushedToDefault": true` (#855; a project with no pull requests at all never had a worktree cleaned before). Then a
branch no merged, closed or open pull request has is finished when GitHub's default branch holds its HEAD right now:
`git ls-remote` is asked, not the clone's `origin/main`, which may be stale, and a commit of it this folder does not
have keeps the worktree (`not in the default branch`, `git fetch` brings it). `ls-remote` asks the first URL git uses
for `origin`, after `insteadOf`, while the folder is matched to the repository by the last one as written, so the
answer counts only when every URL git uses for `origin` is on another machine (else `origin on this machine`) and
every one names this repository: as written, its GitHub URL; as used, a URL on GitHub's own host `github.com`
(https, ssh or `git@github.com:`) whose path is exactly its owner/name (else `origin not this repository`). A mirror
here or on another host, `gist.github.com`, a proxy path, a remote helper (`persistent-https://`) or a fork never
answers for GitHub. What `core.sshCommand`, `GIT_SSH` or an ssh `Host` alias does with a `github.com` URL is not
checked (the clone and branch checks do not either): the check stops at the URL git shows. There is no merge time
to wait for, so `used under 24 h ago` is the wait. Every other check above still holds, `no commits of its own` too,
when the branch's reflog shows it was only made; a tip that is the head of a pull request not named like the branch
does not count as work here (with no reflog, or an upstream of its own name, it cannot tell, and a worktree only
made goes as a used one does: nothing of its own is lost). Off (the default), such a branch is kept as `no merged PR`.

A worktree is removed with `git worktree remove`, never with `--force`: git itself refuses when a file changed
after the last check. The local branch and its reflog stay in the clone, so a commit that was amended or reset
away on the branch is still there afterwards. A full clone goes only in a later run than its worktrees, when the
same checks pass for the clone itself; its working files go first and `.git` last.

#### Merged branches

`git worktree remove` leaves the worktree's branch in its clone. With `"mergedBranches": true` on a repository
(it needs `branches`: only a branch a pattern names is ever looked at), the rule also deletes such a local branch of
a full clone directly in `root` (nor the branches of a clone that goes itself). A clone elsewhere is looked at only
when `clones` names it: the clone the worktrees in `root` were made from keeps their branches after they go, and
`"clones": ["~/projects/app"]` lets the rule delete those too. Such a clone itself is never a candidate; one that
is not a full clone of the repository (gone, a worktree, another origin) is kept as `not a clone` or `another
repository`, one that is or is reached through a link as `symbolic link`, and its branches are not looked at.
A branch some worktree has checked out (also one whose folder is gone), rebases or bisects is that worktree's: it
is not listed, and goes in a later run than its worktree. The others go only when all of this holds:

| Kept as                        | When                                                                                                                  |
| ------------------------------ | --------------------------------------------------------------------------------------------------------------------- |
| `open PR`                      | an open pull request has the branch                                                                                   |
| `base branch`                  | it is GitHub's default branch, or a pull request merges into it                                                       |
| `no merged PR`                 | no merged pull request **from this repository** has the branch                                                        |
| `commits not in the merged PR` | its tip is neither in a merged pull request's head (that this clone has) nor in GitHub's default branch right now     |
| `merged under 24 h ago`        | as for a worktree (`mergedHours`)                                                                                     |
| `commits GitHub does not have` | a commit its tip or its reflog names is on no branch or tag of GitHub (`git ls-remote`) and in no listed pull request |
| `used under 24 h ago`          | the newest time its reflog names, or its ref file, is within `usedHours`                                              |
| `KEEP file`, `must keep`       | the clone has a `KEEP` file at its top or is a must-keep path; or it is reached through a link (`symbolic link`)      |
| `origin on this machine`       | as for a clone                                                                                                        |
| `could not read`               | git or GitHub gave no full answer (named `branches in <clone>` when it is about the whole clone)                      |

A branch that a symbolic ref of the clone points at (`git symbolic-ref refs/heads/alias refs/heads/x`) is kept
as `symbolic ref names it`: deleting it would leave the alias dangling.

The plan names each one `branch <name> in <clone>` (size `0 B`). The delete is `git update-ref -d` with the commit
the last check judged: a branch that moved since is left as it is (`FAILED ...: nothing removed`). The log line
names that commit (`... (was <commit>)`), so one line undoes a delete: `git fetch origin <commit> && git branch
<name> <commit>` (the commit is on GitHub; a clone that still has it needs only the second step). Then its config
section (`branch.<name>.*`, its upstream) goes, as with `git branch -d`, but only while it is still the deleted
branch's: it is read before the delete, and left alone when the branch is there again after the delete (made anew
in between) or the section changed meanwhile. A section left behind this way stays for a later branch of that
name, as git itself would leave it. Deleting a branch deletes its reflog, so a
commit amended or reset away that only the reflog holds keeps the branch, until git's own reflog expiry drops it
(`gc.reflogExpireUnreachable`, 30 days by default). A branch delete is one git step on a ref while its clone stays,
so it gets no journal line: killed after git removed the branch and before its reflog or config section went, the
next run finds no branch there and judges nothing (the reflog left behind still counts for the clone, `git log
--reflog`). A worktree checked out on the branch between the last check and the delete finds it gone; every commit
of it is on GitHub, so nothing is lost. Branches of a clone that is `half deleted` are not judged.

Two limits. A clone whose refs are in the `reftable` format (`git init --ref-format=reftable`) has no ref or
reflog files, and the time of last use is read only from those: `used under 24 h ago` cannot protect its branches,
only `mergedHours` and the other checks do (the commits its reflogs name are still asked of git and checked). Two repositories of the machine file that share one `root` are each judged against their own GitHub
repository (a clone counts only for the repository its `origin` names); the `worktrees` rule's last check still
takes the first repository whose root holds the folder.

### Reviewed work folders

The optional `cleaner.workFolders` list defaults to empty. Give each work root its own rule. It cannot
overlap a clones, worktrees or other cleanup root. Start with no approvals, run `list-work` and review
the rows before adding individual folder names to `approved`. Then check `plan` before using `run`.

```jsonc
{
  // Inside cleaner
  "workFolders": [
    {
      "root": "~/work",
      "approved": [],
      "keep": ["archive-*"],
      "move": ["measurements"],
      "regenerable": ["build"],
    },
  ],
}
```

Only `keep` takes shell patterns. It wins over `move`, and both override approval. A `move` designation
is for a person to handle after verifying an off-site backup and a matching restore. The cleaner never
moves or removes these folders. Approvals persist by name, so retire them before reusing a name.
`regenerable` lists literal output directory names. In a plain folder every top-level entry must be such
a directory. In a clone they are the only exceptions for ignored or untracked files. Tracked edits,
unverified history, stashes, linked worktrees and links still prevent deletion.

The full run repeats the checks, including active processes, units and T3 workspaces, before deleting.
It logs the attempt and result. A change during inspection keeps the folder. A stopped deletion stays
in the cleaner journal for manual inspection. The next run leaves the remaining files alone.

### `clones`

Loose clones of **any** GitHub repository directly in each `clones.roots[].root` (for example `~/work`, where agents
clone the repository they work on). Without `roots` the rule looks at nothing. A clone goes only when nothing in it
is only on this machine and either its branch is finished or it has not been used for `usedHours` (24, at least 6).
Finished means a pull request of that repository (not a fork) from its branch, merged or closed, whose head holds
HEAD, or a remote branch its upstream names that is gone from GitHub; a finished clone still waits `finishedHours` (2, at least 1) after its last use. It is kept as:

| Kept as                         | When                                                                                                                                                                                                                          |
| ------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `not a clone`                   | a symbolic link, a worktree, a folder without a `.git` folder, a file                                                                                                                                                         |
| `used under N h ago`            | a git file (`HEAD`, `index`, `FETCH_HEAD`, `objects/`, ...) changed within `finishedHours`: a clone, fetch or commit may be running; or the clone was used within `usedHours` (`finishedHours` when finished)                 |
| `agent workspace`               | a live T3 thread or project names it, or a folder in it, as its workspace (read from T3's databases; both sides matched as stored and with links resolved)                                                                    |
| `objects borrowed`              | another configured checkout needs a path here to reach its Git directories or object stores                                                                                                                                   |
| `no remote`                     | no `origin`, or an origin that is no GitHub repository (the URL is not printed)                                                                                                                                               |
| `worktrees hang off it`         | git lists a worktree of it whose folder is there, or a locked one                                                                                                                                                             |
| `no commit`                     | HEAD has no commit                                                                                                                                                                                                            |
| `uncommitted or untracked`, ... | the checks of a full clone in [`worktrees`](#worktrees): ignored files that are no build output, stash entries, refs of its own, an unfinished git operation, commits or tags GitHub does not have, an origin on this machine |
| `in use`, `KEEP file`, ...      | every refusal of the list above; a process with its cwd or an open file inside is `in use`                                                                                                                                    |
| `could not read`                | git, GitHub or T3's database gave no full answer, or a path another checkout needs cannot be read (not there is no error)                                                                                                     |

Both cleanup tools recognize ignored files under `.vite-hooks/_` as generated hooks. The cleaner also recognizes
`node_modules`, `__pycache__`, `.pytest_cache` and any folders the root names in `regenerable`.
T3's databases (`~/.t3*/userdata/state*.sqlite`) are always read, read-only; `workspaces` adds more of them. A
thread's folder is `worktreePath` in `orchestration_v2_projection_threads.payload_json` (the current T3) or
`projection_threads.worktree_path` (an older one); a project's is `projection_projects.workspace_root`. Archived and
deleted rows do not count. A database that cannot be read, has a row whose JSON cannot be read, or has neither
thread table (an empty file, a layout this code does not know) keeps every clone (`could not read`). A clone two
roots would both see is refused when the machine file is read. A clone stays when GitHub cannot answer,
even after `usedHours`.

Before the `worktrees`, `clones` or work-folders rule removes a full clone, planning and the final scan check direct
entries of all configured worktree, clone and work-folder roots, including kept entries and bare repositories. The
`tmp` rule has no such check: a clone in the temp folder can go while another checkout borrows from it. Planning
and the final scan also check clones named separately in `worktrees.repos[].clones`. The cleaner keeps the private and common Git directories and
follows chains of `objects/info/alternates`. Paths needed along the way count too, including directories
before `..` and intermediate links to a checkout. Linked Git metadata and unreadable or ambiguous
dependencies keep the clone. The `worktrees` and `clones` rules skip a configured root that is not there. The
work-folders rule does not: it keeps every approved clone (`could not read`) and names that root, since a checkout in
it may borrow from the clone.
A needed path that is not there (an orphaned worktree, a lender that was removed) keeps only a clone that would
contain it, and the plan names both: `not there: <path>, which <checkout> needs`. Everything else that checkout needs
still counts. Only "does not exist" is treated this way: any other error keeps every clone (`could not read`). What a
missing path itself borrowed from (a store on a drive that is not mounted) cannot be seen.
Git's own worktree list is read NUL-delimited (`git worktree list --porcelain -z`, Git 2.36 or newer), so a line
break in a path cannot hide a worktree. An older Git gives no answer, which keeps every checkout and branch that
needs the list (`could not read`).
Borrowers outside this inventory can go unseen. Working files go first and `.git` last.

#### Kept on purpose

These checkouts stay although their work is finished:

- One with Git LFS files, or with another filter that changes bytes (such as git-crypt): `working bytes differ from
  git`. The cleaner compares a filtered file with the bytes git stores, so that an edit `git status` hides is not
  lost. Git stores a small pointer for an LFS file, so the two always differ, also when nobody edited the file
  ([#3496](https://github.com/scuttletoby/t3code/issues/3496)).
- One whose listed build output (`regenerable`) has a credential-looking name in it, or stands below a folder with
  one: `.venv` with pip's `cacert.pem`, a test certificate in `build/resources/test`, `dist/.env.example`,
  `dist/design-tokens.json`, `target/.../lib-secret_service`, `token-service/build`. Also one with a leftover socket
  in a listed folder.
- A clone another configured checkout needs, or that a link in a root leads to, and a clone that would contain a path
  an orphaned worktree still names: `objects borrowed`.
- Every clone, while one entry of a root has a linked or unreadable `.git`, a link loop, or a file where git keeps a
  folder, or while a configured root is a dangling link or cannot be listed: `could not read`.
- Every approved work folder that is a clone, while a configured root is not there: `could not read`.

### `docker`

Off unless the machine file says `"enabled": true`; while off, Docker is not even asked. It takes volumes that

- have an anonymous name (exactly 64 hex characters): a named volume is never touched and never listed;
- no container uses, running or stopped (Docker's own `dangling=true` list, read again before each delete);
- were made `days` or more ago (7 or more);
- have no process in their folder.

`docker volume rm` is used, never with `--force`. Docker does not tell the size of a volume, so sizes say
`size not known`.

### `tmp`

The entries directly in the temp folder (`root`, default `/tmp`) whose name matches a pattern of the machine
file, when nothing in them changed for that pattern's number of days. The first pattern that matches counts. The
default list is empty: with no pattern the rule does nothing. "Changed" is the newest content or inode time of the
entry and of everything in it, so a folder copied today with old dates is new.

An orphaned worktree (its `.git` file names a git folder that is gone, as when another tool removed its main
repository) is taken like a plain folder (#519): its commits, index and HEAD were in that git folder, so nothing in
it is a commit that could still be lost. That holds only when the git folder is really gone, not just out of
sight, so it counts as orphaned only when all of this is proven:

- the `gitdir:` line names an absolute path;
- the deepest part of that path that still exists is a real folder (no link on the way, no broken link), on the
  same filesystem as the worktree, and not a mount point;
- no drive could be missing there: the path is under no `/etc/fstab` mount point that is not mounted now (an
  `/etc/fstab` that cannot be read counts as one), and not in `/mnt`, `/media` or `/run/media` unless a mounted
  drive below them holds it;
- no repository still names this worktree: the worktree lists (`.git/worktrees/*/gitdir` and, for a bare
  repository, `worktrees/*/gitdir`) of that deepest folder, of every folder in it and of every folder in a
  configured repository root are read, and none names this folder. A repository that was moved or renamed next
  to its old place is found this way, and so its worktree's HEAD and commits.

Anything else keeps the entry as `unknown parent` (no error, exit 0): the plan says why, for example `.../.git
still names it: the repository was moved or renamed (git worktree repair there)`. After `git worktree repair` in
the moved repository the worktree is judged as any worktree, with its commits. A folder that cannot be searched
for those lists means `could not read`, except root's folder this user may not enter (no search permission, as
`/tmp/snap-private-tmp` or `/tmp/systemd-private-*` next to a repository that was in `/tmp`): no git this user
runs can reach a repository in it, this user cannot have moved one into it nor open it up again, so it is passed
over (#1724). Any other user's folder that is shut to this one still means `could not read`: a user who shares a
repository may have renamed it there and shut it, and a group joined in a newer login may let this user in. The
lists are read once a run and checked again before each answer; a folder whose inode, mtime or ctime changed is
listed again, and before each delete so is each folder in it whose inode, mtime or ctime changed, or those of its
`.git` (lstat, and the target of a link), so a `.git` folder moved into a folder that was already listed is seen
before the delete, for every worktree in the entry (#1736).
A repository moved anywhere else (another filesystem, a folder deeper down or far away) cannot be seen: its
worktree then counts as orphaned, and the files git never committed go like those of any folder the pattern
takes; its commits stay in the moved repository. Nor can a git folder that only another mount namespace sees (a
service with its own `/tmp`, a sandbox): only the in-use and age checks protect that worktree. Every other git
folder in the entry (a clone inside it, say) is judged as always, and every other refusal holds (`KEEP`,
credential names, in use). What git cannot tell any more is which of its files were never committed: like any
folder the pattern takes, it goes once nothing in it changed for the pattern's days. The plan says
so: `...; orphaned worktree: its git folder <path> is gone, so it holds no commit`.
The `worktrees` and `agent-scratch` rules still keep an orphaned worktree.

**Test folders (#1604).** `tmp.tests.prefixes` names the folders tests leave behind by how their names start
(`"prefixes": ["fork-ci-counts-", "example-test-"]`, never a wildcard). `fork-ci-counts-` is fork-ci's own folder
for one test file: a run as root keeps the default temp folder, so a runner killed half-way leaves it there; name it
on a host that runs fork-ci. They are taken after `patterns` (a pattern that matches first
counts) once nothing in them changed for `tmp.tests.days` (2 unless the machine file says more), and only
reported until `tmp.tests.enforce` is on: `plan` and `run` keep each one as `kept ... (tmp: report only: not
changed for 3 days (example-test-*: 2 days); it goes once tmp.tests.enforce is on)`. A prefix takes folders only:
a file whose name starts with one is kept as `not a folder`, at the plan and again just before the delete (a
pattern still takes files). Every refusal above holds for them as for any temp entry: in use, another owner, a
link, could not read. One that cannot be read in full (a test
that left a `chmod 000` folder) is kept as `could not read` and exits 1 even while only reported, so `daily` alerts
until a person looks, as for a pattern's entry.

**A temp folder of many thousands.** A plan or run judges at most `tmp.maxEntries` (1000 unless the machine file
says otherwise) of each of three kinds: entries it deletes, entries that could be deleted but do not go (kept: in
use, `KEEP`, a credential name, could not read, a link, another owner; or something inside changed under `days`
ago), and `report only` entries (whatever their read finds). Entries that can be deleted are judged first, then the
report-only ones; within each, this user's own first, the oldest first. An entry that does not go takes no delete
slot, and a report-only folder never takes a delete's place. A run that leaves entries that could be deleted for
later notes the last one it judged in `<logFile>.tmp-start`, and the next run goes on after it, then from the start
again, so entries kept on every run never stop the rule (`plan` reads that file and never writes it; a missing or
unreadable one means the start). An entry the journal names half deleted is not judged and takes no slot. Each
entry judged is read in full at most, and again before its delete; the rest wait for the next run, on one line:
`kept /tmp (tmp: left for a later run: 2400 more old entries than tmp.maxEntries (1000); 117000 more report-only
entries than tmp.maxEntries (1000); deletable entries first, this user's oldest first)`. The cost: one listing, one
`lstat` of each matched name, and a full read of at most three times `maxEntries` entries.

Never taken, whatever the patterns say: hidden entries, `claude-*`, `tmux-*`, `ssh-*`, `systemd-private-*`,
`snap-private-tmp`, `snap.*` and `lost+found`. Agent scratch folders have a rule of their own:
[`agent-scratch`](#agent-scratch).

### `idle`

The direct entries of named folders when nothing in them changed for some days: the test servers a project leaves
beside its code, a CI runner's diagnostic logs, an updater's backups. Off with no `idle.folders`. Each folder entry
of the machine file says:

- `root`: the folders (`*` and `?` within one path part; no `[`, `]` or `\`). Each match must be a folder, not
  the home folder or above it, not in or holding a must-keep path, not holding another rule's root, not in the
  agent-scratch root, and not in or above the root of another entry (two entries may name the same root);
- `names`: which entries it looks at (default all; a hidden entry never);
- `holds`: a file name the entry must be a folder holding, `depth` folders down at most (default 3; never through a
  link). `["server.properties"]` takes a test server and never the plugin's own source folder beside it;
- `days`: days nothing in the entry changed (7 or more): the newest content or inode time of the entry and of
  everything in it, as for `tmp`;
- `keepNewest`: how many of the entries it takes, the newest by when each was made, always stay (default 0). The
  ranking uses the birth time of the entry itself (statx `btime`, read with `stat -c %W`), not the times of its
  files or its folder or inode times: `cp -a`, `rsync -a` and `tar x` keep the source's file times, and copies of
  unchanged data have the same ones, but a copy is born when it is made; a rename, `chmod`, `chown`, a move out and
  back or a delete that stopped part-way never changes that time. Where the birth time of one of the entries
  cannot be read (a file system or kernel that keeps none: `stat` says 0), the rule cannot tell which are the
  newest and keeps every entry of that folder entry as `could not read`. An entry born at the same time as the last
  one that stays stays too. A folder with no file in it ranks below those with files. An entry that could not be
  read ranks last and is never taken, so it never pushes another out of the newest. An entry a delete started on
  and did not end (the journal of deletes in progress, written before each delete, so it holds across a crash and
  a restart) takes no place among the newest: the engine keeps it as half deleted, and one that holds such a path
  is kept as `half deleted` too.

**Built in (#2387).** After the machine file's entries, one entry every machine has: `~/.local/state/fork-precheck/runs`,
names `run-*`, 7 days. fork-precheck keeps a run folder there after a failure (the commands that rerun only what failed),
and nothing else would remove them. Every refusal holds for it as for the machine file's entries; one that clashes with
the machine file (in a must-keep path, another rule's folder or an entry's) is left out, never an error: it may only
keep more.

The first entry whose root and names take an entry is the one that counts. Every refusal of the guard holds for each
entry (`KEEP`, credential names such as `forwarding.secret`, in use by a process or a systemd unit). A `KEEP` file in the root
or in a folder above it keeps all of it, as for compress-cold.

A root may be inside a git work tree (a project's test servers sit in its clone): an entry there goes only when, for
that work tree and every other one above it, `git ls-files` names no file in it and `git status
--untracked-files=all` shows nothing in it: no file is tracked, changed or not ignored. Anything else keeps it as
`git folder`. An entry that is or holds a git clone, a worktree or a bare repository is never taken (`git folder`):
clones are the worktrees rule's, which asks git itself and keeps the ignored files a clone cannot make again (its
worlds, its local settings).

The plan says `would delete <path> (<size>, idle: not changed for N days (<root entry>: D days; its K newest
stay))`. Just before the delete that entry is read again, not the rest of its folder: its name, what it holds and
its times, the journal, the folders above, git and the guard, and the newest that stay at the plan must still be
there as they were (same inode, not half deleted); otherwise it waits for the next plan.

### `agent-scratch`

Off unless the machine file says `"enabled": true`. Agent sessions leave a scratch folder per session in the temp
folder (Claude Code: `/tmp/claude-<uid>/<project, as a name>/<session id>/` with `scratchpad/`, `tasks/` and
`images/`), and nothing removes them. The rule looks at the folders two levels below `root` (default
`/tmp/claude-{uid}`, `{uid}` being the user's id) whose name is a session id (a uuid); the project folders
themselves never go, and a project folder that is a link is kept and named. The root must be one user's own
folder: never a shared temp folder itself (`/tmp`, `/var/tmp`, `/dev/shm`, `/run/user`, the user's own runtime
folder `/run/user/<uid>` or `$XDG_RUNTIME_DIR`, `$TMPDIR`), never `/`, home or above it, never a folder that is,
holds or is inside a `transcripts` folder (by its path or its real path: agent logs are never deleted), and when
it is there, a real folder (not a link) of the cleaner's user; anything else stops the run as a machine file
error. A session folder goes only when all of this holds, the hard refusals of
[What it never deletes](#what-it-never-deletes) included:

| Kept as                               | When                                                                                                                                                                                     |
| ------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| (not listed)                          | anything in it changed less than `days` ago (3 or more): the newest content or inode time of all of it                                                                                   |
| `lock file`                           | a lock-named file is directly in it (`*.lock`, `lock`, `*.lck`); deeper, a clone's `yarn.lock` or `Cargo.lock` is ordinary content (a lock a process _holds_ anywhere in it is `in use`) |
| `transcript changed under 3 days ago` | the session's transcript (`<id>.jsonl` or its `<id>/` folder in a folder `transcripts` names) changed within `days`                                                                      |
| `session alive`, `in use`             | the session may still be alive: see [What counts as alive](#what-counts-as-alive)                                                                                                        |
| `could not read`                      | the process list, a transcript folder or a folder in it cannot be read in full, or a `transcripts` pattern matches no folder                                                             |
| `hidden process`                      | a process of the user hides what it works in and nothing above it can be asked (see below): left for a later run                                                                         |
| `git: unpushed commits`, ...          | a clone in it holds uncommitted, untracked, stashed or unpushed work: kept, and the clone is named                                                                                       |
| `report too large to keep first`      | a file a `keepFirst.patterns` pattern takes is over `maxFileBytes`: it stays until a person keeps it or it is gone (nothing is deleted before it is saved)                               |
| `too much to keep first`              | the files to keep first add up to more than `maxSessionBytes`                                                                                                                            |
| `credential name`, ...                | every refusal of the list above                                                                                                                                                          |

Transcripts are read by their times only, never their content, and are never changed (they are must-keep). Where
they are comes from the machine file (`transcripts`, default `~/.claude*/projects/*`: one folder per project);
each match is resolved to its real path, so a config folder that is a link (or `CLAUDE_CONFIG_DIR` named there)
works. A pattern that matches no folder at all is `could not read` for every session, never "no transcript": a
transcript folder that moved must not make every session look gone.

##### What counts as alive

Asked last in the plan, again by the last check before each delete, and once more after keep first, right before
the first unlink (the copy can take a while). A session folder is kept when any of these holds:

1. `in use` (the plan and the last check) or `session alive` (after keep first): a process of any user works in
   the folder or below it (its working folder or root), has a file or folder in it open (`/proc/<pid>/fd`, a
   deleted file included; a running session holds its `tasks/` folder open), maps a file in it, listens on a
   socket in it, holds a lock in it, or names its path on its command line.
2. `session alive`: a process names the id as a whole word, on its command line (`--session-id`, `--resume <id>`)
   or in its environment (`CLAUDE_CODE_SESSION_ID`, which every tool and MCP server of a session inherits). Of other
   users' processes only the command line is visible.
3. `could not read`: the process list cannot be read. `hidden process`: a process of the cleaner's own user hides its open files,
   working folder or environment (a process that is not dumpable, such as the Codex CLI) and has no readable
   ancestor to be judged by. A hidden process is judged by its nearest ancestor (`/proc/<pid>/stat` shows the
   parent even of a hidden process) that is the user's own and can be read in full: what that ancestor works in,
   holds open and names decides, under 1, 2 and 4 like any process (a Codex started by an agent's tool is that
   agent's session's; one started by the T3 server is no session's). Hidden ancestors are walked past; the walk
   stops, with no ancestor, at pid 1, the user's service manager (`systemd --user`), a process of another user or
   one that has ended. The login session's helpers that hide on purpose and hold no session (`systemd`,
   `(sd-pam)`, `gpg-agent`, `ssh-agent`, `scdaemon`, `keyboxd`, `gnome-keyring-d`, by `/proc/<pid>/comm`) need no
   ancestor. Their name excuses only what cannot be read: what can be read of such a process (its command line,
   such as a `--homedir` in a session; a socket in `/proc/net/unix`) still counts under 1 and 2.
   OpenSSH's session process (`sshd` or `sshd-session` from OpenSSH 9.8) and Tailscale SSH's
   shell launcher also need no readable ancestor when a root daemon hands them to the user.
   The cleaner checks the hidden process's short name against `ROOT_HELPERS` in `rules.py`. All four user ids
   and all four group ids (`Uid:` and `Gid:` in `/proc/<pid>/status`) must match the user's, and the process must
   hold no permitted capabilities (`CapPrm:` all zero). Its parent must run as root (all four user ids zero),
   have the same short name and have started no later than the helper (so the parent's pid was not reused).
   For `tailscaled`, the cleaner also requires a readable command line starting with `tailscaled be-child ssh`
   and no `-sftp` or `--sftp` flag, including forms with `=value`. It checks individual arguments, so text such
   as `--cmd=echo --sftp` is a shell command. The helper can serve SFTP itself after dropping privileges.
   Both that mode and `be-child sftp` keep every session (`hidden process`), as does a missing or empty command
   line on the hidden helper.
   Dropping privileges can leave the daemon's helper non-dumpable, hiding its open files and environment from
   the user it serves. What can be read of the helper still counts under 1 and 2. The cleaner judges each
   descendant separately, including the shell, commands it starts and any `internal-sftp` worker.
   A hidden `tailscaled` started by the user, another service's hidden worker (vsftpd, smbd), or a
   helper whose own or parent's `status` cannot be read still keeps every session (`hidden process`) when it
   has no readable ancestor.
   A hidden `ssh` that a system service runs as its tunnel is that service's, not an agent's. Only when all
   hold: its name is `ssh` (`SERVICE_TUNNELS`); its main cgroup (`/proc/<pid>/cgroup`, which every user may
   read) is a unit under `system.slice`; the unit file (or its template, `name@.service`) is installed in a
   system unit folder only root writes; the system manager (`systemctl show`, which every user may ask) names
   this process the unit's main process and the unit's `User=` is this user; no readable process of the user
   sits in that cgroup; and every readable process of the user has a known cgroup. Any other hidden process of
   the user in a system service is judged as before (with no readable ancestor: `hidden process`): cron, atd,
   an FTP or file server's session and an agent runner set up as a system service with `User=` all start what
   the user asks, an agent among it. So are a transient unit (`systemd-run`, no unit file), a cgroup below the
   service's own, the user's services, a process with no readable cgroup, and a unit the system manager cannot
   tell of. What can be read of it still counts under 1 and 2.
   **A second look.** Before a hidden process with nothing above to judge it by keeps a session, the
   process list is read once more after one short pause (half a second; one pause for the whole run's
   snapshot, not one per process). A hidden process is often one that is just starting (not yet running its
   program) or just ending. The second read reads every process again (and the lock and
   socket lists) and merges with the first: a hidden process that ended blocks nothing, one that can now be
   read is judged like any process, and one still hidden keeps the session as before. A readable process that
   went to work in a folder in the pause keeps it, a process that started in the pause is read too, and a pid
   now held by a new process is that new process (its start time differs), judged on its own. What the first
   read saw (working folders, open files, command lines, locks, sockets; a readable process that ended since)
   still counts: the second read only adds to what keeps a folder, except a hidden process that is gone. A
   second list that cannot be read, or does not show the cleaner itself, leaves the first answer
   (`hidden process`).
   **Left for a later run.** Some processes hide longer than that pause. The system's crash handler (`apport`) does
   so for about one second after any crash of the user's, whatever its size, and for longer while it writes a
   report. So `hidden process` always keeps the folder, whoever the process is, but is no failure: the run names
   the folder under `left for a later run` and ends 0. When the same folder has waited on three daily runs in a row,
   it is named under `exit 1`, so a process that stays hidden is still noticed. `outDir/hidden-process.json` holds
   the count, in days: a second run of the same day adds nothing, and a run that sees the folder without a hidden
   process starts it again. No file, a broken one or another version's counts as none. One that cannot be written
   is a failure. A folder whose delete was cut off waits in the same way. `plan` shows it and writes nothing.
4. `session alive`: after `/clear` (or a resume under a new id) the same process works on under another id. So a
   process of the user that works in or holds open another session folder of the _same project_ without naming
   that session's id, and that started before this session last changed (its folder or its transcript; a start
   time that cannot be read counts as before), keeps this session.
5. `transcript changed under ... ago`: as above.

Not covered: an interactive `claude` (no id on its command line) after `/clear`, when it holds nothing in the old
folder and its tools carry only the new id. (A T3-started session is covered: its process names its first id on
its command line for as long as it lives, so 2 keeps the old folder.) Also not covered: a hidden process whose
readable ancestor works elsewhere, but which itself works in a session folder (it cannot be seen). Its old folder goes once it and its transcript are `days` old; what is worth
keeping in it is kept first.

#### Keep first

Before a session folder is deleted, the files in it worth keeping for analysis are copied out (#466: "before raw
data is deleted, check whether anything in it is worth keeping; save that first; only then delete"). What is
worth keeping is set in the machine file (`keepFirst.patterns`, relative to the session folder; `*` within one
part). The default takes the small text reports an agent writes in its scratchpad, and not the clones,
downloads, media and build output deeper in it:

```
scratchpad/*.md  scratchpad/*.json  scratchpad/*.txt  scratchpad/*.tsv  scratchpad/*.csv  scratchpad/*/*.md
```

The list cannot be empty (keep first cannot be turned off; `[]` is a machine file error). A report over
`maxFileBytes` (256 KB) is not copied and keeps the whole session (`report too large to keep first`). Links are
never followed, and nothing inside a git folder or a clone is taken. Nothing else is read or analysed.

The full output of the session's background commands is kept too (`keepFirst.outputs`, default
`tasks/*.output`; a transcript holds only what the agent read of it), up to the same `maxFileBytes` each. An output
that is a link is followed only to a regular file inside the session folder; a link out (a sub-agent's output
links to its transcript, which stays anyway) is never followed and is listed in the manifest's `linksOut`. A
larger output is not copied and does not hold the session: the manifest's `notCopied` names its path, size and
sha256, so the record of what was there stays.

Every file is read by descriptor, one folder at a time from the session folder and never through a link, and only
when it is the file the last check walked; keep first refuses (and the folder stays) when what it finds is not what
the last check saw. The copy goes to `<archive>/<project>/<session id>/` (default archive
`~/.local/state/fork-cleaner/kept`), with a `manifest.json`: the source folder, the project, the session, the time,
and each file's path, size and sha256. New archive folders are made with mode 0700, each synced into its parent,
and every folder from the archive down must be a real folder of the cleaner's user (a link there fails keep
first). The copy is written as `.<session id>.partial`, every file and folder synced, read back and checked
against the sha256 of what was read from the session, renamed into place (the parent synced), and read back once
more. A `.<session id>.partial` already there is the cleaner's own half-written copy and is removed without
following a link: a link or a file at that name is unlinked as itself (what it leads to stays), and a folder is
removed by descriptors. Only then is the session folder deleted; a
copy that cannot be made or does not read back the same fails that delete (`FAILED ...: keep first: ...: nothing
deleted`, exit 1) and the folder stays whole. The run logs `kept first <path>: <n> files (<size>) in <copy>
(verified)` before its `deleting` line. The cleaner never deletes from the archive.

`plan` shows both: each session it would delete, the files it would keep first under it (`  would keep first
<path> (<size>)`), and a total (`agent-scratch: would keep first 2432 files (27.8 MB) in <archive>`).

## `compress-cold`: smaller, never gone

A fourth rule that deletes no content (#487, owner yes in #468). A file in a folder of `compressCold.folders` that
nobody has changed or read for that folder's `days` (its content, inode **and access** times) is replaced by a zstd
copy, `<name>.zst`, with the file's mode, times, group, ACL and `user.*` extended attributes. Without folders the rule does nothing. It may name folders inside
must-keep paths, such as old agent sessions or database copies: they stay whole, only smaller (`zstd -d` gives them
back).

```jsonc
// in the "cleaner" section
"compressCold": {
  "keepFreeGB": 5,
  "folders": [
    { "path": "~/.codex/sessions", "days": 30 },
    { "path": "~/.t3/repair-backups", "days": 14 }
  ]
}
```

| Key                              | Default  | Meaning                                                                                      |
| -------------------------------- | -------- | -------------------------------------------------------------------------------------------- |
| `compressCold.folders[].path`    | required | a folder; files at any depth in it are looked at                                             |
| `compressCold.folders[].days`    | required | days without a change or a read (7 or more)                                                  |
| `compressCold.folders[].layered` | false    | the folder may be on a filesystem that is not local (overlay, FUSE, a share; see below)      |
| `compressCold.keepFreeGB`        | 5        | GB the disk keeps free with a whole copy written (1 or more): a file that does not fit stays |

**The order, for each file.** The copy is written under a hidden part name in the same folder
(`.<name>.zst.<8 hex>.cleaner-part`), synced, tested with `zstd -t`, and decompressed again: the sha256 and length
of its content must equal those of what was read from the file. That checks every byte, so for a tar archive it
covers every file in it, not only their number. Only then does the copy get its name, by a hard link that never
replaces a file, and only then is the original removed, after one more look at the process list, the locks and the
file's own identity, size and times. Files are read with `O_NOATIME`, so a plan or a check never makes a cold file
look read. Before the read-back the copy's pages are dropped from the page cache (`posix_fadvise` DONTNEED), so
the check reads what is on the disk, not what was just written to memory. Each zstd step has a deadline of ten
minutes plus one second per MiB of the file; a step that runs out is stopped, its copy removed, and the original
stays. Just before the original is removed, both names are read once more: the original must still be the file
this run checked and `<name>.zst` the copy it linked (an editor's atomic save onto either name keeps both). A read
lease (`F_SETLEASE`) would close the last microseconds too, but only while the cleaner holds the file open, and an
open descriptor is exactly what the process-list check refuses, so the cleaner closes the file before that check
and takes no lease.

**Reads must be seen.** "Not read for N days" comes from the access time. On a filesystem mounted `noatime` reads
never change it, so every folder there is kept whole with `noatime` in the plan (mount it `relatime` to use the
rule). `relatime`, the Linux default, is fine: it updates the access time on the first read after a change and on
any read when the stored time is more than a day old. `days` is 7 or more, so a read within those days is always
seen.

**Never taken**, on top of what the config refuses: links (never followed, folders neither), folders with a `KEEP`
entry (a file, or a folder named `KEEP`) and git folders (`.git` of any kind, or a bare repository: `HEAD`, `objects`
and `refs`), in a cold folder or in a folder above it up to `/` and on its own filesystem (see below; read at the plan,
again before each file and once more after its copy is written, before the original goes; each name is looked up, so
on a folder that folds case `keep` counts too; a `~/.git` of dotfiles keeps every folder under the home; a name that
cannot be looked up keeps it too), other filesystems and mount points, a folder shown somewhere else by a bind mount, other owners'
files, credential and lock names, a database with a `-wal`, `-shm` or `-journal` beside it (and those files),
hard-linked files, files already compressed (`.zst`, `.gz`, `.xz`, `.zip`, ...), files under 16 KB, a file whose
`.zst` name is taken by something else, and a folder named like `*log-archive*` (#468 keeps log archives as they
are). Skipped with a line in the plan instead of failing every run: a file its owner may not read, an immutable or
append-only file or folder (`chattr`), a file whose group is not one of the user's (the copy could not keep it), and
a file with extended attributes other than `user.*` and the ACL (`security.*`, `trusted.*`: the copy would lose
them). On a machine with SELinux every file has `security.selinux`, so every file is skipped this way and the rule
frees nothing there; that is safe (nothing changes, the run exits 0). The copy gets nothing the original lacks: an
ACL it would get from its folder is removed. The config refuses a folder that is `/`, the home folder or above it, a
must-keep path itself or a folder above one (`~/.codex` holds logins: name `~/.codex/sessions`), anything in or
above `~/.claude*` or the folder a `~/.claude*` link leads to (Claude Code reads its transcripts as plain text), a
folder named like `*log-archive*` or inside one, the cleaner's own log or daily folder (and, while `agent-scratch`
is on, its keep-first archive), a folder another rule deletes from (the `agent-scratch` root among them while that
rule is on), or a folder in or above another of its folders.

**Above, on its own filesystem.** A cold or dedupe folder reached through a mount that shows only one folder of its
filesystem (a bind mount, a btrfs subvolume) has folders above it there that the path up to `/` does not pass: a
`.git` in one of them still makes it part of a work tree. Those folders are read where another mount of the same
filesystem shows them (`/proc/self/mountinfo`), and so on up to that filesystem's top. When no mount here shows
them, the folder is kept ("could not read"). One exception: a whole btrfs subvolume (its mount's root is its
`subvol=`) directly in the top folder (`/@`, `/@home`) can proceed if that folder is unmounted or denies
permission to look up its markers. A readable top folder is still checked for KEEP and git. A subvolume deeper
down (`/@/home`, or `/projects/repo/data` made inside a work tree) has ordinary folders above it: they are read
like any other, and when no mount shows them, it is kept. A place the mount list names must still be a folder (not
a link) when it is read; when it is gone or is something else (the list is older than an unmount), it is kept.
Which of several mounts on one point is on top comes from the mount ids in that list (the one no other mount on
that point sits on), not from the order of the lines, so a mount placed beneath another or moved onto a point is
read where it is; a mount that another mount higher up covers is not used.

**The mount list must still be true.** The list is read once, and a mount can be taken away or put on a folder
after that. So each folder the check passes, on the way up from the cold or dedupe folder, is opened and the
kernel says which mount it is on now (`mnt_id` in `/proc/self/fdinfo`): it must be the mount the list names for
it, and its device must be that mount's device (not compared on btrfs, bcachefs and overlay, whose folders have
other device numbers than the list names). Its markers are looked up in that open folder, and the mount is read
again by its path after them; a folder that is on another mount, or that changed while it was read, is kept, and
so is one whose mount cannot be read. Mount ids are given out again once freed, so a new mount on a point can
have the old one's id: after the walk the list is read once more, and each folder must still be held by the
same line (mount point, device, root, type, id and parent id), or it is kept.

**Only local filesystems pass.** The check above trusts a mount's root only on a local filesystem whose root says
all there is to see: `ext2`, `ext3`, `ext4`, `xfs`, `btrfs`, `bcachefs`, `f2fs`, `zfs`, `jfs`, `nilfs2`, `tmpfs`,
`devtmpfs` (`/dev`), `ramfs`, `vfat`, `msdos`, `exfat`, `ntfs`, `ntfs3`, `hfsplus` and `fuseblk` (`LOCAL` in `guard.py`). Every other
type lists `/` as its root or a root of another machine: an overlay (`overlay`, `aufs`, `fuse-overlayfs`, a
container's root), a FUSE mount that shows another folder (`bindfs`, `mergerfs`, `unionfs`, `portal`), an
encrypting one (`ecryptfs`, `gocryptfs`), a network or VM share (`nfs`, `cifs`, `smb3`, `9p`, `virtiofs`,
`sshfs`, `rclone`, `ceph`), an automount point that is not mounted (`autofs`) and any type not named here. The
folders behind it (an overlay's `upperdir` and `lowerdir`, a `bindfs` source, the folders above a share's export
on the far side) cannot be read here, so a `.git` or `KEEP` there would be missed. A cold or dedupe folder that is
on such a mount, or has a folder above it on one, is kept (`could not read`), unless its entry in the machine file
says `"layered": true`: say that only once you have checked that nothing behind the mount sits in a work tree.
Even then, a `.git` or `KEEP` that is seen on the way up still keeps it.

**The plan** says `would compress <file> (<size>, compress-cold: not changed or read for N days ...)` for each file,
and per folder group how much it would free: one zstd run over the start of every file (64 KB each, 16 MB in all)
gives the estimate. A run says `compressed <file> (<freed>, ...; now <file>.zst, <size>, read back and checked)`.
The report has a class `cold folders` (the configured folders, whole), and its freed figure counts compressed files
too.

**What happens when ...**

- **it runs again:** a `.zst` file is already compressed and is skipped; nothing new is done.
- **it stops half-way:** the original or a checked copy is there, never neither. Killed while writing: the part
  file stays beside the original; the next run removes it and compresses the file again. Killed after the link:
  both are there; the next run checks the copy against the original again and only then removes the original
  (a copy with other bytes keeps both, and the run fails until a person looks). A part file without its original
  beside it is left alone and named. A `<name>.zst` that is still the same file as its part file (killed between
  the link and the part's removal) is kept with `name taken: ... the copy of a run that stopped`; that run removes
  the part, and the next one checks the copy. A part file of another owner is never removed. No entry goes into the journal of half deletes: there is nothing half gone.
- **the file is in use:** it is kept and named (a process has it open or names it, it has a lock, a unit names it
  or a folder above it). A file opened or changed while it was compressed keeps its original; the new copy goes.
- **the disk is nearly full:** a file whose whole copy and `keepFreeGB` do not fit is kept, in the plan and again
  just before it is written. A disk that fills while zstd writes fails that file: its part file is removed and
  the original stays.
- **zstd is missing:** every folder is kept with "could not read" (exit 1); nothing is touched.
- **the machine file is older and has no `compressCold`:** the rule does nothing.
- **the cleaner is older than the machine file:** an older cleaner refuses the unknown `compressCold` key and every
  daily run exits 2. Install this cleaner on a machine first, then add the key.

## `dedupe`: one copy of the same bytes

Another rule that deletes no content (#486). Files in the folders of `dedupe.folders` that hold the same bytes,
with the same mode, owner, group, extended attributes and chattr flags, become hard links of one of them: every name
stays, each reads the same bytes as before, and the disk holds them once. Without folders the rule does nothing.

```jsonc
// in the "cleaner" section
"dedupe": {
  "folders": [
    { "path": "~/mirrors", "days": 30 },
    { "path": "/srv/build-output/releases", "days": 14 }
  ],
  "writtenInPlace": []
}
```

| Key                        | Default  | Meaning                                                                |
| -------------------------- | -------- | ---------------------------------------------------------------------- |
| `dedupe.folders[].path`    | required | a folder; files at any depth in it are looked at                       |
| `dedupe.folders[].days`    | required | days without a change (7 or more): newer files are not looked at       |
| `dedupe.folders[].layered` | false    | the folder may be on a filesystem that is not local (as compress-cold) |
| `dedupe.writtenInPlace`    | none     | more name patterns (no `/`) never linked: one program's own kinds      |

**The risk it takes: read this before you name a folder.** Names of one hard-linked file are one file, so any
write **into** one name changes every name, and the other names' old bytes are gone. Most ways of writing a file do
that: `cp` onto an existing file, shell `>` and `>>`, `curl -o`, `wget -O`, `unzip -o`, `rsync --inplace`, `dd`,
and most programs (`open(path, 'w')`, a Java `FileOutputStream`). Only a tool that writes a new file and renames it
over the name gives that name its own file again: `rsync` (by default), `git`, package managers, and editors that
save that way. The `days` rule does not help here: a file nobody touched for a month can get a `cp` the next day.
So name **only folders of copies written once and then only read** (mirrors, release outputs, downloaded archives),
never a folder where anything writes into files: no build caches, no game or server worlds, no virtual machine
images, no working copies. The rule refuses the kinds it knows are written in place (databases `*.db`, `*.db3`,
`*.sqlite*`, `*.mdb`, `*.ldb`, `*.ibd`, `*.wal`, and every file with a `-wal`, `-shm` or `-journal` beside it; logs
`*.log`, `*.log.*`, `*.jsonl`, `*.ndjson`, `*.journal`, `*.pid`; disk images `*.qcow2`, `*.img`, `*.raw`, `*.vmdk`,
`*.vdi`, `*.vhd`, `*.vhdx`; swap `*.swp`, `*.swap`; mail boxes `mbox`, `*.mbox`; partial downloads a client resumes
in place `*.part`, `*.crdownload`, `*.partial`, `*.!qb`), plus the name patterns in `dedupe.writtenInPlace` (one
program's own kinds, such as a game's save files; `[]` when the folders hold none: while `dedupe.folders` names a
folder and this key is missing, the rule links nothing and the run exits 1, see below), but such a list can never be
complete. Every plan and run that links says it again in one line (`dedupe: names of one file share every later
write ...`). On btrfs or XFS a tool that shares blocks with a reflink (`FIDEDUPERANGE`) is the
safer choice: later writes do not reach the other copies. This rule makes hard links because the hosts it was made
for are ext4, which has no reflinks.

**The kept file is judged by every one of its names.** The file kept is the one with the most names, then the
oldest, of those whose names are **all** in the folders and **all** taken by the rule. A file with one name outside
the folders, one name the rule refuses (a database, a log, a credential or lock name, a must-keep name) or one name
in use is never kept, and nothing is joined to it; its names stay as they are (`hard-linked`, with the reason).
**Files in two configured folders may be linked to each other** (on one filesystem): a copy in one folder can become
a name of a file in another, and each name is judged by the `days` of its own folder. So a write into a name in one
folder reaches the other folder too.

**The order, for each set of the same bytes.** The plan groups files by filesystem and size (only those are read),
then by sha256 and metadata. Before each link the run looks at the duplicate and at **every** name of the kept file
again from their configured folder down (the same checks as the plan), compares the two files **byte for byte**
(the sha256 only finds the candidates), and reads the stamps of both before and after the compare. Then the process
list and the locks are read again for the duplicate and every name of the kept file, and the cleaner takes a write
lease on both files (`fcntl F_SETLEASE`): the kernel grants one only while no other descriptor of the file is open,
and any later open breaks it. Both files are read once more after the leases and right before the link (size,
content time and inode time as compared: a write made before a lease was taken shows there, even one that set the
content time back). A new name of the kept file is made beside the duplicate (`.<name>.<8 hex>.cleaner-link`,
written into the cleaner's own list first), its identity is checked, and just before the rename, in this order: the
duplicate is read once more (same file, size and times, one name), both leases must still be whole (an open of
either file since stops it), **every** name of the kept file is read again (each still a name of it: one moved,
renamed or replaced stops it), and last the new name shows the kept file with its size and content time as
compared, the inode time this run's link gave it (any write, link, rename or removal of a name since changes it) and
as many names as known. Then the new name is renamed over the duplicate.

What is left, said plainly: a writer that opens the duplicate between the last look at the leases and the rename (a
few system calls: the names and the new name are read in between) waits for the lease, then writes into the old
duplicate, which no longer has a name, so that write is lost; a name of the kept file moved in the one system call
between the last look at the new name and the rename is not seen. Where the filesystem gives no leases, the run goes
on with the process list read just before, and an in-place write into the kept file that sets its content time back
during the link itself (between the look before the link and the look after it), or within the same tick of the
kernel's inode clock as the link (a few milliseconds), is not seen either. The duplicate's
name then shows the kept file's times; mode, owner, group, extended attributes and chattr flags were the same
already.

**The inode time.** Each link and rename changes the kept file's inode time (ctime), which the cleaner counts as a
change. So it writes the inode time its own last step gave each file into a list beside its log
(`<logFile>.dedupe-own`, at each step, and `<logFile>.dedupe` after the run); a file whose inode time is still that
one is judged by its content time. All copies of a set are linked in one run, and a copy that arrives later joins
them. Any other change of the inode time counts as usual.

**The cache.** `<logFile>.dedupe` also keeps the sha256 of each file read, with its identity, size and both times:
a file that has not changed since is not read again to find candidates (the link still compares byte for byte). A
plan writes nothing; a run writes it in one step (a new file renamed over the old one). Missing, unreadable, of
another version, a link or someone else's: an empty cache (files are read again, and files the cleaner linked look
as new as their inode time until their `days` pass).

**Never taken**, on top of what the config refuses: links (never followed, folders neither), folders with a `KEEP`
entry (a file, or a folder named `KEEP`) and git folders (`.git` of any kind, or a bare repository), in a configured
folder or in a folder above it up to `/` and on its own filesystem (as compress-cold; read at the plan, again before
each link and once more after the bytes are compared, for every name of both files; a `~/.git` of dotfiles keeps
every folder under the home; a name that cannot be looked up keeps it too), other filesystems
and mount points, a folder shown somewhere else by a bind mount, other owners' files, credential and lock names,
must-keep names, the in-place kinds above, files under 64 KB, files with more
than one name (unless all of them are in the folders and taken by the rule, as after an earlier run: then it is the
file kept), files in use (a process has it open or names it, it has a lock, a unit names it or a folder above it),
and a file whose metadata differs from the others' (kept with `other metadata`: a link would give it theirs). A
name like a part that the cleaner did not write down is a person's and stays (`not a part`). The config refuses a
folder that is `/`, the home folder or above it, in or above a must-keep path or in a must-keep name (also where a link to one
leads), the cleaner's own log or daily folder (and the keep-first archive while `agent-scratch` is on), a folder
another rule deletes from, a folder of `compressCold`, or a folder in or above another of its folders.

**The plan** says `would link <file> (<size>, dedupe: the same bytes as <kept file>, not changed for N days ...)`
and, for the rule, `dedupe: would link N files (<size>)`; the total line adds `would link N (<size>)`. A run says
`linked <file> (...; now a hard link of <kept file>, compared byte for byte, both unchanged at the last look before
the rename)`. The report has a class
`dedupe folders` (the configured folders, whole) and its freed figure counts linked files.

**What happens when ...**

- **it runs again:** the names are one file already; nothing new is done, and unchanged files are not read again.
- **it stops half-way:** the duplicate is either as it was or a name of the kept file, never gone. Killed before
  the new name: nothing changed. Killed between the new name and the rename: the duplicate is as it was and the
  part `.<name>.<8 hex>.cleaner-link` stays; the next run removes that part (only while it is one the cleaner wrote
  down and still a name of a file with other names) and links again. While `dedupe.writtenInPlace` is missing the
  rule reads no folder, so the part stays (one more name of the kept file) until the key is added. Killed right
  after a link or rename, before its inode time was written down: the kept file looks changed and waits its `days`,
  then the run goes on. Killed while the cache is written: the old cache stays, and the list of its own steps still
  holds what it did. A part that is the last name of its bytes is kept and named (`part without its file`). A
  failed rename removes the part and keeps the duplicate. No entry goes into the journal of half deletes: there is nothing half gone.
- **a file changes or is opened:** while the plan reads it: kept as `changed`. Between the plan and the run, or
  while it is compared or linked: refused or failed, both files stay as they are (the next run sees other bytes and
  joins nothing). A kept file replaced, or given, losing or moving a name, after the plan: refused.
- **the folder is missing or empty:** nothing to do.
- **the cache is missing, broken or cannot be written:** files are read again; a cache that cannot be written is
  named in one line and the run goes on.
- **the machine file is older and has no `dedupe`:** the rule does nothing.
- **the machine file is older and has no `dedupe.writtenInPlace`:** older cleaners refused some kinds themselves
  (game region files) that the built-in list no longer has, so with folders named and this key missing the rule
  links nothing. Each folder is kept with `could not read: dedupe.writtenInPlace is missing ...` and every run
  exits 1 until the key is there; the other rules run as usual. `[]` is the owner's word that no program writes
  its own kinds in place in these folders.
- **upgrading a machine:** install this cleaner first, then add `dedupe` or, to a `dedupe` section an older cleaner
  read, `writtenInPlace` (the kinds a program there writes in place, or `[]`). In between, the rule does nothing
  (no `dedupe`) or links nothing and exits 1 (no `writtenInPlace`, above); the other rules run. The other order
  stops more: a cleaner older than the machine file refuses the unknown key (`unknown key 'dedupe'` or
  `unknown key 'writtenInPlace'`), so every rule stops and every daily run exits 2, touching nothing, until this
  cleaner is in.

## `pack-backups`: old backups packed, never deleted

An update tool leaves a whole copy of what it replaced in `backups.folder` each time (`<prefix><stamp>`, the
prefixes `t3-copy-` and `t3-switch-` by default, `backups.prefixes`). For each prefix the newest `backups.keep`
(2, at least 1) folders stay as they are (only folders count: when the newest backups exist only as archives, the
newest folders still stay); each older folder is packed into `<name>.tar.zst` beside it (mode 0600: backups
hold secrets), the archive is read back whole and compared file by file with the folder, and only then is the folder
removed. An archive is never deleted, its own or one already there: what to do with old archives is the owner's
call. Names that are not `<prefix><stamp>`, files beside the folders and other tools' part files are never touched,
and nothing of a backup's contents is ever printed.

- A folder changed in the last hour, in use, with a `KEEP` file, a git folder, a mount or another owner's file stays.
- A disk without room for the archive plus `compressCold.keepFreeGB` is refused before anything is written; a disk
  that gets that full while packing stops it, and the part file goes.
- Killed while packing: the hidden part file (`.<name>.tar.zst.<hex>.cleaner-part`) stays; the next run removes it
  and packs again. Killed after the archive got its name, or while removing the folder: the next run reads the
  archive back against what is left and removes the rest only when every file left is in it with the same bytes.
- An archive already beside its folder (made by an earlier run or by hand) is trusted only once it has not changed
  for an hour (at the plan and again just before the read-back) and has been synced to the disk; it must not change
  while it is read back.
- An archive beside a folder that differs from it, lacks a file of it, lists a name twice (a restore brings back the
  last copy), holds a name not in normal form (`./`, `.`, `//` or `..` in it, or a trailing `/` on a file: GNU tar
  restores `top//x` over `top/x`) or a name below a link it holds (a restore writes through the link), holds a name
  outside the folder, or cannot be read as tar keeps both and is named in the plan (exit 1).
  An archive the run has just written must match the folder exactly; one already there may hold names the folder
  no longer has (an earlier run removed part of the folder).

## The machine file

The `cleaner` section of the machine file ([common](../common/README.md)). A whole file, with made-up values:

```json
{
  "version": 1,
  "cleaner": {
    "logFile": "~/.local/state/fork-cleaner/cleaner.log",
    "logLines": 5000,
    "mustKeep": ["/srv/example/ledger", "~/notes"],
    "worktrees": {
      "mergedHours": 24,
      "repos": [
        {
          "root": "~/worktrees",
          "github": "example-owner/example-repo",
          "regenerable": ["dist", "coverage"],
          "branches": ["work/*"],
          "mergedBranches": true
        }
      ]
    },
    "docker": { "enabled": true, "days": 7 },
    "tmp": {
      "root": "/tmp",
      "patterns": { "example-build-*": 7, "example-crash-*": 1 },
      "tests": { "prefixes": ["fork-ci-counts-", "example-test-"], "days": 2, "enforce": false }
    },
    "idle": {
      "folders": [
        {
          "root": "~/example-project/plugins/*/run",
          "holds": ["server.properties"],
          "depth": 5,
          "days": 14
        },
        { "root": "~/example-updater/backups", "names": ["copy-*"], "days": 7, "keepNewest": 2 }
      ]
    },
    "agentScratch": {
      "enabled": true,
      "days": 3,
      "keepFirst": { "maxSessionBytes": 8388608 }
    },
    "daily": {
      "mode": "compare",
      "oldTimers": ["example-retention.timer"],
      "compare": [
        {
          "name": "example-retention",
          "command": ["/usr/local/bin/example-retention", "--dry-run"],
          "pattern": "^would remove (/.+?) \\("
        }
      ]
    }
  }
}
```

| Key                                      | Default                                   | Meaning                                                                                                   |
| ---------------------------------------- | ----------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| `logFile`                                | `~/.local/state/fork-cleaner/cleaner.log` | the log; its locks, journal and report mark are beside it (new, or the cleaner's own)                     |
| `logLines`                               | 5000                                      | lines the log keeps (10 or more)                                                                          |
| `mustKeep`                               | none                                      | more paths that are never deleted (`*` within one part)                                                   |
| `worktrees.repos[].root`                 | required                                  | the folder the clones and worktrees are directly in                                                       |
| `worktrees.repos[].github`               | required                                  | `owner/name` on GitHub                                                                                    |
| `worktrees.repos[].regenerable`          | none                                      | plain names of ignored build folders, on top of `node_modules`, `__pycache__` and `.pytest_cache`         |
| `worktrees.repos[].branches`             | all                                       | branch patterns (shell style, case as written; `*` crosses `/`): only these branches are taken            |
| `worktrees.repos[].mergedBranches`       | false                                     | also deletes merged local branches the patterns name (see Merged branches); needs `branches`              |
| `worktrees.repos[].pushedToDefault`      | false                                     | a branch no pull request has goes once GitHub's default branch holds it (see above)                       |
| `worktrees.repos[].clones`               | none                                      | more full clones of the repository, outside `root`: only their merged branches go; needs `mergedBranches` |
| `worktrees.mergedHours`                  | 24                                        | hours after the merge or close (24 or more)                                                               |
| `worktrees.usedHours`                    | 24                                        | hours since the worktree or clone was last used (24 or more)                                              |
| `clones.roots[].root`                    | none                                      | a folder of loose clones (see `clones`)                                                                   |
| `clones.roots[].regenerable`             | none                                      | plain names of ignored build folders, on top of `node_modules`, `__pycache__` and `.pytest_cache`         |
| `clones.usedHours`                       | 24                                        | hours a clone must be unused (6 or more)                                                                  |
| `clones.finishedHours`                   | 2                                         | hours a finished clone must be unused (1 or more)                                                         |
| `clones.workspaces`                      | none                                      | more T3 databases (patterns) whose threads' workspaces are kept; T3's own are always read                 |
| `backups.folder`                         | none                                      | the update backups folder (see `pack-backups`); none: the rule is off                                     |
| `backups.keep`                           | 2                                         | newest backups per prefix kept as they are (1 or more)                                                    |
| `backups.prefixes`                       | `["t3-copy-", "t3-switch-"]`              | name prefixes of backup folders                                                                           |
| `checkpoints.repos`                      | none                                      | git repositories whose T3 checkpoint refs (`refs/t3/...`) are pruned; empty: the rule is off              |
| `checkpoints.days`                       | 7                                         | days a settled or archived thread's checkpoint ref must be old before pruning (1 or more)                 |
| `checkpoints.supersededDays`             | 7                                         | days a superseded provider-thread checkpoint of a live thread must be old before pruning (1 or more)      |
| `checkpoints.workspaces`                 | none                                      | more T3 databases (patterns) to consult; T3's own (`~/.t3*/userdata/state*.sqlite`) are always read       |
| `docker.enabled`                         | false                                     | turns the rule on                                                                                         |
| `docker.days`                            | 7                                         | age of an unused anonymous volume (7 or more)                                                             |
| `tmp.root`                               | `/tmp`                                    | the temp folder                                                                                           |
| `tmp.patterns`                           | none                                      | name pattern to days without a change (1 or more)                                                         |
| `tmp.tests.prefixes`                     | none                                      | name starts of the folders tests leave (plain, no wildcard), taken after `patterns`                       |
| `tmp.tests.days`                         | 2                                         | days without a change for those (1 or more)                                                               |
| `tmp.tests.enforce`                      | false                                     | off: those are only reported (`report only`); on: deleted like a pattern's                                |
| `tmp.maxEntries`                         | 1000                                      | temp deletes, kept and report-only entries, each, per plan or run; also the entries the report sizes (1+) |
| `idle.folders[].root`                    | required                                  | the folders whose direct entries it looks at (`*` and `?` within one part)                                |
| `idle.folders[].names`                   | all                                       | entry name patterns it looks at (a hidden entry never)                                                    |
| `idle.folders[].holds`                   | none                                      | plain file names: an entry is taken only when it is a folder holding one                                  |
| `idle.folders[].depth`                   | 3                                         | folders down `holds` looks (1: directly in the entry; 1 to 8)                                             |
| `idle.folders[].days`                    | required                                  | days nothing in the entry changed (7 or more)                                                             |
| `idle.folders[].keepNewest`              | 0                                         | the newest entries it takes that always stay, by when each was made (see above)                           |
| `agentScratch.enabled`                   | false                                     | turns the rule on                                                                                         |
| `agentScratch.root`                      | `/tmp/claude-{uid}`                       | the folder of the project folders; `{uid}` is the user's id; one user's own folder (see above)            |
| `agentScratch.transcripts`               | `["~/.claude*/projects/*"]`               | the folders of the sessions' transcripts (patterns; at least one; one matching nothing keeps all)         |
| `agentScratch.days`                      | 3                                         | days without a change, of the folder and of its transcript (3 or more)                                    |
| `agentScratch.keepFirst.archive`         | `~/.local/state/fork-cleaner/kept`        | where the files kept first go (never in a folder the cleaner deletes from)                                |
| `agentScratch.keepFirst.patterns`        | the list above                            | the reports kept first, relative to the session folder; at least one; a larger one keeps the session      |
| `agentScratch.keepFirst.outputs`         | `["tasks/*.output"]`                      | the command outputs kept first; at least one; a larger one is named in the manifest, not copied           |
| `agentScratch.keepFirst.maxFileBytes`    | 262144                                    | the largest file kept first (65536 or more)                                                               |
| `agentScratch.keepFirst.maxSessionBytes` | 8388608                                   | more than this to keep first: the session stays whole                                                     |
| `daily.mode`                             | `compare`                                 | what the timer does: `compare` (deletes nothing) or `run`                                                 |
| `daily.oldTimers`                        | none                                      | timers (user or system) of the tools this one replaces: `run` refuses while one is on or unknown          |
| `daily.outDir`                           | `~/.local/state/fork-cleaner/daily`       | where `daily` writes its files                                                                            |
| `daily.keepDays`                         | 30                                        | days `daily` keeps its dated files (1 or more)                                                            |
| `daily.compare[]`                        | none                                      | the old tools' dry runs: `name`, `command` (absolute program, no shell), `pattern` (one group)            |
| `daily.lowFreeGB`                        | 50                                        | run mode: threshold for whole runs (0 disables low-space starts)                                          |
| `daily.lowFreePath`                      | `~/`                                      | the folder whose disk `lowFreeGB` is about                                                                |
| `daily.wholeRunWindow`                   | `""` (off)                                | run mode: UTC `"HH:MM-HH:MM"` window (may cross midnight) for one whole run per UTC day on a healthy disk |
| `report.warnFreeGB`                      | 60                                        | the report warns below this many GB free on the home folder's disk (0: never); see The report             |

An empty section (`"cleaner": {}`) is valid and does nothing. An unknown key, a wrong type, a number below its
floor, a root folder that is `/`, the home folder or a folder above it: the command names the file and the key,
exits 2 and does nothing.

Every key can only pick what a rule looks at, raise a floor, or keep more (`KEY_KINDS` in `config.py`; a test
fails for a key that is not placed there). Three keys take a refusal away. `pushedToDefault` takes `no merged PR` away,
only for a branch whose HEAD GitHub's default branch holds right now; every other refusal still holds. `layered` (a cold or dedupe folder may be
on a filesystem that is not local: an overlay, FUSE or a share) is a yes or no, false by default. `regenerable` takes plain folder names
only: no `/` and no wildcard, so `["*"]` is refused and can never take the `ignored files` refusal away. A name
frees an ignored folder of that name and its contents, never a file of that name. The answer is the same whether
Git lists a directory or its contents. Unreadable entries keep the checkout. The listed folder itself and its parents
still get the full credential name check. The parents of a built-in cache do not: `packages/secret-provider/node_modules`
holds packages, whatever the folder above it is called. Inside the built-in caches (`node_modules`, `__pycache__`,
`.pytest_cache`), at any depth and also within a listed folder, names do not count: packages ship files such as
`cacert.pem`, and installers link packages such as `js-tokens`. Never keep a credential there. Inside a listed
folder the name of a symbolic link does not count either, since a link holds no data. There, package folders and
generated files such as reports and compiler output can have names containing `token`, `secret`, `credential`,
`password` or `passwd`. Those words still keep the checkout for extensionless files and common data files
(`.conf`, `.ini`, `.json`, `.properties`, `.toml`, `.txt`, `.yaml`, `.yml`), including generated ones. Specific
credential names such as `.env`, `.env.*`, `*.pem`, `id_rsa*` and `.netrc` keep it at any depth of a listed
folder, outside a built-in cache. Only list folders you can rebuild.

GitHub is read with the `gh` command of the user the cleaner runs as.

## The daily timer

`fork-cleaner daily --hourly` is what the kit's one timer (`fork-cleaner.timer`, every hour) runs: the **low-disk
safety net**, plus an optional once-a-day whole run on a healthy disk. A start runs whole in `run` mode when the disk
of `lowFreePath` has less than `lowFreeGB` free (50: twice `t3-capacity`'s disk floor), to go on after a run that
stopped early (below), or once per UTC day inside `cleaner.daily.wholeRunWindow` on a healthy disk.

**Daily whole run window (`wholeRunWindow`).** Off (`""`) by default: a config without it behaves as before. Set to a
UTC `"HH:MM-HH:MM"` window (half-open `[start, end)`, two different 24-hour times; it may cross midnight, such as
`"23:00-03:00"`, in which case both sides of midnight belong to the window's start UTC date and run once, not twice).
A bad value is refused both by `fork-cleaner` and at `fork-cleaner-install install`. The first hourly start inside
the window runs whole when `last.json` records no complete `run`-mode whole run for that window day (a missing,
empty or unreadable `last.json`, or one from a prior day or from `compare` mode, runs once; an older `last.json`
without `day`/`doneDay` is judged from `at`). It reuses the same whole-run path, lock, time budget, delete journal,
`last.json` status file and early-stop continuation (`stoppedEarly`, including across midnight for a crossing window).
Because the run's day is taken when it starts, the clock crossing midnight UTC during a run records it under its
start day. A failed scheduled whole run tries at most once more that day (`failedTries` in `last.json`, 2 tries
total), then stops repeating full reads for the rest of the window while keeping the existing alert. When
[heavy](../heavy/README.md) is installed and configured (`/usr/local/libexec/heavy/current/bin/heavy` and
`/etc/heavy/config.json`) and the command is not already in a `heavy` scope, a scheduled healthy-disk whole run runs
through `heavy --kind server.cleaner --mb 512 --wait 300`. This counts the declared 512 MB plus the server
kind's overhead. If `heavy` gives up waiting (exit 76), the start exits 0 without
alerting or spending a try so the next hourly tick tries again.

On other healthy-disk starts in `run` mode, the first successful pass each UTC day runs just the
`checkpoints` rule when `checkpoints.repos` is configured. This uses the same old-timer check, lock, log, database
recheck and atomic ref transaction as a full run. It leaves unfinished deletes from other rules
and the whole-run status alone. A complete, successful run (including a full `run` or `daily` in run mode) records the day
in `last-checkpoints.json` in the daily output folder. A missing or unreadable marker, failure or interruption
lets the next hourly start try again.
Checkpoint retention has no byte limit. Untracked files that Git does not ignore can remain in live snapshots
even after they leave the working folder.

On other healthy-disk starts in run mode, 64 direct entries in the configured temp folder, a session in this
user's scratch folder or unfinished temp work triggers **only** `tmp` and `agent-scratch`. The trigger never
walks a checkout. The timer already runs with reduced CPU priority and idle disk priority. Each batch checks at
most 128 session folders and caps each temp queue at 128 (less if `tmp.maxEntries` is lower). It stops starting
deletes after five minutes. A ten-minute limit also covers a single long operation. An interruption leaves
`temp-batch.json` pending. Each start rechecks unfinished temp deletes and leaves unrelated journal entries
alone. The temp cursor and `last-scratch.json` rotate past kept entries and return to deferred work. Missing
cursors start fresh. The usual live-session and keep-first checks still apply.

Each user runs their own timer with their own log and daily output directory. Configured roots belonging to
another user are skipped, including paths blocked by that user's private directory. The report excludes other
users' temp entries. Unexplained permission errors still fail the run.

Finished checkouts go on their events ([checkout-cleanup](../checkout-cleanup/README.md) `event`, when
a thread ends or a pull request closes), so list a repository's worktree folders in checkout-cleanup's `roots` too.
`fork-cleaner daily` by hand always runs whole. `cleaner.daily.mode` in the machine file says what a run does:

- **`compare`** (the default): `plan`, then the report, then the [compare](#the-compare). Nothing is deleted,
  whatever else runs on the host.
- **`run`**: `run` (deletes), then the report. It refuses (exit 2, nothing deleted, nothing written) unless every
  timer in `oldTimers` is provably off: two cleaners must not both delete. Each timer is asked in the user
  (`systemctl --user`) and the system scope (`systemctl --system`). It counts as off only when at least one scope
  knows it, and in each scope that does it is `disabled` or `masked` **and** `inactive` or `failed`, **and** the
  service it starts is `inactive` or `failed` (a run still deleting, `active` or `activating`, counts as on). A
  timer no scope knows refuses too: a misspelled name, or another user's timer, cannot be proven off; remove it
  from `oldTimers` once the old tool is gone. systemd that cannot answer refuses.

Everything goes to `outDir`: `plan-<day>.txt` (or `run-<day>.txt`) and `compare-<day>.txt` (each written whole,
kept `keepDays` days; a second run on the same day writes `plan-<day>.2.txt`, `.3.txt` and so on, never over the
first), and `report.log`, which gets each report's line before the mark moves. Only files of those names are ever
removed there (`hidden-process.json` is there too, see `agent-scratch`). `outDir` may not be in a must-keep path, in or above a folder a rule deletes from, or be or hold
the home folder. The command prints one summary line (the journal keeps it), which ends with its exit code in
words:

| exit | meaning                                                                                                                                      |
| ---- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| 0    | done                                                                                                                                         |
| 1    | something failed: a step could not read something, a file could not be written or trimmed, a source of the compare failed, the report failed |
| 2    | refused: run mode with an old timer on or unknown, or the plan refused                                                                       |
| 3    | compare mode: every step worked, and the compare found "new only" paths (each a bug until explained)                                         |

A 1 always wins over a 3: exit 3 never hides a real failure.

**A time budget.** A `run` stops starting new deletes once it has run 90 minutes (`RUN_SECONDS` in
`daily.py`: the unit's `TimeoutStartSec=2h` less half an hour, `UNIT_TIMEOUT_SECONDS` there, and a test ties
the two to the unit file). The 90 minutes count from the start, planning included (the unit's limit does too),
and the budget never cuts a delete short: the delete under way is finished. A run that has deleted nothing by
then (a slow plan) may still start deletes until 110 minutes (`FIRST_DELETE_SECONDS`), so it deletes
something; a delete the unit's limit cuts off anyway is finished by the delete journal. The rest is left and
named in the run file (`left N ... for the next run`, `stopped early: ...`, and `left N` in the total line),
then the run file, `last.json` (with `stoppedEarly: {left, deleted}`) and the report are written, and `last.json`
again at the end as for any run: a run killed in its report has already said what it left. Such a run is not the
day's whole run: the next hourly start runs again, whatever the disk, until a run ends without stopping early. A
start in between that does not get through its list (refused: the lock is held or an old timer is on; or it
fails or crashes before or while deleting) keeps `stoppedEarly` in `last.json`, so the start after it still goes
on. The temp folder's queue (`tmp.maxEntries`) starts the next run at the first entry the budget left, not after
it. An early stop that deleted something exits 0; one that deleted nothing exits 1 (and alerts), so a run that
only ever runs out of time stays visible. A run killed by the unit's limit anyway works as before: the delete
journal finishes or names what was half deleted. A `last.json` from before this field, one of another day, a
broken one or none reads as before: today's run file decides.

Each whole run writes `outDir/last.json` (whole, by a rename): when, the mode, the exit code, the last line and the
lines naming what it could not read. A run that crashes (an uncaught error) still writes it (exit 1, the error's class
in the last line) before it ends with the error in the journal. The gardener's `cleaner-daily` check reads the status
file, so a failed or missing run is in the gardener's issue also on a machine with no alert channel.

**Alert.** Any exit but 0 (a machine file it cannot use too) also goes through the machine's
[alert channel](../common/README.md#the-alert-channel), event `daily-failed`, with the summary line as the text: a
timer that fails every day is never only in the journal. Without a channel the line `alert not sent: no alert
channel in the machine file (journal only)` follows; an alert that cannot be sent changes no exit code (the run
failed already, so the unit stays failed and the gardener's `units` check sees it). A crash (a bug: an exception)
alerts too (`fork-cleaner daily crashed: ...`) and then ends as before, with a traceback and exit 1. A
`fork-cleaner daily` run by hand alerts the same way. One alert per failure: a refusal writes no run file, so the
hourly timer runs whole again each hour (and a low-disk run that keeps failing runs again too), but the last alert
sent is kept in outDir (`last-alert.json`, written whole) and the same text is not sent again for a day (the
timer's own period; `alert not sent again` says so in the journal). The day's file names in it (`run-<day>.2.txt`)
do not count; any other change is sent at once. A start that ends 0 after it ran removes the file, so the next
failure is news; one that does nothing (ran today already) ends 0, sends none and keeps it. A machine file that
cannot be read names no outDir, so that failure alerts at every start until it is fixed.

The timer runs as a user, and the channel's command runs as that user: its secret must be readable by it (owned by
that user, mode 600; see [Who runs it](../common/README.md#the-alert-channel)). `fork-cleaner-install install --timer`
refuses while the channel names a command or `readsFiles` file only root can use, and `fork-cleaner plan` exits 2,
naming what to fix and planning nothing, while the user who runs it cannot run the command or read those files. Run
`fork-cleaner plan` as the timer's user after setting up the channel.

An orphaned worktree in a repository's folder
(`orphaned worktree` above) is kept and is no failure; in the temp folder the `tmp` rule takes it by age.

## The compare

`fork-cleaner compare` (and `daily` in compare mode) runs `plan` and the dry run of each tool listed in
`cleaner.daily.compare`: its `command` (an absolute program and its arguments, run without a shell and with no
input; it must be read-only by its own promise) and a `pattern` whose one group is a path that tool would delete.
Every path goes in one of three lists:

```
compare: fork-cleaner would delete 3, the old tools 4 (example-retention 4)
new only (a bug until explained): 1
  /tmp/example-build-9 (tmp: not changed for 9 days (example-build-*: 7 days))
old only (fork-cleaner keeps it): 2
  /home/u/worktrees/fix-1 [example-retention] (worktrees: open PR: #12)
  /tmp/x [example-retention] (no kept line: no rule of fork-cleaner takes it, or it is too new for one)
both: 2
```

**New only** is what this tool would delete and no old one would: each is a bug until somebody explains it, and
the exit code is 3. **Old only** is where it is stricter, with its reason. A cleaner path is **both** only when an
old tool names that path or a folder it is in (the old tool deletes all of it too). A cleaner folder that holds
what an old tool deletes (the old tool deletes `/x/cache`, fork-cleaner all of `/x`) is new only, with
`deletes more: the old tools only /x/cache in it`; an old folder that holds a cleaner path is old only, with
`deletes more: fork-cleaner only ... in it`. A dry run that cannot start or ends with an exit code other than 0
makes the compare `incomplete` (exit 1, which wins over 3); what it printed still counts. Nothing is deleted.

## Install

From a commit of the fork's protected release branch, as root, with the bootstrap every kit shares
(`fork-kit/common/bootstrap.sh`):

```
sh fork-kit-bootstrap.sh --kit cleaner --repo FORK_OWNER/FORK --sha RELEASE_SHA --timer
```

The bootstrap checks the commit is on `ci-release`, downloads exactly that commit and runs
`sbin/fork-cleaner-install install`. That copies the kit into `/usr/local/libexec/fork-cleaner/versions/<sha>/`
(root-owned, with `MANIFEST.sha256`), runs its `--help` as a self-test, switches `current` to it and links
`/usr/local/bin/fork-cleaner`. `--timer` writes the user units `fork-cleaner.service` and `fork-cleaner.timer` in
`/etc/systemd/user/`; each user who wants it runs
`systemctl --user daemon-reload && systemctl --user enable --now fork-cleaner.timer`. `--no-timer` removes them;
without either option the last choice stays (`/etc/fork-cleaner/config.json`). A unit of the same name the kit did
not write is refused and left alone. `fork-cleaner-install self-check` reports drift from `installed.tsv`;
`uninstall` removes the kit, and leaves the machine file and what the cleaner wrote in each home. Safe to run
again or to stop at any step; one installer at a time (`uninstall` too).

The installer reads the source without following a link anywhere below `--source` (a file or a folder on the way
that is a link is refused, never copied), so a link to a file only root may read cannot end up in the
world-readable copy. A copy of the same release that changed is made again beside it, self-tested, and only then
swapped in, in one step (`renameat2` exchange; two renames where the filesystem has none): a copy that stops half
way or fails its self-test leaves the copy in use as it was. The bootstrap passes only `--timer` or `--no-timer`
on to the installer; any other option is refused. The steps every kit shares are in
`fork-kit/common/kit_install.py` ([common](../common/README.md#the-installer)).

Update only through the bootstrap, with the newer release commit. The installed `fork-cleaner-install` refuses a
`--source` whose `sbin/fork-cleaner-install` or `common/kit_install.py` differs from its own (it would copy its own
file list, not the newer release's) and names the bootstrap, which runs the release's own installer. One from
before the shared installer (`fork-kit/common/kit_install.py`) copies no `common/kit_install.py`, so the installer
it leaves cannot load: it then refuses and says to run the bootstrap, which makes the copy whole again. The
self-test now runs the copied installer's `--help` too, so a copy like that is refused from here on. `uninstall`
refuses while a process or a transient unit runs code from `/usr/local/libexec/fork-cleaner` (a `daily` run).

The installer writes no machine file: the `cleaner` section is the owner's, written by hand.

## What happens when ...

- **it runs again:** what is gone is no longer a candidate; a second run deletes nothing new and logs only its
  total line.
- **it stops half-way:** the entry it was deleting (temp folder, clone or worktree) is named `half deleted` by
  every later plan and run, never judged or deleted again, and the run exits 1 until a person acts; see
  [Half-deleted entries](#half-deleted-entries) for what to do. An agent session's folder is judged again and
  finished when every check passes and nothing in it changed since the delete began.
- **merged branches, the run stops half-way:** a branch is gone or still there (one git step); a reflog or config
  section left behind is no candidate. The log line naming the commit is written before the delete, so it is there
  even when the run stops right after git removed the branch. A config section left behind is inherited by a new
  branch of that name that has none of its own (as with git). Run again: nothing is left to judge. With `mergedBranches` off or missing (an
  older machine file), no branch is looked at. An older cleaner refuses the unknown key (exit 2): install this one
  first, then add it.
- **clones, it runs again:** a deleted clone is gone; a kept one is judged anew, so a clone whose pull request
  merges since goes once `finishedHours` passed.
- **clones, it stops half-way through a delete:** the working files go first and `.git` last, so what is left is
  still a git folder; it is `half deleted` (exit 1) until a person acts, never finished by the cleaner: a person
  sees what is left, and nothing in it was only here when the delete began.
- **clones, a clone or fetch is running:** git writes in `.git` (`HEAD`, `index`, `FETCH_HEAD`, `objects/`, ...) all
  the time; a change there within `finishedHours` keeps it (`used under N h ago`), and so does the process inside.
- **clones, detached HEAD, no remote, a link, an empty folder:** detached goes only by the long wait, with every
  commit on GitHub; no origin or a non-GitHub one keeps it (`no remote`); a link, an empty folder or a folder without
  `.git` is `not a clone` and never read further.
- **pack-backups, it runs again:** the newest stay, each packed one is an archive now, and an archive is never
  looked at again; `keep` counts the folders of each prefix only.
- **checkpoints, it runs again / stops half-way / old or empty state:** pruned refs are gone so a second run is a
  no-op. Deletion uses one atomic `git update-ref --no-deref -z --stdin` compare-and-swap transaction.
  The cleaner neither walks the object store for a before/after count nor starts garbage collection. It credits
  no reclaimed object bytes. Normal Git maintenance can reclaim unreachable objects later, subject to the
  repository's expiry settings. A stopped pass leaves no packs or gc.pid of its own. The next pass reads refs
  again and leaves other processes' locks alone. Missing or empty
  T3 databases prune nothing (refs whose scope or thread is not in any local database are always kept); unreadable or
  corrupt databases fail closed (exit 1, nothing deleted). Live threads keep `ordinal/0`, every checkpoint of their
  active provider thread and its parent baseline, every checkpoint with no recorded provider thread, any unrecorded
  ordinal, run-fork ancestry, and in-flight outbox threads.
- **tmp, an orphaned worktree stopped half-way:** as any temp entry: `half deleted`, judged no more.
- **tmp, the drive or repository of a worktree comes back:** a worktree whose git folder may be elsewhere is
  `unknown parent` and kept; once the drive is mounted again or `git worktree repair` ran, the next run judges it
  as any worktree.
- **agent-scratch, keep first stopped half-way:** a half-written copy (`.<session>.partial`) is thrown away and
  made again by the next run; a copy that was made but whose delete never ran is found, read back and used again
  (no second copy); an older copy that differs stays, and the new one is `<session>.2`, and so on.
- **agent-scratch, the session comes back between plan and delete:** the last check reads the process list,
  the transcripts and the folder anew; it is `REFUSED` and nothing is copied or deleted. If it comes back while
  keep first copies, the check after the copy refuses it: the copy stays in the archive (the next run uses it
  again) and nothing is deleted.
- **agent-scratch, the session comes back during the delete:** a file it makes after the last check (its inode
  time is later) stops the delete there, even when it got the inode number of a file just deleted; the rest
  stays, `half deleted`, exit 1, and the next run sees "changed since the delete began".
- **agent-scratch, a half delete hit a hard-linked file:** unlinking one name of a file with another name changes
  its inode time, which the next run reads as "changed since the delete began": the session stays `half deleted`
  and the run exits 1 until a person removes it. This fails safe and is left so.
- **agent-scratch, the root is empty or missing:** nothing to do, exit 0. A machine file without
  `agentScratch` leaves the rule off and the root is not even read.
- **something is in use:** it is kept and named. A process, unit or pull request that arrives between plan and
  delete is seen by the last check before the delete.
- **tmp, a test still uses its folder:** a file it wrote under `days` ago keeps the folder (the newest change
  inside counts), and an open file, a working folder or a command line naming it keeps it as `in use`, at the plan
  and again just before the delete.
- **tmp, the temp folder holds many thousands of entries:** at most `tmp.maxEntries` deletes, as many kept and
  as many reports; an entry it keeps takes no delete slot, and the next run goes on after the last one judged.
- **the config is old, empty or wrong:** an empty section does nothing; anything it does not understand stops the
  command before it reads a single folder.
- **GitHub, git or Docker is down:** everything that needed the answer is kept, and the exit code is 1.
- **two runs start at once:** the second one stops with "another run" and deletes nothing.
- **the tool it replaces is still installed:** compare mode runs beside it and deletes nothing; run mode refuses
  while a timer in `oldTimers` is on, still running, or unknown.
- **the old tool's log and state are left behind:** never read, changed or counted. The report counts only this
  tool's own log, so the old tool's deletes are not in its freed figure.

## Limits

- Processes of other users are seen only as far as the kernel shows them (usually the command line). Files of
  other users are never deleted anyway.
- The worktree and clone rules use Git's status and their own ignored-file checks. They do not scan every file for credential names.
- A worktree with a submodule or any nested git folder is kept.
- Bind mounts are seen only as far as this user can read them. Not seen: the mount namespaces of processes of
  other users and of root (a rootful Docker container's volumes, a service's `PrivateTmp`); a bind mount whose
  source is a folder **above** the entry (it shares the entry with the mount, but the entry is not its
  source); and filesystems whose device numbers differ per subvolume or layer (btrfs, overlay), where a source
  is matched by device and path only. Processes in a container also report paths as the container sees them,
  so the in-use check can miss them. #491 (the timer) must keep the roots away from container volumes for that
  reason.
- A list of 1000 or more open pull requests counts as "could not read".
- Drives are known from `/proc/self/mountinfo` and `/etc/fstab` only: a drive that a systemd `.mount` or
  automount unit, `autofs` or a desktop mounts elsewhere than `/mnt`, `/media` or `/run/media`, when it is not
  mounted now, cannot be seen, and a worktree whose repository was on it can count as orphaned in the temp folder.
- A folder named with `"layered": true` is read only on the path the cleaner sees, up to `/`: a `.git` or `KEEP`
  behind the overlay, FUSE mount or share (above an `upperdir`, a `bindfs` source or a share's export) is missed,
  and the files are compressed or linked. Without that key such a folder is kept.
- A folder below an automount point that is not mounted is kept (`autofs` is not local). Once the share is
  mounted, its own type counts, and a network share is kept too unless the folder says `"layered": true`.
- The mount list is read again after the walk, and each folder's mount before and after its markers; a mount
  put in place and taken away again between those reads, or after the last one, is not seen. The compress or
  link runs the check again just before it.
- A git folder kept somewhere else than in the work tree (`git --git-dir`, `GIT_DIR`, `core.worktree`, a bare
  dotfiles repository such as `~/.dotfiles` with the home as its work tree) leaves no `.git` in or above the work
  tree, so compress-cold and dedupe cannot see that git tracks the files there. Do not name such a work tree as a
  cold or dedupe folder, or put a `KEEP` file in it.
- Linux only so far (`/proc`, systemd unit folders).

## Tests

```
python3 -I -B fork-kit/cleaner/tests/guard.test.py
python3 -I -B fork-kit/cleaner/tests/worktrees.test.py
python3 -I -B fork-kit/cleaner/tests/engine.test.py
python3 -I -B fork-kit/cleaner/tests/report.test.py
python3 -I -B fork-kit/cleaner/tests/compress.test.py
python3 -I -B fork-kit/cleaner/tests/dedupe.test.py
python3 -I -B fork-kit/cleaner/tests/scratch.test.py
python3 -I -B fork-kit/cleaner/tests/daily.test.py
python3 -I -B fork-kit/cleaner/tests/install.test.py
```

Everything lives in one temporary folder per test: real git repositories whose "GitHub" is a bare repository, stub
`gh` and `docker` commands, and a fake `/proc`. No real worktree, Docker volume or temp entry is touched. Each
file ends with a red check: it breaks one refusal at a time in a copy of the code and shows that the test for
that refusal then fails.
