import type { ProjectId, ProjectSettingsOverrides } from "@t3tools/contracts";
import { normalizeProjectPathForComparison } from "@t3tools/shared/path";
import * as Effect from "effect/Effect";

import type { ProjectCommand } from "../orchestration-v2/ProjectCommands.ts";
import type { ProjectStoreV2 } from "../orchestration-v2/ProjectStore.ts";
import type { ServerSettingsService } from "../serverSettings.ts";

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

/**
 * A project that is added again has a new id. It takes the Pi folder limit of the project that was
 * last deleted at its folder. Runs before the project is saved: Pi never runs in it without the
 * limit, and a failure adds no project.
 */
export const make = <E>(
  projects: Pick<ProjectStoreV2["Service"], "list">,
  settings: Pick<
    ServerSettingsService["Service"],
    "getSettings" | "updateProjectSettingsOverrides"
  >,
  Failed: new (props: {
    readonly operation: "dispatch-project-command";
    readonly projectId: ProjectId;
    readonly cause: unknown;
  }) => E,
) => {
  const restore = Effect.fn("ForkSettings.restorePiLimit")(
    function* (projectId: ProjectId, workspaceRoot: string) {
      const { projectSettingsOverrides: all } = yield* settings.getSettings;
      if (Object.values(all).every((entry) => entry.piFolderLimit === undefined)) return;
      const folder = normalizeProjectPathForComparison(workspaceRoot);
      const last = (yield* projects.list({ includeDeleted: true }))
        .flatMap(({ deletedAt, projectId: id, workspaceRoot: root }) =>
          deletedAt !== null && normalizeProjectPathForComparison(root) === folder
            ? [{ deletedAt, id }]
            : [],
        )
        .toSorted((a, b) => b.deletedAt.localeCompare(a.deletedAt))[0];
      const piFolderLimit = last && all[last.id]?.piFolderLimit;
      if (piFolderLimit === undefined) return;
      yield* settings.updateProjectSettingsOverrides(
        projectId,
        (current) => ({ piFolderLimit, ...current }),
        { piFolderLimit },
      );
    },
    (effect, projectId) =>
      Effect.mapError(
        effect,
        (cause) => new Failed({ operation: "dispatch-project-command", projectId, cause }),
      ),
  );
  return {
    /** The step before the project is saved, with the one it already had. */
    beforeCreate: (command: ProjectCommand, before: Effect.Effect<void, E> | undefined) =>
      command.type === "project.create"
        ? {
            beforeCommit: Effect.andThen(
              before ?? Effect.void,
              restore(command.projectId, command.workspaceRoot),
            ),
          }
        : {},
  };
};
