// oxlint-disable effecttsgo/node-builtin-import -- Match Pi's native realpath, lstat and hard-link checks on the host.
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import type {
  OrchestrationV2ProviderThread,
  OrchestrationV2ProviderTurn,
  PiFolderPolicy,
  ThreadId,
} from "@t3tools/contracts";
import type {
  ProviderAdapterOpenSessionInput,
  ProviderAdapterProtocolError,
} from "@t3tools/provider-core/server/ProviderAdapter";
import * as Context from "effect/Context";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as Queue from "effect/Queue";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";
import { foldPath, runLaterReason } from "./forkProtectedPaths.ts";
import { protectedPlaces, UnknownPlaces } from "./forkProtectedPlaces.ts";
import { piMcpConfig } from "./mcpExtensionSource.ts";
import {
  piRecordField,
  piRecordString,
  type PiRpcConnection,
  PiRpcError,
  type PiRpcRecord,
} from "./rpc.ts";

interface FolderRequest {
  name: string;
  builtin: boolean;
  mode: string;
  keys: string[];
  path?: string;
  absolute?: string;
}

interface Paths {
  path: typeof NodePath;
  fs: {
    realpath: (name: string) => Promise<string>;
    stat: (name: string) => Promise<{ isDirectory(): boolean; isFile(): boolean; nlink: number }>;
    lstat: (name: string) => Promise<unknown>;
  };
  /** Where what runs by itself really is, for these project folders and the repository around `folder`. */
  places?: typeof protectedPlaces;
}

const FILE_FIELDS = new Map([
  ["read", ["path", "offset", "limit"]],
  ["write", ["path", "content"]],
  ["edit", ["path", "edits", "oldText", "newText"]],
  ["grep", ["path", "pattern", "glob", "literal", "ignoreCase", "context", "limit"]],
  ["find", ["path", "pattern", "limit"]],
  ["ls", ["path", "limit"]],
]);

/** The server's policy, plus the places only the adapter knows. */
interface FolderPolicy extends PiFolderPolicy {
  /** Pi's own folder: its settings, sign-in data and global extensions. */
  readonly piFolder?: string;
  /** Extensions named in Pi's launch arguments. */
  readonly extensions?: readonly string[];
}

const T3_FOLDER = "T3 keeps its own settings and sign-in data in this folder.";
const T3_FILE = "T3 keeps its settings in this file, and the Pi folder limit is one of them.";
const PI_FOLDER = "Pi keeps its own settings, extensions and sign-in data in this folder.";
const UNKNOWN_PLACES = new UnknownPlaces({ why: "a folder cannot be read." }).message;
const isUnknownPlaces = Schema.is(UnknownPlaces);
const CHANGED_PLACE = "This path led to another place while T3 checked it:";
const HARD_LINK =
  "This file has another name on disk (a hard link), so it can also be a file outside the project. Package managers such as pnpm create such files.";

const isUnder = (path: string, folder: string, sep: string) =>
  path === folder || path.startsWith(folder.endsWith(sep) ? folder : folder + sep);

// Resolve the nearest existing parent for a new file. Never step over a
// dangling link.
async function resolveNearest(absolute: string, { fs: files, path: pathsApi }: Paths) {
  let candidate = absolute;
  for (;;) {
    const real = await files.realpath(candidate).catch((error: NodeJS.ErrnoException) => {
      if (error.code === "ENOENT") return undefined;
      throw error;
    });
    if (real !== undefined)
      return {
        target: pathsApi.join(real, pathsApi.relative(candidate, absolute)),
        exists: candidate === absolute,
        nearest: real,
        stat: await files.stat(real),
      };
    const entry = await files.lstat(candidate).catch((error: NodeJS.ErrnoException) => {
      if (error.code === "ENOENT") return undefined;
      throw error;
    });
    const parent = pathsApi.dirname(candidate);
    if (entry || parent === candidate) return;
    candidate = parent;
  }
}

/** Why this path asks although it may be inside the project. Both spellings count. */
async function protectedReason(
  tool: string,
  written: string,
  target: string,
  folder: string,
  realRoots: readonly string[],
  policy: FolderPolicy,
  paths: Paths,
) {
  const { sep, relative } = paths.path;
  const spellings = [written, target].map(foldPath);
  const roots = [...policy.roots, ...realRoots].map(foldPath);
  // Parts above the project folder are the person's choice, not Pi's.
  const inProject = (path: string) => {
    const root = roots.find((folder) => isUnder(path, folder, sep));
    return root === undefined ? path : relative(root, path);
  };
  const spelled = async (folder: string) => {
    const real = await resolveNearest(folder, paths).catch(() => undefined);
    return [folder, real?.target ?? folder].map(foldPath);
  };
  const reaches = (folders: readonly string[]) =>
    folders.some((folder) =>
      spellings.some(
        (path) =>
          isUnder(path, folder, sep) ||
          // A search reaches everything below its folder.
          ((tool === "grep" || tool === "find") && isUnder(folder, path, sep)),
      ),
    );
  if (policy.piFolder && reaches(await spelled(policy.piFolder))) return PI_FOLDER;
  for (const t3Folder of policy.t3Folders ?? []) {
    const folders = await spelled(t3Folder);
    // T3 keeps worktrees and new projects in its folder. Those stay ordinary project folders.
    const own = roots.filter((root) =>
      folders.some((folder) => root !== folder && isUnder(root, folder, sep)),
    );
    const inOwn = spellings.every((path) => own.some((root) => isUnder(path, root, sep)));
    if (!inOwn && reaches(folders)) return T3_FOLDER;
  }
  for (const t3File of policy.t3Files ?? []) if (reaches(await spelled(t3File))) return T3_FILE;
  if (!piMcpConfig.FILE_CHANGE_TOOLS.some((name) => name === tool)) return;
  for (const extension of policy.extensions ?? [])
    if (reaches(await spelled(extension))) return runLaterReason(".pi", sep);
  for (const path of spellings) {
    const reason = runLaterReason(inProject(path), sep);
    if (reason) return reason;
  }
  const places = await paths
    .places?.(realRoots, folder, policy.agentFolders)
    .catch((error: unknown) => (isUnknownPlaces(error) ? error.message : UNKNOWN_PLACES));
  if (typeof places === "string") return places;
  return places?.find(
    ({ path, except }) =>
      reaches([foldPath(path)]) &&
      !except?.some((root) => isUnder(foldPath(target), foldPath(root), sep)),
  )?.reason;
}

// Pi's read tool also tries other filename spellings when a file is missing,
// so only a verified existing file gets a free read.
async function fileDestination(
  tool: string,
  request: FolderRequest,
  paths: Paths,
  policy: FolderPolicy,
): Promise<{ target: string; inside: boolean; reason?: string | undefined } | undefined> {
  const fields = FILE_FIELDS.get(tool);
  const { absolute, path, keys } = request;
  if (!fields || typeof path !== "string") return;
  let target = path;
  const { fs: files, path: pathsApi } = paths;
  try {
    if (!absolute || !pathsApi.isAbsolute(absolute)) return { target, inside: false };
    target = absolute;
    if (
      !Array.isArray(keys) ||
      keys.some((key) => !fields.includes(key)) ||
      (pathsApi.sep === "\\" && /~[0-9]/.test(absolute))
    )
      return { target, inside: false };
    const nearest = await resolveNearest(absolute, paths);
    if (!nearest) return { target, inside: false };
    const folder = nearest.stat.isDirectory() ? nearest.nearest : pathsApi.dirname(nearest.nearest);
    target = nearest.target;
    const folders: string[] = [];
    // A folder that is gone gives no access. The others still count.
    for (const root of policy.roots) {
      const real = await files.realpath(root).catch(() => undefined);
      if (real !== undefined && (await files.stat(real)).isDirectory()) folders.push(real);
    }
    const reason = await protectedReason(tool, absolute, target, folder, folders, policy, paths);
    if (reason) return { target, inside: false, reason };
    // Git and the places took a moment. The answer is for where the path leads now.
    const now = await resolveNearest(absolute, paths);
    if (now?.target !== target) return { target, inside: false, reason: CHANGED_PLACE };
    const { exists, stat } = now;
    const inside = folders.some((folder) => isUnder(target, folder, pathsApi.sep));
    const linked = exists && stat.isFile() && stat.nlink !== 1;
    if (inside && linked) return { target, inside: false, reason: HARD_LINK };
    const verified = exists
      ? stat.isDirectory() || stat.isFile()
      : tool === "write" && stat.isDirectory();
    return { target, inside: inside && verified };
  } catch {
    // Unverified paths always require a decision.
  }
  return { target, inside: false };
}

// The extension supplies Pi's spelling of the path. Only the server supplies
// the grant, read for this thread from the current project settings.
export async function folderDecision(
  policy: FolderPolicy | undefined,
  query: string | undefined,
  paths: Paths = { fs: NodeFSP, path: NodePath, places: protectedPlaces },
) {
  if (policy?.stopped) return policy.stopped;
  if (policy?.limit === "anywhere") return "anywhere";
  if (policy?.limit === "only") return piMcpConfig.NO_SANDBOX;
  if (
    policy?.limit !== "ask" ||
    !Array.isArray(policy.roots) ||
    !policy.roots.length ||
    !policy.roots.every((root) => typeof root === "string" && paths.path.isAbsolute(root))
  )
    return piMcpConfig.UNREADABLE_POLICY;
  if (!query)
    return (
      "Ask before file access outside " +
      JSON.stringify(policy.roots) +
      ", and before changing project files that something runs later, such as .git and .pi. Every command needs approval and can reach other folders. T3 tools, subagents and project extensions are unavailable."
    );
  const request = JSON.parse(query) as FolderRequest;
  const { name, mode } = request;
  if (name === "tool_search" && request.builtin) return "allow";
  if (/^mcp__t3[-_]code(?:_direct)?__/.test(name) || name === "subagent")
    return name + " cannot enforce the project's folder limit.";
  if (name === "bash" || name === "powershell")
    return "ask:An approved command can reach other folders.";
  const destination =
    request.builtin === true ? await fileDestination(name, request, paths, policy) : undefined;
  if (!destination)
    return "ask:T3 cannot check this tool's files. It can reach other folders or run commands.";
  if (
    destination.inside &&
    (mode === "full-access" ||
      mode === "auto-accept-edits" ||
      !piMcpConfig.FILE_CHANGE_TOOLS.some((tool) => tool === name))
  )
    return "allow";
  return (
    "ask:" +
    (destination.reason ??
      (destination.inside ? "Project file:" : "Outside the project or unverified:")) +
    " " +
    JSON.stringify(destination.target)
  );
}

/** Pi's own folder and the extensions its launch arguments name, as Pi resolves them. */
function piPlaces(launch: PiLaunch) {
  const { environment, launchArgs, cwd } = launch;
  const home = environment["HOME"] || environment["USERPROFILE"] || NodeOS.homedir();
  const resolve = (path: string) =>
    NodePath.resolve(
      cwd,
      path.replace(/^~(?=$|[\\/])/, () => home),
    );
  const values = (...names: string[]) =>
    launchArgs.flatMap((arg, index) => {
      const next = launchArgs[index + 1];
      if (names.includes(arg) && next !== undefined) return [resolve(next)];
      const name = names.find((option) => arg.startsWith(option + "="));
      return name === undefined ? [] : [resolve(arg.slice(name.length + 1))];
    });
  const piFolder =
    values("--agent-dir").at(-1) ??
    resolve(environment["PI_CODING_AGENT_DIR"] || NodePath.join(home, ".pi", "agent"));
  return { piFolder, extensions: values("--extension", "-e") };
}

interface PiLaunch {
  readonly environment: NodeJS.ProcessEnv;
  readonly launchArgs: readonly string[];
  readonly cwd: string;
}

/**
 * What a folder limit changes about a Pi launch, or why Pi must not start. Only a verified OS sandbox
 * around the process tree could admit the "only" policy. The flag goes last: Pi takes the last trust
 * flag, and --no-approve beats saved trust and Pi's default.
 */
function limitedPiLaunch(
  policy: PiFolderPolicy | undefined,
  launchArgs: readonly string[],
): { readonly stopped?: string; readonly launchArgs?: readonly string[] } {
  if (policy?.stopped) return { stopped: policy.stopped };
  if (policy?.limit === "only") return { stopped: piMcpConfig.NO_SANDBOX };
  if (policy?.limit === "ask") return { launchArgs: [...launchArgs, "--no-approve"] };
  return policy?.limit === "anywhere" ? {} : { stopped: piMcpConfig.UNREADABLE_POLICY };
}

/** The limit of the project around a folder, for the short-lived Pi of a lookup or a helper text. */
export type PiFolderPolicyAt = (cwd: string) => Effect.Effect<PiFolderPolicy | undefined>;
export const noPiFolderLimit: PiFolderPolicyAt = () =>
  Effect.succeed({ limit: "anywhere", roots: [] });
export const PiFolderPolicyAt = Context.Reference<PiFolderPolicyAt>(
  "t3/provider-pi/PiFolderPolicyAt",
  {
    defaultValue: () => noPiFolderLimit,
  },
);
/** A host that cannot tell stops these launches, as an unreadable limit does. */
export const hostPiFolderPolicy = (host: {
  readonly piFolderPolicyAt?: PiFolderPolicyAt;
}): PiFolderPolicyAt => host.piFolderPolicyAt ?? (() => Effect.undefined);
/** What the limit changes about such a launch. Fails where Pi must not start. */
export const piLaunchUnder = Effect.fnUntraced(function* <E>(
  policyAt: PiFolderPolicyAt,
  cwd: string,
  launchArgs: readonly string[],
  stop: (detail: string) => E,
) {
  const { stopped, ...limited } = limitedPiLaunch(yield* policyAt(cwd), launchArgs);
  if (stopped !== undefined) return yield* Effect.fail(stop(stopped));
  return limited;
});
export const piLaunchAt = Effect.fnUntraced(function* (cwd: string, launchArgs: readonly string[]) {
  const stop = (detail: string) => new PiRpcError({ operation: "launch", detail });
  return yield* piLaunchUnder(yield* PiFolderPolicyAt, cwd, launchArgs, stop);
});

/** The thread a session copy is made for, where that is not the live one. */
export const PiFolderThread = Context.Reference<ThreadId | undefined>(
  "t3/provider-pi/PiFolderThread",
  {
    defaultValue: () => undefined,
  },
);

/** What the gate needs of the adapter's live Pi. */
interface LivePi<E> {
  readonly sessionEventPermit: Semaphore.Semaphore;
  readonly piAsyncRuns: Map<
    string,
    { readonly turn: Pick<PiTurnIds, "providerTurn" | "turnInput"> }
  >;
  readonly openTools: Map<string, unknown>;
  readonly asyncCompletionWakeHolds: Map<
    OrchestrationV2ProviderTurn["id"],
    OrchestrationV2ProviderThread["id"]
  >;
  readonly releaseAsyncCompletionWakeHolds: () => Effect.Effect<void, E>;
  readonly replaceConnection: () => Effect.Effect<void, E>;
  readonly isEnding: () => boolean;
  readonly events: () => PiRpcConnection["events"];
  readonly sessionPath: () => string | null | undefined;
  readonly request: (record: PiRpcRecord) => Effect.Effect<unknown, E>;
  /** The event reader waits for the gate and moves to the new process. */
  readonly holdPump: (gate: Deferred.Deferred<void>) => void;
  readonly freePump: (gate: Deferred.Deferred<void>) => void;
  readonly forgetWork: () => void;
  readonly forgetThread: () => void;
  readonly forgetSelection: () => void;
}
interface PiTurnIds {
  readonly providerTurn: { readonly id: OrchestrationV2ProviderTurn["id"] };
  readonly turnInput: {
    readonly providerThread: { readonly id: OrchestrationV2ProviderThread["id"] };
  };
}

export const piFolderChecks = Effect.fnUntraced(function* (
  input: ProviderAdapterOpenSessionInput,
  protocolError: (message: string) => ProviderAdapterProtocolError,
  { environment }: { readonly environment: NodeJS.ProcessEnv },
  { args: launchArgs }: { readonly args: readonly string[] },
  cwd: string,
) {
  const places = piPlaces({ environment, launchArgs, cwd });
  const current = (thread: ThreadId) => input.folderPolicy?.(thread) ?? Effect.undefined;
  // The thread whose limit the live Pi was checked for.
  let liveThread = input.threadId;
  // All interactive starts and copies pass this boundary. Returns what the limit changes
  // about Pi's launch.
  const require = Effect.fnUntraced(function* (thread: ThreadId | null | undefined) {
    const launch = limitedPiLaunch(yield* current(thread ?? liveThread), launchArgs);
    if (launch.stopped !== undefined) return yield* protocolError(launch.stopped);
    return launch;
  });
  // What the live Pi runs with.
  let liveLaunch = yield* require(liveThread);
  const permit = yield* Semaphore.make(1);
  const scope = yield* Effect.scope;
  // From the start of a restart until one ends well. The live Pi is not on its thread's session, so no
  // use may pass, and the event reader waits here: a Pi that ends now does not end T3's session.
  let unfinished: Deferred.Deferred<void> | undefined;
  let running: Fiber.Fiber<void, unknown> | undefined;
  const release = <E>(pi: LivePi<E>) =>
    Effect.suspend(() => {
      const gate = unfinished;
      if (!gate) return Effect.void;
      unfinished = undefined;
      pi.freePump(gate);
      return Effect.asVoid(Deferred.succeed(gate, undefined));
    });

  const restart = Effect.fnUntraced(function* <E>(pi: LivePi<E>, attach: boolean) {
    const sessionPath = attach ? pi.sessionPath() : undefined;
    // Ends the old process's event stream without reporting its exit.
    yield* Queue.fail(
      pi.events(),
      new PiRpcError({ operation: "exit", detail: "Pi restarts under the folder limit" }),
    );
    // Work the old process did on its own ends with it. A turn must not wait for it.
    yield* pi.sessionEventPermit.withPermits(1)(
      Effect.gen(function* () {
        pi.forgetWork();
        pi.openTools.clear();
        for (const { turn } of pi.piAsyncRuns.values())
          pi.asyncCompletionWakeHolds.set(turn.providerTurn.id, turn.turnInput.providerThread.id);
        pi.piAsyncRuns.clear();
        yield* pi.releaseAsyncCompletionWakeHolds();
        if (!attach) pi.forgetThread();
      }),
    );
    yield* pi.replaceConnection();
    if (sessionPath == null) return;
    const switched = yield* pi.request({ type: "switch_session", sessionPath });
    if (piRecordField(switched, "cancelled") === true)
      return yield* protocolError("A Pi extension cancelled the session switch");
  });

  return {
    require,
    liveLaunch: () => liveLaunch,
    /** Read the limit again for the process that replaces the live one. */
    renewLaunch: Effect.gen(function* () {
      liveLaunch = yield* require(liveThread);
    }),
    /**
     * Before any use of the live Pi for a thread. It stops where the folder limit stops Pi. A Pi
     * opened before the limit may run the project's own extensions, and a switch, fork or prompt
     * runs them again, so it is replaced first. `attach` puts the new one on the thread's session;
     * a registration attaches it by itself.
     */
    gate: <E>(pi: LivePi<E>) =>
      Effect.fnUntraced(function* (thread: ThreadId, attach = true) {
        const session = pi.sessionPath();
        // The restart of a use that was cut off is still at work.
        if (running) yield* Fiber.await(running);
        const needed = yield* require(thread);
        liveThread = thread;
        // An unfinished restart is done again under every limit, as Pi has an empty session.
        if (unfinished || (needed.launchArgs && !liveLaunch.launchArgs)) {
          if (pi.isEnding()) {
            yield* release(pi);
            return yield* protocolError("Cannot use a Pi session after its closure");
          }
          unfinished ??= yield* Deferred.make<void>();
          pi.holdPump(unfinished);
          // Not in the caller, whose end would leave Pi between two processes.
          const fiber = yield* restart(pi, attach).pipe(
            Effect.tap(() => Effect.sync(pi.forgetSelection)),
            Effect.andThen(release(pi)),
            Effect.forkIn(scope),
          );
          running = fiber;
          yield* Fiber.join(fiber);
        }
        if (attach && pi.sessionPath() !== session)
          return yield* protocolError(
            "Pi left this thread while it restarted under the folder limit",
          );
      }, permit.withPermit),
    isRequest: (event: PiRpcRecord) =>
      event["method"] === "input" && event["title"] === piMcpConfig.FOLDER_POLICY_REQUEST,
    reply: Effect.fnUntraced(function* (
      connection: PiRpcConnection,
      event: PiRpcRecord,
      state: { readonly providerThread: { readonly appThreadId: ThreadId | null } } | null,
    ) {
      const policy = yield* current(state?.providerThread.appThreadId ?? liveThread);
      const value = yield* Effect.promise(() =>
        folderDecision(
          policy && { ...policy, ...places },
          piRecordString(event, "placeholder"),
        ).catch(() => piMcpConfig.UNREADABLE_POLICY),
      );
      yield* connection.send({ type: "extension_ui_response", id: event["id"], value });
    }),
  };
});
