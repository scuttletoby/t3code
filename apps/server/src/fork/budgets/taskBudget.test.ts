/** Fork (issue 860 S4): a delegated task past its `[run-budget: tokens=N]` is stopped once. */
import { assert, describe, it } from "@effect/vitest";
import { NodeId, RunAttemptId, RunId, ThreadId } from "@t3tools/contracts/baseSchemas";
import {
  type OrchestrationV2Command,
  type OrchestrationV2DomainEvent,
  type OrchestrationV2ProviderTurn,
  type OrchestrationV2Run,
  type OrchestrationV2Subagent,
  type OrchestrationV2TurnItem,
} from "@t3tools/contracts/orchestrationV2";
import * as Effect from "effect/Effect";

import * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import {
  attempt,
  childThread,
  providerTurn,
  run,
  task,
  usage,
} from "../runRecords/runRecords.testkit.ts";
import * as TaskBudget from "./taskBudget.ts";

const CHILD = "child";
const child = {
  ...childThread(CHILD, "parent", "Writer"),
  forkedFrom: { type: "node", nodeId: NodeId.make(`task:${CHILD}`) },
} as never;

interface World {
  runs: Array<OrchestrationV2Run>;
  turns: Array<OrchestrationV2ProviderTurn>;
  task: OrchestrationV2Subagent;
  stops: Array<OrchestrationV2TurnItem>;
}

const worldOf = (prompt: string, patch: Partial<OrchestrationV2Subagent> = {}): World => ({
  runs: [run(CHILD, "run-1", { status: "running", activeAttemptId: attempt("run-1").id })],
  turns: [],
  task: { ...task("parent", CHILD, prompt, "Writer"), status: "running", ...patch },
  stops: [],
});

const threadsOf = (world: World, sent: Array<OrchestrationV2Command>) =>
  ThreadManagement.ThreadManagementService.of({
    getThreadShell: (threadId: ThreadId) =>
      Effect.succeed(threadId === ThreadId.make(CHILD) ? child : null),
    getThreadRecords: (_threadId: ThreadId, _fields: ReadonlyArray<string>, filter: never) =>
      Effect.sync(() => {
        const f = (filter ?? {}) as {
          providerTurnAttemptIds?: ReadonlyArray<RunAttemptId>;
          turnItemRunIds?: ReadonlyArray<RunId>;
        };
        return {
          runs: world.runs,
          attempts: world.runs.map((candidate) => attempt(candidate.id)),
          providerTurns: world.turns.filter(
            (turn) =>
              f.providerTurnAttemptIds === undefined ||
              f.providerTurnAttemptIds.includes(turn.runAttemptId!),
          ),
          subagents: [world.task],
          turnItems: world.stops.filter(
            (item) => f.turnItemRunIds === undefined || f.turnItemRunIds.includes(item.runId!),
          ),
          messages: [],
        };
      }),
    dispatch: (command: OrchestrationV2Command) =>
      Effect.sync(() => {
        sent.push(command);
        if (command.type === "run.interrupt") {
          world.stops.push({
            runId: command.runId,
            type: "run_interrupt_request",
          } as OrchestrationV2TurnItem);
        }
        return {} as never;
      }),
  } as never);

/** A turn of `runId` that reported `tokens` (half input, half output) and the event it sends. */
const turnEnded = (world: World, runId: string, tokens: number) => {
  const turn = providerTurn(runId, usage(tokens / 2, tokens / 2));
  world.turns.push(turn);
  return turnEvent(turn);
};
const turnEvent = (turn: OrchestrationV2ProviderTurn) =>
  ({
    type: "provider-turn.updated",
    threadId: ThreadId.make(CHILD),
    payload: turn,
  }) as Extract<OrchestrationV2DomainEvent, { readonly type: "provider-turn.updated" }>;

const checkWith = (world: World, sent: Array<OrchestrationV2Command>) =>
  TaskBudget.make().pipe(
    Effect.provideService(ThreadManagement.ThreadManagementService, threadsOf(world, sent)),
  );

describe("TaskBudget", () => {
  it.effect("stops a task once, when its second turn takes it past its budget", () =>
    Effect.gen(function* () {
      const world = worldOf("Act as the writer sub-agent.\n[run-budget: tokens=1000]");
      const sent: Array<OrchestrationV2Command> = [];
      const budget = yield* checkWith(world, sent);

      assert.deepStrictEqual(yield* budget.onTurn(turnEnded(world, "run-1", 600)), {
        type: "within",
        used: 600,
        budget: 1000,
      });
      const past = turnEnded(world, "run-1", 600);
      assert.deepStrictEqual(yield* budget.onTurn(past), {
        type: "stopped",
        used: 1200,
        budget: 1000,
      });
      // Its interrupted turn, and the same event again, stop nothing more.
      assert.strictEqual((yield* budget.onTurn(past)).type, "stopped-already");
      assert.strictEqual(sent.length, 1);
      const stop = sent[0]!;
      assert.strictEqual(stop.type, "run.interrupt");
      if (stop.type !== "run.interrupt") return;
      assert.strictEqual(stop.runId, RunId.make("run-1"));
      assert.strictEqual(String(stop.commandId), "server:run-budget-stop:run-1");
      assert.include(stop.reason, "used 1,200 of its 1,000 tokens");
      assert.include(stop.reason, "To go on, send it again with a higher run-budget tag");
      // No tag in the reason: a parent that copies it into a new brief sets no budget by it.
      assert.notInclude(stop.reason, "[run-budget:");
    }),
  );

  it.effect("stops a continuation at its first turn: it counts from the task's total", () =>
    Effect.gen(function* () {
      const world = worldOf("[run-budget: tokens=1000]");
      const sent: Array<OrchestrationV2Command> = [];
      const budget = yield* checkWith(world, sent);
      turnEnded(world, "run-1", 1200);
      world.runs = [
        { ...world.runs[0]!, status: "interrupted", activeAttemptId: attempt("run-1").id },
        run(CHILD, "run-2", {
          ordinal: 2,
          status: "running",
          activeAttemptId: attempt("run-2").id,
          restartContinuationOfRunId: RunId.make("run-1"),
        }),
      ];
      const starting = providerTurn("run-2", undefined, {
        status: "running",
        runAttemptId: attempt("run-2").id,
      });
      assert.deepStrictEqual(yield* budget.onTurn(turnEvent(starting)), {
        type: "stopped",
        used: 1200,
        budget: 1000,
      });
      assert.deepStrictEqual(
        sent.map((command) => (command.type === "run.interrupt" ? command.runId : null)),
        [RunId.make("run-2")],
      );
    }),
  );

  it.effect("stops nothing without a readable tag, after the task ended, or at the budget", () =>
    Effect.gen(function* () {
      const cases: ReadonlyArray<readonly [string, Partial<OrchestrationV2Subagent>, number]> = [
        ["no tag at all", {}, 5000],
        ["[run-budget: 1000]", {}, 5000],
        ["[run-budget: tokens=1000]", { status: "completed" }, 5000],
        ["[run-budget: tokens=1000]", {}, 1000],
      ];
      for (const [prompt, patch, tokens] of cases) {
        const world = worldOf(prompt, patch);
        const sent: Array<OrchestrationV2Command> = [];
        const budget = yield* checkWith(world, sent);
        yield* budget.onTurn(turnEnded(world, "run-1", tokens));
        assert.deepStrictEqual(sent, [], prompt);
      }
    }),
  );
});
