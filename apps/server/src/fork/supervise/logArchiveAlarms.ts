// oxlint-disable effecttsgo/node-builtin-import -- two lstat calls per tick on the log archive's marker files
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";

interface LogArchiveAlarm {
  readonly kind: "trace" | "provider";
  readonly problem: "outage" | "uncollected";
  readonly since: number;
}

/** A restart or a short database lock sets the outage marker too, and clears it again. */
const OUTAGE_WAIT_MS = 30 * 60_000;

/**
 * The log archive's alarms for the owner's events, from the marker files of its writer
 * (packages/shared/src/forkLogArchive.ts). They need no collector on this machine: it may be the
 * part that is missing.
 */
export function readLogArchiveAlarms(logsDir: string, now: number): ReadonlyArray<LogArchiveAlarm> {
  const alarms: Array<LogArchiveAlarm> = [];
  for (const kind of ["trace", "provider"] as const) {
    for (const problem of ["outage", "uncollected"] as const) {
      try {
        const marker = NodePath.join(logsDir, ".archive-v1", `${kind}.${problem}`);
        const since = NodeFS.lstatSync(marker).mtimeMs;
        if (problem === "uncollected" || now - since >= OUTAGE_WAIT_MS)
          alarms.push({ kind, problem, since });
      } catch {
        // No marker, no alarm.
      }
    }
  }
  return alarms;
}
