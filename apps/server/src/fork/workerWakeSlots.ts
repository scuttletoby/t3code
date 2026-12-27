/**
 * Fork: upstream's idle compaction and a delegated task's question to its idle parent start a run,
 * so each takes an agent slot, with a place in the gate's line. A refused compaction asks again
 * while the thread stays idle and its prompt cache window is open, then is skipped. A refused
 * question wake (or a route's message, `holds`) is kept in a file and sent once with a slot.
 */
import {
  CommandId,
  type RunId,
  type RuntimeRequestId,
  type ThreadId,
} from "@t3tools/contracts/baseSchemas";
import {
  OrchestrationV2Command,
  type OrchestrationV2ServerCommand,
} from "@t3tools/contracts/orchestrationV2";
import { type ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import {
  resolveIdleCompaction,
  resolveProjectProviderInstanceEnabled,
} from "@t3tools/contracts/settings";
import * as Cause from "effect/Cause";
import * as Clock from "effect/Clock";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import type * as PlatformError from "effect/PlatformError";
import * as Schema from "effect/Schema";
import * as Semaphore from "effect/Semaphore";

import { ServerConfig } from "../config.ts";
import {
  idleCompactionWindow,
  type IdleCompactionRecords,
} from "../orchestration-v2/IdleCompaction.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import type { ThreadManagementProviderInstanceDisabledError } from "../orchestration-v2/ThreadManagementService.ts";
import { forkParked } from "../serverActivation.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import { admitSend, leaveLine, reasonHere, type RouteSlot } from "./agentSlotRoutes.ts";

type MessageDispatch = Extract<OrchestrationV2ServerCommand, { readonly type: "message.dispatch" }>;

/** In the server's state folder. */
export const HELD_WAKES_FILE = "fork-held-wakes.json";
/** As a wait's wake-up. */
const HELD_WAKE_RETRY = Duration.seconds(5);
/** A held message whose send failed is tried again after `HELD_WAKE_RETRY`, doubled each time up to this. */
const FAILED_SEND_RETRY_MAX = Duration.minutes(5);
/**
 * A message T3 rejected is sent again under a fresh command id (`resendId`) at most this many times, a
 * held one over about 20 minutes: T3 rejects a command for good on a passing fault too, such as one
 * failed read.
 */
export const RESENDS_MAX = 8;
/**
 * The command id of a message's `nth` send (0: its own): always the same for the same `nth`, so T3's
 * receipts tell which were rejected or sent, over a restart too. The message id stays: a rejected
 * command stored nothing under it, and T3 finds a question's wake by it.
 */
export const resendId = (commandId: CommandId, nth: number) =>
  nth === 0 ? commandId : CommandId.make(`${commandId}:resend-${nth}`);
/** A refused idle compaction asks again after this, while its window is open. */
const COMPACTION_SLOT_RETRY = Duration.seconds(5);
const COMPACTION_COMMAND = "server:idle-compact:";

const QUESTION_COMMAND = "server:delegated-task-question:";
const QUESTION_MESSAGE = "message:delegated-task-question:";
const SETTLED_TASK = new Set(["completed", "failed", "cancelled", "interrupted"]);
const NOTHING_STORED = { sequence: 0, storedEvents: [] };

type AllowedSlot = Extract<RouteSlot, { readonly type: "allow" }>;
const NO_SLOT_TAKEN: AllowedSlot = {
  type: "allow",
  end: () => Effect.void,
  unused: () => Effect.void,
};

const isIdleCompaction = (command: OrchestrationV2ServerCommand): command is MessageDispatch =>
  command.type === "message.dispatch" && command.idleCompaction !== undefined;

const isQuestionWake = (command: OrchestrationV2ServerCommand): command is MessageDispatch =>
  command.type === "message.dispatch" && command.commandId.startsWith(QUESTION_COMMAND);

/** The completed run an idle compaction is for, from upstream's command id. */
const compactionRunOf = (command: MessageDispatch): RunId | null => {
  const prefix = `${COMPACTION_COMMAND}${command.threadId}:`;
  return command.commandId.startsWith(prefix)
    ? (command.commandId.slice(prefix.length) as RunId)
    : null;
};

/**
 * A retried compaction needs this much of its cache window left: half the lead upstream's worker
 * sends it with (`LEAD_MS`, 2 min, in `orchestration-v2/IdleCompaction.ts`), the time a session
 * takes to resume and send it while the cache is warm. Later it would most likely read cold.
 */
export const COMPACTION_MIN_LEFT_MS = 60_000;

/**
 * A refused idle compaction is still due: its thread is idle at its run, and the prompt cache
 * window is open, by the rule upstream's worker sent it by (`idleCompactionWindow`), with at
 * least `COMPACTION_MIN_LEFT_MS` of it left.
 */
export const compactionWindowOpen = (
  records: IdleCompactionRecords,
  command: MessageDispatch,
  nowMs: number,
): boolean => {
  const runId = compactionRunOf(command);
  const window = idleCompactionWindow(records, nowMs);
  return runId !== null && window?.runId === runId && nowMs < window.endMs - COMPACTION_MIN_LEFT_MS;
};

/** Places in the gate's line: one per held question wake and per waiting compaction. */
const questionPlace = (command: MessageDispatch): SlotGate.SlotPlace => ({
  key: `question-wake:${command.commandId}`,
});
const compactionPlace = (command: MessageDispatch): SlotGate.SlotPlace => ({
  key: `idle-compaction:${command.commandId}`,
});

/** The question a wake is about, from upstream's ids (`DelegatedTaskQuestionReactor.ts`). */
const questionOf = (command: MessageDispatch) => {
  const source = command.notification?.source;
  const prefix = `${QUESTION_MESSAGE}${command.threadId}:`;
  if (source?.kind !== "delegated_task" || source.childThreadId === undefined) return null;
  if (!command.messageId.startsWith(prefix)) return null;
  return {
    childThreadId: source.childThreadId,
    requestId: command.messageId.slice(prefix.length) as RuntimeRequestId,
    taskIds: source.taskIds,
  };
};

const HeldWakesFile = Schema.fromJsonString(
  Schema.Struct({ version: Schema.Literal(1), wakes: Schema.Array(Schema.Unknown) }),
);
const decodeFile = Schema.decodeUnknownOption(HeldWakesFile);
const encodeFile = Schema.encodeEffect(HeldWakesFile);
const decodeCommand = Schema.decodeUnknownOption(OrchestrationV2Command);
const encodeCommand = Schema.encodeSync(OrchestrationV2Command);

/** The parent as the gate needs it: `null` when gone (deleted or archived) or unknown. */
export type WakeThread = { readonly instanceId: ProviderInstanceId } | null;

/** Where the held wakes are kept. */
export interface HeldWakesStore {
  /**
   * What is held; none when there is no file. Fails when the file cannot be checked or read (an
   * I/O error, never "missing"): its wakes may be there, so nothing is written over it.
   */
  readonly load: Effect.Effect<ReadonlyArray<MessageDispatch>, PlatformError.PlatformError>;
  /** Fails when they are not on disk; what was there before is then still there. */
  readonly save: (
    wakes: ReadonlyArray<MessageDispatch>,
  ) => Effect.Effect<void, PlatformError.PlatformError | Schema.SchemaError>;
}

/** What sends a wake: upstream's orchestrator, or a route's thread management. */
export interface WakeDispatcher {
  readonly dispatch: (
    command: OrchestrationV2ServerCommand,
  ) => Effect.Effect<
    Orchestrator.OrchestratorV2DispatchResult,
    Orchestrator.OrchestratorV2Error | ThreadManagementProviderInstanceDisabledError
  >;
}

type DispatchError = Effect.Error<ReturnType<WakeDispatcher["dispatch"]>>;

/** What became of a message given to `send`: each case is one a caller answers differently. */
export type SendOutcome =
  | { readonly type: "sent"; readonly result: Orchestrator.OrchestratorV2DispatchResult }
  /** No slot now: on disk, and sent once one frees. */
  | { readonly type: "held" }
  /** No slot now, and not on disk (the write failed, or too many are held): a restart loses it. */
  | { readonly type: "not_saved" }
  /** It had a slot and its dispatch failed; not held. */
  | { readonly type: "send_failed"; readonly cause: Cause.Cause<DispatchError> };

/** Refused for good: the same command id can never be sent. */
const isFinal = (error: DispatchError | undefined) =>
  error?._tag === "OrchestratorCommandPreviouslyRejectedError" ||
  error?._tag === "OrchestratorCommandIdConflictError";

export interface WorkerWakeInput<
  E,
  F,
  G,
  O extends WakeDispatcher = Orchestrator.OrchestratorV2["Service"],
> {
  readonly orchestrator: O;
  /** The messages held when refused a slot; default: a delegated task question's wake. */
  readonly holds?: (command: MessageDispatch) => boolean;
  /** What the held messages are, in the logs; default "delegated task question". */
  readonly kind?: string;
  /**
   * For a caller that reads `send`'s outcome and can ask again: a message that is not saved is let
   * go, and at most `max` are held. Default: the caller cannot be told, so it is kept in memory and
   * written at a later pass.
   */
  readonly refusesUnsaved?: { readonly max: number };
  readonly gate: Option.Option<SlotGate.SlotGate["Service"]>;
  readonly threadOf: (threadId: ThreadId) => Effect.Effect<WakeThread, E>;
  /** Whether the question is still open: pending, and its task not settled. */
  readonly questionOpen: (
    parentThreadId: ThreadId,
    question: NonNullable<ReturnType<typeof questionOf>>,
  ) => Effect.Effect<boolean, F>;
  /**
   * Whether a refused idle compaction is still due: its thread idle at its run, and the prompt
   * cache window open (`idleCompactionWindow`, as upstream's worker reads it).
   */
  readonly compactionDue: (command: MessageDispatch) => Effect.Effect<boolean, G>;
  readonly store: HeldWakesStore;
}

/**
 * Upstream's orchestrator with the two gated, and `retry`, which sends the held wakes that have a
 * slot now (`keepRetrying` runs it every `HELD_WAKE_RETRY`). With no gate it is upstream's own.
 */
export const makeWorkerWakeSlots = Effect.fn("WorkerWakeSlots.make")(function* <
  E,
  F,
  G,
  O extends WakeDispatcher = Orchestrator.OrchestratorV2["Service"],
>(input: WorkerWakeInput<E, F, G, O>) {
  const { orchestrator, gate } = input;
  const holds = input.holds ?? isQuestionWake;
  const kind = input.kind ?? "delegated task question";
  const heldName = input.kind === undefined ? "held wakes" : `held ${kind}s`;
  /**
   * Sends a message under its first command id that T3 has not rejected. A "rejected" receipt means
   * nothing was stored, so no second copy goes; one already sent is answered from its receipt. Any
   * other failure (a receipt that could not be read) may have stored it: never a reason for a new id.
   */
  const dispatchMessage = (
    command: MessageDispatch,
    nth = 0,
  ): ReturnType<WakeDispatcher["dispatch"]> =>
    orchestrator.dispatch({ ...command, commandId: resendId(command.commandId, nth) }).pipe(
      Effect.catchTags({
        OrchestratorCommandPreviouslyRejectedError: (error) =>
          nth < RESENDS_MAX ? dispatchMessage(command, nth + 1) : Effect.fail(error),
      }),
    );
  if (Option.isNone(gate))
    return {
      orchestrator,
      send: (command: MessageDispatch): Effect.Effect<SendOutcome> =>
        dispatchMessage(command).pipe(
          Effect.matchCause({
            onFailure: (cause) => ({ type: "send_failed", cause }) as const,
            onSuccess: (result) => ({ type: "sent", result }) as const,
          }),
        ),
      retry: Effect.void,
      keepRetrying: Effect.void,
      held: (): ReadonlyArray<MessageDispatch> => [],
    };
  const held = new Map<CommandId, MessageDispatch>();
  /**
   * The file was read (or there is none). Until then nothing is written over it: a file that
   * cannot be checked or read may hold wakes. Each retry reads it again.
   */
  let loaded = false;
  let loadLogged = false;
  /** The file is behind what is held (a write failed or a retry was interrupted): written again at the next pass. */
  let behind = false;
  let saveLogged = false;
  const saving = yield* Semaphore.make(1);
  /** Whether `messages` are on disk now. Only under the `saving` lock. */
  const write = (messages: ReadonlyArray<MessageDispatch>) =>
    loaded
      ? input.store.save(messages).pipe(
          Effect.matchCauseEffect({
            onSuccess: () =>
              Effect.sync(() => {
                behind = false;
                saveLogged = false;
                return true;
              }),
            onFailure: (cause) =>
              Effect.suspend(() => {
                if (saveLogged) return Effect.succeed(false);
                saveLogged = true;
                return Effect.logWarning(`${heldName} not written`, { cause }).pipe(
                  Effect.as(false),
                );
              }),
          }),
        )
      : Effect.succeed(false);
  // One save at a time, its snapshot taken under the lock: the last write is what is held now.
  const save = saving.withPermits(1)(
    Effect.suspend(() => write([...held.values()])).pipe(
      Effect.tap((saved) =>
        Effect.sync(() => {
          behind = !saved;
        }),
      ),
    ),
  );
  const load = Effect.gen(function* () {
    const fromFile = yield* input.store.load.pipe(
      Effect.tapCause((cause) =>
        loadLogged
          ? Effect.void
          : Effect.logWarning(
              `${heldName} file could not be read: nothing is written over it, read again in 5 s`,
              { cause },
            ),
      ),
      Effect.option,
    );
    if (Option.isNone(fromFile)) {
      loadLogged = true;
      return;
    }
    // The file's wakes first, in its order (their place in the gate's line), then any held since.
    const since = [...held.values()];
    held.clear();
    for (const wake of [...fromFile.value, ...since]) {
      if (!held.has(wake.commandId)) held.set(wake.commandId, wake);
    }
    loaded = true;
    if (fromFile.value.length > 0)
      yield* Effect.logInfo(`held ${kind}s loaded: sent when a slot frees`, {
        count: fromFile.value.length,
      });
    if (since.length > 0) yield* save;
  });
  yield* load;
  /** Held wakes whose parent or question could not be read: logged once. */
  const unreadLogged = new Set<CommandId>();
  const unread = Effect.fn("WorkerWakeSlots.unread")(function* (command: MessageDispatch) {
    if (unreadLogged.has(command.commandId)) return;
    unreadLogged.add(command.commandId);
    yield* Effect.logWarning(`held ${kind} waits: its parent or question could not be read`, {
      threadId: command.threadId,
    });
  });

  /** Its slot: it may start now; else why it waits (in its place in the gate's line). */
  const slotFor = Effect.fn("WorkerWakeSlots.slotFor")(function* (
    command: MessageDispatch,
    place: SlotGate.SlotPlace,
    endsItself = false,
  ) {
    const thread = yield* input
      .threadOf(command.threadId)
      .pipe(Effect.orElseSucceed(() => "unreadable" as const));
    if (thread === "unreadable") return "the thread could not be read to check for a slot";
    if (thread === null) {
      yield* leaveLine(gate, [place.key]);
      return NO_SLOT_TAKEN;
    }
    const slot = yield* admitSend(gate, {
      callerThreadId: command.threadId,
      threadId: command.threadId,
      instanceId: thread.instanceId,
      keepsHeld: true,
      place,
      endsItself,
    });
    return slot.type === "refuse" ? reasonHere(slot.refusal) : slot;
  });

  /**
   * Held in upstream's own timer (a newer completed run replaces it, and a stop ends it): asked
   * again every `COMPACTION_SLOT_RETRY` while it is still due, else skipped. Late is worse than
   * never: after the window a compaction pays a full uncached read.
   */
  const compaction = Effect.fn("WorkerWakeSlots.compaction")(
    function* (command: MessageDispatch) {
      const place = compactionPlace(command);
      let detail = yield* slotFor(command, place);
      if (typeof detail !== "string") return yield* orchestrator.dispatch(command);
      yield* Effect.logInfo("idle compaction waits for an agent slot", {
        threadId: command.threadId,
        detail,
      });
      while (typeof detail === "string") {
        yield* Effect.sleep(COMPACTION_SLOT_RETRY);
        // Checked again in the fork before each ask: still idle at its run, window still open.
        // A check that fails skips it too (fail-safe), logged as what it is, with its cause.
        const due = yield* input
          .compactionDue(command)
          .pipe(
            Effect.catchCause((cause) =>
              Effect.logWarning(
                "idle compaction skipped: whether it is still due could not be read",
                { threadId: command.threadId, cause },
              ).pipe(Effect.as("unread" as const)),
            ),
          );
        if (due === "unread") return NOTHING_STORED;
        if (!due) {
          yield* Effect.logInfo(
            "idle compaction skipped: no agent slot while its cache window was open",
            { threadId: command.threadId },
          );
          return NOTHING_STORED;
        }
        detail = yield* slotFor(command, place);
      }
      return yield* orchestrator.dispatch(command);
    },
    (effect, command) => Effect.ensuring(effect, leaveLine(gate, [compactionPlace(command).key])),
  );

  /** Asks for a slot and sends, with the slot ended by how the dispatch went. */
  const attempt = Effect.fn("WorkerWakeSlots.attempt")(function* (command: MessageDispatch) {
    const slot = yield* slotFor(command, questionPlace(command), true);
    if (typeof slot === "string") return { type: "no_slot", detail: slot } as const;
    const exit = yield* Effect.exit(dispatchMessage(command));
    if (Exit.isSuccess(exit)) {
      yield* slot.end(command.threadId);
      return { type: "sent", result: exit.value } as const;
    }
    const error = Option.getOrUndefined(Cause.findErrorOption(exit.cause));
    const final = isFinal(error);
    // Nothing started: the slot is free at once, so a message that keeps failing takes none from
    // the agents. Any other failure may have stored its run, so it counts for the start grace.
    yield* final || error?._tag === "ThreadManagementProviderInstanceDisabledError"
      ? slot.unused()
      : slot.end(command.threadId);
    return { type: "send_failed", cause: exit.cause, final } as const;
  });

  /** Puts a message that has no slot behind the held ones, and says whether it is on disk. */
  const hold = Effect.fn("WorkerWakeSlots.hold")(function* (
    command: MessageDispatch,
    detail: string,
  ) {
    const limit = input.refusesUnsaved;
    if (limit === undefined) {
      held.set(command.commandId, command);
      const saved = yield* save;
      yield* Effect.logInfo(`${kind} waits for an agent slot`, {
        threadId: command.threadId,
        detail,
      });
      return saved;
    }
    // Held only once written, all under the lock: a call for the same id that came meanwhile is
    // never answered from a copy that is then let go.
    const kept = yield* saving.withPermits(1)(
      Effect.gen(function* () {
        if (held.has(command.commandId)) return "held" as const;
        if (held.size >= limit.max) return "full" as const;
        if (!(yield* write([...held.values(), command]))) return "unsaved" as const;
        held.set(command.commandId, command);
        return "new" as const;
      }),
    );
    if (kept === "held") return true;
    const about = { threadId: command.threadId, commandId: command.commandId, detail };
    if (kept === "new") {
      yield* Effect.logInfo(`${kind} waits for an agent slot`, about);
      return true;
    }
    yield* leaveLine(gate, [questionPlace(command).key]);
    yield* Effect.logWarning(
      kept === "full"
        ? `${kind} dropped: ${limit.max} are held already; its sender was told`
        : `${kind} dropped: no agent slot, and it could not be saved; its sender was told`,
      about,
    );
    return false;
  });

  /**
   * Sends a message now, or holds it. One to a thread that older held ones wait for goes behind
   * them without asking for a slot. Not interrupted half-way: a caller that hangs up leaves no slot
   * taken and no message half held.
   */
  const send = Effect.fn("WorkerWakeSlots.send")(function* (
    command: MessageDispatch,
  ): Effect.fn.Return<SendOutcome> {
    // Held already: the retry sends it, once. Only a caller that cannot be told keeps one unsaved.
    if (held.has(command.commandId))
      return { type: behind && input.refusesUnsaved === undefined ? "not_saved" : "held" };
    const older = [...held.values()].some((one) => one.threadId === command.threadId);
    const tried = older
      ? ({ type: "no_slot", detail: "older held messages to this thread go first" } as const)
      : yield* attempt(command);
    if (tried.type === "sent") return tried;
    if (tried.type === "send_failed") return { type: "send_failed", cause: tried.cause };
    return { type: (yield* hold(command, tried.detail)) ? "held" : "not_saved" };
  }, Effect.uninterruptible);

  const question = (command: MessageDispatch) =>
    send(command).pipe(
      Effect.flatMap((outcome) =>
        outcome.type === "sent"
          ? Effect.succeed(outcome.result)
          : outcome.type === "send_failed"
            ? Effect.failCause(outcome.cause)
            : Effect.succeed(NOTHING_STORED),
      ),
    );

  /** Held messages whose try failed: how often, and when the next one is due. Memory only. */
  const failed = new Map<CommandId, { readonly times: number; readonly nextMs: number }>();
  const tryLater = Effect.fn("WorkerWakeSlots.tryLater")(function* (
    command: MessageDispatch,
    cause: Cause.Cause<unknown>,
  ) {
    const times = (failed.get(command.commandId)?.times ?? 0) + 1;
    const delayMs = Math.min(
      Duration.toMillis(HELD_WAKE_RETRY) * 2 ** (times - 1),
      Duration.toMillis(FAILED_SEND_RETRY_MAX),
    );
    const nextMs = (yield* Clock.currentTimeMillis) + delayMs;
    failed.set(command.commandId, { times, nextMs });
    yield* Effect.logWarning(`sending a held ${kind} failed: kept, tried again`, {
      threadId: command.threadId,
      commandId: command.commandId,
      times,
      nextTryInMs: delayMs,
      cause,
    });
    return "waits" as const;
  });

  /**
   * One held message. "done": it leaves the file (sent, or no longer owed). "waits": so do the
   * newer ones to its thread. "unread": it waits alone (its own question could not be read).
   */
  const retryOne = Effect.fn("WorkerWakeSlots.retryOne")(function* (command: MessageDispatch) {
    const about = { threadId: command.threadId, commandId: command.commandId };
    const before = failed.get(command.commandId);
    if (before !== undefined && (yield* Clock.currentTimeMillis) < before.nextMs)
      return "waits" as const;
    // No longer owed: it leaves the line too, so it holds no slot from the waiters behind it.
    const owedNoMore = leaveLine(gate, [questionPlace(command).key]).pipe(
      Effect.as("done" as const),
    );
    const thread = yield* input.threadOf(command.threadId).pipe(Effect.option);
    if (Option.isNone(thread)) {
      yield* unread(command);
      return "waits" as const;
    }
    if (thread.value === null) {
      yield* Effect.logWarning(`held ${kind} dropped: its thread is archived or deleted`, about);
      return yield* owedNoMore;
    }
    const asked = questionOf(command);
    if (asked !== null) {
      const open = yield* input.questionOpen(command.threadId, asked).pipe(Effect.option);
      if (Option.isNone(open)) {
        yield* unread(command);
        return "unread" as const;
      }
      if (!open.value) return yield* owedNoMore;
    }
    const tried = yield* attempt(command);
    if (tried.type === "sent") return "done" as const;
    if (tried.type === "no_slot") return "waits" as const;
    if (tried.final) {
      // Its receipt is "rejected", and so are those of all its fresh ids: given up.
      yield* Effect.logError(`held ${kind} dropped: its send was rejected for good`, {
        ...about,
        resends: RESENDS_MAX,
        cause: tried.cause,
      });
      return yield* owedNoMore;
    }
    return yield* tryLater(command, tried.cause);
  });

  const retry = Effect.gen(function* () {
    if (!loaded) yield* load;
    let changed = false;
    // Oldest first, and one that waits keeps the newer ones to its thread behind it.
    const waiting = new Set<ThreadId>();
    yield* Effect.gen(function* () {
      for (const command of held.values()) {
        if (waiting.has(command.threadId)) continue;
        // A crash over one message ends neither the pass nor the message: it waits, the others go.
        // Interrupts are not caught here so a direct `slots.retry` caller can interrupt cleanly
        // (`keepRetrying` wraps the whole pass in `Effect.uninterruptible`).
        const outcome = yield* retryOne(command).pipe(
          Effect.catchCauseIf(
            (cause) => !Cause.hasInterrupts(cause),
            (cause) => tryLater(command, cause),
          ),
        );
        if (outcome === "waits") waiting.add(command.threadId);
        if (outcome !== "done") continue;
        held.delete(command.commandId);
        unreadLogged.delete(command.commandId);
        failed.delete(command.commandId);
        changed = true;
      }
      if (changed || behind) {
        yield* save;
        changed = false;
      }
    }).pipe(
      Effect.onExit((exit) =>
        Exit.isFailure(exit) && changed
          ? Effect.sync(() => {
              behind = true;
            })
          : Effect.void,
      ),
    );
  }).pipe(Effect.withSpan("WorkerWakeSlots.retry"));

  let crashLogged = false;
  /**
   * `retry` now and then every `HELD_WAKE_RETRY`, for good: a pass that crashes is logged (once, until
   * one ends well) and the next still runs. A stop waits for a pass's file write: a send it cut off
   * would be sent again (receipts dedupe).
   */
  const keepRetrying = retry.pipe(
    Effect.matchCauseEffect({
      onSuccess: () =>
        Effect.sync(() => {
          crashLogged = false;
        }),
      onFailure: (cause) =>
        Effect.suspend(() => {
          if (crashLogged) return Effect.void;
          crashLogged = true;
          return Effect.logError(`a pass over the ${heldName} crashed: run again in 5 s`, {
            cause,
          });
        }),
    }),
    Effect.uninterruptible,
    Effect.andThen(Effect.sleep(HELD_WAKE_RETRY)),
    Effect.forever,
  );

  // Same signature as the given dispatch: a held message is NOTHING_STORED, compaction's checks fail-safe.
  const isHeld = (command: OrchestrationV2ServerCommand): command is MessageDispatch =>
    command.type === "message.dispatch" && holds(command);
  const dispatch = ((command: OrchestrationV2ServerCommand) =>
    isIdleCompaction(command)
      ? compaction(command)
      : isHeld(command)
        ? question(command)
        : orchestrator.dispatch(command)) as O["dispatch"];
  return {
    orchestrator: { ...orchestrator, dispatch },
    send,
    retry,
    keepRetrying,
    held: (): ReadonlyArray<MessageDispatch> => [...held.values()],
  };
});

/**
 * The held wakes in `filePath`: missing is none, a failed check or read is an error. A file that
 * does not decode is moved to `<file>.corrupt-<ms>`; a bad entry is logged and left out. A save is
 * synced before its rename and the folder after, so a power loss leaves one whole file. `name` is
 * what they are in the logs.
 */
export const fileStore = Effect.fn("WorkerWakeSlots.fileStore")(function* (
  filePath: string,
  name = "held wakes",
) {
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const load = Effect.gen(function* () {
    if (!(yield* fs.exists(filePath))) return [];
    const file = decodeFile(yield* fs.readFileString(filePath));
    if (Option.isNone(file)) {
      const keptAs = `${filePath}.corrupt-${yield* Clock.currentTimeMillis}`;
      // Not set aside: a read error (the caller keeps it, saves nothing over it, reads it again).
      yield* fs.rename(filePath, keptAs);
      yield* Effect.logWarning(`${name} file unreadable; what it held is not sent`, {
        filePath,
        keptAs,
      });
      return [];
    }
    const wakes = file.value.wakes.flatMap((entry) => {
      const command = decodeCommand(entry);
      return Option.isSome(command) && command.value.type === "message.dispatch"
        ? [command.value]
        : [];
    });
    if (wakes.length < file.value.wakes.length)
      yield* Effect.logWarning(`${name} left out: unreadable`, {
        filePath,
        count: file.value.wakes.length - wakes.length,
      });
    return wakes;
  });
  // Called one at a time (`makeWorkerWakeSlots` holds a lock), so one temp name is enough.
  const save = Effect.fn("WorkerWakeSlots.save")(function* (wakes: ReadonlyArray<MessageDispatch>) {
    const temporary = `${filePath}.tmp`;
    const text = yield* encodeFile({
      version: 1,
      wakes: wakes.map((wake) => encodeCommand(wake)),
    });
    yield* Effect.scoped(
      Effect.gen(function* () {
        const file = yield* fs.open(temporary, { flag: "w" });
        yield* file.writeAll(new TextEncoder().encode(text));
        yield* file.sync;
      }),
    );
    yield* fs.rename(temporary, filePath);
    // The rename itself, on disk. A folder cannot be opened on every system (Windows): skipped.
    yield* Effect.scoped(
      fs.open(path.dirname(filePath), { flag: "r" }).pipe(Effect.flatMap((folder) => folder.sync)),
    ).pipe(Effect.ignore);
  });
  return { load, save } satisfies HeldWakesStore;
});

/**
 * The server's check that a refused idle compaction is still due: idle compaction on for the
 * thread's provider (`beforeCacheExpires`), the provider on for its project, and the window open
 * over the records upstream's worker reads (a copy of its query in
 * `orchestration-v2/IdleCompactionService.ts`: keep the two the same).
 */
export const compactionDueOver = (
  settings: ServerSettings.ServerSettingsService["Service"],
  projections: ProjectionStore.ProjectionStoreV2["Service"],
) =>
  Effect.fn("WorkerWakeSlots.compactionDue")(function* (command: MessageDispatch) {
    const runId = compactionRunOf(command);
    const current = yield* settings.getSettings;
    const thread = yield* projections.getThread(command.threadId);
    if (
      runId === null ||
      resolveIdleCompaction(current, thread.providerInstanceId) !== "beforeCacheExpires" ||
      !resolveProjectProviderInstanceEnabled(current, thread.projectId, thread.providerInstanceId)
    )
      return false;
    const active = thread.activeProviderThreadId === null ? [] : [thread.activeProviderThreadId];
    // The records upstream's idle compaction worker reads for its window.
    const records = yield* projections.getThreadRecords(
      command.threadId,
      [
        "runs",
        "messages",
        "providerThreads",
        "providerTurns",
        "runtimeRequests",
        "turnItems",
        "contextTransfers",
      ],
      {
        messageRunIds: [runId],
        turnItemStatuses: ["pending", "running", "waiting"],
        runStatuses: ["preparing", "starting", "running", "rolled_back"],
        includeLatestRun: true,
        providerThreadIds: active,
        providerTurnThreadIds: active,
        latestProviderTurnUsageOnly: true,
        runtimeRequestStatuses: ["pending"],
        contextTransferStatuses: ["pending"],
      },
    );
    return compactionWindowOpen(records, command, yield* Clock.currentTimeMillis);
  });

/** Upstream's orchestrator for the runtime's workers, gated as the file's doc says. */
export const layerOver = Layer.effect(
  Orchestrator.OrchestratorV2,
  Effect.gen(function* () {
    const orchestrator = yield* Orchestrator.OrchestratorV2;
    const projections = yield* ProjectionStore.ProjectionStoreV2;
    const config = yield* ServerConfig;
    const settings = yield* ServerSettings.ServerSettingsService;
    const path = yield* Path.Path;
    const slots = yield* makeWorkerWakeSlots({
      orchestrator,
      gate: yield* Effect.serviceOption(SlotGate.SlotGate),
      threadOf: (threadId) =>
        orchestrator
          .getThreadShell(threadId)
          .pipe(
            Effect.map((shell) =>
              shell === null || shell.deletedAt !== null || shell.archivedAt !== null
                ? null
                : { instanceId: shell.modelSelection.instanceId },
            ),
          ),
      questionOpen: Effect.fn("WorkerWakeSlots.questionOpen")(function* (parentThreadId, asked) {
        const request = yield* projections.getRuntimeRequest(asked.childThreadId, asked.requestId);
        if (request?.status !== "pending") return false;
        const { subagents } = yield* projections.getThreadRecords(parentThreadId, ["subagents"]);
        return !subagents.some(
          (task) => asked.taskIds.includes(task.id) && SETTLED_TASK.has(task.status),
        );
      }),
      compactionDue: compactionDueOver(settings, projections),
      store: yield* fileStore(path.join(config.stateDir, HELD_WAKES_FILE)),
    });
    // The first pass runs at once, so wakes from the file take their places in line first.
    yield* forkParked(slots.keepRetrying);
    return slots.orchestrator;
  }),
);

/** {@link layerOver} over the server's one gate (layers memoize by reference). */
export const layer = layerOver.pipe(
  Layer.provide(Layer.merge(SlotGate.layer, ProjectionStore.layer)),
);
