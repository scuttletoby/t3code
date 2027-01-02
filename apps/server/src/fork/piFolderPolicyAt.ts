import { ProjectId, type PiFolderLimit, type PiFolderPolicy } from "@t3tools/contracts";
import { resolveProjectSettings } from "@t3tools/shared/projectSettings";
import * as NodeSqliteClient from "@t3tools/shared/nodeSqliteClient";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as SqlClient from "effect/sql/SqlClient";

import * as ProjectStore from "../orchestration-v2/ProjectStore.ts";
import * as ServerSettings from "../serverSettings.ts";
import { projectStopped } from "./piLimitRecord.ts";
import { isWithinRoot } from "../workspace/KnownWorkspaces.ts";

const STRICTNESS: ReadonlyArray<typeof PiFolderLimit.Type> = ["anywhere", "ask", "only"];
const isStricter = (a: typeof PiFolderLimit.Type, b: typeof PiFolderLimit.Type) =>
  STRICTNESS.indexOf(a) > STRICTNESS.indexOf(b);

/** Every folder that belongs to a project, the project, and the projects known to be deleted. */
export const projectFolders = Effect.fnUntraced(function* (sql: SqlClient.SqlClient) {
  const projects = yield* ProjectStore.make.pipe(
    Effect.flatMap((store) => store.listShells()),
    Effect.provideService(SqlClient.SqlClient, sql),
  );
  const deleted = yield* sql<{ readonly id: string }>`
    SELECT project_id AS "id" FROM projection_projects WHERE deleted_at IS NOT NULL
  `.pipe(
    NodeSqliteClient.readOnly,
    Effect.map((rows) => new Set(rows.map(({ id }) => id))),
  );
  const worktrees = yield* sql<{ readonly folder: string; readonly projectId: ProjectId }>`
    SELECT DISTINCT
      CASE WHEN json_valid(payload_json) THEN json_extract(payload_json, '$.worktreePath') END AS "folder",
      project_id AS "projectId"
    FROM orchestration_v2_projection_threads
    WHERE deleted_at IS NULL
      AND CASE WHEN json_valid(payload_json) THEN json_extract(payload_json, '$.worktreePath') END IS NOT NULL
  `.pipe(NodeSqliteClient.readOnly);
  const folders = [
    ...projects.flatMap((project) =>
      [project.workspaceRoot, ...(project.trackedFolders ?? []).map(({ path }) => path)].map(
        (folder) => ({ folder, projectId: project.id }),
      ),
    ),
    ...worktrees.filter(({ projectId }) => !deleted.has(projectId)),
  ];
  const titles = new Map<string, string>(projects.map(({ id, title }) => [id, title]));
  return { folders, titles, deleted };
});

/**
 * The Pi folder limit for a folder, where no thread says which project it is: a slash-command lookup
 * and helper texts. The closest project or worktree decides, the strictest of several. An unknown
 * folder gets the default, and at least Ask while any project that is not deleted has a limit.
 * Undefined, which stops Pi, when it cannot be told.
 */
export const makePiFolderPolicyAt = Effect.gen(function* () {
  const service = yield* ServerSettings.ServerSettingsService;
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  // Hosts built without the database know no projects.
  const sql = yield* Effect.serviceOption(SqlClient.SqlClient);

  const known = Option.isNone(sql)
    ? Effect.succeed({ folders: [], titles: new Map<string, string>(), deleted: new Set<string>() })
    : projectFolders(sql.value);
  const real = (folder: string) =>
    fs.realPath(folder).pipe(Effect.orElseSucceed(() => path.resolve(folder)));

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
      const { folders, titles, deleted } = yield* known;
      if (limited.every((id) => deleted.has(id))) return { limit: byDefault, roots: [] };
      const target = yield* real(cwd);
      let closest = -1;
      let limit: typeof PiFolderLimit.Type = byDefault === "anywhere" ? "ask" : byDefault;
      let owner: ProjectId | undefined;
      for (const { folder, projectId } of folders) {
        const root = yield* real(folder);
        if (root.length < closest || !isWithinRoot(path, target, root)) continue;
        const own = resolveProjectSettings(settings, projectId).settings.piFolderLimit;
        if (root.length > closest || isStricter(own, limit)) {
          limit = own;
          owner = projectId;
        }
        closest = root.length;
      }
      if (limit !== "only" || !owner || !settings.projectSettingsOverrides[owner]?.piFolderLimit)
        return { limit, roots: [] };
      return { limit, roots: [], stopped: projectStopped(titles.get(owner) ?? owner) };
    }).pipe(Effect.orElseSucceed(() => undefined));
});
