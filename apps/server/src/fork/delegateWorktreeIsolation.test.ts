/**
 * Fork: `delegate_task` with isolation "worktree" through the real orchestrator and launch service
 * (#2395, #2479). Seat 1 (`delegateChecks.beforeWorkspace`) refuses a parent whose project folder
 * is not a Git repository before any child task or thread exists; a Scratch parent still delegates,
 * because upstream's `checkWorktreeBase` passes Scratch. The seat's own rules are in
 * `delegateChecks.test.ts`; these tests keep the whole path honest without fork lines in
 * upstream's `OrchestratorMcpService.test.ts`.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import {
  CommandId,
  EnvironmentId,
  type ExecutionEnvironmentDescriptor,
  MessageId,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  type ServerProvider,
  ThreadId,
} from "@t3tools/contracts";
import * as ProviderContinuationRequests from "@t3tools/provider-core/server/ProviderContinuationRequests";
import type * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as FetchHttpClient from "effect/http/FetchHttpClient";
import * as Layer from "effect/Layer";
import * as Result from "effect/Result";

import * as McpToolkitSupport from "../../testkit/McpToolkitSupport.ts";
import * as ProviderReplayHarness from "../../testkit/ProviderReplayHarness.ts";
import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ServerConfig from "../config.ts";
import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import type { McpInvocationScope } from "../mcp/McpInvocationContext.ts";
import * as OrchestratorMcpService from "../mcp/OrchestratorMcpService.ts";
import { CodexProviderCapabilities } from "../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as EventStore from "../orchestration-v2/EventStore.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ThreadManagementService from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import * as PeerMcpClient from "../peer/PeerMcpClient.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ManagedProjectFolders from "../project/ManagedProjectFolders.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as ProviderRegistryMock from "../provider/testUtils/providerRegistryMock.ts";
import * as ServerSettings from "../serverSettings.ts";

const codexInstanceId = ProviderInstanceId.make("codex");

const envDescriptor: ExecutionEnvironmentDescriptor = {
  environmentId: EnvironmentId.make("environment:fork-delegate-worktree"),
  label: "MCP Test",
  platform: { os: "linux", arch: "x64" },
  serverVersion: "0.0.0-test",
  capabilities: { repositoryIdentity: true, mcpModeLimitHeader: true, linkFence: true },
};

const scope: McpInvocationScope = {
  environmentId: envDescriptor.environmentId,
  requestNamespace: "provider-session:fork-delegate-worktree",
  thread: {
    threadId: ThreadId.make("thread:fork-delegate-worktree-parent"),
    providerSessionId: "provider-session:fork-delegate-worktree",
    providerInstanceId: codexInstanceId,
  },
  client: undefined,
  capabilities: new Set(["orchestration"]),
  issuedAt: 1,
};

const makeStubAdapter = (
  instanceId: ProviderInstanceId,
  driver: ProviderDriverKind,
): ProviderAdapter.ProviderAdapter["Service"] => ({
  instanceId,
  driver,
  getCapabilities: () => Effect.succeed(CodexProviderCapabilities),
  planSelectionTransition: () => Effect.succeed({ type: "apply_on_next_turn" as const }),
  openSession: () => Effect.die("No provider process needed in this test."),
});

const providerSnapshot = (input: {
  readonly instanceId: ProviderInstanceId;
  readonly driver: ProviderDriverKind;
  readonly model: string;
}): ServerProvider => ({
  instanceId: input.instanceId,
  driver: input.driver,
  enabled: true,
  installed: true,
  version: "test",
  status: "ready",
  auth: { status: "authenticated" },
  checkedAt: "2026-09-13T00:00:00.000Z",
  models: [{ slug: input.model, name: input.model, isCustom: false, capabilities: null }],
  slashCommands: [],
  skills: [],
});

/** The /mcp service over a real orchestrator, stores and launch service in memory. */
const layerIsolatedMcpEnvironment = (options: {
  readonly name: string;
  readonly runtimePolicyOverride?: { readonly cwd?: string };
  readonly settings?: Parameters<typeof ServerSettings.layerTest>[0];
  readonly providers?: ReadonlyArray<ServerProvider>;
  readonly adapters: ReadonlyArray<ProviderAdapter.ProviderAdapter["Service"]>;
}) => {
  const layerConfig = ServerConfig.layerTest(process.cwd(), {
    prefix: `t3-${options.name}-`,
  }).pipe(Layer.provide(NodeServices.layer));
  const layerDatabase = SqlitePersistence.layerMemory.pipe(Layer.provide(NodeServices.layer));
  const layerSettings = ServerSettings.layerTest(options.settings ?? {});
  const layerAdapters = ProviderAdapterRegistry.layerFromAdapters(options.adapters);
  const layerStores = Layer.mergeAll(
    EventStore.layer,
    ProjectionStore.layer.pipe(Layer.provide(NodeCrypto.layer)),
  ).pipe(Layer.provideMerge(layerDatabase));
  const layerOrchestrator = ProviderReplayHarness.layerWithRegistry(
    {
      name: options.name,
      ...(options.runtimePolicyOverride === undefined
        ? {}
        : { runtimePolicyOverride: options.runtimePolicyOverride }),
    },
    layerAdapters,
    {
      databaseLayer: layerDatabase,
      runEffectWorker: false,
      continuationRequests: Layer.succeed(
        ProviderContinuationRequests.ProviderContinuationRequests,
        { offer: () => Effect.void, take: Effect.never },
      ),
    },
  );
  const layerSecrets = ServerSecretStore.layer.pipe(
    Layer.provideMerge(layerConfig),
    Layer.provide(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)),
  );
  const layerThreadsBase = ThreadManagementService.layer.pipe(
    Layer.provideMerge(CommandReceiptStore.layer.pipe(Layer.provide(layerDatabase))),
    Layer.provideMerge(Layer.merge(layerOrchestrator, layerSettings)),
    Layer.provideMerge(EventSink.layer.pipe(Layer.provide(layerStores))),
    Layer.provideMerge(layerStores),
    Layer.provideMerge(layerSecrets),
    Layer.provide(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)),
  );
  const layerEnv = Layer.succeed(ServerEnvironment.ServerEnvironment, {
    getEnvironmentId: Effect.succeed(envDescriptor.environmentId),
    getDescriptor: Effect.succeed(envDescriptor),
  });
  const layerPeerLinks = PeerMcpClient.layer.pipe(
    Layer.provideMerge(PeerLinks.layer),
    Layer.provide(FetchHttpClient.layer),
  );
  const layerSupport = McpToolkitSupport.layerMcpToolkitSupport.pipe(
    Layer.provideMerge(layerPeerLinks),
    Layer.provideMerge(layerEnv),
    Layer.provideMerge(layerThreadsBase),
    Layer.provideMerge(layerAdapters),
    Layer.provide(FetchHttpClient.layer),
    Layer.provideMerge(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)),
  );
  const layerProviders = ProviderRegistryMock.layer(options.providers ?? []);
  return OrchestratorMcpService.layer.pipe(
    Layer.provide(layerProviders),
    Layer.provide(layerAdapters),
    Layer.provideMerge(layerSupport),
    Layer.fresh,
  );
};

describe("fork: delegate_task with isolation worktree (#2395, #2479)", () => {
  const driver = ProviderDriverKind.make("codex");
  const environment = (name: string, cwd?: string) =>
    layerIsolatedMcpEnvironment({
      name,
      ...(cwd === undefined ? {} : { runtimePolicyOverride: { cwd } }),
      adapters: [makeStubAdapter(codexInstanceId, driver)],
      settings: { providerInstances: { [codexInstanceId]: { driver: "codex", enabled: true } } },
      providers: [providerSnapshot({ instanceId: codexInstanceId, driver, model: "gpt-5.4" })],
    });

  /** A parent thread in `projectId` with a started run, as a delegating agent has. */
  const startParent = (projectId: ProjectId, name: string) =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const threadId = scope.thread!.threadId;
      yield* orchestrator.dispatch({
        type: "thread.create",
        createdBy: "user",
        creationSource: "web",
        commandId: CommandId.make(`${name}-parent:create`),
        threadId,
        projectId,
        title: `${name} parent`,
        modelSelection: { instanceId: codexInstanceId, model: "gpt-5.4" },
        runtimeMode: "approval-required",
        interactionMode: "default",
        branch: null,
        worktreePath: null,
      });
      yield* orchestrator.dispatch({
        type: "message.dispatch",
        createdBy: "user",
        creationSource: "web",
        commandId: CommandId.make(`${name}-parent:start`),
        threadId,
        messageId: MessageId.make(`${name}-parent:message`),
        text: "Delegate work.",
        attachments: [],
        dispatchMode: { type: "start_immediately" },
      });
      return threadId;
    });

  it.effect("a non-git project: refused before any child task or thread is created", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const fileSystem = yield* FileSystem.FileSystem;
        const workspaceRoot = yield* fileSystem.realPath(
          yield* fileSystem.makeTempDirectoryScoped({ prefix: "t3-fork-delegate-nongit-" }),
        );
        yield* Effect.gen(function* () {
          const projects = yield* ProjectService.ProjectService;
          const orchestrator = yield* Orchestrator.OrchestratorV2;
          const threads = yield* ThreadManagementService.ThreadManagementService;
          const service = yield* OrchestratorMcpService.OrchestratorMcpService;
          const projectId = ProjectId.make("project:fork-delegate-nongit");
          yield* projects.create({
            commandId: CommandId.make("project:nongit:create"),
            projectId,
            title: "Notes",
            workspaceRoot,
          });
          const parentThreadId = yield* startParent(projectId, "nongit");
          const result = yield* service
            .delegateTask(scope, {
              task: "Try a worktree.",
              isolation: "worktree",
              mode: "async",
              clientRequestId: "delegate-nongit-worktree-1",
            })
            .pipe(Effect.result);
          assert.isTrue(Result.isFailure(result));
          if (Result.isFailure(result)) {
            assert.equal(result.failure.code, "invalid_request");
            assert.include(result.failure.message.toLowerCase(), "not a git repository");
            assert.include(result.failure.message, '"shared"');
            assert.include(result.failure.message.toLowerCase(), "delegate from a project");
          }
          const parentAfter = yield* orchestrator.getThreadProjection(parentThreadId);
          assert.isEmpty(parentAfter.subagents);
          const snapshot = yield* threads.getShellSnapshot();
          assert.deepEqual(
            snapshot.threads.map((thread) => thread.id),
            [parentThreadId],
          );
        }).pipe(Effect.provide(environment("fork-delegate-nongit", workspaceRoot)));
      }),
    ).pipe(Effect.provide(NodeServices.layer)),
  );

  // launch() turns a Scratch worktree request into a root launch in the child's own folder.
  it.effect("a Scratch parent delegates a worktree child", () =>
    Effect.gen(function* () {
      const managedFolders = yield* ManagedProjectFolders.ManagedProjectFolders;
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const service = yield* OrchestratorMcpService.OrchestratorMcpService;
      const { projectId } = yield* managedFolders.ensureScratchProject;
      const parentThreadId = yield* startParent(projectId, "scratch");
      yield* service.delegateTask(scope, {
        task: "Try a worktree.",
        isolation: "worktree",
        mode: "async",
        clientRequestId: "delegate-scratch-worktree-1",
      });
      const parentAfter = yield* orchestrator.getThreadProjection(parentThreadId);
      assert.lengthOf(parentAfter.subagents, 1);
    }).pipe(Effect.provide(environment("fork-delegate-scratch"))),
  );
});
