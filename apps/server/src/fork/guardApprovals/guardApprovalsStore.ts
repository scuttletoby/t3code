/**
 * Fork (issue 1824): the folder an agent guard and this server share (`<stateDir>/guard-approvals`,
 * env `T3CODE_GUARD_APPROVALS_DIR`). The guard writes `requests/<id>.json`; only this server writes
 * `decisions/<id>.json` (linked, never over an earlier one) and `woken/<id>.json` (wake went out).
 * Request fields are untrusted: a bad file is skipped and named; an unreadable folder says so.
 */
import * as SecureRandom from "effect/crypto/SecureRandom";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import type * as PlatformError from "effect/PlatformError";

import * as ServerConfig from "../../config.ts";

/** The folder in the server's state folder. */
export const GUARD_APPROVALS_FOLDER = "guard-approvals";
/** The env var provider sessions get it in, next to T3CODE_THREAD_ID, so guard hooks find it. */
export const GUARD_APPROVALS_ENV = "T3CODE_GUARD_APPROVALS_DIR";
/** A request with no decision is pending while younger than this; older ones may be pruned. */
export const PENDING_MS = 7 * 24 * 60 * 60 * 1000;
/** How long an approval lets the guard run the command (`until` in the decision). */
export const DECISION_VALID_MS = 24 * 60 * 60 * 1000;
/** A request file larger than this is skipped (a command is text, not a payload). */
const FILE_MAX_BYTES = 256 * 1024;
const ID = /^[a-z0-9]{16}$/;
const GUARD = /^[A-Za-z0-9._-]{1,64}$/;
const THREAD_ID = /^[^\s\u0000-\u001f\u007f]{1,256}$/;
const SHA256 = /^[0-9a-f]{64}$/;
const ABSOLUTE = /^(?:\/|[A-Za-z]:[\\/])/;

export const isGuardApprovalId = (id: string) => ID.test(id);

/** A time in a file: ms since the epoch, or ISO 8601 text; `null` when it is neither. */
export function timeOf(value: unknown): number | null {
  const ms = typeof value === "string" ? Date.parse(value) : value;
  return typeof ms === "number" && Number.isFinite(ms) && ms > 0 ? ms : null;
}

/** The guard's file, as read: every field checked for shape. */
export interface GuardRequest {
  readonly id: string;
  readonly guard: string;
  /** The guard's T3CODE_THREAD_ID; `null` when the session had none (not a T3 thread). */
  readonly threadId: string | null;
  readonly command: string;
  readonly commandSha256: string;
  readonly cwd: string;
  readonly reason: string;
  readonly createdAt: number;
}

/**
 * The server's file: what the guard reads to let the command run once. Times are ms here and
 * ISO 8601 (UTC, `Z`) in the file, as the guard reads them; it trusts at most 24 h after decidedAt.
 */
export interface GuardDecision {
  readonly version: 1;
  readonly id: string;
  readonly decision: "approved" | "declined";
  readonly commandSha256: string;
  readonly cwd: string;
  readonly decidedAt: number;
  readonly until: number;
}

export interface GuardSkipped {
  readonly file: string;
  readonly issue: string;
}

type Decoded = { readonly ok: true; readonly request: GuardRequest } | GuardSkippedIssue;
type GuardSkippedIssue = { readonly ok: false; readonly issue: string };

const bad = (issue: string): GuardSkippedIssue => ({ ok: false, issue });

/** A request file's text as a request, or what is wrong with it. `file` is its name in `requests/`. */
export function decodeGuardRequest(file: string, text: string): Decoded {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return bad("it is not JSON (a write cut short?)");
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return bad("it is not a JSON object");
  }
  const r = parsed as Record<string, unknown>;
  if (r.version !== 1) {
    return bad(
      `its version is ${JSON.stringify(r.version) ?? "missing"}, not 1, the one this T3 Code reads`,
    );
  }
  if (typeof r.id !== "string" || !ID.test(r.id))
    return bad("its id is not 16 letters a-z or digits");
  if (file !== `${r.id}.json`) return bad("its name is not <its id>.json");
  if (typeof r.guard !== "string" || !GUARD.test(r.guard))
    return bad("its guard is not a plain name");
  if (r.threadId !== null && (typeof r.threadId !== "string" || !THREAD_ID.test(r.threadId))) {
    return bad("its threadId is not a thread id or null");
  }
  if (typeof r.command !== "string" || r.command.trim() === "" || r.command.includes("\u0000")) {
    return bad("its command is empty or not text");
  }
  if (typeof r.commandSha256 !== "string" || !SHA256.test(r.commandSha256)) {
    return bad("its commandSha256 is not 64 lowercase hex digits");
  }
  if (
    typeof r.cwd !== "string" ||
    r.cwd.length > 4096 ||
    !ABSOLUTE.test(r.cwd) ||
    /[\u0000-\u001f]/.test(r.cwd)
  ) {
    return bad("its cwd is not an absolute folder path");
  }
  if (typeof r.reason !== "string") return bad("its reason is not text");
  const createdAt = timeOf(r.createdAt);
  if (createdAt === null) return bad("its createdAt is not a time (ms or ISO 8601)");
  return {
    ok: true,
    request: {
      id: r.id,
      guard: r.guard,
      threadId: r.threadId,
      command: r.command,
      commandSha256: r.commandSha256,
      cwd: r.cwd,
      // One line of at most 300 characters, as the contract has it, whatever the file holds.
      reason: r.reason.replace(/\s+/g, " ").trim().slice(0, 300),
      createdAt,
    },
  };
}

/** The decision as its file holds it: times as ISO 8601 text in UTC. */
export const encodeDecision = (d: GuardDecision) =>
  `${JSON.stringify({
    ...d,
    decidedAt: DateTime.formatIso(DateTime.makeUnsafe(d.decidedAt)),
    until: DateTime.formatIso(DateTime.makeUnsafe(d.until)),
  })}\n`;

const decodeDecision = (text: string): GuardDecision | null => {
  try {
    const d = JSON.parse(text) as Record<string, unknown> | null;
    if (d === null || typeof d !== "object") return null;
    const decidedAt = timeOf(d.decidedAt);
    const until = timeOf(d.until);
    return (d.decision === "approved" || d.decision === "declined") &&
      decidedAt !== null &&
      until !== null
      ? ({ ...d, decidedAt, until } as unknown as GuardDecision)
      : null;
  } catch {
    return null;
  }
};

export type RequestsRead =
  | {
      readonly ok: true;
      /** Every request read, whatever its age or decision. */
      readonly requests: ReadonlyArray<GuardRequest>;
      readonly skipped: ReadonlyArray<GuardSkipped>;
      /** Ids that have a decision file. */
      readonly decided: ReadonlySet<string>;
    }
  | { readonly ok: false; readonly issue: string };

/** A decision's file now: none, the decision, or a file that exists but is not one (decided all the same). */
export type DecisionRead =
  | { readonly type: "none" }
  | { readonly type: "read"; readonly decision: GuardDecision }
  | { readonly type: "unreadable" };

export interface GuardApprovalsStore {
  /** The folder's absolute path; `null` when this server keeps none (a test of a part alone). */
  readonly dir: string | null;
  readonly read: Effect.Effect<RequestsRead>;
  readonly decision: (id: string) => Effect.Effect<DecisionRead>;
  /** Writes the decision unless one exists ("already"); fails with the reason when it cannot. */
  readonly writeDecision: (decision: GuardDecision) => Effect.Effect<"written" | "already", string>;
  /** Whether the decision's wake went out (or nobody was left to wake). */
  readonly woken: (id: string) => Effect.Effect<boolean>;
  /** Best effort: a mark that is not written means one more wake at worst, never a lost one. */
  readonly markWoken: (id: string, threadId: string | null, at: number) => Effect.Effect<void>;
  /** Ids that have a decision file, for the start's sweep. */
  readonly decisionIds: Effect.Effect<ReadonlyArray<string>>;
  /** Makes the folders (0700) and removes requests, decisions and marks older than 7 days. */
  readonly tidy: (now: number) => Effect.Effect<void>;
}

const isNotFound = (error: PlatformError.PlatformError) =>
  error._tag === "PlatformError" && error.reason._tag === "NotFound";

const NO_STORE: GuardApprovalsStore = {
  dir: null,
  read: Effect.succeed({ ok: true, requests: [], skipped: [], decided: new Set() }),
  decision: () => Effect.succeed({ type: "none" }),
  writeDecision: () => Effect.fail("This server keeps no guard approvals."),
  woken: () => Effect.succeed(true),
  markWoken: () => Effect.void,
  decisionIds: Effect.succeed([]),
  tidy: () => Effect.void,
};

/**
 * This server's folder as an absolute path, for `T3CODE_GUARD_APPROVALS_DIR` in each agent's env;
 * `null` without the server's config (then the env is not set and the guard approves nothing).
 */
export const guardApprovalsDir: Effect.Effect<string | null> = Effect.gen(function* () {
  const config = yield* Effect.serviceOption(ServerConfig.ServerConfig);
  const paths = yield* Effect.serviceOption(Path.Path);
  if (Option.isNone(config) || Option.isNone(paths)) return null;
  return paths.value.resolve(paths.value.join(config.value.stateDir, GUARD_APPROVALS_FOLDER));
});

/** The store of this server's state folder; without the server's config, none. */
export const makeGuardApprovalsStore: Effect.Effect<GuardApprovalsStore> = Effect.gen(function* () {
  const config = yield* Effect.serviceOption(ServerConfig.ServerConfig);
  const fileSystem = yield* Effect.serviceOption(FileSystem.FileSystem);
  const paths = yield* Effect.serviceOption(Path.Path);
  if (Option.isNone(config) || Option.isNone(fileSystem) || Option.isNone(paths)) return NO_STORE;
  const fs = fileSystem.value;
  const path = paths.value;
  const dir = path.resolve(path.join(config.value.stateDir, GUARD_APPROVALS_FOLDER));
  const requestsDir = path.join(dir, "requests");
  const decisionsDir = path.join(dir, "decisions");
  const wokenDir = path.join(dir, "woken");

  /** `<id>.json` names in a folder; a missing folder has none. */
  const idsIn = (folder: string) =>
    fs.readDirectory(folder).pipe(
      Effect.map((names) =>
        names.flatMap((name) => {
          const id = name.endsWith(".json") ? name.slice(0, -5) : "";
          return ID.test(id) ? [id] : [];
        }),
      ),
      Effect.catchIf(isNotFound, () => Effect.succeed<Array<string>>([])),
    );

  const readOne = Effect.fn("guardApprovals.readOne")(
    function* (name: string, type: FileSystem.File.Type) {
      if (type !== "File") return bad("it is not a plain file");
      if (!name.endsWith(".json")) return bad("it is not a request (<id>.json)");
      const file = path.join(requestsDir, name);
      const info = yield* fs.stat(file);
      if (Number(info.size) > FILE_MAX_BYTES)
        return bad(`it is larger than ${FILE_MAX_BYTES} bytes`);
      return decodeGuardRequest(name, yield* fs.readFileString(file));
    },
    (effect, name) =>
      effect.pipe(
        // Gone between the listing and the read (pruned, or renamed over): not a problem to show.
        Effect.catch((error) =>
          Effect.succeed<Decoded | null>(
            isNotFound(error) ? null : bad(`it cannot be read (${error.message})`),
          ),
        ),
        Effect.map((decoded) => ({ name, decoded })),
      ),
  );

  const read: Effect.Effect<RequestsRead> = Effect.gen(function* () {
    const entries = yield* fs
      .readDirectoryEntries(requestsDir)
      .pipe(Effect.catchIf(isNotFound, () => Effect.succeed([])));
    const decided = new Set(yield* idsIn(decisionsDir));
    // A dot file or `.tmp` is a write still in flight (the guard writes a temp file, then renames it).
    const shown = entries.filter((e) => !e.name.startsWith(".") && !e.name.endsWith(".tmp"));
    const results = yield* Effect.forEach(shown, (e) => readOne(e.name, e.type), {
      concurrency: 8,
    });
    const requests: Array<GuardRequest> = [];
    const skipped: Array<GuardSkipped> = [];
    for (const { name, decoded } of results) {
      if (decoded === null) continue;
      if (decoded.ok) requests.push(decoded.request);
      else skipped.push({ file: name, issue: decoded.issue });
    }
    return { ok: true as const, requests, skipped, decided };
  }).pipe(
    Effect.catch((error) =>
      Effect.succeed<RequestsRead>({
        ok: false,
        issue: `the folder ${dir} cannot be read (${error.message})`,
      }),
    ),
  );

  const decision = (id: string): Effect.Effect<DecisionRead> =>
    fs.readFileString(path.join(decisionsDir, `${id}.json`)).pipe(
      Effect.map((text): DecisionRead => {
        const decoded = decodeDecision(text);
        return decoded === null ? { type: "unreadable" } : { type: "read", decision: decoded };
      }),
      Effect.catch((error) =>
        Effect.succeed<DecisionRead>(isNotFound(error) ? { type: "none" } : { type: "unreadable" }),
      ),
    );

  const writeDecision = Effect.fn("guardApprovals.writeDecision")(
    function* (value: GuardDecision) {
      yield* fs.makeDirectory(decisionsDir, { recursive: true, mode: 0o700 });
      const final = path.join(decisionsDir, `${value.id}.json`);
      const temp = path.join(decisionsDir, `.${value.id}.${SecureRandom.uuidV4Unsafe()}.tmp`);
      const bytes = new TextEncoder().encode(encodeDecision(value));
      return yield* Effect.gen(function* () {
        // Whole and on disk before it has its name: the guard never reads half a decision.
        yield* Effect.scoped(
          fs
            .open(temp, { flag: "wx", mode: 0o600 })
            .pipe(Effect.flatMap((file) => file.writeAll(bytes).pipe(Effect.andThen(file.sync)))),
        );
        yield* fs.chmod(temp, 0o600);
        // link() never replaces a file: of two taps, the second finds the first's decision.
        return yield* fs.link(temp, final).pipe(
          Effect.as("written" as const),
          Effect.catchIf(
            (error) => error.reason._tag === "AlreadyExists",
            () => Effect.succeed("already" as const),
          ),
        );
      }).pipe(Effect.ensuring(fs.remove(temp).pipe(Effect.ignore)));
    },
    Effect.mapError(
      (error) => `the decision could not be written in ${decisionsDir} (${error.message})`,
    ),
  );

  const woken = (id: string) =>
    fs.exists(path.join(wokenDir, `${id}.json`)).pipe(Effect.orElseSucceed(() => false));

  const markWoken = (id: string, threadId: string | null, at: number) =>
    fs.makeDirectory(wokenDir, { recursive: true, mode: 0o700 }).pipe(
      Effect.andThen(
        fs.writeFileString(
          path.join(wokenDir, `${id}.json`),
          `${JSON.stringify({ id, threadId, wokenAt: at })}\n`,
          { mode: 0o600 },
        ),
      ),
      Effect.catch((error) =>
        Effect.logWarning("guard approvals: the wake mark could not be written", {
          id,
          reason: error.message,
        }),
      ),
    );

  /** Removes `<folder>/<name>` when `old(name, text)` says so; errors only logged. */
  const prune = (folder: string, old: (name: string, text: string) => boolean) =>
    fs.readDirectory(folder).pipe(
      Effect.catchIf(isNotFound, () => Effect.succeed<Array<string>>([])),
      Effect.flatMap((names) =>
        Effect.forEach(
          names,
          (name) =>
            fs.readFileString(path.join(folder, name)).pipe(
              Effect.flatMap((text) =>
                old(name, text) ? fs.remove(path.join(folder, name)) : Effect.void,
              ),
              Effect.ignore,
            ),
          { concurrency: 4, discard: true },
        ),
      ),
      Effect.catch((error) =>
        Effect.logWarning("guard approvals: could not tidy a folder", {
          folder,
          reason: error.message,
        }),
      ),
    );

  const tidy = Effect.fn("guardApprovals.tidy")(function* (now: number) {
    for (const folder of [dir, requestsDir, decisionsDir]) {
      yield* fs.makeDirectory(folder, { recursive: true, mode: 0o700 }).pipe(Effect.ignore);
    }
    const before = now - PENDING_MS;
    const timeIn = (text: string, key: string) => {
      try {
        return timeOf((JSON.parse(text) as Record<string, unknown> | null)?.[key]);
      } catch {
        return null;
      }
    };
    // Only files this contract names: a foreign file stays, and stays named on the page.
    yield* prune(requestsDir, (name, text) => {
      const decoded = decodeGuardRequest(name, text);
      return decoded.ok && decoded.request.createdAt < before;
    });
    yield* prune(decisionsDir, (name, text) => {
      if (name.startsWith(".") && name.endsWith(".tmp")) return true; // a write a stop cut short
      const at = timeIn(text, "decidedAt");
      return ID.test(name.slice(0, -5)) && at !== null && at < before;
    });
    yield* prune(wokenDir, (_name, text) => {
      const at = timeIn(text, "wokenAt");
      return at !== null && at < before;
    });
  });

  const store: GuardApprovalsStore = {
    dir,
    read,
    decision,
    writeDecision,
    woken,
    markWoken,
    decisionIds: idsIn(decisionsDir).pipe(Effect.orElseSucceed(() => [])),
    tidy,
  };
  return store;
});
