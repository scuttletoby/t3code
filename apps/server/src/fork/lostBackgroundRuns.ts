/**
 * Fork (issue 2824): when a session ends with the agent's own background work open, its thread and
 * the thread that waits for it each get one message naming what was lost. Read from the stored
 * events, with ids fixed by the ending, so a restart half-way neither drops nor repeats one.
 */
import {
  CommandId,
  type EnvironmentId,
  MessageId,
  type ProviderSessionId,
  type ProviderThreadId,
  type RunId,
  type ThreadId,
  TurnItemId,
} from "@t3tools/contracts/baseSchemas";
import {
  isOrchestrationV2WorkActive,
  isProviderNativeSubagentThread,
  type OrchestrationV2DelegatedFrom,
  type OrchestrationV2PendingBackgroundTask,
  type OrchestrationV2RestartCancelledBackgroundWork as Work,
  type OrchestrationV2Run,
  type OrchestrationV2StoredEvent,
  type OrchestrationV2ThreadShell,
  type OrchestrationV2TurnItem,
} from "@t3tools/contracts/orchestrationV2";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import { writeFileStringAtomically } from "@t3tools/shared/atomicWrite";
import { isPullRequestWatchTask } from "@t3tools/shared/orchestrationV2PendingBackgroundWork";
import { resolveProjectSettings } from "@t3tools/shared/projectSettings";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Latch from "effect/Latch";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";
import * as SqlClient from "effect/sql/SqlClient";

import * as ServerConfig from "../config.ts";
import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import { OrchestratorToolkit } from "../mcp/toolkits/orchestrator/tools.ts";
import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import {
  type BackgroundWorkLossCause,
  cancelledRosterTaskWork,
  cancelledTurnItemWork,
  isAwaitedWork,
  mergeRestartCancelledBackgroundWork,
} from "../orchestration-v2/RestartBackgroundNote.ts";
import { continueRestartedRun } from "../orchestration-v2/RestartContinuation.ts";
import * as RuntimeLayer from "../orchestration-v2/runtimeLayer.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import { forkParked } from "../serverActivation.ts";
import { ServerSettingsService } from "../serverSettings.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import * as WaitDelivery from "../waits/WaitDelivery.ts";
import * as WorkAdmission from "../workAdmission.ts";
import { admitSend } from "./agentSlotRoutes.ts";
import { RECOVERY_COMMAND_PREFIX } from "./handoff/recoveryCancels.ts";

/** One crash or settle writes several events; those this close together make one message. */
const GROUP_WINDOW = Duration.seconds(2);
/** Between two looks at an ending whose work still runs, or whose message is not through. */
const RETRY = Duration.seconds(15);
/** Longer than a session's close may take; work still running then outlived its session. */
const STILL_RUNNING = Duration.minutes(1);
/** A message nobody would take for this long is given up, with a warning in the log. */
const GIVE_UP = Duration.days(1);
/** How far back a thread's runs are read for its latest one. */
const RUNS_READ = 50;
/** Quiet events passed before the cursor is written again, so a restart replays few. */
const CURSOR_EVERY = 500;

/** Marks a lost run's work as awaited (`wakeOwn`): no loss of its own. */
const MARK_COMMAND = "server:lost-background-run:awaited:";

const WORK_ITEM_TYPES = ["command_execution", "dynamic_tool", "subagent"] as const;
const NOT_COMPLETED = [
  "pending",
  "running",
  "waiting",
  "interrupted",
  "failed",
  "cancelled",
] as const;

type Cause = BackgroundWorkLossCause | "stopped" | "closed";

interface Ending {
  readonly threadId: ThreadId;
  readonly sequence: number;
  readonly at: number;
  readonly cause: Cause;
  readonly runId?: RunId;
  /** Upstream's record of the loss, with what it recorded on the run before. */
  readonly recorded?: ReadonlyArray<Work>;
  readonly sessionId?: ProviderSessionId;
  readonly reason?: string | undefined;
}

interface Group {
  readonly threadId: ThreadId;
  readonly endings: Array<Ending>;
  readonly since: number;
  touched: number;
  /** Set once: later endings of the thread then make a new group. */
  work?: ReadonlyArray<Work>;
  waiterTold?: "told" | "unreachable";
}

const endingOf = ({ event, sequence, commandId }: OrchestrationV2StoredEvent): Ending | null => {
  const base = {
    threadId: event.threadId,
    sequence,
    at: DateTime.toEpochMillis(event.occurredAt),
  };
  if (event.type === "run.background-work-cancelled") {
    if (commandId?.startsWith(MARK_COMMAND)) return null;
    return {
      ...base,
      cause: commandId?.startsWith(RECOVERY_COMMAND_PREFIX) ? "server_restart" : "provider_exit",
      runId: event.payload.runId,
      recorded: event.payload.restartCancelledBackgroundWork,
    };
  }
  if (event.type === "provider-session.detached") {
    return {
      ...base,
      cause: "closed",
      sessionId: event.payload.providerSessionId,
      reason: event.payload.reason,
    };
  }
  return event.type === "turn-item.updated" && event.payload.type === "run_interrupt_request"
    ? { ...base, cause: "stopped" }
    : null;
};

const isUnexpected = (ending: Ending): ending is Ending & { cause: BackgroundWorkLossCause } =>
  ending.cause === "provider_exit" || ending.cause === "server_restart";

/** Upstream records a crashed command from the task list and from its item: named once. */
const namedOnce = (work: ReadonlyArray<Work>) =>
  work.filter(
    (entry) =>
      !work.some(
        (other) =>
          other !== entry &&
          other.kind === entry.kind &&
          other.label.startsWith(`${entry.label} (id `),
      ),
  );

const decodeJson = Schema.decodeUnknownEffect(Schema.fromJsonString(Schema.Unknown));

const MAX_NAMED = 10;
const listed = (work: ReadonlyArray<Work>) => [
  ...work.slice(0, MAX_NAMED).map((entry) => `- ${entry.kind}: ${entry.label}`),
  ...(work.length > MAX_NAMED ? [`- and ${work.length - MAX_NAMED} more`] : []),
];

const whyOf = (ending: Ending) => {
  switch (ending.cause) {
    case "provider_exit":
      return "the agent's process exited";
    case "server_restart":
      return "T3 Code restarted";
    case "stopped":
      return "the thread was stopped";
    case "closed":
      return `its session was closed (${ending.reason ?? "no reason given"})`;
  }
};

/** What told the waiting thread on another machine. */
type LinkedSend = (input: {
  readonly to: OrchestrationV2DelegatedFrom;
  readonly requestId: string;
  readonly text: string;
}) => Effect.Effect<"told" | "unreachable" | "retry">;

interface Cursor {
  /** Undefined at the first start with this service: nothing from before it is told. */
  readonly read: Effect.Effect<number | undefined>;
  readonly write: (sequence: number) => Effect.Effect<void>;
}

export const make = Effect.fn("LostBackgroundRuns.make")(function* (
  cursor: Cursor,
  sendLinked: LinkedSend,
  groupWindow: Duration.Input = GROUP_WINDOW,
) {
  const threads = yield* ThreadManagement.ThreadManagementService;
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const settings = yield* ServerSettingsService;
  const eventSink = yield* EventSink.EventSinkV2;
  const ids = yield* IdAllocator.IdAllocatorV2;
  const sql = yield* SqlClient.SqlClient;
  const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
  const delivery = yield* WaitDelivery.make(gate);
  const groupMs = Duration.toMillis(Duration.fromInputUnsafe(groupWindow));

  const pending = yield* Latch.make(false);
  let groups: Array<Group> = [];
  let seen = (yield* cursor.read) ?? (yield* eventSink.latestSequence());
  let written = -1;
  const saveCursor = Effect.suspend(() => {
    const open = groups.flatMap((group) => group.endings.map(({ sequence }) => sequence));
    const next = open.length === 0 ? seen : Math.min(...open) - 1;
    if (next === written) return Effect.void;
    written = next;
    return cursor.write(next);
  });
  // Written at once: the first start's own cursor must outlive a stop before any event.
  yield* saveCursor;

  // Untraced: it sees every stored event of the server.
  const see = Effect.fnUntraced(function* (stored: OrchestrationV2StoredEvent) {
    seen = Math.max(seen, stored.sequence);
    const ending = endingOf(stored);
    if (ending === null) {
      if (groups.length === 0 && seen - written >= CURSOR_EVERY) yield* saveCursor;
      return;
    }
    const now = yield* Clock.currentTimeMillis;
    const open = groups.find(
      (group) => group.threadId === ending.threadId && group.work === undefined,
    );
    if (open === undefined) {
      groups.push({ threadId: ending.threadId, endings: [ending], since: now, touched: now });
    } else {
      open.endings.push(ending);
      open.touched = now;
    }
    pending.openUnsafe();
  });

  /** The provider thread's task list as it was just before the ending. */
  const tasksBefore = Effect.fn("LostBackgroundRuns.tasksBefore")(function* (
    ending: Ending,
    providerThreadId: ProviderThreadId,
  ) {
    const [row] = yield* sql<{ readonly session: string | null; readonly tasks: string | null }>`
      SELECT json_extract(payload_json, '$.providerSessionId') AS session,
        json_extract(payload_json, '$.pendingBackgroundTasks') AS tasks
      FROM orchestration_events INDEXED BY idx_orchestration_events_agent_stream_sequence
      WHERE application_event_version = 2 AND aggregate_kind = 'thread'
        AND stream_id = ${ending.threadId} AND sequence < ${ending.sequence}
        AND event_type = 'provider-thread.updated'
        AND json_extract(payload_json, '$.id') = ${providerThreadId}
      ORDER BY sequence DESC
      LIMIT 1
    `;
    if (row?.tasks == null || (ending.sessionId !== undefined && row.session !== ending.sessionId))
      return [];
    const tasks = (yield* decodeJson(
      row.tasks,
    )) as ReadonlyArray<OrchestrationV2PendingBackgroundTask>;
    return tasks.filter((task) => !isPullRequestWatchTask(task));
  });

  /** What a stop or a close ended; null while some of it still runs. */
  const endedBy = Effect.fn("LostBackgroundRuns.endedBy")(function* (ending: Ending) {
    const { providerThreads, runs, turnItems } = yield* threads.getThreadRecords(
      ending.threadId,
      ["providerThreads", "runs", "turnItems"],
      { turnItemTypes: [...WORK_ITEM_TYPES], turnItemStatuses: [...NOT_COMPLETED] },
    );
    const roots = providerThreads.filter(
      (thread) =>
        thread.ownerNodeId === null &&
        (ending.sessionId === undefined || thread.providerSessionId === ending.sessionId),
    );
    const tasks = (yield* Effect.forEach(roots, (root) => tasksBefore(ending, root.id))).flat();
    const completed =
      tasks.length === 0
        ? []
        : (yield* threads.getThreadRecords(ending.threadId, ["turnItems"], {
            turnItemTypes: [...WORK_ITEM_TYPES],
            turnItemStatuses: ["completed"],
          })).turnItems;
    const listedNow = new Set(
      roots.flatMap((root) => (root.pendingBackgroundTasks ?? []).map((task) => task.taskId)),
    );
    const rootIds = new Set(roots.map((root) => root.id));
    /** Ended by the ending, not on its own before or during it. */
    const cutOff = (item: OrchestrationV2TurnItem) =>
      item.status !== "completed" &&
      !(item.type === "command_execution" && item.exitCode !== undefined) &&
      item.completedAt !== null &&
      DateTime.toEpochMillis(item.completedAt) >= ending.at;

    const work: Array<Work> = [];
    const taken = new Set<string>();
    let running = false;
    for (const task of tasks) {
      const item = [...turnItems, ...completed].find((candidate) => {
        const nativeId = candidate.nativeItemRef?.nativeId;
        return nativeId != null && (nativeId === task.taskId || nativeId === task.nativeItemId);
      });
      if (item !== undefined) taken.add(item.id);
      if (
        item === undefined ? listedNow.has(task.taskId) : isOrchestrationV2WorkActive(item.status)
      )
        running = true;
      else if (item === undefined || cutOff(item)) work.push(cancelledRosterTaskWork(task));
    }
    const runById = new Map(runs.map((run) => [run.id, run]));
    for (const item of turnItems) {
      const run = item.runId === null ? undefined : runById.get(item.runId);
      if (
        taken.has(item.id) ||
        item.providerThreadId == null ||
        !rootIds.has(item.providerThreadId) ||
        (item.type === "subagent" && item.origin !== "provider_native") ||
        // A call its own turn was still waiting for is that turn's, not background work.
        run?.completedAt == null ||
        DateTime.toEpochMillis(run.completedAt) > ending.at ||
        DateTime.toEpochMillis(item.startedAt ?? item.updatedAt) > ending.at
      )
        continue;
      if (isOrchestrationV2WorkActive(item.status)) running = true;
      else if (cutOff(item)) {
        const lost = cancelledTurnItemWork(item);
        if (lost !== undefined) work.push(lost);
      }
    }
    return { work, running };
  });

  /** Upstream repeats a run's earlier losses in each record; those were told then. */
  const newlyRecorded = Effect.fn("LostBackgroundRuns.newlyRecorded")(function* (ending: Ending) {
    const earlier = yield* threads
      .streamStoredEventsFrom({
        threadId: ending.threadId,
        afterSequence: 0,
        throughSequence: ending.sequence - 1,
        eventType: "run.background-work-cancelled",
      })
      .pipe(
        Stream.runFold(
          (): ReadonlyArray<Work> => [],
          (all, { event }) =>
            event.type === "run.background-work-cancelled" && event.payload.runId === ending.runId
              ? mergeRestartCancelledBackgroundWork(
                  all,
                  event.payload.restartCancelledBackgroundWork,
                )
              : all,
        ),
      );
    return mergeRestartCancelledBackgroundWork(earlier, ending.recorded ?? []).slice(
      earlier.length,
    );
  });

  /** One notice in the thread, without a turn; the same id again replaces it. */
  const notice = Effect.fn("LostBackgroundRuns.notice")(function* (
    threadId: ThreadId,
    key: string,
    message: string,
  ) {
    const { runs } = yield* threads.getThreadRecords(threadId, ["runs"], {
      latestRunLimit: RUNS_READ,
    });
    const run = runs.reduce<OrchestrationV2Run | undefined>(
      (latest, candidate) =>
        candidate.startedAt !== null && (latest === undefined || candidate.ordinal > latest.ordinal)
          ? candidate
          : latest,
      undefined,
    );
    const now = yield* DateTime.now;
    yield* eventSink.write({
      events: [
        {
          id: yield* ids.allocate.event({ threadId }),
          type: "turn-item.updated",
          threadId,
          ...(run === undefined ? {} : { runId: run.id }),
          // The thread's activity time stays: a settled thread is not work again.
          cleanup: true,
          occurredAt: now,
          payload: {
            id: TurnItemId.make(`turn-item:lost-background-run:${key}`),
            threadId,
            runId: run?.id ?? null,
            nodeId: null,
            providerThreadId: null,
            providerTurnId: null,
            nativeItemRef: null,
            parentItemId: null,
            // EventSink allocates the real position, after the run's existing items.
            ordinal: 0,
            status: "completed",
            title: "Background run lost",
            startedAt: now,
            completedAt: now,
            updatedAt: now,
            type: "system_notice",
            level: "warning",
            message,
          },
        },
      ],
    });
  });

  const isOpen = (shell: OrchestrationV2ThreadShell | null): shell is OrchestrationV2ThreadShell =>
    shell !== null && shell.deletedAt === null && shell.archivedAt === null;

  /** Tells the thread that delegated this one, unless its task's own result still comes. */
  const tellWaiter = Effect.fn("LostBackgroundRuns.tellWaiter")(function* (
    shell: OrchestrationV2ThreadShell,
    ending: Ending,
    key: string,
    work: ReadonlyArray<Work>,
  ) {
    const text = [
      `The task you delegated in thread ${shell.id} ("${shell.title}") lost this background work before it finished, because ${whyOf(ending)}. It will not report back:`,
      ...listed(work),
      "Read that thread, then start again what you still need.",
    ].join("\n");
    const { parentThreadId } = shell.lineage;
    if (
      shell.lineage.relationshipToParent === "subagent" &&
      parentThreadId !== null &&
      !isProviderNativeSubagentThread(shell)
    ) {
      const { subagents } = yield* threads.getThreadRecords(parentThreadId, ["subagents"], {
        subagentChildThreadIds: [shell.id],
      });
      const tasks = subagents.filter(
        (task) => task.childThreadId === shell.id && task.origin === "app_owned",
      );
      // A task still open, or one that ended badly, says so in its own result.
      if (
        !tasks.some((task) => task.status === "completed") ||
        tasks.some(
          (task) =>
            task.completedAt === null || DateTime.toEpochMillis(task.completedAt) > ending.at,
        )
      )
        return "told" as const;
      const parent = yield* threads.getThreadShell(parentThreadId);
      if (!isOpen(parent)) return "told" as const;
      if (parent.settledOverride === "settled") {
        yield* notice(parentThreadId, `${key}:waiter`, text);
        return "told" as const;
      }
      const sent = yield* delivery.deliver({
        threadId: parentThreadId,
        messageId: `message:lost-background-run:${key}`,
        commandId: `server:lost-background-run:${key}`,
        text,
      });
      switch (sent.type) {
        case "delivered":
        case "gone":
          return "told" as const;
        case "stopped":
        case "rejected":
          yield* notice(parentThreadId, `${key}:waiter`, text);
          return "told" as const;
        case "retry":
        case "waitsForSlot":
          return "retry" as const;
      }
    }
    if (shell.delegatedFrom == null) return "told" as const;
    // Its machine follows the task's latest run, so a run that is open or ended badly shows there.
    const { runs } = yield* threads.getThreadRecords(shell.id, ["runs"], {
      latestRunLimit: RUNS_READ,
    });
    const run = runs
      .filter(
        (candidate) =>
          candidate.startedAt !== null && DateTime.toEpochMillis(candidate.startedAt) <= ending.at,
      )
      .toSorted((a, b) => b.ordinal - a.ordinal)[0];
    if (
      run?.status !== "completed" ||
      run.completedAt === null ||
      DateTime.toEpochMillis(run.completedAt) > ending.at ||
      work.some(isAwaitedWork)
    )
      return "told" as const;
    return yield* sendLinked({
      to: shell.delegatedFrom,
      requestId: `lost-background-run:${key}`,
      text,
    });
  });

  /**
   * Upstream's own continuation, which wakes only for awaited work, so this run's lost work is
   * marked awaited first: its checks, loop limit, setting, message id and text stay upstream's.
   */
  const wakeOwn = Effect.fn("LostBackgroundRuns.wakeOwn")(function* (
    shell: OrchestrationV2ThreadShell,
    ending: Ending & { cause: BackgroundWorkLossCause },
    work: ReadonlyArray<Work>,
  ) {
    const { runs } = yield* threads.getThreadRecords(shell.id, ["runs"]);
    const run = runs.find((candidate) => candidate.id === ending.runId);
    if (run === undefined) return "no" as const;
    const messageId = MessageId.make(`message:restart-continuation:${run.id}`);
    const woken = threads
      .getMessagesById(shell.id, [messageId])
      .pipe(Effect.map((messages) => messages.has(messageId)));
    const upstreamDone = yield* orchestrator
      .awaitRestartContinuation(run)
      .pipe(Effect.timeoutOption(RETRY));
    if (Option.isNone(upstreamDone)) return "retry" as const;
    if (yield* woken) return "woken" as const;
    // Upstream declined its own wake, or would decline this one: nothing is marked for it.
    const { continueThreadsAfterServerUpdate } = resolveProjectSettings(
      yield* settings.getSettings,
      shell.projectId,
    ).settings;
    if (
      work.some(isAwaitedWork) ||
      shell.settledOverride === "settled" ||
      shell.snoozedUntil != null ||
      !continueThreadsAfterServerUpdate
    )
      return "no" as const;
    const slot = yield* admitSend(gate, {
      callerThreadId: shell.id,
      threadId: shell.id,
      instanceId: shell.modelSelection.instanceId,
      keepsHeld: true,
      place: { key: `lost-background-run:${run.id}` },
    });
    if (slot.type === "refuse") return "retry" as const;
    // Marked on the run, as the orchestrator checks the record again when the wake is sent.
    yield* eventSink.write({
      commandId: CommandId.make(`${MARK_COMMAND}${run.id}`),
      events: [
        {
          id: yield* ids.allocate.event({ threadId: shell.id }),
          type: "run.background-work-cancelled",
          threadId: shell.id,
          runId: run.id,
          providerInstanceId: run.providerInstanceId,
          cleanup: true,
          occurredAt: yield* DateTime.now,
          payload: {
            runId: run.id,
            restartCancelledBackgroundWork: (run.restartCancelledBackgroundWork ?? []).map(
              (entry) => ({ ...entry, awaited: true as const }),
            ),
          },
        },
      ],
    });
    yield* continueRestartedRun({
      threadId: shell.id,
      sourceRunId: run.id,
      cause: ending.cause,
    }).pipe(
      Effect.provideService(ThreadManagement.ThreadManagementService, threads),
      Effect.provideService(ServerSettingsService, settings),
    );
    return (yield* woken) ? ("woken" as const) : ("no" as const);
  });

  /** True once nothing is left to do for the group. */
  const settle = Effect.fn("LostBackgroundRuns.settle")(function* (group: Group) {
    const now = yield* Clock.currentTimeMillis;
    if (group.work === undefined) {
      if (now - group.touched < groupMs) return false;
      const lost: Array<ReadonlyArray<Work>> = [];
      let running = false;
      for (const ending of group.endings) {
        if (isUnexpected(ending)) {
          lost.push(yield* newlyRecorded(ending));
          continue;
        }
        const ended = yield* endedBy(ending);
        running ||= ended.running;
        lost.push(ended.work);
      }
      if (running && now - group.since < Duration.toMillis(STILL_RUNNING)) return false;
      group.work = namedOnce(mergeRestartCancelledBackgroundWork(...lost));
    }
    const { work } = group;
    if (work.length === 0) return true;
    const shell = yield* threads.getThreadShell(group.threadId);
    if (shell === null || shell.deletedAt !== null) return true;
    const key = `${group.threadId}:${group.endings[0]!.sequence}`;
    const unexpected = group.endings.findLast(isUnexpected);
    const ending = unexpected ?? group.endings.at(-1)!;
    if (group.waiterTold === undefined) {
      const told = yield* tellWaiter(shell, group.endings[0]!, key, work);
      if (told === "retry") return false;
      group.waiterTold = told;
    }
    if (shell.archivedAt !== null) return true;
    if (unexpected !== undefined) {
      const wake = yield* wakeOwn(shell, unexpected, work);
      if (wake === "retry") return false;
      if (wake === "woken") return true;
    }
    yield* notice(
      group.threadId,
      key,
      [
        `This background work was lost before it finished, because ${whyOf(ending)}. It will not report back:`,
        ...listed(work),
        ...(group.waiterTold === "unreachable"
          ? [
              "The thread that delegated this task is on a machine this one is not linked to, so it was not told.",
            ]
          : []),
      ].join("\n"),
    );
    return true;
  });

  const tick = Effect.gen(function* () {
    const now = yield* Clock.currentTimeMillis;
    for (const group of groups) {
      const done = yield* settle(group).pipe(
        Effect.catchCause((cause) =>
          Effect.logWarning("a lost background run could not be told yet", {
            threadId: group.threadId,
            cause,
          }).pipe(Effect.as(false)),
        ),
      );
      const givenUp = !done && now - group.since > Duration.toMillis(GIVE_UP);
      if (givenUp) {
        yield* Effect.logWarning("a lost background run was never told", {
          threadId: group.threadId,
          work: group.work,
        });
      }
      if (done || givenUp) groups = groups.filter((other) => other !== group);
    }
    yield* saveCursor;
  });

  /** Reads the events on from the cursor; a broken stream is read again from where it was. */
  const follow = Effect.gen(function* () {
    while (true) {
      yield* Effect.suspend(() =>
        threads
          .streamStoredEventsFrom({ afterSequence: seen })
          .pipe(Stream.runForEach((stored) => see(stored))),
      ).pipe(
        Effect.catchCause((cause) =>
          Effect.logWarning("lost background runs: the events could not be read", { cause }),
        ),
      );
      yield* Effect.sleep(RETRY);
    }
  });

  const run = Effect.gen(function* () {
    yield* Effect.forkScoped(follow);
    while (true) {
      yield* pending.await;
      const waiting = groups.some((group) => group.work !== undefined);
      yield* Effect.sleep(waiting ? RETRY : GROUP_WINDOW);
      yield* tick;
      if (groups.length === 0) pending.closeUnsafe();
    }
  });

  return { see, tick, run };
});

/** The cursor's file in the server's state folder. */
const CURSOR_FILE = "lost-background-runs.json";

const makeCursor = Effect.gen(function* () {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const filePath = path.join((yield* ServerConfig.ServerConfig).stateDir, CURSOR_FILE);
  return {
    read: fs.readFileString(filePath).pipe(
      Effect.flatMap(decodeJson),
      Effect.map((file) => {
        const value = (file as { readonly sequence?: unknown }).sequence;
        return typeof value === "number" ? value : undefined;
      }),
      Effect.catchCause(() => Effect.undefined),
    ),
    write: (sequence) =>
      writeFileStringAtomically({ filePath, contents: `${JSON.stringify({ sequence })}\n` }).pipe(
        Effect.provideService(FileSystem.FileSystem, fs),
        Effect.provideService(Path.Path, path),
        Effect.catch((error) =>
          Effect.logWarning("the lost background runs' cursor was not written", { error }),
        ),
      ),
  } satisfies Cursor;
});

const makeLinkedSend = Effect.gen(function* () {
  const forwarding = yield* PeerForwarding.PeerForwarding;
  const environmentId: EnvironmentId = yield* (yield* ServerEnvironment.ServerEnvironment)
    .getEnvironmentId;
  // The server itself sends, not an agent: no thread, no client.
  const scope = {
    environmentId,
    requestNamespace: "lost-background-runs",
    thread: undefined,
    client: undefined,
    capabilities: new Set(["orchestration" as const]),
    issuedAt: 0,
  };
  return Effect.fn("LostBackgroundRuns.sendLinked")(
    function* ({ to, requestId, text }: Parameters<LinkedSend>[0]) {
      const { links } = yield* forwarding.links(scope);
      if (!links.some((link) => link.environmentId === to.environmentId)) {
        return "unreachable" as const;
      }
      return yield* forwarding
        .call(scope, OrchestratorToolkit.tools.t3_thread_send, to.environmentId, {
          threadId: to.threadId,
          message: text,
          mode: "queue",
          clientRequestId: requestId,
        })
        .pipe(
          Effect.as("told" as const),
          Effect.catchIf(
            // Archived or gone there: nobody is left to tell.
            ({ code }) => code === "thread_not_found" || code === "thread_not_sendable",
            () => Effect.succeed("told" as const),
          ),
          Effect.catchIf(
            ({ code }) => code === "capability_denied" || code === "invalid_request",
            () => Effect.succeed("unreachable" as const),
          ),
        );
    },
    Effect.orElseSucceed(() => "retry" as const),
  ) satisfies LinkedSend;
});

/** In the routes, which have the links. A held server (`serve --hold-work`) starts no turns. */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    if ((yield* WorkAdmission.WorkAdmission).heldFromBoot) return;
    const service = yield* make(yield* makeCursor, yield* makeLinkedSend);
    yield* forkParked(service.run);
  }),
).pipe(
  Layer.provide(
    Layer.mergeAll(
      SlotGate.layer,
      CommandReceiptStore.layerFromApplicationReceipts,
      RuntimeLayer.layerEventSink,
      IdAllocator.layer,
    ),
  ),
);
