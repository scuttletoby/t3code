# golive: move a T3 boot service to a new build, safely

`t3-golive` moves a T3 home that runs as a boot service from its current build to a newer one (for example a
fork build), with a cold copy of the data first and a way back. It is built in steps; this folder has the
**core**, the **copy**, the **rehearsal**, the way **back**, **status** and the **switch** so far:

| Part              | File                        | What it does                                                 |
| ----------------- | --------------------------- | ------------------------------------------------------------ |
| config            | `lib/golive/config.py`      | reads the `golive` section of the machine file               |
| lock and journal  | `lib/golive/journal.py`     | one run at a time; each step journalled "started" and "done" |
| live T3           | `lib/golive/live.py`        | finds the running server from its own files and process      |
| `check`, `settle` | `lib/golive/check.py`       | read only: may this home move to the target build now?       |
| OS adapter        | `lib/golive/osadapter.py`   | systemd user units only; other systems refuse until written  |
| `copy`, restore   | `lib/golive/coldcopy.py`    | the practice stop: a cold copy; the restore primitive        |
| `copy-database`   | `lib/golive/dbcopy.py`      | the live database copied to look at, while T3 runs           |
| `rehearse`        | `lib/golive/rehearse.py`    | the target build tried on a clone of a copy (R0-R5)          |
| `stage`           | `lib/golive/stage.py`       | download, verify and extract a release into `stageDir`       |
| `back`, `status`  | `lib/golive/back.py`        | the way back (W1-W3); read only: is T3 up and right?         |
| kept runtime      | `lib/golive/keptruntime.py` | the old build's runtime, kept for W1 (upstream prunes it)    |
| strays            | `lib/golive/strays.py`      | servers the boot service did not start; their SSH clients    |
| `pause`, `resume` | `lib/golive/pause.py`       | the machine's jobs paused, by hand or around a stop          |
| `stage-plan`      | `lib/golive/prune.py`       | preview staged release cleanup and bytes, read-only          |
| prune             | `lib/golive/prune.py`       | old copies and optional staged releases after verification   |
| update barrier    | `lib/golive/barrier.py`     | every run of the live T3 paused before a stop, and let go    |
| `switch`, verify  | `lib/golive/switch.py`      | the move itself, verify, the automatic way back, the guard   |
| installer         | `sbin/t3-golive-install`    | the version folder, the links, the install record            |

The owner's runbook is `docs/fork/go-live.md`.

## Install

From a commit of the fork's protected release branch, as root, with the bootstrap every kit shares:

```
curl -fsSL --proto =https https://raw.githubusercontent.com/FORK_OWNER/FORK/RELEASE_SHA/fork-kit/common/bootstrap.sh -o fork-kit-bootstrap.sh
sh fork-kit-bootstrap.sh --kit golive --repo FORK_OWNER/FORK --sha RELEASE_SHA
```

The bootstrap checks the commit is on `ci-release`, downloads exactly that commit and runs
`sbin/t3-golive-install install`. That copies `bin/`, `sbin/`, `lib/golive/`, this page and
`fork-kit/common/{machine_file,kit_install}.py` into `/usr/local/libexec/t3-golive/versions/<sha>/` (root-owned,
with `MANIFEST.sha256`), imports every module and runs `t3-golive --help` and `t3-golive-install --help` as a
self-test, switches
`current` to it and links `/usr/local/bin/t3-golive` and `/usr/local/sbin/t3-golive-install`. It writes
`/etc/t3-golive/installed.tsv`; `t3-golive-install self-check` reports drift from it. Safe to run again or to stop
at any step; one installer at a time. The steps are the cleaner's (`fork-kit/common/kit_install.py`, see
[common](../common/README.md#the-installer)); golive adds these rules:

- **A copy made by hand.** A plain file at `/usr/local/bin/t3-golive` (a copy made before this installer) is kept
  in `/usr/local/libexec/t3-golive/replaced/t3-golive.<sha256, 16>` (in the install record too) and the kit's link
  replaces it in one step, so the command is never missing. `uninstall` puts back the copy kept last (by the order
  in `replaced/order`, not by file times), with the mode and owner it had when it was kept, again in one step:
  `t3-golive` is never missing during an uninstall either. (A copy kept by an installer from before the mode and
  owner were kept comes back root-owned, `0755` or `0644`.) A link there that is not the kit's, or a folder, is
  refused and left alone.
- **A hand install in the kit's own layout.** Where `/usr/local/bin/t3-golive` already is the kit's link
  (`/usr/local/libexec/t3-golive/current/bin/t3-golive`) and `current` a link into `versions/`, the install takes
  it over: it switches `current` to the new release and leaves the hand version folder where it was (not in the
  install record). There is no plain copy to keep, so `uninstall` then removes `t3-golive` entirely, with the hand
  folder, like any install of the kit.
- **Dedicated btrfs subvolume for `backupDir`.** On Linux when `golive.backupDir` is set in the machine file and
  sits on a `btrfs` filesystem, `t3-golive-install install` makes `backupDir` its own nested btrfs subvolume
  (excluded from parent snapshots such as `btrbk` on `@home`, so pruned copies and rehearsal scratch free space
  right away). An existing folder is copied into a staging subvolume with CoW reflinks (`FICLONE`, plain-copy +
  SHA256 fallback), verified, atomically exchanged (`renameat2` `RENAME_EXCHANGE`, with two-step rename fallback),
  and only then is the old folder removed. backupDir's folder is the T3 user's, so root works only relative to it,
  opened as `uninstall` opens the state folder, and follows no link there: it makes and deletes the subvolumes (by
  ioctl, so no `btrfs` command is needed) and hands the new one to backupDir's owner through a descriptor; the copy,
  the check and removing the old folder run as that owner. Holds `<stateDir>/lock` and does nothing while a run
  needs settling. Where it cannot move `backupDir` (a run holds the lock, a leftover it did not make, a btrfs error)
  it says why and leaves it as it was, and the install still finishes: fix that and install again. Safe to run
  again, to stop at any step, on empty state, and a no-op on non-btrfs disks (ext4, XFS, macOS APFS). `uninstall`
  leaves `backupDir` untouched.
- **No uninstall under a run, or while one needs settling.** A golive run, the holder that keeps T3 stopped and the
  switch guard (and its timer) run the code of the version they started with (its real path), so an install keeps
  old version folders (installing the same release over a changed copy swaps in the same code). `uninstall` takes
  `<stateDir>/lock` (the machine file's `golive.stateDir`) and refuses while a run holds it, while the journal's
  last run needs settling (a killed switch, a failed W1: T3 may be stopped and its home held), and while a process
  or a transient systemd unit (the holder, a switch guard timer still pending) runs code from
  `/usr/local/libexec/t3-golive` or through the kit's links. Settle first (`t3-golive status`, then `back` or
  `settle`). A machine file it cannot read, a journal it cannot trust or over 64 MiB (golive writes a few KB a run),
  and a lock or journal that is not a plain file, or has another filesystem mounted on it (the state folder is the
  T3 user's), refuse too; the file looked at is the one opened (through `/proc/self/fd`), without waiting. Where no
  golive run has made `<stateDir>/lock` yet, `uninstall` makes it first, as golive would (the file `0600`, the state
  folder `0700`, folders above it as `os.makedirs` makes them) and as the owner of the last folder there (with that
  user's own group, in a child that holds none of root's open files and is ended after 30 seconds or when
  `uninstall` ends), never as root, and holds it: a first run cannot start during the uninstall. The way to the
  state folder, and to the lock and journal already there, is opened one step at a time with no link followed. A
  link of root's (`/home -> /var/home`) is gone along only where it sits in a folder of root's that no one else may
  write in; any other link refuses (the T3 user could point it at another user's folder, or have moved a link of
  root's into their own folder): make `stateDir` a path without it. Below the first folder that is not root's, every
  folder must have that same owner (a folder of someone else's there may have been moved in). No folder on the way
  may be on a FUSE filesystem (a user's own could show any owner) or on one whose type cannot be read from
  `/proc/self/mountinfo`. Where the state folder is root's, nothing is made: a golive run as a user makes the lock
  there only in a folder anyone may make folders in (a sticky one such as `/tmp`), an odd place for `stateDir` where
  the gap stays. **Upgrade note (#617):** hosts whose `stateDir` goes through a link of the T3 user's (or through a
  folder of root's below the T3 user's folders, a data disk mounted under their home, say) used to uninstall with
  the lock already there, opened by its path; they now refuse, and the message says what to change. A run started by
  a bare name from its own folder (`python3 t3-golive` in `/usr/local/bin`) is not seen by the process scan;
  `./t3-golive`, `../bin/t3-golive` and doubled slashes are. Every golive run that changes anything holds the lock,
  so it is covered there.
- **Update through the bootstrap.** Run the bootstrap again with the newer release commit.

The installer writes no machine file and nothing in a T3 home; `uninstall` leaves both, and the state folder.

## `t3-golive check`

Read only. It never stops, starts or writes to a T3 home, never opens its database and never runs a `t3`
found in `PATH`. It writes only the kit's own lock file. It refuses, with every reason, unless:

- the boot service (`t3code.service`) is installed, enabled, running and serves this home;
- the running server is this home's own runtime (`runtime/versions/<v>/t3`), started by that service;
- that server answers HTTP, asked as the switch's verify asks it (see "Which address is asked" below): where it does
  not, verify could never pass, so the refusal comes here, naming each address asked, before anything stops;
- no stray server: no `serve` on this home (by `--base-dir`, else, for `t3 serve` itself, `T3CODE_HOME` or
  `~/.t3`) of this user runs outside the boot service's cgroup (a T3 desktop app connected over SSH starts one
  whenever the T3 port is down; the refusal names its pid, parent and command without its values, and says how
  to clear it);
- no desktop SSH clients: no SSH session of this user holds a connection to the T3 port on loopback (a desktop
  app's tunnel, which can start such a stray the moment T3 stops). `--ssh-clients-ok` (check, copy, switch) lets
  the owner say they may stay, as the switch then stops strays itself (below). It names pids and the user, never
  addresses. It is a hint, not proof: an idle tunnel holds no connection (the run's watch is the backstop), and a
  local client whose process cannot be read counts while any SSH session of this user runs;
- no update is pending and there is no restart, stop or restore marker;
- the target version is newer than the live one;
- the target release is staged: `SHA256SUMS` lists the archive, the archive matches, and the extracted
  runtime holds exactly the archive's files;
- free disk is at least 2 x database + floor (database + floor on each disk when backups are on another one; with
  reflinks the migration writes + floor, see [Disk space with reflinks](#disk-space-with-reflinks));
- the staged build's read-only report (`t3 __fork-report --base-dir <home>`, run with an empty HOME and a bare
  PATH) is ok, is of the target version, and says what the fork features are: each one's value (`fork.features`),
  those switched on (`featuresOn`) and where (`featuresWhere`); a report without the list or the values refuses.
  The switch keeps the features as they are (fork #529), so they go into the result (`features`: values, the
  names on and their places, sorted). While the live build is upstream (no `.fork.N`: the first switch) every one
  must be off. While it is a fork build, its own report (the live server's binary, run the same way beside it)
  must read the same values in the same places: a target that reads one otherwise (a new feature on by default, a
  key or policy default the old build read another way, `usagePacingGate` `advise` -> `enforce`) refuses, naming
  each feature that differs, before anything stops; set it in settings so both builds read the same. A feature only
  one of the two builds reports, and reports `off`, is no difference (the check names it). A live fork
  build that gives no report this kit reads (an older report version) passes only with all off. It runs only beside a
  T3 that the checks above found running steadily (service active, its own server live, no update pending, no marker): a
  report reading the home while T3 stops keeps SQLite from tidying its WAL at the stop (nothing is lost, but the WAL
  with its frames and `-shm` stay, and a copy takes that WAL without its `-shm`). Otherwise it is not run, and says
  so. The live server is read again after it: if T3 stopped, restarted or began an update meanwhile (the owner or
  the auto-updater), the report's answer is not used and check refuses (`--json` then holds no `counts`,
  `pendingMigrations`, `providers` or `features`);
- the machine file section is complete, and no golive run needs settling (see below).

Exit 0: ready (the plan is printed), or nothing to do, and only when no check failed: a refusal always wins.
"Nothing to do" is either "the live server, started by the boot service, already runs the target" or "no
database, and nothing ever ran here as a service" (no boot service, no runtime files, no markers: use the normal
installer). A half switch (the service state names the target, no server of it runs) and a half restore (no
database, yet the home was a service: a copy moved aside is named) are refused and named. Exit 1: refused, with
every reason. Exit 2: the kit cannot run here (no or bad machine file, or no adapter for this OS).
`--json` prints the result as JSON, a service-manager error included.

**Counts: report against report.** The report counts every project and every thread that is not deleted:
sub-agent and archived threads included, across all projects. `t3 thread list` lists one project and leaves
sub-agents out, so its numbers are never what a count is compared with. A later step that checks nothing was lost
compares one report with another made the same way (`live.compare_counts(before, after)`: every count named that
differs, and a count either report could not read is never equal), for example the copy's report against the
same data after the target build migrated it. `check`'s plan prints the counts it read.

The later `switch` runs this check inside its own run: `check.run_check(cfg, adapter, own_run=run)` takes no
lock of its own (the run holds it exclusively, so there is no gap) and does not count that run as unfinished.
A run that does not hold the lock on this `stateDir` is refused (`ValueError`), so this opens the lock to no one
else.

## `t3-golive copy [--owner-says-go] [--target <version>]`: the practice stop

The first change the kit makes, and a rehearsal of the stop the switch will need. It runs detached (a transient
user unit, printed with how to follow it), because stopping T3 kills everything inside its service, a T3
terminal included; `--here` runs it in the calling process and is refused inside the boot service. In order:

1. **Checks** (no change yet): `check` must pass (or say nothing to do: then it refuses), the database must be
   a file, not a link (a copy takes files and would hold only the link), no restore may have stopped half-way
   (`userdata/golive-restore-unfinished.json`, see below), the backup disk must hold the copy plus the floor,
   the `stateDir` disk must keep the floor (the journal and guard log live there), and the live build must have the update barrier or a
   quiet command must be set, unless the owner says go.
2. **When to stop.** A live build with the update barrier (step 4) needs no quiet point: the run goes straight to the
   pre-copy. An older one is stopped at a **quiet point** (no change yet): `quietCommand` (the fork setting `automaticUpdatesQuietCommand`'s contract:
   absolute path, no arguments, run in the home with both versions in its environment, exit 0 = quiet) must say
   quiet twice, 60 s apart, within `quietWaitSeconds`; else it refuses. The kit's own
   `/usr/local/libexec/t3-golive/current/bin/t3-golive-quiet` (`t3-golive quiet` with no arguments; see
   [Quiet command](#quiet-command)) runs the live build's `__fork-report --base-dir <home> --activity` (with
   `server.activityProbe` on), which answers from T3's own turns, approvals and terminal commands; it says
   busy for anything it cannot read. It is advisory: an agent
   that can rewrite the home's `server-runtime.json` can make it say quiet (see
   `docs/fork/settings/server.activityProbe.md`). `--owner-says-go` skips the wait. Then
   free space is checked again, and the live server is read again: if its pid, its version, the service
   state's `activeVersion` or a pending update changed during the wait (the auto-updater keeps the same quiet
   contract and may have moved T3 to a newer build), it refuses. Then the **pre-copy** (step `pre-copy`, while T3
   still runs): everything step 6 takes, into the new copy folder, with no fsync per file but one `syncfs` of the
   backup disk at the end, then every copied file read back from disk. On Linux each file is cloned 1 MiB at a time
   (`CLONE_RANGE`), never in one call: btrfs before Linux 6.10 locks the file for the whole of a clone call, and for a
   database in millions of pieces T3 waited minutes for it (#3459). What T3 writes between two calls may be in the
   pre-copy or not, as in a plain copy; step 6 writes the changed parts. The journal's `pre-copy` line says per file how
   it was copied, in how many seconds, and the longest single clone call (`copied`). What T3 removes or replaces by
   another kind while it is walked is left out (only "no such file", "not a folder" and "not a link" are forgiven
   while T3 runs; any other error still refuses; each folder is listed through a handle checked to be the folder it
   was, so one T3 swaps for a link is never walked through), and T3's own temp folders (`t3-write-XXXXXX`, upstream's
   atomic writes) are
   never taken, live or stopped. A refusal or error that ends the run before step 6 began removes this run's own
   pre-copy (step `drop-pre-copy`), after a stop only once T3 runs again, verified (no home-sized delete ever runs
   while T3 may be down); from step 6 on the folder is kept as before. A kill, or a removal that failed or was
   held back, leaves it (no manifest: never used, `status` names it); the next `copy` or `switch` removes it as
   its very first step, before any check (so a leftover is never why there is no room), when the journal names it
   as that run's pre-copy, that run never began step 6, and the folder's `.golive-pre-copy` file names that run
   (never another run's folder of the same name). One it cannot remove is journalled and never blocks the run. A
   run whose only started steps are these needs no settling, and a failed removal never turns a refusal into a run
   that needs settling.
3. **Guard**: a second detached unit (`t3-golive guard`) waits for this run to end however it ends; if the run
   stopped T3 and left it stopped (killed, crashed), it starts T3 again, and it runs the post hooks if the run
   ran the pre hooks but not the post hooks. If it cannot read the journal it fails open: it starts T3 if the
   service is inactive and runs the post hooks, and logs why. It logs to `<stateDir>/guard.log` (first a
   "waiting" line, then what it did) and writes no journal line. The run goes on only after it sees the
   guard's "waiting" line (within 30 s); else it refuses and says where to look
   (`journalctl --user -u <guard unit>` and `<stateDir>/guard.log`).
   Copy and switch guards wait on a separate flock on `journal.jsonl`, released at the end of the run or on
   process death. After a successful copy with T3 running and no hooks left to run, the guard leaves the kit lock
   free for an immediate rehearsal. Before any recovery it takes the kit lock and checks the journal again.
4. **Pause** (step `barrier`, `lib/golive/barrier.py`, #886). The run raises T3's update barrier: T3 starts no new
   work, and each agent run stops between two steps. The run goes on as soon as every run is paused. If one is
   still busy after `pauseWaitSeconds` (default 600), the run lifts the barrier and refuses with the names of the
   busy runs and what they do: nothing was cut off, T3 was not stopped. `--owner-says-go` names them and does not
   wait: that cuts them off, and T3 continues them after the restart. When T3 says it cannot tell whether a terminal
   is idle (`cannotTell`), the run lifts the barrier at once and refuses with T3's text, which names the terminal; an
   automatic run ends there and does not raise the barrier again. Then the **pre hooks** (`preHooks`, in order),
   one more look that every run is still paused (an older T3: one more quiet sample; one look more when T3 says that
   only terminals used a moment ago are in the way, `onlyInUse`), the live server read again, and
   the guard unit checked still active. Any failure runs the post hooks and refuses: T3 was never stopped. If a post
   hook fails there, the run ends "failed" and needs `settle` (jobs may still be paused).
   **The lift** (step `barrier-lift`) comes once a T3 is verified again: the new build, the same one after a copy, or
   the old one after a way back. A T3 that starts with the barrier up holds what it would continue until then, so
   nothing starts on a build that may still go back. A killed run's guard lifts it (only its own run's: the barrier
   names the run). A W1 that stopped T3 and did not end ok keeps it up, and the `back` that ends ok lifts it. A lift
   that fails ends the run "failed" and names it; the guard tries again, and T3 lifts it itself after two hours. A
   barrier a dead run left up is replaced; one somebody else raised is never touched, and the run refuses.
   **"Not now".** A person can end the pause in T3's banner until every run is paused. The run then stops waiting and
   refuses: T3 was not stopped. T3 also refuses the barrier to automatic updates for the next hour. A run with
   `--automatic` therefore marks its raise (`"automatic": true`); a run a person starts has no mark and may raise it
   at once. A T3 too old to know the mark ignores it.
5. **Stop** the boot service; wait until it is inactive and its server is gone; take upstream's ownership lock
   of the home (`userdata/server-owner.sqlite`), so no server can start on it during the copy; the service
   state must still name the same build, with no update pending. This state check is what keeps a copy from
   carrying the wrong version: the auto-updater names a new build there (or marks the update pending) before it
   starts it. If it changed, no copy is taken and T3 is started on whatever build the service now starts; the
   run says which.
6. **Cold copy** of `userdata/` into the new folder `<backupDir>/t3-copy-<time>-<live version>/` (mode 700; never
   over an old one): the database with its WAL, settings, attachments and the other small files, with their
   modes; links as links. Left out: `logs`, `server-runtime.json`, the ownership lock, SQLite's `-shm` (an index
   SQLite rebuilds from the WAL on the first open), and a restore's temp files and kept old files
   (`*.golive-restore-*`, `*.golive-aside-*`). This is the final pass over the pre-copy (`coldcopy.finish_copy`):
   the stopped home is walked again; a pre-copied file stays only if its inode, size, mtime, ctime and mode are
   what the pre-copy saw before and after reading it, and its ctime is at least 2 s older than the pre-copy's start
   (a write in the same clock tick as the read cannot hide), and the copy's file is as the pre-copy left it (same
   inode, size, mtime, ctime and mode: nothing removed or changed it while it waited). A pre-copied file that
   changed (the database and its WAL, written by T3 up to the stop, always do) is read once more and only its
   changed 4 MiB parts are written into the pre-copied file, which is then cut to its new length and fsynced: the
   stop grows with what T3 wrote since the pre-copy, not with the database's size (#2198). Everything else the
   pre-copy holds is removed (files first, folders with `rmdir`, never a recursive delete) and copied again from
   the stopped home, each file hashed and fsynced. The step's facts count what was copied at the stop
   (`copiedAtStop`: files, `bytesAtStop`: bytes written).
7. **Read-back**: of a file copied whole at the stop, both the copy and the source are read from disk again; of a
   pre-copied file, the parts written into the copy are read from disk again (the source was read once, from
   disk, in step 6). Every SHA256 must match (the pre-copy read back the rest, and step 6 saw that neither side
   changed). One thing the
   metadata cannot see: a write through a shared writable mmap changes a file's bytes without its mtime or ctime
   until writeback. T3's data files are not written that way (SQLite writes with `write()`, the database is read
   again at the stop whenever T3 wrote it, and `-shm` is left out).
8. **Manifest**, written LAST (temp file, fsync, rename): every entry with its size, mode and SHA256.
9. **Start** the same build again, **verify** a new server of the same version runs for the home, then the
   **post hooks**. These run however steps 5-8 ended. The start comes before its journal line, so a full disk
   under the journal cannot keep T3 stopped. `stopLimitSeconds` bounds steps 6-7: past it the copy gives up and
   T3 starts again. When the restart fails as well, the first error is raised and the later ones are kept as
   notes (also in the journal's end line).

**A copy folder without a finished manifest is incomplete and is never used** (`coldcopy.read_manifest`,
`verify_copy`). `copy` deletes no data (old copies go only after a verified switch: see "Backups and disk"; the
one exception is its own pre-copy when it ends before step 6); each
copy names the incomplete copy folders it finds
(`coldcopy.incomplete_copies`) and the files earlier restores kept (`coldcopy.kept_files`, each as big as what
it kept), and a refusal for free disk counts and names both, so the owner can remove them. The database link
and the restore record are looked at again after the quiet wait and at the last look before the stop. A
refusal before T3 stopped (every started step done) ends the run
"refused" and needs no settling; any failure after T3 stopped needs `settle`, after T3 was started again.

Kills and stops: SIGTERM is handled like a kill (the guard puts T3 back). A kill during the quiet wait changed
nothing and needs no settling. After a power loss no guard runs: the enabled service starts T3 at boot, the post
hooks never run, and the journal asks for `settle`. More in the failure table below.

Restore primitive (`coldcopy.restore(run, copy_dir, home, from_home=..., version=...)`, for the later `rehearse`
and `back`; only inside a journalled step, with the home's server stopped): takes only a copy whose manifest
names that home and live version (else `WrongCopy`), reads the copy back against its manifest first, refuses
while any server holds the ownership lock, and needs free disk for the copy's files plus a kept copy of each
home file they replace plus the floor (for W1, with T3 down, only half a GiB; all these checks run again
under the ownership lock, the disk once the temp files below are gone). A file that turns out not to be a reflink is
checked again as a plain copy: without room, this run's temp files go and the home stays as it is. In order, each
step fsynced:

1. temp files a restore stopped half-way left (`.<name>.golive-restore-<time>...`) are removed: a temp is only
   renamed to its real name once whole, and the copy folder still holds what it held;
2. the database family and `settings.json` are copied in under temp names, then read back from disk against
   the manifest;
3. every home file it will replace (`-wal`, `-journal` and `-shm` included) is **kept**: copied (not hard-linked)
   to `<name>.golive-aside-<time>`, read back, then renamed to that name;
4. a record, `userdata/golive-restore-unfinished.json`, is written (temp file, fsync, rename): it names the kept
   files that are the old home;
5. the home's companions (`-shm`, `-journal`, `-wal`) are removed;
6. the copies are renamed in, database first;
7. the record is removed: the restore is done.

A stop at any point leaves the old or the new database with no WAL or its own WAL, never a WAL without its
database or with the other database, and every old file kept. Running it again finishes the job. A rerun after
a stop in steps 5-7 finds the record: the home is then half-way (for example the old database file without its
WAL), not the old home, so the rerun names the old home from the record (`movedAside` in its result) and keeps
again only home files that hold something new (`alsoKept`: what a T3 started after the stop wrote). The record
is rewritten to name those too before anything leaves the home, so a third run still names them. Free disk for
a rerun counts only the files it will keep, and the temp files a stopped restore left only once they are removed. A record that cannot be read refuses the restore before any
data changes. A record whose kept files were all moved back by hand (a kept `-shm` need not go back) is replaced,
and the home is taken as the old home (`staleRecord` in the result; `staleKept` names that record's kept files
still on disk, such as what earlier reruns kept, which stay until the owner removes them). Kept files copied back
(still there, the home holding the same bytes) leave the home exactly as after a restore stopped right after
keeping them: the record stays and a rerun keeps nothing again. A record put back only in part (say the database
moved back but not its `-wal`, or a kept file gone from both its kept name and the home, or gone while the home's
file of that name holds the copy's bytes by the copy's manifest SHA256, so it was deleted, or gone while a copy the
record names cannot be read and the home's file is not the kept bytes by the record's SHA256, so it cannot be told
whether it was moved back or deleted) refuses before any data changes. A copy's `-wal` that is gone or no longer
matches its manifest (someone opened the copy's database in place) counts the same way for a kept `-wal` of that
name: its header proves nothing, so a kept `-wal` gone while the home's `-wal` is not the kept bytes cannot be told
either, and is refused.

A kept `-wal` gone while the home's `-wal` is not the kept bytes and begins with the header of a copy's `-wal` has
two readings: the copy's frames with a T3's after them (the kept `-wal` was deleted), or the old WAL moved back and
appended to since. The header cannot tell them apart, and neither can row counts alone (both give more rows than the
database alone). The kept bytes can: SQLite only appends to a WAL until it starts it over, so a `-wal` that begins,
up to a whole frame, with exactly the kept `-wal`'s bytes (the SHA256 in the record) was moved back, and the home is
taken as the old home. It stays refused when no whole frames from its start are the kept bytes, when the record
holds no SHA256 for it, or when the kept bytes are a copy's `-wal`'s too (the old home wrote nothing after that copy
was taken, so the half-way home's WAL begins with them as well). That refusal names both readings, what to do for
each, how to compare on scratch copies, and what to do if that does not tell either: move the `-wal` out of userdata
(never delete it), then remove the record. Nothing more is lost that way: the moved file keeps what it holds.

A record put back in full, by moving or by copying, is refused too while the home still holds a `-wal`, `-journal`
or `-shm` the old home did not have. The refusal names each such file and whose it is:

- **the copy's** `-wal`/`-journal` (the SHA256 in the copy's manifest), left from the restore stopped half-way:
  move it out of userdata, and **do not remove the record** (next to the old database it would serve or checkpoint
  another database's pages); then run the restore again;
- **the copy's with more commits after its frames**: a `-wal` that begins with the copy's `-wal` header (salts
  included). A T3 ran on the half-way home, the copy's database, before the kept files were put back: move it out of
  userdata, **do not remove the record**, run the restore again. What that T3 wrote was on the copy's database,
  not the old home's;
- **cannot be told**: any other (a `-wal` too when the copy's `-wal` is gone or no longer matches its manifest, so
  its header proves nothing). A T3 that ran on the put-back home with the record still there would have written
  it (then it holds that T3's newest commits: keep it and remove the record), but so would a T3 on the half-way
  home whose WAL started over after a checkpoint (then it must go: move it out, keep the record, run the restore
  again). The refusal says how to tell them apart on scratch copies, never in the home: the database alone and with
  that `-wal`, opened with `sqlite3`, and their row counts compared. That works with the copy folder gone too. If
  still unsure: move the file out of userdata (never delete it), keep the record and run the restore again;
  nothing is lost;
- a **`-shm` with no `-wal`** of the half-way home beside it: only SQLite's index of a WAL, always safe to remove.

After the file is out and the restore runs again: kept files that were moved back make the record stale (the home
is kept as the old home); kept files that were copied back leave the record live, and the rerun names them as the
old home. The refusal says which.

Finish putting the kept files back, or remove the record once the home is right. A `copy` refused for the record
names the same files in its own refusal. "Before any data changes": the restore takes the home's ownership lock first, which creates an
empty `server-owner.sqlite` when the home has none (as T3 itself does); nothing else changes. A rerun after
a stop between the record's removal and the end of the caller's step finds no record and a home that is exactly the
copy's: it keeps nothing (`alreadyRestored`), so the restored data is never named as the old home. While the record
is there, a copy refuses.

**The caller must keep T3 from starting until the restore step is done** (the later `rehearse` and `back` will:
the service stopped, and not started at boot before the step ends). If T3 does start after a stop in steps 5-7
(a power loss, then the enabled service at boot), it opens the old database file without its WAL (missing the
WAL's commits, and after a crash in the middle of a checkpoint the file alone may be torn), or the copy's
without its WAL. The kept files are independent copies, so they stay exactly the old home. Settling that means
running the restore again, or, with T3 stopped, first removing the home's `-wal`, `-journal` and `-shm`, then
putting back the kept files the record names and removing the record. Putting back drops the half-way home: if
a T3 ran on it after the stop, run the restore again instead (it keeps what that T3 wrote). The kit never
removes kept files; `kept_files` lists them. Every refusal for a way back's room (`coldcopy.held_note`) names them with
their sizes and the `mv` that clears them, apart from that the ones the record of a restore stopped half-way names, which
must stay. The refusals of `rollout` and `switch` for that room are among them. The `mv` covers the leftover temp files
too: one may come from another copy that was damaged since, and then be its last good file.
Nothing is named when the full disk is not the one that holds `userdata`, and a record that cannot be read is named
instead: which kept files must stay is then not known.

A stop between the renames of the kept files and the record leaves a kept set that no record names, and each such stop
leaves one more. Look at them before clearing them, at scratch copies: a T3 may have run in between, and a set can then
be the only copy of older data. Moving them to another disk frees the room and loses nothing.

## `t3-golive copy-database <new file>`: a copy to look at, while T3 runs

For a person or an agent that wants to read the live database. Never copy it with `cp`, `rsync` or `dd`: `cp` may clone
the file in one call, which on btrfs before Linux 6.10 keeps every read and write of T3 waiting for minutes (#3459), and
a database copied while it is written is torn. agent-guards refuses such a copy (`ruleGuard.liveDatabases`).

The copy is one moment of the database in one file (no `-wal`), readable by any SQLite program. It is made inside a
read transaction on the live database, the file cloned 1 MiB at a time and its WAL after it, so it takes little disk
where the disk clones; elsewhere it is a full copy, and it needs the room for that. T3 keeps reading and writing; only
its WAL grows until the copy is done. It refuses, and leaves nothing, when the disk would go below the kit's floor, the
file (or its `-wal`) exists, its folder is in the T3 home, or the database is not in WAL mode. It is made in
`<new file>.partial/` and gets its name last; a killed run leaves that folder, and the next run to the same name
removes it. Delete the copy when you are done: it holds what the live one holds.

## `t3-golive switch [--owner-says-go]`: the move

Runs detached (a transient unit `t3-golive-switch-<time>`) unless `--here`. `--here` is what that unit runs: it is
refused anywhere else (a terminal, the boot service), because only the unit gives a stop time to put T3 back
(`TimeoutStopSec` = `switch.guard_after` at the shortest limit, `KillMode=mixed`: a stop sends SIGTERM to the run
only). From step 1 on, SIGINT, SIGTERM and SIGHUP are noted, never raised: the run finishes the step it is in,
stops at its next one (the verify at once) and puts T3 back as below; a signal before the stop refuses with the
post hooks run. An interrupt that still gets through leaves no end line, as a kill does, so the guard acts on the
run. Each `t3` the run starts runs in its own process group with a fixed environment and dies with the run. It
refuses, with nothing changed, unless `check` passes (it gives the list of fork features on, which the switch keeps);
the live report gives every count (an unknown count refuses: the verify could not tell what must be kept); the
staged target archive is whole and its sha256 is the one the last `rehearse` run journalled (`targetSha256`: a
rehearsal from before this field, or of another build, refuses with "rehearse again"); that rehearsal passed for
this target **and** the live build and ended less than `rehearsalMaxAgeHours` ago (default 72; a rehearsal that
ended after the clock's now refuses); the target would run exactly the migrations the rehearsal ran; the home has
no kit leftovers; the old runtime can be kept (`keptruntime.plan_keep`); every disk keeps `freeFloorMb` free after
what lands on it (the copy on `backupDir`, the kept runtime on `stateDir`, the installed target in the home,
and the migration writes, summed when they share a disk) and the way back after that, see
[Room for the way back](#room-for-the-way-back) (looked at again just before the stop); and (without `--owner-says-go`) the machine is quiet. `switch.passed_rehearsal`
reads the record `rehearse` writes: a `rehearse` run that ended "ok" whose step `result` is done with
`{fromVersion, targetVersion, targetSha256, migrations, migrateSeconds, readySeconds}`; the rehearsal's time is
migrate plus ready, rounded up. Then, each a journalled step (first the `pre-copy` into the new copy folder, as
`copy` step 2 says, with the same `drop-pre-copy` when the run ends before step 3 began):

0. `keep-runtime`: upstream's `update` (step 8) may prune the old runtime W1 needs, so `keptruntime.keep` (#397)
   keeps it first, outside the home. A failed keep refuses, T3 not stopped.
1. `guard` (the boot id journalled: a guard on a later boot needs consent for W1, below; an unreadable boot id
   refuses, T3 not stopped): a second transient unit runs `switch-guard --run <id> --wait` and its timer fires `switch-guard --run
   <id>` after the latest the run can end (`switch.guard_after`: every wait at its longest, the verify limit twice,
   the way back, plus 10 minutes). Not up: refused, T3 not stopped.
2. `pre-hooks`, then quiet again, then the fork features read again by the staged build and the live fork build
   (beside the running T3, with the server checked before and after, as check reads them); a failure, or other
   features than check's (an owner switched one since), runs the post hooks and refuses (T3 not stopped). A rerun
   reads them again.
3. `stopping`: stop the service, wait until the server is gone and its ownership lock is free (held from here to
   the update), and see that nothing changed while it stopped. The step's facts name the copy folder, the old
   build and the time limit: the guard reads them.
4. `cold-copy`, `read-back`, `manifest`: as `copy` does, while T3 is stopped, into a NEW folder
   `<backupDir>/t3-switch-<time>-<old>` (an existing one refuses), plus `extra/`: `runtime/service-state.json` and
   the unit file; what was written at the stop read back as `copy` step 7 says. The manifest is written last.
   `t3-golive back` lists these copies beside `t3-copy-*`.
5. `old-preflight`: the OLD build's `__service-preflight` on the copy's database must say `ready`.
6. `install-target`: the staged runtime is copied into `runtime/versions/.golive-install-<target>`, checked
   against the rehearsed archive (sha256 and every file), given upstream's `.install-complete`, and renamed into
   `runtime/versions/<target>` whole (a folder already there is used when it is exactly that build, else set aside
   as `.golive-aside-*`, never deleted). Safe to run again. Its facts record the installed runtime
   (`runtimeSha256`: every path, kind and content sum) for the verify.
7. `before`: the stopped home's report, read now (nothing can write), by the target build just installed and
   checked (never the stage, which nothing checked since the prechecks): the counts the verify compares with, the
   provider instances and the fork features; it fails unless every count is known, the report is ok, the fork
   features (values, names on, places) are exactly those check read and the pending migrations are those the
   rehearsal ran.
8. `update` (the owner lock the kit holds goes to the new launcher once that holds its serving lock: see "The gap"
   below): `<home's target t3> update <target> --base-dir <home> --yes` with a fixed environment (no `T3CODE_RELEASE_BASE_URL` or other variable reaches it); the target is installed already,
   so it downloads nothing. A managed mirror policy (`/etc/t3code/policy.json`) is still asked whether the target is
   published, and its refusal fails the update, which means W1. The service is
   started if `update` did not start it, and the user's `t3` launchers into this home's runtimes (`runtime/launchers`
   and the default `$T3CODE_INSTALL_BIN_DIR` or `~/.local/bin/t3`; a symlink, or the script upstream's install and
   `t3 update` write: `lib/golive/launchers.py`) are pointed at the target. A launcher of another install or a
   user's own wrapper is never touched. Every way back points them at the build it verified (its `links` step).
9. `verify` (design 4.5), until it holds or the time limit (3 x the rehearsal's time, at least 10 minutes): the
   service active; the server is the target, from this home's runtime; service state names the target with no
   update pending; no markers; that server answers HTTP (see "Which address is asked" below); the links point at the
   target; the target's report says no migration is pending, counts are not lower than in step 5, provider instances
   are the same (compared by SHA256 only), the fork features are those of step 7 and it is ok; and the runtime the server runs
   is still byte for byte what step 6 recorded (checked first and when all else holds: a mismatch fails at once, it
   cannot heal; a restaged archive does not matter any more).
10. `post-hooks`. Exit 0: verified.
11. `prune`, one step per removal, only now: old copies beyond `keepCopies` go (see "Backups and disk" below). A
    removal that fails is journalled and said, and the switch still ends ok and verified.

A failure or a late verify goes back on its own. From step 8 on (its `update` started) that is #397's W1,
`back.restore_and_downgrade(..., automatic=True)`, once (its downgrade too runs with the fixed environment): its steps `plan`, `runtime` (the kept old runtime put
back if a prune took it), `stop-service` (T3 disabled first, then stopped), `restore` (the step-4 copy), `update`
(`<old t3> update <old> --allow-downgrade --yes`) and `verify`, then `rolled-back`. Before step 8 nothing T3
reads was changed: `back-start` starts the old build again. Then the post hooks; the run ends "failed" and needs
`settle` (the journal says "rolled back" or "old build runs", the copy stays).

A W1 that fails follows #397's W1 contract: T3 stays stopped and disabled (the home may be half-restored, so
neither the target nor the old build is started on it), the post hooks do not run (background jobs stay paused),
`t3-golive status` exits 1 naming the run and where it stopped, and `t3-golive back --way w1` resumes it (it finds
the `t3-switch-*` copy and the kept runtime). Nothing runs W1 a second time on its own.

The guard (`switch-guard`) and its timer leave the kit lock free when their switch has an end line.
Before recovery each waits for the kit lock, so it never acts on a running switch or `back`.
It does nothing when the run is not the last one, ended, was settled, or its journal says it is final
("verified", "rolled back", or the old build started again). Otherwise it puts T3 back as above from
what the journal says the run got to (W1 only if no W1 stopped T3 yet; a W1 that got past its own update or
verify is only verified again and recorded "rolled back"), runs the post hooks if the run paused the
jobs, did not resume them and no failed W1 holds them, and ends the run "failed". A journal it cannot read fails
open: it starts the service if it is not active and runs the post hooks. It logs to `<stateDir>/guard.log`.

A reboot ends both transient units. The enabled service then starts whatever build the unit names (the target if
the update ran) and `check` refuses until settle. A guard run on another boot than the one step 1 journalled (or
for a run that journalled none) does no W1 on its own: the target may have served work since, and W1 restores the
copy over it. It says so and changes nothing (no end line); the owner runs `t3-golive status`, then `t3-golive
switch-guard --run <id> --lose-work-since <copy time>` (or `t3-golive back --way w1 --lose-work-since <copy
time>`), as `back` asks: a wrong time refuses. Starting the old build again (the run was stopped before its update)
needs no consent on any boot. Then `settle`.

### A target that is already live (#1656)

When `check` finds the live server already on the target (T3 was moved there outside the kit: an in-app update of
a build that did not hand it to the kit, or by hand), the switch stops, starts and copies nothing. If the newest
verified build in the journal is the target, there is nothing to do. Otherwise it checks the live target as its
own verify would, against what it can know without a stop: the boot service active, enabled and serving this home;
its main process (upstream's `__service-launcher`) and its server on the target (after an in-app update the
launcher stays on the old build until the service restarts: then it refuses and says to restart T3 at a quiet
point, e.g. with `t3-golive copy`); the service state naming it with nothing pending, no marker, no stray server,
HTTP answering; the build's report clean with no pending or unknown migration; its runtime byte for byte the
staged target archive; every `t3` launcher of the home on it; counts not below the newest `reportCounts` in the
journal. All hold: it journals a `verify` step of the target (`adopted: true`), so `status`, `back` and `settle`
expect that build as after a switch. Any fails: it refuses and records nothing. A target older than the newest
verified build is refused (that is `back`'s). No rehearsal is asked for: a rehearsal foretells a move, and this one
is done; its result is what is checked. The state question: run again, it says nothing to do; stopped half-way, the
step is throwaway (it only reads), so there is nothing to settle and the next switch checks again; on an older
kit's journal, the step is an ordinary `verify` with a version, which every reader already understands; with
nothing staged it refuses (it cannot tell the build). Prune never takes an adopting run as the run the live build
was switched from (it took no copy): the switch before it still counts.

`t3-golive copy` runs when the live T3 already runs the target ("nothing to do" is the switch's answer, not a
copy's). Its restart puts the main process on the target, and its `verify` records the build it restarted, as it
does for any live build. So when no golive run verified that target yet, the copy first asks the same checks as
the adopt above (all but the main process, which the restart puts right) and refuses, changing nothing, if one
fails. After it, `switch` says nothing to do. The same rule holds for a copy without `--target` on a machine that
follows releases, when the pin is behind the live build (see [the pin](#the-pin-targetversion)): it is judged as a
copy of a T3 that runs its target. `copy --target <version>` judges that build instead, and hands it to its unit.

### In-app updates go through the switch (`updateCommand`, `bin/t3-golive-update`, #1656)

On a golive-managed home every update is a switch. The fork server setting `updateCommand` (Settings → Fork,
Automatic updates, Advanced; person-only) names the program T3 hands its updates to, instead of installing them itself: the Update
button, a client's request and automatic updates alike. Set it to
`/usr/local/libexec/t3-golive/current/bin/t3-golive-update` (`t3-golive update-request` with no arguments). T3 runs
it with no arguments and `T3CODE_UPDATE_TARGET_VERSION` (the build asked for), `T3CODE_UPDATE_CURRENT_VERSION` and
`T3CODE_UPDATE_ORIGIN` (`manual`: a person, or `automatic`) set, and waits up to two minutes.

- **Following newer releases (`golive.releaseBaseUrl` set):** any newer exact version T3 asks for is accepted
  (not only the pin in `golive.targetVersion`). If that version is already staged and freshly rehearsed from the
  live build, `update-request` starts `t3-golive switch` detached (both: once every run is paused at the
  update barrier, with SSH clients accepted for manual requests). Each copy and switch checks the running build
  under its lock. When an upstream or older fork release has no barrier, a manual update skips the quiet wait and
  an automatic update needs `quietCommand`. Only an explicit `--owner-says-go` can override a busy or unreadable
  barrier. An automatic update runs
  with `--automatic`: when runs are still busy after `pauseWaitSeconds`, it lifts the barrier, waits until the calls it
  named end (T3 says so from its own events, `POST /api/fork/update-barrier/ended`; no timer, and nobody is paused
  meanwhile) and starts the switch again. A live build without that question: it refuses, naming them. Otherwise, once
  the release's `SHA256SUMS` at `releaseBaseUrl` lists this machine's archive (else it refuses, so T3 shows why), it
  starts `t3-golive rollout --here --target <version>` detached (exiting 0 to T3 at once), which holds
  `<stateDir>/rollout.lock` across the whole pipeline: downloads and checksum-verifies the release into `stageDir`
  (`t3-golive stage`), takes a cold copy if no complete copy of the live build exists yet, rehearses on a clone
  (`t3-golive rehearse`), and then runs the switch with verify and automatic W1 rollback. A concurrent automatic
  request while a rollout or switch is active is refused immediately. A manual request (`T3CODE_UPDATE_ORIGIN=manual`)
  takes over an active run that is **only waiting for a quiet point, or for a busy call to end** (signalling it atomically via
  `<stateDir>/quiet-wait.lock` + `quiet-wait.active`, waiting until it ends cleanly and releases its locks, and then
  starting the requested manual switch or rollout so one run at a time stays true); once an active run has moved past
  the quiet wait, the manual click is refused without disturbing it (`an update is already happening (...)`).
  An automatic request for a build whose switch went back here is refused, as `follow` does.
- **Pinned mode (`golive.releaseBaseUrl` unset):** refuses unless the asked build is `targetVersion`, `check`
  passes and the last rehearsal passed for the staged build from the live one; then starts `t3-golive switch`
  detached.

The switch runs the pre hooks, the copy, the rehearsed build's update, the verify and the post hooks, and restarts
T3 itself. A refusal exits 1 and its first line is what T3 shows, e.g. `golive: an update is already happening
(another golive run is active: switch (pid ..., since ...))` while a switch runs past its quiet wait (one run at a
time: the request never races or disturbs it). `check` refuses
while automatic updates are on and `updateCommand` is not this kit's `bin/t3-golive-update` (preferring the stable
`current` link); `status` fails then, and also when the live build knows `updateCommand` (its report has
`fork.settings.updateCommandSet`) and it is not the kit's. A build older than the setting cannot store it: `check`
and `status` say so in a note, and the first switch to a build that has it is a `t3-golive switch`.

### Following releases as they land (`t3-golive follow --target <tag>`)

The fork publishes a release on every push to main (`.github/workflows/fork-release.yml`). `follow` is what a wake
on "release published" runs, again on every wake until it exits 0: the caretaker's `onRelease` (its page) passes
the newest release's tag. It needs `golive.releaseBaseUrl`. **0:** that build or a newer one is live, or it
runs the same code as the live one (nothing started; the line says which). **75:** a rollout or another golive run
holds the lock, or this call started the move: `update-request` as an automatic update (`T3CODE_UPDATE_ORIGIN=automatic`),
so the rollout stages, copies, rehearses and switches once every run is paused (a live build without the update barrier:
at the quiet point, `quietCommand`), with the verify and W1. **1:** refused, its last line says why:
a run needs settling, or a switch to this build began here and did not end ok (it went back, or stopped). That build
is not tried again on its own; the next release is, or the owner runs `t3-golive rollout --target <version>`.

A release that changes nothing T3 runs (kits, docs, CI, tests) is skipped without a restart. The release's
`SHA256SUMS` lists its `runtime.sha256`, one hash of every file the server and its web files are built from, migrations
and lockfile included (`.github/scripts/fork-contracts-stamp.cjs`), and the build that runs holds its own in `client/`.
Equal means skipped. No stamp on either side, a stamp that says `none`, or sums that cannot be read: it restarts.
The stamp is always the running build's, never that of a skipped release, so after a way back it is the old build's,
and changes add up over skipped releases. Packages the archive installs without the lockfile are not in it: a newer
one of those comes with the next release that restarts.

#### Web files only, no restart (`lib/golive/webfiles.py`)

A release in which only the web app changed goes live beside the running server: no pause, no restart, no copy.
Each release also carries `client/server.sha256`, the hash above without the web app's own folders (`apps/web`, and the
files of `packages/client-runtime` the server bundle does not take in, as its source maps say). The rollout stages the
release as always. When its `server.sha256` and `contracts.sha256` are those of the build that **runs** (never those of
the version linked now), it copies the staged `client/`, checked file by file, to `runtime/versions/<version>/`, points
the link `runtime/web-live` at it in one step, and asks the running server for its page and `runtime.sha256`. Both must
be the new build's. If not, it removes the link, says why, and goes on with the normal switch. A stamp that is
missing or says `none`, on either side: the normal switch.

The button takes the same way, and so does `t3-golive rollout`; `t3-golive switch` always moves the whole build.
`check` and `status` name the live web version beside the server version. That folder holds web files only and no
`.install-complete`, so the server's own prune passes it by and the link still holds after a T3 restart. Staged-release
cleanup keeps the linked version. The folder linked before stays for pages still open; older ones go. A switch or a way
back removes a link that does not fit the server that runs then. To take web files back by hand, remove the link
`runtime/web-live` in the T3 home: the next page load gets the server's own (the next release that asks sets it again).

_It runs again:_ that version is live already, nothing to do. _Killed at any step:_ the link changes in one step and
the server ignores one that does not fit, so nothing needs settling, and the next run does it again. _An old link, one
to a version that is gone, or one set by hand:_ `check` and `status` say it is not in use, and the next web-only release
replaces it.

The state question. _A release lands while a golive run is going:_ the wake gets 75 and asks again; the newest tag
then is what it asks for, so a burst of releases is one move, to the newest. _golive stops half-way:_ in its copy or
switch, that run's guard puts T3 back as the journal says and the run needs settling, so `follow` refuses until the
owner settles; in staging or the rehearsal, nothing T3 reads changed and the next wake starts the rollout again. _Offline for days:_ the first
wake asks for the newest release only; the rollout rehearses the live build to that one, skipping the releases
between. _Run again:_ the live build answers 0. _Empty state:_ nothing to read but the journal and the live build.

## Backups and disk (`keepCopies`, `lib/golive/prune.py`)

Every `copy` and every `switch` writes a whole cold copy of `userdata/` into `backupDir` (a T3 home of 12-14 GB
makes copies of that size), and `rehearse` leaves its clone in `<backupDir>/t3-rehearsal/`. So that the disk does
not fill, a switch whose verify passed keeps the newest `keepCopies` (default 1) known-good copies and removes the
rest, as its last steps, after its post hooks (#1628). Nothing else removes a copy: `copy`, `back`, `rehearse`,
`settle` and a switch that failed, went back, was refused or was asked to stop (SIGINT, SIGTERM, SIGHUP) prune
nothing.

- **A copy** is a `t3-copy-*` or `t3-switch-*` folder with a whole manifest of this home, in the order `back`
  takes them (newest first). **Known good**: the journal run its manifest names made that folder and finished its
  copy steps (`copy`: cold-copy, read-back, manifest and its verify; `switch`: cold-copy, read-back and manifest).
  Only known-good copies are counted. Once `keepCopies` of them are counted, every older copy goes, known good or
  not, except these, which always stay: the copy the live server was last switched from (the newest verified switch's),
  and the copy `t3-golive back` names for W1 (the newest), and the copy the switch just made.
- **Never removed here**: a folder without a whole manifest (unfinished, or a manifest this kit cannot read), a copy
  of another home, a link, a folder on another disk than `backupDir` or with a mount point in it, the live home,
  and any other name in `backupDir`. They are not counted either.
- **Marked first**: a copy is renamed `.removing-<name>`, then removed. A `.removing-*` folder is no copy to `back`,
  `rehearse` or the count, even with its manifest still in it. `status` lists it; the next prune finishes it first.
- **`*.tar.zst` archives** (hand copies from before the kit) go once `keepCopies` known-good copies are counted, and
  only those older than the oldest of them (by file time). That is every `*.tar.zst` file right in `backupDir`,
  whatever its name: keep other archives elsewhere.
- **`t3-rehearsal/`** goes through rehearse's own guard and removal (its mark, no mount, no link, no server on it;
  the mark goes last). The next rehearsal makes it again.
- **Journal**: each removal is its own `prune` step: `{path, bytes, kind}` before, `removed` or `error` after.

| Situation                                                                                            | What happens                                                                                                                                                              |
| ---------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Runs again with nothing older than the kept copies                                                   | Nothing removed, no `prune` step                                                                                                                                          |
| Stopped half-way (killed, machine down) mid-removal                                                  | A `.removing-*` folder is left, never counted; the run needs `settle` as any stopped switch; the guard puts nothing back (verified); the next verified switch finishes it |
| A removal fails (permission, busy)                                                                   | Journalled (`error`) and said; the switch still ends ok; the folder is whole or `.removing-*`                                                                             |
| The journal cannot be written during the prune (a full disk)                                         | The prune stops and says so; the switch is verified and ends ok; what is left goes at the next verified switch                                                            |
| Old folders from older kits (a manifest whose run this journal does not hold, a journal moved aside) | Never counted; removed only when older than `keepCopies` known-good copies                                                                                                |
| An old copy whose copy run never verified                                                            | Never counted; removed only when older than the kept known-good copies                                                                                                    |
| `.tar.zst` archives                                                                                  | Kept until `keepCopies` known-good copies are counted, and while newer than the oldest of them                                                                            |
| Empty or missing `backupDir`                                                                         | Nothing to do                                                                                                                                                             |
| Fewer than `keepCopies` known-good copies                                                            | Nothing removed but `.removing-*` and `t3-rehearsal/`                                                                                                                     |
| `keepCopies` missing, or 0, negative, a fraction, text                                               | Missing: 1. Out of range or the wrong type: every command refuses with the machine file named                                                                             |
| A restore stopped half-way (its record names a copy)                                                 | Nothing removed                                                                                                                                                           |
| The journal or the mount list cannot be read                                                         | Nothing removed                                                                                                                                                           |

Kept files of restores (`*.golive-aside-*` in `userdata/`), incomplete copy folders and kept runtimes are never
removed by the kit: `status` lists them, and a refusal for free disk names them, for the owner to remove by hand.

### Staged releases (`golive.keepStaged`)

Cleanup is off when the key is absent. Run `t3-golive stage-plan --keep 2` to see which paths would go with
two extra releases kept. It prints each path's file bytes and a total. Actual space freed can differ on a
compressed or shared filesystem. The preview uses the current backups and live version. Add `--target VERSION`
to protect an upcoming target too. Without `--keep` it uses the machine setting. It writes no files.

To opt in, install the updated kit first, then set `"keepStaged": 2` in the machine file's `golive` section.
Any whole number at least zero is valid. Zero keeps only the protected releases. Remove the key to turn it off.

Only a verified switch that took a copy runs this cleanup, after the post hooks and backup cleanup, and a web-only
release once it is live. It protects the live version, the version whose web files are live, the machine pin, the
requested target, the version switched from and each remaining backup's version (W1). It also keeps their upstream base nightlies (W2) and every stable release (W3). Of the remaining
pairs it keeps the newest `keepStaged` by version order. Each pair is a version folder containing `t3` and
the matching archive for this platform. An empty or missing stage needs no work. Unknown names, old unpaired
files, checksum lists, links and mount points stay in place. This setting never removes kept runtimes.

The switch takes the stage lock without waiting. If staging is busy, cleanup waits for the next verified switch.
Each folder and archive has its own journal step and moves to `.removing-<name>` before deletion. After an
interruption, settle the switch if needed. The next verified switch checks the protections again and finishes
pending removals first. A cleanup error leaves verification intact. Running again with the same releases and
settings has nothing further to remove.

## The gap: T3 stopped while a desktop app is connected (`lib/golive/handoff.py`)

A T3 desktop app connected over SSH runs upstream's launch script (`packages/ssh/src/tunnel.ts`) on the machine as
soon as its server goes away. The script starts its own `t3 serve` on the home unless upstream's update marker
`runtime/desktop-update-in-progress` is valid (it waits, at most 60 s per launch) or the home is owned (a launcher
holds `runtime/service-serving.lock`, or a server holds `userdata/server-owner.sqlite`). Before this, every stop the
kit made left both untrue for a moment, and a server of the old build could take the home between the stop and the
start: the new launcher then idled and verify waited for minutes.

- **Root cause, the marker.** Before every stop (copy, switch, W1 and its restore, W2/W3, the guard's start), the kit
  writes upstream's marker exactly as `DesktopUpdateMarker.publish` does (the path, `{"startedAt","expiresAt"}` in
  ms, 60 s lifetime, `<marker>.tmp` renamed into place; `startedAt` one second back, as upstream's reader drops
  a marker that started after its own now and a wall clock can step back), and writes it again every 15 s. It
  removes the marker only after the new server is verified serving (the `marker` fact of the verify step:
  `removed`, `gone`, or `left: ...` when a newer marker, such as upstream's own update's, is there). A run that
  dies stops renewing: the marker runs out by itself within 60 s. The format is the same in every build that reads
  it (0.1.10 on; 0.1.9 has none).
- **Root cause, the owner lock.** The owner lock the kit takes after the stop is kept until the new launcher holds
  its serving lock (builds from `0.1.10-nightly.20261114.4695` on take it before they start their server), so the
  home is owned the whole way; after 20 s without one the kit lets go anyway. "Holds" means the boot service's
  main process (upstream's launcher, the only process that keeps that lock) is among the lock's holders in
  `/proc/locks`: an SSH launch waiting for the home probes the same lock for a moment, from a process of its own,
  and the kit must not take that probe for the launcher (it would free the home in the middle of `t3 update`). A
  rule of "held on every poll for 100 ms" could not tell frequent probes from the launcher when load stretched the
  polls (#546). For an older build the kit lets go just before the start, as before (its server would meet the
  kit's lock and idle). The kit lets go at its first look (every 20 ms) after the launcher's claim, well inside
  the 250 ms its server waits for the owner lock (#534). The look is a read of `/proc/locks`, and of the main
  process's own `/proc/<pid>/fdinfo` when it is not listed there (the kernel hands `/proc/locks` out a page at a
  time, so a lock held all along can be left out when another one goes away meanwhile), and nothing else:
  the service (`systemctl show`, the adapter's usual timeout) is read by a thread of its own, about once a second
  while it does not run, at once when a look finds the serving lock held, and no more once it runs: its MainPID
  is kept while that process lives (#550, #580). A slow `systemctl` delays only the answer it brings, never a
  look; but when the read that sees the unit run comes only after the claim (the usual order: the read before the
  start saw it inactive), a `systemctl` that takes 2-3 s makes the handover that late (`handoverLate`). The 20 s
  fallback is not harmless: the new server gives up after its 250 ms, its launcher idles, and T3
  is down for about a minute (a pending update trial can lose its database backup). So before every stop that
  may start a build that takes the serving lock (copy, switch, W1), the kit checks that it could tell the
  launcher: where the running build takes the lock, its launcher must show now as the lock's holder under the
  service's MainPID, the very look the handover makes; where it runs an older build, the kit must see a lock of
  its own under its own pid. Where it cannot (`/proc/locks` unreadable, a `/proc` of another pid namespace, a
  launcher that is not the service's main process or takes another kind of lock), the run refuses at plan time,
  before its guard, hooks or any other change (`...; nothing was changed`), and checks again as the last look
  before the stop (`...; T3 was not stopped`) (#550, #580). Another process holding the serving lock may be an SSH
  launch's probe: the check looks once more 0.3 s later before it refuses. Nobody holding it is not enough to
  refuse (upstream's launcher serves on without it when its 250 ms claim gave up, and the next one claims it
  again), nor to go on: since Linux 4.12 `/proc/locks` leaves out the locks of processes outside the pid namespace
  of that `/proc`, so a kit in a container with a `/proc` of its own sees nobody holding it while the launcher
  does. So then the service's main process must be in this `/proc` and in `t3code.service` (its
  `/proc/<pid>/cgroup`), and the kit must see its own lock. The copy and the switch count the build an update
  caught at the stop may start as one that takes the lock, so on such a host they refuse even while an older
  build runs. A W1 rerun behind its own stop (T3 is down already) goes on and says that T3 may take about a
  minute to come up and that a pending trial's database backup may be lost. Where T3 runs and the check refuses,
  W1 names the way out: stop T3 by hand, then at once run the same W1 (a restart would start the build W1 leaves
  again; until the rerun, T3 is stopped with no marker and no owner lock). Where the service cannot be read, W1
  refuses and says to run it again once `systemctl` works (a stop by hand would fail too).
  The verify step
  journals how the lock was let go (`handover`: `launcher`, `timeout`, `start failed`, `before the start ...`),
  for `launcher` the measured delay (`handoverMs`: at most this many ms from the claim to the let-go; with
  `handoverLate` when it reached 250 ms, so a server that idled on a very busy host is named), and any marker
  renewal that failed (`renewFailed`).
- **Root cause, a run that ends with T3 stopped (#530).** A W1 (and a switch) may end, fail or be killed with T3
  stopped on purpose (the home may be half-restored). A lock held by the run's own process would be gone with it,
  and the next SSH launch would start a server on that home. So right after the stop the kit starts a holder, a
  transient unit of its own (`t3-golive-hold-<hash of the home>`, running `t3-golive hold --home <home>`), that
  takes the owner lock and keeps it until it is stopped; the run adopts it as its own lock. Every start the kit makes
  goes through the same handover, so the launcher gets the home from the holder. It goes only to a launcher that
  holds its serving lock, or once the service runs: a failed start, a start that returns without T3 running (`t3
  update` exits non-zero or times out, a build that never comes up), a failure before the start, or a kill leaves
  the holder holding. The next run of the same `back` takes the holder over (no free moment, never a second one:
  there is one unit name per home); a resumed verify stops one that is still there once the service runs T3.
  `status` and `check` name the holder (do not start T3 by hand while it holds: its server would idle); `settle`
  stops it (the owner says the home is right). It is found by its live process in `/proc/locks`, never by a file,
  so nothing stale outlives it. Where `/proc/locks` cannot be read (the kit could never find the holder again) or
  no transient unit can be started, the run holds the lock itself, as before, and the stop step says so (`holder:
  null`, `holderError`); `status` and `check` name an active holder unit they cannot see there. A copy needs none:
  its guard starts T3 again as soon as the copy run dies.
- **Known gap: a reboot ends the holder.** The service stays disabled, so nothing starts T3 at boot, but a T3
  desktop app connected over SSH that reconnects after the reboot finds the home free and may start its own server
  on it while it may be half-restored. A holder that outlives a reboot would be an enabled unit on disk, state that
  can outlive its reason (what finding the holder by its live process avoids), so the kit keeps the gap and says
  it: `status` then fails `home holder` (none, but a run that stopped and disabled T3 has not ended ok) and says to
  quit or disconnect that app until the same `back` ends ok.
- **Backstop, a foreign server.** An SSH client older than 0.1.10 reads neither, and a server started by hand
  ignores both. When the runtime record names a live process that the boot service did not start and that itself
  holds `userdata/server-owner.sqlite` (a stale record whose pid was reused holds nothing and is never named), for
  10 s, verify stops at once and names it; W1, W2 and W3 refuse before they change anything. The remedy always
  begins with quitting or disconnecting the T3 desktop app connected over SSH (an old one starts the next server
  within a second of the kill), then `kill <pid>`, then, by where T3 stands:
  - T3 is enabled and no way back holds it stopped: `systemctl --user restart t3code.service`, then
    `t3-golive status` (or the refused back again);
  - a way back stopped T3 and has not ended ok (the journal says so, or the service is disabled): the same
    `t3-golive back` again, and never start the service (the home may be half-restored);
  - the switch's verify: its W1 refuses as well (it restores nothing under a server it cannot stop), so nothing is
    put back. The target is installed, its service waits for the home, never verified, and the copy is kept. The
    switch says so, and the remedy ends with `t3-golive back --way w1 --lose-work-since <the copy's time>`.

- **The switch and copy stop strays.** From the stop until the verify (switch) or the restart (copy), a watch
  looks every 0.5 s for a `serve` on this home of this user outside the boot service's cgroup (and outside the
  run's own unit), by cgroup, never by build name. It stops them together (SIGTERM, SIGKILL after 5 s; by pidfd,
  so a reused pid is never signalled; without pidfd it signals nothing), logs each to the unit log at once,
  journals it as a `stray-stopped` step between two steps and goes on. The run goes back the normal way (W1, or
  a restart of the old build before the update) with the reason when strays came up 3 times, when one could not
  be stopped, or when one ran after the copy began and before the home was the target's (switch: from the copy
  to the update; copy: during the copy and its read-back), as the copy may miss what it wrote (one that exited by
  itself counts too). A guard that puts T3 back after a killed run runs a watch of its own while it does. Outside
  these windows the kit never stops a server it did not start.

## Failure table

The state question for every row: what happens when this runs again, stops half-way, or meets existing, old or
empty state?

| Situation                                                                                           | What happens                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| --------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Runs again while one runs                                                                           | `journal.Busy` (flock); the running one is named only if its pid is alive                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| Runs again after a good copy                                                                        | A new folder `t3-copy-<time>-<version>`; never over an old one (refused before T3 stops if the name exists)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| Runs again after a failed or killed copy                                                            | Refused (`Unfinished`) until `t3-golive settle`; `check` names where it stopped                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| Killed during the quiet wait (before the first step)                                                | Nothing changed; no settling needed; `check` only notes it and the next copy runs                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| Killed during the pre-copy (T3 runs)                                                                | T3 was never stopped. The copy folder has no manifest, so it is never used; `status` names it as an incomplete copy, and the next `copy` or `switch` removes it first (step `drop-pre-copy`: the journal names it as that run's pre-copy). No settling needed (only throwaway steps were started)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| Refused or failed after the pre-copy, before the copy at the stop                                   | The run removes its own pre-copy (step `drop-pre-copy`) and ends as it would have (refused: nothing to settle, even when the removal fails). If the removal fails, the message says so and the next run removes it. After a stop, only once T3 runs again, verified (`copy`; a `switch` keeps it from the stop on): no home-sized delete while T3 may be down                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| Killed before T3 stops (guard up, hooks maybe run)                                                  | No end in the journal. T3 was never stopped; the guard runs the post hooks if the pre hooks ran                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| Killed while T3 is stopped (mid-copy, before the manifest)                                          | The guard starts T3 again and runs the post hooks. The copy folder has no manifest, so it is never used; later copies name it. The next run asks for `settle`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| Killed during the restart                                                                           | The copy is whole (manifest written). The guard starts T3 if it is not active and runs the post hooks. The next run asks for `settle`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| SIGTERM (e.g. `systemctl stop` of the run's unit)                                                   | Same as a kill: the guard puts T3 back                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| Power loss                                                                                          | No guard after boot. The enabled service starts T3 at boot; the post hooks never run (jobs stay paused until the owner looks); the journal asks for `settle`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| Guard does not come up (no "waiting" line within 30 s)                                              | Refused before the pre hooks; T3 never stopped; nothing to settle. The message names `journalctl --user -u <guard unit>` and `<stateDir>/guard.log`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| Guard died before the last check                                                                    | Post hooks run; refused; T3 never stopped; the message says where to look                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| Guard dies after the last check (or during the copy)                                                | A known gap, not closed: T3 stops without a guard. The run itself still starts T3 again; only if the run is killed too does T3 stay down until the next boot or a manual `systemctl --user start t3code.service`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| Auto-updater moved T3 during the wait or the pre hooks                                              | Refused (post hooks run if the pre hooks ran); nothing copied, so no copy is labelled with the old version                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| Update lands between the last look and the stop                                                     | No copy taken. T3 is started again on the build the service now starts (no wait for the old one); the run says which build runs, ends "failed" and needs settling                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| ... the update was in its trial when T3 stopped                                                     | Stopping T3 interrupts upstream's update. A stop during its trial: the launcher starts the trial again on the next start. A stop during its rollback: the launcher records `rollback-interrupted` and deals with it on the next start. The copy refuses while an update is pending, so this needs the update to begin in that same gap                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| A crash restarted T3 on the same build before the stop                                              | The copy is taken: the build, and so the label, is the same                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| Error during copy or read-back (disk full, hash differs, too long)                                  | T3 is started again and verified, post hooks run, no manifest, the run ends "failed" and needs settling. If the restart fails too, the first error is raised and the later one is kept as a note (also in the journal end line)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| Journal disk full at the restart                                                                    | T3 is started before its journal line is written, so it still runs; the run ends with the error and needs settling. The `stateDir` disk must keep the floor free before the run starts                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| Disk filled during the quiet wait                                                                   | Free space is checked again after the wait; refused, nothing changed. The refusal names incomplete copy folders and kept files that could be removed                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| Not every run paused within `pauseWaitSeconds`, or (no barrier) not quiet within `quietWaitSeconds` | Refused and the busy runs named; the barrier is lifted, nothing changed, nothing to settle                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| Killed with the barrier up, before the stop                                                         | The guard lifts it; every run goes on where it was; nothing to settle                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| Killed with the barrier up, after the stop                                                          | The guard starts T3 again (or goes back), then lifts it; each stopped run is continued                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| The lift fails (T3 does not answer for 60 s)                                                        | The run ends "failed" and says so; the guard tries again; else the barrier lifts itself after 2 h                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| Old state: an earlier run's barrier still up                                                        | Lifted and raised again by the new run. Another program's barrier: refused, and left up                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| Pre hook fails, or busy again after the pre hooks                                                   | Post hooks run; refused; T3 never stopped; nothing to settle                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| ... and then a post hook fails                                                                      | Ends "failed" and needs settling (jobs may still be paused)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| A server still owns the home after the stop                                                         | Gives up after the stop wait, copies nothing, starts T3, ends "failed"                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| No quiet command set, and the live T3 has no update barrier                                         | Refused unless `--owner-says-go`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| Empty home (no database, nothing ran)                                                               | `check` says nothing to do, so copy refuses (nothing to protect)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| A folder in the home cannot be read                                                                 | Refused before anything changes                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| Old state: copy folder with no manifest, or files that differ from it                               | `read_manifest`/`verify_copy`/`restore` raise `Incomplete`; never used, never deleted; each copy names those with no manifest                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| Old state: a copy of another home or another live version                                           | `read_manifest`/`plan_restore`/`restore` raise `WrongCopy`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| Old state: stale `-shm`, logs, runtime record, a restore's temp files or kept files                 | Left out of the copy and of its free-space need                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| Restore stops half-way (at any copy, link, unlink or rename)                                        | The home holds the old or the new database, with its own WAL or none; never a WAL without its database or with the other database. Every old file is kept as an independent copy. The failed step needs `settle`; running it again removes the temp files and finishes from the untouched copy (tested at every stop point, also on a real WAL-mode SQLite database)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| ... and T3 starts before anyone looks                                                               | The caller must prevent it (see above). If it happens anyway, T3 opens the old database file or the copy's without its WAL, and its writes change only the home: the kept files stay the old home (tested at every stop point)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| ... and the restore runs again                                                                      | Before anything leaves the home, the home is still the old home: the rerun keeps it again. After that, the record names the old home: the rerun reports that set as `movedAside`, keeps only changed home files (`alsoKept`, so a T3's writes are not lost; the record is rewritten to name them, so a third run still does), and never names the half-way home as the old one (tested at every stop point, and the stop between the WAL removal and the database rename). Free disk counts only the files the rerun keeps, so a rerun fits where the first run fit                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| ... record of the stopped restore cannot be read                                                    | The restore refuses before any data changes; the owner looks at the kept files, puts the home right and removes the record                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| ... all kept files put back by hand, record left                                                    | Moved back (a kept `-shm` need not go back): the record is replaced; the home is kept as the old home (`staleRecord`; `staleKept` names that record's kept files still on disk, such as what earlier reruns kept). Copied back (the kept files still there, the home holding their bytes): the same state as a restore stopped right after keeping them; the record stays and a rerun keeps nothing again                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| ... kept files put back only in part                                                                | Refused before any data changes, by `plan_restore` too: the message names the kept files gone and those not back in the home, and a kept file deleted by mistake: gone from both its kept name and the home, or gone while the home's file of that name holds the copy's bytes (a `-shm` may go). When a copy the record names cannot be read (pruned), or for a kept `-wal` the copy's `-wal` is gone or no longer matches its manifest, and the home's file is not the kept bytes, moved back and deleted cannot be told apart: refused too. A kept `-wal` gone while the home's `-wal` is not the kept bytes but begins with a copy's WAL header (a T3 appended): moved back (the row above) when it begins, up to a whole frame, with exactly the kept bytes and those are not a copy's `-wal`'s too; else refused too, with both readings, how to compare on scratch copies, and if still unsure: move the `-wal` out (never delete), then remove the record. Finish putting them back, or remove the record once the home is right |
| ... put back in full, a half-way `-wal`/`-journal`/`-shm` left                                      | All kept files back (moved or copied), but the home still holds a `-wal`, `-journal` or `-shm` the old home did not have: refused before any data changes, by `plan_restore` and by `copy` too, naming each file and whose it is. The copy's (its manifest SHA256), or the copy's with a T3's commits after it (it has the copy's WAL header): move it out, do NOT remove the record, run the restore again. Any other cannot be told (a T3 on the put-back home, or one on the half-way home whose WAL started over): both readings, and how to tell them apart on scratch copies, the copy folder not needed; if still unsure, move it out (never delete), keep the record, run the restore again. The record is then stale if moved back, and live if copied back. A `-shm` with no `-wal` beside it: always safe to remove                                                                                                                                                                                                           |
| ... killed after the record is removed, before the step ends                                        | No record, and the home is exactly the copy's: the rerun keeps nothing (`alreadyRestored`), so the restored data is never named as the old home. The old home is the first run's kept set (`kept_files` lists it)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| A copy while a restore record is there                                                              | Refused before T3 stops: the home is half-way. If the kept files are back, remove the record (first any `-wal`/`-journal` of the copy beside the old database: the refusal names them, as a restore run would); otherwise run the restore again                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `check` while T3 is stopping, stopped, or marked for a restart or update                            | The report is not run (it would keep SQLite from tidying the WAL at the stop); check refuses with the other reasons                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| T3 stops, restarts or begins an update while `check`'s report reads                                 | The live server is read again after the report: changed, so the answer is not used and check refuses ("T3 steady during the report"); run it again once T3 runs. Inside `copy` the report has ended before the stop step, and none runs until T3 is started again                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| Database is a link (upstream allows a linked database)                                              | Refused before T3 stops: a copy takes files only and would hold the link, not the database                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| Kept files pile up (one set per restore, each as big as the database)                               | Never copied, never removed by the kit. Each copy names and counts them; a refusal for free disk names them (a restore's refusal lists the ones the record of a stopped restore names apart, as files that must stay)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `copy --here` from a T3 terminal                                                                    | Refused: stopping T3 would kill it half-way                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| A desktop app's SSH launch while T3 is stopped (the gap)                                            | It waits: the kit's marker is valid from before the stop until the new server is verified, and the kit holds the owner lock until the service's main process (the new launcher) holds its serving lock (an SSH launch's own probe of that lock, from another process, is not the launcher). No server of the old build takes the home (`tests/gap.test.py`, failing before the fix)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| ... the marker cannot be written                                                                    | Refused before T3 stops, and for W1 before it says it stops T3 (`the update marker ... cannot be written; T3 was not stopped`; W2/W3: `... not restarted`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| ... the run is killed with T3 stopped                                                               | Nothing renews the marker: it runs out within 60 s. A dead copy holds no lock (its guard starts T3 at once). A W1 or switch that stopped T3 leaves the kit's holder (above): the home stays owned and launches keep waiting until the same `back` (or the switch guard) hands it to T3, `settle` stops it, or the machine reboots. A rerun is refused (`Unfinished`) as for any killed run; a W1's own rerun follows it and takes the holder over                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| ... a newer marker (upstream's own update) is there at the end                                      | Left alone: the kit removes only the bytes it wrote last (`marker: left: ...` in the verify step)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| ... the target build takes no serving lock (an older build)                                         | Older than `0.1.10-nightly.20261114.4695`: the kit lets go of the owner lock just before the start, as before; the marker still holds fresh launches                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| ... the kit cannot tell the launcher by its locks                                                   | Refused at plan time, before the guard, the hooks or any change (`...; nothing was changed`), and again as the last look before the stop (`...; T3 was not stopped`), no marker written: the kit could not tell the new launcher, would keep the owner lock 20 s after the start, and the new server would give up after 250 ms (T3 down about a minute). Where the running build takes the serving lock, its launcher must show as the holder now (it catches a `/proc` of another pid namespace, a launcher that is not the service's main process, another kind of lock); when nobody holds it (a claim that gave up), the service's main process must be in this `/proc` and in `t3code.service`, and the kit must see its own lock (a container's own `/proc` leaves the launcher's lock out); for an older build, the kit must see its own lock. W1's refusal names the way out: stop T3 by hand, then at once run the same W1 (`tests/gap.test.py`, #550, #580)                                                                   |
| ... an older build runs on such a host                                                              | The copy and the switch refuse too: an update caught at the stop may start a build that takes the lock. W1 to an older build goes on (`tests/gap.test.py`, #580)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| ... a W1 rerun behind its own stop on such a host                                                   | It goes on (T3 is stopped already: refusing would not bring it back) and says that T3 may take about a minute to come up and that a pending trial's database backup may be lost (`tests/gap.test.py` W1Gap, #580)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| ... an SSH client older than 0.1.10, or a server started by hand, takes the home                    | Backstop: verify stops within about 10 s and names the server (pid, command) and the remedy. The copy reports T3 did not come back. The switch's W1 refuses too, so nothing is put back: the switch ends failed, says that the target waits for the home unverified, and ends the remedy with `t3-golive back --way w1 --lose-work-since <time>` (`tests/gap.test.py` SwitchBackstop); the kit never stops it                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| W1, W2 or W3 while a server the boot service did not start serves the home                          | Refused before anything changes (`...; nothing was changed`). Behind a way back that stopped T3 (or with the service disabled) the remedy is: quit the desktop app, `kill <pid>`, the same back again, never start the service                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| A stray `serve` on the home comes up while a switch or copy has T3 stopped                          | Stopped (SIGTERM, SIGKILL after 5 s), logged to the unit log at once, journalled as a `stray-stopped` step; the run goes on (`tests/switch.test.py`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| ... it comes back 3 times, cannot be stopped, or ran after the copy began and before the update     | The run goes back the normal way with the reason (before the update: the old build started again; after: W1). The copy may miss what such a stray wrote, so the copy run fails too                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| Runs again after a stray was stopped                                                                | `check` refuses any stray still there; the new run's watch counts from zero; the earlier stops stay in the earlier run's journal                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| Killed, or power loss, between a stray's stop and the verify                                        | As any kill after the stop: the guard puts T3 back as the journal says, with a stray watch of its own. A stop not yet journalled is only in the run's unit log                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| Desktop SSH clients hold connections to the T3 port at `check`                                      | Refused (pids and user, never addresses) unless `--ssh-clients-ok`, then a note; the run's watch stops what they start                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `settle` on a journal an older kit settled without a verified build, T3 taken forward by hand       | The next `settle --reason` checks T3 runs that run's target as verify would and adds one settle line with `verified`; again: nothing to settle. Empty journal: nothing recorded                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |

## `t3-golive rehearse [--copy <folder>] [--port <p>] [--json]`

Tries the target build on a **clone** of a finished copy (the newest `t3-copy-*` in `backupDir`, or `--copy`), in
its own T3 home (`<backupDir>/t3-rehearsal/home`) and port. It never stops, starts or writes the live home and
needs no boot service; it runs in the calling process, on Linux only, with Python 3.11 or newer (older: refused
before any step). Every `t3` it runs gets an empty `HOME`, `PATH=/usr/bin:/bin`
and nothing else from the environment, and dies with the run (`PR_SET_PDEATHSIG`).

- **R0, before any step** (refused, nothing changed): the copy has a finished manifest, reads back against it, is
  of this home, and was taken under the build the live service state names now (else "take a new copy"); the target
  is newer; the old build (`<home>/runtime/versions/<copy's version>/t3`) is there; the staged release checks out
  and its `serve --help` has `--hold-work`; the rehearsal folder is apart from the live home (real paths and file
  ids of the home and of its `userdata`, both ways, so a link or a bind path is caught; and by the mount list: a
  bind mount of any folder inside the live home, at the backups folder say, keeps the device and gives no id the
  kit compares, but its mountinfo line names the folder it came from, so the folder the rehearsal folder is on its
  filesystem must be apart from each folder of the live data: the home, where its `userdata` really is (a link
  elsewhere, or its own partition), where each link in `userdata` leads (any depth, also in the folders the copy
  or the clone skips (`logs/`, `secrets/`); a link whose target cannot be looked at, a loop, a link through a file or
  into a folder the kit may not read, is refused by name; a folder the live T3 removes, or replaces with a file,
  during any of the three walks is left out, as in the copy's live walk, and so is a link it removes while the kit
  resolves it (each walk is a snapshot: T3 makes and removes temp folders and scratch links all the time); a folder
  it replaces with a link is taken as that link; a gone or replaced `userdata` itself refuses with "run again"; the live T3 reads and writes there, so the rehearsal folder may neither be inside such a target nor hold one, a dangling one
  too, by real path and file id as well), and every mount at or under any of these; the mount that holds a path is
  the one on top, found by the mount tree (mount id and parent id), not by the list's order, which a moved mount or one placed
  beneath another does not keep: from the one mount above the path with no parent listed, into the child above the
  path with the shortest mount point, until none; where the tree cannot tell (a parent missing, a cycle, two
  mounts on one point with one parent) the run is refused); an old one is a real folder (no link) that bears the kit's
  mark `.golive-rehearsal` (or is empty), with no folder in it that is the live home or on another device, no mount
  point at or under it in the system's mount list (`/proc/self/mountinfo`: a bind mount of the same filesystem keeps
  its device id), and no link to another home's ownership lock; no server holds it; the copy is not inside it (nor
  a link into it); the port is free and is neither the live port nor 3773; `backupDir` holds the clone, the
  migration writes, a restore as plain copies and the floor (with reflinks: the starting reserve plus the floor, see [Disk space with reflinks](#disk-space-with-reflinks)); the copy's `settings.json` and database (with its `-wal` and `-journal`) are not links out of the copy
  (below). Where the mount list cannot be read or is empty (any OS but Linux, no `/proc`), every run is refused before
  any step: rehearse cannot run on that system at all (it cannot tell a bind mount), and removing an old rehearsal
  folder by hand does not change that. Where reading it failed this time (too many open files, say), the refusal
  names the error: run again. **R0 on the clone**: the clone leaves out
  `secrets/`, the live machine's process records (`device/`, `relay-clients/`) and T3's list of git worktree metadata
  still to remove (`storage-cleanup-leftovers.json`: the server would retry those removals in the real repositories,
  where a newer worktree may have the name by now), with what a copy never holds
  (`server-runtime.json`, the ownership lock); it reads back against the manifest and is checked to hold none of
  those: a runtime record would point the CLI at the LIVE server; it holds no link (any depth) that leads out of it
  (the message says when one leads into the live home); and it is apart from the live data as above (if not, the
  run fails: only the rehearsal folder was redone, any previous one removed and the clone made; nothing ran on it).
- **Links in the copy**: a copy keeps links as links, with their targets. The clone leaves out each link that
  leads out of its own tree: an absolute target (in a clone it still names the live place), a `..` above
  `userdata`, a link through such a link (`a -> b`, `b -> /x`; a `..` after a link applies to where that link
  leads), a loop, a dangling link out (the clone's server could make it). Links that stay inside (dangling ones too)
  are kept. The copy decides this on its own plan, before it makes anything, so a link added to the copy after R0 is
  left out as well. Each one left out is printed, journalled with the clone step and in the result (`leftOut`,
  which also names, as a bare path, any socket or fifo found in the copy: the copy holds none it made). They
  are left out, not refused, because upstream T3 makes such links itself (its speech models can be absolute links
  to model files elsewhere, in `userdata/speech/models`); refusing them would block a normal home. `settings.json`
  and the database (its `-wal` and `-journal` too: one left out would rehearse an older database) are refused in R0
  instead when they are links out of the copy (upstream allows a linked
  `settings.json` and writes through it): the rehearsal reads and checks them, and the copy holds only the link;
  make it a file in the live home and take a new copy.
- **The clone step** runs the old-folder guard again right before it removes anything (a mount or a swap since R0
  is caught), then removes the old folder with its mark last: it opens the folder without following a link, checks
  it is the one the guard checked (device and inode), and removes its contents through that handle, so a swap of the
  path after the check removes nothing of what is there now.
- **Limits of these checks**: filesystems are told apart only by the mount list's device number, so the same files
  reached through a second mount of their own (NFS mounted twice, a FUSE or bindfs view, a Windows drive mounted
  twice on WSL) are not caught: keep `backupDir` off any such second view of the live home. Only the kit's own mount
  view is read: a live service with its own mount namespace (systemd `BindPaths=`, say) can see the live data at a
  path the kit does not know, and the mount-list check does not see it. Links in the live `userdata` are walked at
  every depth, but not inside a folder a link leads to (`attachments -> /other`, then a link in `/other`): keep
  `backupDir` apart from those too. Each run walks the live `userdata` three times (R0, the clone step's guard, R0 on
  the clone), which takes a while on a large `attachments/`. The copy's plan reads link targets by name, case
  sensitive: on a folder that ignores case (ext4 casefold, or ntfs3 on Linux; vfat holds no links),
  `x -> SUB/D/../..` with `sub/d -> ..` is kept in the clone though it leads out; R0 on the clone reads each link
  from the disk, as the kernel resolves it there, and fails the run before anything runs on the clone (tested by
  simulation only). The guard takes the old folder's identity first and then checks by path: a swap still there at
  its end is refused, a swap away and back
  during it (a same-user process racing the kit) is not. A mount made inside the old folder after the guard (root
  only) is not checked by the removal, and the last `rmdir` goes by path (it only ever removes an empty folder).
- **R1**: `__service-preflight` of the old build and of the fork build on the clone: both `ready`. The fork build's
  read-only report of the clone is the "before" report.
- **Features off** (step `features-off`, fork #529): with a fork feature on (`waitFor`, `handoff`, ...) the R3
  server could act on the clone: deliver waits or send messages. Each feature the before report says is on gets its
  off value (`FEATURE_OFF` in `rehearse.py`) written into the clone's `settings.json`, where it is on: the server's
  value (a thread's entry is in it) or a project override's. A missing key reads as its default, which is on for
  some features (`agentSlots`, `waitFor`, `usagePacingGate`, `reviewRules`, `activityProbe`), so the value is
  written out, added where the file has none, and the file is made when the copy has none. Never the home's or the
  copy's; the restore in R5 puts the copy's back. A report again must say all off, and becomes the before report: a
  feature the kit has no off value for stops the run there. The facts (and the result's `featuresOff`) name the
  features (`featuresOn`), where they were on (`where`) and what got its off value (`switchedOff`: `key` or
  `project:<id>/key`; an older kit deleted the keys and said `removed`). So a rehearsal never runs the target with the
  features that go live (`waitFor` on against the migrated database, say): a passed rehearsal says nothing about them,
  and the switch's verify on the live home is the first run with them on.

  **Always off** (`ALWAYS_OFF`, the fact `alwaysOff`): `--hold-work` does not hold everything, and the clone's database
  names the live worktrees. So every clone's `settings.json` also gets these values, with no feature on too, for the
  server and in each project override that has the key:

  - `assistant`: its keeper would make a project and a thread in the clone, and R4 would refuse.
  - `handoff`, `roles` included: the report counts only `mode` and `threads`, and a role thread's `command` source runs
    in the real project folder.
  - `defaultProjectScripts: []` with `projectSettingsFolded: true`: no project has a script, wherever it was set (the
    database, the default, an override, the older override), so no "run on settle" script runs. Switching automatic
    settling off (`sidebarAutoSettleAfterDays`, `sidebarAutoSettleOnMerge`, written too) is not enough: T3 still runs
    the scripts queued at the last stop, and still settles finished delegated threads. No database is read for this.
  - `worktreeCleanup` and `storageCleanup`: the sweep at start would remove worktrees, live ones too when the home has
    its own `worktreesDirectory`.

  A value the machine's policy locks (`/etc/t3code/policy.json`) wins over `settings.json`. The run stops here when it
  locks a script with `runOnSettle`, `projectSettingsFolded` to anything but `true` (the settle scripts in the
  database would count again), a worktree cleanup rule, or a handoff with a `command` that `roles` leaves on, and
  when it cannot be read. The run also stops when the target cannot read the clone's `settings.json`, before the write
  (an off value could hide the bad one) and after it (the server would use its defaults).

  **Moved paths** (`_move_paths`, the fact `movedPaths`: the places, not the paths): the server makes, links and signs
  in to each provider's home at its start, also of a provider that is off, and its `HOME` is a temporary one. With the
  live `shadowHomePath` left in, it linked that live account folder to its own `HOME`, gone after the run. So every
  absolute path in the clone's `settings.json`, whatever the setting, goes under `<backupDir>/t3-rehearsal/outside/`
  (`/a/b` -> `.../outside/a/b`; a `..` becomes `_up_`): provider homes and programs, their environment, commands,
  `worktreesDirectory`. The folder starts empty, so nothing there is signed in, and the next run removes it. `~/` paths
  stay (they lead into the temporary `HOME`), and so do URLs with a host. The run stops before any server when the live
  home is still named in a form the kit cannot move, when a space in `backupDir` would split a moved path in a command
  line, or when the machine's policy names an absolute path. So a rehearsal says nothing about the providers.

  **Not switched off**, as no setting does it: at start T3 deletes the checkpoint refs (`refs/t3/...`) of threads the
  copy has as deleted, in the real repositories. The live T3 does the same at its own start and every hour.

- **R2**: `<fork t3> auth session list --json --base-dir <clone>`, with no server: a read-only command whose
  database layer migrates under the ownership lock. Timed: seconds, database growth, the migrations (the before
  report's `pendingMigrations`). A report after it must show exactly those applied and none pending (or it says no
  migrations were pending), so R3's server never migrates unmeasured.
- **R3**: `<fork t3> serve --hold-work --host 127.0.0.1 --port <p> --no-browser --base-dir <clone>`; ready when
  the clone's `server-runtime.json` names this server's pid, port `<p>` and `workHeld: true`.
- **R4**, report against report (fork #181): the version is the target; applied = before's applied + before's
  pending, none pending or unknown; `live.compare_counts` finds no difference; no fork feature on; no settings
  parse warning; the same provider instances, at least one; the server still runs after the report.
- **R5**: the server is stopped (always, also after a failure); `settings.json` is byte-identical; the old build's
  preflight on the migrated clone says `blocked` (`ready` when there were no migrations; its reason is journalled);
  `coldcopy.restore` puts the copy back into the clone and the old build's preflight says `ready`.

Apart from its fork features, what is always off and the moved paths, the clone keeps `settings.json` as it is (R5
checks it is unchanged from then on), so the R3 server still reads any trace address and sends traces to the same
collector.

The result (from and target version, copy, SHA256 of its manifest, migrations, seconds, growth, bytes written,
database size, port) is the
journal's last step, `result`, of a run that ended `ok`. A rehearsal is a **scratch run**
(`journal.run(..., scratch=True)`): its steps change only `<backupDir>/t3-rehearsal/`, so a run that fails or is
stopped needs no `settle` (`check` notes it); the next run throws the old clone away and makes a new one, never
reusing one half-migrated. A run that needs settling still blocks it.

| Situation                                                 | What happens                                                                  |
| --------------------------------------------------------- | ----------------------------------------------------------------------------- |
| Runs again after a good or failed rehearsal               | The old clone (it bears the mark) is removed and redone from the copy         |
| Killed at any step (R0-R5, mid-restore)                   | The server dies with the run; nothing to settle; the next run redoes it       |
| A temporary `HOME` left in `/tmp` by a killed run         | Never used again (each run makes its own); no live folder links into it       |
| Killed while it removes the old folder                    | The mark goes last: the folder still bears it (or is empty); next run ends it |
| A mount (or a swap to a link) after R0, before removal    | The guard runs again in the clone step: the run fails, nothing is removed     |
| A swap (link, other folder) after that check              | The run fails; what is at the path now is never removed                       |
| A mount point at or under the folder                      | Refused; never removed                                                        |
| No mount list (not Linux, no `/proc`, an empty list)      | Refused before any step: rehearse cannot run there at all                     |
| Reading the mount list failed this time                   | Refused before any step, naming the error; run again                          |
| Mount tree cannot tell which mount is on top              | Refused before any step (a parent missing, a cycle, two on one point)         |
| Python older than 3.11                                    | Refused before any step; an old rehearsal folder is kept                      |
| `--copy` inside the rehearsal folder, or a link into it   | Refused before any step: the clone step would remove it                       |
| R2 left migrations pending                                | The run fails before R3: the server would migrate unmeasured                  |
| No fork feature on, or no `settings.json`                 | What is always off is still written, in a file made for it when there is none |
| A policy locks on a settle script, cleanup or command     | The run fails before R2, naming the setting: no server starts                 |
| The target cannot read the copy's `settings.json`         | The run fails before R2, naming the value; the clone's file is left as it was |
| An older home, its scripts still in the database          | `projectSettingsFolded` is written, so the clone reads none of them           |
| A fork feature on in the copy                             | Switched off in the clone's `settings.json` only, named in the facts          |
| A fork feature on by default, no key or no file           | Its off value is added to the clone's `settings.json` (made when missing)     |
| A feature still on after that (policy, a newer feature)   | The run fails before R2, naming where it is on: no server starts              |
| The copy's `settings.json` not plain JSON, all off or not | The run fails before R2 (comments, an empty file too); nothing ran on it      |
| Killed while it switches them off                         | Nothing to settle; the next run clones afresh and switches them off again     |
| A server still holds an old rehearsal home                | Refused before any step; stop it (its pid is in that home's runtime record)   |
| `t3-rehearsal` without the mark, or a link                | Refused; never removed                                                        |
| Live home by a link or bind path, or bound in a clone     | Refused (real path; file ids both ways and inside) before any removal         |
| `backupDir` a bind of a folder inside the live home       | Refused before any step (mount list: the folder each is on its filesystem)    |
| `backupDir` a bind from `userdata`'s own partition        | Refused before any step (and from a link's target, any mount under the home)  |
| A live `userdata` link into or around the folder          | Refused before any step, any depth, dangling too; the old folder is kept      |
| Such a link added after R0                                | The clone step's guard, or R0 on the clone, fails the run; nothing ran on it  |
| A live `userdata` link that loops or cannot be followed   | Refused before any step, naming the link; the old folder is kept              |
| A live folder removed or made a file in a walk            | Left out (its links went with it); the rehearsal runs                         |
| A link in the copy leads out of it                        | Left out of the clone and named (also one added after R0)                     |
| The copy's `settings.json` or database a link out         | Refused before any step (`-wal`, `-journal`, any case): a file, a new copy    |
| An old clone holding links out                            | Removed as any old clone: the removal never follows a link                    |
| Copy with no manifest, not matching it, of another home   | Refused (`--copy` or `t3-golive copy`)                                        |
| Copy from another build than the live one                 | Refused: take a new copy                                                      |
| Another program wants the port during the run             | It cannot: the port stays held from R0 until just before the start            |
| The kernel handing that port out after its release        | It does not: a picked port lies outside `ip_local_port_range`                 |
| A program binds that very port just before the start      | The server exits; R3 fails, the rerun passes once the port is free            |
| Server never ready, or not saying work is held            | Stopped; the run fails                                                        |
| Server dies during R4, or any R4 check fails              | The run fails naming every problem; the server is stopped                     |

## Disk space with reflinks

On a disk where copies are reflinks (btrfs, XFS), a copy shares its blocks with the database, so what takes space is
what the migrations write. `check`, `rehearse`, `rollout` and `switch` count that by one rule (`lib/golive/space.py`),
always on top of the machine's reserve (`disk`, `freeFloorMb`, `freeFloorPct`, `diskReserveConfigs`):

- **Before a rehearsal** the figure is unknown: 1 GiB (the database's size where that is smaller) is kept.
- **During the rehearsal** the kit looks every 0.25 s at what its processes wrote (`/proc/<pid>/io`) and at the free
  disk. It stops them while half of that 1 GiB is still left above the reserve, and removes the clone at once. Where the
  kernel does not give the count, the database's full size is asked for before the start instead.
- **The switch** reserves 1.5 x what the passed rehearsal wrote (`bytesWritten`: database, WAL and temporary files,
  every rewrite counted), scaled up to today's database size, at least the starting reserve. A record without the
  figure (an older kit's), or a database more than 25% larger than the rehearsed one, reserves the database's full size.

The rehearsal and the switch never hold their space at the same time: a disk needs the larger of the two. If the
rehearsal's folder could not be removed, the switch's own check counts the space really free, before T3 stops. A refusal
names the figure and whether it is measured, the starting reserve or the full size.

### Room for the way back

All room for W1 is judged before T3 stops. What it can write at most, as plain copies: the copy's files, a kept copy of
every file they replace (WAL and `-shm` included, grown by what the migration may write), the old runtime when it must
be put back, and 1 GiB for records, settings and small files (on each of the two disks, when the runtimes are on another
one than `userdata`). On a disk where a write in place takes new blocks (reflinks, or any btrfs) the switch's final pass
over the pre-copy is counted too, at the copy's full size: it writes each 4 MiB block again in which T3 changed a page,
and it does so after the last look. `rollout` and `switch` (`space.short`) keep free on a disk, after the copy, the
runtimes and the migration:

- where a restore's files will be reflinks (`coldcopy.restores_by_reflink`, the answer the restore itself goes by): the
  larger of the floor with the reflinks' overhead, and those bytes. A way back is what the reserve is for, so it may use
  it, but it must fit on the disk;
- elsewhere: the floor and those bytes.

W1 itself (`space.way_back`), by hand or after a failed switch, asks only for those same bytes and never for the floor: a
failed switch often leaves a T3 that runs but never got ready. Without that room it refuses before the stop. The 1 GiB
goes down in two equal steps once a switch has begun: W1 asks for 768 MB of it while T3 runs, and with T3 down for
512 MB and what the restore will really write (reflinks' overhead where it can). So the kit's own small writes since the
look before (the file ends of a runtime, records, logs) never make a way back refuse. What T3 itself writes meanwhile has
no bound. Where that took the room, the refusal says how much less the same way back needs once T3 is stopped, and gives
that step when so much is free. A missing old runtime is counted before it is put back, less what a
put-back stopped half-way left (that goes first). W1's own checks delete nothing: in that count the temp files of a
stopped restore still hold their room. `restore()` removes them, under its lock and once the copy and the record are
found good; without room W1 refuses and names them.

The switch looks again just before its stop, and W1 once the runtime is back and the pre hooks ran: file sizes and free
space only. A rehearsal's restore keeps the whole floor.

## `t3-golive back [--way w1|w2|w3] [--lose-work-since <time>] [--here]`

Without `--way` it is read only and says which way back is possible now, and why: W1 needs a finished copy of this
home (`manifest.json`; incomplete copies are named, never used) taken under an older build whose t3 is still whole
in `runtime/versions/<v>/` (`.install-complete`) or kept by the kit (below); W2 needs a fork build live
(`.fork.N`) and its base nightly (the version without `.fork.N`) installed in the home or staged in `stageDir` like
the target (checksums checked); W3 needs an upstream stable newer than that base, installed or staged. Behind a
back left half-way the list goes by the rule `--way` goes by (`back.possible`): the stopped way reads "run it
again" with what its rerun does (or why it cannot run), and every other way reads not possible, naming the way to
run again, unless it may follow a W1 stuck on its verify (below). With `--way` it runs detached (a transient unit;
stopping or restarting T3 kills a T3 terminal), `--here` in the calling process (refused inside the boot service).

- **W1, restore and downgrade** (loses everything since the copy): it restores the newest finished copy (by
  `createdAt`, a whole second; copies of the same second go by the order of their runs in the journal, never by the
  order the folder lists them in; a run the journal does not hold, or a journal that cannot be read, counts as the
  oldest, then the folder name decides: a fixed order, though with no usable journal not always the newer copy,
  which in real use cannot matter as a copy takes far more than a second). By hand it is refused unless
  `--lose-work-since` names the copy's time exactly as `back` prints it (`createdAt` of the manifest), and it first
  prints the project and thread counts at the copy (journalled by `copy`) against the live build's report now
  (threads that only got new messages are not in the counts). Then, each a journalled step: the plan; the old
  runtime put back from the kit's kept copy if upstream pruned it; the **pre hooks**; **disable** and stop the boot
  service (no start at boot on a half-restored home); the restore primitive (the migrated database and
  `settings.json` are kept aside, never deleted; the copy stays); `<home>/runtime/versions/<old>/t3 update <old>
  --allow-downgrade --yes --base-dir <home>` (it enables and starts the service); verify: a new server of the old
  build, named by the service state, the service enabled; the **post hooks**. `restore_and_downgrade(run, ...,
  automatic=True)` is the same function for the switch's own way back, inside the switch's run, with no time typed
  (`hooks=False` when the switch's run runs the hooks itself).
- **A W1 that is killed or fails after its stop leaves T3 stopped and disabled** (not started at boot), and runs
  no post hook (background jobs stay paused), on purpose: the home may be half-restored. `status` says DOWN and
  names the run; nothing starts T3 again until a `t3-golive back --way w1` ends ok (a copy run's guard starts only
  an enabled service). Run the same back again: stopped before its update ended ok, it restores and downgrades
  again (the restore is safe to run again; what was moved aside stays kept); past its update, while the service
  state names the old build, it does not stop T3 or restore again: it verifies (or, verified and running steadily,
  skips that) and runs the post hooks, so work T3 served in between is never restored over. A post hook that fails
  after the verify leaves T3 running and enabled: the rerun runs only the post hooks. If the service state names
  another build by then, the rerun is a whole W1 again.
- **A W1 stuck on its verify may be followed by W2 or W3** (fork #440). When a W1 (by hand, or the switch's
  automatic one) got past its update, every rerun of W1 only verifies again. A verify that finishes and fails (the
  old build does not come up on the restored home, in that run, a rerun or the switch's guard) is journalled as
  such: a `verify-failed` step follows it. A verify that was cut off (the run was killed or stopped, the machine
  went down) leaves no such step and is not a failed one: the old build may be up or still coming up, `status`
  says "was cut off", and W1 is run again. After two verifies that finished and failed, the newest verify being one
  of them (`back.FAILS_TO_FOLLOW`: the W1's own and its rerun's; the rerun changes nothing, so a build that starts
  late or a service manager that did not answer once does not send the home on to another build),
  `t3-golive back --way w2` or `--way w3` may follow it; the failed W1, `status` and `back` without `--way` say
  so, and before that they say what is still missing. A journal from a kit before the `verify-failed` step reads
  on the safe side: its failed verifies count as cut off, so two reruns of W1 under this kit must fail first.
  Neither W2 nor W3 restores, so nothing is restored a second time and no work is restored over: it runs its update
  on the data as that W1 left it (the restored copy), to the base of the newest fork build a `switch` in the
  journal names (the service state names the old build by then), and when it ends ok the journal is settled. It
  runs no pre hook again (that W1 ran them) and, like that W1, no post hook after a failure: the post hooks run
  when it ends ok. Until then only that same way follows: W1 and the other way are refused, so W1 is not run again
  behind it. Refused, with nothing changed: a W1 that stopped before its update ended ok (the home may be
  half-restored: only W1 finishes that); a W1 past its update with fewer than two failed verifies, or whose newest
  verify was cut off (run W1 again first); a W2 or W3 to the very build that W1 could not verify; and, only while
  the service state names no fork build (with one named there, W2 and W3 go from that build as they always do, and
  the journal is not asked): a journal in which no switch names a fork build, and a W2 or W3 to a build older
  than the one whose data that W1 put back. The newest fork build a switch names is not always the build that W1
  went back from (a build put in by hand, a copy taken under a later build); its base may then be older than the
  restored data's build, and `update --allow-downgrade` would run under data a newer build wrote. A fork build's
  data counts as its base nightly's.
- **W2, the same-base upstream nightly** (loses nothing): the fork adds no migrations, so the upstream nightly the
  fork build is cut from runs the migrated database as it is: between the pre and the post hooks,
  `<that t3> update <base> --allow-downgrade --yes`, then the same verify. **Read from the code, untried on a live
  home**: the tests use a stub t3. Upstream's update installs the version from its release feed unless it is
  already whole in `runtime/versions`, so W2 needs the network; staging it means adding its archive's line to
  `stageDir/SHA256SUMS` beside the target's, not replacing the file.
- **W3, an upstream stable newer than the base**: the same, with that stable.

**The pre and post hooks** (`preHooks`, `postHooks` of the machine file) run around stopping and starting T3 as in
the copy run (post hooks: not inside a held [pause](#pause-new-starts-t3-golive-pause---reason-why-t3-golive-resume)):
a failed pre hook runs the post hooks and refuses before T3 is touched; the post hooks run after the
verify. After a failure they run for W2 and W3 (T3 was never stopped) and for a W1 that never stopped T3; once a W1
stopped T3, they do not run until a back ends ok (background jobs stay paused while T3 is down on a half-restored
home; the error and `status` say so), and that holds for a W2 or W3 that follows that W1 too. A killed back runs
no post hook (back has no guard): background jobs stay paused until a back runs again (each hook must be safe
twice).

### The kept runtime (`lib/golive/keptruntime.py`)

Every upstream `t3 update` ends by pruning the whole runtimes in `runtime/versions` that nothing names any more
(`prunePinnedRuntimes({keep: [currentVersion, targetVersion]})` in `apps/server/src/cli/update.ts`). So the switch's
own update removes the old build's runtime, and W2 and W3 remove it too: without more, W1 would be gone after the
switch. The switch therefore keeps a copy first: `keptruntime.keep(run, cfg, <old>)`, inside one of its journalled
steps before its update (`keptruntime.plan_keep(cfg, <old>, floor_bytes)` is the read-only check before its first
step), copies `<home>/runtime/versions/<old>/` to `<stateDir>/kept-runtimes/<old>/runtime/` with `kept.json` (every
entry's kind, size, mode, SHA256, link target) written last and the folder renamed into place whole. W1 checks it
entry by entry (`keptruntime.check`; a linked kept folder is never followed) and only then copies it back into
`runtime/versions/<old>/`, hashing each file as it copies it against the entries it checked (a kept file changed
since the check is refused, nothing put back) (a fresh `.install-complete`, so upstream's 1 h grace covers it, and upstream uses it as installed instead of downloading).
Upstream never looks in `stateDir`, so no update removes it, and the kit deletes none.

| Situation                                                                            | What happens                                                                                                                                                                                                                                                                                                                                                                                              |
| ------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Run twice                                                                            | The second finds the build the first back of the same way verified live (service state names it, no update or marker) and no run left half-way since: "nothing to do", no stop, no update                                                                                                                                                                                                                 |
| Another way than the last good back (W1 after W2 or W3)                              | Not "nothing to do": W1 runs when it is possible (the kept runtime is put back; the copy is restored over the data W2 ran on, which is kept aside), else it is refused naming why (no kept runtime, the copy, the build)                                                                                                                                                                                  |
| A back after a switch or back left half-way                                          | Never "nothing to do": it finishes the stopped back's plan, or takes the way afresh; a refusal ends "failed", so the home still needs settling                                                                                                                                                                                                                                                            |
| Stopped half-way (killed, failed, power loss)                                        | Another `back` may follow it (`journal.run(may_follow=('back', 'switch'))`); it finishes the stopped back's journalled plan: the put-back, the restore and the update are safe to run again (tested after the stop, the move-aside, mid-copy, mid-put-back, mid-update). Any other command still asks for `settle`. A stopped W2 or W3 looks for its t3 again first (refused, naming it, when it is gone) |
| ... and the follow-up is refused (a wrong time, another way)                         | It ends "failed", not "refused", so the half-way home still needs settling; another way than the stopped one is refused, naming the way to run again                                                                                                                                                                                                                                                      |
| ... and the machine boots meanwhile                                                  | W1 disabled the service before the stop, so T3 does not start on a half-restored home                                                                                                                                                                                                                                                                                                                     |
| No copy, an incomplete one, one of another home                                      | W1 not possible (named); a copy of another home is never listed                                                                                                                                                                                                                                                                                                                                           |
| The newest copy was taken under the build running now, or its t3 is not kept         | W1 not possible, named. Older copies are not used in its place (they lose more)                                                                                                                                                                                                                                                                                                                           |
| The kept runtime is missing, unfinished (no `kept.json`) or damaged (a file differs) | Never used: W1 not possible, named, refused before any change. `keep` run again sets a damaged one aside (`<version>.bad-<time>`) and keeps anew; a stopped keep leaves only `.partial-<version>`, redone by the next keep                                                                                                                                                                                |
| W2 with no base nightly installed or staged                                          | Refused before any change, naming what is missing                                                                                                                                                                                                                                                                                                                                                         |
| The guard timer (switch) fires `back` during a manual back                           | Refused by the kit's lock (`journal.Busy`): one back at a time                                                                                                                                                                                                                                                                                                                                            |
| W1 after W2 or W3 when the old build is the nightly the fork is cut from             | Refused ("not older than the t3 now"): W2 then runs that very build, and upstream's `t3 update <the version it runs>` may answer "already on" and not start the service W1 stopped (update.ts), which would leave T3 down. Take the copy's data back by hand, or stay on W2's build                                                                                                                       |
| A journal from before this kit (no `way` in a back's plan)                           | No "nothing to do" from it; the way is taken afresh from what is on disk                                                                                                                                                                                                                                                                                                                                  |

## `t3-golive status`

Read only: it holds the kit's lock shared like `check` but makes no lock file or state folder when there is none
(no golive run ever took the lock then). It checks: the boot service (active, enabled, serves this home); the
journal (no run left half-way: a back or switch that stopped or failed is named, with what it left and what the
next back does: a W1 past its verify has only its post hooks left; one past its stop keeps T3 stopped and the jobs
paused; a switch with no way back begun says to take one);
the service state (the version the last golive run verified, no update pending); no marker; the live server
(`server-runtime.json`, a live pid of that version, started by the service); that server answers HTTP (see
"Which address is asked" below); the t3 launcher links upstream recorded (`runtime/launchers`)
lead to that version; the service's main process is that version when it is a runtime of this home; updates go
through the kit (`updateCommand`, above); and the live fork build's report: read cleanly, no pending or unknown
migration, project and thread counts not below the newest `reportCounts` in the journal (the newest run that
journalled any: a copy after the switch replaces the switch's). It lists the fork features that are on (each with where: server, policy, project or thread), the provider
instances, the copies on disk with their sizes (complete, incomplete, a removal stopped half-way, kept files) and the
kept runtimes (and whether each is usable): only a verified switch removes copies (see "Backups and disk"). A kept runtime that is there but damaged is a failed check ("way back W1: not
available"), so T3 reads up but not right. The first line is one of **T3 is up:**, **T3 is up but not right**, **T3 is
restarting or starting** (a golive run holds the lock, a marker, the service activating or stopping, or no server
yet), **T3 is DOWN**, or **T3 state unknown** (the service manager did not answer, or status itself failed); exit 0
only for `T3 is up:` (every check passed). An error inside it is a failed check, never a crash or an OK. No report
runs unless T3 runs steadily, and none for a build that is not a fork build (an upstream build after W2 or W3: the
counts are then not checked, said in a note).

## `t3-golive settle --reason "<what you did>"`

After a run stopped half-way or ended with an error, look at the T3 home and put it right, then run this: it
journals your reason against that run, and changing runs may start again. On a damaged journal it moves the
file aside (`journal.jsonl.damaged-<time>`), and the next run starts a new one. A journal written by a newer kit
is left alone ("update the kit"). It holds the lock alone and writes only the kit's journal; running it again
changes nothing.

When the run being settled (or, with nothing to settle, the newest run that updated, past runs that updated
nothing, when an older kit settled it) went forward, the settle line records that build as `verified` and `status`
expects it from then on. Going forward means: the boot service active, enabled and serving this home on the build
the run updated to, no stray, HTTP answering, the build's report clean, and (a switch) everything its verify
looks at against the stopped home's facts (counts not below, the same providers and features, the build
install-target checked). Otherwise the line records no build and `settle` says why.

## Machine file

Machine facts live in the one machine file every fork kit reads (`fork-kit/common/machine_file.py`):
`/etc/fork-kit/machine.json` on Linux, owned by root and not writable by group or others (nor its folder).
There is no flag or environment variable to point elsewhere. Placeholder values:

```json
{
  "version": 1,
  "golive": {
    "home": "/path/to/the/t3/home",
    "targetVersion": "0.0.0-example.fork.1",
    "releaseBaseUrl": "https://github.com/OWNER/FORK/releases/download",
    "stageDir": "/path/to/the/downloaded/release",
    "backupDir": "/path/to/the/backups",
    "stateDir": "/path/to/the/kit/state",
    "freeFloorMb": 2048,
    "quietCommand": "/usr/local/libexec/t3-golive/current/bin/t3-golive-quiet",
    "alwaysOnThreads": ["the-orchestrator-thread-id"],
    "preHooks": ["/path/to/pause/background/jobs"],
    "postHooks": ["/path/to/resume/background/jobs"]
  }
}
```

### The pin (`targetVersion`)

- **Pinned mode (`releaseBaseUrl` unset):** required. It is the build this machine moves to and every command judges;
  the owner changes it for each move.
- **Follow mode (`releaseBaseUrl` set):** optional, only the target of a command without `--target`. Nothing writes it
  back after a move, so it falls behind at the next release. Behind the live build, or left out, it asks for nothing:
  `check` says so in a note and answers "nothing to do", and `copy` runs, as it moves nothing. `rehearse`, `switch` and
  `rollout` refuse without `--target <version>` (and `stage` without a version when no pin is set). A build asked for
  with `--target` is always judged: one older than the live build is refused by all of them. An older kit needs the
  pin: update the kit before leaving it out.

`stageDir` holds `SHA256SUMS`, the archive `t3-<version>-<platform>.tar.gz`, and the archive extracted into
`<stageDir>/<version>/` (`tar -xzf <archive> -C <stageDir>/<version> --strip-components=1`). `releaseBaseUrl` is
optional (`https://`, laid out as `<url>/v<version>/SHA256SUMS` and `t3-<version>-<platform>.tar.gz`); when set,
`t3-golive stage` and `t3-golive rollout` can stage releases automatically and `t3-golive-update` follows newer
releases T3 asks for (install the updated kit before adding `releaseBaseUrl` to the machine file, as an older kit
refuses unknown keys). `stateDir` holds
the lock and the journal; it is required, and no environment variable moves it, so a detached `switch` and a
`check` from a shell always find the same lock and journal. `stateDir`, `backupDir` and `stageDir` must be
outside the T3 home (check writes nothing there). `freeFloorMb` is optional (default 2048). For `copy`:
`quietCommand` (optional; only a live build without the update barrier uses it, and then needs it or
`--owner-says-go`), `alwaysOnThreads` (optional, for the
kit's quiet command: thread ids, see [Quiet command](#quiet-command)), `preHooks` and `postHooks` (optional
lists of absolute paths, run with no arguments; each must be safe to run twice), `quietWaitSeconds` (default
7200, at least 60: two samples 60 s apart), `pauseWaitSeconds` (default 600: how long to wait for every run to
pause) and `stopLimitSeconds` (default 1800). For `switch`:
`rehearsalMaxAgeHours` (default 72) and `keepCopies` (default 1, at least 1: the known-good copies a verified
switch keeps; 0, a negative number, a fraction, text or `true` is refused by name, never clamped). Optional `keepStaged` controls
[staged releases](#staged-releases-golivekeepstaged). An unknown key, a
missing key, a wrong type or a newer `version` is refused by name (the shared loader, `fork-kit/common`).

## Quiet command

`t3-golive quiet` (read only; `bin/t3-golive-quiet` is the same with no arguments, as `quietCommand` and the
fork setting `automaticUpdatesQuietCommand` run it) says whether the live T3 is busy. It finds the live server
as `check` does (its own runtime file and process, never a `t3` from PATH) and runs that build's
`__fork-report --base-dir <home> --activity` with an empty HOME. Busy is what the server counts: a thread with a
running, queued or waiting turn, a pending approval or question, a background task, or a running terminal
command. Processes are not counted, so T3's own launcher, its monitor and an idle agent session never hold the
window, and neither do tasks a thread delegated to another machine (a restart does not stop them; their
results reach their parents after it; an older live build still counts them). A busy line names the first
threads that hold the window and what they run, so a wait that cannot end is seen at once. Threads named in `alwaysOnThreads` (an orchestrator that is always on and would otherwise keep T3 busy
for ever) do not hold it with their turns; their open background work (a build it started, even while its
turn is still running or queued) and every terminal command still do. Exit 0 quiet, 1 busy (also: the probe
off or unreachable, an answer it does not know, a busy reason its counts do not explain, or a server too old
to list its busy threads or their open background work while `alwaysOnThreads` is set), 2 cannot tell (no
live server, or a live build with no activity reading or too old for `--always-on-threads`): anything but 0
counts as not quiet. Its first line says which, and why. Install this kit before adding `alwaysOnThreads` to
the machine file, and remove the key before going back to an older kit: an older kit refuses the unknown
key for every command that reads the machine file, `back` included.

## Pause new starts: `t3-golive pause --reason "<why>"`, `t3-golive resume`

`pause` runs the machine file's `preHooks` (the jobs that start agents on this machine) and keeps the marker
`<stateDir>/paused.json` (`by`, `since`, `reason`, and `owner`, `until`) while the pause is on. `resume` ends it: it
runs the `postHooks` and removes the marker once every one ran ok.

**A golive run inside a pause does not end it.** A switch, copy or back runs the same hooks around its stop. Without
a pause its pre hooks write the marker and its post hooks remove it. When `pause` set the marker first (or while the
run went), the run's post hooks, its guard and its W1 keep the marker and resume nothing; the journal says
`heldBefore` in the pre-hooks step and `kept` in the post-hooks step. So **a script that holds a window calls
`t3-golive resume` itself at its end**: before, the first run in the window ended the pause.

A thread that must go on only
after the pause registers a T3 wait on the marker and ends its turn; `pause` prints it:

```
wait_for {"kind": "file", "file": {"path": "<stateDir>/paused.json", "until": "gone"}}
```

Never wait with a shell loop: a running command is background work, so the quiet check counts it and the switch
waits for the command while the command waits for the switch. A T3 wait is not counted while it waits (#2627 S3).

**A pause that cannot outlive its owner.** A script that holds a pause should name itself, and a longest time:

```
t3-golive pause --reason "<why>" --owner <its user unit> --max-seconds 7200
t3-golive resume                                           # at its end
t3-golive pause-hand-over --to <unit> [--max-seconds N]    # or: a user unit that runs now owns it from here
t3-golive pause-hand-over --next "<step>" --max-seconds N  # or: a step with no unit yet; its `pause --owner` takes it
```

When the owner is gone (stopped, killed, restarted as another run, a reboot) or the time is up, starts are resumed by
themselves; `<stateDir>/pause.log` says when, why and whose pause it was. The user unit `t3-golive-pause-watch.service`
does that (`pause` writes it into `stateDir`, enables and starts it; it removes itself once the pause is over). It
never resumes while a golive run is between its pre and post hooks, nor while a way back holds the jobs on purpose:
it says so in the log once and goes on looking. An owner with no such unit running is refused, with nothing paused. A
pause without `--owner` and `--max-seconds` has no watch: only `resume` ends it. Set over an owned one it takes its
place; an owned one never takes the place of a pause without an owner, nor of one whose owner still runs.

**A paused job that still runs.** A pre hook that stopped a job's timer but sees its run still going exits 75 and
prints `still-running: <user unit>` for each. `pause` then calls the pre hooks again until none says so, for each unit
at most as long as systemd lets it run in its state (`TimeoutStartSec` for a oneshot's run, `RuntimeMaxSec`,
`TimeoutStopSec` while it stops) plus 60 s; an hour where there is no limit or no name. Any other exit code fails at
once. Inside a run 75 is a failure like any other: the wait is the hook's own, the run refuses and T3 is not stopped.

None of these commands takes the run lock (a rollout that waits for its quiet point holds it, and the pause is what
lets that wait end); the hooks and the marker share `<stateDir>/pause.lock`. Exit 0 ok; 1 refused, no `preHooks`, a
hook failed or a job ran too long (the marker stays: some jobs may be paused, `resume` ends it), or `resume` while a
golive run is between its own pre and post hooks (wait for them, or its guard).

The state question. _Paused twice:_ the hooks run again (each must be safe to run twice) and the first marker stays;
the same owner's newer run and time replace the older. _Killed half-way:_ the watch starts under the lock before the
marker is written and looks only after it, so no owned marker is ever without a watch; killed between the post hooks
and the marker's end, it runs the hooks again. _A run killed inside a held pause:_ its guard keeps the pause, and
`resume` works once the guard is done, also before `settle`. _A marker a killed run left:_ once a copy or switch
attempts to stop T3, its normal post hooks can take over and end an earlier run's pause. Before that point, a
refusal or error leaves earlier and manual pauses alone. The worker and its guard check the marker's command and
run ID under the hooks lock. If the run only wrote its marker and never entered its first pre hook, cleanup
removes just that marker. Older journals without this distinction keep their original recovery rules.
_An empty or damaged marker:_ it counts as held, so no run ends it; `resume` does. _A
reboot:_ the marker stays, but systemd starts the paused units that are enabled again, so the jobs run although the
marker says paused. An owned pause is then ended by its watch, which starts at boot (its owner's run is gone). One
without an owner stays as it is: run `pause` again to stop the jobs again, or `resume`. _The pause ends while nobody
waits:_ the marker is gone; a wait registered later is met at once, and so is one registered when no pause was ever
on. _T3 restarts during the wait:_ waits are kept in T3's own store, so the wait goes on after the restart. A wait
whose pause never ends ends at its deadline with a timeout message, never silently. _An older kit:_ one without
`pause` ends the jobs' pause with its runs' post hooks but not the marker; one from before `--owner` ends a held pause
with its runs. The file wait itself is in every T3 build that has `wait_for`. _Another machine:_ the marker is this
machine's file and a file wait reads only its own machine, so the waiting thread runs here; an offline machine
elsewhere neither holds nor ends this pause.

## Lock and journal

`<stateDir>/lock` is an `flock`, so it is gone when its holder dies; a changing run holds it alone and writes
its pid and command into it, `check` holds it shared. `<stateDir>/journal.jsonl` is append-only: each line is
fsynced before the step it names starts and carries the hash of the line before it. A run killed half-way
leaves a run with no end; a run that ended with an error after its first step started may have left the home
just as half-applied. Either needs settling: every later `check` refuses and says where it stopped, and a
changing run refuses to start until the owner runs `settle`. (A run that failed or was killed before its first
step changed nothing and is only a note.) The rule every changing command keeps: every change is made inside a journalled
step (kit code calls `run.require_step()` first, so a change outside one is an error), and pre-checks, `check`
included, run before the first step (`run_check` refuses inside a step). A command that stops on purpose after
every step it started is done raises `journal.Refused`: the run ends "refused" and needs no settling. The guard
takes the lock with `wait=True`: it blocks until the run it watches ends. A torn last line is reported and ignored; damage anywhere else refuses, naming the
file and how to settle it; a line from a newer kit refuses with "update the kit".

golive runs as the T3 user, the owner of the T3 home. Run as root where the home is another user's, every command
but `status` (which writes nothing) refuses before it makes anything, naming that user (#1047): what a root run
writes in `stateDir` (the lock, the journal, `guard.log`) would be root's, and the T3 user could not take the lock
again. This holds also where `stateDir` is root's (an earlier root run made it) or is missing under a folder of
root's. It refuses rather than make the files as the home's owner, since a run as root would still leave its
other files (kept runtimes, files in the home) root's. The lock, and the guards' `guard.log` (written before the
lock), also refuse as root where `stateDir` is another user's. State another user left (a root run before this
rule) is named with the command that fixes it (`chown -R <T3 user>: <stateDir>`), instead of a permission error, and
so is a missing `stateDir` the T3 user may not make (under a folder of root's: `mkdir -p` and `chown` it as root).

**Ready, not only listening.** Every wait for T3 after a start (`switch`, `back`, `rehearse`) waits for the
server's own runtime record (`userdata/server-runtime.json` naming the new pid), which T3 writes once it has
started (after its HTTP listener and its start-up work), never for the port alone: a request sent between
"Listening" and "T3 Code server is ready." can wait minutes. Only then is HTTP asked.

**Which address is asked.** `check`, the switch (once more just before its stop, and in verify), `status` and
`settle` ask the live server the same way (`live.http_answers`): first the `host` in its runtime record, when that is
an address of this machine now, then `127.0.0.1`, both at the recorded `port`; never through a proxy, never another
machine, and never the `origin`. A server on all addresses (`0.0.0.0`, `::`) is asked on `127.0.0.1`. An answer counts
only from the live server itself: the socket that listens there must belong to its pid (`/proc/net/tcp`,
`/proc/<pid>/fd`), and the version that `/.well-known/t3/environment` gives without a login must be its version. Any
HTTP status counts, and so does an answer without a version (an older build): the pid decides then.

| Case                                                      | What happens                                                                                                                   |
| --------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| The record names no `host` (an older build)               | `127.0.0.1` is asked; a server on one other address only does not answer: `check` refuses                                      |
| The record was left by a dead server                      | No live server: nothing is asked, and verify waits for the new record                                                          |
| The recorded address is gone (the VPN is down)            | Does not answer: refused before the stop. In verify it is asked again until the time limit; still gone then, it goes back      |
| Another T3 listens on `127.0.0.1` at that port            | Not counted, even with the same version: its socket is not the live server's                                                   |
| The host is an IPv6 address                               | Asked there (`http://[...]`). A link-local one (`fe80::`) needs its interface, which is not kept: `check` refuses              |
| `/proc` does not show whose socket it is                  | Does not answer: `check` refuses                                                                                               |
| The kernel lets any address be bound (`ip_nonlocal_bind`) | An address that moved to another machine still reads as this machine's: its answer counts if the live server listens on it too |

**Moving T3 to another machine.** On btrfs, turn compression off for the userdata folder before the database lands
there (`chattr +m <home>/userdata`, or `btrfs property set <home>/userdata compression none`, while it is empty:
files made in it after that are not compressed, files already there stay as they are): T3's SQLite database on a
compressed folder read at about 41 MB/s in a rehearsal.

## Tests

```
python3 -I -B fork-kit/golive/tests/check.test.py      # check on a fake machine
python3 -I -B fork-kit/golive/tests/journal.test.py    # lock, journal, adapter, version order
python3 -I -B fork-kit/golive/tests/copy.test.py       # copy, guard, restore on a fake machine
python3 -I -B fork-kit/golive/tests/gap.test.py        # the gap: an SSH launch while T3 is stopped
python3 -I -B fork-kit/golive/tests/back.test.py       # back W1-W3 and status, a stub t3 for every build
python3 -I -B fork-kit/golive/tests/rehearse.test.py   # rehearse R0-R5 with a stub t3 (old and fork build)
python3 -I -B fork-kit/golive/tests/switch.test.py     # switch, verify, way back, guard on a fake machine
python3 -I -B fork-kit/golive/tests/contract.test.py   # upstream names the kit reads still exist
python3 -I -B fork-kit/golive/tests/install.test.py    # the installer: a hand copy, no uninstall under a run
python3 -I -B fork-kit/common/tests/kit_install.test.py
python3 -I -B fork-kit/common/tests/machine_file.test.py
```

The tests fake the service manager (stub `systemctl` and `systemd-run`) and the T3 home (a temporary folder,
with a copy of `sleep` standing in for the server; `copy.test.py` fakes stop and start on it too). They need no root and no systemd, and never touch a real
T3 home, unit or `~/.t3`.
