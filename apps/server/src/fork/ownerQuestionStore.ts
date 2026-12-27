/**
 * Fork (issue 808): kept owner questions, one file per record at `<stateDir>/owner-questions/`. Only
 * a new id is ever inserted, so a replayed call never reopens an answered or withdrawn question; a
 * file that cannot be read is refused and kept, never overwritten.
 */
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import { OrchestrationV2UserInputQuestion } from "@t3tools/contracts/orchestrationV2";
import { ProviderUserInputAnswers } from "@t3tools/contracts/providerPolicy";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";

import { ServerConfig } from "../config.ts";
import {
  answerOwnerQuestion,
  type OwnerQuestionAnswerPlan,
  type OwnerQuestionRecord,
  type OwnerQuestionWithdrawReason,
  withdrawOwnerQuestion,
} from "./roleQuestion.ts";

const OWNER_QUESTIONS_DIRECTORY = "owner-questions";
const RECORD_VERSION = 1;
const ID_PREFIX = "owner-question:";
/** The ids `ownerQuestionId` makes; anything else names no record (and no file). */
const ID_PATTERN = /^owner-question:[0-9a-f]{32}$/;

/** A step that could not be done; nothing was changed. */
export class OwnerQuestionStoreError extends Schema.TaggedError<OwnerQuestionStoreError>()(
  "OwnerQuestionStoreError",
  {
    /** `unreadable`: the record's file exists but does not decode. `unwritable`: disk or permissions. */
    reason: Schema.Literals(["unreadable", "unwritable"]),
    detail: Schema.String,
  },
) {
  override get message(): string {
    return this.detail;
  }
}

type Open = OwnerQuestionRecord & { readonly status: "open" };

export type OwnerQuestionStoreAnswer =
  | OwnerQuestionAnswerPlan
  /** No record has this id. */
  | { readonly type: "refused"; readonly reason: "unknown_record" };

type Step<A> = Effect.Effect<A, OwnerQuestionStoreError>;

export class OwnerQuestionStore extends Context.Service<
  OwnerQuestionStore,
  {
    /**
     * Writes `record` only when no record has its id. Otherwise the stored record comes back as it
     * is, answered and withdrawn ones included, and nothing is written.
     */
    readonly insertNew: (
      record: Open,
    ) => Step<{ readonly record: OwnerQuestionRecord; readonly inserted: boolean }>;
    /** The record, or null when none has this id. */
    readonly get: (id: string) => Step<OwnerQuestionRecord | null>;
    /**
     * The owner's answer: the record is written answered before the plan (with the one message its
     * thread gets) comes back. Answered or withdrawn records are refused, unchanged.
     */
    readonly answer: (
      id: string,
      answers: ProviderUserInputAnswers,
      at: string,
    ) => Step<OwnerQuestionStoreAnswer>;
    /** The record after: an open one is withdrawn, a closed one stays as it is; null: no record. */
    readonly withdraw: (
      id: string,
      reason: OwnerQuestionWithdrawReason,
      at: string,
    ) => Step<OwnerQuestionRecord | null>;
    /** Every open record, oldest first. A file that cannot be read is left out (and logged). */
    readonly listOpen: Step<ReadonlyArray<Open>>;
  }
>()("t3/fork/ownerQuestionStore") {}

const Base = {
  v: Schema.Literal(RECORD_VERSION),
  id: Schema.String,
  threadId: ThreadId,
  role: Schema.Literals(["assistant", "orchestrator"]),
  toolCallId: Schema.String,
  questions: Schema.Array(OrchestrationV2UserInputQuestion),
  askedAt: Schema.String,
};

const RecordFile = Schema.Union([
  Schema.Struct({ ...Base, status: Schema.Literal("open") }),
  Schema.Struct({
    ...Base,
    status: Schema.Literal("answered"),
    answers: ProviderUserInputAnswers,
    answeredAt: Schema.String,
  }),
  Schema.Struct({
    ...Base,
    status: Schema.Literal("withdrawn"),
    reason: Schema.Literals(["thread_gone", "dismissed"]),
    withdrawnAt: Schema.String,
  }),
]);
const decodeRecordFile = Schema.decodeUnknownOption(RecordFile);

/** The record in `text`, or null when it cannot be trusted (not JSON, another version, another id). */
function decodeRecord(text: string, id: string): OwnerQuestionRecord | null {
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    return null;
  }
  const decoded = decodeRecordFile(raw);
  if (decoded._tag === "None" || decoded.value.id !== id) return null;
  const { v: _version, ...record } = decoded.value;
  return record;
}

const encodeRecord = (record: OwnerQuestionRecord): string =>
  `${JSON.stringify({ v: RECORD_VERSION, ...record }, null, 2)}\n`;

const unreadable = (id: string) =>
  new OwnerQuestionStoreError({
    reason: "unreadable",
    detail: `The owner question ${id} cannot be read; it is kept as it is and not changed.`,
  });

export const make = Effect.fn("OwnerQuestionStore.make")(function* (options: {
  readonly directory: string;
}) {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  // One step at a time: an insert must see the last write of its id.
  const lock = yield* Semaphore.make(1);

  const fileOf = (id: string) => path.join(options.directory, `${id.slice(ID_PREFIX.length)}.json`);

  /** The stored record, null when there is no file (or the id is not one), failed when unreadable. */
  const read = (id: string): Step<OwnerQuestionRecord | null> =>
    !ID_PATTERN.test(id)
      ? Effect.succeed(null)
      : fs.readFileString(fileOf(id)).pipe(
          Effect.map((text) => ({ found: true as const, record: decodeRecord(text, id) })),
          Effect.catchIf(
            (error) => error._tag === "PlatformError" && error.reason._tag === "NotFound",
            () => Effect.succeed({ found: false as const, record: null }),
          ),
          Effect.orElseSucceed(() => ({ found: true as const, record: null })),
          Effect.flatMap(({ found, record }) =>
            found && record === null
              ? Effect.logWarning("owner question store: a record cannot be read", { id }).pipe(
                  Effect.andThen(Effect.fail(unreadable(id))),
                )
              : Effect.succeed(record),
          ),
        );

  const write = (record: OwnerQuestionRecord): Step<void> =>
    writeFileStringAtomically({ filePath: fileOf(record.id), contents: encodeRecord(record) }).pipe(
      Effect.provideService(FileSystem.FileSystem, fs),
      Effect.provideService(Path.Path, path),
      Effect.mapError(
        () =>
          // oxlint-disable-next-line t3code/require-error-cause -- the message is all the reader may see; the fork kept it so before this rule.
          new OwnerQuestionStoreError({
            reason: "unwritable",
            detail: `The owner question ${record.id} cannot be written now (disk or permissions); nothing changed.`,
          }),
      ),
    );

  const locked = lock.withPermits(1);

  const insertNew: OwnerQuestionStore["Service"]["insertNew"] = (record) =>
    locked(
      Effect.gen(function* () {
        if (!ID_PATTERN.test(record.id)) return yield* unreadable(record.id);
        const stored = yield* read(record.id);
        if (stored !== null) return { record: stored, inserted: false };
        yield* write(record);
        return { record, inserted: true };
      }),
    );

  const answer: OwnerQuestionStore["Service"]["answer"] = (id, answers, at) =>
    locked(
      Effect.gen(function* () {
        const stored = yield* read(id);
        if (stored === null) return { type: "refused", reason: "unknown_record" } as const;
        const plan = answerOwnerQuestion(stored, answers, at);
        if (plan.type === "answered") yield* write(plan.record);
        return plan;
      }),
    );

  const withdraw: OwnerQuestionStore["Service"]["withdraw"] = (id, reason, at) =>
    locked(
      Effect.gen(function* () {
        const stored = yield* read(id);
        if (stored === null) return null;
        const next = withdrawOwnerQuestion(stored, reason, at);
        if (next !== stored) yield* write(next);
        return next;
      }),
    );

  const listOpen: OwnerQuestionStore["Service"]["listOpen"] = locked(
    Effect.gen(function* () {
      const names = yield* fs.readDirectory(options.directory).pipe(
        Effect.catchIf(
          (error) => error._tag === "PlatformError" && error.reason._tag === "NotFound",
          () => Effect.succeed([] as ReadonlyArray<string>),
        ),
        Effect.mapError(
          () =>
            // oxlint-disable-next-line t3code/require-error-cause -- the message is all the reader may see; the fork kept it so before this rule.
            new OwnerQuestionStoreError({
              reason: "unreadable",
              detail: "The owner questions folder cannot be read now.",
            }),
        ),
      );
      const ids = names
        .filter((name) => name.endsWith(".json"))
        .map((name) => `${ID_PREFIX}${name.slice(0, -".json".length)}`)
        .filter((id) => ID_PATTERN.test(id));
      const records = yield* Effect.forEach(ids, (id) =>
        read(id).pipe(Effect.orElseSucceed(() => null)),
      );
      return records
        .filter((record): record is Open => record?.status === "open")
        .toSorted((a, b) => a.askedAt.localeCompare(b.askedAt) || a.id.localeCompare(b.id));
    }),
  );

  return OwnerQuestionStore.of({
    insertNew,
    get: Effect.fn("OwnerQuestionStore.get")((id: string) => locked(read(id))),
    answer,
    withdraw,
    listOpen,
  });
});

/** One store per folder in this process: two stores over one folder would mean two locks. */
const shared = new Map<string, OwnerQuestionStore["Service"]>();

/**
 * The one store over `<stateDir>/owner-questions` in this process. The providers' question seats
 * (roleQuestionSeat.ts) and {@link layer} all get this store, so they share its lock.
 */
export const forStateDir = Effect.fn("OwnerQuestionStore.forStateDir")(function* (
  stateDir: string,
) {
  const path = yield* Path.Path;
  const directory = path.join(stateDir, OWNER_QUESTIONS_DIRECTORY);
  const known = shared.get(directory);
  if (known !== undefined) return known;
  const store = yield* make({ directory });
  // Read again: another caller may have made the folder's store while this one was made.
  const first = shared.get(directory) ?? store;
  shared.set(directory, first);
  return first;
});

/** Over `<stateDir>/owner-questions`: the process's one store there ({@link forStateDir}). */
export const layer = Layer.effect(
  OwnerQuestionStore,
  Effect.gen(function* () {
    const config = yield* ServerConfig;
    return yield* forStateDir(config.stateDir);
  }),
);
