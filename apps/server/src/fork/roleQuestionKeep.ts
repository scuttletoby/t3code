/**
 * Fork (issue 808): a role thread's question call. A kept question's record is written before the
 * "not answered yet" reply comes back, so a stop half-way loses none; anything that fails waits as
 * upstream does.
 */
import type { OrchestrationV2UserInputQuestion } from "@t3tools/contracts/orchestrationV2";
import * as Cause from "effect/Cause";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";

import { ServerSettingsService } from "../serverSettings.ts";
import { OwnerQuestionStore } from "./ownerQuestionStore.ts";
import {
  ownerQuestionId,
  ownerQuestionReply,
  planRoleQuestion,
  type RoleQuestionPlan,
  type RoleQuestionThread,
} from "./roleQuestion.ts";

export interface RoleQuestionCall {
  /** The thread asking, as it is now; null when it cannot be found. */
  readonly thread: RoleQuestionThread | null;
  readonly toolCallId: string;
  readonly questions: ReadonlyArray<OrchestrationV2UserInputQuestion>;
}

const WAIT: RoleQuestionPlan = { type: "wait" };

/**
 * `wait` (upstream: the call waits for the answer) or `keep` with the stored record and the reply
 * the call returns at once. A replay of a call already kept gets the stored record's reply, looked up
 * before the setting and the role: the answer if it was answered, a note if it was withdrawn, "not
 * answered yet" if it is still open; never upstream's wait and never a new open question.
 */
export const keepRoleQuestion = Effect.fn("keepRoleQuestion")(
  function* (call: RoleQuestionCall) {
    const store = yield* OwnerQuestionStore;
    // A call kept before is replayed from its record whatever the setting or the thread's role is
    // now, so an answered or dismissed question is never asked again, and an open one is not asked
    // twice (its card still takes the answer).
    if (call.thread !== null && call.toolCallId.trim().length > 0) {
      const stored = yield* store.get(ownerQuestionId(call.thread.id, call.toolCallId));
      if (stored !== null) {
        return {
          type: "keep",
          record: stored,
          reply: ownerQuestionReply(stored),
        } satisfies RoleQuestionPlan;
      }
    }
    const settings = yield* (yield* ServerSettingsService).getSettings;
    const plan = planRoleQuestion({
      enabled: !settings.roleQuestionsWait,
      assistantEnabled: settings.assistant.enabled,
      roles: settings.threadRoles,
      thread: call.thread,
      toolCallId: call.toolCallId,
      questions: call.questions,
      askedAt: DateTime.formatIso(yield* DateTime.now),
    });
    if (plan.type === "wait" || plan.record.status !== "open") return WAIT;
    const { record } = yield* store.insertNew(plan.record);
    return { type: "keep", record, reply: ownerQuestionReply(record) } satisfies RoleQuestionPlan;
  },
  // A stop is not caught: the call gives no reply at all, as an interrupted upstream call.
  Effect.catchCauseIf(
    (cause) => !Cause.hasInterruptsOnly(cause),
    (cause) =>
      Effect.logWarning("role question: kept nothing, the call waits as upstream's does", {
        cause,
      }).pipe(Effect.as(WAIT)),
  ),
);
