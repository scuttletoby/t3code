/**
 * Fork: when an orchestrator may answer a prompt its own delegated task waits on (here or on a
 * linked machine), and the one command that answers it. It accepts only one request, only what it
 * could do itself unasked, and never what the owner's rules keep for a person. Pure.
 */
// @effect-diagnostics-next-line nodeBuiltinImport:off -- the command id must be a deterministic digest.
import * as NodeCrypto from "node:crypto";

import {
  CommandId,
  type EnvironmentId,
  type OrchestrationV2RuntimeRequest,
  type OrchestrationV2Subagent,
  type ProviderApprovalDecision,
  type ProviderApprovalFullAccessOverride,
  type ProviderApprovalOption,
  type ProviderUserInputAnswers,
  type RuntimeMode,
  type RuntimeRequestId,
  type ThreadId,
} from "@t3tools/contracts";

export interface ChildPromptAnswerInput {
  /** The thread that answers, with the runtime mode it runs with now. */
  readonly caller: { readonly threadId: ThreadId; readonly runtimeMode: RuntimeMode };
  /** The caller's delegated tasks, as its own thread records them. */
  readonly callerTasks: ReadonlyArray<
    Pick<OrchestrationV2Subagent, "childThreadId" | "remoteChild">
  >;
  /** The thread that asked: `environmentId` null when it runs on this machine. */
  readonly target: { readonly environmentId: EnvironmentId | null; readonly threadId: ThreadId };
  readonly requestId: RuntimeRequestId;
  /** The request as the asking machine records it; undefined when it has no such request. */
  readonly request:
    | Pick<
        OrchestrationV2RuntimeRequest,
        "id" | "kind" | "status" | "responseCapability" | "decision"
      >
    | undefined;
  /** An approval's own fields from its `approval_request` item; undefined when it was not read. */
  readonly approval:
    | {
        readonly fullAccessOverride?: ProviderApprovalFullAccessOverride | undefined;
        readonly options?: ReadonlyArray<Pick<ProviderApprovalOption, "decision">> | undefined;
      }
    | undefined;
  readonly answer:
    | { readonly type: "decision"; readonly decision: ProviderApprovalDecision }
    | { readonly type: "answers"; readonly answers: ProviderUserInputAnswers };
}

export type ChildPromptAnswerRefusal =
  /** The thread is not a task the caller delegated. */
  | "notOwnTask"
  /** The asking machine has no such request in that thread. */
  | "notFound"
  /** The request is no longer pending: resolved (by anyone), expired or cancelled. */
  | "answered"
  /** The asking machine says the request can no longer be answered. */
  | "notResumable"
  /** A person answers it: an approval the owner's rules keep, an MCP input request, a sign-in. */
  | "ownerOnly"
  /** An approval whose own item was not read, so its owner-only marks are unknown. */
  | "unread"
  /** A kind of request no answer here is for. */
  | "notAnswerable"
  /** A decision for a question, answers for an approval, or empty answers. */
  | "wrongAnswer"
  /** An accept that lasts past this one request. */
  | "widens"
  /** An accept from a caller that would itself be asked: its mode is not full access. */
  | "callerWouldAsk"
  /** A decision the approval does not offer. */
  | "notOffered";

export interface ChildPromptAnswerCommand {
  readonly type: "runtime-request.respond";
  readonly commandId: CommandId;
  readonly threadId: ThreadId;
  readonly requestId: RuntimeRequestId;
  readonly decision?: ProviderApprovalDecision;
  readonly answers?: ProviderUserInputAnswers;
}

export type ChildPromptAnswerPlan =
  | {
      readonly type: "answer";
      /** null: this machine; otherwise the linked machine the command goes to. */
      readonly environmentId: EnvironmentId | null;
      readonly command: ChildPromptAnswerCommand;
    }
  | { readonly type: "refused"; readonly code: ChildPromptAnswerRefusal; readonly reason: string };

const APPROVAL_KINDS: ReadonlySet<string> = new Set([
  "command",
  "file-read",
  "file-change",
  "permission",
]);
const OWNER_KINDS: ReadonlySet<string> = new Set(["mcp-elicitation", "auth_refresh"]);
const ONE_REQUEST: ReadonlySet<ProviderApprovalDecision> = new Set(["accept", "decline", "cancel"]);

const refused = (code: ChildPromptAnswerRefusal, reason: string): ChildPromptAnswerPlan => ({
  type: "refused",
  code,
  reason,
});

/** Whether the target is a task the caller delegated, by the caller's own task records. */
export const isOwnTask = (input: Pick<ChildPromptAnswerInput, "callerTasks" | "target">): boolean =>
  input.callerTasks.some((task) =>
    input.target.environmentId === null
      ? task.remoteChild === undefined && task.childThreadId === input.target.threadId
      : task.remoteChild?.environmentId === input.target.environmentId &&
        task.remoteChild.threadId === input.target.threadId,
  );

/** JSON with object keys sorted at every level, so equal answers give equal text. */
const canonical = (value: unknown): string => {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value !== null && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>)
      .filter(([, entry]) => entry !== undefined)
      .toSorted(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    return `{${entries.map(([key, entry]) => `${JSON.stringify(key)}:${canonical(entry)}`).join(",")}}`;
  }
  return JSON.stringify(value) ?? "null";
};

/**
 * The one command id for this answer to this request in this thread: a retry over a lost link
 * reply is the same command and applies once; another answer is a new command, which the asking
 * machine refuses once the request is resolved.
 */
export const childPromptAnswerCommandId = (
  threadId: ThreadId,
  requestId: RuntimeRequestId,
  answer: ChildPromptAnswerInput["answer"],
): CommandId => {
  const digest = NodeCrypto.createHash("sha256")
    .update(canonical({ threadId, requestId, answer }))
    .digest("hex")
    .slice(0, 32);
  return CommandId.make(`fork:child-answer:${digest}`);
};

export type ChildPromptAnswerRefused = Extract<ChildPromptAnswerPlan, { readonly type: "refused" }>;

export const NOT_OWN_TASK: ChildPromptAnswerRefused = {
  type: "refused",
  code: "notOwnTask",
  reason: "Only a task this thread delegated can be answered from here.",
};

export const planChildPromptAnswer = (input: ChildPromptAnswerInput): ChildPromptAnswerPlan =>
  isOwnTask(input) ? planRequestAnswer(input) : NOT_OWN_TASK;

/**
 * The rules that need the request, run where it lives: on its own machine for a linked task,
 * whose machine there checked the caller's task records before it sent the call.
 */
export const planRequestAnswer = (
  input: Omit<ChildPromptAnswerInput, "callerTasks">,
): ChildPromptAnswerPlan => {
  const request = input.request;
  if (request === undefined || request.id !== input.requestId) {
    return refused("notFound", `That thread has no request ${input.requestId}.`);
  }
  if (request.status !== "pending") {
    const decided = request.decision === undefined ? "" : ` (${request.decision})`;
    return refused("answered", `Request ${request.id} is ${request.status}${decided}.`);
  }
  if (request.responseCapability.type === "not_resumable") {
    return refused("notResumable", request.responseCapability.reason);
  }
  if (OWNER_KINDS.has(request.kind)) {
    return refused(
      "ownerOnly",
      request.kind === "auth_refresh"
        ? "A sign-in is the owner's to answer."
        : "An MCP server's request for input is the owner's to answer.",
    );
  }
  const answer = input.answer;
  if (request.kind === "user_input") {
    if (answer.type !== "answers") {
      return refused("wrongAnswer", "A question takes answers, not a decision.");
    }
    if (Object.keys(answer.answers).length === 0) {
      return refused("wrongAnswer", "Give at least one answer.");
    }
    return answerWith(input, { answers: answer.answers });
  }
  if (!APPROVAL_KINDS.has(request.kind)) {
    return refused("notAnswerable", `A ${request.kind} request is not answered here.`);
  }
  if (input.approval === undefined) {
    return refused("unread", "This approval's details could not be read; the owner answers.");
  }
  if (input.approval.fullAccessOverride !== undefined) {
    return refused(
      "ownerOnly",
      input.approval.fullAccessOverride === "ask_rule"
        ? "The owner's own rule asks a person for this approval."
        : "The provider asks a person for this approval even under full access.",
    );
  }
  if (answer.type !== "decision") {
    return refused("wrongAnswer", "An approval takes a decision, not answers.");
  }
  if (!ONE_REQUEST.has(answer.decision)) {
    return refused(
      "widens",
      `${answer.decision} lasts past this request; only the owner gives it.`,
    );
  }
  const options = input.approval.options;
  if (options !== undefined && !options.some((option) => option.decision === answer.decision)) {
    return refused("notOffered", `This approval does not offer ${answer.decision}.`);
  }
  if (answer.decision === "accept" && input.caller.runtimeMode !== "full-access") {
    return refused(
      "callerWouldAsk",
      `This thread runs ${input.caller.runtimeMode} and would be asked itself; the owner answers.`,
    );
  }
  return answerWith(input, { decision: answer.decision });
};

const answerWith = (
  input: Omit<ChildPromptAnswerInput, "callerTasks">,
  body:
    | { readonly decision: ProviderApprovalDecision }
    | { readonly answers: ProviderUserInputAnswers },
): ChildPromptAnswerPlan => ({
  type: "answer",
  environmentId: input.target.environmentId,
  command: {
    type: "runtime-request.respond",
    commandId: childPromptAnswerCommandId(input.target.threadId, input.requestId, input.answer),
    threadId: input.target.threadId,
    requestId: input.requestId,
    ...body,
  },
});
