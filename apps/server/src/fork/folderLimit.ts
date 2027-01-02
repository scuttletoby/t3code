/**
 * Fork (issue 3229): a project's choice "Only the project". Read before every message, added to the
 * thread's runtime policy, and checked once before an agent starts. It prevents mistakes; it is no
 * wall: commands can still read outside, and what a person allows can do anything.
 */
// oxlint-disable effecttsgo/node-builtin-import -- real paths of folders on this computer
import * as NodeCrypto from "node:crypto";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import {
  type OrchestrationV2AppThread,
  PROVIDER_DISPLAY_NAMES,
  type ProviderDriverKind,
  type ServerSettings,
} from "@t3tools/contracts";
import type { ProviderAdapterRuntimePolicy } from "@t3tools/provider-core/server/ProviderAdapter";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Redacted from "effect/Redacted";

import * as ServerConfig from "../config.ts";
import type { ServerSettingsService } from "../serverSettings.ts";
import { ClaudeMcpProfileError } from "./claudeMcpProfileError.ts";
import { isUnder, realRoot } from "./folderLimitPaths.ts";

export type ProviderFolderLimit = NonNullable<ProviderAdapterRuntimePolicy["folderLimit"]>;

/** The agents that keep the choice. Every other one does not start in such a project. */
const KEEPS_FOLDER_LIMIT: ReadonlySet<string> = new Set(["codex", "claudeAgent"]);

const SETTINGS_DAMAGED =
  "T3 Code cannot read its settings file, and a project in it may be limited to its own folder. No agent starts until the file is repaired.";
const NO_FOLDER =
  "Agents may only change files in this project, but T3 Code cannot find its folder. Choose Anywhere, or open the project again.";
const OWN_SETTINGS =
  "This project's folder holds T3 Code's own settings, so an agent in it cannot be limited to it. Choose Anywhere, or a smaller folder.";

export const projectFolderLimit = (
  settings: Pick<ServerSettings, "projectSettingsOverrides">,
  projectId: OrchestrationV2AppThread["projectId"],
) => settings.projectSettingsOverrides[projectId]?.folderLimit ?? "anywhere";

/**
 * The Git folders a commit in `root` writes. A worktree's are outside it, so its pointer counts only
 * when that folder points back: an agent can write a `.git` file, but not the answer to it.
 */
async function gitFolders(root: string): Promise<string[]> {
  const dotGit = NodePath.join(root, ".git");
  const stat = await NodeFSP.lstat(dotGit);
  if (stat.isDirectory()) return [dotGit];
  if (!stat.isFile()) return [];
  const pointer = /^gitdir: (.+?)\s*$/.exec(await NodeFSP.readFile(dotGit, "utf8"))?.[1];
  if (pointer === undefined) return [];
  const own = await NodeFSP.realpath(NodePath.resolve(root, pointer));
  const back = (await NodeFSP.readFile(NodePath.join(own, "gitdir"), "utf8")).trim();
  if ((await NodeFSP.realpath(NodePath.resolve(own, back))) !== (await NodeFSP.realpath(dotGit)))
    return [];
  const common = NodePath.dirname(NodePath.dirname(own));
  return NodePath.basename(NodePath.dirname(own)) === "worktrees" ? [common, own] : [];
}

/** Tools keep downloads in the home folder, which a sandbox closes; these send them elsewhere. */
const CACHES: Readonly<Record<string, string>> = {
  XDG_CACHE_HOME: "cache",
  npm_config_cache: "npm",
  npm_config_store_dir: "pnpm",
  pnpm_config_store_dir: "pnpm",
  YARN_CACHE_FOLDER: "yarn",
  YARN_GLOBAL_FOLDER: "yarn-global",
  BUN_INSTALL_CACHE_DIR: "bun",
  PIP_CACHE_DIR: "pip",
  UV_CACHE_DIR: "uv",
  GOCACHE: "go-build",
  GOMODCACHE: "go-mod",
  GRADLE_USER_HOME: "gradle",
  NUGET_PACKAGES: "nuget",
};

/**
 * Variables that send the downloads of a sandboxed command's tools, and with `temp` its temporary
 * files, to the scratch folder.
 */
export const toolFolders = (limit: ProviderFolderLimit, temp: boolean) => {
  const { scratch } = limit;
  if (scratch === undefined) return {};
  const temporary = temp ? { TMPDIR: "tmp", TMP: "tmp", TEMP: "tmp" } : {};
  return Object.fromEntries(
    Object.entries({ ...CACHES, ...temporary }).map(([name, folder]) => [
      name,
      Redacted.make(NodePath.join(scratch, folder)),
    ]),
  );
};

/** Tells a project's scripts about the limit; an agent's process with another value is replaced. */
const LIMIT_VARIABLE = "T3CODE_FOLDER_LIMIT";

async function makeScratch(cacheDir: string, projectId: string) {
  const name = NodeCrypto.createHash("sha256").update(projectId).digest("hex").slice(0, 16);
  const scratch = NodePath.join(cacheDir, "only-the-project", name);
  await NodeFSP.mkdir(NodePath.join(scratch, "tmp"), { recursive: true, mode: 0o700 });
  return NodeFSP.realpath(scratch);
}

export async function resolveLimit(
  policy: Pick<ProviderAdapterRuntimePolicy, "runtimeMode" | "cwd"> & {
    readonly workspace?: { readonly extraRoots: ReadonlyArray<string> } | undefined;
  },
  projectId: string,
  config: Pick<ServerConfig.ServerConfig["Service"], "settingsPath" | "providerStatusCacheDir">,
): Promise<ProviderFolderLimit> {
  const mode = policy.runtimeMode;
  const cwd = policy.cwd === null ? undefined : await realRoot(policy.cwd);
  if (cwd === undefined) return { mode, roots: [], git: [], stopped: NO_FOLDER };
  const extra = await Promise.all((policy.workspace?.extraRoots ?? []).map(realRoot));
  const roots = [...new Set([cwd, ...extra.filter((root) => root !== undefined)])];
  const settings = await NodeFSP.realpath(NodePath.dirname(config.settingsPath)).catch(
    () => config.settingsPath,
  );
  if (roots.some((root) => isUnder(settings, root)))
    return { mode, roots, git: [], stopped: OWN_SETTINGS };
  const git = await Promise.all(roots.map((root) => gitFolders(root).catch(() => [])));
  const scratch = await makeScratch(config.providerStatusCacheDir, projectId);
  return { mode, roots, git: [...new Set(git.flat())], scratch };
}

type LimitPart = Pick<ProviderAdapterRuntimePolicy, "folderLimit" | "environment">;

/**
 * The part of a thread's policy the project's choice adds: nothing for "Anywhere". What cannot be
 * read stops the agent, never frees it.
 */
export const folderLimitPart = Effect.fn("folderLimit.folderLimitPart")(function* (
  server: ServerSettingsService["Service"],
  thread: Pick<OrchestrationV2AppThread, "projectId">,
  policy: Parameters<typeof resolveLimit>[0],
  environment: ProviderAdapterRuntimePolicy["environment"],
) {
  const stop = (stopped: string): LimitPart => ({
    folderLimit: { mode: policy.runtimeMode, roots: [], git: [], stopped },
  });
  if (server.folderLimitLost !== undefined && (yield* server.folderLimitLost))
    return stop(SETTINGS_DAMAGED);
  const settings = yield* server.getSettings.pipe(Effect.option);
  if (Option.isNone(settings)) return stop(SETTINGS_DAMAGED);
  if (projectFolderLimit(settings.value, thread.projectId) === "anywhere") return {};
  const config = yield* Effect.serviceOption(ServerConfig.ServerConfig);
  if (Option.isNone(config)) return stop(NO_FOLDER);
  const folderLimit = yield* Effect.promise(() =>
    resolveLimit(policy, thread.projectId, config.value).catch(() => undefined),
  );
  if (folderLimit === undefined) return stop(NO_FOLDER);
  const told = { [LIMIT_VARIABLE]: Redacted.make(`only, ${policy.runtimeMode}`) };
  return { folderLimit, environment: { ...environment, ...told } };
});

/** The one check before an agent starts: why this one must not, or nothing. */
export const folderLimitRefusal = (
  policy: Pick<ProviderAdapterRuntimePolicy, "folderLimit">,
  driver: ProviderDriverKind,
) => {
  const limit = policy.folderLimit;
  if (limit === undefined) return undefined;
  const reason =
    limit.stopped ??
    (KEEPS_FOLDER_LIMIT.has(driver)
      ? undefined
      : `${PROVIDER_DISPLAY_NAMES[driver] ?? driver} cannot stay inside a project, so it does not start here. Choose another agent or Anywhere.`);
  return reason === undefined ? undefined : new ClaudeMcpProfileError({ reason });
};

/**
 * Whether this kind of computer can have a sandbox that keeps commands inside. Not Windows (Claude has
 * none there, and in Codex's a program cannot start another one), and not WSL, where a command can
 * start Windows programs as the person. There every command asks.
 */
export const canSandboxCommands = (platform: NodeJS.Platform, release = NodeOS.release()) =>
  platform === "darwin" || (platform === "linux" && !/microsoft|wsl/i.test(release));
