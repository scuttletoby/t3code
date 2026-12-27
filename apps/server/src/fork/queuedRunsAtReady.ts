/**
 * Fork (issue 1499, server row S3): a restart holds every queue, also one on an idle thread whose
 * next message was only about to start (recovery at startup, and the same step at a clean stop).
 * Nothing but a send or Resume starts that one again. Once the server is ready this resumes it.
 */
import { CommandId, type ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2Run } from "@t3tools/contracts/orchestrationV2";
import { latestExecutedRun } from "@t3tools/shared/orchestrationV2ThreadError";
import { resolveProjectSettings } from "@t3tools/shared/projectSettings";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as SqlClient from "effect/sql/SqlClient";

import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import { forkParked } from "../serverActivation.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as ServerLifecycleEvents from "../serverLifecycleEvents.ts";
import * as WorkAdmission from "../workAdmission.ts";
import {
  HANDOFF_MESSAGE_PREFIX,
  HANDOFF_WRITE_PREFIX,
  cutSendToRepeat,
} from "./handoff/handoffFacts.ts";
import { threadHandoffSettings } from "./handoff/handoffOwner.ts";
import { RECOVERY_COMMAND_PREFIX } from "./handoff/recoveryCancels.ts";

/** An older message waits for the person: its moment may have passed. Events are kept a day too. */
const MAX_QUEUED_AGE_HOURS = 24;

interface RunEvent {
  readonly sequence: number;
  readonly commandId: string | null;
  readonly runId: string;
  readonly status: string;
  readonly held: number;
}

/**
 * The sequence of the newest hold, when recovery alone holds these held runs and cut no work on their
 * thread; undefined otherwise. A Stop, a provider failure or an edit since is a newer event, and a
 * message recovery took back from a start was not queued before it. A `spared` run's cut counts as
 * none.
 */
const restartHold = (
  events: ReadonlyArray<RunEvent>,
  queued: ReadonlyArray<OrchestrationV2Run>,
  spared: ReadonlySet<string> = new Set(),
): number | undefined => {
  const commands = new Set<string>();
  let newest = 0;
  for (const run of queued) {
    const [hold, before] = events.filter((event) => event.runId === run.id).toReversed();
    if (
      !hold?.commandId?.startsWith(RECOVERY_COMMAND_PREFIX) ||
      before?.status !== "queued" ||
      before.held === 1
    )
      return undefined;
    commands.add(hold.commandId);
    newest = Math.max(newest, hold.sequence);
  }
  const cutWork = events.some(
    (event) =>
      event.commandId !== null &&
      commands.has(event.commandId) &&
      event.status !== "queued" &&
      !spared.has(event.runId),
  );
  return cutWork ? undefined : newest;
};

/**
 * Nothing went wrong on the thread or on the providers its queue waits for. Recovery's hold also
 * covers a failure whose own hold the stop cut off, and a queue that waited for a usage limit.
 */
const endedWell = (
  thread: ProjectionStore.ProjectionRecords<"runs">["thread"],
  runs: ReadonlyArray<OrchestrationV2Run>,
  queued: ReadonlyArray<OrchestrationV2Run>,
) =>
  latestExecutedRun(runs)?.status === "completed" &&
  [thread.modelSelection.instanceId, ...queued.map((run) => run.providerInstanceId)].every(
    (instanceId) => {
      const latest = latestExecutedRun(runs.filter((run) => run.providerInstanceId === instanceId));
      return latest === null || latest.status === "completed";
    },
  );

const resumeHeldQueues = Effect.gen(function* () {
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const sql = yield* SqlClient.SqlClient;
  const settings = yield* ServerSettings.ServerSettingsService;

  const resumeThread = Effect.fn("QueuedRunsAtReady.resumeThread")(function* (threadId: ThreadId) {
    const { thread, runs } = yield* projections.getThreadRecords(threadId, ["runs"]);
    const now = yield* DateTime.now;
    const oldest = DateTime.subtract(now, { hours: MAX_QUEUED_AGE_HOURS });
    const queued = runs.filter((run) => run.status === "queued");
    const latest = latestExecutedRun(runs);
    if (
      queued.length === 0 ||
      latest === null ||
      // Put aside by the person, or on its way to another machine.
      thread.settledOverride === "settled" ||
      (thread.snoozedUntil != null && DateTime.isGreaterThan(thread.snoozedUntil, now)) ||
      (thread.handoff !== undefined && thread.handoff.state !== "failed") ||
      queued.some(
        (run) =>
          run.queueHeld !== true ||
          DateTime.isLessThan(run.requestedAt, oldest) ||
          // The handoff service writes this message's text before it resumes the queue itself.
          run.userMessageId.startsWith(HANDOFF_MESSAGE_PREFIX),
      ) ||
      !endedWell(thread, runs, queued) ||
      (yield* orchestrator.restartContinuationPending(latest))
    )
      return false;
    const events = yield* sql<RunEvent>`
      SELECT sequence, command_id AS "commandId",
        json_extract(payload_json, '$.id') AS "runId",
        json_extract(payload_json, '$.status') AS status,
        json_extract(payload_json, '$.queueHeld') IS 1 AS held
      FROM orchestration_events INDEXED BY idx_orchestration_events_agent_stream_sequence
      WHERE application_event_version = 2 AND aggregate_kind = 'thread'
        AND stream_id = ${threadId} AND event_type IN ('run.created', 'run.updated')
      ORDER BY sequence ASC
    `;
    // A handoff or write-turn send that recovery cancelled before it started is no work cut when
    // nothing sends it again (handoffRunRemoved): the queue goes on here and the next turn end
    // decides again. Where threads continue after a restart, `HandoffService.rearm` sends the
    // newest one again and the queue waits for it (`sendCutAgain`).
    const current = yield* settings.getSettings;
    const cut = cutSendToRepeat(threadId, runs);
    const sentAgain =
      cut !== undefined &&
      resolveProjectSettings(current, thread.projectId).settings.continueThreadsAfterServerUpdate &&
      threadHandoffSettings(current, thread.projectId, threadId).mode === "handoff"
        ? cut.id
        : undefined;
    const handoffsCut = new Set<string>(
      runs.flatMap((run) =>
        run.status === "cancelled" &&
        run.startedAt === null &&
        run.id !== sentAgain &&
        (run.userMessageId.startsWith(HANDOFF_MESSAGE_PREFIX) ||
          run.userMessageId.startsWith(HANDOFF_WRITE_PREFIX))
          ? [run.id]
          : [],
      ),
    );
    const hold = restartHold(events, queued, handoffsCut);
    if (hold === undefined) return false;
    // Upstream's Resume: it checks again under the thread's lock, and one hold is resumed once.
    yield* orchestrator.dispatch({
      type: "queue.resume",
      commandId: CommandId.make(`command:system:resume-restart-hold:${threadId}:${hold}`),
      threadId,
    });
    const after = yield* projections.getThreadRecords(threadId, ["runs"]);
    const waiting = new Set(queued.map((run) => run.id));
    return after.runs.some(
      (run) => waiting.has(run.id) && run.status !== "queued" && run.status !== "cancelled",
    );
  });

  const threadIds = yield* projections.getRecoveryThreadIds("queued-runs");
  const started = yield* Effect.filter(threadIds, (threadId) =>
    resumeThread(threadId).pipe(
      Effect.catch((cause) =>
        Effect.logWarning("Could not resume a queue the restart held", { threadId, cause }).pipe(
          Effect.as(false),
        ),
      ),
    ),
  );
  if (started.length > 0)
    yield* Effect.logInfo("Started messages that stayed queued since the last stop", {
      threads: started.length,
    });
});

/** `layer` over the caller's projection store. */
export const layerOver = Layer.effectDiscard(
  Effect.gen(function* () {
    if ((yield* WorkAdmission.WorkAdmission).heldFromBoot) return;
    const lifecycle = yield* ServerLifecycleEvents.ServerLifecycleEvents;
    yield* forkParked(
      lifecycle.awaitReady.pipe(
        Effect.andThen(resumeHeldQueues),
        Effect.catch((cause) =>
          Effect.logWarning("Could not start the messages queued before this start", { cause }),
        ),
      ),
    );
  }),
);

/**
 * In `ForkLayers.layerRuntimeServices`. Ready comes after recovery and the update's held work. A
 * held server (`serve --hold-work`) starts nothing; its next start without the flag does.
 */
export const layer = layerOver.pipe(Layer.provide(ProjectionStore.layer));
