/**
 * Fork (issue 808): which thread started a launched, created, forked or scheduled thread, where
 * upstream keeps no starter. One file per started thread at `<stateDir>/thread-starters/`; the
 * first record stays, never changed or removed. readingThread.ts walks these.
 */
import { EnvironmentId, ThreadId } from "@t3tools/contracts";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Context from "effect/Context";
import * as Digest from "effect/crypto/Digest";
import * as Effect from "effect/Effect";
import * as Hex from "effect/encoding/Hex";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";

import { ServerConfig } from "../config.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";

const THREAD_STARTERS_DIRECTORY = "thread-starters";
const RECORD_VERSION = 1;

/** The thread that started another; `environmentId` `null`: a thread on this machine. */
export const ThreadStarter = Schema.Struct({
  environmentId: Schema.NullOr(EnvironmentId),
  threadId: ThreadId,
});
export type ThreadStarter = typeof ThreadStarter.Type;

const RecordFile = Schema.Struct({
  v: Schema.Literal(RECORD_VERSION),
  threadId: ThreadId,
  startedBy: ThreadStarter,
});
const RecordJson = Schema.fromJsonString(RecordFile);
const decodeRecordFile = Schema.decodeUnknownOption(RecordJson);
const encodeRecordFile = Schema.encodeEffect(RecordJson);

export class ThreadStarters extends Context.Service<
  ThreadStarters,
  {
    /** Records `startedBy` for `threadId` unless it has a record. Never fails: a miss is logged. */
    readonly record: (threadId: ThreadId, startedBy: ThreadStarter) => Effect.Effect<void>;
    /** The record; `null` when none, or when its file cannot be read (logged, kept as it is). */
    readonly startedBy: (threadId: ThreadId) => Effect.Effect<ThreadStarter | null>;
  }
>()("t3/fork/threadStarters") {}

export const make = Effect.fn("ThreadStarters.make")(function* (options: {
  readonly directory: string;
}) {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const digest = yield* Digest.Digest;
  const lock = yield* Semaphore.make(1);

  /** Ids hold characters a file name cannot (`:` on Windows), and may be long. */
  const fileOf = (threadId: ThreadId) =>
    Effect.map(digest.digest(Digest.sha256, new TextEncoder().encode(threadId)), (bytes) =>
      path.join(options.directory, `${Hex.encode(bytes).slice(0, 32)}.json`),
    );

  /** `found: false`: no file. `null` starter: a file that is not this thread's record. */
  const read = (threadId: ThreadId) =>
    Effect.flatMap(fileOf(threadId), (file) => fs.readFileString(file)).pipe(
      Effect.map((text) => {
        const decoded = decodeRecordFile(text);
        const record = Option.getOrNull(decoded);
        return {
          found: true,
          starter: record?.threadId === threadId ? record.startedBy : null,
        } as const;
      }),
      Effect.catchIf(
        (error) => error._tag === "PlatformError" && error.reason._tag === "NotFound",
        () => Effect.succeed({ found: false, starter: null } as const),
      ),
    );

  const record: ThreadStarters["Service"]["record"] = (threadId, startedBy) =>
    lock
      .withPermits(1)(
        Effect.gen(function* () {
          if ((yield* read(threadId)).found) return;
          const text = yield* encodeRecordFile({ v: RECORD_VERSION, threadId, startedBy });
          yield* writeFileStringAtomically({
            filePath: yield* fileOf(threadId),
            contents: `${text}\n`,
          }).pipe(
            Effect.provideService(FileSystem.FileSystem, fs),
            Effect.provideService(Path.Path, path),
          );
        }),
      )
      .pipe(
        // The thread starts all the same; only where its prompts are read falls back.
        Effect.catchCause((cause) =>
          Effect.logWarning("thread starters: a start was not recorded", { threadId, cause }),
        ),
      );

  const startedBy: ThreadStarters["Service"]["startedBy"] = (threadId) =>
    read(threadId).pipe(
      Effect.flatMap(({ found, starter }) =>
        found && starter === null
          ? Effect.logWarning("thread starters: a record cannot be read", { threadId }).pipe(
              Effect.as(null),
            )
          : Effect.succeed(starter),
      ),
      Effect.catchCause((cause) =>
        Effect.logWarning("thread starters: a record cannot be read", { threadId, cause }).pipe(
          Effect.as(null),
        ),
      ),
    );

  return ThreadStarters.of({ record, startedBy });
});

/** Over `<stateDir>/thread-starters`. Built once per server: two stores would mean two locks. */
export const layer = Layer.effect(
  ThreadStarters,
  Effect.gen(function* () {
    const config = yield* ServerConfig;
    const path = yield* Path.Path;
    return yield* make({ directory: path.join(config.stateDir, THREAD_STARTERS_DIRECTORY) });
  }),
);

/**
 * Records who starts `threadId`: `launcher` (a thread here), else a linked machine's thread the
 * call is made for (its `T3-Sender-Thread`); nothing for the owner or an outside client. Without
 * the store (a part tested alone, upstream's tests) nothing is kept.
 */
export const recordStarted = (threadId: ThreadId | undefined, launcher?: ThreadId | undefined) =>
  Effect.flatMap(Effect.serviceOption(ThreadStarters), (store) =>
    recordStartedIn(store, threadId, launcher),
  );

/** {@link recordStarted} into a store read earlier (a worker's, read when it was built). */
export const recordStartedIn = Effect.fn("ThreadStarters.recordStarted")(function* (
  store: Option.Option<ThreadStarters["Service"]>,
  threadId: ThreadId | undefined,
  launcher?: ThreadId | undefined,
) {
  if (threadId === undefined || Option.isNone(store)) return;
  const scope = yield* Effect.serviceOption(McpInvocationContext.McpInvocationContext);
  const client = Option.isSome(scope) ? scope.value.client : undefined;
  const sender = client?.linked === true ? client.senderThread : undefined;
  const startedBy: ThreadStarter | null =
    launcher !== undefined
      ? { environmentId: null, threadId: launcher }
      : sender !== undefined
        ? { environmentId: sender.environmentId, threadId: sender.threadId }
        : null;
  if (startedBy === null || startedBy.threadId === threadId) return;
  yield* store.value.record(threadId, startedBy);
});
