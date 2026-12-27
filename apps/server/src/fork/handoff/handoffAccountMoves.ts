/**
 * Fork (issue 881): each thread's last move off an account by the account order (`accountMoveOf`),
 * in one JSON file in the server's state folder, so a thread moves once per reset window across a
 * restart too. Written after the handoff that moved it was sent; read by every account plan.
 */
import { type ThreadId } from "@t3tools/contracts/baseSchemas";
import { type ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Semaphore from "effect/Semaphore";

import * as ServerConfig from "../../config.ts";
import type { AccountMove } from "./handoffAccount.ts";

/** The record's file name, in the server's state folder. */
export const HANDOFF_ACCOUNT_MOVES_FILE = "handoff-account-moves.json";

const VERSION = 1;

/** A move holds at most a week (`handoffAccount.ts`): an older one is dropped at the next write. */
const KEEP = Duration.days(7);

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const moveOf = (entry: unknown): AccountMove | null =>
  isRecord(entry) &&
  typeof entry.from === "string" &&
  typeof entry.to === "string" &&
  typeof entry.at === "string" &&
  (entry.until === null || typeof entry.until === "string")
    ? {
        from: entry.from as ProviderInstanceId,
        to: entry.to as ProviderInstanceId,
        at: entry.at,
        until: entry.until,
      }
    : null;

/**
 * The file's moves by thread id. A file this version cannot read gives none (and is replaced at the
 * next write): without a record a thread may move once more, never stays on a spent account.
 */
const decodeMoves = (text: string): ReadonlyMap<string, AccountMove> | string => {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return "it is not JSON";
  }
  if (!isRecord(value) || value.version !== VERSION || !isRecord(value.moves)) {
    return `it is not a version ${VERSION} record`;
  }
  const moves = new Map<string, AccountMove>();
  for (const [threadId, entry] of Object.entries(value.moves)) {
    const move = moveOf(entry);
    if (move !== null) moves.set(threadId, move);
  }
  return moves;
};

const encodeMoves = (moves: ReadonlyMap<string, AccountMove>): string =>
  `${JSON.stringify({ version: VERSION, moves: Object.fromEntries(moves) }, null, 2)}\n`;

export class HandoffAccountMoves extends Context.Service<
  HandoffAccountMoves,
  {
    /** The thread's last move off an account, or null (none kept, or the file unreadable). */
    readonly last: (threadId: ThreadId) => Effect.Effect<AccountMove | null>;
    /** Keeps `move` as the thread's last one. Fails, saying why, when the file cannot be written. */
    readonly keep: (threadId: ThreadId, move: AccountMove) => Effect.Effect<void, string>;
  }
>()("t3/fork/handoff/handoffAccountMoves") {}

export const make = Effect.gen(function* () {
  const config = yield* ServerConfig.ServerConfig;
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const filePath = path.join(config.stateDir, HANDOFF_ACCOUNT_MOVES_FILE);
  const lock = Semaphore.makeUnsafe(1);
  const read: Effect.Effect<ReadonlyMap<string, AccountMove>> = fs.readFileString(filePath).pipe(
    Effect.map(decodeMoves),
    Effect.catch((error) =>
      Effect.succeed(
        error._tag === "PlatformError" && error.reason._tag === "NotFound"
          ? new Map<string, AccountMove>()
          : `it cannot be read (${error.message})`,
      ),
    ),
    Effect.tap((moves) =>
      typeof moves === "string"
        ? Effect.logWarning("handoff: the account moves file is unreadable; no move is held", {
            issue: moves,
          })
        : Effect.void,
    ),
    Effect.map((moves) => (typeof moves === "string" ? new Map<string, AccountMove>() : moves)),
  );
  const last = Effect.fn("HandoffAccountMoves.last")(function* (threadId: ThreadId) {
    return (yield* read).get(threadId) ?? null;
  });
  const keep = Effect.fn("HandoffAccountMoves.keep")(
    function* (threadId: ThreadId, move: AccountMove) {
      const moves = yield* read;
      const oldest = DateTime.subtractDuration(yield* DateTime.now, KEEP);
      const kept = new Map(
        [...moves].filter(([, entry]) => {
          const at = DateTime.make(entry.at);
          return Option.isSome(at) && DateTime.isGreaterThanOrEqualTo(at.value, oldest);
        }),
      );
      kept.set(threadId, move);
      yield* writeFileStringAtomically({ filePath, contents: encodeMoves(kept) }).pipe(
        Effect.provideService(FileSystem.FileSystem, fs),
        Effect.provideService(Path.Path, path),
        Effect.mapError(
          (error) =>
            `${HANDOFF_ACCOUNT_MOVES_FILE} in the server's state folder could not be written (${error.message})`,
        ),
      );
    },
    (effect) => lock.withPermits(1)(effect),
  );
  return HandoffAccountMoves.of({ last, keep });
});

/** Beside the handoff service (`HandoffService.layer`). */
export const layer = Layer.effect(HandoffAccountMoves, make);
