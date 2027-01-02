/**
 * Fork (supervisor steps 4-5, issue 1627): the rows of a tick. A key is "would send" once the judge
 * gave it on two ticks in a row and the thread to wake is not running a turn whose end reads its
 * results anyway; the ladder (ladder.ts) tells it. The rows go to a state file, so a reader never
 * waits on a tick.
 */
import {
  type ForkSupervisorDryRun,
  ForkSupervisorDryRun as DryRunSchema,
  type ForkSupervisorRow,
  ForkSupervisorSilence,
} from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Schema from "effect/Schema";

import type { SupervisorEvent, SupervisorEventKind } from "./judge.ts";

/** In the server's state directory. */
export const DRY_RUN_FILE = "supervisor-dry-run.json";
/** Between two supervisor ticks. */
export const TICK_INTERVAL_MS = 60_000;

/** Ticks in a row before a key would be sent. */
const SEND_AFTER_TICKS = 2;
/** A file older than this many intervals is stale: the supervisor stopped, or the server is stuck. */
const STALE_AFTER_INTERVALS = 3;

/** What the parent's own turn end delivers: held while the parent runs. */
export const HELD_WHILE_RUNNING: ReadonlySet<SupervisorEventKind> = new Set<SupervisorEventKind>([
  "report_undelivered",
  "ended_no_report",
  "target_gone",
]);

/**
 * A report check is shown, never told: its false alarms are seen in the rows first, and telling
 * the parent is its own step (fork issue 810, step 5).
 */
const REPORT_CHECK_SHOWN_ONLY = "a report check is shown here, not told to the parent yet";

/** Thread ids a subject names. */
const subjectThreads = (subject: string): ReadonlyArray<string> =>
  subject.startsWith("thread:")
    ? [subject.slice("thread:".length)]
    : subject.startsWith("cycle:")
      ? subject.slice("cycle:".length).split(",")
      : [];

export interface TickContext {
  readonly tick: number;
  readonly tickedAt: number;
  /** Threads whose newest run is running. */
  readonly running: ReadonlySet<string>;
  /** Parents whose finished results are in line for an agent slot: on their way, not lost. */
  readonly resultWaits?: ReadonlySet<string>;
  /** Threads that could not be read on this tick: they may be running. */
  readonly unreadThreads: ReadonlySet<string>;
  /** The waiter of each `wait:` and `watch:` subject. */
  readonly waiterOf: ReadonlyMap<string, string>;
  readonly projectOf: ReadonlyMap<string, string>;
  readonly unread: ReadonlyArray<string>;
  readonly silence: ReadonlyArray<ForkSupervisorSilence>;
}

/**
 * The ledger of ticks in a row per key, in memory only. After a restart, or a tick in between that
 * judged nothing (it failed, or the setting was off), every key starts again at one tick, so a row
 * would be sent later, never twice: step 5 keeps the sent keys.
 */
export function makeDryLedger() {
  let seen = new Map<string, number>();
  let lastTick = -1;
  let last: ForkSupervisorDryRun | undefined;

  const update = (
    events: ReadonlyArray<SupervisorEvent>,
    context: TickContext,
  ): ForkSupervisorDryRun => {
    // The same tick twice (a retried tick) gives the same rows, counted once.
    if (context.tick === lastTick && last !== undefined) return last;
    if (context.tick !== lastTick + 1) seen = new Map();
    const next = new Map<string, number>();
    const rows: ForkSupervisorRow[] = events.map((event) => {
      const ticks = (seen.get(event.key) ?? 0) + 1;
      next.set(event.key, ticks);
      const threads = [
        ...new Set([
          ...subjectThreads(event.subject),
          ...(context.waiterOf.has(event.subject) ? [context.waiterOf.get(event.subject)!] : []),
          ...(event.notify === undefined ? [] : [event.notify]),
        ]),
      ].toSorted();
      const projects = [
        ...new Set(threads.flatMap((id) => context.projectOf.get(id) ?? [])),
      ].toSorted();
      const held =
        event.kind === "report_mismatch"
          ? REPORT_CHECK_SHOWN_ONLY
          : event.notify === undefined || !HELD_WHILE_RUNNING.has(event.kind)
            ? undefined
            : context.running.has(event.notify)
              ? `${event.notify} is running; its turn's end reads its results`
              : context.resultWaits?.has(event.notify) === true
                ? `${event.notify} gets its results once an agent slot is free`
                : context.unreadThreads.has(event.notify)
                  ? `${event.notify} could not be read on this tick; it may be running`
                  : undefined;
      return {
        kind: event.kind,
        subject: event.subject,
        ...(event.notify === undefined ? {} : { notify: event.notify }),
        evidence: event.evidence,
        key: event.key,
        ...(event.task === undefined ? {} : { task: event.task }),
        ...(event.person === undefined ? {} : { person: event.person }),
        ticks,
        wouldSend: ticks >= SEND_AFTER_TICKS && held === undefined,
        ...(held === undefined ? {} : { held }),
        threads,
        projects,
      };
    });
    seen = next;
    lastTick = context.tick;
    last = {
      dryRun: true,
      tickedAt: context.tickedAt,
      tick: context.tick,
      unread: [...context.unread],
      rows,
      silence: [...context.silence],
    };
    return last;
  };

  return { update };
}

const decode = Schema.decodeUnknownOption(Schema.fromJsonString(DryRunSchema));
/** The dry run as the file's text. */
export const encodeDryRun = Schema.encodeEffect(Schema.fromJsonString(DryRunSchema));

const decodeSilence = Schema.decodeUnknownOption(
  Schema.fromJsonString(Schema.Struct({ silence: Schema.Array(ForkSupervisorSilence) })),
);

/**
 * The gaps measured before this start, to seed the sampler. None without a file or from one this
 * version cannot decode; a file that is there but cannot be read fails, so that the caller tries
 * again and does not write over gaps it never saw.
 */
export const readMeasuredSilence = Effect.fn("SupervisorDryRun.readMeasuredSilence")(function* (
  filePath: string,
) {
  const fs = yield* FileSystem.FileSystem;
  const text = yield* fs.readFileString(filePath).pipe(
    Effect.catchIf(
      (error) => error.reason._tag === "NotFound",
      () => Effect.succeed(""),
    ),
  );
  const stored = decodeSilence(text);
  return stored._tag === "None" ? [] : stored.value.silence;
});

/** The file's dry run, marked stale when its tick is old; undefined when absent or unreadable. */
export function parseDryRun(
  text: string,
  nowMs: number,
  intervalMs: number,
): ForkSupervisorDryRun | undefined {
  const run = decode(text);
  if (run._tag === "None") return undefined;
  return nowMs - run.value.tickedAt > STALE_AFTER_INTERVALS * intervalMs
    ? { ...run.value, stale: true }
    : run.value;
}

/** The file's dry run, for `wait_list`; undefined while there is none. */
export const readDryRun = Effect.fn("SupervisorDryRun.read")(function* (
  filePath: string,
  intervalMs: number = TICK_INTERVAL_MS,
) {
  const fs = yield* FileSystem.FileSystem;
  const text = yield* fs.readFileString(filePath).pipe(Effect.orElseSucceed(() => undefined));
  if (text === undefined) return undefined;
  return parseDryRun(text, yield* Clock.currentTimeMillis, intervalMs);
});

/** The rows a reader sees: those naming its thread, or with a project, those of the project. */
export function rowsFor(
  run: ForkSupervisorDryRun,
  reader: { readonly threadId: string } | { readonly projectId: string },
): ForkSupervisorDryRun {
  return {
    ...run,
    rows: run.rows.filter((row) =>
      "threadId" in reader
        ? row.threads.includes(reader.threadId)
        : row.projects.includes(reader.projectId),
    ),
  };
}
