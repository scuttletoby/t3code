/**
 * Fork (supervisor, fork issue 1627, steps 4-5): what the supervisor judged and whom it told, as
 * `wait_list` shows it. The server keeps the last tick's rows in a state file, so a reader never
 * waits on a tick.
 */
import * as Schema from "effect/Schema";

import { NonNegativeInt } from "./baseSchemas.ts";

export const ForkSupervisorEventKind = Schema.Literals([
  "target_failed",
  "target_gone",
  "ended_no_report",
  "report_undelivered",
  "child_dead",
  "child_silent",
  "wait_orphaned",
  "wait_cycle",
  "checks_cancelled",
  "task_looping",
  "report_mismatch",
]);
export type ForkSupervisorEventKind = typeof ForkSupervisorEventKind.Type;

/** One event the judge gave, and whether the dry run would send it now. */
export const ForkSupervisorRow = Schema.Struct({
  kind: ForkSupervisorEventKind,
  /** `thread:<id>`, `wait:<id>`, `watch:<id>`, `pr:<id>` or `cycle:<ids>`. */
  subject: Schema.String,
  /** The thread it would wake; absent: the next level up decides. */
  notify: Schema.optionalKey(Schema.String),
  evidence: Schema.String,
  /** One delivery per key. */
  key: Schema.String,
  /** A report event's delegated task. */
  task: Schema.optionalKey(Schema.String),
  /** The step only a person can take, in plain words; absent: agents can handle it (no card). */
  person: Schema.optionalKey(Schema.String),
  /** Ticks in a row the judge has given this key, this one included. */
  ticks: NonNegativeInt,
  /** Seen on two ticks in a row and not held: told now, unless it was told before. */
  wouldSend: Schema.Boolean,
  /**
   * How far up the ladder it went: 1 the thread to wake, 2 the thread a person reads for it, 3 the
   * owner ("Waiting on you" and a push); `told` the threads told, in order. Absent: not told.
   */
  level: Schema.optionalKey(Schema.Literals([1, 2, 3])),
  told: Schema.optionalKey(Schema.Array(Schema.String)),
  /** Why it is held, e.g. the thread to wake is running (its turn's end reads its results). */
  held: Schema.optionalKey(Schema.String),
  /** The threads it names, for a reader's own rows. */
  threads: Schema.Array(Schema.String),
  /** The projects of those threads, for a project-wide read. */
  projects: Schema.Array(Schema.String),
});
export type ForkSupervisorRow = typeof ForkSupervisorRow.Type;

/** Per thread kind: the measured largest real gap, and the flat ticks that make a run silent. */
export const ForkSupervisorSilence = Schema.Struct({
  kind: Schema.String,
  /** Flat streaks of this kind that ended in progress; kept across restarts, so it only grows. */
  gaps: NonNegativeInt,
  largestGap: NonNegativeInt,
  /** Absent until enough gaps are measured: a kind without it is never silent. */
  silentAfter: Schema.optionalKey(NonNegativeInt),
});
export type ForkSupervisorSilence = typeof ForkSupervisorSilence.Type;

export const ForkSupervisorDryRun = Schema.Struct({
  /** True: nothing was told (a file from before step 5). */
  dryRun: Schema.Boolean,
  /** The server's clock at the tick (ms). */
  tickedAt: NonNegativeInt,
  tick: NonNegativeInt,
  /** The tick is older than a few intervals: the supervisor stopped or the server is busy. */
  stale: Schema.optionalKey(Schema.Boolean),
  /** Sources that could not be read on this tick, e.g. `links`; nothing is claimed from them. */
  unread: Schema.Array(Schema.String),
  rows: Schema.Array(ForkSupervisorRow),
  silence: Schema.Array(ForkSupervisorSilence),
});
export type ForkSupervisorDryRun = typeof ForkSupervisorDryRun.Type;
