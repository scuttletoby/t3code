// oxlint-disable effecttsgo/node-builtin-import, effecttsgo/global-timers -- Ask the Git and the file system that T3 and the agents use on this host.
import * as NodeChildProcess from "node:child_process";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import { foldPath, GIT_HOOKS, GIT_SETTINGS, RUN_LATER } from "./forkProtectedPaths.ts";

/** Where something that runs by itself really is, and why writing there asks. */
interface ProtectedPlace {
  readonly path: string;
  readonly reason: string;
}

// An agent's own run data, directly in its folder: many files, and no settings are loaded from there.
const RUN_DATA = new Set([
  ".tmp",
  "archived_sessions",
  "cache",
  "debug",
  "file-history",
  "generated_images",
  "logs",
  "projects",
  "session-env",
  "sessions",
  "shell-snapshots",
  "telemetry",
  "tmp",
  "todos",
  "worktrees",
]);
/** More than any real folder of settings holds. Past it T3 cannot tell, so the write asks. */
const MAX_ENTRIES = 50_000;
const MAX_LINKS = 40;
/** What Git reads in its own folder, also when it is not there yet. */
const GIT_NAMES = ["config", "config.worktree", "hooks", "info", "modules", "worktrees"];
const GIT_TIMEOUT_MS = 5_000;

const code = (error: unknown) => (error as NodeJS.ErrnoException | undefined)?.code;
const missing = (error: unknown) => {
  if (code(error) === "ENOENT" || code(error) === "ENOTDIR") return undefined;
  throw error;
};

/**
 * Where a path leads, also when the last link points at nothing yet: writing there makes the file.
 * Undefined where nothing can be read or made under that name.
 */
async function realPlace(path: string, hops = MAX_LINKS): Promise<string | undefined> {
  let candidate = path;
  for (;;) {
    const rest = NodePath.relative(candidate, path);
    try {
      return NodePath.join(await NodeFSP.realpath(candidate), rest);
    } catch (error) {
      // A loop leads nowhere, and a file has nothing below it.
      if (code(error) === "ELOOP" || code(error) === "ENOTDIR") return undefined;
      missing(error);
    }
    const parent = NodePath.dirname(candidate);
    const link = await NodeFSP.readlink(candidate).catch((error: unknown) =>
      code(error) === "EINVAL" ? undefined : missing(error),
    );
    if (link !== undefined) {
      if (hops === 0) return undefined;
      const next = NodePath.resolve(await NodeFSP.realpath(parent), link, rest);
      return realPlace(next, hops - 1);
    }
    if (parent === candidate) return path;
    candidate = parent;
  }
}

/**
 * What Git answers about `folder`. Only for commands that read: neither `rev-parse` nor `config`
 * starts a hook, a filter, a pager or anything else the settings name. Undefined outside a
 * repository. Rejects when Git is missing, hangs or refuses.
 */
const git = (folder: string, ...args: string[]) =>
  new Promise<string | undefined>((resolve, reject) => {
    const env: NodeJS.ProcessEnv = { ...process.env, LC_ALL: "C", GIT_OPTIONAL_LOCKS: "0" };
    // As for T3's own Git: the folder picks the repository.
    for (const name of ["GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_CONFIG"])
      delete env[name];
    const child = NodeChildProcess.execFile(
      "git",
      ["-C", folder, ...args],
      {
        // Windows looks for the program in the working folder first. Never in the project.
        cwd: NodePath.dirname(process.execPath),
        env,
        windowsHide: true,
        maxBuffer: 16 * 1024 * 1024,
      },
      (error, stdout, stderr) => {
        clearTimeout(late);
        if (!error) resolve(stdout);
        // Not for a `.git` that names a repository Git cannot find or use.
        else if (/^fatal: not a git repository \(or any /m.test(stderr)) resolve(undefined);
        else reject(error);
      },
    );
    // Not execFile's own limit: that one still waits for a Git that cannot be stopped.
    const late = setTimeout(() => {
      reject(new Error("git did not answer"));
      child.kill("SIGKILL");
    }, GIT_TIMEOUT_MS);
  });

/** A path in Git's settings. Undefined for another user's home, which is no project folder. */
function settingPath(value: string, base: string) {
  const home = process.env.HOME || NodeOS.homedir();
  const inHome = /^~([^/\\]*)(?:[/\\]|$)/.exec(value);
  if (!inHome) return value.startsWith("%(prefix)/") ? undefined : NodePath.resolve(base, value);
  if (inHome[1] && inHome[1] !== NodePath.basename(home)) return undefined;
  return NodePath.resolve(home, value.slice(inHome[0].length));
}

/** Every settings file Git reads or can read for `folder`, and the last `core.hooksPath`. */
async function gitSettings(folder: string) {
  const listed = await git(folder, "config", "--null", "--show-origin", "--includes", "--list");
  const fields = (listed ?? "").split("\0");
  const files = new Set<string>();
  let hooksPath: string | undefined;
  for (let index = 0; index + 1 < fields.length; index += 2) {
    const origin = fields[index]!;
    const entry = fields[index + 1]!;
    const end = entry.indexOf("\n");
    const key = (end < 0 ? entry : entry.slice(0, end)).toLowerCase();
    const value = end < 0 ? "" : entry.slice(end + 1);
    const file = origin.startsWith("file:") ? NodePath.resolve(folder, origin.slice(5)) : undefined;
    if (file !== undefined) files.add(file);
    if (key === "core.hookspath") hooksPath = value;
    // Also one that is empty or missing, or whose condition does not hold now.
    if (value && (key === "include.path" || /^includeif\..*\.path$/s.test(key))) {
      const included = settingPath(value, file === undefined ? folder : NodePath.dirname(file));
      if (included !== undefined) files.add(included);
    }
  }
  return { files: [...files], hooksPath };
}

/** The repository around `folder` and the places where Git finds what it runs. */
async function repository(folder: string) {
  const [where, settings] = await Promise.all([
    git(
      folder,
      "rev-parse",
      "--git-dir",
      "--git-common-dir",
      "--is-inside-work-tree",
      "--show-cdup",
    ),
    gitSettings(folder),
  ]);
  if (where === undefined) return { settings: settings.files, gitFolders: [], hooks: [], top: [] };
  const [gitDir, commonDir, inside, up, ...more] = where.replace(/\n$/, "").split("\n");
  // A line break in a folder's name leaves nothing to rely on.
  if (!gitDir || !commonDir || !/^(?:true|false)$/.test(inside ?? "") || more.length > 0)
    throw new Error("unexpected answer from git rev-parse");
  const gitFolders = [gitDir, commonDir].map((name) => NodePath.resolve(folder, name));
  const top = up === undefined ? undefined : NodePath.resolve(folder, up);
  const hooks = [NodePath.join(gitFolders[1]!, "hooks")];
  const named = settings.hooksPath && settingPath(settings.hooksPath, top ?? gitFolders[0]!);
  if (named) hooks.push(named);
  // Hook managers point Git at a folder "_" of starters. The scripts are beside it.
  if (named && NodePath.basename(named) === "_" && NodePath.dirname(named) !== top)
    hooks.push(NodePath.dirname(named));
  return { settings: settings.files, gitFolders, hooks, top: top === undefined ? [] : [top] };
}

/**
 * The real places of what runs by itself for these project folders and for the repository around
 * `folder`. A name alone does not tell: `.git` can be a file that names another folder, and any
 * listed name, hook or settings file can be a link into the project. Read again for every check, as
 * the layout can change while Pi works. Rejects when it cannot be told.
 */
export async function protectedPlaces(
  roots: readonly string[],
  folder: string,
): Promise<ReadonlyArray<ProtectedPlace>> {
  const places = new Map<string, string>();
  let entries = 0;
  const list = async (path: string) => {
    const found = await NodeFSP.readdir(path, { withFileTypes: true }).catch(missing);
    entries += found?.length ?? 0;
    if (entries > MAX_ENTRIES) throw new Error("too many files to check");
    return found ?? [];
  };
  /** Adds where `path` leads, and where the links in it lead. */
  const add = async (path: string, reason: string, skip?: ReadonlySet<string>): Promise<void> => {
    const real = await realPlace(path);
    if (real === undefined || places.has(real)) return;
    places.set(real, reason);
    await links(real, reason, skip);
  };
  const links = async (path: string, reason: string, skip?: ReadonlySet<string>) => {
    for (const entry of await list(path)) {
      const full = NodePath.join(path, entry.name);
      if (entry.isSymbolicLink()) await add(full, reason);
      else if (entry.isDirectory() && entry.name !== "node_modules" && !skip?.has(entry.name))
        await links(full, reason);
    }
  };
  const repositories = await Promise.all([...new Set([...roots, folder])].map(repository));
  const tops = [...new Set(repositories.flatMap(({ top }) => top))];
  const addGitFolder = async (path: string) => {
    const reason = RUN_LATER[".git"]!;
    const real = await realPlace(path);
    if (real === undefined) return;
    const found = await list(real);
    // A bare repository can hold its work trees. Those stay ordinary project folders.
    const workTrees = new Set(
      tops.flatMap((top) => {
        const inside = NodePath.relative(real, top);
        return inside && !NodePath.isAbsolute(inside) ? [inside.split(NodePath.sep)[0]!] : [];
      }),
    );
    workTrees.delete("..");
    if (workTrees.size === 0) places.set(real, reason);
    const names =
      workTrees.size === 0
        ? found.filter((entry) => entry.isSymbolicLink()).map(({ name }) => name)
        : [...GIT_NAMES, ...found.map(({ name }) => name)].filter((name) => !workTrees.has(name));
    for (const name of names) {
      const place = await realPlace(NodePath.join(real, name));
      if (place !== undefined && !places.has(place)) places.set(place, reason);
    }
  };
  for (const { gitFolders, hooks, settings } of repositories) {
    for (const hook of hooks) await add(hook, GIT_HOOKS);
    for (const file of settings) await add(file, GIT_SETTINGS);
    for (const name of new Set(gitFolders)) await addGitFolder(name);
  }
  for (const base of new Set([...roots, ...tops])) {
    const names = (await list(base)).map(({ name }) => name);
    for (const [place, reason] of Object.entries(RUN_LATER)) {
      const [first, ...rest] = place.split("/");
      for (const name of names.filter((name) => foldPath(name) === foldPath(first!))) {
        const path = NodePath.join(base, name, ...rest);
        await (place === ".git" ? addGitFolder(path) : add(path, reason, RUN_DATA));
      }
    }
  }
  return [...places].map(([path, reason]) => ({ path, reason }));
}
