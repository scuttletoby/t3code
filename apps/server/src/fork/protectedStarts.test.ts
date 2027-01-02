// oxlint-disable effecttsgo/node-builtin-import -- a socket stands in for the app, as in cli/app.test.ts.
/**
 * Fork: the starts of upstream's services that ask the gate of a protected project, each with a
 * record T3 cannot use: nothing runs, and the person reads why. The gate itself is
 * protectedGate.test.ts.
 */
import * as NodeNet from "node:net";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import {
  CommandId,
  MessageId,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  ThreadId,
} from "@t3tools/contracts";
import { resolveDesktopAppControlAddress } from "@t3tools/shared/desktopAppControl";
import type * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as NetService from "@t3tools/shared/Net";
import * as ConfigProvider from "effect/ConfigProvider";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as FetchHttpClient from "effect/http/FetchHttpClient";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import * as McpToolkitSupport from "../../testkit/McpToolkitSupport.ts";
import { runCliWith } from "../binCli.ts";
import * as ServerConfig from "../config.ts";
import { CodexProviderCapabilities } from "../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ThreadLaunch from "../orchestration-v2/ThreadLaunchService.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as ProjectSetupScriptRunner from "../project/ProjectSetupScriptRunner.ts";
import * as GitVcsDriver from "../vcs/GitVcsDriver.ts";
import { makeRestoreMissingWorktree } from "../workspace/restoreMissingWorktree.ts";
import * as TaskFolders from "../workspace/TaskFolders.ts";
import {
  approveLayoutCommands,
  layerTaskFoldersWithGit,
  type TaskFoldersTestState,
} from "../workspace/TaskFolders.testkit.ts";
import { settingsOverride } from "./protectedRecord.testkit.ts";

const DAMAGED_REASON = "The record is damaged.";

const gitProject = Effect.fn(function* () {
  const fs = yield* FileSystem.FileSystem;
  const git = yield* GitVcsDriver.GitVcsDriver;
  const root = yield* fs.realPath(yield* fs.makeTempDirectoryScoped({ prefix: "protected-" }));
  const project = `${root}/project`;
  yield* fs.makeDirectory(project);
  const run = (...args: ReadonlyArray<string>) =>
    git
      .execute({ operation: "protected-starts", cwd: project, args })
      .pipe(Effect.map(({ stdout }) => stdout.trim()));
  yield* run("init", "-b", "main");
  yield* run("config", "user.email", "test@example.test");
  yield* run("config", "user.name", "Test");
  yield* run("commit", "--allow-empty", "-m", "initial");
  return { fs, root, project, run };
});

const layerGit = GitVcsDriver.layer.pipe(
  Layer.provideMerge(ServerConfig.layerTest(process.cwd(), { prefix: "protected-starts-" })),
  Layer.provideMerge(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)),
);

const projectId = ProjectId.make("project:protected");
const modelSelection = { instanceId: ProviderInstanceId.make("codex"), model: "gpt-5.4" };

const codexAdapter: ProviderAdapter.ProviderAdapter["Service"] = {
  instanceId: modelSelection.instanceId,
  driver: ProviderDriverKind.make("codex"),
  getCapabilities: () => Effect.succeed(CodexProviderCapabilities),
  planSelectionTransition: () => Effect.succeed({ type: "apply_on_next_turn" }),
  openSession: () => Effect.die("no session starts here"),
};

/** T3's own services on `project`, with a record it cannot read. `setups` lists the scripts run. */
const layerServer = (project: string, setups: Array<string>) => {
  const at = "2026-06-20T00:00:00.000Z";
  const found = {
    id: projectId,
    title: "Project",
    workspaceRoot: project,
    repositoryIdentity: null,
    faviconPath: null,
    defaultModelSelection: modelSelection,
    defaultThreadEnvMode: null,
    scripts: [],
    trackedFolders: [],
    pinnedAt: null,
    archivedAt: null,
    createdAt: at,
    updatedAt: at,
    deletedAt: null,
  } as const;
  return Layer.mergeAll(
    settingsOverride(true),
    Layer.effect(
      ProjectService.ProjectService,
      Effect.map(ProjectService.ProjectService, (service) => ({
        ...service,
        getById: () => Effect.succeedSome(found),
        getByWorkspaceRoot: () => Effect.succeedSome(found),
      })),
    ),
    Layer.succeed(ProjectSetupScriptRunner.ProjectSetupScriptRunner, {
      runForThread: (input) => {
        setups.push(input.threadId);
        return Effect.succeed({ status: "no-script" as const });
      },
    }),
    layerTaskFoldersWithGit({ workspaceRoot: project, trackedFolders: [], thread: null }).pipe(
      Layer.orDie,
    ),
  ).pipe(
    Layer.provideMerge(
      McpToolkitSupport.makeMcpTestBaseLayer({
        prefix: "protected-starts-",
        name: "protected-starts",
        baseDir: project,
        adapterRegistry: ProviderAdapterRegistry.layerFromAdapters([codexAdapter]),
      }),
    ),
  );
};

it.live("a launch prepares no worktree and runs no setup", () =>
  Effect.gen(function* () {
    const { project, run } = yield* gitProject();
    const setups: Array<string> = [];
    yield* Effect.gen(function* () {
      const launches = yield* ThreadLaunch.ThreadLaunchService;
      const threads = yield* ThreadManagement.ThreadManagementService;
      const { threadId } = yield* launches.launch({
        commandId: CommandId.make("protected"),
        projectId,
        title: "New thread",
        modelSelection,
        runtimeMode: "full-access",
        interactionMode: "default",
        workspaceStrategy: { type: "worktree", baseRef: "main" },
        initialMessage: {
          messageId: MessageId.make("protected:message"),
          text: "hello",
          attachments: [],
        },
        createdBy: "user",
        creationSource: "web",
      });
      const over = (status: string | undefined) => status === "starting" || status === "failed";
      if (!over((yield* threads.getThreadProjection(threadId)).runs[0]?.status)) {
        yield* threads.streamStoredEventsFrom({ threadId }).pipe(
          Stream.filter(({ event }) => event.type === "run.updated" && over(event.payload.status)),
          Stream.take(1),
          Stream.runDrain,
        );
      }
      const thread = yield* threads.getThreadProjection(threadId);
      assert.strictEqual(thread.runs[0]?.status, "failed");
      assert.include(JSON.stringify(thread), DAMAGED_REASON);
    }).pipe(
      Effect.provide(
        Layer.fresh(ThreadLaunch.layer).pipe(Layer.provideMerge(layerServer(project, setups))),
      ),
    );
    assert.deepStrictEqual(setups, []);
    assert.strictEqual(yield* run("branch", "--format=%(refname:short)"), "main");
  }).pipe(Effect.scoped, Effect.provide(layerGit)),
);

it.live("a missing worktree is not made again", () =>
  Effect.gen(function* () {
    const { fs, root, project, run } = yield* gitProject();
    yield* run("branch", "work");
    const worktreePath = `${root}/work`;
    const refused = yield* makeRestoreMissingWorktree(() => Effect.void).pipe(
      Effect.flatMap((restore) =>
        restore({ id: ThreadId.make("missing"), projectId, worktreePath, branch: "work" }),
      ),
      Effect.flip,
      Effect.provide(layerServer(project, [])),
    );
    assert.strictEqual(refused.message, DAMAGED_REASON);
    assert.isFalse(yield* fs.exists(worktreePath));
  }).pipe(Effect.scoped, Effect.provide(layerGit)),
);

it.live("an approved layout command does not run", () => {
  const state: TaskFoldersTestState = { workspaceRoot: "/unset", trackedFolders: [], thread: null };
  return Effect.gen(function* () {
    const { fs, root, project } = yield* gitProject();
    state.workspaceRoot = project;
    yield* fs.writeFileString(
      `${project}/t3.json`,
      JSON.stringify({ worktreeLayout: { create: `touch "${root}/ran"` } }),
    );
    yield* approveLayoutCommands;
    const taskFolders = yield* TaskFolders.TaskFolders;
    const refused = yield* taskFolders
      .createForProjectFolder(
        { cwd: project, refName: "main", newRefName: "one", path: null },
        { projectCommands: "permitted" },
      )
      .pipe(Effect.flip);
    assert.include(refused.detail, "protected");
    assert.isFalse(yield* fs.exists(`${root}/ran`));
  }).pipe(
    Effect.scoped,
    Effect.provide(
      layerTaskFoldersWithGit(state, {
        schemaVersion: 1,
        organization: "Example",
        protectedProjects: {} as never,
      }).pipe(
        Layer.provideMerge(
          ProjectionStore.layer.pipe(Layer.provide(SqlitePersistence.layerMemory)),
        ),
        Layer.provideMerge(layerGit),
      ),
    ),
  );
});

it.live("`t3 app` does not even connect to an app without a key", () =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const baseDir = yield* fs.realPath(yield* fs.makeTempDirectoryScoped({ prefix: "app-" }));
    const target = resolveDesktopAppControlAddress({
      stateDir: NodePath.join(baseDir, "userdata"),
      platform: yield* HostProcess.Platform,
      tempDir: NodeOS.tmpdir(),
      userId: yield* HostProcess.UserId,
      joinPath: NodePath.join,
    });
    let connections = 0;
    yield* Effect.acquireRelease(
      Effect.promise(async () => {
        if (target.directory !== null) {
          await NodeFSP.mkdir(target.directory, { recursive: true, mode: 0o700 });
        }
        const server = NodeNet.createServer((socket) => {
          connections += 1;
          socket.resume().end();
        });
        await new Promise<void>((resolve) => server.listen(target.address, resolve));
        return server;
      }),
      (server) =>
        Effect.promise(() => new Promise<void>((resolve) => server.close(() => resolve()))),
    );
    const policy = NodePath.join(baseDir, "policy.json");
    // Damaged: that a record is there is enough to refuse.
    yield* fs.writeFileString(policy, '{"protectedProjects":{}}');
    const open = (env: Record<string, string>) =>
      runCliWith(["app", "--base-dir", baseDir], { version: "0.0.0" }).pipe(
        Effect.provide(
          Layer.mergeAll(
            NodeServices.layer,
            NodeCrypto.layer,
            NetService.layer,
            FetchHttpClient.layer,
            ConfigProvider.layer(ConfigProvider.fromEnv({ env })),
          ),
        ),
        Effect.flip,
        Effect.map(String),
      );
    const refused = yield* open({ T3CODE_DEV_MANAGED_POLICY_PATH: policy });
    assert.include(refused, "This computer has a protected project");
    assert.strictEqual(connections, 0);
    yield* open({});
    assert.strictEqual(connections, 1);
  }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
);
