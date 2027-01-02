/**
 * Which Git commands are T3's own, and what to add so that they start no program that Git's settings
 * name: a file monitor, hooks, filters, merge drivers, diff tools. An agent may be able to write one.
 */

import { windowsSystem32Path } from "@t3tools/shared/windowsSystem";

/**
 * - `asked`: someone asked for it, and it needs the repository's hooks. Git's own behaviour.
 * - `files`: writes or stages files for an asked step, so filters stay. No hooks, no file monitor.
 * - `own`: everything else. Nothing that settings name, except the known filters below.
 */
export type GitCommandKind = "asked" | "files" | "own";

const ASKED = new Set([
  "am",
  "cherry-pick",
  "checkout",
  "clone",
  "commit",
  // `hook run`: what Git itself starts after a checkout.
  "hook",
  "merge",
  "pull",
  "push",
  "rebase",
  "revert",
  "stash",
  "switch",
]);

/** Git options before the subcommand that take the next argument as their value. */
const VALUE_OPTIONS = new Set([
  "-C",
  "-c",
  "--attr-source",
  "--config-env",
  "--exec-path",
  "--git-dir",
  "--namespace",
  "--super-prefix",
  "--work-tree",
]);

/** Where the subcommand is, or -1 when there is none (`git --version`). */
export function gitSubcommandIndex(args: ReadonlyArray<string>): number {
  for (let index = 0; index < args.length; index++) {
    const arg = args[index]!;
    if (!arg.startsWith("-")) return index;
    if (VALUE_OPTIONS.has(arg)) index++;
  }
  return -1;
}

export function gitCommandKind(args: ReadonlyArray<string>): GitCommandKind {
  const at = gitSubcommandIndex(args);
  const name = args[at];
  if (name === undefined) return "own";
  if (ASKED.has(name)) return "asked";
  const rest = args.slice(at + 1);
  const has = (...options: string[]) => options.some((option) => rest.includes(option));
  switch (name) {
    case "worktree":
      return rest[0] === "add" ? "asked" : "own";
    case "submodule":
      // `foreach` only runs the command T3 gives it.
      return has("foreach", "status") ? "own" : "asked";
    case "add":
      // `--intent-to-add` stores a name, no content.
      return has("--intent-to-add", "-N") ? "own" : "files";
    case "restore":
    case "checkout-index":
      return "files";
    case "read-tree":
      return has("-u") ? "files" : "own";
    case "update-index":
      // Settles the index of a worktree someone just made, which Git wrote through its filters.
      return has("--force-write-index") ? "files" : "own";
    case "reset":
      return has("--hard", "--keep", "--merge") ? "files" : "own";
    default:
      return "own";
  }
}

/** Events a command of T3's own can cause. Git 2.55 switches a configured hook off by its event. */
const HOOK_EVENTS = [
  "post-checkout",
  "post-index-change",
  "post-merge",
  "post-rewrite",
  "pre-auto-gc",
  "reference-transaction",
];

/**
 * A hooks folder nobody can make, as it is below a file of the system. Git for Windows reads
 * `/dev/null` as a folder in its own install folder, which a user may write when Git is theirs.
 */
export const noHooksPathOn = (platform: NodeJS.Platform, env: NodeJS.ProcessEnv) =>
  platform === "win32" ? windowsSystem32Path(env, "ntdll.dll").replaceAll("\\", "/") : "/dev/null";

const HOOKS_PATH = /^core\.hooksPath=/i;
const NO_HOOKS = /^core\.hooksPath=\/dev\/null$/i;

/** `input` with `noHooks` wherever its caller wrote `/dev/null` as the hooks folder. */
export function withNoHooksPath<
  I extends { readonly args: ReadonlyArray<string>; readonly env?: NodeJS.ProcessEnv },
>(input: I, noHooks: string): I {
  if (noHooks === "/dev/null") return input;
  const env = Object.entries(input.env ?? {}).flatMap(([name, value]) => {
    const at = /^GIT_CONFIG_VALUE_(\d+)$/.exec(name)?.[1];
    return at !== undefined && NO_HOOKS.test(`${input.env![`GIT_CONFIG_KEY_${at}`]}=${value}`)
      ? [[name, noHooks] as const]
      : [];
  });
  return {
    ...input,
    args: input.args.map((arg) => (NO_HOOKS.test(arg) ? `core.hooksPath=${noHooks}` : arg)),
    ...(env.length > 0 ? { env: { ...input.env, ...Object.fromEntries(env) } } : {}),
  };
}

/** Settings that need no names. A later `-c` wins, such as Git's built-in monitor for a status. */
const OWN_GIT_CONFIG: ReadonlyArray<readonly [string, string]> = [
  ["core.fsmonitor", "false"],
  // What a fetch asks about a borrowed object store. It saves a download and is not needed. Git
  // prints an error for an empty value.
  ["core.alternateRefsCommand", "true"],
  ...HOOK_EVENTS.map((event) => [`hook.${event}.enabled`, "false"] as const),
  // Starts `gpg.program`.
  ["log.showSignature", "false"],
  // A remote address that is a command.
  ["protocol.ext.allow", "never"],
];
const configArgs = (config: typeof OWN_GIT_CONFIG) =>
  config.flatMap(([key, value]) => ["-c", `${key}=${value}`]);
const OWN_GIT_ARGS = configArgs(OWN_GIT_CONFIG);
// For a command that brings a hook of T3's own. Git 2.55 would switch that one off by its event too.
const OWN_GIT_ARGS_WITH_HOOK = configArgs(
  OWN_GIT_CONFIG.filter(([key]) => !key.startsWith("hook.")),
);

/**
 * Commands that read settings, refs or remotes and start nothing at all, whatever the settings say.
 * They stay as they are: Windows starts some of them without a console by their exact arguments.
 */
export function startsNothing(args: ReadonlyArray<string>): boolean {
  const at = gitSubcommandIndex(args);
  const rest = args.slice(at + 1);
  switch (args[at]) {
    case undefined:
    case "check-ref-format":
    case "config":
    case "rev-parse":
    case "var":
    case "version":
      return true;
    case "remote":
      return rest.length === 0 || rest[0] === "-v" || rest[0] === "get-url";
    case "symbolic-ref":
      return rest.filter((arg) => !arg.startsWith("-")).length < 2;
    case "worktree":
      return rest[0] === "list";
    default:
      return false;
  }
}

const PATCH_OPTIONS = ["--no-ext-diff", "--no-textconv"];
const PRINTS_PATCHES = new Set(["diff", "diff-files", "diff-index", "diff-tree", "log", "show"]);

/**
 * `args` for a command T3 starts on its own, without what Git's settings name for every command.
 * `noHooks` is `noHooksPathOn` this system.
 */
export function ownGitArgs(args: ReadonlyArray<string>, noHooks: string): string[] {
  const at = gitSubcommandIndex(args);
  const withOptions = PRINTS_PATCHES.has(args[at] ?? "")
    ? [...args.slice(0, at + 1), ...PATCH_OPTIONS, ...args.slice(at + 1)]
    : args;
  const off = `core.hooksPath=${noHooks}`;
  const bringsHook = args.slice(0, at).some((arg) => HOOKS_PATH.test(arg) && arg !== off);
  return [...(bringsHook ? OWN_GIT_ARGS_WITH_HOOK : ["-c", off, ...OWN_GIT_ARGS]), ...withOptions];
}

/**
 * Commands that start no filter, no merge driver and no hook, so the names need no look-up.
 * Not for one that writes the index, such as `write-tree`: Git reads files of the last second again.
 * `log` and `show` merge again only when asked to, and only then need one.
 */
const READS_NO_NAMES = new Set([
  "bundle",
  "cat-file",
  "check-attr",
  "check-ignore",
  "cherry",
  "clean",
  "commit-tree",
  "count-objects",
  "credential",
  "diff-tree",
  "for-each-ref",
  "grep",
  "init",
  "log",
  "ls-files",
  "ls-remote",
  "ls-tree",
  "merge-base",
  "multi-pack-index",
  "repack",
  "rev-list",
  "show",
  "show-ref",
  "sparse-checkout",
]);

const runsStatusInSubmodules = (name: string | undefined, rest: ReadonlyArray<string>) =>
  name === "submodule" &&
  (rest.includes("status") || rest.some((arg) => /\bgit (?:status|diff)\b/.test(arg)));

/** Whether the programs this command could start have names only the settings know. */
export function needsProgramNames(args: ReadonlyArray<string>): boolean {
  const at = gitSubcommandIndex(args);
  const name = args[at];
  if (name === undefined || startsNothing(args)) return false;
  const rest = args.slice(at + 1);
  if (name === "log" || name === "show")
    return rest.some((arg) => arg === "--remerge-diff" || arg === "--diff-merges=remerge");
  if (name === "ls-files") return rest.includes("-m") || rest.includes("--modified");
  if (name === "diff" || name === "diff-index") return !rest.includes("--cached");
  if (name === "submodule") return runsStatusInSubmodules(name, rest);
  if (name === "branch") return !(rest.includes("--list") || rest.includes("--show-current"));
  if (name === "hash-object")
    return (
      rest.some((arg) => arg.startsWith("--path")) ||
      !(rest.includes("--stdin") || rest.includes("-t"))
    );
  return !READS_NO_NAMES.has(name);
}

/** Whether Git asks a checked-out submodule for its status, which reads that one's own settings. */
export function looksIntoSubmodules(args: ReadonlyArray<string>): boolean {
  const at = gitSubcommandIndex(args);
  if (runsStatusInSubmodules(args[at], args.slice(at + 1))) return true;
  return (
    ["add", "diff", "diff-files", "diff-index", "status"].includes(args[at] ?? "") &&
    !args.some((arg) => /^--ignore-submodules(?:=(?:all|dirty))?$/.test(arg))
  );
}

/** For `git config --null --get-regexp`: every setting that names a program by a name of its own. */
export const PROGRAM_SETTINGS =
  "^(filter\\..*\\.(clean|smudge|process)|merge\\..*\\.driver|hook\\..*\\.(command|event)|lfs\\.extension\\..*)$";

/** What the settings of one or more repositories name. */
export interface GitPrograms {
  /** Filters that are not a known program, so T3 does not start them on its own. */
  readonly filters: ReadonlyArray<string>;
  readonly mergeDrivers: ReadonlyArray<string>;
  readonly hooks: ReadonlyArray<string>;
}

// Exactly what `git lfs install` and `git-crypt init` write: an installed program by its name or its
// system folder, and nothing of the project in the command. Anything else can lead to a file an
// agent may write.
const KNOWN_FILTERS = [
  /^git-lfs (?:clean|smudge(?: --skip)?) (?:-- )?%f$/,
  /^git-lfs filter-process(?: --skip)?$/,
  /^"?(?:(?:\/usr(?:\/local)?|\/opt\/homebrew)?\/bin\/)?git-crypt"? (?:clean|smudge)(?: --key-name=[\w-]+)?$/,
];

/** Reads `git config --null --get-regexp` output for `PROGRAM_SETTINGS`; other settings are skipped. */
export function parseGitPrograms(stdout: string): GitPrograms {
  const filters = new Map<string, { isKnown: boolean; isLfs: boolean }>();
  const mergeDrivers = new Set<string>();
  const hooks = new Set<string>();
  let isLfsExtended = false;
  for (const record of stdout.split("\0")) {
    const end = record.indexOf("\n");
    const key = end < 0 ? record : record.slice(0, end);
    const value = end < 0 ? "" : record.slice(end + 1);
    // Git lowers the first and the last part of a key. The middle one is the name, as written.
    const [, section, name, setting] = /^([^.]+)\.(.+)\.([^.]+)$/s.exec(key) ?? [];
    if (name === undefined) continue;
    if (section === "filter" && /^(?:clean|smudge|process)$/.test(setting!)) {
      const before = filters.get(name);
      filters.set(name, {
        isKnown:
          (before?.isKnown ?? true) &&
          (value === "" || KNOWN_FILTERS.some((known) => known.test(value))),
        isLfs: before?.isLfs === true || value.startsWith("git-lfs "),
      });
    } else if (section === "merge" && setting === "driver") mergeDrivers.add(name);
    else if (section === "hook" && /^(?:command|event)$/.test(setting!)) hooks.add(name);
    // Git LFS itself starts the programs these name.
    else if (section === "lfs" && name.startsWith("extension.")) isLfsExtended = true;
  }
  return {
    filters: [...filters].flatMap(([name, { isKnown, isLfs }]) =>
      isKnown && !(isLfs && isLfsExtended) ? [] : [name],
    ),
    mergeDrivers: [...mergeDrivers],
    hooks: [...hooks],
  };
}

export function joinGitPrograms(all: ReadonlyArray<GitPrograms>): GitPrograms {
  const join = (key: keyof GitPrograms) => [...new Set(all.flatMap((programs) => programs[key]))];
  return { filters: join("filters"), mergeDrivers: join("mergeDrivers"), hooks: join("hooks") };
}

/** Settings that switch a filter off. An empty `process` also stops Git from taking `clean`. */
const filtersOff = (names: ReadonlyArray<string>) =>
  names.flatMap((name): Array<readonly [string, string]> => [
    [`filter.${name}.process`, ""],
    [`filter.${name}.clean`, ""],
    [`filter.${name}.smudge`, ""],
    [`filter.${name}.required`, "false"],
  ]);

/** Settings that switch the named programs off. Without its driver, Git merges as for any text. */
export const programsOff = (programs: GitPrograms): Array<readonly [string, string]> => [
  ...filtersOff(programs.filters),
  ...programs.mergeDrivers.map(
    (name) => [`merge.${name}.driver`, "git merge-file -q --marker-size=%L %A %O %B"] as const,
  ),
  ...programs.hooks.map((name) => [`hook.${name}.enabled`, "false"] as const),
];
