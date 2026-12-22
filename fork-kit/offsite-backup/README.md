# offsite-backup: an encrypted off-site copy of what cannot be made again

`offsite-backup run` sends one encrypted backup of this machine's data to an off-site
[restic](https://restic.net) repository (any restic backend; with `rclone:` any rclone remote, for example a
cloud drive). restic encrypts before upload: the remote only ever holds encrypted packs. The kit names no
machine, path or account: those live in the private machine file (fork-kit/common/README.md, The machine file).

Used from a copy installed by hand for now (`/usr/local/libexec/offsite-backup/current`, the unit's path); the
installer comes in its own pull request.

## What one run does

1. Takes the run lock (a second run at the same time stops with exit 75).
2. For each `snapshots` entry, picks the newest read-only btrfs snapshot of that mount made by the snapshot job
   (btrbk names like `@home.20261222T0300`). Older than `maxAgeHours`, or none: refuses (the snapshot job is down).
3. Checks every `mustExist` file in those snapshots: missing, or smaller than `minBytes`: refuses. An empty or
   replaced source never becomes a "successful" backup.
4. In a private mount namespace, binds each snapshot read-only over its mount and runs `restic backup` of `paths`
   (with `exclude`, `--one-file-system`, `--exclude-caches`, `--limit-upload limitUploadKiB`). Every file of one
   mount comes from the same instant, so a live SQLite database and its `-wal` file are copied as one consistent
   (crash-safe) state, never as a raw copy of a file that changes while it is read. Paths outside the configured
   mounts (for example `/etc`) are read live.
5. Only when restic saved a complete snapshot: writes the stamp file. restic exit 3 (some files could not be read)
   counts as failed.

The run never creates the repository (a lost or deleted repository fails the run, loudly), and has no forget,
prune or delete path: retention is everything, until the owner prunes by hand.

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

## Prove a restore

`offsite-backup verify [path ...]` restores the paths (default `verifyPaths`) of the newest backup into a
temporary folder under `/var/tmp`, compares each file's sha256 with the snapshot it was made from (still on disk
while the snapshot job keeps it), opens each restored SQLite database (`PRAGMA quick_check`) and reads each
`.sql.gz` dump to its end, then removes the folder. Pick small paths: it downloads them.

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

| Key                                 | Default                                                                                         | Meaning                                                            |
| ----------------------------------- | ----------------------------------------------------------------------------------------------- | ------------------------------------------------------------------ |
| `repository`                        | required                                                                                        | restic repository                                                  |
| `passwordFile`                      | required                                                                                        | `file:<path>` of the repository password (root-only, 0600)         |
| `rcloneConfig`                      | none                                                                                            | rclone config for an `rclone:` repository (root-only, 0600)        |
| `cacheDir`, `stampFile`, `lockFile` | `/var/cache/offsite-backup`, `/var/lib/offsite-backup/last-ok`, `/run/lock/offsite-backup.lock` |                                                                    |
| `host`                              | system host name                                                                                | host name recorded in the snapshots                                |
| `snapshots`                         | `[]`                                                                                            | `{mount, dir, prefix, maxAgeHours}` per mount read from a snapshot |
| `paths`, `exclude`                  | required, `[]`                                                                                  | what to back up, restic exclude patterns                           |
| `mustExist`                         | `[]`                                                                                            | `{path, minBytes}` files without which a run refuses               |
| `verifyPaths`                       | `[]`                                                                                            | what `verify` restores by default                                  |
| `limitUploadKiB`                    | required                                                                                        | upload limit in KiB/s, so the machine and its network stay usable  |
| `packSizeMiB`                       | 64                                                                                              | restic pack size (fewer, bigger files on the remote)               |

## Limits

A plain cloud drive has no write-once lock: whoever has root on the machine that holds the remote's token can
delete the backup. Keep that token on one machine only, keep the cloud drive's own trash, and use a remote with
object lock where that matters.

Tests: `python3 -I -B fork-kit/offsite-backup/tests/offsite.test.py` (fake restic, unshare and mount; no root).
