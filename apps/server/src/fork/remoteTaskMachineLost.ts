/**
 * Fork (placement P10 part 1, issues 883 and 884): a parent here is told once when its task's linked
 * machine has not answered for `LOST_AFTER`, and once when it answers again, each outage of it
 * (an episode); nothing is re-run. The silence is counted in memory, so after a restart a notice
 * comes later, never twice.
 */
import {
  CommandId,
  type EnvironmentId,
  MessageId,
  type NodeId,
  type OrchestrationV2Subagent,
  type ThreadId,
} from "@t3tools/contracts";
import { reportLabel } from "@t3tools/provider-core/server/notification";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";

import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import { forkParked } from "../serverActivation.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import * as WorkAdmission from "../workAdmission.ts";
import { admitSend, leaveLine } from "./agentSlotRoutes.ts";

/** A machine silent this long counts as lost for the tasks it runs. */
export const LOST_AFTER = Duration.minutes(10);
/** Between two probes of the machines that run open tasks. */
const POLL_INTERVAL = Duration.minutes(1);
/**
 * A refused notice keeps its place in the slot gate's line over 2 missed ticks (1 min each); the
 * gate's default (30 s) would drop it between two asks, so every later waiter would go first.
 */
const NOTICE_PLACE_STALE = Duration.minutes(5);
const PLACE = "remote-task-machine:";

/**
 * Fixed by parent, task and episode (`:1`, `:2`, ...): a restart or a second server process sends
 * no second notice of a kind for one outage; the next outage, after a back notice, is told again.
 */
const LOST_COMMAND = "server:remote-task-machine-lost:";
export const LOST_MESSAGE = "message:remote-task-machine-lost:";
const BACK_COMMAND = "server:remote-task-machine-back:";
const BACK_MESSAGE = "message:remote-task-machine-back:";

const SETTLED_TASK = new Set(["completed", "failed", "cancelled", "interrupted"]);

/**
 * What one probe of a machine says. `answers`: an address answered as that machine. `silent`: no
 * address answered. `unjudged`: the link cannot be used (expired, forgotten, no credential), which
 * upstream's follower ends the task for; it is no outage.
 */
export type Probe = "answers" | "silent" | "unjudged";

export type ProbeMachine = (environmentId: EnvironmentId) => Effect.Effect<Probe>;

/** Probes through this machine's links: `resolve` asks the machine's addresses, nothing more. */
export const makeProbe =
  (links: Pick<PeerLinks.PeerLinks["Service"], "resolve">): ProbeMachine =>
  (environmentId) =>
    links.resolve(environmentId).pipe(
      Effect.as("answers" as const),
      Effect.catch((error) =>
        Effect.succeed(
          error.reason === "unreachable" ? ("silent" as const) : ("unjudged" as const),
        ),
      ),
      // A probe that breaks says nothing about the machine.
      Effect.catchCause(() => Effect.succeed("unjudged" as const)),
    );

/**
 * When each machine was first found silent, since it last answered. Pure: the watcher feeds it
 * one probe per machine and tick.
 */
const observe = (
  silentSince: Map<EnvironmentId, number>,
  environmentId: EnvironmentId,
  probe: Probe,
  now: number,
): void => {
  if (probe !== "silent") {
    silentSince.delete(environmentId);
    return;
  }
  if (!silentSince.has(environmentId)) silentSince.set(environmentId, now);
};

/** The time a machine went silent, once it has been silent `after` or longer; else null. */
const lostSince = (
  silentSince: ReadonlyMap<EnvironmentId, number>,
  environmentId: EnvironmentId,
  now: number,
  after: Duration.Input,
): number | null => {
  const since = silentSince.get(environmentId);
  if (since === undefined) return null;
  return now - since >= Duration.toMillis(Duration.fromInputUnsafe(after)) ? since : null;
};

const quoted = (task: OrchestrationV2Subagent) => {
  const label = reportLabel(task.title?.trim() || task.prompt);
  return label === undefined ? "" : ` "${label}"`;
};

const lostText = (task: OrchestrationV2Subagent, since: number, now: number): string => {
  const remote = task.remoteChild!;
  const minutes = Math.floor((now - since) / 60_000);
  return `Delegated task ${task.id}${quoted(task)} runs on ${remote.label}, which has not answered for ${minutes} minutes (since ${DateTime.formatIso(DateTime.makeUnsafe(since))}). Its thread there is ${remote.threadId} (environmentId ${remote.environmentId}). It may still be running, or it may have pushed, merged or deployed before ${remote.label} went away, so do not run it again by itself: decide what to do, and check the repository's remote for anything it pushed before you redo it. While ${remote.label} is away its task stays open here: if it comes back, its result still arrives and you are told it answers again. task_cancel ends the task here now and stops it there once ${remote.label} answers.`;
};

const backText = (task: OrchestrationV2Subagent): string => {
  const remote = task.remoteChild!;
  return `${remote.label} answers again. Delegated task ${task.id}${quoted(task)} on it (thread ${remote.threadId}) is followed there again: its result arrives here as usual, or task_cancel stops it.`;
};

export interface MachineLostOptions {
  readonly interval: Duration.Input;
  readonly lostAfter: Duration.Input;
}

/**
 * One notice of an episode. `rejected`: the engine refused its command (the parent was archived
 * in between, say); that id is refused again for good, so it is final for that episode, never
 * retried.
 */
type Told = "unsent" | "sent" | "rejected";

/**
 * What is known to be sent for one task's current episode: read from the receipts the first time
 * it is seen. An episode is over once its back notice is sent or rejected, or once the machine
 * answers after its lost notice was rejected: the next one starts unsent.
 */
interface Sent {
  episode: number;
  lost: Told;
  back: Told;
}

const commandsOf = (id: string, episode: number) => ({
  lost: CommandId.make(`${LOST_COMMAND}${id}:${episode}`),
  back: CommandId.make(`${BACK_COMMAND}${id}:${episode}`),
});

/** The watcher: `tick` probes every machine that runs an open task once; `run` repeats it. */
export const make = Effect.fn("RemoteTaskMachineLost.make")(function* (
  probe: ProbeMachine,
  options: MachineLostOptions = { interval: POLL_INTERVAL, lostAfter: LOST_AFTER },
) {
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const threads = yield* ThreadManagement.ThreadManagementService;
  const receipts = yield* CommandReceiptStore.CommandReceiptStoreV2;
  const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
  const silentSince = new Map<EnvironmentId, number>();
  const sentByTask = new Map<string, Sent>();
  /** Warned once until it works again, so a broken parent is not logged every tick. */
  const warned = new Set<string>();

  const toldOf = (commandId: CommandId) =>
    receipts
      .getByCommandId(commandId)
      .pipe(
        Effect.map((receipt): Told =>
          Option.isNone(receipt)
            ? "unsent"
            : receipt.value.status === "rejected"
              ? "rejected"
              : "sent",
        ),
      );

  /** Notices refused by the gate, whose places in its line are kept: place key -> task id. */
  let waiting = new Map<string, string>();

  /**
   * The first episode not told whole (lost and back): what the receipts say, else memory. One
   * whose lost notice was rejected stays current: the receipts cannot say whether its outage
   * ended, so a restart sends nothing for it (it may miss telling the next outage, never doubles).
   */
  const sentOf = Effect.fn("RemoteTaskMachineLost.sentOf")(function* (id: string) {
    const known = sentByTask.get(id);
    if (known !== undefined) return known;
    let episode = 1;
    while (true) {
      const commands = commandsOf(id, episode);
      const lost = yield* toldOf(commands.lost);
      const back = lost === "sent" ? yield* toldOf(commands.back) : "unsent";
      if (back === "unsent") {
        const sent: Sent = { episode, lost, back };
        sentByTask.set(id, sent);
        return sent;
      }
      episode += 1;
    }
  });

  /**
   * One notice into the parent, queued after its active run; `unsent`: no slot now, next tick. A
   * refused notice is put in `asked`: its place is kept while it stays owed. Its receipt is read
   * before the gate is asked: one already there is final (sent, or rejected for good), so no slot
   * is taken for a send that cannot happen. A dispatch the engine rejects ends its slot unspent.
   */
  const send = Effect.fn("RemoteTaskMachineLost.send")(function* (
    task: OrchestrationV2Subagent,
    instanceId: OrchestrationV2Subagent["providerInstanceId"],
    asked: Map<string, string>,
    notice: {
      readonly commandId: CommandId;
      readonly messageId: MessageId;
      readonly text: string;
      readonly summary: string;
    },
  ) {
    const known = yield* toldOf(notice.commandId);
    if (known !== "unsent") return known;
    const key = `${PLACE}${notice.commandId}`;
    const slot = yield* admitSend(gate, {
      callerThreadId: task.threadId,
      threadId: task.threadId,
      instanceId,
      keepsHeld: true,
      // Asked again each tick (1 min) while refused: it keeps its place in line, but holds a free
      // slot only `SlotGate.LINE_HOLD` (15 s) without asking, as a pull request watch does.
      place: { key, staleAfter: NOTICE_PLACE_STALE },
      // Ended below: queued into the parent, or nothing at all when the dispatch failed.
      endsItself: true,
    });
    if (slot.type === "refuse") {
      asked.set(key, `${task.threadId}:${task.id}`);
      return "unsent" as const;
    }
    const dispatched = yield* (
      threads
        .dispatch({
          type: "message.dispatch",
          commandId: notice.commandId,
          threadId: task.threadId,
          messageId: notice.messageId,
          text: notice.text,
          notification: {
            source: { kind: "delegated_task", taskIds: [task.id] },
            outcome: "updated",
            summary: notice.summary,
          },
          attachments: [],
          dispatchMode: { type: "queue_after_active" },
          createdBy: "agent",
          creationSource: "server",
        })
        // Stopped mid-dispatch (the server stops): it may have queued, so it counts as sent.
        .pipe(
          Effect.onInterrupt(() => slot.end(task.threadId)),
          Effect.exit,
        )
    );
    if (Exit.isSuccess(dispatched)) {
      yield* slot.end(task.threadId);
      return "sent" as const;
    }
    // Rejected (now, or before by another process): final for this episode, not retried, and
    // its slot is free at once. Any other failure may have queued it: it counts as before.
    if ((yield* toldOf(notice.commandId)) === "rejected") {
      yield* slot.unused();
      return "rejected" as const;
    }
    yield* slot.end(task.threadId);
    return yield* Effect.failCause(dispatched.cause);
  });

  /** The open task, or null when it ended, was disposed, or its parent is gone. */
  const openTask = Effect.fn("RemoteTaskMachineLost.openTask")(function* (
    parentThreadId: ThreadId,
    taskId: NodeId,
  ) {
    const parent = yield* threads.getThreadRecords(parentThreadId, ["subagents"]);
    if (parent.thread.archivedAt !== null || parent.thread.deletedAt !== null) return null;
    const task = parent.subagents.find(
      (candidate) => candidate.id === taskId && candidate.origin === "app_owned",
    );
    if (
      task === undefined ||
      task.remoteChild === undefined ||
      task.result !== null ||
      SETTLED_TASK.has(task.status) ||
      task.completionDelivery?.state === "disposed"
    ) {
      return null;
    }
    return { task, instanceId: parent.thread.modelSelection.instanceId };
  });

  const checkTask = Effect.fn("RemoteTaskMachineLost.checkTask")(function* (
    task: OrchestrationV2Subagent,
    instanceId: OrchestrationV2Subagent["providerInstanceId"],
    probed: Probe,
    now: number,
    asked: Map<string, string>,
  ) {
    const remote = task.remoteChild!;
    const id = `${task.threadId}:${task.id}`;
    const since = lostSince(silentSince, remote.environmentId, now, options.lostAfter);
    if (since === null && probed !== "answers") return true;
    const sent = yield* sentOf(id);
    const commands = commandsOf(id, sent.episode);
    if (since !== null && sent.lost === "unsent") {
      sent.lost = yield* send(task, instanceId, asked, {
        commandId: commands.lost,
        messageId: MessageId.make(`${LOST_MESSAGE}${id}:${sent.episode}`),
        text: lostText(task, since, now),
        summary: `Delegated task${quoted(task)}: ${remote.label} does not answer`,
      });
    }
    if (probed === "answers" && sent.lost === "sent" && sent.back === "unsent") {
      sent.back = yield* send(task, instanceId, asked, {
        commandId: commands.back,
        messageId: MessageId.make(`${BACK_MESSAGE}${id}:${sent.episode}`),
        text: backText(task),
        summary: `Delegated task${quoted(task)}: ${remote.label} answers again`,
      });
    }
    // Told whole (or as much as the engine takes): a later outage is the next episode.
    if (probed === "answers" && (sent.lost === "rejected" || sent.back !== "unsent")) {
      sentByTask.set(id, { episode: sent.episode + 1, lost: "unsent", back: "unsent" });
    }
    return true;
  });

  const quietly = <A, E, R>(
    key: string,
    message: string,
    effect: Effect.Effect<A, E, R>,
  ): Effect.Effect<A | undefined, never, R> =>
    effect.pipe(
      Effect.tap(() => Effect.sync(() => warned.delete(key))),
      // `undefined`: it failed (logged once until it works again).
      Effect.catchCause((cause) =>
        warned.has(key)
          ? Effect.undefined
          : Effect.sync(() => warned.add(key)).pipe(
              Effect.andThen(Effect.logWarning(message, { key, cause })),
              Effect.as(undefined),
            ),
      ),
    );

  const tick = quietly(
    "open-tasks",
    "remote task machines: the open tasks could not be read",
    Effect.gen(function* () {
      const listed = yield* projections.getOpenRemoteDelegatedTasks;
      const open: Array<{
        readonly task: OrchestrationV2Subagent;
        readonly instanceId: OrchestrationV2Subagent["providerInstanceId"];
      }> = [];
      /** Tasks this tick could not judge: their notices keep their places. */
      const unsure = new Set<string>();
      for (const { parentThreadId, taskId } of listed) {
        const found = yield* quietly(
          `read:${parentThreadId}:${taskId}`,
          "remote task machines: a parent could not be read",
          openTask(parentThreadId, taskId),
        );
        if (found === undefined) unsure.add(`${parentThreadId}:${taskId}`);
        if (found !== undefined && found !== null) open.push(found);
      }
      const now = yield* Clock.currentTimeMillis;
      // One probe per machine and tick, however many tasks it runs.
      const machines = [...new Set(open.map(({ task }) => task.remoteChild!.environmentId))];
      const probes = new Map<EnvironmentId, Probe>();
      yield* Effect.forEach(
        machines,
        (environmentId) =>
          probe(environmentId).pipe(
            Effect.tap((probed) => Effect.sync(() => probes.set(environmentId, probed))),
          ),
        { concurrency: "unbounded", discard: true },
      );
      for (const environmentId of silentSince.keys()) {
        // No open task runs there any more: its outage is no one's concern.
        if (!probes.has(environmentId)) silentSince.delete(environmentId);
      }
      for (const [environmentId, probed] of probes)
        observe(silentSince, environmentId, probed, now);
      const live = new Set<string>();
      const asked = new Map<string, string>();
      for (const { task, instanceId } of open) {
        const id = `${task.threadId}:${task.id}`;
        live.add(id);
        const checked = yield* quietly(
          `notice:${id}`,
          "remote task machines: a notice could not be sent",
          checkTask(task, instanceId, probes.get(task.remoteChild!.environmentId)!, now, asked),
        );
        if (checked === undefined) unsure.add(id);
      }
      for (const id of sentByTask.keys()) if (!live.has(id)) sentByTask.delete(id);
      // A notice no longer owed (its task ended, its machine answered first or cannot be judged)
      // leaves the line now, not after `NOTICE_PLACE_STALE`; a sent one left it when allowed.
      const gone: Array<string> = [];
      for (const [key, id] of waiting) {
        if (asked.has(key)) continue;
        if (unsure.has(id)) asked.set(key, id);
        else gone.push(key);
      }
      waiting = asked;
      if (gone.length > 0) yield* leaveLine(gate, gone);
    }),
  );

  const run = () =>
    Effect.forever(tick.pipe(Effect.andThen(Effect.sleep(options.interval))), {
      disableYield: false,
    } as never);

  return { tick, run };
});

/**
 * In the routes beside upstream's follower of linked tasks (fork/forkLayers.ts), which has the
 * links. A held server (`serve --hold-work`) does not watch, as it does not follow; its hold lasts
 * until the process exits (`WorkAdmission.release` keeps it), so there is no release to wait for.
 */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    if ((yield* WorkAdmission.WorkAdmission).heldFromBoot) return;
    const watcher = yield* make(makeProbe(yield* PeerLinks.PeerLinks));
    yield* forkParked(watcher.run());
  }),
).pipe(
  Layer.provide(
    Layer.mergeAll(
      // The server's one gate: layers memoize by reference.
      SlotGate.layer,
      CommandReceiptStore.layerFromApplicationReceipts,
      ProjectionStore.layer,
    ),
  ),
);
