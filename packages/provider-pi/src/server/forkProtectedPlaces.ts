// oxlint-disable effecttsgo/node-builtin-import, effecttsgo/global-timers -- Ask the Git and the file system that T3 and the agents use on this host.
import * as NodeChildProcess from "node:child_process";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as Schema from "effect/Schema";
import { foldPath, GIT_HOOKS, GIT_SETTINGS, RUN_LATER } from "./forkProtectedPaths.ts";

/** Where something that runs by itself really is, and why writing there asks. */
interface ProtectedPlace {
  readonly path: string;
  readonly reason: string;
  /** Project folders in it that stay ordinary ones. */
  readonly except?: readonly string[];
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
/** Where a name on disk is not valid text, Node puts this sign and the real name is lost. */
const LOST_TEXT = "\uFFFD";
const WINDOWS = NodePath.sep === "\\";
const MAX_LINKS = 40;
const HOME_LINKS_MS = 30_000;
/** What Git reads in its own folder, also when it is not there yet. */
const GIT_NAMES = ["config", "config.worktree", "hooks", "info", "modules", "worktrees"];
const GIT_TIMEOUT_MS = 5_000;

/** Why the places cannot be told, in words for the person who is asked. */
export class UnknownPlaces extends Schema.TaggedError<UnknownPlaces>()("UnknownPlaces", {
  why: Schema.String,
}) {
  override get message() {
    return `T3 cannot tell where Git and the agents keep what they run here: ${this.why}`;
  }
}
const unknown = (why: string) => new UnknownPlaces({ why });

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
  const real = await follow(path, hops);
  if (real?.includes(LOST_TEXT))
    throw unknown(`a name in ${JSON.stringify(real)} is not valid text.`);
  return real;
}
async function follow(path: string, hops: number): Promise<string | undefined> {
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
      return follow(next, hops - 1);
    }
    if (parent === candidate) return path;
    candidate = parent;
  }
}

/** Where the agents keep their settings when it is not a listed name in the home folder. */
function agentFolders() {
  const { CLAUDE_CONFIG_DIR, CODEX_HOME, GEMINI_HOME, XDG_CONFIG_HOME } = process.env;
  const configs = [XDG_CONFIG_HOME, ...homeFolders().map((home) => NodePath.join(home, ".config"))];
  return [
    CLAUDE_CONFIG_DIR,
    CODEX_HOME,
    GEMINI_HOME,
    ...configs.map((config) => config && NodePath.join(config, "opencode")),
  ].flatMap((folder) => (folder ? [NodePath.resolve(folder)] : []));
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
        else if (code(error) === "ENOENT") reject(unknown("Git is missing."));
        else reject(unknown("Git cannot read this folder's repository or settings."));
      },
    );
    // Not execFile's own limit: that one still waits for a Git that cannot be stopped.
    const late = setTimeout(() => {
      reject(unknown("Git did not answer."));
      child.kill("SIGKILL");
    }, GIT_TIMEOUT_MS);
  });

/** The person's home folder, under each name a program on this computer finds it by. */
function homeFolders() {
  const { HOME, HOMEDRIVE, HOMEPATH } = process.env;
  // Git for Windows takes the drive and the path before the profile folder.
  const drive = WINDOWS && HOMEDRIVE && HOMEPATH ? HOMEDRIVE + HOMEPATH : "";
  return [...new Set([HOME, drive, NodeOS.homedir()].filter((home) => home))] as string[];
}

/** Where a path in Git's settings can lead. Nowhere for another user's home, which is no project folder. */
function settingPaths(value: string, base: string): string[] {
  // Since 2.52 Git takes this as a mark, before that as a part of the name.
  const marked = /^:\(optional\)(.+)$/s.exec(value)?.[1];
  if (marked) return [NodePath.resolve(base, value), ...settingPaths(marked, base)];
  const inHome = /^~([^/\\]*)(?:[/\\]|$)/.exec(value);
  if (!inHome) return value.startsWith("%(prefix)/") ? [] : [NodePath.resolve(base, value)];
  return homeFolders().flatMap((home) =>
    inHome[1] && inHome[1] !== NodePath.basename(home)
      ? []
      : [NodePath.resolve(home, value.slice(inHome[0].length))],
  );
}

/**
 * The settings files Git reads for every repository, there or not: one that is not there yet takes
 * effect as soon as it is made. `git config --list` names only those that are there.
 */
async function fixedGitSettings(folder: string) {
  const { APPDATA, GIT_CONFIG_GLOBAL, GIT_CONFIG_SYSTEM, XDG_CONFIG_HOME } = process.env;
  // Git since 2.41 says where it looks. An older one has the usual place.
  const system = await git(folder, "var", "GIT_CONFIG_SYSTEM").catch(() => undefined);
  const homes = homeFolders();
  return [
    ...(system ?? "").split(/\r?\n/),
    GIT_CONFIG_SYSTEM,
    WINDOWS ? undefined : "/etc/gitconfig",
    GIT_CONFIG_GLOBAL,
    ...homes.map((home) => NodePath.join(home, ".gitconfig")),
    ...[XDG_CONFIG_HOME, ...homes.map((home) => NodePath.join(home, ".config"))].map(
      (config) => config && NodePath.join(config, "git", "config"),
    ),
    // Git for Windows also looks here.
    APPDATA && NodePath.join(APPDATA, "Git", "config"),
  ].flatMap((file) => (file ? [NodePath.resolve(folder, file)] : []));
}

/**
 * Every settings file Git reads or can read for `folder`, the last `core.hooksPath`, and the folders
 * whose hooks Git copies into each new repository.
 */
async function gitSettings(folder: string) {
  const [listed, fixed] = await Promise.all([
    git(folder, "config", "--null", "--show-origin", "--includes", "--list"),
    fixedGitSettings(folder),
  ]);
  const fields = (listed ?? "").split("\0");
  const files = new Set(fixed);
  const templates: string[] = [];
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
    if (value && key === "init.templatedir") templates.push(...settingPaths(value, folder));
    // Also one that is empty or missing, or whose condition does not hold now.
    if (value && (key === "include.path" || /^includeif\..*\.path$/s.test(key)))
      for (const path of settingPaths(value, file === undefined ? folder : NodePath.dirname(file)))
        files.add(path);
  }
  const template = process.env.GIT_TEMPLATE_DIR;
  if (template) templates.push(NodePath.resolve(folder, template));
  return { files: [...files], hooksPath, templates };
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
  const { files, hooksPath, templates } = settings;
  if (where === undefined) return { settings: files, gitFolders: [], hooks: templates, top: [] };
  const [gitDir, commonDir, inside, up, ...more] = where.replace(/\n$/, "").split("\n");
  // A line break in a folder's name leaves nothing to rely on.
  if (!gitDir || !commonDir || !/^(?:true|false)$/.test(inside ?? "") || more.length > 0)
    throw unknown("the name of a folder holds a line break.");
  const gitFolders = [gitDir, commonDir].map((name) => NodePath.resolve(folder, name));
  const top = up === undefined ? undefined : NodePath.resolve(folder, up);
  const hooks = [NodePath.join(gitFolders[1]!, "hooks"), ...templates];
  for (const named of hooksPath ? settingPaths(hooksPath, top ?? gitFolders[0]!) : []) {
    hooks.push(named);
    // Hook managers point Git at a folder "_" of starters. The scripts are beside it.
    if (NodePath.basename(named) === "_" && NodePath.dirname(named) !== top)
      hooks.push(NodePath.dirname(named));
  }
  return { settings: files, gitFolders, hooks, top: top === undefined ? [] : [top] };
}

/** A folder of settings that is read to its end, and what it may hold. */
interface SettingsFolder {
  readonly path: string;
  readonly most: number;
  entries: number;
}

async function list(path: string, place: SettingsFolder) {
  const unreadable = () => unknown(`${JSON.stringify(path)} cannot be read.`);
  if (path.includes(LOST_TEXT)) throw unreadable();
  const found = await NodeFSP.readdir(path, { withFileTypes: true }).catch((error: unknown) => {
    if (code(error) === "ENOENT" || code(error) === "ENOTDIR") return [];
    throw unreadable();
  });
  place.entries += found.length;
  if (place.entries > place.most)
    throw unknown(`${JSON.stringify(place.path)} holds more than ${place.most} files.`);
  return found;
}

/** Every link in a folder of settings. */
async function linksIn(
  path: string,
  skip: ReadonlySet<string> | undefined,
  place: SettingsFolder,
): Promise<string[]> {
  const found = await Promise.all(
    (await list(path, place)).map((entry) => {
      const full = NodePath.join(path, entry.name);
      if (entry.isSymbolicLink()) return [full];
      const inside = entry.isDirectory() && entry.name !== "node_modules" && !skip?.has(entry.name);
      return inside ? linksIn(full, undefined, place) : [];
    }),
  );
  return found.flat();
}

/**
 * The same for an agent's folder in the home folder, remembered for a moment: with plugins it holds
 * thousands of folders, and every check of every project asks. Only the person or another program
 * adds a link there. Where the links lead is never remembered.
 */
const homeLinks = new Map<string, { readonly until: number; readonly links: Promise<string[]> }>();
const linksInHome: typeof linksIn = (path, skip, place) => {
  const known = homeLinks.get(path);
  if (known && known.until > performance.now()) return known.links;
  const links = linksIn(path, skip, place);
  homeLinks.set(path, { until: performance.now() + HOME_LINKS_MS, links });
  links.catch(() => homeLinks.delete(path));
  return links;
};

/**
 * The real places of what runs by itself for these project folders and for the repository around
 * `folder`. A name alone does not tell: `.git` can be a file that names another folder, and any
 * listed name, hook or settings file can be a link into the project. Read again for every check, as
 * the layout can change while Pi works. Rejects when it cannot be told.
 */
export async function protectedPlaces(
  roots: readonly string[],
  folder: string,
  most = MAX_ENTRIES,
): Promise<ReadonlyArray<ProtectedPlace>> {
  const places = new Map<string, string>();
  const exceptions = new Map<string, readonly string[]>();
  /** Adds where `path` leads, and where the links in it lead. */
  const add = async (
    path: string,
    reason: string,
    skip?: ReadonlySet<string>,
    walk = linksIn,
  ): Promise<void> => {
    const real = await realPlace(path);
    if (real === undefined || places.has(real)) return;
    places.set(real, reason);
    // A project that an agent keeps among its run data, such as a worktree.
    const own = roots.filter((root) => {
      const [first, ...rest] = NodePath.relative(real, root).split(NodePath.sep);
      return skip?.has(first!) && rest.length > 0;
    });
    if (own.length > 0) exceptions.set(real, own);
    for (const link of await walk(real, skip, { path: real, most, entries: 0 }))
      await add(link, reason);
  };
  const repositories = await Promise.all([...new Set([...roots, folder])].map(repository));
  const tops = [...new Set(repositories.flatMap(({ top }) => top))];
  const addGitFolder = async (path: string) => {
    const reason = RUN_LATER[".git"]!;
    const real = await realPlace(path);
    if (real === undefined) return;
    const found = await list(real, { path: real, most, entries: 0 });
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
  // An agent loads its settings from the home folder for every project, and they can lead into one.
  for (const path of agentFolders()) await add(path, RUN_LATER[".claude"]!, RUN_DATA, linksInHome);
  const homes = homeFolders();
  for (const base of new Set([...roots, ...tops, ...homes])) {
    // Not counted: a project folder can hold any number of files.
    const names = (await NodeFSP.readdir(base).catch(missing)) ?? [];
    for (const [place, reason] of Object.entries(RUN_LATER)) {
      const [first, ...rest] = place.split("/");
      for (const name of names.filter((name) => foldPath(name) === foldPath(first!))) {
        const path = NodePath.join(base, name, ...rest);
        if (place === ".git") await addGitFolder(path);
        else await add(path, reason, RUN_DATA, homes.includes(base) ? linksInHome : linksIn);
      }
    }
  }
  return [...places].map(([path, reason]) => {
    const except = exceptions.get(path);
    return except === undefined ? { path, reason } : { path, reason, except };
  });
}
