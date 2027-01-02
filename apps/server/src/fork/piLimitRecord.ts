import {
  type PiFolderPolicy,
  PiFolderLimit,
  type ProjectId,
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
import { accountFolders } from "./piAccountFolders.ts";

/**
 * Names the Pi folder limits someone chose other than Anywhere: the default, a project's. It answers
 * what the settings file cannot once it is missing, damaged or saved by a T3 that does not know the
 * key: was there a limit to lose? Written before a limit is saved and removed after Anywhere is, so a
 * stop half-way ends in a question and never in a lost limit.
 */
export const piLimitRecord = (settingsPath: string) => settingsPath + ".pi-limit-3229";

/**
 * The settings file is gone and a limit was chosen. Only the person's answer may make a new file: one
 * that T3 writes by itself would hide that the old one is missing.
 */
export const settingsFileLost = Effect.fn("settingsFileLost")(function* (
  fs: FileSystem.FileSystem,
  settingsPath: string,
) {
  // One that is there but cannot be looked at is not lost.
  if (yield* fs.exists(settingsPath).pipe(Effect.orElseSucceed(() => true))) return false;
  return yield* fs.exists(piLimitRecord(settingsPath)).pipe(Effect.orElseSucceed(() => true));
});

type Limit = PiFolderPolicy["limit"];

/** Settings for the permission check only, or the text that stops Pi. */
export type PiPermissions =
  | {
      readonly settings: ServerSettings;
      readonly t3Folders: ReadonlyArray<string>;
      /** The settings file under every name: a link can lead into a project. */
      readonly t3Files: ReadonlyArray<string>;
      /** Where the agent accounts that the file names keep their settings. */
      readonly agentFolders: ReadonlyArray<string>;
      /** Nobody can tell what the file held, and no limit was chosen that T3 knows of. */
      readonly damaged: boolean;
    }
  | { readonly stopped: string };

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  value !== null && typeof value === "object" && !Array.isArray(value);
const isLimit = Schema.is(PiFolderLimit);
const parse = Schema.decodeUnknownExit(fromLenientJson(Schema.Unknown));
const DEFAULT_KEY = "piFolderLimit";
const projectKey = (id: string) => `projectSettingsOverrides.${id}.piFolderLimit`;
const projectOf = (key: string) =>
  /^projectSettingsOverrides\.(.+)\.piFolderLimit$/s.exec(key)?.[1];

/** Why Pi stops in a project whose own limit is Only the project, chosen or shown for a lost one. */
export const projectStopped = (title: string) =>
  `Pi is stopped in the project "${title}": the Pi folder limit of this project was lost, or is Only the project, which T3 cannot hold. ` +
  `To go on, open Settings → Threads → Pi folder limit, select the project "${title}" and choose Ask or Anywhere.`;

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
    values.push([projectKey(id), entry]);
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
  return keys.length > 0 && keys.every((key) => key === DEFAULT_KEY || projectOf(key))
    ? keys
    : [DEFAULT_KEY];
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
  const choose =
    "choose a limit for the default in Settings → Threads → Pi folder limit. A project that lost its own limit then says so.";
  const lost =
    `Pi is stopped: a Pi folder limit was chosen on this computer, but T3 cannot read it from ${settingsPath}. ` +
    `The file is missing, empty or damaged. Repair or restore the file. If it is missing, ${choose}`;
  const gone =
    `Pi is stopped: a Pi folder limit was chosen on this computer, but "${DEFAULT_KEY}" is no longer in ${settingsPath}. ` +
    `An older T3 version or a stopped save can cause this. To go on, ${choose}`;
  const badKey = (key: string) =>
    `Pi is stopped: T3 cannot read "${key}" in ${settingsPath}. ` +
    'Set it to "anywhere" or "ask" in that file.';

  const settingsFor = (file: Extract<FileLimits, { limits: unknown }> | undefined) => {
    const merged = managed.withDefaults(file?.parsed ?? {});
    const wanted = isRecord(merged) ? merged.piFolderLimit : undefined;
    const projects = Object.entries(file?.limits ?? {}).flatMap(([key, piFolderLimit]) => {
      const id = projectOf(key);
      return id === undefined ? [] : [[id, { piFolderLimit }] as const];
    });
    return managed.applyLocks({
      ...managed.defaults,
      piFolderLimit: isLimit(wanted) ? wanted : managed.defaults.piFolderLimit,
      projectSettingsOverrides: Object.fromEntries(projects),
    });
  };

  /** `lost` names the keys of limits that were chosen and are not in the file now. */
  const read = Effect.gen(function* (): Effect.fn.Return<{
    readonly permissions: PiPermissions;
    readonly lost: ReadonlyArray<string>;
  }> {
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
      return {
        permissions:
          recorded.length > 0
            ? { stopped: lost }
            : {
                settings: settingsFor(undefined),
                ...t3,
                agentFolders: [],
                damaged: raw !== undefined,
              },
        lost: recorded,
      };
    if ("badKey" in file)
      return { permissions: { stopped: badKey(file.badKey) }, lost: [...recorded, file.badKey] };
    // Only the key itself takes a recorded limit back. Without it nobody said Anywhere.
    const missing = recorded.filter((key) => file.limits[key] === undefined);
    if (missing.includes(DEFAULT_KEY)) return { permissions: { stopped: gone }, lost: missing };
    // A hand edit counts as a choice too. Not remembered here, a failed step runs again.
    const keys = [...chosen(file), ...missing];
    if (keys.length !== recorded.length || keys.some((key) => !recorded.includes(key)))
      yield* (keys.length > 0 ? writeRecord(keys) : removeRecord).pipe(
        Effect.catchCause((cause) =>
          Effect.logWarning("could not update the Pi folder limit record", cause),
        ),
      );
    // A project's own lost limit stops Pi in that project only.
    const own = Object.fromEntries(missing.map((key) => [key, "only" as const]));
    const limits = { ...file.limits, ...own };
    const agentFolders = accountFolders(managed.withDefaults(file.parsed));
    return {
      permissions: {
        settings: settingsFor({ ...file, limits }),
        ...t3,
        agentFolders,
        damaged: false,
      },
      lost: missing,
    };
  });

  const current = lock.withPermit(read);
  return {
    read: Effect.map(current, ({ permissions }) => permissions),
    fileLost: settingsFileLost(fs, settingsPath),
    /**
     * Settings as the app shows them. A lost limit shows, and is saved, as Only the project: neither
     * an unrelated save nor an answer for the default may turn it into Anywhere. After a failed load,
     * the limits Pi runs with.
     */
    shown: (settings: ServerSettings, failed: boolean) =>
      Effect.map(current, ({ permissions, lost }): ServerSettings => {
        const inUse = "stopped" in permissions || !failed ? undefined : permissions.settings;
        const overrides: Record<string, ServerSettings["projectSettingsOverrides"][ProjectId]> = {
          ...settings.projectSettingsOverrides,
          ...inUse?.projectSettingsOverrides,
        };
        for (const id of lost.flatMap((key) => projectOf(key) ?? []))
          if (overrides[id]?.piFolderLimit === undefined)
            overrides[id] = { ...overrides[id], piFolderLimit: "only" };
        return {
          ...settings,
          piFolderLimit:
            "stopped" in permissions ? "only" : (inUse?.piFolderLimit ?? settings.piFolderLimit),
          projectSettingsOverrides: overrides,
        };
      }),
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
