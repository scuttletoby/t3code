/**
 * Fork: the handoff facts read from a thread's records. Pure, and the one source of "quiet" for both
 * the handoff service's decision and its busy check (`handoffDispatch.ts`, right before the send),
 * so the two can never disagree. */
import {
  isDelegatedAppThread,
  type OrchestrationV2Run,
  type OrchestrationV2ThreadProjection,
  type OrchestrationV2TurnItem,
  type ThreadId,
} from "@t3tools/contracts";
import {
  backgroundWorkHoldsCompletion,
  derivePendingBackgroundWork,
} from "@t3tools/shared/orchestrationV2PendingBackgroundWork";
import { runRanAfter } from "@t3tools/shared/orchestrationV2ThreadError";

import { isActiveRun } from "../../orchestration-v2/CommandPolicy.ts";
import { type HandoffBlocker, type HandoffFacts, handoffFullLine } from "./handoffDecision.ts";

export type HandoffRecords = Pick<
  OrchestrationV2ThreadProjection,
  | "thread"
  | "runs"
  | "messages"
  | "providerThreads"
  | "providerTurns"
  | "runtimeRequests"
  | "turnItems"
  | "contextTransfers"
>;

/**
 * A handoff message's id: `handoff:<thread>:<run>`, then `:turn` when it was queued while that run
 * was still working, to carry its request on (`turnMove.ts`), `:loud` when the run must alert (the
 * relay may not have shown the person's finish, `handoffRelayView.ts`), and `:retry1` for its one
 * retry.
 */
export const HANDOFF_MESSAGE_PREFIX = "handoff:";
export const HANDOFF_LOUD_SUFFIX = ":loud";
export const HANDOFF_RETRY_SUFFIX = ":retry1";
export const HANDOFF_TURN_SUFFIX = ":turn";

/** The source run a handoff message names and its marks; null for any other id. */
export function parseHandoffMessageId(
  threadId: ThreadId,
  messageId: string,
): {
  readonly runId: string;
  readonly loud: boolean;
  readonly retry: boolean;
  /** It carries on the request its source run was still working on. */
  readonly turn: boolean;
} | null {
  const prefix = `${HANDOFF_MESSAGE_PREFIX}${threadId}:`;
  if (!messageId.startsWith(prefix)) return null;
  let rest = messageId.slice(prefix.length);
  const retry = rest.endsWith(HANDOFF_RETRY_SUFFIX);
  if (retry) rest = rest.slice(0, -HANDOFF_RETRY_SUFFIX.length);
  const loud = rest.endsWith(HANDOFF_LOUD_SUFFIX);
  if (loud) rest = rest.slice(0, -HANDOFF_LOUD_SUFFIX.length);
  const turn = rest.endsWith(HANDOFF_TURN_SUFFIX);
  const runId = turn ? rest.slice(0, -HANDOFF_TURN_SUFFIX.length) : rest;
  return runId === "" ? null : { runId, loud, retry, turn };
}

/**
 * Write turn message id: `handoff-write:<thread>:<run>`, then `:resend` (sent again after a restart;
 * first, so readers of the last marks still read them), `:account` (account order), `:fallback` (any
 * trigger but idle), `:loud` (alerts). The command id has no other mark: one write turn per trigger.
 */
export const HANDOFF_WRITE_PREFIX = "handoff-write:";
export const HANDOFF_RESEND_MARK = ":resend";
export const HANDOFF_ACCOUNT_SUFFIX = ":account";
export const HANDOFF_FALLBACK_SUFFIX = ":fallback";
export const handoffWriteIds = (
  threadId: ThreadId,
  sourceRunId: string,
  marks: {
    readonly loud?: boolean;
    readonly fallback?: boolean;
    readonly account?: boolean;
    readonly resend?: boolean;
  } = {},
) => {
  const resend = marks.resend === true ? HANDOFF_RESEND_MARK : "";
  return {
    commandId: `server:${HANDOFF_WRITE_PREFIX}${threadId}:${sourceRunId}${resend}`,
    messageId: `${HANDOFF_WRITE_PREFIX}${threadId}:${sourceRunId}${resend}${marks.account === true ? HANDOFF_ACCOUNT_SUFFIX : ""}${marks.fallback === true ? HANDOFF_FALLBACK_SUFFIX : ""}${marks.loud === true ? HANDOFF_LOUD_SUFFIX : ""}`,
  };
};

/**
 * The source run a write turn's message id names, whether it alerts, whether the fallback
 * follows its failure, whether the account order started it, and whether it is the send again
 * after a restart; null for any other id.
 */
export function parseHandoffWrite(
  threadId: ThreadId,
  messageId: string,
): {
  readonly runId: string;
  readonly loud: boolean;
  readonly fallback: boolean;
  readonly account: boolean;
  readonly resend: boolean;
} | null {
  const prefix = `${HANDOFF_WRITE_PREFIX}${threadId}:`;
  if (!messageId.startsWith(prefix)) return null;
  let rest = messageId.slice(prefix.length);
  const loud = rest.endsWith(HANDOFF_LOUD_SUFFIX);
  if (loud) rest = rest.slice(0, -HANDOFF_LOUD_SUFFIX.length);
  const fallback = rest.endsWith(HANDOFF_FALLBACK_SUFFIX);
  if (fallback) rest = rest.slice(0, -HANDOFF_FALLBACK_SUFFIX.length);
  const account = rest.endsWith(HANDOFF_ACCOUNT_SUFFIX);
  if (account) rest = rest.slice(0, -HANDOFF_ACCOUNT_SUFFIX.length);
  const resend = rest.endsWith(HANDOFF_RESEND_MARK);
  const runId = resend ? rest.slice(0, -HANDOFF_RESEND_MARK.length) : rest;
  return runId === "" ? null : { runId, loud, fallback, account, resend };
}

/**
 * A handoff's first send or a write turn that was cancelled before it started, which
 * `HandoffService.rearm` sends once more when a restart's recovery cancelled it (`:retry1` and
 * `:resend` are those sends, so neither is sent again).
 */
const sentAgainAfterRestart = (threadId: ThreadId, run: OrchestrationV2Run) => {
  if (run.status !== "cancelled" || run.startedAt !== null) return false;
  if (run.restartContinuationOfRunId !== undefined) return false;
  const handoff = parseHandoffMessageId(threadId, run.userMessageId);
  if (handoff !== null) return !handoff.retry;
  return parseHandoffWrite(threadId, run.userMessageId)?.resend === false;
};

/** The run that ended last of those not queued (upstream's `runRanAfter`), if it is sent again. */
export const cutSendToRepeat = (
  threadId: ThreadId,
  runs: ReadonlyArray<OrchestrationV2Run>,
): OrchestrationV2Run | undefined => {
  const newest = withoutQueued({ runs }).runs.reduce<OrchestrationV2Run | undefined>(
    (latest, run) => (latest === undefined || runRanAfter(run, latest) ? run : latest),
    undefined,
  );
  return newest !== undefined && sentAgainAfterRestart(threadId, newest) ? newest : undefined;
};

/** The source run a write turn's message id names; null for any other id. */
export const parseHandoffWriteMessageId = (threadId: ThreadId, messageId: string): string | null =>
  parseHandoffWrite(threadId, messageId)?.runId ?? null;

/**
 * Whether two message ids are one send of a source run's handoff or write turn: a `:retry1` or a
 * `:resend` is a send of its own; `:loud` and the other marks aside.
 */
export function sameHandoffMessage(threadId: ThreadId, left: string, right: string): boolean {
  const handoff = parseHandoffMessageId(threadId, left);
  if (handoff !== null) {
    const other = parseHandoffMessageId(threadId, right);
    return other?.runId === handoff.runId && other.retry === handoff.retry;
  }
  const write = parseHandoffWrite(threadId, left);
  const other = parseHandoffWrite(threadId, right);
  return write !== null && other?.runId === write.runId && other.resend === write.resend;
}

/** More than upstream's chain of restart continuations (3, `RestartContinuation.ts`) ever makes. */
const MAX_CONTINUATIONS = 8;

/** The turn that writes a handoff's notes, and its restart continuations, oldest first. */
export interface HandoffWriteChain {
  readonly write: NonNullable<ReturnType<typeof parseHandoffWrite>> & {
    /** Not a write turn: the run itself, moved while it worked, ends with the notes (`turnMove.ts`). */
    readonly turn: boolean;
  };
  readonly chain: ReadonlyArray<OrchestrationV2Run>;
}

/** `run` and the runs it continues after restarts, oldest first; null for a broken or looping chain. */
export function restartChain(
  run: OrchestrationV2Run,
  runs: ReadonlyArray<OrchestrationV2Run>,
): ReadonlyArray<OrchestrationV2Run> | null {
  const chain = [run];
  for (let current = run; current.restartContinuationOfRunId !== undefined;) {
    const prior = runs.find((candidate) => candidate.id === current.restartContinuationOfRunId);
    if (
      prior === undefined ||
      chain.some((member) => member.id === prior.id) ||
      chain.length > MAX_CONTINUATIONS
    ) {
      return null;
    }
    chain.unshift(prior);
    current = prior;
  }
  return chain;
}

/**
 * The write turn a run is, or continues after a restart; null for any other run. A working run whose
 * handoff waits queued behind it (`:turn`) counts too, as its last reply is the notes: `runs` must
 * then hold the queued runs.
 */
export function handoffWriteChain(
  threadId: ThreadId,
  run: OrchestrationV2Run,
  runs: ReadonlyArray<OrchestrationV2Run>,
): HandoffWriteChain | null {
  const chain = restartChain(run, runs);
  if (chain === null) return null;
  const write = parseHandoffWrite(threadId, chain[0]!.userMessageId);
  if (write !== null) return { write: { ...write, turn: false }, chain };
  for (const queued of runs) {
    if (queued.status !== "queued") continue;
    const handoff = parseHandoffMessageId(threadId, queued.userMessageId);
    if (handoff?.turn !== true || handoff.retry) continue;
    const from = chain.findIndex((member) => member.id === handoff.runId);
    if (from === -1) continue;
    return {
      write: {
        runId: handoff.runId,
        loud: handoff.loud,
        fallback: true,
        account: false,
        resend: false,
        turn: true,
      },
      chain: chain.slice(from),
    };
  }
  return null;
}

/**
 * A write turn's chain (`handoffWriteChain`) as one turn's items, in order: the continuations'
 * prompts are upstream's, not a message that joined the write turn, so they are left out.
 */
export function handoffWriteItems(
  chain: ReadonlyArray<OrchestrationV2Run>,
  items: ReadonlyArray<OrchestrationV2TurnItem>,
): ReadonlyArray<OrchestrationV2TurnItem> {
  const position = new Map(chain.map((member, index) => [member.id as string, index]));
  const prompts = new Set<string>(chain.slice(1).map((member) => member.userMessageId));
  return items
    .flatMap((item) => {
      const at = item.runId === null ? undefined : position.get(item.runId);
      if (at === undefined) return [];
      return item.type === "user_message" && prompts.has(item.messageId) ? [] : [{ at, item }];
    })
    .toSorted((left, right) => left.at - right.at || left.item.ordinal - right.item.ordinal)
    .map(({ item }, ordinal) => ({ ...item, ordinal }));
}

/** A write turn that ended this way may be followed by its handoff (the service judged it). */
const WRITE_ENDS_BEFORE_HANDOFF = new Set(["completed", "failed", "interrupted", "cancelled"]);

/** The newest started run that is part of the thread (queued runs and removed queued messages are excluded). */
export function latestStartedRun(
  runs: ReadonlyArray<OrchestrationV2Run>,
): OrchestrationV2Run | undefined {
  return runs
    .filter(
      (run) => run.status !== "queued" && (run.status !== "cancelled" || run.startedAt !== null),
    )
    .reduce<OrchestrationV2Run | undefined>(
      (latest, run) => (latest === undefined || run.ordinal > latest.ordinal ? run : latest),
      undefined,
    );
}

/**
 * The run that started the current fresh session: the newest handoff run that started. Absent for
 * a thread never handed off. Its first provider turn's size is the session's start size.
 */
export function sessionStartRun(
  runs: ReadonlyArray<OrchestrationV2Run>,
): OrchestrationV2Run | undefined {
  return latestStartedRun(
    runs.filter(
      (run) => run.status !== "queued" && run.userMessageId.startsWith(HANDOFF_MESSAGE_PREFIX),
    ),
  );
}

/**
 * The handoff that waits queued behind its own write turn (`dispatchBehindWrite`), so a message
 * that comes later runs after it; undefined for none. `sourceRunId`: only that run's.
 */
export function handoffBehindWrite(
  threadId: ThreadId,
  runs: ReadonlyArray<OrchestrationV2Run>,
  sourceRunId?: string,
): OrchestrationV2Run | undefined {
  return runs.find((run) => {
    if (run.status !== "queued") return false;
    const handoff = parseHandoffMessageId(threadId, run.userMessageId);
    return (
      handoff !== null &&
      !handoff.retry &&
      (sourceRunId === undefined || handoff.runId === sourceRunId) &&
      (handoff.turn ||
        runs.some(
          (other) => parseHandoffWriteMessageId(threadId, other.userMessageId) === handoff.runId,
        ))
    );
  });
}

/**
 * The session's own wake (its background agent or command ended): what it says is buffered in that
 * session alone, so in a fresh one its run ends empty and the result is lost. Upstream's rule too
 * (`isClaudeProviderContinuationTurn`).
 */
const isSessionWake = (message: HandoffRecords["messages"][number]) =>
  message.createdBy === "agent" && message.creationSource === "provider";

/**
 * The records without the queued runs: the thread as the first of them finds it. A queued wake of
 * the session stays, and keeps the thread busy: it goes first, and its own turn end decides again.
 */
export const withoutQueued = <
  Records extends {
    readonly runs: ReadonlyArray<OrchestrationV2Run>;
    readonly messages?: HandoffRecords["messages"];
  },
>(
  records: Records,
): Records => {
  const wakes = new Set(records.messages?.filter(isSessionWake).map((message) => message.id));
  return {
    ...records,
    runs: records.runs.filter((run) => run.status !== "queued" || wakes.has(run.userMessageId)),
  };
};

/**
 * The run a tool call belongs to: the one under way. A queued follow-up is newer but has not
 * started; the newest run stands in when none reads as under way yet.
 */
export function runUnderWay(
  runs: ReadonlyArray<OrchestrationV2Run>,
): OrchestrationV2Run | undefined {
  return runs.find(isActiveRun) ?? latestStartedRun(runs);
}

/**
 * The records as they read once `runId` ends, completed: the turn end's facts for a run still under
 * way. Only that run's own activity goes; a queued follow-up still counts as a blocker.
 */
export function recordsAtRunEnd<
  Records extends { readonly runs: ReadonlyArray<OrchestrationV2Run> },
>(records: Records, runId: string): Records {
  return {
    ...records,
    runs: records.runs.map((run) =>
      run.id === runId && isActiveRun(run) ? { ...run, status: "completed" as const } : run,
    ),
  };
}

/**
 * The session's own work only; a PR watch is a T3 wait on the thread, so it is not passed, and a T3
 * child's row (`app_owned`, as upstream's `deriveBlockedOnThreadWait` skips it) is left out.
 */
const sessionBackgroundWork = (records: Omit<HandoffRecords, "providerTurns">) =>
  derivePendingBackgroundWork({
    latestRun: latestStartedRun(records.runs) ?? null,
    runs: records.runs,
    providerThreads: records.providerThreads,
    turnItems: records.turnItems.filter(
      (item) => !(item.type === "subagent" && item.origin === "app_owned"),
    ),
    activeProviderThreadId: records.thread.activeProviderThreadId,
  });

/** A command or monitor, as often a dev server as a wait: a due size handoff waits this long. */
export const HANDOFF_COMMAND_WAIT_MS = 10 * 60_000;
/** Work that ends by itself: an agent, or a command the agent said it waits for. */
export const HANDOFF_AGENT_WAIT_MS = 30 * 60_000;

/** The session's background work, each with how long a due size handoff waits for it. */
export const backgroundWaits = (records: Omit<HandoffRecords, "providerTurns">) =>
  sessionBackgroundWork(records).map((task) => ({
    taskId: task.taskId,
    waitMs: backgroundWorkHoldsCompletion([task]) ? HANDOFF_AGENT_WAIT_MS : HANDOFF_COMMAND_WAIT_MS,
  }));

/** What keeps the thread from being quiet (design 4.2). Running T3 children never block. */
export function handoffBlockers(
  records: Omit<HandoffRecords, "providerTurns">,
): ReadonlyArray<HandoffBlocker> {
  const { thread, runs, messages } = records;
  const blockers: Array<HandoffBlocker> = [];
  if (runs.some((run) => run.status === "queued" || isActiveRun(run))) {
    blockers.push({ kind: "run-active" });
  }
  if (records.runtimeRequests.some((request) => request.status === "pending")) {
    blockers.push({ kind: "request-pending" });
  }
  // As upstream's `/compact` check: a delivered child result whose message has not landed yet.
  if (
    runs.some(
      (run) =>
        run.delegatedCompletion?.disposition === "open" &&
        run.delegatedCompletion.delivery !== null &&
        !messages.some((message) => message.id === run.delegatedCompletion?.delivery?.messageId),
    )
  ) {
    blockers.push({ kind: "child-result-waiting" });
  }
  if (records.contextTransfers.some((transfer) => transfer.status === "pending")) {
    blockers.push({ kind: "fork-or-merge" });
  }
  const background = sessionBackgroundWork(records);
  if (background.length > 0) {
    blockers.push({
      kind: "background-work",
      detail: background.map((task) => task.description ?? task.taskId).join(", "),
    });
  }
  const active = records.providerThreads.find((p) => p.id === thread.activeProviderThreadId);
  if (active?.goal?.status === "active") blockers.push({ kind: "goal-active" });
  return blockers;
}

/** The active session's newest size reading; undefined when it has none yet. */
export function newestTokenUsage(
  providerTurns: HandoffRecords["providerTurns"],
  activeProviderThreadId: string | null,
) {
  return providerTurns
    .flatMap((turn) =>
      turn.providerThreadId !== activeProviderThreadId || turn.tokenUsage === undefined
        ? []
        : [turn.tokenUsage],
    )
    .toSorted((left, right) => Date.parse(right.updatedAt) - Date.parse(left.updatedAt))[0];
}

/** Claude compacts this far under its window (upstream's `CLAUDE_AUTO_COMPACT_RESERVE_TOKENS`). */
const COMPACT_RESERVE_TOKENS = 33_000;

/**
 * Where Claude compacts the session: the reported threshold (a set `autoCompactWindow`), else the
 * reserve under the model's window; undefined when neither is known.
 */
export function compactAtTokens(usage: ReturnType<typeof newestTokenUsage>): number | undefined {
  if (usage?.autoCompactThreshold !== undefined) return usage.autoCompactThreshold;
  const window = usage?.maxTokens;
  return typeof window === "number" && window > COMPACT_RESERVE_TOKENS
    ? window - COMPACT_RESERVE_TOKENS
    : undefined;
}

/**
 * Where an ordinary thread (mode `off`) hands off at a turn end. Absent for a delegated child: its
 * turn end hands its result to the parent, and most never run again, so a fresh session is waste.
 */
export const fullLineOf = (
  thread: HandoffRecords["thread"],
  usage: ReturnType<typeof newestTokenUsage>,
): { readonly usedTokens: number; readonly at: number } | undefined => {
  return isDelegatedAppThread(thread) ? undefined : midTurnFullLine(usage);
};

/** Where a thread moves while its turn works (`turnMove.ts`), a delegated child's too. */
export const midTurnFullLine = (
  usage: ReturnType<typeof newestTokenUsage>,
): { readonly usedTokens: number; readonly at: number } | undefined => {
  const at = usage === undefined ? undefined : handoffFullLine(compactAtTokens(usage));
  return usage === undefined || at === undefined ? undefined : { usedTokens: usage.usedTokens, at };
};

/**
 * Whether a working turn's size is stored at once (`turnUsageCheckpoints.ts` holds others back for
 * 10 s): the check before a tool call reads the stored one, and a fast turn reads from under the
 * full line to past the compact point in less.
 */
export const nearCompaction = (usage: ReturnType<typeof newestTokenUsage>): boolean => {
  const full = midTurnFullLine(usage);
  return full !== undefined && full.usedTokens >= full.at;
};

export const threadAvailable = (thread: HandoffRecords["thread"]) =>
  thread.deletedAt === null &&
  thread.archivedAt === null &&
  (thread.handoff === undefined || thread.handoff.state === "failed");

/** The decision's facts, less the settings and the trigger, which the service adds. */
export function handoffThreadFacts(
  records: HandoffRecords,
): Pick<
  HandoffFacts,
  | "threadAvailable"
  | "lastRun"
  | "usedTokens"
  | "compactAtTokens"
  | "startTokens"
  | "cacheExpiresAtMs"
  | "blockers"
> {
  const { thread } = records;
  const run = latestStartedRun(records.runs);
  const text = records.messages.find((message) => message.id === run?.userMessageId)?.text;
  const active = records.providerTurns.filter(
    (turn) => turn.providerThreadId === thread.activeProviderThreadId,
  );
  const usage = newestTokenUsage(records.providerTurns, thread.activeProviderThreadId);
  // The fresh session's start size: its handoff run's first measured turn in the active session.
  const startAttempt = sessionStartRun(records.runs)?.activeAttemptId ?? null;
  const start =
    startAttempt === null
      ? undefined
      : active
          .filter((turn) => turn.runAttemptId === startAttempt && turn.tokenUsage !== undefined)
          .toSorted((left, right) => left.ordinal - right.ordinal)[0]?.tokenUsage;
  return {
    threadAvailable: threadAvailable(thread),
    lastRun:
      run === undefined
        ? undefined
        : {
            id: run.id,
            kind: run.userMessageId.startsWith(HANDOFF_MESSAGE_PREFIX)
              ? "handoff"
              : handoffWriteChain(thread.id, run, records.runs) !== null
                ? "handoff-write"
                : text?.trim().toLowerCase() === "/compact"
                  ? "compact"
                  : "turn",
            state:
              run.status === "completed" || run.status === "failed" ? run.status : "interrupted",
          },
    usedTokens: usage?.usedTokens,
    compactAtTokens: compactAtTokens(usage),
    startTokens: start?.usedTokens,
    cacheExpiresAtMs:
      usage?.promptCacheExpiresAt === undefined
        ? undefined
        : Date.parse(usage.promptCacheExpiresAt),
    blockers: handoffBlockers(records),
  };
}

/**
 * The busy check: true drops a handoff message for a thread archived, deleted, no longer quiet, or
 * no longer at the run it was made from. `dispatchHandoff` asks it right before the send; other messages pass.
 * `holds`: which blockers count (a size handoff goes past some, `sizeHandoffHolds`); default all.
 */
export function handoffDispatchDropped(
  command: { readonly threadId: ThreadId; readonly messageId: string },
  projection: Omit<HandoffRecords, "providerTurns">,
  holds: (blocker: HandoffBlocker) => boolean = () => true,
): boolean {
  const handoff = parseHandoffMessageId(command.threadId, command.messageId);
  const write = parseHandoffWriteMessageId(command.threadId, command.messageId);
  if (handoff === null && write === null) return false;
  if (!threadAvailable(projection.thread)) return true;
  if (handoffBlockers(projection).some(holds)) return true;
  const latest = latestStartedRun(projection.runs);
  // A write turn starts only at its source run.
  if (handoff === null) return latest?.id !== write;
  // The retry follows only its own failed or recovery-cancelled first send (one cancelled before
  // it started, too, when nothing started since): never a stopped one, and never a retry.
  if (handoff.retry) {
    const first = command.messageId.slice(0, -HANDOFF_RETRY_SUFFIX.length);
    const own =
      latest?.userMessageId === first
        ? latest
        : projection.runs.find(
            (run) =>
              run.userMessageId === first &&
              run.status === "cancelled" &&
              run.startedAt === null &&
              (latest === undefined || run.ordinal > latest.ordinal),
          );
    return (
      handoff.runId.endsWith(HANDOFF_RETRY_SUFFIX) ||
      own === undefined ||
      (own.status !== "failed" && own.status !== "cancelled")
    );
  }
  // After its source run, only that run's own write turn (or its restart continuation), once it
  // ended: the service judged it (a reply that counts, or a failed or timed-out one at the size
  // backstop: parts 1, 3 and 4).
  const written =
    latest !== undefined &&
    WRITE_ENDS_BEFORE_HANDOFF.has(latest.status) &&
    (handoff.turn
      ? restartChain(latest, projection.runs)?.some((run) => run.id === handoff.runId) === true
      : handoffWriteChain(command.threadId, latest, projection.runs)?.write.runId ===
        handoff.runId);
  return latest?.id !== handoff.runId && !written;
}

/**
 * Whether the handoff of `sourceRunId` was taken out of the queue before its run started, with no
 * send of it waiting or running now. A send again with its ids makes no new run (upstream keeps
 * the first command's receipt), so nothing starts it any more: nothing may wait for it.
 */
export const handoffRunRemoved = (
  threadId: ThreadId,
  sourceRunId: string,
  runs: ReadonlyArray<OrchestrationV2Run>,
) => {
  const own = runs.filter(
    (run) => parseHandoffMessageId(threadId, run.userMessageId)?.runId === sourceRunId,
  );
  return (
    own.some((run) => run.status === "cancelled" && run.startedAt === null) &&
    !own.some((run) => run.status === "queued" || isActiveRun(run))
  );
};

/** A handoff run that carries a moved turn on: it works as that turn did, so it takes steers too. */
export const carriesMovedTurn = (threadId: ThreadId, run: { readonly userMessageId: string }) =>
  parseHandoffMessageId(threadId, run.userMessageId)?.turn === true;

/**
 * A handoff's own send (its write turn, a restart's continuation of it, a turn being moved, or its
 * run): a held queue starts it (threadQueueGate.ts).
 */
export const isHandoffSend = (
  threadId: ThreadId,
  send: {
    readonly userMessageId: string;
    readonly restartContinuationOfRunId?: string | undefined;
  },
  runs: ReadonlyArray<OrchestrationV2Run>,
) => {
  if (
    parseHandoffMessageId(threadId, send.userMessageId) !== null ||
    parseHandoffWriteMessageId(threadId, send.userMessageId) !== null
  ) {
    return true;
  }
  return runs.some(
    (run) =>
      (run.id === send.restartContinuationOfRunId || run.userMessageId === send.userMessageId) &&
      handoffWriteChain(threadId, run, runs) !== null,
  );
};
