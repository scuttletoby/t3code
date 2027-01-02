/**
 * Fork: `t3_pending_request` lists a thread's pending approvals and answers one with a `decision`,
 * by childPromptAnswer.ts's rules: here for a task this thread delegated, or on the task's machine
 * for a linked one, after this machine checked the caller's task records (`checkForwarded`).
 */
import {
  type EnvironmentId,
  isRuntimeModeAbove,
  OrchestratorMcpFailure,
  type OrchestrationV2TurnItem,
  type OrchestrationV2RuntimeRequest,
  type OrchestrationV2ThreadProjection,
  ProviderApprovalDecision,
  ProviderRequestKind,
  RuntimeRequestId,
  type ThreadId,
} from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import {
  dispatchFailure,
  loadCaller,
  readCaller,
  readThread,
  unavailable,
} from "../mcp/threadAccess.ts";
import { makeCardWithdrawals, sameCard } from "./cardWithdrawals.ts";
import * as ChildPromptAnswer from "./childPromptAnswer.ts";
import { listOpenCards, withdrawOpenCard, WithdrawSuccess } from "./openCards.ts";
import { OpenCard } from "./openCardsRead.ts";
import { ambientReader } from "./remoteTaskPrompts.ts";

export const parameterFields = {
  decision: Schema.optional(
    ProviderApprovalDecision.annotate({
      description:
        "respond: decline or cancel an approval (list's `approvals`) of a task this thread delegated, instead of `answers`. Accept and the rest are the owner's.",
    }),
  ),
  withdraw: Schema.optional(
    Schema.String.annotate({
      description:
        "respond: take back a card nobody waits for (list's `cards`: yours and your helpers') instead of answering. Value: the reason. Never approves.",
    }),
  ),
};

const ListedApproval = Schema.Struct({
  requestId: RuntimeRequestId,
  kind: ProviderRequestKind,
  prompt: Schema.optional(Schema.String),
  /** The decisions an agent may give it (decline, cancel), of those the approval offers. */
  decisions: Schema.Array(ProviderApprovalDecision),
  /**
   * Only the owner answers it: an approval the owner's rules or the provider keep for a person, one
   * that offers an agent nothing, or one the caller may not answer (not in a run its own task started).
   */
  ownerOnly: Schema.Boolean,
});
export type ListedApproval = typeof ListedApproval.Type;

/** `list` with approvals and open cards, and a card taken back; first in the result union, so both are kept. */
export const ForkSuccess = Schema.Union([
  Schema.Struct({
    requestIds: Schema.Array(RuntimeRequestId),
    approvals: Schema.Array(ListedApproval),
    /** Absent from a machine before issue 3364. */
    cards: Schema.optional(Schema.Array(OpenCard)),
    /** A card list could not be read: `cards` may miss some. */
    cardsUnread: Schema.optional(Schema.Literal(true)),
  }),
  WithdrawSuccess,
]);

const isApprovalKind = Schema.is(ProviderRequestKind);
/**
 * What an agent may give (childPromptAnswer.ts): no adapter says yet that an agent may accept, so
 * an accept is always the owner's. An approval that lists no options takes both.
 */
const AGENT_DECISIONS: ReadonlyArray<ProviderApprovalDecision> = ["decline", "cancel"];

type ApprovalItem = Extract<OrchestrationV2TurnItem, { readonly type: "approval_request" }>;

const approvalItem = (
  turnItems: ReadonlyArray<OrchestrationV2TurnItem>,
  requestId: RuntimeRequestId,
): ApprovalItem | undefined =>
  turnItems.find(
    (item): item is ApprovalItem =>
      item.type === "approval_request" && item.requestId === requestId,
  );

/** A thread's pending approvals, oldest first, with what each offers the caller. */
const pendingApprovals = (
  projection: {
    readonly runtimeRequests: ReadonlyArray<OrchestrationV2RuntimeRequest>;
    readonly turnItems: ReadonlyArray<OrchestrationV2TurnItem>;
  },
  inTaskRun: (requestId: RuntimeRequestId) => boolean,
): ReadonlyArray<ListedApproval> =>
  projection.runtimeRequests.flatMap((request) => {
    if (request.status !== "pending" || !isApprovalKind(request.kind)) return [];
    const item = approvalItem(projection.turnItems, request.id);
    const ownerOnly =
      !inTaskRun(request.id) ||
      item === undefined ||
      item.fullAccessOverride !== undefined ||
      request.kind === "mcp-elicitation";
    const offered = item?.options?.map((option) => option.decision);
    const decisions = ownerOnly
      ? []
      : AGENT_DECISIONS.filter((decision) => offered === undefined || offered.includes(decision));
    return [
      {
        requestId: request.id,
        kind: request.kind,
        ...(item?.prompt === undefined ? {} : { prompt: item.prompt }),
        decisions,
        ownerOnly: ownerOnly || decisions.length === 0,
      },
    ];
  });

const APPROVAL_ITEMS = { turnItemTypes: ["approval_request" as const] };
const DECIDE_RECORDS = [
  "runtimeRequests",
  "turnItems",
  "runs",
  "nodes",
  "contextTransfers",
  "messages",
] as const;

/** A thread read for `list` or `respond` (`readThread`), with its caller. */
type ThreadRead = Pick<
  Effect.Success<ReturnType<typeof readCaller>>,
  "scope" | "caller" | "threads"
> & {
  readonly projection: Pick<
    OrchestrationV2ThreadProjection,
    "thread" | "runs" | "nodes" | "runtimeRequests" | "contextTransfers" | "messages"
  >;
};

/**
 * Who calls, and which of the thread's requests are in a run its own open task started
 * (childPromptAnswer.ts): `undefined` when the thread is not the caller's task at all.
 */
const callerTask = Effect.fn("fork.pendingRequestDecision.callerTask")(function* (
  caller: ThreadRead,
) {
  const { threads, projection } = caller;
  const link = caller.scope.client?.linked === true ? caller.scope.client : undefined;
  const callerThread =
    caller.caller !== undefined
      ? { environmentId: null, threadId: caller.caller.id }
      : link?.senderThread !== undefined
        ? { environmentId: link.senderThread.environmentId, threadId: link.senderThread.threadId }
        : undefined;
  if (callerThread === undefined) return undefined;
  const target = { environmentId: null, threadId: projection.thread.id };
  if (caller.caller !== undefined) {
    const tasks = (yield* threads
      .getThreadRecords(caller.caller.id, ["subagents"])
      .pipe(Effect.mapError(unavailable))).subagents;
    const task = ChildPromptAnswer.ownTaskOf({ caller: callerThread, callerTasks: tasks, target });
    if (task === undefined) return undefined;
    return {
      callerThread,
      target,
      inTaskRun: (requestId: RuntimeRequestId) =>
        ChildPromptAnswer.requestInLocalTask(task, projection, requestId),
    };
  }
  // A linked machine's call: it checked its own task records; this link delegated the thread.
  if (link === undefined || !ChildPromptAnswer.isLinkedTaskThread(projection.thread, link))
    return undefined;
  return {
    callerThread,
    target,
    inTaskRun: (requestId: RuntimeRequestId) =>
      ChildPromptAnswer.requestInLinkedTask(projection, requestId, link),
  };
});

/** `list`'s approvals: only those in a run the caller's own task started offer it anything. */
export const listApprovals = Effect.fn("fork.pendingRequestDecision.list")(function* (
  threadId: ThreadId | undefined,
) {
  const thread = yield* readThread(threadId, DECIDE_RECORDS, APPROVAL_ITEMS);
  // A task record that cannot be read offers nothing: the owner answers.
  const task = yield* callerTask(thread).pipe(Effect.orElseSucceed(() => undefined));
  return {
    approvals: pendingApprovals(thread.projection, task?.inTaskRun ?? (() => false)),
    ...(yield* listOpenCards(threadId)),
  };
});

const refusal = (plan: ChildPromptAnswer.ChildPromptAnswerRefused) =>
  new OrchestratorMcpFailure({
    code:
      plan.code === "notOwnTask" ||
      plan.code === "ownerOnly" ||
      plan.code === "callerWouldAsk" ||
      plan.code === "unattested"
        ? "capability_denied"
        : "invalid_request",
    message: `${plan.reason} (${plan.code})`,
  });

const FINAL =
  "This answer stays refused for this request (asking again gets the same); the owner answers it.";

/** A rejected answer keeps its receipt under its fixed id, so say it is final, not passing. */
const answerFailure = (error: Parameters<typeof dispatchFailure>[0]) => {
  if (error._tag === "OrchestratorCommandPreviouslyRejectedError") {
    return new OrchestratorMcpFailure({
      code: "invalid_request",
      message: `${Array.from(error.detail).slice(0, 800).join("")} ${FINAL}`,
    });
  }
  const failure = dispatchFailure(error);
  return error._tag === "OrchestratorDispatchError" ||
    error._tag === "OrchestratorCommandRejectedError"
    ? new OrchestratorMcpFailure({ code: failure.code, message: `${failure.message} ${FINAL}` })
    : failure;
};

/** `respond` with a `decision`: on the machine the approval waits on. */
export const decide = Effect.fn("fork.pendingRequestDecision.decide")(function* (input: {
  readonly threadId?: ThreadId | undefined;
  readonly requestId?: RuntimeRequestId | undefined;
  readonly decision?: ProviderApprovalDecision | undefined;
  readonly answers?: unknown;
}) {
  const decision = input.decision;
  if (input.requestId === undefined || decision === undefined || input.answers !== undefined)
    return yield* new OrchestratorMcpFailure({
      code: "invalid_request",
      message: "An approval's `respond` needs `requestId` and `decision`, without `answers`.",
    });
  const requestId = input.requestId;
  const caller = yield* readCaller();
  const thread = yield* readThread(input.threadId, DECIDE_RECORDS, APPROVAL_ITEMS);
  const { threads, projection } = thread;
  const item = approvalItem(projection.turnItems, requestId);
  // A local thread caller under an administrator's ceiling acts as if it ran at the ceiling.
  const ceiling = caller.scope.runtimeModeCeiling;
  const runtimeMode =
    ceiling !== undefined && isRuntimeModeAbove(caller.limits.runtimeMode, ceiling)
      ? ceiling
      : caller.limits.runtimeMode;
  const task = yield* callerTask(thread);
  if (task === undefined) return yield* refusal(ChildPromptAnswer.NOT_OWN_TASK);
  const { callerThread, target } = task;
  const inTaskRun = task.inTaskRun(requestId);
  const planned = ChildPromptAnswer.planRequestAnswer({
    caller: { ...callerThread, runtimeMode, interactionMode: caller.limits.interactionMode },
    target,
    requestId,
    request: projection.runtimeRequests.find((request) => request.id === requestId),
    inTaskRun,
    approval:
      item === undefined
        ? undefined
        : {
            requestId: item.requestId,
            requestKind: item.requestKind,
            fullAccessOverride: item.fullAccessOverride,
            options: item.options,
          },
    answer: { type: "decision", decision },
  });
  if (planned.type === "refused") return yield* refusal(planned);
  const result = yield* threads.dispatch(planned.command).pipe(Effect.mapError(answerFailure));
  return { sequence: result.sequence };
});

export const isForkAnswer = (input: { readonly decision?: unknown; readonly withdraw?: unknown }) =>
  input.decision !== undefined || input.withdraw !== undefined;

/** `respond` with a fork field: a card taken back, or an approval's `decision`. */
export const respond = (
  input: Parameters<typeof decide>[0] & {
    readonly withdraw?: string | undefined;
  },
) => {
  const { withdraw, ...rest } = input;
  if (withdraw === undefined) return decide(rest);
  return rest.decision === undefined && rest.answers === undefined
    ? withdrawOpenCard({ threadId: rest.threadId, requestId: rest.requestId, reason: withdraw })
    : Effect.fail(
        new OrchestratorMcpFailure({
          code: "invalid_request",
          message: "Give `withdraw` without `decision` or `answers`.",
        }),
      );
};

/**
 * Before a `respond` with a `decision` or `withdraw` goes to a linked machine, which sees no calling thread:
 * the target must be a task this thread delegated there, for a decision one still open. A refusal
 * sends nothing.
 */
export const checkForwarded = Effect.fn("fork.pendingRequestDecision.checkForwarded")(function* (
  params: {
    readonly action?: unknown;
    readonly decision?: unknown;
    readonly withdraw?: unknown;
    readonly threadId?: unknown;
    readonly requestId?: unknown;
  },
  environmentId: EnvironmentId | undefined,
) {
  const withdraws = params.withdraw !== undefined;
  if (params.action !== "respond" || (params.decision === undefined && !withdraws)) return;
  const { caller, threads } = yield* loadCaller();
  const threadId = params.threadId as ThreadId | undefined;
  const callerTasks =
    caller === undefined
      ? []
      : (yield* threads
          .getThreadRecords(caller.id, ["subagents"])
          .pipe(Effect.mapError(unavailable))).subagents;
  const own =
    caller !== undefined &&
    environmentId !== undefined &&
    threadId !== undefined &&
    (withdraws
      ? // A finished helper's card too: taking back gives no right.
        callerTasks.some(
          (task) =>
            task.remoteChild?.environmentId === environmentId &&
            task.remoteChild.threadId === threadId,
        )
      : ChildPromptAnswer.isOwnTask({
          caller: { threadId: caller.id },
          callerTasks,
          target: { environmentId, threadId },
        }));
  if (!own) return yield* refusal(ChildPromptAnswer.NOT_OWN_TASK);
  if (!withdraws || typeof params.requestId !== "string" || typeof params.withdraw !== "string")
    return;
  const read = yield* ambientReader;
  const answer = yield* read({ environmentId, threadId });
  if (answer.type !== "unknown" || answer.reason !== "unreachable") return;
  const withdrawal = {
    environmentId,
    threadId,
    requestId: RuntimeRequestId.make(params.requestId),
    reason: params.withdraw,
    parentThreadId: caller.id,
    providerInstanceId: caller.modelSelection.instanceId,
    at: yield* Clock.currentTimeMillis,
  };
  const saved = yield* (yield* makeCardWithdrawals)
    .update((waiting) =>
      waiting.some((each) => sameCard(each, withdrawal)) ? waiting : [...waiting, withdrawal],
    )
    .pipe(Effect.as(null), Effect.catch(Effect.succeed));
  return yield* new OrchestratorMcpFailure({
    code: "orchestration_error",
    message:
      saved === null
        ? "That machine cannot be reached now. Your take-back waits here and T3 sends it once the machine is back: do not send it again. Until then the card stays there."
        : `That machine cannot be reached now, and the take-back could not be kept (${saved}). Try again later.`,
  });
});
