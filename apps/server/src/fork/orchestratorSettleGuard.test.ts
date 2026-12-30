/**
 * Fork: an agent's tool may not settle or archive a thread that holds the orchestrator role
 * or has open children; the owner's client may (`orchestratorSettleGuard.ts`, through the backstop).
 * And a settle no person sent waits for the agent's own background command (`ownCommandSettleHold.ts`);
 * one that is lost all the same is told once (`lostBackgroundRuns.ts`).
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import { assert, describe, it } from "@effect/vitest";
import {
  CommandId,
  EnvironmentId,
  EventId,
  MessageId,
  NodeId,
  ProjectId,
  ProviderSessionId,
  ProviderThreadId,
  RunId,
  ThreadId,
  TurnItemId,
} from "@t3tools/contracts/baseSchemas";
import {
  type OrchestrationV2PendingBackgroundTask,
  type OrchestrationV2ProviderSession,
  type OrchestrationV2ProviderThread,
  type OrchestrationV2Run,
  type OrchestrationV2ServerCommand,
  type OrchestrationV2TurnItem,
} from "@t3tools/contracts/orchestrationV2";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import type * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as Cause from "effect/Cause";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Option from "effect/Option";
import * as Predicate from "effect/Predicate";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";

import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as ProviderReplayHarness from "../../testkit/ProviderReplayHarness.ts";
import { CodexProviderCapabilities } from "../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ProviderRuntimeRecovery from "../orchestration-v2/ProviderRuntimeRecoveryService.ts";
import * as ProviderSessionManager from "../orchestration-v2/ProviderSessionManager.ts";
import * as ThreadManagementService from "../orchestration-v2/ThreadManagementService.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as AssistantKeeper from "./assistantKeeper.ts";
import * as LostBackgroundRuns from "./lostBackgroundRuns.ts";
import * as ModelPolicyBackstop from "./modelPolicyBackstop.ts";
import { orchestratorSettleProblem, type SettleTarget } from "./orchestratorSettleGuard.ts";

const ORCH = ThreadId.make("thread:orchestrator");
const SUB = ThreadId.make("thread:sub-orchestrator");
const GARDENER = ThreadId.make("thread:gardener");
const PLAIN = ThreadId.make("thread:plain");
const PROJECT = ProjectId.make("project:a");
const ROLES = {
  assistant: null,
  orchestrators: { [PROJECT]: ORCH },
  subOrchestrators: { [SUB]: ORCH },
  gardeners: { [GARDENER]: ORCH },
};

const command = (type: "thread.settle" | "thread.archive", threadId: ThreadId) =>
  ({
    type,
    commandId: CommandId.make(`command:${type}`),
    threadId,
  }) as OrchestrationV2ServerCommand;

type Status = SettleTarget["subagents"][number]["status"];
const child = (status: Status, origin: "app_owned" | "provider_native" = "app_owned") => ({
  id: NodeId.make(`node:${status}`),
  origin,
  status,
  title: `child ${status}`,
  childThreadId: ThreadId.make(`thread:child-${status}`),
});
const target = (
  options: {
    readonly settled?: boolean;
    readonly archived?: boolean;
    readonly subagents?: SettleTarget["subagents"];
  } = {},
): SettleTarget => ({
  thread: {
    settledOverride: options.settled ? "settled" : null,
    archivedAt: options.archived ? ({} as never) : null,
  },
  subagents: options.subagents ?? [],
});

describe("orchestratorSettleProblem (#870)", () => {
  it("refuses settling or archiving the orchestrator, a sub-orchestrator or the gardener", () => {
    for (const type of ["thread.settle", "thread.archive"] as const) {
      for (const threadId of [ORCH, SUB, GARDENER]) {
        const problem = orchestratorSettleProblem(command(type, threadId), ROLES, target());
        assert.include(problem ?? "", "orchestrator");
        assert.include(problem ?? "", "owner");
      }
    }
  });

  it("a thread with no role and no children passes", () => {
    assert.isUndefined(orchestratorSettleProblem(command("thread.settle", PLAIN), ROLES, target()));
    assert.isUndefined(
      orchestratorSettleProblem(command("thread.archive", PLAIN), ROLES, target()),
    );
  });

  it("refuses a thread with an open child, naming it", () => {
    for (const status of ["pending", "running", "waiting", "idle"] as const) {
      const problem = orchestratorSettleProblem(
        command("thread.settle", PLAIN),
        ROLES,
        target({ subagents: [child("completed"), child(status)] }),
      );
      assert.include(problem ?? "", `child ${status}`, status);
    }
  });

  it("a thread whose children all finished passes; a provider's own subagent is no child", () => {
    assert.isUndefined(
      orchestratorSettleProblem(
        command("thread.archive", PLAIN),
        ROLES,
        target({
          subagents: [
            child("completed"),
            child("failed"),
            child("cancelled"),
            child("interrupted"),
            child("running", "provider_native"),
          ],
        }),
      ),
    );
  });

  it("an orchestrator already settled: settling it again changes nothing and passes", () => {
    assert.isUndefined(
      orchestratorSettleProblem(command("thread.settle", ORCH), ROLES, target({ settled: true })),
    );
    assert.isDefined(
      orchestratorSettleProblem(command("thread.archive", ORCH), ROLES, target({ settled: true })),
    );
    assert.isUndefined(
      orchestratorSettleProblem(command("thread.archive", ORCH), ROLES, target({ archived: true })),
    );
  });

  it("other commands are not judged", () => {
    const pin = { ...command("thread.settle", ORCH), type: "thread.pin" } as never;
    assert.isUndefined(orchestratorSettleProblem(pin, ROLES, target()));
  });
});

const agentScope: McpInvocationContext.McpInvocationScope = {
  environmentId: EnvironmentId.make("environment-here"),
  requestNamespace: "settle-guard",
  issuedAt: 0,
  capabilities: new Set(["orchestration" as const]),
  thread: {
    threadId: ORCH,
    providerSessionId: "session",
    providerInstanceId: ProviderInstanceId.make("claudeAgent"),
  },
  client: undefined,
};

/** The backstop on one command: `undefined` when it passes, else the refusal's text. */
const run = (
  cmd: OrchestrationV2ServerCommand,
  records: SettleTarget,
  scope: McpInvocationContext.McpInvocationScope | undefined,
) =>
  Effect.gen(function* () {
    const settings = yield* ServerSettings.ServerSettingsService;
    const orchestrator = { getThreadRecords: () => Effect.succeed(records as never) };
    const checked = ModelPolicyBackstop.check(
      cmd,
      orchestrator,
      { getByCommandId: () => Effect.succeedNone },
      settings,
    );
    return yield* (
      scope === undefined
        ? checked
        : Effect.provideService(checked, McpInvocationContext.McpInvocationContext, scope)
    ).pipe(
      Effect.as(undefined),
      Effect.catchTags({
        OrchestratorCommandRejectedError: (error) => Effect.succeed(String(error.cause)),
      }),
    );
  }).pipe(Effect.provide(ServerSettings.layerTest({ threadRoles: ROLES } as never)));

describe("the backstop refuses an agent's settle of the orchestrator (#870)", () => {
  it.effect(
    "an agent's tool is refused; the owner's client and the server's own work are not",
    () =>
      Effect.gen(function* () {
        const settle = command("thread.settle", ORCH);
        assert.include((yield* run(settle, target(), agentScope)) ?? "", "orchestrator");
        assert.isUndefined(yield* run(settle, target(), undefined));
        const owner = {
          ...agentScope,
          thread: undefined,
          client: { sessionId: "s", label: "Owner", access: "full-access" as const },
        };
        assert.isUndefined(yield* run(settle, target(), owner));
      }),
  );

  it.effect(
    "an agent's archive of a thread with an open child is refused, finished children pass",
    () =>
      Effect.gen(function* () {
        const archive = command("thread.archive", PLAIN);
        assert.include(
          (yield* run(archive, target({ subagents: [child("running")] }), agentScope)) ?? "",
          "child running",
        );
        assert.isUndefined(
          yield* run(archive, target({ subagents: [child("completed")] }), agentScope),
        );
      }),
  );
});

/**
 * Settles the orchestrator's own thread mid-turn with only `scope` around the call, and waits for
 * the settle upstream forks to the turn's end: "dispatched", or the refusal it logged.
 */
const settleOwnThreadMidTurn = (scope: McpInvocationContext.McpInvocationScope) => {
  const ended = Deferred.makeUnsafe<string>();
  const run = { id: "run:1", status: "completed", ordinal: 1, userMessageId: "message:1" };
  const records = {
    thread: {
      id: ORCH,
      projectId: PROJECT,
      settledOverride: null,
      archivedAt: null,
      deletedAt: null,
    },
    subagents: [],
    runs: [run],
    turnItems: [],
    messages: [],
  };
  const layer = ThreadManagementService.layer.pipe(
    Layer.provide(Layer.mock(ProviderSessionManager.ProviderSessionManagerV2)({})),
    Layer.provide(
      Layer.mock(Orchestrator.OrchestratorV2)({
        getThreadShell: () =>
          Effect.succeed({ id: ORCH, projectId: PROJECT, activeRunId: run.id } as never),
        getThreadRecords: () => Effect.succeed(records as never),
        getThreadEventSequence: () => Effect.succeed(1),
        restartContinuationPending: () => Effect.succeed(false),
        streamStoredEventsFrom: () => Stream.empty,
        dispatch: (cmd) =>
          Effect.sync(() => {
            if (cmd.type === "thread.settle")
              Deferred.doneUnsafe(ended, Effect.succeed("dispatched"));
            return { sequence: 2, storedEvents: [] } as never;
          }),
        // Upstream's settle after a run goes here, not through dispatch.
        closeThreadIfUnchanged: () =>
          Effect.sync(() => {
            Deferred.doneUnsafe(ended, Effect.succeed("dispatched"));
            return "applied" as const;
          }),
      }),
    ),
    Layer.provide(ServerSettings.layerTest({ threadRoles: ROLES } as never)),
    Layer.provideMerge(
      CommandReceiptStore.layer.pipe(Layer.provide(SqlitePersistence.layerMemory)),
    ),
  );
  const refusals = Logger.make(({ cause }) => {
    const error = Option.getOrUndefined(Cause.findErrorOption(cause));
    if (
      Predicate.isTagged(error, "OrchestratorCommandRejectedError") &&
      Predicate.hasProperty(error, "cause")
    ) {
      Deferred.doneUnsafe(ended, Effect.succeed(String(error.cause)));
    }
  });
  return Effect.gen(function* () {
    const threads = yield* ThreadManagementService.ThreadManagementService;
    const answer = yield* threads
      .closeThread({
        action: "settle",
        commandId: CommandId.make("command:own-settle"),
        threadId: ORCH,
        byOwnAgent: true,
      })
      .pipe(Effect.provideService(McpInvocationContext.McpInvocationContext, scope));
    assert.deepStrictEqual(answer, { settlesWhenTurnEnds: true });
    return yield* Deferred.await(ended);
  }).pipe(
    Effect.provide(Layer.merge(layer, Logger.layer([refusals], { mergeWithExisting: false }))),
  );
};

describe("an orchestrator settling its own thread mid-turn (#870)", () => {
  // Upstream defers the settle to the end of the turn in a forked step; the settle that step
  // dispatches goes through ThreadManagementService.dispatch, whose fork step (the backstop) sees
  // the caller the fork kept. The owner's run of the same path is the control.
  it.effect("the settle forked to the turn's end keeps the agent's identity and is refused", () =>
    Effect.gen(function* () {
      assert.include(yield* settleOwnThreadMidTurn(agentScope), "orchestrator");
      const owner = {
        ...agentScope,
        thread: undefined,
        client: { sessionId: "s", label: "Owner", access: "full-access" as const },
      };
      assert.strictEqual(yield* settleOwnThreadMidTurn(owner), "dispatched");
    }),
  );
});

const DRIVER = ProviderDriverKind.make("codex");
const INSTANCE = ProviderInstanceId.make("codex");
const MODEL = { instanceId: INSTANCE, model: "gpt-5.4" };
const BUILD = { taskId: "build", kind: "command", description: "vp run build" } as const;

const restartSettings = { continueThreadsAfterServerUpdate: true };

/** Upstream's orchestrator and store; a detach shows as an event, as no worker closes a process. */
const layerRealOrchestrator = ProviderReplayHarness.layerWithRegistry(
  { name: "own-command-settle-hold" },
  ProviderAdapterRegistry.layerFromAdapters([
    {
      instanceId: INSTANCE,
      driver: DRIVER,
      getCapabilities: () => Effect.succeed(CodexProviderCapabilities),
      planSelectionTransition: () => Effect.succeed({ type: "apply_on_next_turn" as const }),
      openSession: () => Effect.die("No provider process needed"),
    } as ProviderAdapter.ProviderAdapter["Service"],
  ]),
  {
    databaseLayer: SqlitePersistence.layerMemory,
    runEffectWorker: false,
    settings: restartSettings,
  },
).pipe(
  Layer.provideMerge(ServerSettings.layerTest(restartSettings)),
  Layer.provideMerge(NodeCrypto.layer),
);

/** A thread whose turn is over while its live session still runs `tasks`. */
const finishedTurn = Effect.fn(function* (
  name: string,
  tasks: ReadonlyArray<OrchestrationV2PendingBackgroundTask>,
  options: {
    /** A linked machine's delegate unless `plain`, or a child of `parent` here. */
    readonly plain?: true;
    readonly parent?: ThreadId;
    readonly sessionStatus?: OrchestrationV2ProviderSession["status"];
    /** The turn still runs until `turnEnds`. */
    readonly running?: true;
  } = {},
) {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const sink = yield* EventSink.EventSinkV2;
  const now = yield* DateTime.now;
  const threadId = ThreadId.make(`thread:hold:${name}`);
  const providerThreadId = ProviderThreadId.make(`provider-thread:hold:${name}`);
  const providerSessionId = ProviderSessionId.make(`session:hold:${name}`);
  const runId = RunId.make(`run:hold:${name}`);
  yield* orchestrator.dispatch({
    type: "thread.create",
    createdBy: "agent",
    creationSource: "mcp",
    ...(options.plain || options.parent
      ? {}
      : {
          linkOrigin: { sessionId: "link", label: "Laptop" },
          delegatedFrom: {
            environmentId: EnvironmentId.make("environment:laptop"),
            threadId: ThreadId.make("thread:waiting"),
            title: "Parent",
          },
        }),
    commandId: CommandId.make(`command:hold:create:${name}`),
    threadId,
    projectId: PROJECT,
    title: "Worker",
    modelSelection: MODEL,
    runtimeMode: "full-access",
    interactionMode: "default",
    branch: null,
    worktreePath: null,
  });
  const base = { threadId, driver: DRIVER, providerInstanceId: INSTANCE, occurredAt: now };
  const session: OrchestrationV2ProviderSession = {
    id: providerSessionId,
    driver: DRIVER,
    providerInstanceId: INSTANCE,
    status: options.sessionStatus ?? "ready",
    cwd: "/tmp",
    model: MODEL.model,
    capabilities: CodexProviderCapabilities,
    createdAt: now,
    updatedAt: now,
    lastError: null,
  };
  const providerThread: OrchestrationV2ProviderThread = {
    id: providerThreadId,
    driver: DRIVER,
    providerInstanceId: INSTANCE,
    providerSessionId,
    appThreadId: threadId,
    ownerNodeId: null,
    nativeThreadRef: { driver: DRIVER, nativeId: `native:${name}`, strength: "strong" },
    nativeConversationHeadRef: null,
    status: "idle",
    firstRunOrdinal: 1,
    lastRunOrdinal: 1,
    handoffIds: [],
    forkedFrom: null,
    pendingBackgroundTasks: tasks,
    createdAt: now,
    updatedAt: now,
  };
  const run: OrchestrationV2Run = {
    id: runId,
    threadId,
    ordinal: 1,
    providerInstanceId: INSTANCE,
    modelSelection: MODEL,
    providerThreadId,
    userMessageId: MessageId.make(`message:hold:${name}`),
    rootNodeId: null,
    activeAttemptId: null,
    status: "completed",
    requestedAt: now,
    startedAt: now,
    completedAt: now,
    checkpointId: null,
    contextHandoffId: null,
  };
  if (options.parent !== undefined) {
    const { thread } = yield* orchestrator.getThreadRecords(threadId, []);
    yield* sink.write({
      events: [
        {
          ...base,
          id: EventId.make(`event:hold:lineage:${name}`),
          type: "thread.created",
          payload: {
            ...thread,
            lineage: {
              parentThreadId: options.parent,
              relationshipToParent: "subagent",
              rootThreadId: options.parent,
            },
          },
        },
      ],
    });
  }
  yield* sink.write({
    events: [
      {
        ...base,
        id: EventId.make(`event:hold:session:${name}`),
        type: "provider-session.attached",
        payload: session,
      },
      {
        ...base,
        id: EventId.make(`event:hold:provider-thread:${name}`),
        type: "provider-thread.updated",
        payload: providerThread,
      },
      {
        ...base,
        id: EventId.make(`event:hold:run:${name}`),
        type: "run.created",
        runId,
        payload: options.running ? { ...run, status: "running", completedAt: null } : run,
      },
    ],
  });
  let sweeps = 0;
  return {
    threadId,
    runId,
    /** One sweep of the settlement service, through the hook server.ts gives it. */
    sweep: (settledAt?: DateTime.Utc) =>
      Effect.gen(function* () {
        const swept = yield* orchestrator.getThreadRecords(threadId, []);
        const worker = yield* Orchestrator.OrchestratorV2;
        yield* worker.dispatch({
          type: "thread.auto-settle",
          commandId: CommandId.make(`command:hold:sweep:${name}:${++sweeps}`),
          threadId,
          snapshotAt: swept.thread.updatedAt,
          ...(settledAt === undefined ? {} : { settledAt }),
        });
      }).pipe(Effect.provide(AssistantKeeper.skipAutoSettleLayer)),
    turnEnds: sink.write({
      events: [
        {
          ...base,
          id: EventId.make(`event:hold:turn-ended:${name}`),
          type: "run.updated",
          runId,
          payload: run,
        },
      ],
    }),
    taskEnds: sink.write({
      events: [
        {
          ...base,
          id: EventId.make(`event:hold:task-ended:${name}`),
          type: "provider-thread.updated",
          payload: { ...providerThread, pendingBackgroundTasks: [] },
        },
      ],
    }),
    state: Effect.gen(function* () {
      const { thread } = yield* orchestrator.getThreadRecords(threadId, []);
      const detached = yield* orchestrator
        .streamStoredEventsFrom({
          threadId,
          afterSequence: 0,
          throughSequence: yield* orchestrator.getThreadEventSequence(threadId),
          eventType: "provider-session.detached",
        })
        .pipe(Stream.runCount);
      return { settled: thread.settledOverride === "settled", detached };
    }),
  };
});

const OPEN = { settled: false, detached: 0 };
const SETTLED = { settled: true, detached: 1 };

describe("a settle no person sent, while the agent's own command runs (#2824)", () => {
  it.effect("a finished delegate keeps its session until its command ends, then settles", () =>
    Effect.gen(function* () {
      const child = yield* finishedTurn("delegate", [BUILD]);
      yield* child.sweep();
      assert.deepStrictEqual(yield* child.state, OPEN);
      yield* child.taskEnds;
      yield* child.sweep();
      assert.deepStrictEqual(yield* child.state, SETTLED);
    }).pipe(Effect.provide(layerRealOrchestrator)),
  );

  it.effect("a local child is held while its parent is open, a dead session never holds", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const parent = yield* finishedTurn("parent", [], { plain: true });
      const child = yield* finishedTurn("local", [BUILD], { parent: parent.threadId });
      yield* child.sweep();
      assert.deepStrictEqual(yield* child.state, OPEN);
      yield* orchestrator.dispatch({
        type: "thread.settle",
        commandId: CommandId.make("command:hold:settle-parent"),
        threadId: parent.threadId,
      });
      yield* child.sweep();
      assert.deepStrictEqual(yield* child.state, SETTLED);

      const dead = yield* finishedTurn("dead-session", [BUILD], { sessionStatus: "stopped" });
      yield* dead.sweep();
      assert.deepStrictEqual(yield* dead.state, { settled: true, detached: 0 });
    }).pipe(Effect.provide(layerRealOrchestrator)),
  );

  it.effect("a person's settle, and a merged pull request's, still end a command", () =>
    Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const person = yield* finishedTurn("person", [BUILD]);
      yield* orchestrator.dispatch({
        type: "thread.settle",
        commandId: CommandId.make("command:hold:person"),
        threadId: person.threadId,
      });
      assert.deepStrictEqual(yield* person.state, SETTLED);
      const merged = yield* finishedTurn("merged", [BUILD], { plain: true });
      yield* merged.sweep(yield* DateTime.now);
      assert.deepStrictEqual(yield* merged.state, SETTLED);
    }).pipe(Effect.provide(layerRealOrchestrator)),
  );

  it.effect("an agent's settle of its own thread waits for its command", () => {
    const waiting = Deferred.makeUnsafe<"waiting">();
    // The hold is the one reader here of a thread's events of every type.
    const layerSeen = Layer.effect(
      Orchestrator.OrchestratorV2,
      Effect.map(Orchestrator.OrchestratorV2, (orchestrator) => ({
        ...orchestrator,
        streamStoredEventsFrom: (
          input: Parameters<typeof orchestrator.streamStoredEventsFrom>[0],
        ) => {
          if (input?.eventType === undefined) {
            Deferred.doneUnsafe(waiting, Effect.succeed("waiting"));
          }
          return orchestrator.streamStoredEventsFrom(input);
        },
      })),
    );
    return Effect.gen(function* () {
      const orchestrator = yield* Orchestrator.OrchestratorV2;
      const threads = yield* ThreadManagementService.ThreadManagementService;
      const own = yield* finishedTurn("own", [BUILD], { plain: true, running: true });
      const settled = yield* orchestrator
        .streamStoredEventsFrom({
          threadId: own.threadId,
          afterSequence: 0,
          eventType: "thread.settled",
        })
        .pipe(Stream.runHead, Effect.as("settled" as const), Effect.forkChild);
      const answer = yield* threads.closeThread({
        action: "settle",
        commandId: CommandId.make("command:hold:own"),
        threadId: own.threadId,
        byOwnAgent: true,
      });
      assert.deepStrictEqual(answer, { settlesWhenTurnEnds: true });
      yield* own.turnEnds;
      const first = yield* Effect.raceFirst(Deferred.await(waiting), Fiber.join(settled));
      assert.strictEqual(first, "waiting");
      assert.deepStrictEqual(yield* own.state, OPEN);
      yield* own.taskEnds;
      yield* Fiber.join(settled);
      assert.deepStrictEqual(yield* own.state, SETTLED);
    }).pipe(
      Effect.provide(
        ThreadManagementService.layer.pipe(
          Layer.provide(Layer.mock(ProviderSessionManager.ProviderSessionManagerV2)({})),
          Layer.provide(CommandReceiptStore.layer),
          Layer.provide(SqlitePersistence.layerMemory),
          Layer.provide(layerSeen),
          Layer.provideMerge(layerRealOrchestrator),
        ),
      ),
    );
  });

  it.effect("a finished delegate with nothing running still settles and closes its session", () =>
    Effect.gen(function* () {
      const child = yield* finishedTurn("nothing-running", []);
      yield* child.sweep();
      assert.deepStrictEqual(yield* child.state, SETTLED);
    }).pipe(Effect.provide(layerRealOrchestrator)),
  );
});

/** The store, thread management and startup recovery over one database; no worker claims a turn. */
const layerLostRuns = Layer.mergeAll(
  ThreadManagementService.layer.pipe(
    Layer.provide(Layer.mock(ProviderSessionManager.ProviderSessionManagerV2)({})),
    Layer.provide(CommandReceiptStore.layer),
  ),
  CommandReceiptStore.layer,
  IdAllocator.layer,
).pipe(
  Layer.provideMerge(layerRealOrchestrator),
  Layer.provideMerge(SqlitePersistence.layerMemory),
);

/** A finished turn whose build still runs, as an open command and in the session's task list. */
const buildRuns = Effect.fn(function* (
  name: string,
  options: { readonly plain?: true; readonly parent?: ThreadId } = {},
) {
  const sink = yield* EventSink.EventSinkV2;
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const thread = yield* finishedTurn(name, [{ ...BUILD, nativeItemId: "call-build" }], options);
  const { providerThreads } = yield* orchestrator.getThreadRecords(thread.threadId, [
    "providerThreads",
  ]);
  const providerThread = providerThreads[0]!;
  const now = yield* DateTime.now;
  const base = { threadId: thread.threadId, driver: DRIVER, providerInstanceId: INSTANCE };
  const command = {
    id: TurnItemId.make(`item:lost:${name}`),
    threadId: thread.threadId,
    runId: thread.runId,
    nodeId: null,
    providerThreadId: providerThread.id,
    providerTurnId: null,
    nativeItemRef: { driver: DRIVER, nativeId: "call-build", strength: "strong" },
    parentItemId: null,
    ordinal: 1,
    status: "running",
    title: null,
    startedAt: now,
    completedAt: null,
    updatedAt: now,
    type: "command_execution",
    input: "vp run build",
  } as Extract<OrchestrationV2TurnItem, { readonly type: "command_execution" }>;
  let writes = 0;
  const eventId = () => EventId.make(`event:lost:${name}:${++writes}`);
  const itemEvent = (payload: OrchestrationV2TurnItem, occurredAt: DateTime.Utc) => ({
    ...base,
    id: eventId(),
    type: "turn-item.updated" as const,
    runId: thread.runId,
    occurredAt,
    payload,
  });
  yield* sink.write({ events: [itemEvent(command, now)] });
  if (options.parent !== undefined) {
    // The parent has had the task's result: its turn ended with the build unmarked.
    yield* sink.write({
      events: [
        {
          ...base,
          threadId: options.parent,
          id: eventId(),
          type: "subagent.updated",
          occurredAt: now,
          payload: {
            id: NodeId.make(`node:lost:${name}`),
            threadId: options.parent,
            runId: RunId.make("run:hold:parent"),
            parentNodeId: NodeId.make("node:lost:parent-root"),
            origin: "app_owned",
            createdBy: "agent",
            driver: DRIVER,
            providerInstanceId: INSTANCE,
            providerThreadId: null,
            childThreadId: thread.threadId,
            nativeTaskRef: null,
            prompt: "Build it.",
            title: "Worker",
            model: null,
            status: "completed",
            result: "Started the build.",
            startedAt: now,
            completedAt: DateTime.subtract(now, { seconds: 1 }),
            updatedAt: now,
          } as never,
        },
      ],
    });
  }
  /** What releasing the session writes (`ProviderSessionManager.writeReleased…Events`). */
  const dies = (outcome: Partial<typeof command> = { status: "interrupted" }) =>
    Effect.gen(function* () {
      const at = yield* DateTime.now;
      yield* sink.write({
        events: [
          {
            ...base,
            id: eventId(),
            type: "provider-thread.updated",
            occurredAt: at,
            payload: { ...providerThread, pendingBackgroundTasks: [], updatedAt: at },
          },
          itemEvent({ ...command, completedAt: at, updatedAt: at, ...outcome }, at),
        ],
      });
    });
  return {
    ...thread,
    dies,
    settledByPerson: (id: string) =>
      orchestrator.dispatch({
        type: "thread.settle",
        commandId: CommandId.make(`command:lost:settle:${name}:${id}`),
        threadId: thread.threadId,
      }),
    detachedAgain: Effect.gen(function* () {
      yield* TestClock.adjust("1 second");
      const at = yield* DateTime.now;
      yield* sink.write({
        events: [
          {
            ...base,
            id: eventId(),
            type: "provider-session.detached",
            occurredAt: at,
            payload: {
              providerSessionId: providerThread.providerSessionId!,
              detachedAt: at,
              reason: "Thread settled.",
            },
          },
        ],
      });
    }),
    /** What upstream records when the provider's process exits. */
    crashes: Effect.gen(function* () {
      yield* dies();
      yield* sink.write({
        events: [
          {
            ...base,
            id: eventId(),
            type: "run.background-work-cancelled",
            runId: thread.runId,
            occurredAt: yield* DateTime.now,
            payload: {
              runId: thread.runId,
              restartCancelledBackgroundWork: [
                { kind: "shell", label: "vp run build (id build)", id: "build" },
                { kind: "shell", label: "vp run build", id: command.id },
              ],
            },
          },
        ],
      });
    }),
    stoppedByPerson: Effect.gen(function* () {
      const at = yield* DateTime.now;
      yield* sink.write({
        events: [
          itemEvent(
            {
              ...command,
              id: TurnItemId.make(`item:lost:stop:${name}`),
              nativeItemRef: null,
              status: "completed",
              completedAt: at,
              type: "run_interrupt_request",
              message: "Stopped by the user.",
            } as never,
            at,
          ),
        ],
      });
      yield* dies();
    }),
  };
});

/** The server's service, started over from its cursor's file at each `start`. */
const lostRuns = Effect.fn(function* (linked: "told" | "unreachable" = "told") {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  let saved: number | undefined;
  const sentThere: Array<{ readonly requestId: string; readonly text: string }> = [];
  const start = LostBackgroundRuns.make(
    {
      read: Effect.sync(() => saved),
      write: (sequence) =>
        Effect.sync(() => {
          saved = sequence;
        }),
    },
    ({ requestId, text }) =>
      Effect.sync(() => {
        sentThere.push({ requestId, text });
        return linked;
      }),
    0,
  );
  /** Everything stored since the cursor, as the service's stream replays and follows it. */
  const catchUp = (service: Effect.Success<typeof start>, threadIds: ReadonlyArray<ThreadId>) =>
    Effect.gen(function* () {
      const after = saved ?? 0;
      for (const threadId of threadIds) {
        yield* orchestrator
          .streamStoredEventsFrom({
            threadId,
            afterSequence: after,
            throughSequence: yield* orchestrator.getThreadEventSequence(threadId),
          })
          .pipe(Stream.runForEach(service.see));
      }
      yield* service.tick;
    });
  /** The thread's messages and notices that name the build. */
  const told = (threadId: ThreadId) =>
    orchestrator.getThreadProjection(threadId).pipe(
      Effect.map(({ messages, turnItems }) => ({
        turns: messages.flatMap(({ text }) => (text.includes("vp run build") ? [text] : [])),
        notices: turnItems.flatMap((item) =>
          item.type === "system_notice" && item.message.includes("vp run build")
            ? [item.message]
            : [],
        ),
      })),
    );
  return { start, catchUp, told, sentThere };
});

const counts = ({
  turns,
  notices,
}: {
  turns: ReadonlyArray<string>;
  notices: ReadonlyArray<string>;
}) => ({
  turns: turns.length,
  notices: notices.length,
});
const SILENT = { turns: 0, notices: 0 };
const WOKEN = { turns: 1, notices: 0 };
const NOTICED = { turns: 0, notices: 1 };

describe("a background run lost with its session (#2824)", () => {
  it.effect("a crash wakes the thread and its parent once each, also restarted half-way", () =>
    Effect.gen(function* () {
      const world = yield* lostRuns();
      const parent = yield* finishedTurn("parent", [], { plain: true });
      const child = yield* buildRuns("crash", { parent: parent.threadId });
      const all = [parent.threadId, child.threadId];
      const first = yield* world.start;
      yield* child.crashes;
      yield* world.catchUp(first, all);
      const own = yield* world.told(child.threadId);
      assert.deepStrictEqual(counts(own), WOKEN);
      assert.include(own.turns[0], "the agent runtime process exited");
      const waiting = yield* world.told(parent.threadId);
      assert.deepStrictEqual(counts(waiting), WOKEN);
      assert.strictEqual(waiting.turns[0]!.split("vp run build").length, 2);

      // Stopped after the sends, before its cursor moved: the same ending is read again.
      const again = yield* lostRuns();
      const second = yield* again.start;
      for (const threadId of all) {
        yield* Orchestrator.OrchestratorV2.use((orchestrator) =>
          orchestrator
            .getThreadEventSequence(threadId)
            .pipe(
              Effect.flatMap((throughSequence) =>
                orchestrator
                  .streamStoredEventsFrom({ threadId, afterSequence: 0, throughSequence })
                  .pipe(Stream.runForEach(second.see)),
              ),
            ),
        );
      }
      yield* second.tick;
      assert.deepStrictEqual(counts(yield* world.told(child.threadId)), WOKEN);
      assert.deepStrictEqual(counts(yield* world.told(parent.threadId)), WOKEN);
    }).pipe(Effect.provide(layerLostRuns)),
  );

  it.effect("a T3 restart wakes the thread its recovery took the build from", () =>
    Effect.gen(function* () {
      const world = yield* lostRuns();
      const thread = yield* buildRuns("restart", { plain: true });
      const service = yield* world.start;
      yield* (yield* ProviderRuntimeRecovery.ProviderRuntimeRecoveryService).reconcile("startup");
      yield* world.catchUp(service, [thread.threadId]);
      const own = yield* world.told(thread.threadId);
      assert.deepStrictEqual(counts(own), WOKEN);
      assert.include(own.turns[0], "the T3 server restarted");
    }).pipe(Effect.provide(layerLostRuns)),
  );

  it.effect("a person's settle leaves one notice and wakes only the parent, closed twice too", () =>
    Effect.gen(function* () {
      const world = yield* lostRuns();
      const parent = yield* finishedTurn("parent", [], { plain: true });
      const child = yield* buildRuns("settled", { parent: parent.threadId });
      const all = [parent.threadId, child.threadId];
      const service = yield* world.start;
      yield* child.settledByPerson("one");
      yield* world.catchUp(service, all);
      assert.deepStrictEqual(counts(yield* world.told(child.threadId)), SILENT, "still closing");
      yield* child.dies();
      yield* service.tick;
      yield* child.detachedAgain;
      yield* world.catchUp(service, all);
      const own = yield* world.told(child.threadId);
      assert.deepStrictEqual(counts(own), NOTICED);
      assert.include(own.notices[0], "Thread settled.");
      assert.deepStrictEqual(counts(yield* world.told(parent.threadId)), WOKEN);
    }).pipe(Effect.provide(layerLostRuns)),
  );

  it.effect("a merged pull request's settle, and a person's stop, leave a notice and no turn", () =>
    Effect.gen(function* () {
      const world = yield* lostRuns();
      const merged = yield* buildRuns("merged", { plain: true });
      const stopped = yield* buildRuns("stopped", { plain: true });
      const service = yield* world.start;
      yield* merged.sweep(yield* DateTime.now);
      yield* merged.dies();
      yield* stopped.stoppedByPerson;
      yield* world.catchUp(service, [merged.threadId, stopped.threadId]);
      assert.deepStrictEqual(counts(yield* world.told(merged.threadId)), NOTICED);
      assert.deepStrictEqual(counts(yield* world.told(stopped.threadId)), NOTICED);
    }).pipe(Effect.provide(layerLostRuns)),
  );

  it.effect("a command that ended by itself as its session closed is not a loss", () =>
    Effect.gen(function* () {
      const world = yield* lostRuns();
      const passed = yield* buildRuns("passed", { plain: true });
      const failed = yield* buildRuns("failed", { plain: true });
      const service = yield* world.start;
      yield* passed.settledByPerson("one");
      yield* passed.dies({ status: "completed", exitCode: 0 });
      yield* failed.settledByPerson("one");
      yield* failed.dies({ status: "failed", exitCode: 1 });
      yield* world.catchUp(service, [passed.threadId, failed.threadId]);
      assert.deepStrictEqual(counts(yield* world.told(passed.threadId)), SILENT);
      assert.deepStrictEqual(counts(yield* world.told(failed.threadId)), SILENT);
    }).pipe(Effect.provide(layerLostRuns)),
  );

  it.effect("a parent on another machine is sent it once; without a link the notice says so", () =>
    Effect.gen(function* () {
      const linked = yield* lostRuns();
      const child = yield* buildRuns("linked");
      const service = yield* linked.start;
      yield* child.crashes;
      yield* linked.catchUp(service, [child.threadId]);
      assert.strictEqual(linked.sentThere.length, 1);
      assert.include(linked.sentThere[0]!.text, "vp run build");

      const alone = yield* lostRuns("unreachable");
      const other = yield* buildRuns("unlinked");
      const second = yield* alone.start;
      yield* other.settledByPerson("one");
      yield* other.dies();
      yield* alone.catchUp(second, [other.threadId]);
      assert.include((yield* alone.told(other.threadId)).notices[0], "not linked to");
    }).pipe(Effect.provide(layerLostRuns)),
  );

  it.effect(
    "an archived parent is left alone, and an ending from before the change is not told",
    () =>
      Effect.gen(function* () {
        const orchestrator = yield* Orchestrator.OrchestratorV2;
        const world = yield* lostRuns();
        const parent = yield* finishedTurn("parent", [], { plain: true });
        const old = yield* buildRuns("old", { plain: true });
        const child = yield* buildRuns("orphan", { parent: parent.threadId });
        yield* old.settledByPerson("one");
        yield* old.dies();
        const service = yield* world.start;
        yield* child.settledByPerson("one");
        yield* child.dies();
        yield* orchestrator.dispatch({
          type: "thread.archive",
          commandId: CommandId.make("command:lost:archive-parent"),
          threadId: parent.threadId,
        });
        yield* world.catchUp(service, [old.threadId, parent.threadId, child.threadId]);
        assert.deepStrictEqual(counts(yield* world.told(old.threadId)), SILENT);
        assert.deepStrictEqual(counts(yield* world.told(parent.threadId)), SILENT);
        assert.deepStrictEqual(counts(yield* world.told(child.threadId)), NOTICED);
      }).pipe(Effect.provide(layerLostRuns)),
  );
});
