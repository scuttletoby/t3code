import {
  PI_LIMITS_UNREADABLE,
  type ProjectId,
  type ProjectSettingsOverrides,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";

import type { ProjectCommand } from "../orchestration-v2/ProjectCommands.ts";
import type { ProjectRow, ProjectStoreV2 } from "../orchestration-v2/ProjectStore.ts";
import type { ProjectUpdateInput } from "../project/ProjectService.ts";
import type { ServerSettingsService } from "../serverSettings.ts";
import { foldersOf, isStricter, realFolder } from "./piFolderLimit.ts";

/** What stays of a deleted project's own settings when it had a Pi folder limit. */
export const keptPiLimit = (entry: ProjectSettingsOverrides | undefined) =>
  entry?.piFolderLimit === undefined
    ? undefined
    : {
        piFolderLimit: entry.piFolderLimit,
        ...(entry.worktreeCleanup === undefined ? {} : { worktreeCleanup: entry.worktreeCleanup }),
        // Left out, the merge would keep the old ones.
        providerInstances: {},
      };

/** The folders a command gives a project that it did not have. */
const newFolders = (command: ProjectCommand, project: ProjectRow | undefined) => {
  if (command.type === "project.delete") return [];
  const had = project === undefined || command.type === "project.create" ? [] : foldersOf(project);
  const { workspaceRoot, trackedFolders = [] } = command;
  return [
    ...(workspaceRoot === undefined ? [] : [workspaceRoot]),
    ...trackedFolders.map(({ path }) => path),
  ].filter((folder) => !had.includes(folder));
};

/**
 * A limit belongs to the real folder, so a project that gets a folder takes the Pi folder limit of the
 * project that was last deleted there. It only ever makes a limit stricter. Runs before the project is
 * saved: Pi never runs in it without the limit, and a failure saves nothing.
 */
export const make = <E, I>(
  projects: Pick<ProjectStoreV2["Service"], "list">,
  settings: Pick<
    ServerSettingsService["Service"],
    "getSettings" | "permissionSettings" | "updateProjectSettingsOverrides"
  >,
  Failed: new (props: {
    readonly operation: "dispatch-project-command";
    readonly projectId: ProjectId;
    readonly cause: unknown;
  }) => E,
  Invalid: new (props: { readonly projectId: ProjectId; readonly detail: string }) => I,
) => {
  /** Fails while nobody can tell which limits were saved. No project gets a folder then. */
  const check = Effect.fn("ForkSettings.checkPiLimits")(function* (projectId: ProjectId) {
    if (settings.permissionSettings === undefined) return;
    const permissions = yield* settings.permissionSettings;
    if ("stopped" in permissions || permissions.damaged)
      return yield* Effect.fail(new Invalid({ projectId, detail: PI_LIMITS_UNREADABLE }));
    return permissions.settings;
  });
  const keep = Effect.fn("ForkSettings.keepPiLimit")(
    function* (projectId: ProjectId, folders: ReadonlyArray<string>) {
      // From the file as it is now: after a repair the loaded settings can still be the old ones.
      const { projectSettingsOverrides: all, piFolderLimit: byDefault } =
        (yield* check(projectId)) ?? (yield* settings.getSettings);
      if (Object.values(all).every((entry) => entry.piFolderLimit === undefined)) return;
      const rows = yield* projects.list({ includeDeleted: true });
      const deleted = yield* Effect.forEach(
        rows.flatMap(({ deletedAt, projectId: id, workspaceRoot }) =>
          deletedAt === null || id === projectId ? [] : [{ deletedAt, id, workspaceRoot }],
        ),
        (row) => Effect.map(realFolder(row.workspaceRoot), (name) => ({ ...row, name })),
        { concurrency: 8 },
      );
      const last = deleted.toSorted((a, b) => b.deletedAt.localeCompare(a.deletedAt));
      const names = yield* Effect.forEach(folders, realFolder);
      const kept = names
        .flatMap((name) => last.find((row) => row.name === name) ?? [])
        .flatMap(({ id }) => all[id]?.piFolderLimit ?? [])
        .reduce((a, b) => (isStricter(b, a) ? b : a), "anywhere");
      const own = all[projectId]?.piFolderLimit;
      // Anywhere is never brought back: it was for the project that is gone.
      if (kept === "anywhere" || isStricter(own ?? byDefault, kept) || own === kept) return;
      yield* settings.updateProjectSettingsOverrides(
        projectId,
        (current) => ({ ...current, piFolderLimit: kept }),
        { piFolderLimit: kept },
      );
    },
    (effect, projectId) =>
      Effect.mapError(
        effect,
        (cause) => new Failed({ operation: "dispatch-project-command", projectId, cause }),
      ),
  );
  return {
    check,
    /** The same for an update, when it would give the project a folder. */
    checkUpdate: (input: ProjectUpdateInput, root: string) =>
      input.trackFolders || input.trackedFolders || (input.workspaceRoot ?? root) !== root
        ? Effect.asVoid(check(input.projectId))
        : Effect.void,
    /** The step before the project is saved, with the one it already had. */
    beforeCommit: (
      command: ProjectCommand,
      project: ProjectRow | undefined,
      before: Effect.Effect<void, E> | undefined,
    ) => {
      const folders = newFolders(command, project);
      if (folders.length === 0) return {};
      return {
        beforeCommit: Effect.andThen(keep(command.projectId, folders), before ?? Effect.void),
      };
    },
  };
};
