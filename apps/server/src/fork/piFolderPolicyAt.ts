// oxlint-disable-next-line effecttsgo/node-builtin-import -- Only Node's own realpath knows Windows short names and `subst` drives.
import * as NodeFSP from "node:fs/promises";
import { ProjectId, type PiFolderPolicy } from "@t3tools/contracts";
import * as NodeSqliteClient from "@t3tools/shared/nodeSqliteClient";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as SqlClient from "effect/sql/SqlClient";

import * as ProjectStore from "../orchestration-v2/ProjectStore.ts";
import * as ServerSettings from "../serverSettings.ts";
import { foldersOf, isStricter, limitOf, type PiProject, realFolder } from "./piFolderLimit.ts";
import { projectStopped } from "./piLimitRecord.ts";

/**
 * The Pi folder limit for a folder, where no thread says which project it is: a slash-command lookup
 * and helper texts. The closest project or worktree decides, the strictest of several (`limitOf`). An unknown
 * folder gets the default, and at least Ask while any project that is not deleted has a limit.
 * Undefined, which stops Pi, when it cannot be told.
 */
export const makePiFolderPolicyAt = Effect.gen(function* () {
  const service = yield* ServerSettings.ServerSettingsService;
  const path = yield* Path.Path;
  // Hosts built without the database know no projects.
  const sql = yield* Effect.serviceOption(SqlClient.SqlClient);

  /** The projects, every folder that belongs to one, and the projects known to be deleted. */
  const known = Effect.gen(function* () {
    if (Option.isNone(sql)) return { folders: [], projects: [], deleted: new Set<string>() };
    const provideSql = Effect.provideService(SqlClient.SqlClient, sql.value);
    const projects = yield* ProjectStore.make.pipe(
      Effect.flatMap((store) => store.listShells()),
      provideSql,
    );
    const deleted = yield* sql.value<{ readonly id: string }>`
      SELECT project_id AS "id" FROM projection_projects WHERE deleted_at IS NOT NULL
    `.pipe(
      NodeSqliteClient.readOnly,
      Effect.map((rows) => new Set(rows.map(({ id }) => id))),
    );
    const worktrees = yield* sql.value<{ readonly folder: string; readonly projectId: ProjectId }>`
      SELECT DISTINCT
        CASE WHEN json_valid(payload_json) THEN json_extract(payload_json, '$.worktreePath') END AS "folder",
        project_id AS "projectId"
      FROM orchestration_v2_projection_threads
      WHERE deleted_at IS NULL
        AND CASE WHEN json_valid(payload_json) THEN json_extract(payload_json, '$.worktreePath') END IS NOT NULL
    `.pipe(NodeSqliteClient.readOnly);
    const folders = [
      ...projects.flatMap((project: PiProject) =>
        foldersOf(project).map((folder) => ({ folder, projectId: project.id })),
      ),
      ...worktrees.filter(({ projectId }) => !deleted.has(projectId)),
    ];
    return { folders, projects, deleted };
  });
  /** The folder itself, then each one around it, by its real name. */
  const around = Effect.fnUntraced(function* (cwd: string) {
    const names: string[] = [];
    let folder = yield* Effect.promise(() => NodeFSP.realpath(cwd).catch(() => path.resolve(cwd)));
    for (;;) {
      names.push(yield* realFolder(folder));
      if (path.dirname(folder) === folder) return names;
      folder = path.dirname(folder);
    }
  });

  return (cwd: string): Effect.Effect<PiFolderPolicy | undefined> =>
    Effect.gen(function* () {
      const permissions = service.permissionSettings
        ? yield* service.permissionSettings
        : { settings: yield* service.getSettings };
      if ("stopped" in permissions)
        return { limit: "only" as const, roots: [], stopped: permissions.stopped };
      const { settings } = permissions;
      const byDefault = settings.piFolderLimit;
      const limited = Object.entries(settings.projectSettingsOverrides).flatMap(([id, entry]) =>
        (entry.piFolderLimit ?? byDefault) === byDefault ? [] : [id],
      );
      if (limited.length === 0) return { limit: byDefault, roots: [] };
      const { folders, projects, deleted } = yield* known;
      if (limited.every((id) => deleted.has(id))) return { limit: byDefault, roots: [] };
      const names = yield* around(cwd);
      const places = yield* Effect.forEach(
        folders,
        ({ folder, projectId }) =>
          Effect.map(realFolder(folder), (name) => ({ projectId, steps: names.indexOf(name) })),
        { concurrency: 8 },
      );
      const closest = places
        .filter(({ steps }) => steps >= 0)
        .reduce((least, { steps }) => Math.min(least, steps), Infinity);
      const owners = new Set(
        places.flatMap(({ projectId, steps }) => (steps === closest ? [projectId] : [])),
      );
      if (owners.size === 0)
        return { limit: byDefault === "anywhere" ? "ask" : byDefault, roots: [] };
      const limits = yield* Effect.forEach(owners, (id) => limitOf(settings, projects, id));
      const { limit, from } = limits.reduce((a, b) => (isStricter(b.limit, a.limit) ? b : a));
      if (limit !== "only" || !settings.projectSettingsOverrides[from]?.piFolderLimit)
        return { limit, roots: [] };
      const title = projects.find(({ id }) => id === from)?.title ?? from;
      return { limit, roots: [], stopped: projectStopped(title) };
    }).pipe(Effect.orElseSucceed(() => undefined));
});
