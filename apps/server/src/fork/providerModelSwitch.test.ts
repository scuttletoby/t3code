/**
 * Fork: a model a provider moved a thread to by itself, through the real ingestor and store
 * (`providerModelSwitch.ts`). An ACP agent that keeps its own model reports it this way.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, it } from "@effect/vitest";
import { ProjectId, ProviderSessionId, RunId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type ModelSelection } from "@t3tools/contracts/modelSelection";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProvider } from "@t3tools/contracts/server";
import { type ModelPolicy } from "@t3tools/contracts/settings";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as ServerConfig from "../config.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as EventStore from "../orchestration-v2/EventStore.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProviderEventIngestor from "../orchestration-v2/ProviderEventIngestor.ts";
import * as ThreadCommandExecutor from "../orchestration-v2/ThreadCommandExecutor.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ProviderInstanceRegistry from "../provider/ProviderInstanceRegistry.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as GitVcsDriver from "../vcs/GitVcsDriver.ts";

const threadId = ThreadId.make("thread:model-switch");
const instanceId = ProviderInstanceId.make("antigravity");
const driver = ProviderDriverKind.make("antigravity");
const EFFORT = "thought_level";

/** The agent's list: both models have its effort control, only the picked one has a speed option. */
const listed = (slug: string, more: ReadonlyArray<string>) => ({
  slug,
  name: slug,
  isCustom: false,
  capabilities: {
    optionDescriptors: [
      { id: EFFORT, label: EFFORT, type: "select", role: "reasoning", options: [] },
      ...more.map((id) => ({ id, label: id, type: "select", options: [] })),
    ],
  },
});
const provider = {
  instanceId,
  driver,
  models: [listed("picked", ["speed"]), listed("kept", [])],
} as unknown as ServerProvider;

const PICK = {
  instanceId,
  model: "picked",
  options: [
    { id: EFFORT, value: "high" },
    { id: "speed", value: "fast" },
  ],
} satisfies ModelSelection;

const row = (model: string) => ({ driver, model, efforts: ["high"] as const });

/** The empty registry with this one instance's model list. */
const layerRegistry = Layer.effect(
  ProviderInstanceRegistry.ProviderInstanceRegistry,
  Effect.map(ProviderInstanceRegistry.ProviderInstanceRegistry, (empty) =>
    ProviderInstanceRegistry.ProviderInstanceRegistry.of({
      ...empty,
      getInstance: () =>
        Effect.succeed({ snapshot: { getSnapshot: Effect.succeed(provider) } } as never),
    }),
  ),
).pipe(Layer.provide(ProviderInstanceRegistry.layerEmpty));

const layer = (modelPolicy: ModelPolicy) => {
  const database = SqlitePersistence.layerMemory;
  const stores = Layer.merge(
    EventStore.layer,
    ProjectionStore.layer.pipe(Layer.provide(NodeCrypto.layer)),
  ).pipe(Layer.provide(database));
  const platform = Layer.mergeAll(NodeServices.layer, NodeCrypto.layer);
  return ProviderEventIngestor.layer.pipe(
    Layer.provideMerge(
      Layer.mergeAll(
        stores,
        EventSink.layer.pipe(Layer.provide(Layer.mergeAll(stores, database))),
        IdAllocator.layer,
        ThreadCommandExecutor.layer,
        ServerSettings.layerTest({ modelPolicy }),
        layerRegistry,
        GitVcsDriver.layer.pipe(
          Layer.provide(ServerConfig.layerTest(process.cwd(), { prefix: "model-switch-" })),
        ),
      ).pipe(Layer.provideMerge(platform)),
    ),
  );
};

/** A thread on `PICK` whose agent reports it ran "kept", twice (a replay); the thread and its rows after. */
const switchedBy = Effect.gen(function* () {
  const now = yield* DateTime.now;
  const ids = yield* IdAllocator.IdAllocatorV2;
  yield* (yield* EventSink.EventSinkV2).write({
    events: [
      {
        id: yield* ids.allocate.event({ threadId }),
        type: "thread.created",
        threadId,
        occurredAt: now,
        payload: {
          createdBy: "user",
          creationSource: "web",
          id: threadId,
          projectId: ProjectId.make("project:model-switch"),
          title: "Switch",
          providerInstanceId: instanceId,
          modelSelection: PICK,
          runtimeMode: "full-access",
          interactionMode: "default",
          branch: null,
          worktreePath: null,
          branchPullRequest: null,
          activeOrderKey: null,
          activeProviderThreadId: null,
          lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: threadId },
          forkedFrom: null,
          createdAt: now,
          updatedAt: now,
          archivedAt: null,
          settledOverride: null,
          settledAt: null,
          lastVisitedAt: null,
          deletedAt: null,
        },
      },
    ],
  });
  const ingestor = yield* ProviderEventIngestor.ProviderEventIngestorV2;
  for (let read = 0; read < 2; read++) {
    yield* ingestor.ingestNormalized({
      providerSessionId: ProviderSessionId.make("provider-session:model-switch"),
      providerInstanceId: instanceId,
      threadId,
      runId: RunId.make("run:model-switch"),
      event: {
        type: "thread_model_selection.updated",
        driver,
        threadId,
        instanceId,
        modelChange: { from: "picked", to: "kept" },
        changes: [],
      },
    });
  }
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const { thread, turnItems } = yield* projections.getThreadRecords(threadId, ["turnItems"]);
  return { selection: thread.modelSelection, items: turnItems };
});

describe("a model the provider moved the thread to", () => {
  it.effect("is not saved when the policy refuses it, and the thread says so once", () =>
    Effect.gen(function* () {
      const { selection, items } = yield* switchedBy;
      assert.deepEqual(selection, PICK);
      assert.equal(items.length, 1);
      const [item] = items;
      assert(item?.type === "error");
      assert.equal(item.failure.code, "model_switch_refused");
      assert.include(item.failure.message, "kept (antigravity) is in no row");
      assert.include(item.failure.message, "The thread keeps picked");
    }).pipe(Effect.provide(layer({ mode: "enforce", allow: [row("picked")] }))),
  );

  it.effect.each([
    // The speed option is not in the new model's list: it was the old pick's, so it refuses nothing.
    { name: "allows it", policy: { mode: "enforce", allow: [row("kept")] } as ModelPolicy },
    { name: "is off", policy: { mode: "off", allow: [] } as ModelPolicy },
  ])("is saved when the policy $name", ({ policy }) =>
    Effect.gen(function* () {
      const { selection, items } = yield* switchedBy;
      assert.equal(selection.model, "kept");
      assert.deepEqual(items, []);
    }).pipe(Effect.provide(layer(policy))),
  );
});
