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
    let shared = false;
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
          Effect.succeed(
            present ? Option.some({ title: "My app", workspaceRoot: "/repo" }) : Option.none(),
          ),
        listShells: () =>
          Effect.succeed([
            ...(present ? [{ id: projectId, title: "My app", workspaceRoot: "/repo" }] : []),
            ...(shared
              ? [
                  { id: ProjectId.make("same"), title: "Same folder", workspaceRoot: "/repo" },
                  { id: ProjectId.make("tree"), title: "Worktree", workspaceRoot: "/worktree" },
                ]
              : []),
          ]),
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
      agentFolders: [],
    });
    assert.deepEqual(yield* resolve(child), {
      limit: "ask",
      roots: ["/worktree"],
      t3Folders: [],
      t3Files: [],
      agentFolders: [],
    });
    assert.equal((yield* resolve(fork))?.limit, "only");
    assert.isUndefined((yield* resolve(fork))?.stopped);
    present = false;
    assert.isUndefined(yield* resolve(parent));
    // A project's own limit names the project, by its id when the title is gone.
    yield* settings.updateSettings({
      piFolderLimit: "anywhere",
      projectSettingsOverrides: { [projectId]: { piFolderLimit: "only" } },
    });
    assert.include((yield* resolve(parent))?.stopped, `select the project "app"`);
    present = true;
    assert.include((yield* resolve(parent))?.stopped, `select the project "My app"`);
    assert.equal((yield* resolve(fork))?.limit, "anywhere");
    shared = true;
    // Another project at the same folder, or at the thread's worktree, counts when it is stricter.
    yield* settings.updateSettings({
      projectSettingsOverrides: {
        [projectId]: { piFolderLimit: "anywhere" },
        [ProjectId.make("same")]: { piFolderLimit: "ask" },
        [ProjectId.make("tree")]: { piFolderLimit: "only" },
      },
    });
    assert.equal((yield* resolve(parent))?.limit, "ask");
    assert.include((yield* resolve(child))?.stopped, `select the project "Worktree"`);
  }).pipe(Effect.provide(ServerSettingsService.layerTest())),
);

it.effect("finds the limit of a folder from the closest project or worktree around it", () =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const sql = yield* SqlClient.SqlClient;
    const settings = yield* ServerSettingsService;
    const base = yield* fs.realPath(yield* fs.makeTempDirectoryScoped());
    for (const folder of ["free/nested/src", "free/src", "docs", "trees/one", "other", "apart/src"])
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
    yield* add("apart", `${base}/apart`);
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
    // It shares a folder with the project that asks.
    assert.equal(yield* limit("free/src"), "ask");
    assert.equal(yield* limit("apart/src"), "anywhere");
    assert.equal(yield* limit("free/nested/src"), "ask");
    assert.equal(yield* limit("link"), "ask");
    assert.equal(yield* limit("trees/one"), "ask");
    // Shared by both, and known to none.
    assert.equal(yield* limit("docs"), "ask");
    assert.equal(yield* limit("other"), "ask");
    yield* settings.updateSettings({
      projectSettingsOverrides: { [ProjectId.make("asks")]: { piFolderLimit: "only" } },
    });
    assert.include((yield* at(`${base}/trees/one`))?.stopped, `select the project "asks"`);
    // A deleted project's limit counts nowhere, until the project is back.
    yield* sql`UPDATE projection_projects SET deleted_at = ${time} WHERE project_id = 'asks'`;
    for (const folder of ["free/nested/src", "trees/one", "docs", "other"])
      assert.equal(yield* limit(folder), "anywhere", folder);
    yield* sql`UPDATE projection_projects SET deleted_at = NULL WHERE project_id = 'asks'`;
    assert.equal(yield* limit("other"), "ask");
    // Missing from the list is not known to be deleted.
    yield* settings.updateSettings({
      projectSettingsOverrides: {
        [ProjectId.make("asks")]: { piFolderLimit: null },
        [ProjectId.make("unknown")]: { piFolderLimit: "ask" },
      },
    });
    assert.equal(yield* limit("other"), "ask");
    yield* settings.updateSettings({
      piFolderLimit: "only",
      projectSettingsOverrides: {
        [ProjectId.make("free")]: { piFolderLimit: "anywhere" },
        [ProjectId.make("apart")]: { piFolderLimit: "anywhere" },
      },
    });
    assert.equal(yield* limit("apart/src"), "anywhere");
    // The project that shares a folder follows the default, which is stricter.
    assert.equal(yield* limit("free/src"), "only");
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
