/**
 * Fork (issue 860 S2): each pull request's judged heads for the loop detector, fed by the armed
 * sweep and by watched links (childPullRequestWatch.ts), and the head its parent let it go on after
 * (S6, the supervisor). A torn or unknown file reads as empty: that only delays a loop verdict, never
 * makes one up. A file from before the go-on heads reads as having none.
 */
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";

import { ServerConfig } from "../../config.ts";
import {
  STATE_FILE as ARMED_SWEEP_FILE,
  STATE_VERSION as ARMED_SWEEP_VERSION,
} from "../armedSweep/armedState.ts";

/** One head of a pull request whose checks all ended. */
export interface JudgedPush {
  readonly head: string;
  readonly result: "green" | "red";
  /** The checks that failed on it; empty when green. */
  readonly failures: ReadonlyArray<string>;
}

/** Judged heads kept per pull request, newest last: the loop detector looks at 3 or 4. */
const PUSHES_KEPT = 10;
/** Pull requests kept; the one changed longest ago goes first. */
const PULLS_KEPT = 500;
const LEDGER_FILE = "fork-head-ledger.json";
export const LEDGER_VERSION = 1;

export interface LedgerPull {
  readonly host: string;
  readonly repository: string;
  readonly number: number;
}

const ledgerKey = (pull: LedgerPull) =>
  `${pull.host}/${pull.repository}#${pull.number}`.toLowerCase();

/**
 * The head's newest result, as its newest push: a re-run's result replaces the head's earlier one,
 * and a head pushed again (back to an older commit) moves to the end.
 */
export function recordPush(
  pushes: ReadonlyArray<JudgedPush>,
  push: JudgedPush,
): ReadonlyArray<JudgedPush> {
  return [...pushes.filter((entry) => entry.head !== push.head), push].slice(-PUSHES_KEPT);
}

export const samePush = (a: JudgedPush, b: JudgedPush) =>
  a.head === b.head &&
  a.result === b.result &&
  a.failures.length === b.failures.length &&
  a.failures.every((failure, index) => failure === b.failures[index]);

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const isText = (value: unknown): value is string => typeof value === "string" && value.length > 0;

/** A bad entry is dropped alone. */
function pushesOf(raw: unknown): ReadonlyArray<JudgedPush> {
  if (!Array.isArray(raw)) return [];
  return raw
    .flatMap((entry): JudgedPush[] =>
      isRecord(entry) &&
      isText(entry.head) &&
      (entry.result === "green" || entry.result === "red") &&
      Array.isArray(entry.failures)
        ? [{ head: entry.head, result: entry.result, failures: entry.failures.filter(isText) }]
        : [],
    )
    .slice(-PUSHES_KEPT);
}

const parse = (text: string): unknown => {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
};

interface ReadLedger {
  readonly pulls: Map<string, ReadonlyArray<JudgedPush>>;
  readonly continued: Map<string, string>;
  /** Why it starts empty, for the log; null when it read. */
  readonly warning: string | null;
}

function readLedger(text: string): ReadLedger {
  const raw = parse(text);
  if (!isRecord(raw) || raw.version !== LEDGER_VERSION) {
    return {
      pulls: new Map(),
      continued: new Map(),
      warning: `the head ledger is ${isRecord(raw) ? `version ${String(raw.version)}` : "not readable"}; starting empty`,
    };
  }
  const pulls = new Map<string, ReadonlyArray<JudgedPush>>();
  if (isRecord(raw.pulls)) {
    for (const [key, value] of Object.entries(raw.pulls)) {
      const pushes = pushesOf(value);
      if (pushes.length > 0) pulls.set(key, pushes);
    }
  }
  const continued = new Map<string, string>();
  if (isRecord(raw.continued)) {
    for (const [key, head] of Object.entries(raw.continued)) {
      if (isText(head) && pulls.has(key)) continued.set(key, head);
    }
  }
  return { pulls, continued, warning: null };
}

/** The judged heads the armed sweep's state file kept before this ledger (github.com only). */
function importArmedSweep(text: string | null): Map<string, ReadonlyArray<JudgedPush>> {
  const pulls = new Map<string, ReadonlyArray<JudgedPush>>();
  const raw = text === null ? null : parse(text);
  if (!isRecord(raw) || raw.version !== ARMED_SWEEP_VERSION || !isRecord(raw.tracked)) return pulls;
  for (const entry of Object.values(raw.tracked)) {
    if (!isRecord(entry) || !isText(entry.repository) || !Number.isSafeInteger(entry.number)) {
      continue;
    }
    const pushes = pushesOf(entry.pushes);
    if (pushes.length === 0) continue;
    const key = ledgerKey({
      host: "github.com",
      repository: entry.repository,
      number: entry.number as number,
    });
    pulls.set(key, pushes);
  }
  return pulls;
}

function writeLedger(
  pulls: ReadonlyMap<string, ReadonlyArray<JudgedPush>>,
  continued: ReadonlyMap<string, string>,
): string {
  const ledger = {
    version: LEDGER_VERSION,
    pulls: Object.fromEntries(pulls),
    continued: Object.fromEntries(continued),
  };
  return `${JSON.stringify(ledger, null, 2)}\n`;
}

export class HeadLedger extends Context.Service<
  HeadLedger,
  {
    /** The pull request's judged heads, oldest first. */
    readonly pushes: (pull: LedgerPull) => Effect.Effect<ReadonlyArray<JudgedPush>>;
    /** Adds the head's judged result (see {@link recordPush}); the same result again writes nothing. */
    readonly record: (pull: LedgerPull, push: JudgedPush) => Effect.Effect<void>;
    /** The head the parent let the pull request's task go on after; undefined: none. */
    readonly continuedAfter: (pull: LedgerPull) => Effect.Effect<string | undefined>;
    /** Keeps the go-on head of a pull request with judged heads; the same head again writes nothing. */
    readonly recordContinue: (pull: LedgerPull, head: string) => Effect.Effect<void>;
  }
>()("t3/fork/budgets/headLedger") {}

export class HeadLedgerFileError extends Schema.TaggedError<HeadLedgerFileError>()(
  "HeadLedgerFileError",
  {
    reason: Schema.Literals(["unreadable", "unwritable"]),
    file: Schema.String,
    detail: Schema.String,
  },
) {
  override get message(): string {
    return `${this.file} is ${this.reason}: ${this.detail}`;
  }
}

export interface LedgerFiles {
  /** The ledger's text; null: no file. */
  readonly read: Effect.Effect<string | null, HeadLedgerFileError>;
  /** The armed sweep's state file, imported when there is no ledger yet. */
  readonly readArmedSweep: Effect.Effect<string | null, HeadLedgerFileError>;
  readonly write: (text: string) => Effect.Effect<void, HeadLedgerFileError>;
}

export const make = Effect.fn("HeadLedger.make")(function* (files: LedgerFiles) {
  const lock = yield* Semaphore.make(1);
  // Undefined: there is a file, but it could not be read.
  const text = yield* files.read.pipe(
    Effect.catch((error) =>
      Effect.logWarning("head ledger: not readable; starting empty, never written", {
        error: error.message,
      }).pipe(Effect.as(undefined)),
    ),
  );
  // A file that could not be read may hold what this run never saw: it is left as it is.
  const writable = text !== undefined;
  const save = () =>
    writable
      ? files.write(writeLedger(pulls, continued)).pipe(
          // Kept in memory: the next change writes it all again.
          Effect.catch((error) =>
            Effect.logWarning("head ledger: not written", { error: error.message }),
          ),
        )
      : Effect.void;
  let pulls: Map<string, ReadonlyArray<JudgedPush>>;
  let continued = new Map<string, string>();
  if (text === undefined) {
    pulls = new Map();
  } else if (text === null) {
    // Only when there is no ledger at all, so the import happens once.
    pulls = importArmedSweep(yield* files.readArmedSweep.pipe(Effect.orElseSucceed(() => null)));
    if (pulls.size > 0) yield* save();
  } else {
    const read = readLedger(text);
    if (read.warning !== null) yield* Effect.logWarning(`head ledger: ${read.warning}`);
    pulls = read.pulls;
    continued = read.continued;
  }

  const pushes = (pull: LedgerPull) => Effect.sync(() => pulls.get(ledgerKey(pull)) ?? []);
  const record = Effect.fn("HeadLedger.record")(function* (pull: LedgerPull, push: JudgedPush) {
    yield* lock.withPermits(1)(
      Effect.suspend(() => {
        const key = ledgerKey(pull);
        const before = pulls.get(key) ?? [];
        const after = recordPush(before, push);
        if (
          after.length === before.length &&
          after.every((entry, i) => samePush(entry, before[i]!))
        ) {
          return Effect.void;
        }
        pulls.delete(key);
        pulls.set(key, after);
        for (const oldest of pulls.keys()) {
          if (pulls.size <= PULLS_KEPT) break;
          pulls.delete(oldest);
          continued.delete(oldest);
        }
        return save();
      }),
    );
  });
  const continuedAfter = (pull: LedgerPull) => Effect.sync(() => continued.get(ledgerKey(pull)));
  const recordContinue = Effect.fn("HeadLedger.recordContinue")(function* (
    pull: LedgerPull,
    head: string,
  ) {
    yield* lock.withPermits(1)(
      Effect.suspend(() => {
        const key = ledgerKey(pull);
        const full = head.trim().toLowerCase();
        if (!pulls.has(key) || continued.get(key) === full) return Effect.void;
        continued.set(key, full);
        return save();
      }),
    );
  });
  return HeadLedger.of({ pushes, record, continuedAfter, recordContinue });
});

/** The ledger file beside the server's other state; layers memoize by reference, so one per server. */
export const layer = Layer.effect(
  HeadLedger,
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const { stateDir } = yield* ServerConfig;
    const readText = (file: string) =>
      fs.readFileString(path.join(stateDir, file)).pipe(
        Effect.map((text): string | null => text),
        Effect.catchIf(
          (error) => error._tag === "PlatformError" && error.reason._tag === "NotFound",
          () => Effect.succeed(null),
        ),
        Effect.mapError(
          (error) => new HeadLedgerFileError({ reason: "unreadable", file, detail: error.message }),
        ),
      );
    return yield* make({
      read: readText(LEDGER_FILE),
      readArmedSweep: readText(ARMED_SWEEP_FILE),
      write: (contents) =>
        writeFileStringAtomically({ filePath: path.join(stateDir, LEDGER_FILE), contents }).pipe(
          Effect.provideService(FileSystem.FileSystem, fs),
          Effect.provideService(Path.Path, path),
          Effect.mapError(
            (error) =>
              new HeadLedgerFileError({
                reason: "unwritable",
                file: LEDGER_FILE,
                detail: error.message,
              }),
          ),
        ),
    });
  }),
);

/** No file: for tests. */
export const layerMemory = Layer.effect(
  HeadLedger,
  make({
    read: Effect.succeed(null),
    readArmedSweep: Effect.succeed(null),
    write: () => Effect.void,
  }),
);
