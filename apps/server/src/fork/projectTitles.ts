/** Fork: project titles for the "Waiting on you" rows. One that cannot be read is left out. */
import type { ProjectId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

import * as ProjectStore from "../orchestration-v2/ProjectStore.ts";

export type ProjectTitles = (
  projectIds: Iterable<ProjectId>,
) => Effect.Effect<ReadonlyMap<ProjectId, string>>;

export const noProjectTitles: ProjectTitles = () => Effect.succeed(new Map());

export const makeProjectTitles = Effect.gen(function* () {
  const projects = yield* ProjectStore.ProjectStoreV2;
  const titles: ProjectTitles = (ids) => {
    const projectIds = [...new Set(ids)];
    return projectIds.length === 0
      ? noProjectTitles(projectIds)
      : projects.listShells({ projectIds }).pipe(
          Effect.map((shells) => new Map(shells.map((shell) => [shell.id, shell.title] as const))),
          Effect.catchCause((cause) =>
            Effect.logWarning("waiting list: project titles cannot be read", { cause }).pipe(
              Effect.as(new Map<ProjectId, string>()),
            ),
          ),
        );
  };
  return titles;
});
