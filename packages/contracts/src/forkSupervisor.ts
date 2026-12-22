/**
 * Fork (supervisor, fork issue 1627, step 4): what the supervisor's dry run would send, as
 * `wait_list` shows it. It sends nothing; the server keeps the last tick's rows
 * in a state file, so a reader never waits on a tick.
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
  /** Ticks in a row the judge has given this key, this one included. */
  ticks: NonNegativeInt,
  /** Seen on two ticks in a row and not held: what step 5 would send. */
  wouldSend: Schema.Boolean,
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
  /** Always true in this step: nothing is sent, woken or changed. */
  dryRun: Schema.Literal(true),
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
