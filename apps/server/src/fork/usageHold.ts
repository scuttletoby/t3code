/**
 * Fork (issue 3116): a typed message to a thread whose account is known to be out of usage waits in
 * that thread's queue and goes once, by itself, when the usage is back. The reason is stored on its
 * run (`usageHold`), so a restart finds it again and every client can show it. Asked through
 * threadQueueGate.ts, under the thread's lock. Docs: docs/fork/usage-hold.md.
 */
import {
  CommandId,
  type ModelSelection,
  type OrchestrationV2ConversationMessage,
  type OrchestrationV2Run,
  type OrchestrationV2ServerCommand,
  parseGoalCommand,
  type RunId,
  type ServerProvider,
  type ThreadId,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import {
  latestExecutedRun,
  latestRootProviderFailure,
} from "@t3tools/shared/orchestrationV2ThreadError";
import { exhaustedUsageWindow } from "@t3tools/shared/usageLimits";
import * as Clock from "effect/Clock";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";

import { isActiveRun, isNativeMaintenanceCommand } from "../orchestration-v2/CommandPolicy.ts";
import * as EventSink from "../orchestration-v2/EventSink.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import { queuedRunsInDeliveryOrder } from "../orchestration-v2/QueuedRunOrder.ts";
import { ProviderRegistry } from "../provider/ProviderRegistry.ts";
import * as Scheduler from "../scheduling/Scheduler.ts";
import { forkParked } from "../serverActivation.ts";
import * as ServerSettings from "../serverSettings.ts";
import { WORK_ITEMS } from "./limitResumeHold.ts";
import { spentUntil } from "./spentAccountHold.ts";
import {
  layer as ThreadQueueGateLayer,
  type ThreadAccountHold,
  ThreadQueueGate,
} from "./threadQueueGate.ts";
import { typed, typedSend } from "./typedQueue.ts";
import { waitsForUsage } from "./usageHoldRun.ts";

/** Automatic work on the account lets a typed message go first for this long after the reset. */
const TYPED_FIRST_MS = 30_000;
/** What could not start (paused, archived) or be read is tried again, less and less often. */
const ASK_AGAIN_MS = 5_000;
const ASK_AGAIN_MAX_MS = 5 * 60_000;

type Hold = NonNullable<OrchestrationV2Run["usageHold"]>;
type Send = Extract<OrchestrationV2ServerCommand, { type: "message.dispatch" }>;
type Selection = Pick<ModelSelection, "instanceId" | "model">;

/** What the provider said when it refused a message that had waited before. */
interface Refusal {
  readonly atMs: number;
  readonly resetsAt: string;
}

/** A thread's first waiting message, kept to see when its usage changes. */
interface Waiting {
  readonly hold: Hold;
  readonly refusal: Refusal | undefined;
  readonly dueSinceMs: number | null;
  readonly askAtMs: number;
  readonly asks: number;
}

/** A part of the work a restart left. */
interface Leftover {
  readonly work: Effect.Effect<
    void,
    ProjectionStore.ProjectionStoreV2Error | Orchestrator.OrchestratorV2Error
  >;
  readonly askAtMs: number;
  readonly asks: number;
}

const ms = (at: DateTime.Utc) => DateTime.toEpochMillis(at);
/** When to try again after `asks` tries. */
const nextAsk = (nowMs: number, asks: number) =>
  nowMs + Math.min(ASK_AGAIN_MAX_MS, ASK_AGAIN_MS * 2 ** asks);
const ahead = (at: string, nowMs: number) => Date.parse(at) > nowMs;

/**
 * Until when the account is known to be out of usage for the model; `null`: it is not known to be.
 * The newest word wins. A reading that failed or is not there yet after a restart says nothing, so
 * it starts no wait, and one that began on a real reading goes on until that reading's own reset.
 */
function holdFor(
  providers: ReadonlyArray<ServerProvider>,
  { instanceId, model }: Selection,
  nowMs: number,
  before?: Hold,
  refusal?: Refusal,
): Hold | null {
  const provider = providers.find((one) => one.instanceId === instanceId);
  const until = (resetsAt: string): Hold => ({
    instanceId,
    model,
    name: provider?.displayName ?? (before?.instanceId === instanceId ? before.name : instanceId),
    resetsAt,
  });
  const reading = provider?.usageLimits;
  const known = reading !== undefined && reading.unavailable === undefined;
  const spent = spentUntil(provider, model, nowMs);
  if (spent !== null) return until(spent.resetsAt);
  if (
    refusal !== undefined &&
    ahead(refusal.resetsAt, nowMs) &&
    !(known && Date.parse(reading.checkedAt) > refusal.atMs)
  )
    return until(refusal.resetsAt);
  return !known &&
    before?.instanceId === instanceId &&
    before.model === model &&
    ahead(before.resetsAt, nowMs)
    ? before
    : null;
}

const sameHold = (left: Hold | undefined, right: Hold | null) =>
  left?.instanceId === right?.instanceId &&
  left?.model === right?.model &&
  left?.name === right?.name &&
  left?.resetsAt === right?.resetsAt;

/** A person's message that costs usage: compacting, signing out and `/goal` commands do not wait. */
const costsUsage = (message: Send | OrchestrationV2ConversationMessage) =>
  !isNativeMaintenanceCommand(message) && parseGoalCommand(message) === null;

const make = Effect.gen(function* () {
  const gate = yield* ThreadQueueGate;
  const orchestrator = yield* Orchestrator.OrchestratorV2;
  const store = yield* ProjectionStore.ProjectionStoreV2;
  const sink = yield* EventSink.EventSinkV2;
  const ids = yield* IdAllocator.IdAllocatorV2;
  const registry = yield* ProviderRegistry;
  const settings = yield* ServerSettings.ServerSettingsService;
  const scheduler = yield* Scheduler.Scheduler;

  const waiting = new Map<ThreadId, Waiting>();
  /** Messages being sent now, by id, and whether they were held. */
  const sending = new Map<string, { readonly command: Send; held: boolean }>();
  /** Messages a person just sent anyway, while that command runs. */
  const anyway = new Set<RunId>();
  /** What the last ask of a thread's queue let go. */
  const pastLimit = new Map<ThreadId, RunId>();
  const first = new Map<ThreadId, RunId>();

  const track = (threadId: ThreadId, hold: Hold, refusal?: Refusal) =>
    waiting.set(threadId, { hold, refusal, dueSinceMs: null, askAtMs: 0, asks: 0 });

  const write = Effect.fn("UsageHold.write")(function* (
    run: OrchestrationV2Run,
    hold: Hold | null,
  ) {
    if (sameHold(run.usageHold, hold)) return;
    const { usageHold: _, ...rest } = run;
    yield* sink.write({
      events: [
        {
          id: yield* ids.allocate.event({ threadId: run.threadId }),
          type: "run.updated",
          threadId: run.threadId,
          runId: run.id,
          providerInstanceId: run.providerInstanceId,
          occurredAt: yield* DateTime.now,
          payload: hold === null ? rest : { ...rest, usageHold: hold },
        },
      ],
    });
  });

  /** The usage limit the thread's last run stopped on, if it did. */
  const readLimit = Effect.fn("UsageHold.readLimit")(function* (
    threadId: ThreadId,
    runs: ReadonlyArray<OrchestrationV2Run>,
  ) {
    const run = latestExecutedRun(runs);
    if (run?.status !== "failed") return null;
    const { turnItems } = yield* store.getThreadRecords(threadId, ["turnItems"], {
      turnItemTypes: ["error"],
      turnItemRunIds: [run.id],
    });
    const failure = latestRootProviderFailure(run, turnItems);
    return failure?.class === "usage_limit" ? { run, failure } : null;
  });

  const holdsSend = Effect.fn("UsageHold.holdsSend")(function* (threadId: ThreadId, id: string) {
    const entry = sending.get(id);
    if (entry === undefined) return false;
    const nowMs = yield* Clock.currentTimeMillis;
    const selection =
      entry.command.modelSelection ?? (yield* store.getThread(threadId)).modelSelection;
    // The queue was asked just before: what still waits there on this account goes first.
    entry.held =
      waiting.get(threadId)?.hold.instanceId === selection.instanceId ||
      holdFor(yield* registry.getProviders, selection, nowMs) !== null;
    return entry.held;
  });

  const holdsRun = Effect.fn("UsageHold.holdsRun")(function* (
    run: OrchestrationV2Run,
    runs: ReadonlyArray<OrchestrationV2Run>,
  ) {
    const { threadId } = run;
    if (anyway.has(run.id)) {
      pastLimit.set(threadId, run.id);
      return false;
    }
    const nowMs = yield* Clock.currentTimeMillis;
    const providers = yield* registry.getProviders;
    const queued = runs.filter((one) => one.status === "queued");
    const last = latestExecutedRun(runs);
    // The usual case reads nothing: no message waits and no account is out of usage.
    if (
      last?.usageHold === undefined &&
      !queued.some(waitsForUsage) &&
      !providers.some((provider) => exhaustedUsageWindow(provider, nowMs) !== undefined)
    )
      return false;
    const { thread, messages } = yield* store.getThreadRecords(threadId, ["messages"], {
      messageIds: queued.map((one) => one.userMessageId),
      messageRoles: ["user"],
    });
    const messageOf = (one: OrchestrationV2Run) =>
      messages.find((message) => message.id === one.userMessageId);
    const byPerson = (one: OrchestrationV2Run) => {
      const message = messageOf(one);
      return (
        one.queueHeld !== true && message !== undefined && typed(message) && costsUsage(message)
      );
    };
    const selectionOf = (one: OrchestrationV2Run) => {
      const message = messageOf(one);
      return message?.followsThreadSelection === true ||
        message?.delegatedCompletion !== undefined ||
        message?.notification !== undefined
        ? thread.modelSelection
        : one.modelSelection;
    };
    const limit = yield* readLimit(threadId, runs);
    const refusal: Refusal | undefined =
      limit?.run.usageHold !== undefined &&
      limit.run.completedAt !== null &&
      typeof limit.failure.resetAt === "string"
        ? { atMs: ms(limit.run.completedAt), resetsAt: limit.failure.resetAt }
        : undefined;
    const holdOf = (one: OrchestrationV2Run) => {
      const selection = selectionOf(one);
      return holdFor(
        providers,
        selection,
        nowMs,
        one.usageHold,
        limit?.run.providerInstanceId === selection.instanceId ? refusal : undefined,
      );
    };
    const ordered = queuedRunsInDeliveryOrder({ runs, messages });

    if (!byPerson(run)) {
      const typedRun = ordered.find((one) => waitsForUsage(one) && byPerson(one));
      if (typedRun === undefined) return false;
      if (holdOf(typedRun) !== null) return holdOf(run) !== null;
      first.set(threadId, typedRun.id);
      pastLimit.set(threadId, typedRun.id);
      waiting.delete(threadId);
      return true;
    }

    // Sent before the turn stopped: if that was on the limit, the turn resumes by itself first, and
    // the queue behind it goes on as it always did. The turn's end asks before its failure is
    // stored: the old rule decides then, and `stopped` asks again.
    if (
      run.usageHold === undefined &&
      last?.status === "failed" &&
      last.completedAt !== null &&
      ms(run.requestedAt) < ms(last.completedAt)
    ) {
      if (limit === null) return false;
      const recovery = thread.limitRecovery;
      const resumes =
        recovery?.runId === limit.run.id
          ? recovery.autoResume === true
          : (yield* settings.getSettings).autoResumeLimitedThreads;
      if (resumes) return false;
    }

    const hold = holdOf(run);
    if (hold === null) {
      waiting.delete(threadId);
      if (run.usageHold !== undefined) pastLimit.set(threadId, run.id);
      return false;
    }
    for (const one of ordered) if (byPerson(one)) yield* write(one, holdOf(one));
    track(threadId, hold, refusal);
    return true;
  });

  const hold: ThreadAccountHold = {
    holds: (threadId, send, runs) =>
      Effect.suspend(() => {
        pastLimit.delete(threadId);
        first.delete(threadId);
        return "status" in send ? holdsRun(send, runs) : holdsSend(threadId, send.userMessageId);
      }).pipe(
        // Records that cannot be read hold nothing: the message goes as it always did.
        Effect.catch((cause) =>
          Effect.logWarning("could not check whether a typed message waits for usage", {
            threadId,
            cause,
          }).pipe(Effect.as(false)),
        ),
      ),
    goesFirst: (run) => first.get(run.threadId) === run.id,
    startsPastLimit: (run) => pastLimit.get(run.threadId) === run.id,
    sentAnyway: (run) => run.usageHold !== undefined && anyway.has(run.id),
    around: (incoming, dispatch) => {
      const command = incoming as OrchestrationV2ServerCommand;
      switch (command.type) {
        case "message.dispatch": {
          if (!typedSend(command) || !costsUsage(command)) return dispatch;
          const entry = { command, held: false };
          return Effect.suspend(() => {
            sending.set(command.messageId, entry);
            return dispatch;
          }).pipe(
            Effect.ensuring(Effect.sync(() => sending.delete(command.messageId))),
            // The queue's own ask stores why it waits.
            Effect.tap(() => (entry.held ? gate.ask(command.threadId) : Effect.void)),
          );
        }
        case "queued-run.start":
          return Effect.suspend(() => {
            anyway.add(command.runId);
            return dispatch;
          }).pipe(Effect.ensuring(Effect.sync(() => anyway.delete(command.runId))));
        case "queued-run.edit":
        case "queued-run.cancel":
        case "queued-run.reorder":
          return dispatch.pipe(
            Effect.tap(() =>
              waiting.has(command.threadId) ? gate.ask(command.threadId) : Effect.void,
            ),
          );
        default:
          return dispatch;
      }
    },
    typedFirst: Effect.fn("UsageHold.typedFirst")(function* (instanceIds) {
      if (waiting.size === 0) return false;
      const nowMs = yield* Clock.currentTimeMillis;
      const providers = yield* registry.getProviders;
      return waiting
        .values()
        .some(
          (one) =>
            instanceIds.has(one.hold.instanceId) &&
            holdFor(providers, one.hold, nowMs, one.hold, one.refusal) === null &&
            (one.dueSinceMs === null || nowMs - one.dueSinceMs < TYPED_FIRST_MS),
        );
    }),
  };

  const readWaiting = Effect.fn("UsageHold.readWaiting")(function* (threadId: ThreadId) {
    const { thread, runs } = yield* store.getThreadRecords(threadId, ["runs"], {
      runStatuses: ["queued"],
    });
    return thread.archivedAt === null && thread.deletedAt === null
      ? runs.find(waitsForUsage)
      : undefined;
  });

  /** Asks the queue of every thread whose message may go now, or whose reset moved. */
  const sweep = Effect.fn("UsageHold.sweep")(function* () {
    if (waiting.size === 0) return;
    const nowMs = yield* Clock.currentTimeMillis;
    const providers = yield* registry.getProviders;
    for (const [threadId, one] of waiting) {
      const now = holdFor(providers, one.hold, nowMs, one.hold, one.refusal);
      // The moment it comes due is never put off by earlier tries.
      const comesDue = now === null && one.dueSinceMs === null;
      if ((nowMs < one.askAtMs && !comesDue) || sameHold(one.hold, now)) continue;
      // Noted before the read: a thread that cannot be read is tried again later, and does not keep
      // automatic work on its account waiting.
      const asked: Waiting = {
        ...one,
        dueSinceMs: comesDue ? nowMs : one.dueSinceMs,
        askAtMs: nextAsk(nowMs, one.asks),
        asks: one.asks + 1,
      };
      waiting.set(threadId, asked);
      yield* readWaiting(threadId).pipe(
        Effect.flatMap((run) => {
          if (run !== undefined) return gate.ask(threadId);
          if (waiting.get(threadId) === asked) waiting.delete(threadId);
          return Effect.void;
        }),
        Effect.catch((cause) =>
          Effect.logWarning("could not read a thread whose message waits for usage", {
            threadId,
            cause,
          }),
        ),
      );
    }
  });

  /**
   * A message that had waited and hit the limit before the agent did anything goes back to the
   * queue: the same message, moved by one command with a fixed id, so it is there once.
   */
  const holdAgain = Effect.fn("UsageHold.holdAgain")(function* (threadId: ThreadId, runId: RunId) {
    const { thread, runs } = yield* store.getThreadRecords(threadId, ["runs"], {
      runStatuses: ["queued", "preparing", "starting", "running", "waiting"],
      includeLatestExecutedRun: true,
    });
    if (thread.archivedAt !== null || thread.deletedAt !== null || runs.some(isActiveRun)) return;
    const limit = yield* readLimit(threadId, runs);
    if (limit?.run.id !== runId || limit.run.usageHold === undefined) return;
    const { run, failure } = limit;
    const { turnItems } = yield* store.getThreadRecords(threadId, ["turnItems"], {
      turnItemRunIds: [runId],
      turnItemTypes: WORK_ITEMS,
    });
    if (turnItems.length > 0) return;
    const message = (yield* store.getMessagesById(threadId, [run.userMessageId])).get(
      run.userMessageId,
    );
    if (message === undefined || message.runId !== runId || !typed(message)) return;
    // Its turn did nothing that could be resumed; the message itself goes at the reset.
    if (typeof failure.resetAt === "string")
      yield* orchestrator.dispatch({
        type: "thread.metadata.update",
        commandId: CommandId.make(`command:usage-hold:resume-off:${runId}`),
        threadId,
        limitRecovery: { runId, resetAt: failure.resetAt, autoResume: false },
      });
    yield* orchestrator.dispatch({
      type: "message.dispatch",
      commandId: CommandId.make(`command:usage-hold:again:${runId}`),
      threadId,
      messageId: message.id,
      steerFollowUpOfRunId: runId,
      steerFollowUpAfterRunOrdinal: run.ordinal - 1,
      modelSelection: run.modelSelection,
      text: message.text,
      ...(message.context ? { context: message.context } : {}),
      attachments: message.attachments,
      dispatchMode: { type: "queue_after_active" },
      createdBy: message.createdBy,
      creationSource: message.creationSource,
    });
  });
  /** A turn failed: a message that had waited goes back; what was queued behind it is asked again. */
  const stopped = (threadId: ThreadId, { id, usageHold }: OrchestrationV2Run) =>
    usageHold !== undefined
      ? holdAgainLogged(threadId, id)
      : store.getThreadRecords(threadId, ["runs"], { includeLatestExecutedRun: true }).pipe(
          Effect.flatMap(({ runs }) => readLimit(threadId, runs)),
          Effect.flatMap((limit) => (limit?.run.id === id ? gate.ask(threadId) : Effect.void)),
          Effect.ignore,
        );
  const holdAgainLogged = (threadId: ThreadId, runId: RunId) =>
    holdAgain(threadId, runId).pipe(
      Effect.catch((cause) =>
        Effect.logWarning("could not put a refused message back in the queue", {
          threadId,
          runId,
          cause,
        }),
      ),
    );

  /** What the last stop left, in parts: one that fails is tried again and stops no other. */
  const left = new Map<string, Leftover>();
  const leave = (name: string, work: Leftover["work"]) =>
    left.set(name, { work, askAtMs: 0, asks: 0 });
  leave(
    "messages that waited",
    Effect.gen(function* () {
      for (const threadId of yield* store.getRecoveryThreadIds("queued-runs"))
        leave(
          `waiting message of ${threadId}`,
          Effect.map(readWaiting(threadId), (run) => {
            if (run?.usageHold !== undefined && !waiting.has(threadId))
              track(threadId, run.usageHold);
          }),
        );
    }),
  );
  leave(
    "refused messages not yet back in the queue",
    Effect.gen(function* () {
      const limited = yield* store.getLimitRecoveryCandidates({
        now: yield* DateTime.now,
        autoResume: true,
        snooze: false,
      });
      for (const { id, latestRunId } of limited)
        if (latestRunId) leave(`refused message of ${id}`, holdAgain(id, latestRunId));
    }),
  );
  const recover = Effect.gen(function* () {
    const nowMs = yield* Clock.currentTimeMillis;
    // A part that adds parts adds them to this same pass.
    for (const [name, one] of left) {
      if (nowMs < one.askAtMs) continue;
      left.set(name, { ...one, askAtMs: nextAsk(nowMs, one.asks), asks: one.asks + 1 });
      yield* one.work.pipe(
        Effect.andThen(Effect.sync(() => left.delete(name))),
        Effect.catch((cause) =>
          Effect.logWarning("could not recover what waited for usage", { part: name, cause }),
        ),
      );
    }
  });

  yield* gate.setAccountHold(hold);
  yield* forkParked(
    Stream.runForEach(orchestrator.streamReactorEvents("lifecycle"), (event) =>
      event.type === "run.updated" && event.payload.status === "failed"
        ? stopped(event.threadId, event.payload)
        : Effect.void,
    ),
  );
  yield* scheduler.register("fork-usage-hold", Effect.andThen(recover, Effect.suspend(sweep)));
  yield* forkParked(Stream.runForEach(registry.streamChanges, () => Effect.ignore(sweep())));
});

export const layerOver = Layer.effectDiscard(make);

/** One for the server, over the one queue gate (layers memoize by reference). */
export const layer = layerOver.pipe(
  Layer.provide(
    Layer.mergeAll(ThreadQueueGateLayer, ProjectionStore.layer, IdAllocator.layer, Scheduler.layer),
  ),
);

/** The orchestrator's own service, with the gate told which command runs. */
export const aroundDispatch = Layer.flatMap(
  (context: Context.Context<Orchestrator.OrchestratorV2>) =>
    Layer.effect(
      Orchestrator.OrchestratorV2,
      Effect.map(ThreadQueueGate, (gate) => {
        const orchestrator = Context.get(context, Orchestrator.OrchestratorV2);
        return Orchestrator.OrchestratorV2.of({
          ...orchestrator,
          dispatch: Effect.fn("UsageHold.dispatch")(function* (command) {
            return yield* gate.around(command, orchestrator.dispatch(command));
          }),
        });
      }),
    ),
);
