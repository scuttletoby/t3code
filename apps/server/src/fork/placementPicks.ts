/**
 * Fork (placement P8, `enforce`): the machine each `delegate_task` call was sent to, by its retry
 * key (the caller's session, its thread and its clientRequestId), in a JSON file in the state
 * folder. Written before the task is sent, so a retry after a restart, or after `placement.mode`
 * changed, goes to the same machine and the task never starts on two.
 */
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Semaphore from "effect/Semaphore";

import * as ServerConfig from "../config.ts";

/** The record's file name, in the server's state folder. */
export const PLACEMENT_PICKS_FILE = "placement-picks.json";

const VERSION = 1;

/** A retry comes within minutes; a pick older than this is dropped at the next write. */
const KEEP = Duration.days(7);

interface PickRecord {
  readonly environmentId: string;
  readonly recordedAt: string;
}

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** The retry key: the same parts as the task's own keys (the launch there, the record here). */
export const pickKey = (requestNamespace: string, threadId: string, clientRequestId: string) =>
  [requestNamespace, threadId, clientRequestId].map(encodeURIComponent).join(":");

/** The file's picks, or why none can be read (an entry of another shape is left out). */
const decodePicks = (text: string): ReadonlyMap<string, PickRecord> | string => {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return "it is not JSON";
  }
  if (!isRecord(value) || value.version !== VERSION || !isRecord(value.picks)) {
    return `it is not a version ${VERSION} record`;
  }
  const picks = new Map<string, PickRecord>();
  for (const [key, entry] of Object.entries(value.picks)) {
    if (
      isRecord(entry) &&
      typeof entry.environmentId === "string" &&
      entry.environmentId.length > 0 &&
      typeof entry.recordedAt === "string"
    ) {
      picks.set(key, { environmentId: entry.environmentId, recordedAt: entry.recordedAt });
    }
  }
  return picks;
};

const encodePicks = (picks: ReadonlyMap<string, PickRecord>): string =>
  `${JSON.stringify({ version: VERSION, picks: Object.fromEntries(picks) }, null, 2)}\n`;

const locks = new Map<string, Semaphore.Semaphore>();
const lockFor = (filePath: string) => {
  const found = locks.get(filePath);
  if (found !== undefined) return found;
  const made = Semaphore.makeUnsafe(1);
  locks.set(filePath, made);
  return made;
};

export interface PlacementPicks {
  /**
   * The machine stored for `key`, if any. A file that is missing reads as no pick; one that does
   * not decode reads as none too, logged: the caller then checks the task's receipts. Fails when
   * the file is there but cannot be read: a pick may be in it.
   */
  readonly get: (key: string) => Effect.Effect<string | undefined, string>;
  /**
   * Stores `environmentId` for `key`, over any earlier pick. Fails when it cannot write, and when
   * the file cannot be read, which is then left as it is (its other picks are not wiped).
   */
  readonly set: (key: string, environmentId: string) => Effect.Effect<void, string>;
}

/** The picks in the server's state folder; `undefined` without the server's config. */
export const makePlacementPicks: Effect.Effect<PlacementPicks | undefined> = Effect.gen(
  function* () {
    const config = yield* Effect.serviceOption(ServerConfig.ServerConfig);
    const fileSystem = yield* Effect.serviceOption(FileSystem.FileSystem);
    const paths = yield* Effect.serviceOption(Path.Path);
    if (Option.isNone(config) || Option.isNone(fileSystem) || Option.isNone(paths)) {
      return undefined;
    }
    const fs = fileSystem.value;
    const path = paths.value;
    const filePath = path.join(config.value.stateDir, PLACEMENT_PICKS_FILE);
    const lock = lockFor(filePath);
    /** The stored picks; a file that does not decode gives none (logged), as a lost store. */
    const read: Effect.Effect<ReadonlyMap<string, PickRecord>, string> = fs
      .readFileString(filePath)
      .pipe(
        Effect.catch((error) =>
          error._tag === "PlatformError" && error.reason._tag === "NotFound"
            ? Effect.undefined
            : Effect.fail(
                `${PLACEMENT_PICKS_FILE} in the server's state folder cannot be read (${error.message})`,
              ),
        ),
        Effect.flatMap((text) => {
          const picks = text === undefined ? new Map<string, PickRecord>() : decodePicks(text);
          return typeof picks === "string"
            ? Effect.logWarning("placement.picks-file-undecodable", { issue: picks }).pipe(
                Effect.as(new Map<string, PickRecord>()),
              )
            : Effect.succeed(picks);
        }),
      );
    return {
      get: (key) => read.pipe(Effect.map((picks) => picks.get(key)?.environmentId)),
      set: (key, environmentId) =>
        lock.withPermits(1)(
          Effect.gen(function* () {
            const picks = yield* read;
            const now = yield* DateTime.now;
            const oldest = DateTime.subtractDuration(now, KEEP);
            const kept = new Map(
              [...picks].filter(([, entry]) => {
                const at = DateTime.make(entry.recordedAt);
                return Option.isSome(at) && DateTime.isGreaterThanOrEqualTo(at.value, oldest);
              }),
            );
            kept.set(key, { environmentId, recordedAt: DateTime.formatIso(now) });
            yield* writeFileStringAtomically({ filePath, contents: encodePicks(kept) }).pipe(
              Effect.provideService(FileSystem.FileSystem, fs),
              Effect.provideService(Path.Path, path),
              Effect.mapError(
                (error) =>
                  `${PLACEMENT_PICKS_FILE} in the server's state folder could not be written (${error.message})`,
              ),
            );
          }),
        ),
    };
  },
);
