/**
 * Fork: in a thread that holds a role now, a question call is kept as an open owner question and
 * returns "not answered yet" at once; the answer comes later as a message. A role thread has no
 * parent to answer it (`t3_pending_request`), so its question held the whole turn. Pure.
 */
// oxlint-disable-next-line effecttsgo/node-builtin-import -- the record id must be a deterministic digest.
import * as NodeCrypto from "node:crypto";

import { type ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2UserInputQuestion } from "@t3tools/contracts/orchestrationV2";
import { type ProviderUserInputAnswers } from "@t3tools/contracts/providerPolicy";
import { threadRoleProblem, type ThreadRoleSubject } from "@t3tools/contracts/rpc";
import { type ServerSettings, type ThreadRoles } from "@t3tools/contracts/settings";

export type RoleQuestionRole = "assistant" | "orchestrator";

/**
 * The role `threadId` holds by the pointers in `roles`, or `null`. Read by the pointer alone: the
 * file and the MCP check have only the thread id. A pointer to an archived or deleted thread names
 * a thread that runs no session, so it changes nothing.
 */
export function roleByPointer(
  roles: ThreadRoles | null | undefined,
  threadId: ThreadId,
  assistantEnabled: boolean,
): RoleQuestionRole | null {
  if (roles == null) return null;
  if (assistantEnabled && roles.assistant === threadId) return "assistant";
  return Object.values(roles.orchestrators ?? {}).includes(threadId) ? "orchestrator" : null;
}

/** An explicit role opts only that thread into the overseer instructions. */
export function handsOnForThread(
  settings: Pick<ServerSettings, "assistant" | "threadRoles" | "proactiveDelegation">,
  threadId: ThreadId,
) {
  return (
    !settings.proactiveDelegation &&
    roleByPointer(settings.threadRoles, threadId, settings.assistant.enabled) === null
  );
}

/** The thread asking, as the role rule reads it. */
export type RoleQuestionThread = ThreadRoleSubject & { readonly id: ThreadId };

/**
 * The role `thread` holds now: its pointer in `roles` and the calm sidebar's one rule
 * ({@link threadRoleProblem}: not deleted, archived, a sub-agent, a delegated task or moved). The
 * assistant pointer is read first, as the setting lists it.
 */
export function roleHeldBy(
  roles: ThreadRoles | null | undefined,
  thread: RoleQuestionThread | null | undefined,
  assistantEnabled = true,
): RoleQuestionRole | null {
  if (roles == null || thread == null) return null;
  if (
    assistantEnabled &&
    roles.assistant === thread.id &&
    threadRoleProblem(thread, null) === null
  ) {
    return "assistant";
  }
  const orchestrators: Readonly<Record<string, ThreadId>> = roles.orchestrators ?? {};
  const orchestrator = orchestrators[thread.projectId];
  if (orchestrator === thread.id && threadRoleProblem(thread, thread.projectId) === null) {
    return "orchestrator";
  }
  return null;
}

/** One question call kept for the owner. */
export interface OpenOwnerQuestion {
  /** One per thread and tool call: a call seen twice (a replay, a restart) is one record. */
  readonly id: string;
  readonly threadId: ThreadId;
  readonly role: RoleQuestionRole;
  /** The provider's id of the tool call that asked. */
  readonly toolCallId: string;
  readonly questions: ReadonlyArray<OrchestrationV2UserInputQuestion>;
  readonly askedAt: string;
}

export type OwnerQuestionRecord =
  | (OpenOwnerQuestion & { readonly status: "open" })
  | (OpenOwnerQuestion & {
      readonly status: "answered";
      readonly answers: ProviderUserInputAnswers;
      readonly answeredAt: string;
    })
  | (OpenOwnerQuestion & {
      readonly status: "withdrawn";
      readonly reason: OwnerQuestionWithdrawReason;
      readonly withdrawnAt: string;
    });

/** Why a record takes no answer: its thread is gone, or the owner dismissed it. */
export type OwnerQuestionWithdrawReason = "thread_gone" | "dismissed";

/** The record id for a thread's tool call: the same call always gives the same id. */
export function ownerQuestionId(threadId: ThreadId, toolCallId: string): string {
  const digest = NodeCrypto.createHash("sha256")
    .update(`${threadId}\u0000${toolCallId}`)
    .digest("hex");
  return `owner-question:${digest.slice(0, 32)}`;
}

export interface RoleQuestionInput {
  /** The fork setting; off is upstream's behaviour. */
  readonly enabled: boolean;
  /** Whether the assistant switch is on; off ignores `roles.assistant` (default true). */
  readonly assistantEnabled?: boolean;
  readonly roles: ThreadRoles | null | undefined;
  readonly thread: RoleQuestionThread | null | undefined;
  readonly toolCallId: string;
  readonly questions: ReadonlyArray<OrchestrationV2UserInputQuestion>;
  readonly askedAt: string;
}

export type RoleQuestionPlan =
  /** Upstream's behaviour: the call waits for the answer. */
  | { readonly type: "wait" }
  /** Keep `record`, and return `reply` to the agent at once as the call's result. */
  | { readonly type: "keep"; readonly record: OwnerQuestionRecord; readonly reply: string };

const WAIT: RoleQuestionPlan = { type: "wait" };

/** What the agent reads as the question call's result. */
function roleQuestionReply(record: OpenOwnerQuestion): string {
  const what = record.questions.length === 1 ? "Your question is" : "Your questions are";
  return [
    `Not answered yet. ${what} kept as an open owner question (${record.id}), so this ${record.role} thread does not wait for the owner.`,
    "Their answer arrives later as a message in this thread.",
    "Do not ask it again. Carry on with work that does not need the answer, or end your turn.",
  ].join(" ");
}

/**
 * Whether a question call waits (upstream) or is kept for the owner. Kept only when the setting is
 * on, the thread holds a role now, the call has a tool call id and at least one question: a call
 * with nothing to answer waits as upstream does, so nothing new can lose it.
 */
export function planRoleQuestion(input: RoleQuestionInput): RoleQuestionPlan {
  if (!input.enabled) return WAIT;
  if (input.toolCallId.trim().length === 0 || input.questions.length === 0) return WAIT;
  const role = roleHeldBy(input.roles, input.thread, input.assistantEnabled ?? true);
  if (role === null || input.thread == null) return WAIT;
  const record: OwnerQuestionRecord = {
    id: ownerQuestionId(input.thread.id, input.toolCallId),
    threadId: input.thread.id,
    role,
    toolCallId: input.toolCallId,
    questions: input.questions,
    askedAt: input.askedAt,
    status: "open",
  };
  return { type: "keep", record, reply: roleQuestionReply(record) };
}

/**
 * An answer as text, as upstream's `claudeSdkUserInputAnswers` makes it: a list keeps its text
 * items, any other value goes through `String` (null and undefined are no answer). Blank is null.
 */
const answerText = (answer: unknown): string | null => {
  const texts = Array.isArray(answer)
    ? answer.filter((value): value is string => typeof value === "string")
    : [typeof answer === "string" ? answer : String(answer ?? "")];
  const kept = texts.map((value) => value.trim()).filter((value) => value.length > 0);
  return kept.length === 0 ? null : kept.join(", ");
};

/** The message an answered record's thread gets: each question, then its answer. */
function answeredMessage(record: OpenOwnerQuestion, answers: ProviderUserInputAnswers): string {
  return [
    `The owner answered the question you asked at ${record.askedAt} (${record.id}):`,
    ...record.questions.map(
      (question) => `- ${question.question} ${answerText(answers[question.id]) ?? "(no answer)"}`,
    ),
  ].join("\n");
}

/**
 * What the agent reads as the question call's result, for the record the store holds: open says
 * "not answered yet"; a replay of a call already answered gets the answer, and one withdrawn says
 * so, so a replay never reopens the question.
 */
export function ownerQuestionReply(record: OwnerQuestionRecord): string {
  switch (record.status) {
    case "open":
      return roleQuestionReply(record);
    case "answered":
      return answeredMessage(record, record.answers);
    case "withdrawn":
      return [
        record.reason === "dismissed"
          ? `The owner dismissed this question (${record.id}) without an answer.`
          : `This question (${record.id}) was withdrawn: its thread is gone.`,
        "Do not ask it again. Decide without it, or end your turn.",
      ].join(" ");
  }
}

export type OwnerQuestionAnswerRefusal =
  /** Answered already: the first answer stands, and its message went once. */
  | "answered"
  /** Withdrawn: its thread is gone, or the owner dismissed it. */
  | "withdrawn"
  /** No question has a non-blank answer. */
  | "empty"
  /** An answer names no question of the record. */
  | "unknown_question";

export type OwnerQuestionAnswerPlan =
  | {
      readonly type: "answered";
      readonly record: OwnerQuestionRecord & { readonly status: "answered" };
      /** The message the thread gets, once. */
      readonly message: string;
    }
  | { readonly type: "refused"; readonly reason: OwnerQuestionAnswerRefusal };

/**
 * The owner's answer to an open record: the answered record and the one message its thread gets.
 * A question left blank reads "(no answer)", as long as one question has an answer.
 */
export function answerOwnerQuestion(
  record: OwnerQuestionRecord,
  answers: ProviderUserInputAnswers,
  answeredAt: string,
): OwnerQuestionAnswerPlan {
  if (record.status === "answered") return { type: "refused", reason: "answered" };
  if (record.status === "withdrawn") return { type: "refused", reason: "withdrawn" };
  const known = new Set(record.questions.map((question) => question.id));
  if (Object.keys(answers).some((id) => !known.has(id))) {
    return { type: "refused", reason: "unknown_question" };
  }
  if (record.questions.every((question) => answerText(answers[question.id]) === null)) {
    return { type: "refused", reason: "empty" };
  }
  const message = answeredMessage(record, answers);
  const { id, threadId, role, toolCallId, questions, askedAt } = record;
  return {
    type: "answered",
    record: {
      id,
      threadId,
      role,
      toolCallId,
      questions,
      askedAt,
      status: "answered",
      answers,
      answeredAt,
    },
    message,
  };
}

/** Stands in for an answer that reached the thread but whose text the engine no longer holds. */
const SENT_TEXT_GONE = "(answered earlier; the text is not stored any more)";

/**
 * The answers in a message {@link answerOwnerQuestion} made and the thread already got, for a
 * record that was never written: the record then says what the thread was told, not what was
 * pressed later. A text of another shape (an older version's) is kept whole under the first question.
 */
export function sentAnswers(
  record: OpenOwnerQuestion,
  text: string | null,
): ProviderUserInputAnswers {
  const whole = { [record.questions[0]?.id ?? ""]: text?.trim() || SENT_TEXT_GONE };
  if (text === null) return whole;
  const leads = record.questions.map((question) => `\n- ${question.question} `);
  const answers: Record<string, string> = {};
  let from = text.indexOf(leads[0] ?? "\n");
  for (const [index, question] of record.questions.entries()) {
    if (from < 0) return whole;
    const start = from + leads[index]!.length;
    const next = leads[index + 1];
    from = next === undefined ? text.length : text.indexOf(next, start);
    answers[question.id] = text.slice(start, from < 0 ? undefined : from);
  }
  return answeredMessage(record, answers) === text ? answers : whole;
}

/** An open record that takes no answer any more; an answered or withdrawn one stays as it is. */
export function withdrawOwnerQuestion(
  record: OwnerQuestionRecord,
  reason: OwnerQuestionWithdrawReason,
  withdrawnAt: string,
): OwnerQuestionRecord {
  if (record.status !== "open") return record;
  const { id, threadId, role, toolCallId, questions, askedAt } = record;
  return {
    id,
    threadId,
    role,
    toolCallId,
    questions,
    askedAt,
    status: "withdrawn",
    reason,
    withdrawnAt,
  };
}
