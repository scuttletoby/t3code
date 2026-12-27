// Fork (calm sidebar): the real thread lookup for the `threadRoles` save check
// (threadRoleTargetsLayer.ts) over upstream's orchestrator, reached through the settings service as
// a client's save reaches it. Only the orchestrator's `getThreadShell` is a stand-in.
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { EnvironmentId, ProjectId, type ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2ThreadShell } from "@t3tools/contracts/orchestrationV2";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProvider } from "@t3tools/contracts/server";
import { ServerSettingsError, ServerSettingsPatch } from "@t3tools/contracts/settings";
import { ForkSettingsWriteError } from "@t3tools/shared/forkSettingsPatch";
import { assert, it } from "@effect/vitest";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";

import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ServerConfig from "../config.ts";
import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ManagedPolicy from "../policy/ManagedPolicy.ts";
import * as ManagedProjectFolders from "../project/ManagedProjectFolders.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as ServerSettingsModule from "../serverSettings.ts";
import * as AssistantKeeper from "./assistantKeeper.ts";
import { ThreadRoleTargets } from "./threadRoleTargets.ts";
import * as ThreadRoleTargetsLayer from "./threadRoleTargetsLayer.ts";
import { defaultsMarker } from "./installDefaults.ts";

/** Only the fields the lookup reads; the rest of a shell is never touched. */
const shell = (
  projectId: string,
  extra: Partial<Pick<OrchestrationV2ThreadShell, "lineage" | "linkOrigin" | "archivedAt">> & {
    delegatedFrom?: unknown;
  } = {},
): OrchestrationV2ThreadShell =>
  ({
    projectId,
    lineage: {
      parentThreadId: null,
      relationshipToParent: null,
      rootThreadId: "root" as ThreadId,
    },
    archivedAt: null,
    ...extra,
  }) as unknown as OrchestrationV2ThreadShell;

const SHELLS: Record<string, OrchestrationV2ThreadShell> = {
  "thread-top": shell("project-1"),
  // An MCP-launched thread can carry `delegatedFrom: null` in memory; it is not delegated.
  "thread-mcp-launched": shell("project-1", { delegatedFrom: null }),
  // A "fork" lineage thread is listed, as upstream lists it.
  "thread-forked": shell("project-1", {
    lineage: {
      parentThreadId: "thread-top" as ThreadId,
      relationshipToParent: "fork",
      rootThreadId: "thread-top" as ThreadId,
    },
  }),
  "thread-other-project": shell("project-2"),
  "thread-subagent": shell("project-1", {
    lineage: {
      parentThreadId: "thread-top" as ThreadId,
      relationshipToParent: "subagent",
      rootThreadId: "thread-top" as ThreadId,
    },
  }),
  "thread-side-chat": shell("project-1", {
    lineage: {
      parentThreadId: "thread-top" as ThreadId,
      relationshipToParent: null,
      rootThreadId: "thread-top" as ThreadId,
      sideChat: true,
    },
  }),
  "thread-delegated": shell("project-1", {
    delegatedFrom: { environmentId: "env-1", threadId: "thread-x", title: "Task" },
  }),
  // A thread a link paired below full access started is fenced; a full-access link's is not.
  "thread-fenced": shell("project-1", {
    linkOrigin: { sessionId: "session-1", label: "Laptop", access: "read-only" },
  }),
  "thread-full-link": shell("project-1", {
    linkOrigin: { sessionId: "session-2", label: "Desktop", access: "full-access" },
  }),
  "thread-archived": shell("project-1", {
    archivedAt: DateTime.makeUnsafe("2026-01-01T00:00:00.000Z"),
  }),
};

const orchestrator = Layer.mock(Orchestrator.OrchestratorV2)({
  getThreadShell: (threadId: ThreadId) => Effect.succeed(SHELLS[threadId] ?? null),
});

/** The real lookup layer, built over the stand-in orchestrator. */
const realTargets = ThreadRoleTargetsLayer.layer.pipe(Layer.provide(orchestrator));

it.layer(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))(
  "threadRoles save check over the real thread lookup",
  (it) => {
    const layerServerSettings = () =>
      ServerSettingsModule.layer.pipe(
        Layer.provide(ServerSecretStore.layer),
        Layer.provide(ManagedPolicy.layerTest()),
        Layer.provideMerge(Layer.fresh(SqlitePersistence.layerMemory)),
        Layer.provideMerge(
          Layer.fresh(
            ServerConfig.layerTest(process.cwd(), { prefix: "t3code-thread-roles-layer-test-" }),
          ),
        ),
      );
    const withLookup = () => Layer.merge(layerServerSettings(), realTargets);

    const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);

    const readFile = Effect.gen(function* () {
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      return JSON.parse(yield* fs.readFileString(config.settingsPath)) as Record<string, unknown>;
    });

    const INITIAL_SETTINGS = { assistant: { enabled: false } };

    const loadThenSave = (patch: unknown) =>
      Effect.gen(function* () {
        const config = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        // An install past its first start, so the file is saved over as written.
        yield* fs.writeFileString(defaultsMarker(config.settingsPath), "new\n");
        yield* fs.writeFileString(config.settingsPath, JSON.stringify(INITIAL_SETTINGS));
        const service = yield* ServerSettingsModule.ServerSettingsService;
        yield* service.getSettings;
        return yield* service.updateSettings(decodePatch(patch));
      });

    const refusal = (patch: unknown) =>
      Effect.gen(function* () {
        const error = yield* loadThenSave(patch).pipe(Effect.flip);
        assert.instanceOf(error, ServerSettingsError);
        assert.instanceOf(error.cause, ForkSettingsWriteError);
        assert.deepStrictEqual(yield* readFile, INITIAL_SETTINGS);
        return (error.cause as Error).message;
      });

    it.effect("maps each shell as the check needs it", () =>
      Effect.gen(function* () {
        const targets = yield* ThreadRoleTargets;
        const find = (threadId: string) => targets.find(threadId as ThreadId);
        assert.isNull(yield* find("thread-gone"));
        assert.deepStrictEqual(yield* find("thread-top"), {
          projectId: "project-1",
          listed: true,
          delegated: false,
          fenced: false,
          archived: false,
        });
        assert.deepStrictEqual(yield* find("thread-mcp-launched"), {
          projectId: "project-1",
          listed: true,
          delegated: false,
          fenced: false,
          archived: false,
        });
        assert.isTrue((yield* find("thread-forked"))?.listed);
        assert.isFalse((yield* find("thread-subagent"))?.listed);
        assert.isFalse((yield* find("thread-side-chat"))?.listed);
        assert.isTrue((yield* find("thread-delegated"))?.delegated);
        assert.isTrue((yield* find("thread-fenced"))?.fenced);
        assert.isFalse((yield* find("thread-full-link"))?.fenced);
        assert.isTrue((yield* find("thread-archived"))?.archived);
        assert.strictEqual((yield* find("thread-other-project"))?.projectId, "project-2");
      }).pipe(Effect.provide(realTargets)),
    );

    it.effect("saves a top-level thread of the project as its orchestrator", () =>
      Effect.gen(function* () {
        const saved = yield* loadThenSave({
          threadRoles: {
            assistant: "thread-mcp-launched",
            orchestrators: { "project-1": "thread-top" },
          },
        });
        assert.deepStrictEqual<unknown>(saved.threadRoles, {
          assistant: "thread-mcp-launched",
          orchestrators: { "project-1": "thread-top" },
        });
        assert.deepStrictEqual((yield* readFile).threadRoles, {
          assistant: "thread-mcp-launched",
          orchestrators: { "project-1": "thread-top" },
        });
      }).pipe(Effect.provide(withLookup())),
    );

    it.effect("refuses a sub-agent, a side chat and a delegated task, and writes nothing", () =>
      Effect.gen(function* () {
        assert.match(
          yield* refusal({ threadRoles: { orchestrators: { "project-1": "thread-subagent" } } }),
          /sub-agent or side chat/u,
        );
        assert.match(
          yield* refusal({ threadRoles: { assistant: "thread-side-chat" } }),
          /sub-agent or side chat/u,
        );
        assert.match(
          yield* refusal({ threadRoles: { assistant: "thread-delegated" } }),
          /delegated from a linked machine/u,
        );
      }).pipe(Effect.provide(withLookup())),
    );

    it.effect("refuses another project's thread and a missing one, and writes nothing", () =>
      Effect.gen(function* () {
        assert.match(
          yield* refusal({
            threadRoles: { orchestrators: { "project-1": "thread-other-project" } },
          }),
          /belongs to project project-2/u,
        );
        assert.match(
          yield* refusal({ threadRoles: { assistant: "thread-gone" } }),
          /does not exist or is deleted/u,
        );
      }).pipe(Effect.provide(withLookup())),
    );

    it.effect(
      "AssistantKeeper.layer saves threadRoles.assistant through the real settings write check",
      () =>
        Effect.gen(function* () {
          const config = yield* ServerConfig.ServerConfig;
          const fs = yield* FileSystem.FileSystem;
          yield* fs.writeFileString(
            config.settingsPath,
            JSON.stringify({ assistant: { enabled: true } }),
          );
          const created = new Map<string, OrchestrationV2ThreadShell>();
          const settled = yield* Deferred.make<string>();
          const settings = yield* ServerSettingsModule.ServerSettingsService;
          yield* settings.getSettings;
          const dynamicOrchestrator = Layer.mock(Orchestrator.OrchestratorV2)({
            getThreadShell: (threadId: ThreadId) =>
              Effect.sync(() => created.get(threadId) ?? null),
          });
          const dynamicTargets = ThreadRoleTargetsLayer.layer.pipe(
            Layer.provide(dynamicOrchestrator),
          );
          const mockThreads = Layer.mock(ThreadManagement.ThreadManagementService)({
            getThreadRecords: (threadId: ThreadId) => {
              const found = created.get(threadId);
              return found === undefined
                ? Effect.fail(
                    new Orchestrator.OrchestratorProjectionError({
                      threadId,
                      cause: new ProjectionStore.ProjectionStoreThreadNotFoundError({ threadId }),
                    }),
                  )
                : Effect.succeed({ thread: found } as never);
            },
            dispatch: (command) =>
              Effect.sync(() => {
                if (command.type === "thread.create") {
                  created.set(command.threadId, shell(command.projectId));
                }
                return { sequence: 1, storedEvents: [] } as never;
              }),
          });
          const mockFolders = Layer.mock(ManagedProjectFolders.ManagedProjectFolders)({
            namedProjectsRoot: "/projects",
            ensureScratchProject: Effect.succeed({
              projectId: ProjectId.make("project-scratch"),
            } as never),
          });
          // No usable provider at startup. Setup completes without changing settings.
          const checked = yield* Deferred.make<void>();
          let providers: ReadonlyArray<ServerProvider> = [];
          const mockRegistry = Layer.mock(ProviderRegistry.ProviderRegistry)({
            getProviders: Effect.sync(() => providers),
            subscribeChanges: Effect.succeed(
              Stream.fromEffect(
                Effect.gen(function* () {
                  yield* Deferred.await(checked);
                  providers = [
                    {
                      instanceId: ProviderInstanceId.make("codex"),
                      driver: ProviderDriverKind.make("codex"),
                      enabled: true,
                      installed: true,
                      status: "ready",
                      auth: { status: "authenticated" },
                      models: [{ slug: "gpt", name: "GPT", isDefault: true, isCustom: false }],
                    } as unknown as ServerProvider,
                  ];
                  return providers;
                }),
              ),
            ),
          });
          // Mirror ForkLayers.layerRuntimeServices: provideMerge gives AssistantKeeper ThreadRoleTargets.
          const keeperLayer = AssistantKeeper.layer.pipe(
            Layer.provideMerge(dynamicTargets),
            Layer.provide(
              Layer.mergeAll(
                mockThreads,
                mockFolders,
                mockRegistry,
                Layer.succeed(ServerEnvironment.ServerEnvironment, {
                  getEnvironmentId: Effect.succeed(EnvironmentId.make("this-environment")),
                  getDescriptor: Effect.die("unused"),
                }),
              ),
            ),
          );
          const logger = Logger.layer(
            [
              Logger.make((entry) => {
                const text = Array.isArray(entry.message)
                  ? entry.message.map(String).join(" ")
                  : String(entry.message);
                if (text.startsWith("Assistant keeper")) {
                  if (providers.length === 0) Deferred.doneUnsafe(checked, Effect.void);
                  else Deferred.doneUnsafe(settled, Effect.succeed(text));
                }
              }),
            ],
            { mergeWithExisting: false },
          );
          const log = yield* Effect.scoped(
            Effect.gen(function* () {
              yield* Layer.build(keeperLayer);
              return yield* Deferred.await(settled);
            }).pipe(Effect.provide(logger)),
          );
          const current = yield* settings.getSettings;
          assert.strictEqual(current.threadRoles.assistant, "t3-assistant", log);
          assert.strictEqual(
            ((yield* readFile).threadRoles as { assistant?: unknown } | undefined)?.assistant,
            "t3-assistant",
          );
        }).pipe(Effect.provide(layerServerSettings())),
    );
  },
);
