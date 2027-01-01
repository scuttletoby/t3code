import { assert, it } from "@effect/vitest";
import { ProjectId, ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as SqlClient from "effect/sql/SqlClient";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { makePiFolderPolicyAt } from "../fork/piFolderPolicyAt.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import { WorkspaceFolders } from "../workspace/WorkspaceFolders.ts";
import { ProjectStoreV2 } from "./ProjectStore.ts";
import { ProjectionStoreV2 } from "./ProjectionStore.ts";
import { makePiFolderPolicy } from "./forkPiFolderPolicy.ts";

it.effect("uses the current project and worktree on resumes, forks and child calls", () =>
  Effect.gen(function* () {
    const projectId = ProjectId.make("app");
    const parent = ThreadId.make("parent");
    const fork = ThreadId.make("fork");
    const child = ThreadId.make("child");
    const settings = yield* ServerSettingsService;
    let present = true;
    const resolve = yield* makePiFolderPolicy.pipe(
      Effect.provideService(ProjectionStoreV2, {
        getThread: (id: ThreadId) =>
          Effect.succeed({
            projectId: id === fork ? ProjectId.make("other") : projectId,
            worktreePath: id === child ? "/worktree" : null,
          }),
      } as never),
      Effect.provideService(ProjectStoreV2, {
        get: () =>
          Effect.succeed(present ? Option.some({ workspaceRoot: "/repo" }) : Option.none()),
      } as never),
      Effect.provideService(WorkspaceFolders, {
        forThread: ({ worktreePath }: { worktreePath: string | null }) =>
          Effect.succeed({ folders: [], extraRoots: worktreePath ? [] : ["/docs"] }),
      } as never),
    );
    assert.equal((yield* resolve(parent))?.limit, "anywhere");
    yield* settings.updateSettings({
      piFolderLimit: "only",
      projectSettingsOverrides: { [projectId]: { piFolderLimit: "ask" } },
    });
    assert.deepEqual(yield* resolve(parent), {
      limit: "ask",
      roots: ["/repo", "/docs"],
      t3Folders: [],
      t3Files: [],
    });
    assert.deepEqual(yield* resolve(child), {
      limit: "ask",
      roots: ["/worktree"],
      t3Folders: [],
      t3Files: [],
    });
    assert.equal((yield* resolve(fork))?.limit, "only");
    present = false;
    assert.isUndefined(yield* resolve(parent));
  }).pipe(Effect.provide(ServerSettingsService.layerTest())),
);

it.effect("finds the limit of a folder from the closest project or worktree around it", () =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const sql = yield* SqlClient.SqlClient;
    const settings = yield* ServerSettingsService;
    const base = yield* fs.realPath(yield* fs.makeTempDirectoryScoped());
    for (const folder of ["free/nested/src", "free/src", "docs", "trees/one", "other"])
      yield* fs.makeDirectory(`${base}/${folder}`, { recursive: true });
    yield* fs.symlink(`${base}/free/nested`, `${base}/link`);
    const time = "2026-01-01T00:00:00.000Z";
    const add = (id: string, folder: string, tracked: ReadonlyArray<unknown> = []) =>
      sql`INSERT INTO projection_projects ${sql.insert({
        project_id: id,
        title: id,
        workspace_root: folder,
        scripts_json: "[]",
        tracked_folders_json: JSON.stringify(tracked),
        created_at: time,
        updated_at: time,
      })}`;
    yield* add("free", `${base}/free`, [{ name: "docs", path: `${base}/docs` }]);
    yield* add("asks", `${base}/free/nested`, [{ name: "docs", path: `${base}/docs` }]);
    yield* sql`INSERT INTO orchestration_v2_projection_threads ${sql.insert({
      thread_id: "t",
      project_id: "asks",
      title: "t",
      default_provider: "pi",
      runtime_mode: "full-access",
      interaction_mode: "default",
      created_at: time,
      updated_at: time,
      payload_json: JSON.stringify({ worktreePath: `${base}/trees/one` }),
    })}`;
    const at = yield* makePiFolderPolicyAt;
    const limit = (folder: string) =>
      Effect.map(at(`${base}/${folder}`), (policy) => policy?.limit);
    assert.equal(yield* limit("free/nested/src"), "anywhere");
    yield* settings.updateSettings({
      projectSettingsOverrides: { [ProjectId.make("asks")]: { piFolderLimit: "ask" } },
    });
    assert.equal(yield* limit("free/src"), "anywhere");
    assert.equal(yield* limit("free/nested/src"), "ask");
    assert.equal(yield* limit("link"), "ask");
    assert.equal(yield* limit("trees/one"), "ask");
    // Shared by both, and known to none.
    assert.equal(yield* limit("docs"), "ask");
    assert.equal(yield* limit("other"), "ask");
    yield* settings.updateSettings({
      piFolderLimit: "only",
      projectSettingsOverrides: { [ProjectId.make("free")]: { piFolderLimit: "anywhere" } },
    });
    assert.equal(yield* limit("free/src"), "anywhere");
    assert.equal(yield* limit("other"), "only");
    // No answer about the projects is no permission.
    yield* sql`DROP TABLE projection_projects`;
    assert.isUndefined(yield* limit("free/src"));
  }).pipe(
    Effect.scoped,
    Effect.provide(
      Layer.mergeAll(ServerSettingsService.layerTest(), SqlitePersistence.layerMemory).pipe(
        Layer.provideMerge(NodeServices.layer),
      ),
    ),
  ),
);
