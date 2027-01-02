// Fork: what the update barrier's stop would lose. An unanswered approval is asked again after the
// restart. An answer given while the barrier is up waits with its provider, which the restart ends,
// so the continued run gets it as text. What is queued behind such a run stays queued behind it.
import {
  CommandId,
  type OrchestrationV2Run,
  type OrchestrationV2RuntimeRequest,
  type OrchestrationV2ServerCommand,
  type ThreadId,
} from "@t3tools/contracts";
import type * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import { latestExecutedRun } from "@t3tools/shared/orchestrationV2ThreadError";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import type * as EffectOutbox from "../orchestration-v2/EffectOutbox.ts";
import type * as EventSink from "../orchestration-v2/EventSink.ts";
import type * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import type * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import type { HeldForUpdate, WorkAdmissionGate } from "../workAdmission.ts";

/**
 * How a request closed for the update is stored: expired, yet answerable by message. Nothing else
 * stores the two together, no older build reads it as a reason to stop the turn, and it keeps the
 * answer when there was one.
 */
const closedForUpdate = (request: OrchestrationV2RuntimeRequest) =>
  request.status === "expired" && request.responseCapability.type === "message";

const holdsAProvider = (request: OrchestrationV2RuntimeRequest) =>
  request.kind !== "dynamic_tool_call" &&
  request.kind !== "auth_refresh" &&
  request.responseCapability.type === "live";

/** Before the stop saves which runs go on. Safe to run again: a closed request is left alone. */
export const closeRequestsForUpdate = Effect.fn("fork.updateBarrier.closeRequestsForUpdate")(
  function* (
    threadId: ThreadId,
    deps: {
      readonly admission: Pick<WorkAdmissionGate, "barrier">;
      readonly projections: Pick<ProjectionStore.ProjectionStoreV2["Service"], "getThreadRecords">;
      readonly eventSink: Pick<EventSink.EventSinkV2["Service"], "write">;
      readonly ids: IdAllocator.IdAllocatorV2["Service"];
    },
  ) {
    const barrier = yield* deps.admission.barrier;
    if (barrier === undefined) return;
    const raisedAt = DateTime.makeUnsafe(barrier.raisedAt);
    const { runtimeRequests } = yield* deps.projections.getThreadRecords(
      threadId,
      ["runtimeRequests"],
      { runtimeRequestStatuses: ["pending", "resolved"] },
    );
    const requests = runtimeRequests.filter(
      (request) =>
        holdsAProvider(request) &&
        (request.status === "pending"
          ? request.kind !== "user_input"
          : request.status === "resolved" &&
            request.resolvedAt !== null &&
            DateTime.isGreaterThanOrEqualTo(request.resolvedAt, raisedAt)),
    );
    if (requests.length === 0) return;
    const now = yield* DateTime.now;
    const commandId = CommandId.make(
      `command:update-barrier:close-requests:${threadId}:${DateTime.formatIso(now)}`,
    );
    yield* deps.eventSink.write({
      commandId,
      events: yield* Effect.forEach(requests, (request) =>
        Effect.map(deps.ids.allocate.event({ threadId, commandId }), (id) => ({
          id,
          type: "runtime-request.updated" as const,
          threadId,
          nodeId: request.nodeId,
          occurredAt: now,
          payload: {
            ...request,
            status: "expired" as const,
            responseCapability: { type: "message" as const },
            resolvedAt: request.resolvedAt ?? now,
          },
        })),
      ),
    });
  },
);

/**
 * Whether the run the stop cut goes on by itself, so what is queued behind it still gets its turn:
 * its continuation was saved, or its question's card stays and the answer starts the next run.
 */
export const runGoesOnAfterUpdate = Effect.fn("fork.updateBarrier.runGoesOnAfterUpdate")(function* (
  hold: HeldForUpdate | undefined,
  projection: Pick<
    ProjectionStore.ProjectionRuntimeRecoveryState,
    "thread" | "runs" | "runtimeRequests"
  >,
  projections: Pick<ProjectionStore.ProjectionStoreV2["Service"], "getThreadRecords">,
  outbox: Pick<EffectOutbox.EffectOutboxV2["Service"], "get">,
) {
  if (hold === undefined || !projection.runs.some((run) => run.status === "queued")) return false;
  const waitsForAnswer = (request: OrchestrationV2RuntimeRequest) =>
    request.status === "pending" && request.kind === "user_input";
  if (projection.runtimeRequests.some(waitsForAnswer)) return true;
  return yield* Effect.gen(function* () {
    // Startup's own read holds only live runs; the stop already ended this one.
    const { runs } = yield* projections.getThreadRecords(projection.thread.id, ["runs"], {
      runStatuses: [],
      includeLatestExecutedRun: true,
    });
    const latest = latestExecutedRun(runs);
    if (latest === null) return false;
    const saved = yield* outbox.get(`effect:restart-continuation:${latest.id}`);
    return Option.isSome(saved) && saved.value.status === "pending";
  }).pipe(
    Effect.catch((cause) =>
      Effect.logWarning("Cannot tell if a run goes on after the update; its queue is held", {
        threadId: projection.thread.id,
        cause,
      }).pipe(Effect.as(false)),
    ),
  );
});

type MessageDispatch = Extract<OrchestrationV2ServerCommand, { readonly type: "message.dispatch" }>;

const ASK_AGAIN =
  "T3 Code was updated while you waited for an approval, so that call may or may not have run. Check that first, and make it again only if it did not: it then asks again.";

const DECLINED =
  "The user declined the approval you asked for, but T3 Code was updated before the answer reached you. That call did not run. Do not make it again unless the user asks for it:";

/** The continued run's prompt when the update closed a request: `text`, and the answer or "ask again". */
export const closedRequestsPrompt = Effect.fn("fork.updateBarrier.closedRequestsPrompt")(function* (
  text: string,
  threads: Pick<ThreadManagement.ThreadManagementService["Service"], "getThreadRecords">,
  { threadId }: { readonly threadId: ThreadId },
  source: Pick<OrchestrationV2Run, "id">,
) {
  const { runtimeRequests, turnItems } = yield* threads.getThreadRecords(
    threadId,
    ["runtimeRequests", "turnItems"],
    {
      runtimeRequestStatuses: ["expired"],
      turnItemTypes: ["approval_request", "user_input_request"],
      turnItemRunId: source.id,
    },
  );
  const closed = new Map(
    runtimeRequests.filter(closedForUpdate).map((request) => [request.id, request] as const),
  );
  const answers = turnItems.flatMap((item) =>
    item.type === "user_input_request" &&
    closed.has(item.requestId) &&
    item.questionAnswer !== undefined
      ? [item.questionAnswer]
      : [],
  );
  const approvals = turnItems.flatMap((item) => {
    if (item.type !== "approval_request") return [];
    const request = closed.get(item.requestId);
    return request === undefined ? [] : [{ item, request }];
  });
  const refusals = approvals.filter(
    ({ request }) => request.decision === "decline" || request.decision === "cancel",
  );
  const declined = refusals.map(({ item, request }) => {
    const call = item.prompt ?? item.reason ?? item.requestKind;
    const feedback = request.feedback?.trim();
    return feedback ? `${call}\n\nThe user said:\n${feedback}` : call;
  });
  const asked = approvals.length > refusals.length;
  const replies = answers.flatMap(({ answers: given, questionTextById, attachmentsByQuestionId }) =>
    [...new Set([...Object.keys(given), ...Object.keys(attachmentsByQuestionId)])].flatMap((id) => {
      const answer = given[id] ?? "";
      const text = (Array.isArray(answer) ? answer.join(", ") : String(answer)).trim();
      const attached = (attachmentsByQuestionId[id] ?? []).length > 0;
      const reply = text === "" && attached ? "See the attached files." : text;
      return reply === "" ? [] : [`${questionTextById?.[id] ?? id}\n${reply}`];
    }),
  );
  if (approvals.length === 0 && replies.length === 0) return {};
  const prompt: Partial<Pick<MessageDispatch, "text" | "attachments">> = {
    text: [
      text,
      ...(asked ? [ASK_AGAIN] : []),
      ...(declined.length === 0 ? [] : [DECLINED, ...declined]),
      ...(replies.length === 0
        ? []
        : [
            `Your question was answered, but the restart came before the answer reached you:\n\n${replies.join("\n\n")}`,
          ]),
    ].join("\n\n"),
    attachments: answers.flatMap((answer) => Object.values(answer.attachmentsByQuestionId).flat()),
  };
  return prompt;
});
