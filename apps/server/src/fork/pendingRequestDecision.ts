/**
 * Fork: `t3_pending_request` lists a thread's pending approvals and answers one with a `decision`,
 * by childPromptAnswer.ts's rules: here for a task this thread delegated, or on the task's machine
 * for a linked one, after this machine checked the caller's task records (`checkForwarded`).
 */
import {
  type EnvironmentId,
  OrchestratorMcpFailure,
  type OrchestrationV2TurnItem,
  type OrchestrationV2RuntimeRequest,
  ProviderApprovalDecision,
  ProviderRequestKind,
  RuntimeRequestId,
  type ThreadId,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import {
  dispatchFailure,
  loadCaller,
  readCaller,
  readThread,
  unavailable,
} from "../mcp/threadAccess.ts";
import * as ChildPromptAnswer from "./childPromptAnswer.ts";

export const parameterFields = {
  decision: Schema.optional(
    ProviderApprovalDecision.annotate({
      description:
        "respond: decide an approval (list's `approvals`) of a task this thread delegated, instead of `answers`: accept (from a full-access thread), decline or cancel. The owner answers the rest.",
    }),
  ),
};

const ListedApproval = Schema.Struct({
  requestId: RuntimeRequestId,
  kind: ProviderRequestKind,
  prompt: Schema.optional(Schema.String),
  /** The decisions the approval offers. */
  decisions: Schema.Array(ProviderApprovalDecision),
  /** Only the owner answers it: an approval the owner's rules or the provider keep for a person. */
  ownerOnly: Schema.Boolean,
});
export type ListedApproval = typeof ListedApproval.Type;

/** `list` with approvals; first in the result union, so the approvals are kept. */
export const ListSuccess = Schema.Struct({
  requestIds: Schema.Array(RuntimeRequestId),
  approvals: Schema.Array(ListedApproval),
});

const isApprovalKind = Schema.is(ProviderRequestKind);
const ALL_DECISIONS = ProviderApprovalDecision.literals;

type ApprovalItem = Extract<OrchestrationV2TurnItem, { readonly type: "approval_request" }>;

const approvalItem = (
  turnItems: ReadonlyArray<OrchestrationV2TurnItem>,
  requestId: RuntimeRequestId,
): ApprovalItem | undefined =>
  turnItems.find(
    (item): item is ApprovalItem =>
      item.type === "approval_request" && item.requestId === requestId,
  );

/** A thread's pending approvals, oldest first, with what each offers. */
export const pendingApprovals = (projection: {
  readonly runtimeRequests: ReadonlyArray<OrchestrationV2RuntimeRequest>;
  readonly turnItems: ReadonlyArray<OrchestrationV2TurnItem>;
}): ReadonlyArray<ListedApproval> =>
  projection.runtimeRequests.flatMap((request) => {
    if (request.status !== "pending" || !isApprovalKind(request.kind)) return [];
    const item = approvalItem(projection.turnItems, request.id);
    return [
      {
        requestId: request.id,
        kind: request.kind,
        ...(item?.prompt === undefined ? {} : { prompt: item.prompt }),
        decisions: item?.options?.map((option) => option.decision) ?? [...ALL_DECISIONS],
        ownerOnly:
          item === undefined ||
          item.fullAccessOverride !== undefined ||
          request.kind === "mcp-elicitation",
      },
    ];
  });

const APPROVAL_RECORDS = ["runtimeRequests", "turnItems"] as const;
const APPROVAL_ITEMS = { turnItemTypes: ["approval_request" as const] };

export const listApprovals = Effect.fn("fork.pendingRequestDecision.list")(function* (
  threadId: ThreadId | undefined,
) {
  const { projection } = yield* readThread(threadId, APPROVAL_RECORDS, APPROVAL_ITEMS);
  return { approvals: pendingApprovals(projection) };
});

const refusal = (plan: ChildPromptAnswer.ChildPromptAnswerRefused) =>
  new OrchestratorMcpFailure({
    code:
      plan.code === "notOwnTask" || plan.code === "ownerOnly" || plan.code === "callerWouldAsk"
        ? "capability_denied"
        : "invalid_request",
    message: `${plan.reason} (${plan.code})`,
  });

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
  const { threads, projection } = yield* readThread(
    input.threadId,
    APPROVAL_RECORDS,
    APPROVAL_ITEMS,
  );
  const item = approvalItem(projection.turnItems, requestId);
  const plan: Omit<ChildPromptAnswer.ChildPromptAnswerInput, "callerTasks"> = {
    caller: {
      threadId: caller.caller?.id ?? projection.thread.id,
      runtimeMode: caller.limits.runtimeMode,
    },
    target: { environmentId: null, threadId: projection.thread.id },
    requestId,
    request: projection.runtimeRequests.find((request) => request.id === requestId),
    approval:
      item === undefined
        ? undefined
        : { fullAccessOverride: item.fullAccessOverride, options: item.options },
    answer: { type: "decision", decision },
  };
  const link = caller.scope.client?.linked === true ? caller.scope.client : undefined;
  const planned =
    caller.caller !== undefined
      ? ChildPromptAnswer.planChildPromptAnswer({
          ...plan,
          callerTasks: (yield* threads
            .getThreadRecords(caller.caller.id, ["subagents"])
            .pipe(Effect.mapError(unavailable))).subagents,
        })
      : // A linked machine's call: it checked its own task records; the task is one it started.
        link !== undefined && projection.thread.linkOrigin?.sessionId === link.sessionId
        ? ChildPromptAnswer.planRequestAnswer(plan)
        : ChildPromptAnswer.NOT_OWN_TASK;
  if (planned.type === "refused") return yield* refusal(planned);
  const result = yield* threads.dispatch(planned.command).pipe(Effect.mapError(dispatchFailure));
  return { sequence: result.sequence };
});

/**
 * Before a `respond` with a `decision` goes to a linked machine, which sees no calling thread:
 * the target must be a task this thread delegated there. A refusal sends nothing.
 */
export const checkForwarded = Effect.fn("fork.pendingRequestDecision.checkForwarded")(function* (
  params: { readonly action?: unknown; readonly decision?: unknown; readonly threadId?: unknown },
  environmentId: EnvironmentId | undefined,
) {
  if (params.action !== "respond" || params.decision === undefined) return;
  const { caller, threads } = yield* loadCaller();
  const threadId = params.threadId as ThreadId | undefined;
  const own =
    caller !== undefined &&
    environmentId !== undefined &&
    threadId !== undefined &&
    ChildPromptAnswer.isOwnTask({
      callerTasks: (yield* threads
        .getThreadRecords(caller.id, ["subagents"])
        .pipe(Effect.mapError(unavailable))).subagents,
      target: { environmentId, threadId },
    });
  if (!own) return yield* refusal(ChildPromptAnswer.NOT_OWN_TASK);
});
