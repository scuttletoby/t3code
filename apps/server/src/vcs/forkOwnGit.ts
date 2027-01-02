// oxlint-disable effecttsgo/node-builtin-import -- Looks at .git and its index before Git is started.
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";
import type { VcsError } from "@t3tools/contracts";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";

import {
  gitCommandKind,
  gitSubcommandIndex,
  joinGitPrograms,
  looksIntoSubmodules,
  needsProgramNames,
  noHooksPathOn,
  ownGitArgs,
  parseGitPrograms,
  PROGRAM_SETTINGS,
  programsOff,
  startsNothing,
  withNoHooksPath,
  type GitCommandKind,
  type GitPrograms,
} from "./forkOwnGitRules.ts";
import type { ExecuteGitInput, GitVcsDriver, RepositoryHooksPolicy } from "./GitVcsDriver.ts";
import type * as VcsDriver from "./VcsDriver.ts";
import type { gitConfigEnv, VcsProcessInput } from "./VcsProcess.ts";

/**
 * Both places that start Git pass every command through `guard` (rules in `forkOwnGitRules.ts`). A
 * checkpoint stores files of an unknown filter as they are on disk and says so in its commit, so its
 * restore starts no such filter. One without that line is older or had none: filters run as before.
 */

interface GitInput {
  readonly cwd: string;
  readonly args: ReadonlyArray<string>;
  readonly env?: NodeJS.ProcessEnv;
}

/** Runs one reading Git command and fails when its output does not fit. Any exit code is fine. */
type Read<E, R> = (
  input: GitInput & { readonly stdin?: string; readonly maxOutputBytes: number },
) => Effect.Effect<{ readonly exitCode: number | null; readonly stdout: string }, E, R>;

/** `input` with more settings. `-c` ends a key at its first `=`, so a name with one goes in `env`. */
const withConfig = Effect.fnUntraced(function* <I extends GitInput>(
  input: I,
  entries: ReadonlyArray<readonly [string, string]>,
  addConfig: typeof gitConfigEnv,
) {
  const inArgs = entries.filter(([key]) => !key.includes("="));
  const args = [...inArgs.flatMap(([key, value]) => ["-c", `${key}=${value}`]), ...input.args];
  if (inArgs.length === entries.length) return { ...input, args };
  const hostEnv = yield* HostProcess.Environment;
  const platform = yield* HostProcess.Platform;
  const env = { ...input.env };
  for (const [key, value] of entries)
    if (key.includes("="))
      Object.assign(env, addConfig({ ...hostEnv, ...env }, key, value, platform));
  return { ...input, args, env };
});

const SETTINGS_MAX_BYTES = 4 * 1024 * 1024;
const LIST_MAX_BYTES = 512 * 1024 * 1024;
const MAX_SUBMODULE_DEPTH = 10;
const RAW_TRAILER = "T3-Raw-Filters: 1";

interface KnownPrograms {
  readonly programs: GitPrograms;
  /** The submodules whose settings are in `programs`. */
  readonly submodules: ReadonlySet<string>;
}

/** What a checkpoint or a restore changes for the commands inside it. */
interface Scope {
  readonly kind: Exclude<GitCommandKind, "asked">;
  readonly cwd: string;
  /** What `learn` found. Until then each command reads for itself. */
  known: KnownPrograms | null;
  readonly isCapture: boolean;
}
const Scope = Context.Reference<Scope | null>("t3/vcs/ForkOwnGit/Scope", {
  defaultValue: () => null,
});

/** A checkpoint reads Git's settings once anyway: this takes the names from there as well. */
const readsFilters = (args: ReadonlyArray<string>) =>
  args[gitSubcommandIndex(args)] === "config" &&
  args.includes("--get-regexp") &&
  args.at(-1)!.includes("filter\\..*");
const ALSO_PROGRAMS = `|(${PROGRAM_SETTINGS})`;
/** Takes the names from the result of the settings read that `guard` widened. */
export const learn = (
  input: GitInput,
  result: { readonly code: number | null; readonly stdout: string },
) =>
  Effect.map(Scope, (scope) => {
    // Git exits 1 when nothing matches.
    if (!scope?.isCapture || result.code === null || result.code > 1) return;
    if (!input.args.at(-1)?.endsWith(ALSO_PROGRAMS)) return;
    scope.known = { programs: parseGitPrograms(result.stdout), submodules: new Set() };
  });

const orUndefined = <A>(promise: Promise<A>) => promise.catch(() => undefined);

/** The folder Git starts in: `cwd` and each `-C` after it. */
function startFolder(input: GitInput): string {
  const end = gitSubcommandIndex(input.args);
  let folder = input.cwd;
  for (let index = 0; index + 1 < (end < 0 ? input.args.length : end); index++) {
    if (input.args[index] === "-C") folder = NodePath.resolve(folder, input.args[++index]!);
    else if (input.args[index] === "-c") index++;
  }
  return NodePath.resolve(folder);
}

/** The checkout around `folder` and its index, as Git finds them. */
async function findCheckout(folder: string) {
  for (let top = folder; ; top = NodePath.dirname(top)) {
    const entry = NodePath.join(top, ".git");
    const stat = await orUndefined(NodeFSP.stat(entry));
    if (stat?.isDirectory()) return { top, index: NodePath.join(entry, "index") };
    if (stat?.isFile()) {
      const target = /^gitdir: (.+?)\r?\n*$/s.exec(
        (await orUndefined(NodeFSP.readFile(entry, "utf8"))) ?? "",
      )?.[1];
      if (target) return { top, index: NodePath.resolve(top, target, "index") };
    }
    if (NodePath.dirname(top) === top) return undefined;
  }
}

/**
 * The paths of the submodules in an index of version 2 or 3. Undefined for any other one, which Git
 * has to read. Much quicker than Git for a large index, so a checkpoint does not get slower.
 */
function submodulesInIndex(bytes: Uint8Array): string[] | undefined {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (bytes.length < 32 || view.getUint32(0) !== 0x44495243 /* DIRC */) return undefined;
  const version = view.getUint32(4);
  if (version !== 2 && version !== 3) return undefined;
  const found: string[] = [];
  let at = 12;
  for (let left = view.getUint32(8); left > 0; left--) {
    if (at + 62 > bytes.length) return undefined;
    const flags = view.getUint16(at + 60);
    const name = at + (flags & 0x4000 ? 64 : 62);
    const length = flags & 0x0fff;
    const end = length < 0x0fff ? name + length : bytes.indexOf(0, name);
    // Not so for the longer names of SHA-256, and for a file that is cut off.
    if (end < 0 || bytes[end] !== 0) return undefined;
    if ((view.getUint16(at + 26) & 0o170000) === 0o160000)
      found.push(Buffer.from(bytes.subarray(name, end)).toString("utf8"));
    at += (end - at + 8) & ~7;
  }
  // A split index keeps its other entries in another file.
  while (at + 8 < bytes.length - 20) {
    if (view.getUint32(at) === 0x6c696e6b /* link */) return undefined;
    at += 8 + view.getUint32(at + 4);
  }
  return found;
}

// An index that did not change still names the same submodules.
const submodulesByIndex = new Map<string, { stamp: string; paths: ReadonlyArray<string> }>();
const MAX_KEPT_INDEXES = 256;

const listSubmodules = Effect.fnUntraced(function* <E, R>(
  read: Read<E, R>,
  folder: string,
  env: NodeJS.ProcessEnv | undefined,
) {
  const checkout = yield* Effect.promise(() => findCheckout(folder));
  if (checkout === undefined) return [];
  const ownIndex = env?.GIT_INDEX_FILE;
  const index = ownIndex ? NodePath.resolve(checkout.top, ownIndex) : checkout.index;
  const stat = yield* Effect.promise(() => orUndefined(NodeFSP.stat(index, { bigint: true })));
  // A repository without an index has no submodules yet.
  if (stat === undefined) return [];
  const stamp = `${stat.ino}:${stat.size}:${stat.mtimeNs}:${stat.ctimeNs}`;
  const kept = submodulesByIndex.get(index);
  let paths = kept?.stamp === stamp ? kept.paths : undefined;
  if (paths === undefined) {
    const bytes = yield* Effect.promise(() => orUndefined(NodeFSP.readFile(index)));
    paths = bytes && submodulesInIndex(bytes);
    if (paths === undefined) {
      const listed = yield* read({
        cwd: checkout.top,
        args: ["ls-files", "--stage", "-z"],
        ...(env ? { env } : {}),
        maxOutputBytes: LIST_MAX_BYTES,
      });
      paths = listed.stdout
        .split("\0")
        .flatMap((entry) => (entry.startsWith("160000 ") ? [entry.split("\t")[1]!] : []));
    }
    if (!ownIndex) {
      if (submodulesByIndex.size >= MAX_KEPT_INDEXES) submodulesByIndex.clear();
      submodulesByIndex.set(index, { stamp, paths });
    }
  }
  return paths.map((path) => NodePath.join(checkout.top, path));
});

/** What the settings name for a repository and, for a command that looks there, its submodules. */
const readPrograms = Effect.fnUntraced(function* <E, R>(
  read: Read<E, R>,
  input: GitInput,
  options: { readonly submodules: boolean; readonly known?: KnownPrograms | null },
) {
  const submodules = new Set(options.known?.submodules);
  const all = options.known ? [options.known.programs] : [];
  const settings = (from: GitInput) =>
    read({
      cwd: from.cwd,
      args: [...from.args, "config", "--null", "--get-regexp", PROGRAM_SETTINGS],
      // `git config` alone reads only the file this names.
      env: { ...from.env, GIT_CONFIG: undefined },
      maxOutputBytes: SETTINGS_MAX_BYTES,
      // Settings Git cannot read stop the command itself as well, with its own message.
    }).pipe(Effect.map((result) => parseGitPrograms(result.exitCode === 0 ? result.stdout : "")));

  if (!options.known)
    all.push(
      yield* settings({
        ...input,
        args: input.args.slice(0, Math.max(0, gitSubcommandIndex(input.args))),
      }),
    );
  let folders = options.submodules
    ? yield* listSubmodules(read, startFolder(input), input.env)
    : [];
  for (let depth = 0; folders.length > 0 && depth < MAX_SUBMODULE_DEPTH; depth++) {
    const found = yield* Effect.forEach(
      folders.filter((folder) => !submodules.has(folder)),
      Effect.fnUntraced(function* (folder) {
        submodules.add(folder);
        const isCheckedOut = yield* Effect.promise(() =>
          orUndefined(NodeFSP.stat(NodePath.join(folder, ".git"))),
        );
        if (isCheckedOut === undefined) return [];
        // Git clears these too before it starts in a submodule.
        const env = {
          ...input.env,
          GIT_DIR: undefined,
          GIT_WORK_TREE: undefined,
          GIT_COMMON_DIR: undefined,
          GIT_INDEX_FILE: undefined,
        };
        all.push(yield* settings({ cwd: folder, args: [], env }));
        return yield* listSubmodules(read, folder, env);
      }),
      { concurrency: 4 },
    );
    folders = found.flat();
  }
  return { programs: joinGitPrograms(all), submodules } satisfies KnownPrograms;
});

/**
 * Makes `git add` read the files of these filters again. Their entries come from HEAD or an older
 * checkpoint and hold what the filter made of them.
 */
const forgetFiltered = Effect.fnUntraced(function* <E, R>(
  read: Read<E, R>,
  input: GitInput,
  programs: GitPrograms,
  addConfig: typeof gitConfigEnv,
) {
  const index = input.env?.GIT_INDEX_FILE;
  const checkout = yield* Effect.promise(() => findCheckout(startFolder(input)));
  if (index === undefined || checkout === undefined) return;
  const env = { env: input.env!, maxOutputBytes: LIST_MAX_BYTES };
  // Quoted names are plain ASCII, so a name that is not valid text goes through unharmed.
  const quoted = ["-c", "core.quotePath=true"];
  const before = yield* Effect.promise(() => orUndefined(NodeFSP.stat(index)));
  const listed = yield* read({
    ...env,
    cwd: startFolder(input),
    args: [...quoted, "ls-files", "--stage", "--full-name"],
  });
  const entries = listed.stdout.split("\n").flatMap((line) => {
    const [, entry, path] = /^(100\d{3} [0-9a-f]+) 0\t(.+)$/.exec(line) ?? [];
    return entry === undefined ? [] : [{ entry, path: path! }];
  });
  if (entries.length === 0) return;
  const attributes = yield* read({
    ...env,
    cwd: checkout.top,
    args: [...quoted, "check-attr", "--stdin", "filter"],
    stdin: entries.map(({ path }) => `${path}\n`).join(""),
  });
  const values = attributes.stdout.split("\n");
  const names = new Set(programs.filters);
  const filtered = entries.filter(({ path }, at) =>
    names.has(values[at]?.slice(`${path}: filter: `.length) ?? ""),
  );
  if (filtered.length === 0) return;
  // An entry given by its name and content loses what Git knew about the file.
  const update = {
    ...env,
    cwd: checkout.top,
    args: [
      "-c",
      "core.splitIndex=false",
      "-c",
      "core.ignorestat=false",
      "update-index",
      "--index-info",
    ],
    stdin: filtered.map(({ entry, path }) => `${entry}\t${path}\n`).join(""),
  };
  yield* read(yield* withConfig(update, programsOff(programs), addConfig));
  // Git compares this with the files' own times, and would trust a file changed in between.
  if (before)
    yield* Effect.promise(() => orUndefined(NodeFSP.utimes(index, before.atime, before.mtime)));
});

/** The hooks folder for a command that may start no hook. Nobody can put one there. */
export const noHooksPath = Effect.gen(function* () {
  return noHooksPathOn(yield* HostProcess.Platform, yield* HostProcess.Environment);
});

const ASKED_COUNT = Symbol("t3/vcs/ForkOwnGit/argumentCount");
/** For an error: how many arguments the command had before the guard added its own. */
export const argumentCount = (input: {
  readonly args: ReadonlyArray<string>;
  readonly [ASKED_COUNT]?: number;
}): { readonly argumentCount?: number } => {
  const count = input[ASKED_COUNT];
  return count === undefined ? {} : { argumentCount: count };
};

/** For the reading commands of `guard` itself. */
const PROBE = {
  operation: "ForkOwnGit.read",
  outputMode: "error",
  allowNonZeroExit: true,
} as const;

/**
 * `given` as it may run. Commands a person or an agent asked for come back unchanged, but for the
 * hooks when `withoutHooks` (an automatic pull), and for the folder of a caller that wants none.
 */
const guard = Effect.fnUntraced(function* <I extends GitInput, E, R>(
  given: I,
  readWith: Read<E, R>,
  // Handed in: importing it here would load the modules that use this one in a circle.
  addConfig: typeof gitConfigEnv,
  withoutHooks: boolean,
) {
  const noHooks = yield* noHooksPath;
  const input = withNoHooksPath(given, noHooks);
  const scope = yield* Scope;
  if (scope?.isCapture && readsFilters(input.args))
    return {
      ...input,
      args: [...input.args.slice(0, -1), `(${input.args.at(-1)})${ALSO_PROGRAMS}`],
    };
  if (startsNothing(input.args)) return input;
  const read: Read<E, R> = (probe) =>
    readWith(
      startsNothing(probe.args) ? probe : { ...probe, args: ownGitArgs(probe.args, noHooks) },
    );
  const asked = gitCommandKind(input.args);
  const kind =
    scope !== null && asked !== "asked"
      ? scope.kind
      : asked === "asked" && withoutHooks
        ? "files"
        : asked;
  if (kind === "asked") return input;

  let entries: Array<readonly [string, string]> = [];
  let args = input.args;
  const command = args[gitSubcommandIndex(args)];
  if (needsProgramNames(args)) {
    const known = scope?.cwd === startFolder(input) ? scope.known : null;
    const submodules = looksIntoSubmodules(args);
    const { programs } =
      known && !submodules ? known : yield* readPrograms(read, input, { submodules, known });
    entries = programsOff(kind === "own" ? programs : { ...programs, filters: [] });
    const stored = known?.programs ?? programs;
    if (scope?.isCapture && command === "add" && stored.filters.length > 0)
      yield* forgetFiltered(read, input, stored, addConfig);
  } else if (scope?.isCapture && command === "commit-tree") {
    const known = scope.known ?? (yield* readPrograms(read, input, { submodules: false }));
    if (known.programs.filters.length > 0) args = [...args, "-m", RAW_TRAILER];
  }
  const own = { ...input, args: ownGitArgs(args, noHooks), [ASKED_COUNT]: input.args.length };
  return yield* withConfig(own, entries, addConfig);
});

/** `guard` for the Git driver, which starts Git without `VcsProcess`. */
export const guardDriver = (
  input: ExecuteGitInput,
  execute: GitVcsDriver["Service"]["execute"],
  addConfig: typeof gitConfigEnv,
  hooks: RepositoryHooksPolicy,
) => guard(input, (probe) => execute({ ...PROBE, ...probe }), addConfig, hooks._tag === "none");

/** `guard` for `VcsProcess`, which starts other programs too. */
export const guardProcess = <E, R>(
  input: VcsProcessInput,
  spawn: (
    probe: VcsProcessInput,
  ) => Effect.Effect<{ readonly code: number | null; readonly stdout: string }, E, R>,
  addConfig: typeof gitConfigEnv,
) =>
  input.command !== "git"
    ? Effect.succeed(input)
    : guard(
        input,
        (probe) =>
          Effect.map(spawn({ ...PROBE, command: "git", ...probe }), ({ code, stdout }) => ({
            exitCode: code,
            stdout,
          })),
        addConfig,
        false,
      );

/**
 * Puts checkpoints and restores into their scope. Replaces the operations in place, because a
 * checkpoint calls them again for each submodule.
 */
export function guardCheckpoints<I extends { readonly cwd: string }, A, E>(
  capture: { readonly once: (input: I) => Effect.Effect<A, E> },
  checkpoints: VcsDriver.VcsCheckpointOps,
  execute: VcsDriver.VcsDriver["Service"]["execute"],
) {
  const read: Read<VcsError, never> = (input) =>
    execute({
      operation: "ForkOwnGit.checkpoint",
      ...input,
      outputMode: "error",
      allowNonZeroExit: true,
    });
  const own = (cwd: string): Scope => ({
    kind: "own",
    cwd: NodePath.resolve(cwd),
    known: null,
    isCapture: false,
  });

  const { once } = capture;
  const { resolveCleanHead, restoreCheckpoint } = checkpoints;
  Object.assign(capture, {
    once: (input: I) =>
      Effect.suspend(() =>
        once(input).pipe(Effect.provideService(Scope, { ...own(input.cwd), isCapture: true })),
      ),
  });
  Object.assign(checkpoints, {
    resolveCleanHead: Effect.fnUntraced(function* (cwd) {
      const known = yield* readPrograms(read, { cwd, args: [] }, { submodules: false });
      // HEAD holds what the filters made of the files, not the files. A full checkpoint does.
      if (known.programs.filters.length > 0) return null;
      return yield* resolveCleanHead(cwd).pipe(
        Effect.provideService(Scope, { ...own(cwd), known }),
      );
    }),
    restoreCheckpoint: Effect.fnUntraced(function* (input) {
      const commit = yield* execute({
        operation: "ForkOwnGit.restore",
        cwd: input.cwd,
        args: ["cat-file", "commit", input.checkpointRef],
        allowNonZeroExit: true,
      });
      const isRaw = commit.exitCode === 0 && commit.stdout.split("\n").includes(RAW_TRAILER);
      return yield* restoreCheckpoint(input).pipe(
        Effect.provideService(Scope, {
          ...own(input.cwd),
          ...(isRaw ? {} : { kind: "files" }),
        }),
      );
    }),
  } satisfies Partial<VcsDriver.VcsCheckpointOps>);
}
