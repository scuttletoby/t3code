/**
 * Fork (issue 881), through upstream's orchestrator: two tasks stop on one account's limit while a
 * third runs. Both wake the parent, on or off; on, the first result carries the account's report
 * and the second a one-line reference to it.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as FetchHttpClient from "effect/http/FetchHttpClient";
import { assert, describe, it } from "@effect/vitest";
import {
  CommandId,
  EventId,
  MessageId,
  NodeId,
  ProjectId,
  RunId,
  ThreadId,
  TurnItemId,
} from "@t3tools/contracts/baseSchemas";
import { type ModelSelection } from "@t3tools/contracts/modelSelection";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as McpProviderSessions from "@t3tools/provider-core/server/McpProviderSessions";
import type { ProviderInstance } from "@t3tools/provider-core/server/driver";
import type * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import * as CheckpointStore from "../checkpointing/CheckpointStore.ts";
import * as HostResources from "../resourceTelemetry/HostResources.ts";
import * as ServerConfig from "../config.ts";
import * as McpSessionRegistryTestkit from "../mcp/McpSessionRegistry.testkit.ts";
import { CodexProviderCapabilities } from "../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import * as EffectOutbox from "../orchestration-v2/EffectOutbox.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProviderTurnStartServiceTestkit from "../../testkit/ProviderTurnStartFixtures.ts";
import * as RuntimeLayer from "../orchestration-v2/runtimeLayer.ts";
import * as ThreadCommandExecutor from "../orchestration-v2/ThreadCommandExecutor.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ProjectEnrichmentService from "../project/ProjectEnrichmentService.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as ModelManifest from "../provider/ModelManifest.ts";
import * as ProviderInstanceRegistry from "../provider/ProviderInstanceRegistry.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as SourceControlProviderRegistry from "../sourceControl/SourceControlProviderRegistry.ts";
import * as VcsDriverRegistry from "../vcs/VcsDriverRegistry.ts";
import * as VcsProcess from "../vcs/VcsProcess.ts";
import * as WorkspacePaths from "../workspace/WorkspacePaths.ts";

const modelSelection = {
  instanceId: ProviderInstanceId.make("codex"),
  model: "gpt-5.4",
} satisfies ModelSelection;
const driver = ProviderDriverKind.make("codex");

const layerPlatformTest = Layer.merge(
  Layer.mergeAll(NodeServices.layer, NodeCrypto.layer),
  Layer.mock(SourceControlProviderRegistry.SourceControlProviderRegistry)({
    resolveLink: () => Effect.die("unused title link"),
  }),
);

const layerServerConfig = ServerConfig.layerTest(process.cwd(), {
  prefix: "t3-fork-limit-report-orchestrator-",
});

const layerCheckpointStoreTest = CheckpointStore.layer.pipe(
  Layer.provide(
    VcsDriverRegistry.layer.pipe(
      Layer.provide(VcsProcess.layer),
      Layer.provide(layerServerConfig),
      Layer.provide(layerPlatformTest),
    ),
  ),
);

const orchestrationAdapter = {
  instanceId: modelSelection.instanceId,
  driver,
  getCapabilities: () => Effect.succeed(CodexProviderCapabilities),
  planSelectionTransition: () => Effect.succeed({ type: "apply_on_next_turn" }),
  openSession: () => Effect.die("sessions are not used by limit report tests"),
} as ProviderAdapter.ProviderAdapter["Service"];
const providerInstance = {
  instanceId: modelSelection.instanceId,
  driverKind: driver,
  continuationIdentity: { driverKind: driver, continuationKey: "codex:test" },
  displayName: "Codex test",
  enabled: true,
  snapshot: { getSnapshot: Effect.succeed({}) } as unknown as ProviderInstance["snapshot"],
  orchestrationAdapter,
  textGeneration: {} as ProviderInstance["textGeneration"],
} satisfies ProviderInstance;

const layerTestProviderInstanceRegistry = Layer.merge(
  ModelManifest.layerTest,
  Layer.succeed(ProviderInstanceRegistry.ProviderInstanceRegistry, {
    getInstance: (instanceId) =>
      Effect.succeed(instanceId === providerInstance.instanceId ? providerInstance : undefined),
    listInstances: Effect.succeed([providerInstance]),
    listUnavailable: Effect.succeed([]),
    streamChanges: Stream.empty,
    subscribeChanges: Effect.never,
  }),
);

const layerOf = (limitReportOnce: boolean) =>
  Layer.mergeAll(
    RuntimeLayer.layer,
    RuntimeLayer.layerEventSink,
    ThreadCommandExecutor.layer,
    EffectOutbox.layer,
  ).pipe(
    Layer.provideMerge(RuntimeLayer.layerProjectService),
    Layer.provide(
      Layer.mock(WorkspacePaths.WorkspacePaths)({
        normalizeWorkspaceRoot: (workspaceRoot) => Effect.succeed(workspaceRoot),
      }),
    ),
    Layer.provide(ProviderTurnStartServiceTestkit.layer),
    Layer.provide(Layer.mock(HostResources.HostResources)({})),
    Layer.provide(FetchHttpClient.layer),
    Layer.provide(
      Layer.succeed(ProjectEnrichmentService.ProjectEnrichmentService, {
        peek: () =>
          Effect.succeed({
            repositoryIdentity: null,
            faviconPath: null,
            repositoryIdentityResolved: false,
          }),
        request: () => Effect.void,
        readRepositoryIdentity: () => Effect.succeed(null),
        getAvailable: () =>
          Effect.succeed({
            repositoryIdentity: null,
            faviconPath: null,
            repositoryIdentityResolved: false,
          }),
        invalidate: () => Effect.void,
        refreshRepositoryIdentity: () => Effect.void,
        subscribeChanges: Effect.never,
      }),
    ),
    Layer.provide(McpSessionRegistryTestkit.layer),
    Layer.provide(McpProviderSessions.layer),
    Layer.provide(SqlitePersistence.layerMemory),
    Layer.provide(layerCheckpointStoreTest),
    Layer.provide(layerServerConfig),
    Layer.provide(ServerSettings.layerTest({ limitReportOnce })),
    Layer.provide(layerTestProviderInstanceRegistry),
    Layer.provide(layerPlatformTest),
  );

const parentThreadId = ThreadId.make("thread:limit-report-parent");
const parentRunId = RunId.make("run:limit-report-parent");
const projectId = ProjectId.make("project:limit-report");

/** A parent whose turn is still running, so wakes wait for its end and gather the tasks. */
const seedParent = Effect.gen(function* () {
  const projects = yield* ProjectService.ProjectService;
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const eventSink = yield* EventSink.EventSinkV2;
  const now = yield* DateTime.now;
  yield* projects.create({
    commandId: CommandId.make("command:limit-report-project"),
    projectId,
    title: "Limit report",
    workspaceRoot: "/workspace/limit-report",
  });
  yield* orchestrator.dispatch({
    type: "thread.create",
    createdBy: "user",
    creationSource: "web",
    commandId: CommandId.make("command:limit-report-parent"),
    threadId: parentThreadId,
    projectId,
    title: "Limit report parent",
    modelSelection,
    runtimeMode: "full-access",
    interactionMode: "default",
    branch: null,
    worktreePath: null,
  });
  yield* eventSink.write({
    commandId: CommandId.make("command:limit-report-parent-run"),
    events: [
      {
        id: EventId.make("event:limit-report-parent-run"),
        type: "run.updated",
        threadId: parentThreadId,
        runId: parentRunId,
        providerInstanceId: modelSelection.instanceId,
        occurredAt: now,
        payload: {
          id: parentRunId,
          threadId: parentThreadId,
          ordinal: 1,
          providerInstanceId: modelSelection.instanceId,
          modelSelection,
          providerThreadId: null,
          userMessageId: MessageId.make("message:limit-report-parent"),
          rootNodeId: null,
          activeAttemptId: null,
          status: "running",
          requestedAt: now,
          startedAt: now,
          completedAt: null,
          checkpointId: null,
          contextHandoffId: null,
          delegatedCompletion: { disposition: "open", nextGeneration: 1, delivery: null },
        },
      },
    ],
  });
});

/** A running task whose child's run then fails on the account's usage limit (unless it keeps running). */
const seedLimitedChild = (
  name: string,
  stops = true,
  completionWake: "always" | "settled_only" = "always",
) =>
  Effect.gen(function* () {
    const eventSink = yield* EventSink.EventSinkV2;
    const now = yield* DateTime.now;
    const taskId = NodeId.make(`node:${name}`);
    const childThreadId = ThreadId.make(`thread:${name}`);
    const childRunId = RunId.make(`run:${name}:1`);
    yield* eventSink.write({
      commandId: CommandId.make(`command:seed-child:${name}`),
      events: [
        {
          id: EventId.make(`event:${name}:thread`),
          type: "thread.created",
          threadId: childThreadId,
          occurredAt: now,
          payload: {
            createdBy: "agent",
            creationSource: "server",
            id: childThreadId,
            projectId,
            title: name,
            providerInstanceId: modelSelection.instanceId,
            modelSelection,
            runtimeMode: "full-access",
            interactionMode: "default",
            branch: null,
            worktreePath: null,
            activeProviderThreadId: null,
            lineage: {
              parentThreadId,
              relationshipToParent: "subagent",
              rootThreadId: parentThreadId,
            },
            forkedFrom: { type: "node", nodeId: taskId },
            createdAt: now,
            updatedAt: now,
            archivedAt: null,
            settledOverride: null,
            settledAt: null,
            lastVisitedAt: null,
            deletedAt: null,
          },
        },
        {
          id: EventId.make(`event:${name}:task`),
          type: "subagent.updated",
          threadId: parentThreadId,
          runId: parentRunId,
          nodeId: taskId,
          driver,
          providerInstanceId: modelSelection.instanceId,
          occurredAt: now,
          payload: {
            id: taskId,
            threadId: parentThreadId,
            runId: parentRunId,
            parentNodeId: NodeId.make("node:limit-report-parent"),
            origin: "app_owned",
            createdBy: "agent",
            driver,
            providerInstanceId: modelSelection.instanceId,
            providerThreadId: null,
            childThreadId,
            nativeTaskRef: null,
            prompt: `Run ${name}.`,
            title: null,
            model: null,
            completionWake,
            status: "running",
            result: null,
            startedAt: now,
            completedAt: null,
            updatedAt: now,
          },
        },
      ],
    });
    if (!stops) return taskId;
    yield* eventSink.write({
      commandId: CommandId.make(`command:stop-child:${name}`),
      events: [
        {
          id: EventId.make(`event:${name}:run`),
          type: "run.updated",
          threadId: childThreadId,
          runId: childRunId,
          providerInstanceId: modelSelection.instanceId,
          occurredAt: now,
          payload: {
            id: childRunId,
            threadId: childThreadId,
            ordinal: 1,
            providerInstanceId: modelSelection.instanceId,
            modelSelection,
            providerThreadId: null,
            userMessageId: MessageId.make(`message:${name}`),
            rootNodeId: null,
            activeAttemptId: null,
            status: "failed",
            requestedAt: now,
            startedAt: now,
            completedAt: now,
            checkpointId: null,
            contextHandoffId: null,
          },
        },
        {
          id: EventId.make(`event:${name}:error`),
          type: "turn-item.updated",
          threadId: childThreadId,
          occurredAt: now,
          payload: {
            id: TurnItemId.make(`turn-item:${name}:error`),
            type: "error",
            threadId: childThreadId,
            runId: childRunId,
            nodeId: null,
            providerThreadId: null,
            providerTurnId: null,
            nativeItemRef: null,
            parentItemId: null,
            ordinal: 1,
            status: "failed",
            title: "Usage limit reached",
            startedAt: now,
            completedAt: now,
            updatedAt: now,
            failure: {
              class: "usage_limit",
              message: "Plan limit reached.",
              code: "usageLimitExceeded",
              retryable: null,
              resetAt: DateTime.formatIso(DateTime.add(now, { hours: 5 })),
            },
          },
        },
      ],
    });
    return taskId;
  });

/** Both tasks stop (a third may still run, waking the parent at its end or not); upstream's
 * recovery records each result under the parent's lock, in turn. */
const twoTasksStop = (keeper?: "always" | "settled_only") =>
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    yield* seedParent;
    if (keeper) yield* seedLimitedChild("limit-report-keeper", false, keeper);
    const first = yield* seedLimitedChild("limit-report-child-a");
    const second = yield* seedLimitedChild("limit-report-child-b");
    yield* orchestrator.recoverDelegatedTasks;
    const parent = yield* orchestrator.getThreadProjection(parentThreadId);
    const states = [first, second].map(
      (id) => parent.subagents.find((task) => task.id === id)?.completionDelivery?.state,
    );
    const tasks = [first, second].map((id) => parent.subagents.find((task) => task.id === id));
    const delivery = parent.runs.find((run) => run.id === parentRunId)?.delegatedCompletion
      ?.delivery;
    return { states, tasks, waking: delivery?.taskIds ?? [] };
  });

const upstreamResult = (result: string | null | undefined) =>
  assert.isTrue(result?.startsWith("Plan limit reached.") && !result.includes("Limit report:"));

describe("limit report through upstream's delegated completion delivery", () => {
  it.layer(layerOf(true))("limitReportOnce on", (it) => {
    // Another task still runs (it may itself be stuck behind the limit, or being cancelled): no
    // stop waits for it, and none is stored delivered on the promise of a later wake.
    it.effect("every limit stop wakes the parent; only the first says the account's report", () =>
      Effect.gen(function* () {
        const { states, tasks, waking } = yield* twoTasksStop("always");
        for (const task of tasks) assert.equal(task?.status, "failed");
        assert.deepEqual(states, ["claimed", "claimed"]);
        assert.deepEqual(waking.toSorted(), tasks.map((task) => task!.id).toSorted());
        // Recovery records them in turn: whichever came first carries the report.
        const results = tasks.map((task) => task!.result ?? "");
        const told = results.findIndex((result) => result.includes("Limit report: account "));
        assert.isAtLeast(told, 0);
        assert.isTrue(results[told]!.startsWith("Plan limit reached.\n\nLimit report: account "));
        const other = results[1 - told]!;
        assert.isTrue(other.startsWith("Limit report: stopped on account "));
        assert.include(other, `(reported with task ${tasks[told]!.id}).`);
      }),
    );
  });

  it.layer(layerOf(false))("limitReportOnce off", (it) => {
    it.effect("wakes the parent with both stops and their results, as upstream", () =>
      Effect.gen(function* () {
        const { states, tasks, waking } = yield* twoTasksStop("always");
        assert.deepEqual(states, ["claimed", "claimed"]);
        assert.deepEqual(waking.toSorted(), tasks.map((task) => task!.id).toSorted());
        for (const task of tasks) upstreamResult(task?.result);
      }),
    );
  });
});
