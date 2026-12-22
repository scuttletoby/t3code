/**
 * Fork (issue 860 S4, tag part): a delegated task whose text carries `[run-budget: tokens=N]` is
 * stopped once its runs, continuations included, have used more than N tokens (input plus output,
 * as run records count them). Checked when one of its provider turns starts or ends, never on a
 * timer. The stop is upstream's `run.interrupt` with a reason, which ends the task's result, so the
 * parent's wake says why and how to go on. A task without the tag, a task delegated from a linked
 * machine, and a task that already ended are never stopped. Docs: docs/fork/run-records.md.
 */
import {
  CommandId,
  type NodeId,
  type OrchestrationV2DomainEvent,
  type OrchestrationV2ProviderTurn,
  type OrchestrationV2Run,
  type ProviderTurnId,
  type RunId,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import { delegatedTaskRuns } from "../../orchestration-v2/RestartBackgroundNote.ts";
import * as ThreadManagement from "../../orchestration-v2/ThreadManagementService.ts";
import { forkParked } from "../../serverActivation.ts";
import { isEndedTask } from "../delegatedResults/delegatedResults.ts";
import { readBudgetTag, sumRunUsage } from "../runRecords/runRecord.ts";

type TurnEvent = Extract<OrchestrationV2DomainEvent, { readonly type: "provider-turn.updated" }>;

/** What one check did; tests read it. */
export type BudgetCheck =
  /** Not a turn of a live delegated task here that carries a budget it can read. */
  | { readonly type: "none" }
  | { readonly type: "within"; readonly used: number; readonly budget: number }
  /** Past the budget, but its run has a stop already (ours or anyone's), or nothing runs. */
  | { readonly type: "stopped-already"; readonly used: number; readonly budget: number }
  | { readonly type: "stopped"; readonly used: number; readonly budget: number };

/** The reason the parent reads at the end of the task's result. No tag in it: a copy sets none. */
export const budgetStopReason = (used: number, budget: number): string =>
  `Stopped by its token budget: this task used ${used.toLocaleString("en-US")} of its ` +
  `${budget.toLocaleString("en-US")} tokens (input plus output, all of its runs). To go on, send ` +
  "it again with a higher run-budget tag; a continuation of this task counts from this total.";

const TURN_END: ReadonlySet<OrchestrationV2ProviderTurn["status"]> = new Set([
  "completed",
  "interrupted",
  "failed",
  "cancelled",
]);

export const make = Effect.fn("TaskBudget.make")(function* () {
  const threads = yield* ThreadManagement.ThreadManagementService;
  // A running turn reports usage many times; its start is checked once, its end always.
  const startsSeen = new Set<ProviderTurnId>();
  const refusedLogged = new Set<NodeId>();

  /** The runs that are this task's: its own and its wakes, and for the first task the untagged. */
  const taskRuns = Effect.fn("TaskBudget.taskRuns")(function* (input: {
    readonly event: TurnEvent;
    readonly runs: ReadonlyArray<OrchestrationV2Run>;
    readonly taskId: NodeId;
    readonly firstTaskId: NodeId;
  }) {
    const { runs, taskId } = input;
    const others = new Set(
      runs.flatMap((run) =>
        run.delegatedTaskId === undefined || run.delegatedTaskId === input.firstTaskId
          ? []
          : [run.delegatedTaskId],
      ),
    );
    if (taskId !== input.firstTaskId && !others.has(taskId)) return [];
    // A wake run carries no task id; its delivery message names the run that delegated the work.
    const { messages } =
      others.size === 0
        ? { messages: [] }
        : yield* threads.getThreadRecords(input.event.threadId, ["messages"], {
            delegatedTaskMessagesOnly: true,
          });
    if (taskId !== input.firstTaskId) return delegatedTaskRuns({ runs, messages }, taskId);
    const elsewhere = new Set(
      [...others].flatMap((id) => delegatedTaskRuns({ runs, messages }, id)).map((run) => run.id),
    );
    return runs.filter(
      (run) =>
        (run.delegatedTaskId === undefined || run.delegatedTaskId === taskId) &&
        !elsewhere.has(run.id),
    );
  });

  /** Input plus output tokens of these runs' provider turns, with `turn` as the event says. */
  const usedTokens = Effect.fn("TaskBudget.usedTokens")(function* (
    event: TurnEvent,
    runs: ReadonlyArray<OrchestrationV2Run>,
  ) {
    const runIds = new Set<RunId>(runs.map((run) => run.id));
    const { attempts } = yield* threads.getThreadRecords(event.threadId, ["attempts"]);
    const attemptIds = attempts.filter((attempt) => runIds.has(attempt.runId)).map((a) => a.id);
    const { providerTurns } =
      attemptIds.length === 0
        ? { providerTurns: [] }
        : yield* threads.getThreadRecords(event.threadId, ["providerTurns"], {
            providerTurnAttemptIds: attemptIds,
          });
    const turns = [
      ...providerTurns.filter((turn) => turn.id !== event.payload.id),
      ...(attemptIds.includes(event.payload.runAttemptId!) ? [event.payload] : []),
    ];
    const { usage } = sumRunUsage(turns);
    return usage.inputTokens + usage.outputTokens;
  });

  const check = Effect.fn("TaskBudget.check")(function* (event: TurnEvent) {
    const none: BudgetCheck = { type: "none" };
    const turn = event.payload;
    if (turn.runAttemptId === null) return none;
    // The shell first: most turns are not a delegated child's, and their runs are never read.
    const thread = yield* threads.getThreadShell(event.threadId);
    const parentThreadId =
      thread?.lineage.relationshipToParent === "subagent" ? thread.lineage.parentThreadId : null;
    if (thread === null || parentThreadId === null || thread.forkedFrom?.type !== "node") {
      return none;
    }
    const { runs } = yield* threads.getThreadRecords(event.threadId, ["runs"]);
    const run = runs.find((candidate) => candidate.activeAttemptId === turn.runAttemptId);
    if (run === undefined) return none;
    const { subagents } = yield* threads.getThreadRecords(parentThreadId, ["subagents"], {
      subagentChildThreadIds: [event.threadId],
    });
    const firstTaskId = thread.forkedFrom.nodeId;
    const task = subagents.find(
      (candidate) =>
        candidate.id === (run.delegatedTaskId ?? firstTaskId) &&
        candidate.origin === "app_owned" &&
        candidate.childThreadId === event.threadId,
    );
    if (task === undefined || isEndedTask(task)) return none;
    const tag = readBudgetTag(task.prompt);
    if (tag?.refused != null && !refusedLogged.has(task.id)) {
      refusedLogged.add(task.id);
      yield* Effect.logWarning("run budget tag refused: not tokens=<count>; no budget", {
        threadId: event.threadId,
        taskId: task.id,
        tag: tag.refused,
      });
    }
    const budget = tag?.tokens ?? null;
    if (budget === null) return none;
    const owned = yield* taskRuns({ event, runs, taskId: task.id, firstTaskId });
    if (!owned.some((candidate) => candidate.id === run.id)) return none;
    const used = yield* usedTokens(event, owned);
    if (used <= budget) return { type: "within", used, budget } satisfies BudgetCheck;
    // Upstream keeps one stop per run: a second would replace a person's or our own reason.
    const { turnItems } = yield* threads.getThreadRecords(event.threadId, ["turnItems"], {
      turnItemRunIds: [run.id],
      turnItemTypes: ["run_interrupt_request"],
    });
    if (!ThreadManagement.isActiveRun(run) || turnItems.length > 0) {
      return { type: "stopped-already", used, budget } satisfies BudgetCheck;
    }
    yield* threads.dispatch({
      type: "run.interrupt",
      commandId: CommandId.make(`server:run-budget-stop:${run.id}`),
      threadId: event.threadId,
      runId: run.id,
      reason: budgetStopReason(used, budget),
    });
    yield* Effect.logInfo("run budget: task stopped past its token budget", {
      threadId: event.threadId,
      taskId: task.id,
      runId: run.id,
      used,
      budget,
    });
    return { type: "stopped", used, budget } satisfies BudgetCheck;
  });

  /** The turn's check, or none for a running turn whose start was checked already. */
  const onTurn = (event: TurnEvent): Effect.Effect<BudgetCheck> => {
    const ended = TURN_END.has(event.payload.status);
    if (ended) startsSeen.delete(event.payload.id);
    else if (event.payload.status !== "running" || startsSeen.has(event.payload.id)) {
      return Effect.succeed({ type: "none" });
    } else startsSeen.add(event.payload.id);
    return check(event).pipe(
      Effect.catchCause((cause) =>
        Effect.logWarning("run budget: checking a turn failed", {
          threadId: event.threadId,
          cause,
        }).pipe(Effect.as<BudgetCheck>({ type: "none" })),
      ),
    );
  };

  const start = Effect.suspend(() =>
    forkParked(
      Stream.runForEach(threads.streamDomainEvents, (event) =>
        event.type === "provider-turn.updated" ? Effect.asVoid(onTurn(event)) : Effect.void,
      ),
    ),
  );

  return { onTurn, start };
});

/** Started with the server's other workers, from `ForkLayers.layerRuntimeServices`. */
export const layer = Layer.effectDiscard(make().pipe(Effect.flatMap((service) => service.start)));
