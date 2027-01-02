# offsite-backup: an encrypted off-site copy of what cannot be made again

`offsite-backup run` sends one encrypted backup of this machine's data to an off-site
[restic](https://restic.net) repository (any restic backend; with `rclone:` any rclone remote, for example a
cloud drive). restic encrypts before upload: the remote only ever holds encrypted packs. The kit names no
machine, path or account: those live in the private machine file (fork-kit/common/README.md, The machine file).

Used from a copy installed by hand for now (`/usr/local/libexec/offsite-backup/current`, the unit's path); the
installer comes in its own pull request.

## What one run does

1. Takes the run lock (a second run at the same time stops with exit 75).
2. For each scheduled `snapshots` entry, picks the newest read-only btrfs snapshot of that mount made by the snapshot job
   (btrbk names like `@home.20261222T0300`). Older than `maxAgeHours`, or none: refuses (the snapshot job is down).
3. Checks every `mustExist` file in those snapshots: missing, or smaller than `minBytes`: refuses. An empty or
   replaced source never becomes a "successful" backup.
4. In a private mount namespace, binds each snapshot read-only over its mount and runs `restic backup` of `paths`
   (with `exclude`, `--one-file-system`, `--exclude-caches`, `--limit-upload limitUploadKiB`). Every file of one
   mount comes from the same instant, so a live SQLite database and its `-wal` file are copied as one consistent
   (crash-safe) state, never as a raw copy of a file that changes while it is read. Paths outside the configured
   mounts (for example `/etc`) are read live.
5. Writes the stamp after restic saved a complete snapshot and local cleanup succeeded. restic exit 3 (some files could not be read)
   counts as failed.

The run never creates the repository (a lost or deleted repository fails the run, loudly), and never deletes anything
from it. Retention is everything until the owner prunes by hand.

## Nested btrfs subvolumes

A parent snapshot contains an empty directory for a nested subvolume. To include a busy subvolume only at backup
time, keep its normal path and add a second entry to `snapshots`, for example
`{"mount":"/home/user/app-data","dir":"/mnt/top/backup-stage","onDemand":true}`. List that exact mount in
`paths` (restic stays on one filesystem) and a regular file inside it in `mustExist`. Leave the database,
its `-wal` and `-shm` out of all exclusions. Use real directories without links. Give each entry a dedicated empty
0700 root-owned staging directory on the same filesystem under trusted parents, outside all snapshot mounts.

The run takes a read-only snapshot of that subvolume, checks its required files and binds it **after** its parent.
The parent and child can have different capture times. Keep all files of a database together. After a hard kill, the next run
checks every staging entry under the backup lock. Each must have the kit's exact name (`offsite-` and 32 lowercase
hex digits) and be a read-only Btrfs snapshot with the configured source's UUID as its parent UUID. Any other
entry stops the run before cleanup. The job logs and removes verified leftovers, takes a fresh snapshot and removes
it after success or error. If cleanup is interrupted, the next run checks the remaining entries again.

After cleanup, `verify` can check the restored content but cannot compare hashes with the deleted source.
It also cannot see whether an absent path was ever in that source, so an absent path fails. Name the whole
directory in `verifyPaths`: a `-wal` listed by itself fails whenever the database had none.

## Again, half-way, empty or old state

| Case                                                    | What happens                                                                                                                                              |
| ------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Runs again                                              | restic adds a new snapshot; unchanged data is not uploaded again (deduplicated).                                                                          |
| Two runs at once                                        | The second stops at the lock (exit 75).                                                                                                                   |
| Stops half-way (power, network, kill)                   | No snapshot is written; the snapshots before stay whole. Packs already uploaded and listed in an intermediate index are reused by the next run. No stamp. |
| Snapshot job down, or snapshot older than `maxAgeHours` | Refused, no stamp.                                                                                                                                        |
| A `mustExist` file missing or tiny                      | Refused, no stamp.                                                                                                                                        |
| Repository missing or token refused                     | restic fails, no stamp.                                                                                                                                   |

## Alerts

Run it from the systemd units in [systemd/](systemd/) (daily, `Persistent=true`). A failed run is a failed system
unit, which `unit-watch` alerts on. A missed run (timer off, machine off, stuck) is caught by update-policy's
`baseline.backups` check: add `{"path": "<stampFile>", "maxHours": 30}`.

## The login check

A backup can succeed and the storage login end later that day. `offsite-backup login-check` reads one small item, the
repository's `config`, with the backup's own settings, so a dead login is known hours before the next backup. Its
units are `offsite-backup-login-check.{service,timer}` in [systemd/](systemd/): daily at 17:00, for the backup at
01:20 (a machine with another backup time moves both).

It makes at most three tries of 60 seconds, 30 seconds apart; a rejected login is an answer and is not tried again.
It tells the machine's [alert channel](../common/README.md#the-alert-channel):

| Event             | Means                                                                              |
| ----------------- | ---------------------------------------------------------------------------------- |
| `login-rejected`  | the storage refused the login: sign in again                                       |
| `login-network`   | no answer in time, no network, or the storage is busy or down                      |
| `login-other`     | neither: for example the repository password, the settings or a missing repository |
| `login-recovered` | the repository can be read again after one of these was told                       |

Each kind is told once until the check works again. The messages and the journal never quote restic or rclone: their
errors name the storage. To see them, run `restic cat config --no-lock` by hand with the same settings.

| Case                          | What happens                                                                                                 |
| ----------------------------- | ------------------------------------------------------------------------------------------------------------ |
| Runs again, still failing     | Already told: a journal line, exit 0.                                                                        |
| Two checks at once            | The second stops, exit 0. A backup that runs is not disturbed: the check takes none of its locks.            |
| Stops half-way                | Nothing is kept until an alert was sent, so the next check tells (at worst a second time, never not at all). |
| The alert cannot be sent      | Exit 1 (a failed unit, which `unit-watch` sees); the next check tries again.                                 |
| No usable `alert` section     | Exit 2 before any read: nobody would be told.                                                                |
| No state yet, or a broken one | Starts as "nothing told".                                                                                    |

The check runs on Linux only; elsewhere it refuses and says so. It is never a backup: it does not write `stampFile` or change the backup's schedule. What was told is kept in
`login-check.json` beside `stampFile`, only while a failure lasts.

## Prove a restore

`offsite-backup verify [path ...]` restores the paths (default `verifyPaths`) of the newest backup into a
temporary folder under `/var/tmp`, compares each file's sha256 with the snapshot it was made from (still on disk
while the snapshot job keeps it), opens each restored SQLite database (`PRAGMA quick_check`) and reads each
`.sql.gz` dump to its end, then removes the folder. Pick small paths: it downloads them.

A path that is not in the backup passes only when the snapshot folder is still there and does not hold it either.
A `mustExist` file at or below a path must be in the backup. Otherwise `verify` prints `MISSING` and exits 1.

## The machine file

The `offsite-backup` section of `/etc/fork-kit/machine.json`. Made-up values:

```json
{
  "version": 1,
  "offsite-backup": {
    "repository": "rclone:remote:backup-repo",
    "passwordFile": "file:/etc/offsite-backup/restic-password",
    "rcloneConfig": "/etc/offsite-backup/rclone.conf",
    "snapshots": [
      { "mount": "/home", "dir": "/mnt/top/@btrbk-snapshots", "prefix": "@home.", "maxAgeHours": 3 }
    ],
    "paths": ["/home/user/app-data", "/etc"],
    "exclude": ["/home/user/app-data/cache", "**/node_modules"],
    "mustExist": [{ "path": "/home/user/app-data/app.sqlite", "minBytes": 1048576 }],
    "verifyPaths": ["/home/user/app-data/app.sqlite"],
    "limitUploadKiB": 8192
  }
}
```

| Key                                 | Default                                                                                         | Meaning                                                               |
| ----------------------------------- | ----------------------------------------------------------------------------------------------- | --------------------------------------------------------------------- |
| `repository`                        | required                                                                                        | restic repository                                                     |
| `passwordFile`                      | required                                                                                        | `file:<path>` of the repository password (root-only, 0600)            |
| `rcloneConfig`                      | none                                                                                            | rclone config for an `rclone:` repository (root-only, 0600)           |
| `cacheDir`, `stampFile`, `lockFile` | `/var/cache/offsite-backup`, `/var/lib/offsite-backup/last-ok`, `/run/lock/offsite-backup.lock` |                                                                       |
| `host`                              | system host name                                                                                | host name recorded in the snapshots                                   |
| `snapshots`                         | `[]`                                                                                            | `{mount, dir, prefix, maxAgeHours}` or `{mount, dir, onDemand: true}` |
| `paths`, `exclude`                  | required, `[]`                                                                                  | what to back up, restic exclude patterns                              |
| `mustExist`                         | `[]`                                                                                            | `{path, minBytes}` files without which a run refuses                  |
| `verifyPaths`                       | `[]`                                                                                            | what `verify` restores by default                                     |
| `limitUploadKiB`                    | required                                                                                        | upload limit in KiB/s, so the machine and its network stay usable     |
| `packSizeMiB`                       | 64                                                                                              | restic pack size (fewer, bigger files on the remote)                  |

## Limits

A plain cloud drive has no write-once lock: whoever has root on the machine that holds the remote's token can
delete the backup. Keep that token on one machine only, keep the cloud drive's own trash, and use a remote with
object lock where that matters.

Tests: `python3 -I -B fork-kit/offsite-backup/tests/offsite.test.py` (fake restic, unshare and mount; no root).

## Private provider originals

Run `bin/provider-archive` as the data owner. This opt-in export uses SQLite and
Python 3.11+ on POSIX or Python 3.14+ on native Windows. It reads registered roots locally. It never uses a
provider login or the T3 CLI. There is no automatic install, transfer or expiry.

Keep the configuration private, outside the checkout. For example, with invented aliases:

```json
{
  "maxAgeSeconds": 90000,
  "fullReadSeconds": 604800,
  "sources": [
    {
      "kind": "claude",
      "origin": "desk",
      "owner": "primary",
      "account": "a",
      "root": "~/.claude/projects"
    },
    {
      "kind": "codex",
      "origin": "desk",
      "owner": "primary",
      "account": "shared",
      "root": "~/.codex"
    },
    {
      "kind": "neon",
      "origin": "desk",
      "owner": "primary",
      "account": "b",
      "root": "/data/profile/antigravity-acp"
    },
    {
      "kind": "history",
      "origin": "desk",
      "owner": "primary",
      "account": "catalog",
      "root": "~/.local/share/agent-history"
    },
    {
      "kind": "t3",
      "origin": "desk",
      "owner": "primary",
      "account": "app",
      "root": "~/.t3/userdata",
      "accounts": { "claudeAgent": "a", "codex": "shared", "codex_2": "shared", "antigravity": "b" }
    },
    { "kind": "claude", "origin": "offline", "owner": "primary", "account": "old" }
  ]
}
```

- Use trusted real directories, one per storage root. Register the target of shared
  links once and map each provider instance to its storage account. Bindings retain
  the distinct instance IDs. Keep the original machine and account aliases from
  agent-history. Its optional `sessions` inventory is independent evidence, never a
  substitute for the originals. Omit a root to declare unavailable coverage.
- Claude includes project session JSONL, subagents, titles and supported tool results.
  Markdown documents directly in project memory folders are outside that inventory.
  A linked file is refused and counts as `unverified`. The files after it are still read.
  Codex includes dated rollouts and flat archived rollouts. It creates `archived_sessions`
  when it archives its first session, so that folder may be absent until a scan has
  seen a rollout below it. After that an absent folder fails. A move changes the restore
  path and retains a single identity. Compressed rollouts require temporary space
  for one decoded file and, on POSIX, the `zstd` executable. They restore as the original JSONL.
  A second UUID suffix identifies a separate file for the same session. Neon reads only UUID conversation databases
  and digest-named media in `media_cas`. The folder is optional. Previously observed
  media that disappears still fails the check. On POSIX a stable database and WAL pair is recovered
  in a private temporary directory and exported through SQLite backup. A changed
  pair, unexpected schema or unknown media layout leaves coverage incomplete.
- T3 reads version 2 user `message.updated` payloads from `orchestration_events`
  with event IDs and sequence numbers, checks the latest prompt against projections
  and retains run, thread, instance and native references. Each scan counts an
  absent archived event in `prunedEvents` only at or below T3's published
  `event-log-pruned-through` boundary, with a newer row in the same thread stream,
  no retained prompt reference, and a matching projected user message. The latest
  update across archived and surviving events must match the projected prompt.
  Without that evidence the event stays `missing`. Deleting a thread in T3 removes its
  messages, events and runs for good. Archived rows of a thread whose T3 row has
  `deleted_at` set count as `deletedThreadRows`, which does not fail, and their bytes
  stay. Rows that are gone without that mark are `missing`. A projection with no proven
  event still has an ordering gap. Attachment references travel with prompts. Back up
  external T3 attachments with the app data. Use a consistent read-only source
  snapshot when available to avoid long readers on the live WAL.

```sh
tool=bin/provider-archive
store="$HOME/.local/share/agent-history/originals"
config="$HOME/.config/provider-archive.json"
"$tool" init "$store"
"$tool" capture "$store" "$config"
"$tool" check "$store" "$config"
```

Initialize once in a trusted parent. An interrupted init leaves a directory that
must be inspected and moved aside before another init. Capture refuses a missing
store, wrong key, unknown schema or insufficient free space (default 8 GiB reserve,
configurable with `reserveBytes`). Run capture after source changes and on a catch-up
schedule. Run check separately and monitor both exit codes as well as a missed schedule.
Both commands need write access to the private store and should run one at a time.
Check records scan progress and retries. Only capture saves source bytes and advances
the capture time used by `maxAgeSeconds`.

### Reviewing historical prompt gaps

When pruning preceded the first capture of an event, its projected prompt can
survive without its event ID and ordering. Review each such loss privately. To
acknowledge it, run `"$tool" accept-gaps "$store" "$decisions"` with a private JSON
file for one T3 source. Supply its `origin`, `owner`, `account` and an `items` array.
Each item needs the message `id`, `threadId` and a nonempty `reason`.

The sealed inventory records each decision against the exact archived prompt.
Import is atomic and repeatable. It refuses unknown prompts and messages with
archived events. It does not refresh the capture time or scheduled receipt.
Scans report matching losses as `acceptedPromptGaps`. New gaps, changed prompts
and conflicting events still fail. Keep the decision file private and use the
updated kit for subsequent scans.

### Accepting a lost session by name

Look for the original on every machine and in every backup first. A session whose
file is truly gone can be accepted with the same command and a `sessions` array.
Name every field. There is no wildcard.

```json
{
  "sessions": [
    {
      "provider": "claude",
      "origin": "desk",
      "owner": "primary",
      "account": "a",
      "id": "11111111-2222-4333-8444-555555555555",
      "reason": "disk replaced before the first capture"
    }
  ]
}
```

Run a scan first. The import accepts only what that scan recorded as lost: a session
known from T3 or agent-history without an archived original, or a provider file that
check saw and that was gone before the next capture. For a file other than a session
transcript, `id` is its path below the source root, or both UUIDs joined by `_` for
a second Codex rollout. It refuses an unknown ID, one that is archived or still
present, and any ID whose provider folder was unavailable or empty. One bad entry
rejects the whole file. Importing the same decision again changes nothing, and a
different reason for an accepted ID is refused.

Raw counters stay as they were. `acceptedMissingNative`, `acceptedMissingHistory`
and `acceptedUnverified` say how much of `missingNative`, `missingHistory` and
`unverified` was accepted, and only the rest fails. A runner that compares raw
counters must subtract them. When an accepted session comes back it is captured as
usual and its decision ends. Losing it again before a capture fails until
it is accepted again. A lost T3 row or a file with an older archived revision cannot
be accepted.

### Importing a copy of lost sessions once

When the original is gone but another copy exists, such as an old folder sync, import
that copy instead of accepting the loss:

```json
{
  "provider": "claude",
  "origin": "desk",
  "owner": "primary",
  "account": "a",
  "root": "/data/old-sync/projects",
  "note": "copied from the old folder sync, not read on the machine itself",
  "ids": ["11111111-2222-4333-8444-555555555555"]
}
```

```sh
"$tool" import "$store" "$private_import_file"
```

`origin` and `account` name where the session ran. `note` says where this copy came
from. It is sealed in each imported entry and appears as `source` in the restored
manifest. `root` has the provider's own folder layout. List each session ID, and each
other file (a subagent or tool result) by its path below `root`.

The folder and the list must match exactly. The import refuses a listed ID that is not
there, a file that is not listed, an ID that is already archived, a file it does not
recognise, and a file that is torn, unreadable or changing. It then prints
`"error": "Refused"` with a count per reason, exits 2 and changes nothing. One bad file
refuses the whole import, so point `root` at a folder with only the wanted files. Claude
`memory` notes are left out without a refusal, as in a scan.

- Running it again refuses with `alreadyArchived` and changes nothing.
- Stopping it half-way rolls everything back. Run it again.
- A version 1 store is upgraded in the same transaction, as a scan would do.
- A store without a first capture refuses with `neverCaptured`. Capture first.

The import registers no source and does not count as a capture. Later scans count the
entries under `archivedOnly`, also after the folder is gone. An import ends an accepted
loss of the same name. Run it while no capture runs, since both lock the store. The
free space rule is the same as for a capture (`reserveBytes`, default 8 GiB). Update the
kit everywhere that scans this store first: an older kit counts the entries as `missing`
and stays red, but keeps them.

### After agent-history drains on macOS

Use the same store and config as a manual capture. The launcher can start under
Apple's older Python and looks for Python 3.11+ on the trusted PATH and in the
two Homebrew bin directories. Use absolute paths in launchd. If the history
job is a shell script, put this immediately after its successful drain, including
a successful drain with no changes.

```sh
"$tool" after-drain "$store" "$config"
```

For a LaunchAgent that starts the drain directly, prepend these three arguments
to its existing `ProgramArguments` array, keeping the original executable and
arguments after them. Replace the examples with the owner's absolute paths.

```xml
<string>/path/to/offsite-backup/macos/drain-and-capture</string>
<string>/path/to/store</string>
<string>/path/to/config.json</string>
```

Keep the drain's regular wake-up (for example `RunAtLoad` and a five-minute
`StartInterval`). A failed drain exits before capture. The first successful
drain runs capture and check. Later drains run both when `captureEverySeconds`
(default one day, capped at `maxAgeSeconds`) has elapsed since the last start,
or sooner if any registered T3 database has a newer `event-log-prune-mark`.
This captures the marked events before T3 can prune them a day later. A mark
written during a run triggers another capture on the next successful drain.
A missing or unreadable mark leaves the regular interval in effect. Allow time
for another drain and both scans before `maxAgeSeconds`. A long sleep counts
towards both limits. A clock rollback forces another run. A second simultaneous
job exits with an error. The job never initializes or replaces a store.

Have the monitor run this independently of the drain and alert on any nonzero exit
or missing report.

```sh
"$tool" status "$store" "$config"
```

It reads `provider-archive-receipt.json` in the store without scanning. Each
completed run publishes `started` and `finished` (Unix seconds) and the existing
`capture` and `check` count objects together by atomic rename. Skips never refresh
the receipt. Missing, unreadable, failed, incomplete, future or overdue receipts
fail the monitor. Completed scans with coverage gaps stay red until the next due
scan. An exception records `failed` and lets the next drain retry. A hard stop
before publication leaves the previous receipt due. Repeating a committed capture
keeps all revisions. To stop scheduling, remove the wrapper or hook and its
monitor check, keeping the store intact.

### Checking whether a separate job is due

A runner that launches capture and check separately can use the same interval
and prune-mark rule before starting its worker.

```sh
"$tool" due "$last_success_receipt" "$config"
```

Exit 0 means run now, 1 means wait, and 2 means the probe failed. This reads
the receipt and configured marks without starting a scan or updating the receipt.
An empty legacy stamp or a partial run cannot postpone the next capture. Set
`captureEverySeconds` to 72000 to become due 20 hours after the last start
if no mark arrives sooner. Actual start time depends on the next drain.

Keep the runner lock through both scans. Only after success, atomically replace
the receipt with the same four fields as `after-drain` above. Record `started`
before capture, with fractional seconds. The due check decides timing only.
Check both phase results for failures, including any nonzero `promptGaps`,
even if an older counter was higher. Only `accept-gaps` can acknowledge a
specific historical prompt or lost session. Leave the last success intact on failure.

Phase exit 1 means the scan finished with coverage gaps. A runner that still
records success over reviewed old gaps must compare every failing counter,
including `missingHistory`, `missingNative`, `unresolved` and `skipped`, and log
that it did so. Agent history names a Codex session by its rollout file. The kit
matches that name to the archived UUID, so a rise in `missingHistory` means a
session without an original.

### Native Windows capture

Keep the released kit in a stable private directory. Use the same private JSON
config and account aliases as above. Python expands `~` to the user profile.
Register only real directories, including each separate profile in use.

| Kind     | Root                                                                                              |
| -------- | ------------------------------------------------------------------------------------------------- |
| `codex`  | `~/.codex` (`sessions`, and `archived_sessions` once Codex has made it)                           |
| `claude` | `~/.claude/projects`                                                                              |
| `neon`   | `~/.gemini/antigravity` and each `~/.t3/userdata/providers/antigravity/<profile>/antigravity-acp` |
| `t3`     | `~/.t3/userdata` when running a local server. Map its instances in `accounts`.                    |

Run these commands from the kit in Windows PowerShell as the signed-in user.
Choose an owner-only folder under the profile on a private volume. Keep the
config there, outside the store. Run `init` only once for a **new** store.
For an existing store, keep the key and database together and check its ACL
before reuse. The tasks never initialize a store.

```powershell
$python = (Get-Command python.exe).Source  # CPython 3.14+ with compression.zstd
$store = Join-Path $env:LOCALAPPDATA 'agent-history\originals'
$config = Join-Path $env:LOCALAPPDATA 'agent-history\provider-archive.json'
& $python -IB .\bin\provider-archive init $store
.\windows\provider-archive.ps1 Install $store $config $python -WhatIf
.\windows\provider-archive.ps1 Install $store $config $python
```

Install registers or updates two limited, below-normal Task Scheduler jobs for
this user. Both start at logon and repeat while signed in. They launch through
`conhost.exe --headless` to avoid a console flash. The host can return zero even
when PowerShell fails. Check the receipt with `status` for actual coverage or run
the script with `Monitor` instead of `Install` for a console check.

Capture checks every 15 minutes using the same daily and prune-mark rules as
macOS. If capture saves a file and check sees a later append, the receipt
counts it as pending but coverage holds as of capture. A file that changes
during capture or is locked brings the next wake forward. So does an item
first seen by check, including a new session, sidecar, media file or T3 row.
Early retries check the inventory seal and verify newly written revisions.
The daily scan still verifies every revision on its original schedule.
A lost pending item is a coverage failure.

Optional `deferWhileRunning` process names (without `.exe`) in the config
pause capture without refreshing the receipt and silence all popups.

Monitor checks every five minutes. The scheduled monitor gives a missing or
stale receipt one wake (15 minutes) to recover at logon. It reports PENDING
for up to two hours with the capture lock held. Stale and running share a
clock. When a deferral ends, Monitor resumes after a gap longer than
15 minutes, or its first run since GREEN finds a pending retry, capture gets
a fresh wake. The 24-hour outage limit includes
repeated deferrals but excludes those gaps in monitoring. A completed
capture with new items awaiting retry restarts that limit. A retry turns
RED when the same item misses three consecutive captures or a pending
retry gets no new receipt for an hour. A missing store, failed run or other
loss is RED immediately. While a listed program runs, RED stays silent. The monitor
records the current condition and last alert in `<config>.monitor.json` beside
the private config. It shows a timed popup once per problem and clears the
record on GREEN. Disable both Provider archive tasks to pause them.

Windows short scans reuse a verified file at the same relative path, size and
modification time. They apply the same two-second guard and seven-day full
read as POSIX. A same-size edit with restored timestamps can go undetected
until the full read. Python decodes zstd before hashing. Readers share read,
write and delete access so the provider can append or rotate.
SQLite serializes a read-only transaction with committed WAL pages,
preserving the database header. Allow memory for one conversation database.
The POSIX backup command and its mount jobs remain separate.

### Short and full scans

- On POSIX a short scan walks the roots again. It reuses a verified revision only at the
  same relative path with matching device, inode, size, ctime and mtime. Neon checks
  the database and WAL together. Changes, missing signatures, a clock rollback and
  files modified within two seconds of the previous read force a reread. T3 and
  history queries and verification of every stored revision still run every time.
- A full scan reads all sources. The first scan and the first scan due after
  `fullReadSeconds` (default seven days, zero for every scan) are full. Capture and
  check share this schedule. A short scan cannot detect silent source corruption
  that leaves the signature unchanged. Neither scan can prove coverage of files
  created and erased between observations.

The first scan of a version 1 store reads everything and upgrades the inventory
in place. Use the updated tool for that store afterward. The keyed seal covers
scan state and revisions. A transaction commits them together with any new blocks
after verification. An interruption rolls the transaction back. A partial scan
keeps readable originals and reports gaps. Register a trusted recovery directory
as another root with the same provider, origin, owner and account. A verified
session or sidecar absent from those roots counts as `archivedOnly`. So does a second
copy with the same session ID: two different copies count as `conflicts` while both
exist, and each stays archived under its own path. A torn session or sidecar counts as
`torn` while it exists. It expires like the others once a later scan found it unchanged
after its capture. Gone before that it stays `missing`, because its writer may have
been in the middle of a line. Archived
sessions also satisfy matching native and history references. Empty inputs,
unavailable roots, unresolved retries, shorter files and other missing items
still fail. Returning files are read again.

`filesRead` and `filesUnchanged` count provider files read and reused respectively
(a Neon database with its WAL counts once). Reuse contributes no `sourceBytes`.
`changedWhileRead` counts files that changed during a completed read. On POSIX capture keeps
the bytes and the next scan reads the file again. The third consecutive change and
each further change also count as `unverified`, as does disappearance before a
verified read. Other gaps such as torn records, pending bytes or an unstable database
snapshot still fail immediately. Older receipts have no breakdown. Treat an absent
`changedWhileRead` as zero and keep any reported failures.

Budget for source growth, old revisions, scratch space and a separate restore.

Only coverage counts go to stdout on a scan. Exit 1 means incomplete (including
unavailable, skipped, pending, stale or unresolved data), 2 means failure. Unbound
native sessions can be standalone CLI use. Review those counts separately. Send
only integers to a coverage ledger. Never export the database, digests or identifiers
to telemetry. The archive is private plaintext, including any sensitive text already
inside conversations. Use an encrypted local volume and the encrypted off-site
repository. Keep profile exclusions intact, including all provider credential stores.

Back up the **whole export directory** in a snapshot mount covered by `paths`.
Require `originals.sqlite` and the 32-byte `inventory.key` in `mustExist` after
the first capture. Keep any SQLite journal alongside the database. Retain every
snapshot. Restore the directory from restic into a new private location, as its owner.
If a snapshot caught a write, allow SQLite to recover its journal on that private
copy before verification. Compare revision counts with the capture receipt for
that snapshot. A self-consistent older copy alone cannot prove freshness.

```sh
"$tool" verify "$restored_store"
"$tool" restore "$restored_store" "$new_private_directory"
python3 -IB tests/originals.test.py
```

Verify checks every revision and block. Restore also writes each revision as a
numbered file with a JSON manifest giving its scope, kind, ID and original relative
path. It never writes through a path supplied by a transcript. Discard incomplete
restore output and retry into a fresh directory. Stop the new jobs to roll back,
retaining the export, key and encrypted copies.
