# log-archive: keep sealed local trace and provider logs

The optional server writer and the per-user collector work together. Use a single T3
writer per log directory on a local POSIX filesystem supporting hard links, SQLite WAL
and directory sync. The default is off. Only enable it where these logs may be kept
privately. The provider feed is the logger's persisted output, including its existing
filtering and size limits. It does not replace the original session vault.

## Fleet check and rollout

Run the following as each active T3 service account, including desktop hosts. Use the
normal local release checkout and a matching server build. For a nondefault logs
directory add `--logs /absolute/logs` to **both** commands. The provider directory
must be its `provider` child. A different trace parent needs its own deployment.
Do not point two collectors at the same archive.

```sh
python3 fork-kit/log-archive/bin/log-archive-user-install --dry-run
python3 fork-kit/log-archive/bin/log-archive-user-install
```

The first command only inventories. For a read-only fleet pass, run
`python3 -IB - inventory < fork-kit/log-archive/bin/archive.py` over each approved
user's existing connection. Keep a row per expected account even when unreachable.
Record logs present, enabled marker, writer database, collector inventory, legacy
index count and missing prefixes. An empty old index proves nothing about workload.
An unreachable account is unknown. No credentials, names or log records belong in reports.

List the kit in fork-align's
[`userKits`](../gardener/README.md#fork-align-every-repository-and-machine-on-the-latest-release)
(`{ "dir": "log-archive" }`, with `"args": ["--logs", "~/logs"]` for a nondefault
directory). The collector then follows each release. A server release brings only the
writer, so a host that is not listed needs the second command by hand, before the new
writer starts (#3406).

The installer leaves the server running. In this order it:

1. asks everything that can refuse: the platform, the log directory, systemd, the
   existing job. Nothing is changed yet.
2. copies the collector into a folder named for its content hash. Older copies stay.
3. has the new copy provision the private marker directory and the version-1
   `producer.sqlite`. Existing receipts are kept. A newer schema refuses the install.
4. moves the job to the new copy.

An error puts the job back as it was. After a stop half-way, run it again. An update
leaves a job that is off as it is. A first install that fails in step 4 leaves the
empty queue in place. A server started after that seals into it, loses nothing and
raises the alarm below until the install works.

On macOS, when the previous job cannot be stopped after the new one is loaded, the
install fails and both stay. They share one lock. Run it again. Windows is refused
(#3279).

The existing polling command keeps running on the timer until **both** trace and
provider have reported. Each stream without a heartbeat row reports
`waiting-for-first-writer`. Waiting alone passes health, but **without an old
collector nothing is archived until the writer runs**. Check the install output.
Keep the old command, archive and backup policy in place. The scheduled job drains
receipts even during startup and runs both collectors on the first healthy pass.
A duplicate across archives is possible. If a writer later stops or its heartbeat
expires, the service fails and runs the old command again if available.

On Linux the drop-in wraps a single plain `ExecStart` from the user service and
keeps the existing timer. Check for local unit conditions that could skip the job.
On macOS the installer loads a versioned `local.t3-log-archive.receipts-*` LaunchAgent
in the signed-in user's GUI domain before retiring the previous job. It keeps the
original plist in the kit installation directory for retries and rollback.

```sh
python3 -IB fork-kit/log-archive/bin/archive.py health
python3 -IB fork-kit/log-archive/bin/archive.py audit
```

Health checks the current writer heartbeats and outage markers alongside the last
collector result. It fails if that result is ten minutes old. It exposes only counts,
UTC dates and fixed states. Pass the same `--logs` option to health and audit.
On Linux, keep the service and timer in the existing Gardener units check and unit-watch user scope. The service fails on
current outage, pressure, backlog, missing objects or recent loss. The normal
unit-watch hold and deduplication apply. On a desktop read health over the existing
fleet connection. Check the first two scheduled runs and run audit before acceptance.
Audit also decompresses all retained v2 objects and verifies their full hashes.
Both audit and collect take the collector lock and can publish and expire objects.

## What survives

- The private marker is `.archive-v1` under the log directory. The writer pins the
  inode there, appends through that link and syncs before recording a byte range in
  `producer.sqlite`. Every stream has a monotone generation. The global receipt
  sequence includes zero-byte eviction records. Reopening an idle file continues
  from its last sealed position. The collector reads just that range through one
  descriptor. It never follows numbered files or looks up a live basename.
- The writer scans existing logs, including staged rotations, and seals one file
  per event-loop turn in the background. Each seal commits independently. Rotation
  and retention check the actual file even if the scan has yet to reach it. The
  writer checks idle files every minute and seals on rotation, UTC change and
  shutdown. After a crash the next startup resumes at each committed offset.
  A stopped writer or missed heartbeat leaves an incomplete date.
  In-memory records can be lost on abrupt exit. No claim is made about events
  before logging, or dates predating the writer.
- Each producer records first and last heartbeat and append activity per UTC day.
  A live writer without appends reports no workload. Appends without a size rotation
  report no rotations. These are log writes, not an independent count of user runs.
  Check the rolling 30 UTC dates in `incomplete` even on a healthy run. Historical
  gaps remain visible without permanently failing a recovered service.
- Store objects in `~/.local/share/t3-log-archive/v2/{trace,provider}/SEQ.gz` under
  private directories. Verify a synced part by decompressing it, link without
  replacement, sync the directory, commit the independent inventory, then acknowledge
  with the digest. The next pass replays an interruption at any boundary. It checks
  directory entries against the inventory and the producer on every pass. Only
  acknowledged pins without a live name or unsealed tail can be released.
- Only v2 trace objects expire, 30 days after sealing. Keep receipts, cumulative
  counts, all provider objects and old archives. Legacy zstd index checks only
  establish matching filename prefixes. They cannot establish full content or
  coverage. No backup or snapshot settings change.
- The queue has no size limit. Refusing a receipt frees nothing, because the log
  already holds the bytes. It only stops rotation (#3404). Up to 256 copies run per
  pass. Under 8 GiB free the collector stops copying, reports pressure and fails.
  Waiting pins still use disk space, so repair the collector or free space. Never
  clear a queue to fix pressure.

## Alarms

- **No collector**: when the oldest receipt of a stream has waited through 30 minute
  checks, the writer creates `trace.uncollected` or `provider.uncollected` in the
  private directory and logs a warning. It removes the file when that receipt is
  collected. Nothing is lost while it is there.
- **Writer outage**: a `.outage` marker at least 30 minutes old.
- With `waitFor` enabled the supervisor puts both in `supervisor-alerts.json`, which
  the heartbeat kit sends to the owner. This needs no collector.
- **Stuck log**: the collector fails with `stuck` above 0 when a pinned log has more
  than 256 MiB that was never sealed. Logs rotate at about 10 MiB. Keep
  `T3CODE_TRACE_MAX_BYTES` well below 256 MiB.
- **Backlog**: `draining: true` means a pass copied objects without errors and fewer
  wait than before. That passes health. A backlog that does not shrink fails, and an
  audit needs all of it collected.

## When the archive is unavailable

- The server opts in only if the private directory exists at startup. The writer
  opens an existing version-1 database without waiting for a lock. A locked,
  missing or unprovisioned file gets another attempt once a minute. A damaged
  database or unsupported version stays off until server restart. While the
  archive is closed, ordinary rotation and provider age and size limits still
  protect the server disk. Files removed during that outage
  may have no archive copy. A private per-stream outage marker overrides even a
  recent heartbeat. An unsafe directory fails health without writing into it.
- A log that loses its last name before any receipt gets an empty `.late` file beside
  its pin. It names the stream, so the next start can still seal it. The collector
  fails on a pin that has neither a log name nor a row, and never deletes it.
- Update the kit first. Both writer versions can use the same provisioned file.
  An older collector can process existing receipts, but cannot prepare a missing
  or empty file for the new writer. If the private directory was absent at server
  startup, restart the server after provisioning.
- Once open, the writer requires a durable handoff before deleting any provider
  base, parked backup or overflow file. If sealing fails, rotation and removal wait
  up to 10 minutes for that file. After that they continue without the receipt. The
  pin keeps the bytes, the outage marker is set, and the seal is tried again every
  minute and after a restart. Only a file that cannot be pinned is lost to the
  archive. It records an `unpinned` gap. Failed startup seals retry every
  minute. A delayed seal does not count as lost data. The next seal starts
  at the last committed offset. A gap that cannot be recorded is retried
  before the next heartbeat.
  If even the marker cannot be created, the heartbeat expires after three minutes.
- If SQLite stays busy during collection, the scheduled pass exits cleanly with
  `busy: true`. The next pass resumes from committed copies and acknowledgements.
  A busy pass leaves the last health report in place, so prolonged contention
  still makes health stale. A manual audit needs a complete pass to succeed.
- On the next successful open the writer records the outage and picks up surviving
  log tails. It cannot restore overwritten files. Check incomplete dates after
  recovery.

## Recovery

1. Preserve the logs, pins, both databases **with their WAL files**, and the object
   tree together using a consistent snapshot. Restore space on both filesystems.
   Check the user service, timer and most recent health. Resolve permissions,
   missing mounts or a stopped writer before assuming there was no work.
2. Run `python3 -IB fork-kit/log-archive/bin/archive.py collect` as the same user.
   Repeat while the backlog is shrinking. An interrupted part is recreated.
   An existing final object must match the pinned bytes. Missing objects can be
   republished while the pin survives. A lost inventory can be rebuilt from the
   producer's acknowledgement hashes and matching objects.
3. For an unavailable pin and missing object, restore the exact sequence from a
   trusted snapshot. For a conflicting file, preserve it separately for diagnosis
   before restoring the verified copy. Never reset a sequence, delete an index to
   suppress an error or reuse the archive for a different writer. Unknown schemas
   require the matching release. Run audit and compare counts. Unrecoverable dates
   stay incomplete and require incident follow-up.
4. For a server downgrade, leave the schedule and queue in place. Check that the
   old collector runs on the next pass and expect an outage until the writer
   returns. Without an old collector, arrange polling before downgrading. For a
   full kit rollback, stop the writer during maintenance, drain the collector and
   restore the previous polling job before retiring the replacement. Preserve the
   private marker directory and its contents on the same filesystem.

## Focused tests

```sh
python3 -IB fork-kit/log-archive/tests/archive.test.py
python3 -IB fork-kit/log-archive/tests/install.test.py
vp test run apps/server/src/provider/forkLogArchive.test.ts
```
