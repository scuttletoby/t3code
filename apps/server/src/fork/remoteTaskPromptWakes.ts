/**
 * Fork: wakes a parent here once per prompt its task's thread on a linked machine waits on: a
 * blocking wait is ended (only while its run lasts), else one queued message, cancelled once
 * answered there or its task ends, also while the server was down (fork/promptWakeRecord.ts).
 */
import {
  CommandId,
  type EnvironmentId,
  MessageId,
  type NodeId,
  type OrchestrationV2Run,
  type OrchestrationV2Subagent,
  type ThreadId,
} from "@t3tools/contracts";
import { reportLabel } from "@t3tools/provider-core/server/notification";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as SqlClient from "effect/sql/SqlClient";
import { HttpClient } from "effect/http";

import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ProviderAdapterRegistry from "../orchestration-v2/ProviderAdapterRegistry.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import { forkParked } from "../serverActivation.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import * as WorkAdmission from "../workAdmission.ts";
import { admitSend } from "./agentSlotRoutes.ts";
import * as PromptWakeRecord from "./promptWakeRecord.ts";
import * as CardWithdrawalsSend from "./cardWithdrawalsSend.ts";
import * as RemoteTaskPrompts from "./remoteTaskPrompts.ts";
import { makeSteers, makeTeller, type Steers } from "./taskCards.ts";

/** Between two reads of every open remote task. */
const POLL_INTERVAL = Duration.seconds(5);

/**
 * Message wakes; not upstream's question prefix, whose held wakes are checked against local
 * requests. Fixed by parent, machine and prompt: a restart sends no prompt twice.
 */
const WAKE_COMMAND = "server:remote-task-prompt:";
const WAKE_MESSAGE = "message:remote-task-prompt:";
const CANCEL_COMMAND = "server:remote-task-prompt-cancel:";
/** The wake-policy change that ends a blocking wait on a prompt. */
const WAIT_COMMAND = "server:remote-task-prompt-wait:";

/** One prompt there: its kind and id, as the machine there names it. */
interface Prompt {
  readonly kind: "question" | "approval" | "secret";
  readonly key: string;
  readonly text: (task: OrchestrationV2Subagent) => string;
  readonly summary: string;
}

const ACTIVE_RUN = new Set<OrchestrationV2Run["status"]>(["preparing", "starting", "running"]);
const SETTLED_TASK = new Set(["completed", "failed", "cancelled", "interrupted"]);

const promptsIn = (prompts: RemoteTaskPrompts.TaskPrompts): ReadonlyArray<Prompt> => [
  ...prompts.questions.map((question): Prompt => ({
    kind: "question",
    key: `question:${question.requestId}`,
    summary: "has a question",
    text: (task) =>
      `Delegated task ${task.id} on ${task.remoteChild!.label} is blocked on a question and cannot continue until it is answered. Read it with t3_pending_request action read, environmentId ${task.remoteChild!.environmentId}, threadId ${task.remoteChild!.threadId}, and requestId ${question.requestId}. If it is no longer pending, it was answered or dismissed.`,
  })),
  ...(prompts.approval === null
    ? []
    : [
        {
          kind: "approval",
          key: `approval:${prompts.approval.requestId}`,
          summary: "waits for an approval",
          text: (task: OrchestrationV2Subagent) =>
            `Delegated task ${task.id} on ${task.remoteChild!.label} waits for a ${prompts.approval!.kind} approval (request ${prompts.approval!.requestId}) and cannot continue until it is approved or declined on ${task.remoteChild!.label}. Tell the user if they need to act there.`,
        } satisfies Prompt,
      ]),
  ...prompts.secrets.map((secret): Prompt => ({
    kind: "secret",
    key: `secret:${secret.itemId}`,
    summary: "asks for a secret",
    text: (task) =>
      `Delegated task ${task.id} on ${task.remoteChild!.label} asks for a secret (${RemoteTaskPrompts.secretWords(secret)}) and waits until the user gives it on ${task.remoteChild!.label}. Tell the user if they need to act there.`,
  })),
];

/** The id part shared by a prompt's commands and message: parent, machine and prompt. */
const idOf = (parentThreadId: ThreadId, environmentId: EnvironmentId, key: string) =>
  `${parentThreadId}:${environmentId}:${key}`;

export interface WakeOptions {
  readonly interval: Duration.Input;
  /** Whether a parent's turn takes a card's note between two steps (fork/taskCards.ts). */
  readonly steers?: Steers;
}

/**
 * The watcher: `tick` reads every open remote task once; `run` repeats it. Tests drive `tick`.
 * `queuedWakes` lists the parents' queued wake runs: read at the start (until it is read once)
 * and once a minute after, so wakes queued before a restart are in the book too.
 */
export const make = Effect.fn("RemoteTaskPromptWakes.make")(function* <E, R>(
  read: RemoteTaskPrompts.ReadRemotePrompts,
  queuedWakes: Effect.Effect<ReadonlyArray<PromptWakeRecord.QueuedWake>, E, R>,
  options: WakeOptions = { interval: POLL_INTERVAL },
) {
  const projections = yield* ProjectionStore.ProjectionStoreV2;
  const threads = yield* ThreadManagement.ThreadManagementService;
  const sql = yield* SqlClient.SqlClient;
  const receipts = yield* CommandReceiptStore.CommandReceiptStoreV2;
  const gate = yield* Effect.serviceOption(SlotGate.SlotGate);
  const tellCards = makeTeller({
    threads,
    receipts,
    steers: options.steers ?? (() => Effect.succeed(false)),
  });
  const placeOf = (id: string) => `remote-task-prompt:${id}`;
  const book = PromptWakeRecord.makeBook({
    name: "remote task prompts",
    threads,
    receipts,
    gate,
    queuedWakes,
    messagePrefix: WAKE_MESSAGE,
    cancelPrefix: CANCEL_COMMAND,
    placeOf,
  });

  /** The parent's run a blocking wait on this task runs in is still going. */
  const runIsActive = (task: OrchestrationV2Subagent, runs: ReadonlyArray<OrchestrationV2Run>) =>
    runs.some((run) => run.id === task.runId && ACTIVE_RUN.has(run.status));

  /** A blocking wait on this task is live: it reports the prompt itself once it reads the task. */
  const waitIsLive = (task: OrchestrationV2Subagent, runs: ReadonlyArray<OrchestrationV2Run>) =>
    task.completionWake === "settled_only" && runIsActive(task, runs);

  /**
   * `sent`: a message has it, for good. `wait`: a blocking wait has it, only while the parent's run
   * it runs in is active (its read may be unknown, or the server may stop before it reads), so it
   * is asked again next poll. `retry`: no slot now, next poll.
   */
  const wake = Effect.fn("RemoteTaskPromptWakes.wake")(function* (
    task: OrchestrationV2Subagent,
    parent: { readonly instanceId: OrchestrationV2Subagent["providerInstanceId"] },
    runs: ReadonlyArray<OrchestrationV2Run>,
    prompt: Prompt,
  ) {
    const remote = task.remoteChild!;
    const id = idOf(task.threadId, remote.environmentId, prompt.key);
    const waitCommand = CommandId.make(`${WAIT_COMMAND}${id}`);
    const wakeCommand = CommandId.make(`${WAKE_COMMAND}${id}`);
    if (waitIsLive(task, runs)) {
      // Fork note: the wait's own exit then sets the same policy again, which the engine refuses
      // as unchanged; upstream logs that as `wake-policy-failed`. Harmless noise.
      const ended = yield* threads
        .dispatch({
          type: "delegated_task.wake-policy",
          commandId: waitCommand,
          parentThreadId: task.threadId,
          taskId: task.id,
          completionWake: "always",
        })
        .pipe(
          Effect.as(true),
          // The wait ended in between and set it itself: the prompt goes as a message.
          Effect.orElseSucceed(() => false),
        );
      if (ended) return "wait" as const;
    }
    // A wait this prompt ended (also before a restart) has it while its run is active; once that
    // run ended with the prompt still open there, the prompt goes as a message after all.
    if (runIsActive(task, runs)) {
      const byWait = yield* receipts.getByCommandId(waitCommand);
      if (Option.isSome(byWait) && byWait.value.status !== "rejected") return "wait" as const;
    }
    // Sent before a restart: no slot is taken for a send the engine would drop.
    const sent = yield* receipts.getByCommandId(wakeCommand);
    if (Option.isSome(sent) && sent.value.status !== "rejected") return "sent" as const;
    const slot = yield* admitSend(gate, {
      callerThreadId: task.threadId,
      threadId: task.threadId,
      instanceId: parent.instanceId,
      keepsHeld: true,
      place: { key: placeOf(id) },
    });
    if (slot.type === "refuse") return "retry" as const;
    const label = reportLabel(task.title?.trim() || task.prompt);
    yield* threads.dispatch({
      type: "message.dispatch",
      commandId: wakeCommand,
      threadId: task.threadId,
      messageId: MessageId.make(`${WAKE_MESSAGE}${id}`),
      text: prompt.text(task),
      notification: {
        source: { kind: "delegated_task", taskIds: [task.id] },
        outcome: "updated",
        summary: `Delegated task${label === undefined ? "" : ` "${label}"`} ${prompt.summary}`,
      },
      attachments: [],
      dispatchMode: { type: "queue_after_active" },
      createdBy: "agent",
      creationSource: "server",
    });
    return "sent" as const;
  });

  /**
   * One open task: cancels the wakes of its answered prompts, then wakes its new ones. Only a failed
   * or unknown read (parent, machine) makes it unsure; a failed send is tried again next tick.
   */
  const checkTask = Effect.fn("RemoteTaskPromptWakes.checkTask")(function* (
    parentThreadId: ThreadId,
    taskId: NodeId,
    round: PromptWakeRecord.Round,
    /** Machines that did not answer this round: not asked again until the next one. */
    down: Set<EnvironmentId>,
  ) {
    const parent = yield* PromptWakeRecord.readParent(threads, sql, parentThreadId, taskId);
    if (parent.thread.archivedAt !== null || parent.thread.deletedAt !== null) return;
    const { task } = parent;
    if (
      task === undefined ||
      task.remoteChild === undefined ||
      task.result !== null ||
      SETTLED_TASK.has(task.status) ||
      task.completionDelivery?.state === "disposed"
    ) {
      return;
    }
    const taskKey = PromptWakeRecord.taskKeyOf(parentThreadId, taskId);
    const unsure = () => {
      round.unsure.add(taskKey);
      round.unsureParents.add(parentThreadId);
    };
    const environmentId = task.remoteChild.environmentId;
    if (down.has(environmentId)) return unsure();
    const result = yield* read(task.remoteChild);
    if (result.type === "unknown" && result.reason === "unreachable") down.add(environmentId);
    // Not known: nothing is woken or cleared on a guess.
    if (result.type === "unknown" || !result.prompts.found) return unsure();
    round.seen.add(taskKey);
    const prompts = promptsIn(result.prompts);
    const now = new Set(prompts.map((prompt) => idOf(parentThreadId, environmentId, prompt.key)));
    for (const id of now) round.live.add(id);
    yield* book.answered(parentThreadId, taskKey, now);
    for (const prompt of prompts) {
      const id = idOf(parentThreadId, environmentId, prompt.key);
      if (book.has(id)) continue;
      const outcome = yield* wake(task, parent.thread.modelSelection, parent.runs, prompt).pipe(
        Effect.catchCause((cause) =>
          book.quiet
            .warn(`send:${id}`, "a remote task prompt's wake could not be sent", {
              threadId: parentThreadId,
              taskId,
              cause,
            })
            .pipe(Effect.as("retry" as const)),
        ),
      );
      if (outcome === "sent") yield* book.quiet.fine(`send:${id}`);
      if (outcome === "sent") book.add(id, parentThreadId, taskKey);
    }
    const { threadId, label } = task.remoteChild;
    yield* tellCards(task, result.prompts.cards ?? [], {
      threadId,
      remote: { environmentId, label },
    }).pipe(
      Effect.andThen(book.quiet.fine(`cards:${taskKey}`)),
      Effect.catchCause((cause) =>
        book.quiet.warn(`cards:${taskKey}`, "a linked task's cards could not be told here", {
          threadId: parentThreadId,
          taskId,
          cause,
        }),
      ),
    );
  });

  const tick = Effect.gen(function* () {
    yield* book.sweep;
    const round = PromptWakeRecord.newRound();
    const down = new Set<EnvironmentId>();
    const tasks = yield* projections.getOpenRemoteDelegatedTasks;
    yield* book.quiet.fine("open-tasks");
    yield* Effect.forEach(
      tasks,
      ({ parentThreadId, taskId }) => {
        const taskKey = PromptWakeRecord.taskKeyOf(parentThreadId, taskId);
        return checkTask(parentThreadId, taskId, round, down).pipe(
          Effect.andThen(book.quiet.fine(`check:${taskKey}`)),
          Effect.catchCause((cause) =>
            // Once until it reads again: a parent that cannot be read is not logged every tick.
            book.quiet
              .warn(`check:${taskKey}`, "a remote task's prompts could not be checked", {
                threadId: parentThreadId,
                taskId,
                cause,
              })
              .pipe(
                // Kept: an error says nothing about its prompts.
                Effect.andThen(
                  Effect.sync(() => {
                    round.unsure.add(taskKey);
                    round.unsureParents.add(parentThreadId);
                  }),
                ),
              ),
          ),
        );
      },
      { discard: true },
    );
    // Its task ended (also while the server was down): nothing is left for the wake to say.
    yield* book.finish(round);
  }).pipe(
    Effect.catchCause((cause) =>
      book.quiet.warn("open-tasks", "remote task prompts: the open tasks could not be read", {
        cause,
      }),
    ),
  );

  const run = () =>
    Effect.forever(tick.pipe(Effect.andThen(Effect.sleep(options.interval))), {
      disableYield: false,
    } as never);

  return { tick, run, handled: book.wakes };
});

/**
 * In the routes beside upstream's follower of linked tasks (fork/forkLayers.ts), which has the
 * links. A held server (`serve --hold-work`) does not watch, as it does not follow.
 */
export const layer = Layer.effectDiscard(
  Effect.gen(function* () {
    if ((yield* WorkAdmission.WorkAdmission).heldFromBoot) return;
    const reader = RemoteTaskPrompts.makeReader(
      yield* PeerLinks.PeerLinks,
      yield* HttpClient.HttpClient,
    );
    const watcher = yield* make(reader, PromptWakeRecord.queuedWakeRuns(WAKE_MESSAGE), {
      interval: POLL_INTERVAL,
      steers: yield* makeSteers,
    });
    yield* forkParked(watcher.run());
    // Cards taken back while their machine was away go once it answers (issue 3377).
    yield* forkParked(yield* CardWithdrawalsSend.make(reader));
  }),
).pipe(
  Layer.provide(
    Layer.mergeAll(
      // The server's one gate: layers memoize by reference.
      SlotGate.layer,
      CommandReceiptStore.layerFromApplicationReceipts,
      ProjectionStore.layer,
      ProviderAdapterRegistry.layerFromProviderInstanceRegistry,
    ),
  ),
);
