import {
  type PiFolderPolicy,
  PiFolderLimit,
  ServerSettingsError,
  type ServerSettings,
} from "@t3tools/contracts";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import { fromLenientJson } from "@t3tools/shared/schemaJson";
import { resolveSymlinkTarget } from "@t3tools/shared/symlink";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";

import type { ManagedSettings } from "../policy/managedSettings.ts";

/**
 * Names the Pi folder limits someone chose other than Anywhere: the default, a project's. It answers
 * what the settings file cannot once it is missing, damaged or saved by a T3 that does not know the
 * key: was there a limit to lose? Written before a limit is saved and removed after Anywhere is, so a
 * stop half-way ends in a question and never in a lost limit.
 */
export const piLimitRecord = (settingsPath: string) => settingsPath + ".pi-limit-3229";

type Limit = PiFolderPolicy["limit"];

/** Settings for the permission check only, or the text that stops Pi. */
export type PiPermissions =
  | {
      readonly settings: ServerSettings;
      readonly t3Folders: ReadonlyArray<string>;
      /** The settings file under every name: a link can lead into a project. */
      readonly t3Files: ReadonlyArray<string>;
    }
  | { readonly stopped: string };

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  value !== null && typeof value === "object" && !Array.isArray(value);
const isLimit = Schema.is(PiFolderLimit);
const parse = Schema.decodeUnknownExit(fromLenientJson(Schema.Unknown));
const DEFAULT_KEY = "piFolderLimit";

type FileLimits =
  | { readonly parsed: unknown; readonly limits: Readonly<Record<string, Limit>> }
  | { readonly badKey: string }
  | undefined;

/** The file's permission keys alone. Undefined when nobody can tell what it held. */
function fileLimits(raw: string | undefined): FileLimits {
  const file = raw === undefined ? undefined : parse(raw);
  if (file === undefined || Exit.isFailure(file) || !isRecord(file.value)) return;
  const parsed = file.value;
  // Null is a damaged value, not an absent one.
  const projects =
    parsed.projectSettingsOverrides === undefined ? {} : parsed.projectSettingsOverrides;
  if (!isRecord(projects)) return;
  const limits: Record<string, Limit> = {};
  const values: Array<readonly [string, unknown]> = [[DEFAULT_KEY, parsed]];
  for (const [id, entry] of Object.entries(projects)) {
    if (!isRecord(entry)) return;
    values.push([`projectSettingsOverrides.${id}.piFolderLimit`, entry]);
  }
  for (const [key, holder] of values) {
    const value = (holder as Readonly<Record<string, unknown>>).piFolderLimit;
    if (value === undefined) continue;
    if (!isLimit(value)) return { badKey: key };
    limits[key] = value;
  }
  return { parsed, limits };
}

/** The keys that hold a limit to lose. */
const chosen = (file: FileLimits) =>
  file !== undefined && "limits" in file
    ? Object.entries(file.limits).flatMap(([key, limit]) => (limit === "anywhere" ? [] : [key]))
    : [];

const recordedKeys = (raw: string) => {
  const keys = raw.split("\n").flatMap((line) => (line.startsWith("- ") ? [line.slice(2)] : []));
  // Cut off or written by hand: a limit was chosen, and the default is the one that covers most.
  return keys.length > 0 ? keys : [DEFAULT_KEY];
};

export const makePiLimit = Effect.fn("ForkSettings.makePiLimit")(function* (
  { settingsPath, baseDir }: { readonly settingsPath: string; readonly baseDir: string },
  managed: ManagedSettings,
) {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const t3Folders = [baseDir, path.dirname(settingsPath)];
  // A read between a save's record and its file must not take the record for a leftover.
  const lock = yield* Semaphore.make(1);
  const record = piLimitRecord(settingsPath);
  const writeRecord = (keys: ReadonlyArray<string>) =>
    writeFileStringAtomically({
      filePath: record,
      contents:
        "These Pi folder limits were chosen. T3 removes this file when all are Anywhere again.\n" +
        keys.map((key) => `- ${key}\n`).join(""),
    }).pipe(
      Effect.provideService(FileSystem.FileSystem, fs),
      Effect.provideService(Path.Path, path),
    );
  const removeRecord = fs.remove(record, { force: true });
  /** The recorded keys. None only when there is no record: one nobody can read still counts. */
  const readRecord = fs.readFileString(record).pipe(
    Effect.map(recordedKeys),
    Effect.catchTags({
      PlatformError: (error) =>
        Effect.succeed(error.reason._tag === "NotFound" ? [] : [DEFAULT_KEY]),
    }),
  );
  const choose = "choose a limit in Settings → Threads → Pi folder limit.";
  const lost =
    `Pi is stopped: a Pi folder limit was chosen on this computer, but T3 cannot read it from ${settingsPath}. ` +
    `The file is missing, empty or damaged. Repair or restore the file. If it is missing, ${choose}`;
  const gone = (key: string) =>
    `Pi is stopped: a Pi folder limit was chosen on this computer, but "${key}" is no longer in ${settingsPath}. ` +
    `An older T3 version or a stopped save can cause this. To go on, ${choose}`;
  const badKey = (key: string) =>
    `Pi is stopped: T3 cannot read "${key}" in ${settingsPath}. ` +
    'Set it to "anywhere" or "ask" in that file.';

  const settingsFor = (file: Extract<FileLimits, { limits: unknown }> | undefined) => {
    const merged = managed.withDefaults(file?.parsed ?? {});
    const wanted = isRecord(merged) ? merged.piFolderLimit : undefined;
    const projects = Object.entries(file?.limits ?? {}).flatMap(([key, piFolderLimit]) =>
      key === DEFAULT_KEY
        ? []
        : [
            [
              key.slice("projectSettingsOverrides.".length, -".piFolderLimit".length),
              { piFolderLimit },
            ],
          ],
    );
    return managed.applyLocks({
      ...managed.defaults,
      piFolderLimit: isLimit(wanted) ? wanted : managed.defaults.piFolderLimit,
      projectSettingsOverrides: Object.fromEntries(projects),
    });
  };

  const read = Effect.gen(function* (): Effect.fn.Return<PiPermissions> {
    const raw = yield* fs.readFileString(settingsPath).pipe(Effect.orElseSucceed(() => undefined));
    const recorded = yield* readRecord;
    const target = yield* resolveSymlinkTarget(settingsPath).pipe(
      Effect.provideService(FileSystem.FileSystem, fs),
      Effect.provideService(Path.Path, path),
      Effect.orElseSucceed(() => settingsPath),
    );
    const t3 = { t3Folders, t3Files: [settingsPath, target] };
    const file = fileLimits(raw);
    if (file === undefined)
      return recorded.length > 0 ? { stopped: lost } : { settings: settingsFor(undefined), ...t3 };
    if ("badKey" in file) return { stopped: badKey(file.badKey) };
    // Only the key itself takes a recorded limit back. Without it nobody said Anywhere.
    const missing = recorded.find((key) => file.limits[key] === undefined);
    if (missing !== undefined) return { stopped: gone(missing) };
    // A hand edit counts as a choice too. Not remembered here, a failed step runs again.
    const keys = chosen(file);
    if (keys.length !== recorded.length || keys.some((key) => !recorded.includes(key)))
      yield* (keys.length > 0 ? writeRecord(keys) : removeRecord).pipe(
        Effect.catchCause((cause) =>
          Effect.logWarning("could not update the Pi folder limit record", cause),
        ),
      );
    return { settings: settingsFor(file), ...t3 };
  });

  const permissions: Effect.Effect<PiPermissions> = lock.withPermit(read);
  return {
    read: permissions,
    /**
     * Settings as the app shows them. A lost limit shows, and is saved, as Only the project: an
     * unrelated save must not turn it into Anywhere. After a failed load, the limits Pi runs with.
     */
    shown: (settings: ServerSettings, failed: boolean) =>
      Effect.map(permissions, (current): ServerSettings =>
        "stopped" in current
          ? { ...settings, piFolderLimit: "only" }
          : failed
            ? {
                ...settings,
                piFolderLimit: current.settings.piFolderLimit,
                projectSettingsOverrides: {
                  ...settings.projectSettingsOverrides,
                  ...current.settings.projectSettingsOverrides,
                },
              }
            : settings,
      ),
    /** Runs `write`, which puts `contents` in the settings file, with the record around it. */
    save: <A, E, R>(contents: string, write: Effect.Effect<A, E, R>) =>
      lock.withPermit(
        Effect.gen(function* () {
          const keys = chosen(fileLimits(contents));
          if (keys.length > 0)
            yield* writeRecord(keys).pipe(
              Effect.mapError(
                (cause) =>
                  new ServerSettingsError({ settingsPath, operation: "write-file", cause }),
              ),
            );
          const written = yield* write;
          // A record this could not remove makes Pi ask once more. It never opens a limit.
          if (keys.length === 0) yield* removeRecord.pipe(Effect.ignore({ log: true }));
          return written;
        }),
      ),
  };
});
