/**
 * Fork (model policy, issue 876): when an orchestrator's turn starts with no effort named, its
 * thread gets one visible notice, once until the effort is fixed. Never a repeat per turn or after
 * a restart, again after a fix is undone, none for other threads, and nothing refused or changed.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import { describe, expect, it } from "@effect/vitest";
import { ProjectId, RunId, ThreadId, type TurnItemId } from "@t3tools/contracts/baseSchemas";
import { type ModelSelection } from "@t3tools/contracts/modelSelection";
import {
  type OrchestrationV2DomainEvent,
  type OrchestrationV2Run,
  type OrchestrationV2ThreadShell,
  type OrchestrationV2TurnItem,
} from "@t3tools/contracts/orchestrationV2";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProvider } from "@t3tools/contracts/server";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import * as McpToolAccessTestkit from "../mcp/McpToolAccess.testkit.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import { OPTION_CASE_PROVIDERS } from "./modelPolicyOptions.testkit.ts";
import * as OrchestratorEffortNotice from "./orchestratorEffortNotice.ts";

const WEB = ProjectId.make("project:web");
const ORCH = ThreadId.make("thread:orchestrator");
const PLAIN = ThreadId.make("thread:plain");
const KIRO = ProviderInstanceId.make("kiro");
const NO_EFFORT: ModelSelection = { instanceId: KIRO, model: "kiro-model" };
const HIGH: ModelSelection = {
  instanceId: KIRO,
  model: "kiro-model",
  options: [{ id: "reasoningEffort", value: "high" }],
};
/** A model this catalog lists no effort for, and an instance this machine does not list. */
const NO_EFFORT_TO_PICK: ModelSelection = { instanceId: KIRO, model: "kiro-no-effort" };
const UNLISTED: ModelSelection = {
  instanceId: ProviderInstanceId.make("elsewhere"),
  model: "kiro-model",
};

const shell = (
  id: ThreadId,
  overrides: Partial<OrchestrationV2ThreadShell> = {},
): OrchestrationV2ThreadShell => ({
  ...McpToolAccessTestkit.liveThreadShell(id),
  projectId: WEB,
  modelSelection: NO_EFFORT,
  ...overrides,
});

const run = (
  threadId: ThreadId,
  ordinal: number,
  modelSelection: ModelSelection,
  status: OrchestrationV2Run["status"] = "running",
): OrchestrationV2Run =>
  ({
    id: RunId.make(`run:${threadId}:${ordinal}`),
    threadId,
    ordinal,
    providerInstanceId: modelSelection.instanceId,
    modelSelection,
    status,
    startedAt: status === "queued" ? null : "2026-11-29T12:00:00.000Z",
  }) as unknown as OrchestrationV2Run;

const updated = (value: OrchestrationV2Run) =>
  ({
    type: "run.updated",
    threadId: value.threadId,
    payload: value,
  }) as unknown as OrchestrationV2DomainEvent;

/** One server's store: shells, runs, turn items (kept across a "restart"), and the writes. */
const makeWorld = () => {
  const state = {
    providers: OPTION_CASE_PROVIDERS as ReadonlyArray<ServerProvider>,
    shells: new Map<ThreadId, OrchestrationV2ThreadShell>([
      [ORCH, shell(ORCH)],
      [PLAIN, shell(PLAIN)],
    ]),
  };
  const runs: Array<OrchestrationV2Run> = [];
  const items = new Map<TurnItemId, OrchestrationV2TurnItem>();
  const writes: Array<ReadonlyArray<OrchestrationV2DomainEvent>> = [];
  /** Each read of the thread's turn items, by the run ids it asked for. */
  const itemReads: Array<ReadonlyArray<RunId | null>> = [];
  const layer = (events: Stream.Stream<OrchestrationV2DomainEvent> = Stream.empty) =>
    Layer.mergeAll(
      ServerSettingsService.layerTest({ threadRoles: { orchestrators: { [WEB]: ORCH } } }),
      Layer.mock(ThreadManagement.ThreadManagementService)({
        streamDomainEvents: events,
        getThreadShell: (threadId) => Effect.succeed(state.shells.get(threadId) ?? null),
        getThreadRecords: ((
          threadId: ThreadId,
          fields: ReadonlyArray<string>,
          filter?: {
            readonly turnItemRunIds?: ReadonlyArray<RunId | null>;
            readonly turnItemTypes?: ReadonlyArray<string>;
          },
        ) =>
          Effect.sync(() => {
            if (!fields.includes("turnItems")) {
              return {
                thread: {},
                runs: runs.filter((candidate) => candidate.threadId === threadId),
              };
            }
            itemReads.push(filter?.turnItemRunIds ?? []);
            return {
              thread: {},
              turnItems: [...items.values()].filter(
                (item) =>
                  item.threadId === threadId &&
                  (filter?.turnItemRunIds?.includes(item.runId) ?? true) &&
                  (filter?.turnItemTypes?.includes(item.type) ?? true),
              ),
            };
          })) as never,
        // One read per run is what the notice no longer does.
        getTurnItem: () => Effect.die("read the runs' notices in one getThreadRecords"),
      }),
      Layer.mock(EventSink.EventSinkV2)({
        write: ({ events: written }) =>
          Effect.sync(() => {
            writes.push(written);
            for (const event of written) {
              if (event.type === "turn-item.updated") items.set(event.payload.id, event.payload);
            }
            return [];
          }),
      }),
      Layer.mock(ProviderRegistry.ProviderRegistry)({
        getProviders: Effect.sync(() => state.providers),
      }),
      IdAllocator.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
    );
  /** A run starts on the thread: stored, then its `running` update checked. */
  const start = (
    service: OrchestratorEffortNotice.Service,
    threadId: ThreadId,
    modelSelection: ModelSelection,
  ) => {
    const next = run(
      threadId,
      runs.filter((candidate) => candidate.threadId === threadId).length + 1,
      modelSelection,
    );
    runs.push(next);
    return service.check(updated(next));
  };
  const notices = () =>
    writes.flat().flatMap((event) => (event.type === "turn-item.updated" ? [event.payload] : []));
  return { state, runs, items, writes, itemReads, layer, start, notices };
};

const service = (world: ReturnType<typeof makeWorld>) =>
  OrchestratorEffortNotice.make().pipe(Effect.provide(world.layer()));

describe("OrchestratorEffortNotice.check", () => {
  it.effect("an orchestrator's turn with no effort gets one notice, not one per turn", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      const notice = yield* service(world);
      expect(yield* world.start(notice, ORCH, NO_EFFORT)).toBe("noticed");
      const [item] = world.notices();
      expect(item).toMatchObject({
        type: "system_notice",
        level: "warning",
        threadId: ORCH,
        runId: world.runs[0]!.id,
        status: "completed",
      });
      expect(item?.type === "system_notice" && item.message).toContain("no effort set");
      expect(item?.type === "system_notice" && item.message).toContain("model picker");
      // The same run's later updates (waiting, running again) and the next turns: nothing more.
      expect(yield* notice.check(updated(world.runs[0]!))).toBe("seen");
      expect(yield* world.start(notice, ORCH, NO_EFFORT)).toBe("told");
      expect(yield* world.start(notice, ORCH, NO_EFFORT)).toBe("told");
      expect(world.notices()).toHaveLength(1);
      // Only the notice is written: the thread's settings and runs are left as they are.
      expect(world.writes.flat().map((event) => event.type)).toEqual(["turn-item.updated"]);
      expect(world.state.shells.get(ORCH)?.modelSelection).toEqual(NO_EFFORT);
    }),
  );

  it.effect("a fix that is undone later gets a new notice", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      const notice = yield* service(world);
      expect(yield* world.start(notice, ORCH, NO_EFFORT)).toBe("noticed");
      expect(yield* world.start(notice, ORCH, HIGH)).toBe("noProblem");
      expect(yield* world.start(notice, ORCH, NO_EFFORT)).toBe("noticed");
      expect(world.notices().map((item) => item.runId)).toEqual([
        world.runs[0]!.id,
        world.runs[2]!.id,
      ]);
    }),
  );

  it.effect("a turn that cannot name an effort does not end the streak", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      const notice = yield* service(world);
      expect(yield* world.start(notice, ORCH, NO_EFFORT)).toBe("noticed");
      expect(yield* world.start(notice, ORCH, NO_EFFORT_TO_PICK)).toBe("noProblem");
      expect(yield* world.start(notice, ORCH, UNLISTED)).toBe("noProblem");
      // Back on the first model, still unset: told already.
      expect(yield* world.start(notice, ORCH, NO_EFFORT)).toBe("told");
      expect(world.notices()).toHaveLength(1);
    }),
  );

  it.effect("finds the notice of a long streak in one read", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      const notice = yield* service(world);
      expect(yield* world.start(notice, ORCH, HIGH)).toBe("noProblem");
      expect(yield* world.start(notice, ORCH, NO_EFFORT)).toBe("noticed");
      for (let turn = 0; turn < 10; turn++) {
        expect(yield* world.start(notice, ORCH, NO_EFFORT)).toBe("told");
      }
      expect(world.notices()).toHaveLength(1);
      // The last turn read once, for every run of the streak (not the run that named an effort).
      expect(world.itemReads.at(-1)).toHaveLength(12 - 1);
      expect(world.itemReads.at(-1)).not.toContain(world.runs[0]!.id);
      expect(world.itemReads).toHaveLength(1 + 10);
    }),
  );

  it.effect("after a restart, a thread already told is not told again", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      expect(yield* world.start(yield* service(world), ORCH, NO_EFFORT)).toBe("noticed");
      // A new server on the same store: the notice it wrote is read back, not remembered.
      const restarted = yield* service(world);
      expect(yield* restarted.check(updated(world.runs[0]!))).toBe("told");
      expect(yield* world.start(restarted, ORCH, NO_EFFORT)).toBe("told");
      expect(world.notices()).toHaveLength(1);
    }),
  );

  it.effect("a catalog not loaded yet at turn start tells at the next turn instead", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      const notice = yield* service(world);
      world.state.providers = [];
      expect(yield* world.start(notice, ORCH, NO_EFFORT)).toBe("noProblem");
      world.state.providers = OPTION_CASE_PROVIDERS;
      expect(yield* world.start(notice, ORCH, NO_EFFORT)).toBe("noticed");
      expect(world.notices().map((item) => item.runId)).toEqual([world.runs[1]!.id]);
    }),
  );

  it.effect("leaves every other thread and turn alone", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      const notice = yield* service(world);
      // Not an orchestrator, and an orchestrator that names its effort.
      expect(yield* world.start(notice, PLAIN, NO_EFFORT)).toBe("notOrchestrator");
      expect(yield* world.start(notice, ORCH, HIGH)).toBe("noProblem");
      // A run that has not started, and an event that is not a run's.
      expect(yield* notice.check(updated(run(ORCH, 9, NO_EFFORT, "queued")))).toBe("ignored");
      expect(
        yield* notice.check({
          type: "thread.created",
          threadId: ORCH,
          payload: {},
        } as unknown as OrchestrationV2DomainEvent),
      ).toBe("ignored");
      // An orchestrator pointer whose thread is archived holds no role now.
      world.state.shells.set(
        ORCH,
        shell(ORCH, { archivedAt: DateTime.makeUnsafe("2026-11-29T12:00:00.000Z") }),
      );
      expect(yield* world.start(notice, ORCH, NO_EFFORT)).toBe("notOrchestrator");
      expect(world.notices()).toEqual([]);
    }),
  );

  it.effect("its worker reads run starts from the domain events", () =>
    Effect.gen(function* () {
      const world = makeWorld();
      const first = run(ORCH, 1, NO_EFFORT);
      world.runs.push(first);
      yield* Effect.scoped(
        OrchestratorEffortNotice.make().pipe(
          Effect.flatMap((notice) => notice.start()),
          Effect.provide(world.layer(Stream.make(updated(first), updated(first)))),
          Effect.andThen(Effect.repeat(Effect.yieldNow, { times: 20 })),
        ),
      );
      expect(world.notices().map((item) => item.runId)).toEqual([first.id]);
    }),
  );
});
