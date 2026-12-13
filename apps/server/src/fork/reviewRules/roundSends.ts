/**
 * Fork: the review round's sends (roundRun.ts) in `<stateDir>/review-round-sends.json`: one record per step (a fix:
 * per head and finding set), naming the one thread it goes to and whether it went. A record still `pending` after a
 * restart is sent again on start. A missing or unreadable file is none known; the newest 500 are kept, and every
 * pending one. A failed write is only logged: the message ids still keep a receiver from hearing one message twice.
 */
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";

const ROUND_SENDS_FILE = "review-round-sends.json";
/** The most records kept; the oldest go first. */
const MAX_ROUND_SENDS = 500;

const RoundSendRecordSchema = Schema.Struct({
  /** The record's key: the step's key, and for a fix the hash of its finding set too. */
  key: Schema.String,
  /** The message ids are `<idKey>:<receiver>`: per head, so a receiver hears one head's step once. */
  idKey: Schema.String,
  projectId: Schema.String,
  pr: Schema.Number,
  /** The head the step judged; null (an owner step with no pull request read): not checked before a retry. */
  head: Schema.NullOr(Schema.String),
  /** The lens thread whose report took the step: the reads after a restart are made as it. */
  reporter: Schema.String,
  /** The orchestrator: it relays a fix the writer cannot get. */
  parent: Schema.String,
  role: Schema.Literals(["writer", "parent"]),
  to: Schema.String,
  text: Schema.String,
  /** A fix: its round and cap and the writer's message, for the parent's relay. */
  fix: Schema.NullOr(
    Schema.Struct({ round: Schema.Number, cap: Schema.Number, message: Schema.String }),
  ),
  /**
   * pending: still to send (an arm step: lens_arm may still run, and a restart only tells the parent); sent; dropped:
   * the head moved first; failed: no receiver could be reached; armed: T3 ran lens_arm for the parent, nothing sent.
   */
  state: Schema.Literals(["pending", "sent", "dropped", "failed", "armed"]),
});
export type RoundSendRecord = typeof RoundSendRecordSchema.Type;

const StoreFile = Schema.Struct({
  version: Schema.Literal(1),
  sends: Schema.Array(RoundSendRecordSchema),
});
const decodeFile = Schema.decodeUnknownOption(Schema.fromJsonString(StoreFile));
const encodeFile = Schema.encodeEffect(Schema.fromJsonString(StoreFile));

/** The newest {@link MAX_ROUND_SENDS}, but never a `pending` record: its send still runs, or a restart resumes it. */
function trimmed(sends: ReadonlyArray<RoundSendRecord>): ReadonlyArray<RoundSendRecord> {
  let over = sends.length - MAX_ROUND_SENDS;
  if (over <= 0) return sends;
  return sends.filter((record) => {
    if (over > 0 && record.state !== "pending") {
      over--;
      return false;
    }
    return true;
  });
}

export interface RoundSendStore {
  /** Every record kept, the newest last. */
  readonly list: Effect.Effect<ReadonlyArray<RoundSendRecord>>;
  /** Adds or replaces (same key) one record, as the newest. */
  readonly put: (record: RoundSendRecord) => Effect.Effect<void>;
}

export const make = Effect.fn("RoundSends.make")(function* (stateDir: string) {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const filePath = path.join(stateDir, ROUND_SENDS_FILE);
  const lock = yield* Semaphore.make(1);

  const read = Effect.gen(function* () {
    const text = yield* fs.readFileString(filePath).pipe(Effect.option);
    if (text._tag === "None") return [] as ReadonlyArray<RoundSendRecord>;
    const file = decodeFile(text.value);
    if (file._tag === "None") {
      yield* Effect.logWarning(
        `review rounds: ${ROUND_SENDS_FILE} cannot be read; it starts as no sends known (a step is sent again by its next report)`,
      );
      return [] as ReadonlyArray<RoundSendRecord>;
    }
    return file.value.sends;
  });

  // A write once begun finishes, also when the server stops: never a temp folder left behind or a write after the stop.
  const put = (record: RoundSendRecord) =>
    lock.withPermits(1)(
      Effect.uninterruptible(
        Effect.gen(function* () {
          const sends = [...(yield* read).filter((r) => r.key !== record.key), record];
          yield* encodeFile({ version: 1, sends: trimmed(sends) }).pipe(
            Effect.flatMap((contents) => writeFileStringAtomically({ filePath, contents })),
            Effect.provideService(FileSystem.FileSystem, fs),
            Effect.provideService(Path.Path, path),
            Effect.catch((error) =>
              Effect.logWarning(`review rounds: ${ROUND_SENDS_FILE} not written: ${String(error)}`),
            ),
          );
        }),
      ),
    );

  return { list: lock.withPermits(1)(read), put } satisfies RoundSendStore;
});
