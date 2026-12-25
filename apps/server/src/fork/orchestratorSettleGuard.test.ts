/**
 * Fork: an agent's tool may not settle or archive a thread that holds the orchestrator role
 * or has open children; the owner's client may (`orchestratorSettleGuard.ts`, through the backstop).
 */
import { assert, describe, it } from "@effect/vitest";
import {
  CommandId,
  EnvironmentId,
  NodeId,
  type OrchestrationV2ServerCommand,
  ProjectId,
  ProviderInstanceId,
  ThreadId,
} from "@t3tools/contracts";
import * as Cause from "effect/Cause";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Option from "effect/Option";
import * as Predicate from "effect/Predicate";
import * as Stream from "effect/Stream";

import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProviderSessionManager from "../orchestration-v2/ProviderSessionManager.ts";
import * as ThreadManagementService from "../orchestration-v2/ThreadManagementService.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ServerSettings from "../serverSettings.ts";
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
        settleThreadIfUnchanged: () =>
          Effect.sync(() => {
            Deferred.doneUnsafe(ended, Effect.succeed("dispatched"));
            return "settled" as const;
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
      .settleThread({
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
