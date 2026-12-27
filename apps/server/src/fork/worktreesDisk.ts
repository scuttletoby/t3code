// Fork: the host report names the disk that really holds the worktrees folder (HostResources.ts).
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";

import * as ServerConfig from "../config.ts";
import * as ServerSettings from "../serverSettings.ts";
import { resolveWorktreesDirectory } from "../worktreesDirectory.ts";

/**
 * T3's data folder and the folder new worktrees go to, from the ones a server without the setting
 * has. Upstream's folders until `layer` is provided.
 */
export const StorageDirs = Context.Reference<
  (defaultDirs: ReadonlyArray<string>) => Effect.Effect<ReadonlyArray<string>>
>("t3/fork/worktreesDisk/StorageDirs", { defaultValue: () => Effect.succeed });

/**
 * Follows the `worktreesDirectory` setting, read again for every sample so a change counts at
 * once. A setting this machine cannot use names no folder: worktree creation refuses it, and the
 * default folder's disk would be the wrong one.
 */
export const layer = Layer.effect(
  StorageDirs,
  Effect.gen(function* () {
    const config = yield* ServerConfig.ServerConfig;
    const settings = yield* ServerSettings.ServerSettingsService;
    const path = yield* Path.Path;
    const home = yield* HostProcess.HomeDirectory;
    return (defaultDirs) =>
      settings.getSettings.pipe(
        Effect.map((current) => current.worktreesDirectory),
        // As worktree creation does when settings cannot be read (GitManager).
        Effect.orElseSucceed(() => ""),
        Effect.map((setting) => {
          if (setting === "") return defaultDirs;
          const worktrees = resolveWorktreesDirectory(setting, config.worktreesDir, path, home);
          return worktrees === null ? [config.baseDir] : [...new Set([config.baseDir, worktrees])];
        }),
      );
  }),
);

/**
 * A loop mount that holds T3's folders is a real disk; any other is an image, such as a snap. The
 * mount parser hides loop mounts by their source and reads it for nothing else after this, so the
 * ones to keep lose it.
 */
export function keepLoopMounts(
  mounts: ReadonlyArray<{ source: string; readonly key: string }>,
  t3Keys: ReadonlySet<string>,
): void {
  for (const mount of mounts) {
    if (mount.source.startsWith("/dev/loop") && t3Keys.has(mount.key)) mount.source = "";
  }
}

/**
 * Whether a mount stayed the same while its free space was read. When a disk is mounted or
 * unmounted in between, the numbers can be its parent's: that disk is left out of this sample.
 */
export function mountsUnchanged(
  before: string,
  after: string,
  unescape: (field: string) => string,
): (mount: string) => boolean {
  if (before === after) return () => true;
  const byMount = (mountInfo: string) =>
    new Map(mountInfo.split("\n").map((line) => [unescape(line.split(" ")[4] ?? ""), line]));
  const [first, last] = [byMount(before), byMount(after)];
  return (mount) => first.get(mount) === last.get(mount);
}
