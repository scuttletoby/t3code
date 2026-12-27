/**
 * Fork (issue 881): the clean pause's waits (`pause` rule: a held thread waits on its own account
 * until it has room), in one JSON file in the server's state folder, so a restart still resumes a
 * waiting thread. Kept when the held turn ends; dropped when the thread resumes or the wait ends.
 */
import type { ThreadId, TurnId } from "@t3tools/contracts/baseSchemas";
import type { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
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
import type { CleanPauseHold, CleanPauseToolCall } from "../cleanPause.ts";

/** The record's file name, in the server's state folder. */
export const CLEAN_PAUSE_WAITS_FILE = "clean-pause-waits.json";

const VERSION = 1;

/** A wait held longer than a week is dropped at the next write: its thread stays stopped. */
const KEEP = Duration.days(7);

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const callOf = (entry: unknown): CleanPauseToolCall | null =>
  isRecord(entry) && typeof entry.id === "string" && typeof entry.name === "string"
    ? { id: entry.id, name: entry.name }
    : null;

/** A kept `wait` hold, or null for anything else (a `move` hold is never kept). */
const waitOf = (threadId: string, entry: unknown): CleanPauseHold | null => {
  if (
    !isRecord(entry) ||
    entry.threadId !== threadId ||
    entry.next !== "wait" ||
    typeof entry.id !== "string" ||
    typeof entry.turnId !== "string" ||
    typeof entry.instanceId !== "string" ||
    typeof entry.heldAt !== "string" ||
    typeof entry.reason !== "string" ||
    (entry.until !== null && typeof entry.until !== "string") ||
    !Array.isArray(entry.alsoHeld)
  ) {
    return null;
  }
  const tool = callOf(entry.tool);
  const alsoHeld = entry.alsoHeld.map(callOf);
  if (tool === null || alsoHeld.some((call) => call === null)) return null;
  return {
    id: entry.id,
    threadId: threadId as ThreadId,
    turnId: entry.turnId as TurnId,
    instanceId: entry.instanceId as ProviderInstanceId,
    tool,
    alsoHeld: alsoHeld as ReadonlyArray<CleanPauseToolCall>,
    heldAt: entry.heldAt,
    next: "wait",
    to: null,
    until: entry.until,
    reason: entry.reason,
  };
};

/**
 * The file's waits by thread id. A file this version cannot read gives none (and is replaced at the
 * next write): its threads stay stopped until a person's next message, never resume twice.
 */
const decodeWaits = (text: string): ReadonlyMap<string, CleanPauseHold> | string => {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return "it is not JSON";
  }
  if (!isRecord(value) || value.version !== VERSION || !isRecord(value.waits)) {
    return `it is not a version ${VERSION} record`;
  }
  const waits = new Map<string, CleanPauseHold>();
  for (const [threadId, entry] of Object.entries(value.waits)) {
    const wait = waitOf(threadId, entry);
    if (wait !== null) waits.set(threadId, wait);
  }
  return waits;
};

const encodeWaits = (waits: ReadonlyMap<string, CleanPauseHold>): string =>
  `${JSON.stringify({ version: VERSION, waits: Object.fromEntries(waits) }, null, 2)}\n`;

export class CleanPauseWaits extends Context.Service<
  CleanPauseWaits,
  {
    /** Every kept wait (none when the file is missing or unreadable). */
    readonly all: Effect.Effect<ReadonlyArray<CleanPauseHold>>;
    /** Keeps `hold` as its thread's wait. Fails, saying why, when the file cannot be written. */
    readonly keep: (hold: CleanPauseHold) => Effect.Effect<void, string>;
    /** Drops the thread's wait, if it is still the one of `holdId`. Fails as `keep`. */
    readonly drop: (threadId: ThreadId, holdId: string) => Effect.Effect<void, string>;
  }
>()("t3/fork/handoff/cleanPauseWaits") {}

export const make = Effect.gen(function* () {
  const config = yield* ServerConfig.ServerConfig;
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const filePath = path.join(config.stateDir, CLEAN_PAUSE_WAITS_FILE);
  const lock = Semaphore.makeUnsafe(1);
  const read: Effect.Effect<ReadonlyMap<string, CleanPauseHold>> = fs.readFileString(filePath).pipe(
    Effect.map(decodeWaits),
    Effect.catch((error) =>
      Effect.succeed(
        error._tag === "PlatformError" && error.reason._tag === "NotFound"
          ? new Map<string, CleanPauseHold>()
          : `it cannot be read (${error.message})`,
      ),
    ),
    Effect.tap((waits) =>
      typeof waits === "string"
        ? Effect.logWarning("clean pause: the waits file is unreadable; no thread resumes", {
            issue: waits,
          })
        : Effect.void,
    ),
    Effect.map((waits) => (typeof waits === "string" ? new Map<string, CleanPauseHold>() : waits)),
  );
  const write = (waits: ReadonlyMap<string, CleanPauseHold>) =>
    writeFileStringAtomically({ filePath, contents: encodeWaits(waits) }).pipe(
      Effect.provideService(FileSystem.FileSystem, fs),
      Effect.provideService(Path.Path, path),
      Effect.mapError(
        (error) =>
          `${CLEAN_PAUSE_WAITS_FILE} in the server's state folder could not be written (${error.message})`,
      ),
    );
  const keep = Effect.fn("CleanPauseWaits.keep")(
    function* (hold: CleanPauseHold) {
      const oldest = DateTime.subtractDuration(yield* DateTime.now, KEEP);
      const kept = new Map(
        [...(yield* read)].filter(([, entry]) => {
          const at = DateTime.make(entry.heldAt);
          return Option.isSome(at) && DateTime.isGreaterThanOrEqualTo(at.value, oldest);
        }),
      );
      kept.set(hold.threadId, hold);
      yield* write(kept);
    },
    (effect) => lock.withPermits(1)(effect),
  );
  const drop = Effect.fn("CleanPauseWaits.drop")(
    function* (threadId: ThreadId, holdId: string) {
      const waits = new Map(yield* read);
      if (waits.get(threadId)?.id !== holdId) return;
      waits.delete(threadId);
      yield* write(waits);
    },
    (effect) => lock.withPermits(1)(effect),
  );
  return CleanPauseWaits.of({ all: Effect.map(read, (waits) => [...waits.values()]), keep, drop });
});

/** Beside the handoff service (`HandoffService.layer`). */
export const layer = Layer.effect(CleanPauseWaits, make);
