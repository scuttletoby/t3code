/**
 * Fork (model policy, issue 876): an orchestrator's turn that starts with no effort named shows
 * one notice in its thread (upstream's `system_notice` turn item), once until a turn names one
 * (a turn on a model with no effort to pick, or on an instance this machine does not list, does
 * not end the streak).
 * Read from upstream's domain events; it refuses and changes nothing. The notice is read back from
 * the thread, so a restart does not repeat it. Docs: docs/fork/model-policy.md.
 */
import {
  type OrchestrationV2DomainEvent,
  type OrchestrationV2Run,
  type RunId,
  threadRoleProblem,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as RuntimeLayer from "../orchestration-v2/runtimeLayer.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import { forkParked } from "../serverActivation.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import { selectionHasEffortControl } from "./modelPolicyCheck.ts";
import { orchestratorEffortProblem } from "./orchestratorEffort.ts";
import { threadRolePointers } from "./threadRolesTool.ts";

/** What one check did; tests read it. */
export type CheckOutcome =
  /** Not a run that has started, or not a run's event. */
  | "ignored"
  /** This run was checked already since the server started. */
  | "seen"
  /** The thread holds no orchestrator role now. */
  | "notOrchestrator"
  /** The run names its effort, or its model's effort cannot be read here (yet). */
  | "noProblem"
  /** A notice since the effort was last named already told. */
  | "told"
  | "noticed";

/** The notice's turn item signal: one id per run, so a second write replaces the first. */
const SIGNAL = "fork-orchestrator-effort";
/** How far back a thread's runs are read for its last notice: a longer streak is told again. */
const RUNS_READ = 50;
const TERMINAL: ReadonlySet<OrchestrationV2Run["status"]> = new Set([
  "completed",
  "interrupted",
  "failed",
  "cancelled",
  "rolled_back",
]);

export const make = Effect.fn("OrchestratorEffortNotice.make")(function* () {
  const threads = yield* ThreadManagement.ThreadManagementService;
  const eventSink = yield* EventSink.EventSinkV2;
  const ids = yield* IdAllocator.IdAllocatorV2;
  const settings = yield* ServerSettingsService;
  // Asked for here, so a server wired without the registry is a type error, not a check that
  // reads every model as one with no effort to pick.
  const registry = yield* ProviderRegistry.ProviderRegistry;
  // Runs checked since start, so a run's every update is not read again; dropped when it ends.
  const seen = new Set<RunId>();

  const noticeId = (runId: RunId) => ids.derive.runSignalTurnItem({ runId, signal: SIGNAL });

  /** Whether one of `runIds` holds its notice: one read of the runs' notices, not one per run. */
  const told = (threadId: OrchestrationV2Run["threadId"], runIds: ReadonlyArray<RunId>) =>
    threads
      .getThreadRecords(threadId, ["turnItems"], {
        turnItemRunIds: runIds,
        turnItemTypes: ["system_notice"],
      })
      .pipe(
        Effect.map(({ turnItems }) => {
          const wanted = new Set(runIds.map(noticeId));
          return turnItems.some((item) => wanted.has(item.id));
        }),
      );

  const check = Effect.fn("OrchestratorEffortNotice.check")(function* (
    event: OrchestrationV2DomainEvent,
  ) {
    if (event.type !== "run.updated") return "ignored" as const;
    const run = event.payload as OrchestrationV2Run;
    if (TERMINAL.has(run.status)) {
      seen.delete(run.id);
      return "ignored" as const;
    }
    if (run.status !== "running") return "ignored" as const;
    if (seen.has(run.id)) return "seen" as const;
    seen.add(run.id);
    const roles = (yield* settings.getSettings).threadRoles;
    const pointer = threadRolePointers(roles).find(
      (candidate) => candidate.role === "orchestrator" && candidate.threadId === run.threadId,
    );
    if (pointer === undefined) return "notOrchestrator" as const;
    const shell = yield* threads.getThreadShell(run.threadId);
    if (threadRoleProblem(shell, pointer.projectId) !== null) return "notOrchestrator" as const;
    const providers = yield* registry.getProviders;
    const problem = orchestratorEffortProblem(providers, run.modelSelection);
    // Not loaded yet reads as no problem: nothing is written, so the next turn checks again.
    if (problem === null) return "noProblem" as const;
    // This run and the earlier ones back to the last that named an effort: one notice among them
    // told already. Read with this catalog, so a run the last one could not read counts as unset.
    // A run on a model with no effort to pick, or an instance not listed here, names none either:
    // it does not end the streak (it is still read, in case an older catalog told at it).
    const { runs } = yield* threads.getThreadRecords(run.threadId, ["runs"], {
      latestRunLimit: RUNS_READ,
    });
    const earlier = runs
      .filter((other) => other.ordinal < run.ordinal && other.startedAt !== null)
      .toSorted((a, b) => b.ordinal - a.ordinal);
    const streak: Array<RunId> = [run.id];
    for (const other of earlier) {
      if (
        selectionHasEffortControl(providers, other.modelSelection) &&
        orchestratorEffortProblem(providers, other.modelSelection) === null
      )
        break;
      streak.push(other.id);
    }
    if (yield* told(run.threadId, streak)) return "told" as const;
    const now = yield* DateTime.now;
    yield* eventSink.write({
      events: [
        {
          id: yield* ids.allocate.event({ threadId: run.threadId }),
          type: "turn-item.updated",
          threadId: run.threadId,
          runId: run.id,
          occurredAt: now,
          payload: {
            id: noticeId(run.id),
            threadId: run.threadId,
            runId: run.id,
            nodeId: null,
            providerThreadId: null,
            providerTurnId: null,
            nativeItemRef: null,
            parentItemId: null,
            // EventSink allocates the real position, after the run's existing items.
            ordinal: 0,
            status: "completed",
            title: "Orchestrator effort not set",
            startedAt: now,
            completedAt: now,
            updatedAt: now,
            type: "system_notice",
            level: "warning",
            message: problem,
          },
        },
      ],
    });
    return "noticed" as const;
  });

  const start = Effect.fn("OrchestratorEffortNotice.start")(function* () {
    yield* forkParked(
      Stream.runForEach(threads.streamDomainEvents, (event) =>
        check(event).pipe(
          Effect.catchCause((cause) =>
            Effect.logWarning("Could not check an orchestrator's effort", { cause }),
          ),
        ),
      ),
    );
  });

  return { check, start };
});

export type Service = Effect.Success<ReturnType<typeof make>>;

/**
 * Started with the server's other workers, from `ForkLayers.layerRuntimeServices`
 * (fork/forkLayers.ts). The event sink is upstream's runtime one: layers memoize by reference.
 */
export const layer = Layer.effectDiscard(
  make().pipe(Effect.flatMap((service) => service.start())),
).pipe(Layer.provide(Layer.merge(RuntimeLayer.layerEventSink, IdAllocator.layer)));
