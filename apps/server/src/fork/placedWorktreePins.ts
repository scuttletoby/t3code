/**
 * Fork (placement P7): the commit each worktree `delegate_task` to a linked machine pinned, by its
 * retry key, in a JSON file in the state folder. Written before the launch is sent; the first pin
 * for a key stands, so a retry sends the same launch and is never refused by a later commit.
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
const PLACED_WORKTREE_PINS_FILE = "placed-worktree-pins.json";

const VERSION = 1;

/** A retry comes within minutes; a pin older than this is not used, and goes at the next write. */
const KEEP = Duration.days(7);

interface PinRecord {
  readonly commitSha: string;
  readonly recordedAt: string;
}

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/**
 * The file's pins. A file this version cannot read gives none (and is replaced at the next write):
 * a pin only spares a retry the check, and a retry without one is checked again, as before.
 */
const decodePins = (text: string): ReadonlyMap<string, PinRecord> | string => {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return "it is not JSON";
  }
  if (!isRecord(value) || value.version !== VERSION || !isRecord(value.pins)) {
    return `it is not a version ${VERSION} record`;
  }
  const pins = new Map<string, PinRecord>();
  for (const [key, entry] of Object.entries(value.pins)) {
    if (
      isRecord(entry) &&
      typeof entry.commitSha === "string" &&
      /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/u.test(entry.commitSha) &&
      typeof entry.recordedAt === "string"
    ) {
      pins.set(key, { commitSha: entry.commitSha, recordedAt: entry.recordedAt });
    }
  }
  return pins;
};

/**
 * The pins recorded within `KEEP` of `now` (one with a time that cannot be read is dropped). Read
 * the same way by `get` and `pin`, so an expired pin is never sent even before the next write.
 */
const unexpired = (
  pins: ReadonlyMap<string, PinRecord>,
  now: DateTime.Utc,
): Map<string, PinRecord> => {
  const oldest = DateTime.subtractDuration(now, KEEP);
  return new Map(
    [...pins].filter(([, entry]) => {
      const at = DateTime.make(entry.recordedAt);
      return Option.isSome(at) && DateTime.isGreaterThanOrEqualTo(at.value, oldest);
    }),
  );
};

const encodePins = (pins: ReadonlyMap<string, PinRecord>): string =>
  `${JSON.stringify({ version: VERSION, pins: Object.fromEntries(pins) }, null, 2)}\n`;

const locks = new Map<string, Semaphore.Semaphore>();
const lockFor = (filePath: string) => {
  const found = locks.get(filePath);
  if (found !== undefined) return found;
  const made = Semaphore.makeUnsafe(1);
  locks.set(filePath, made);
  return made;
};

interface PlacedWorktreePins {
  /** The commit pinned first for `key`, if any. */
  readonly get: (key: string) => Effect.Effect<string | undefined>;
  /**
   * Pins `commitSha` for `key` unless one is pinned already, and returns the pin that stands (a
   * call with the same key at the same time may have pinned first). Fails when it cannot write.
   */
  readonly pin: (key: string, commitSha: string) => Effect.Effect<string, string>;
}

/** The pins in the server's state folder; `undefined` without the server's config (tests). */
export const makePlacedWorktreePins: Effect.Effect<PlacedWorktreePins | undefined> = Effect.gen(
  function* () {
    const config = yield* Effect.serviceOption(ServerConfig.ServerConfig);
    const fileSystem = yield* Effect.serviceOption(FileSystem.FileSystem);
    const paths = yield* Effect.serviceOption(Path.Path);
    if (Option.isNone(config) || Option.isNone(fileSystem) || Option.isNone(paths)) {
      return undefined;
    }
    const fs = fileSystem.value;
    const path = paths.value;
    const filePath = path.join(config.value.stateDir, PLACED_WORKTREE_PINS_FILE);
    const lock = lockFor(filePath);
    const read: Effect.Effect<ReadonlyMap<string, PinRecord>> = fs.readFileString(filePath).pipe(
      Effect.map(decodePins),
      Effect.catch((error) =>
        Effect.succeed(
          error._tag === "PlatformError" && error.reason._tag === "NotFound"
            ? new Map<string, PinRecord>()
            : `it cannot be read (${error.message})`,
        ),
      ),
      Effect.tap((pins) =>
        typeof pins === "string"
          ? Effect.logWarning("placement.pinned-worktree-file-unreadable", { issue: pins })
          : Effect.void,
      ),
      Effect.map((pins) => (typeof pins === "string" ? new Map<string, PinRecord>() : pins)),
    );
    return {
      get: Effect.fn("PlacedWorktreePins.get")(function* (key: string) {
        const now = yield* DateTime.now;
        return unexpired(yield* read, now).get(key)?.commitSha;
      }),
      pin: (key, commitSha) =>
        lock.withPermits(1)(
          Effect.gen(function* () {
            const now = yield* DateTime.now;
            const kept = unexpired(yield* read, now);
            const first = kept.get(key)?.commitSha;
            if (first !== undefined) return first;
            kept.set(key, { commitSha, recordedAt: DateTime.formatIso(now) });
            yield* writeFileStringAtomically({ filePath, contents: encodePins(kept) }).pipe(
              Effect.provideService(FileSystem.FileSystem, fs),
              Effect.provideService(Path.Path, path),
              Effect.mapError(
                (error) =>
                  `${PLACED_WORKTREE_PINS_FILE} in the server's state folder could not be written (${error.message})`,
              ),
            );
            return commitSha;
          }),
        ),
    };
  },
);
