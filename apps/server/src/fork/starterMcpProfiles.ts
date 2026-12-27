/**
 * Fork: the MCP profile each `delegate_task` child's starter picked (`narrowMcpProfile`), by thread id,
 * in a JSON file in the state folder (no schema change). Written before the dispatch; read for each
 * delegated child's profile, which the resolver cuts to what it would get without it.
 */
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Semaphore from "effect/Semaphore";

import * as ServerConfig from "../config.ts";

/** Keys of tasks sent to another machine (by clientRequestId), beside the children's thread ids. */
export const REMOTE_KEY_PREFIX = "remote-delegate:";

/** The record's file name, in the server's state folder. */
export const STARTER_MCP_PROFILES_FILE = "starter-mcp-profiles.json";

const VERSION = 1;

export interface StarterPickRecord {
  /** The profile name the starter picked. */
  readonly profile: string;
  /** The thread that started the child and named the pick. */
  readonly parentThreadId: ThreadId;
  readonly recordedAt: string;
}

export type StarterPicks =
  | { readonly ok: true; readonly picks: ReadonlyMap<string, StarterPickRecord> }
  | { readonly ok: false; readonly issue: string };

const NO_PICKS: StarterPicks = { ok: true, picks: new Map() };

const ENTRY_FIELDS: ReadonlySet<string> = new Set(["profile", "parentThreadId", "recordedAt"]);

const isRecord = (value: unknown): value is Readonly<Record<string, unknown>> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** The file's text, checked strictly: a field this version does not know refuses, never dropped. */
function decodeStarterPicks(text: string): StarterPicks {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return { ok: false, issue: "it is not JSON" };
  }
  if (!isRecord(value)) return { ok: false, issue: "it is not an object" };
  if (value.version !== VERSION) return { ok: false, issue: `its version is not ${VERSION}` };
  const extra = Object.keys(value).filter((key) => key !== "version" && key !== "threads");
  if (extra.length > 0) {
    return { ok: false, issue: `it has fields this version does not know (${extra.join(", ")})` };
  }
  if (!isRecord(value.threads)) return { ok: false, issue: "`threads` is not an object" };
  const picks = new Map<string, StarterPickRecord>();
  for (const [threadId, entry] of Object.entries(value.threads)) {
    const bad = (issue: string): StarterPicks => ({
      ok: false,
      issue: `thread ${threadId}: ${issue}`,
    });
    if (!isRecord(entry)) return bad("its entry is not an object");
    const unknown = Object.keys(entry).filter((key) => !ENTRY_FIELDS.has(key));
    if (unknown.length > 0) {
      return bad(`its entry has fields this version does not know (${unknown.join(", ")})`);
    }
    // A task for another machine records "" for one sent with no pick; a child here never does.
    const noPick = threadId.startsWith(REMOTE_KEY_PREFIX) ? "" : undefined;
    if (
      typeof entry.profile !== "string" ||
      (entry.profile.trim() === "" && noPick === undefined)
    ) {
      return bad("it names no profile");
    }
    if (typeof entry.parentThreadId !== "string") return bad("it has no parentThreadId");
    if (typeof entry.recordedAt !== "string") return bad("it has no recordedAt");
    picks.set(threadId, {
      profile: entry.profile.trim(),
      parentThreadId: ThreadId.make(entry.parentThreadId),
      recordedAt: entry.recordedAt,
    });
  }
  return { ok: true, picks };
}

const encodeStarterPicks = (picks: ReadonlyMap<string, StarterPickRecord>): string =>
  `${JSON.stringify({ version: VERSION, threads: Object.fromEntries(picks) }, null, 2)}\n`;

/**
 * A call that is starting a child: its pick (`""` for none), how many calls with the same command
 * id share it, whether it wrote the record, and whether the child was made.
 */
interface StarterPickClaim {
  readonly pick: string;
  count: number;
  readonly wrote: boolean;
  started: boolean;
}

/**
 * One lock and one set of claims per file in this server, however many stores were made for it:
 * a claim and the record it writes change together, under the lock.
 */
const shared = new Map<
  string,
  { readonly lock: Semaphore.Semaphore; readonly claims: Map<string, StarterPickClaim> }
>();
const sharedFor = (filePath: string) => {
  const found = shared.get(filePath);
  if (found !== undefined) return found;
  const made = { lock: Semaphore.makeUnsafe(1), claims: new Map<string, StarterPickClaim>() };
  shared.set(filePath, made);
  return made;
};

export interface StarterPickStore {
  /** Where the record is, for a message. */
  readonly where: string;
  /** The record; no file reads as no picks. */
  readonly read: Effect.Effect<StarterPicks>;
  /** Runs `effect` as the file's one writer; claims change only inside it. */
  readonly locked: <A, E, R>(effect: Effect.Effect<A, E, R>) => Effect.Effect<A, E, R>;
  /** Calls that are starting a child, by its id (or a remote task's key). */
  readonly claims: Map<string, StarterPickClaim>;
  /** Replaces the whole record (an atomic write); call it inside `locked`, on what `read` gave. */
  readonly write: (picks: ReadonlyMap<string, StarterPickRecord>) => Effect.Effect<void, string>;
}

/** The refusal of a delegated child's turn while the record cannot be read. */
export const unreadableStarterPicks = (where: string, issue: string): string =>
  `The MCP profiles that threads picked for their sub-agents (${where}) cannot be read: ${issue}. Fix that file (removing it gives each sub-agent the profile it would get without its starter's pick, never more than its parent's).`;

/**
 * The store in the server's state folder; `undefined` without the server's config (upstream's
 * adapter tests and tests of a service alone), where no pick can be recorded or read.
 */
export const makeStarterPickStore: Effect.Effect<StarterPickStore | undefined> = Effect.gen(
  function* () {
    const config = yield* Effect.serviceOption(ServerConfig.ServerConfig);
    const fileSystem = yield* Effect.serviceOption(FileSystem.FileSystem);
    const paths = yield* Effect.serviceOption(Path.Path);
    if (Option.isNone(config) || Option.isNone(fileSystem) || Option.isNone(paths)) {
      return undefined;
    }
    const fs = fileSystem.value;
    const path = paths.value;
    const filePath = path.join(config.value.stateDir, STARTER_MCP_PROFILES_FILE);
    const { lock, claims } = sharedFor(filePath);
    const read: Effect.Effect<StarterPicks> = fs.readFileString(filePath).pipe(
      Effect.map(decodeStarterPicks),
      Effect.catch((error) =>
        Effect.succeed<StarterPicks>(
          error._tag === "PlatformError" && error.reason._tag === "NotFound"
            ? NO_PICKS
            : { ok: false, issue: `it cannot be read (${error.message})` },
        ),
      ),
    );
    const write = (picks: ReadonlyMap<string, StarterPickRecord>) =>
      writeFileStringAtomically({ filePath, contents: encodeStarterPicks(picks) }).pipe(
        Effect.provideService(FileSystem.FileSystem, fs),
        Effect.provideService(Path.Path, path),
        Effect.mapError((error) => `it could not be written (${error.message})`),
      );
    return {
      where: `${STARTER_MCP_PROFILES_FILE} in the server's state folder`,
      read,
      locked: (effect) => lock.withPermits(1)(effect),
      claims,
      write,
    };
  },
);
