/**
 * Fork: when an orchestrator may answer a prompt its own delegated task waits on (here or on a
 * linked machine), and the one command that answers it. It answers only an open task's own run,
 * accepts only one request the asking adapter says an agent may accept, only what it could do
 * itself unasked, and never what the owner's rules keep for a person. Pure.
 */
// oxlint-disable-next-line effecttsgo/node-builtin-import -- the command id must be a deterministic digest.
import * as NodeCrypto from "node:crypto";

import {
  CommandId,
  type EnvironmentId,
  type RuntimeRequestId,
  type ThreadId,
} from "@t3tools/contracts/baseSchemas";
import {
  type OrchestrationV2LinkedSender,
  type OrchestrationV2RuntimeRequest,
  type OrchestrationV2Subagent,
  type OrchestrationV2ThreadProjection,
} from "@t3tools/contracts/orchestrationV2";
import {
  type ProviderApprovalDecision,
  type ProviderApprovalFullAccessOverride,
  type ProviderApprovalOption,
  type ProviderInteractionMode,
  type ProviderRequestKind,
  type ProviderUserInputAnswers,
  type RuntimeMode,
} from "@t3tools/contracts/providerPolicy";

import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import { openTaskRuns, type TaskRef } from "./localTaskPrompts.ts";

/** A task record as the caller's own thread keeps it. */
export type CallerTask = Pick<
  OrchestrationV2Subagent,
  "origin" | "status" | "result" | "completionDelivery" | "childThreadId" | "remoteChild"
>;

export interface ChildPromptAnswerInput {
  /**
   * The thread that answers, with the modes it runs with now. `environmentId` is null for a
   * thread here, else the linked machine it runs on (the asking machine's view of a link's call).
   */
  readonly caller: {
    readonly environmentId: EnvironmentId | null;
    readonly threadId: ThreadId;
    readonly runtimeMode: RuntimeMode;
    readonly interactionMode: ProviderInteractionMode;
  };
  /** The caller's delegated tasks, as its own thread records them. */
  readonly callerTasks: ReadonlyArray<CallerTask>;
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
  /**
   * The request waits in a run of the task that has not ended, by the asking machine's records
   * (`requestInLocalTask` here, `requestInLinkedTask` on a linked task's machine). A turn the owner
   * started in the task's thread is not the task's.
   */
  readonly inTaskRun: boolean;
  /** The request's own `approval_request` item; undefined when it was not read. */
  readonly approval:
    | {
        readonly requestId: RuntimeRequestId;
        readonly requestKind: ProviderRequestKind;
        readonly fullAccessOverride?: ProviderApprovalFullAccessOverride | undefined;
        readonly options?: ReadonlyArray<Pick<ProviderApprovalOption, "decision">> | undefined;
        /**
         * The adapter's word that only the thread's mode asked (no owner ask rule, provider check
         * or policy a person must see) and that accept grants this request alone. No adapter says
         * it yet (Claude's SDK hides a plain ask rule outside bypass), so every accept is refused.
         */
        readonly agentMayAccept?: true | undefined;
      }
    | undefined;
  readonly answer:
    | { readonly type: "decision"; readonly decision: ProviderApprovalDecision }
    | { readonly type: "answers"; readonly answers: ProviderUserInputAnswers };
}

export type ChildPromptAnswerRefusal =
  /** Not an open task the caller delegated, or not a run of that task. */
  | "notOwnTask"
  /** The asking machine has no such request in that thread. */
  | "notFound"
  /** The request is no longer pending: resolved (by anyone), expired or cancelled. */
  | "answered"
  /** The asking machine says the request can no longer be answered. */
  | "notResumable"
  /** A person answers it: an approval the owner's rules keep, an MCP input request, a sign-in. */
  | "ownerOnly"
  /** An approval whose own item was not read, or is another request's. */
  | "unread"
  /** A request no answer here is for: a dynamic tool call, or an approval no provider waits on. */
  | "notAnswerable"
  /** A decision for a question, answers for an approval, or no usable answer. */
  | "wrongAnswer"
  /** An accept that lasts past this one request. */
  | "widens"
  /** An accept from a caller that would itself be asked: not full access in default mode. */
  | "callerWouldAsk"
  /** A decision the approval does not offer, or an accept it does not list. */
  | "notOffered"
  /** An accept the asking adapter does not say an agent may give. */
  | "unattested";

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

export type ChildPromptAnswerRefused = Extract<ChildPromptAnswerPlan, { readonly type: "refused" }>;

const APPROVAL_KINDS: ReadonlySet<string> = new Set([
  "command",
  "file-read",
  "file-change",
  "permission",
]);
const OWNER_KINDS: ReadonlySet<string> = new Set(["mcp-elicitation", "auth_refresh"]);
const ONE_REQUEST: ReadonlySet<ProviderApprovalDecision> = new Set(["accept", "decline", "cancel"]);
// promptMirror.ts's open task: a task that ended, was cancelled or was let go gives no rights.
const SETTLED_TASK: ReadonlySet<string> = new Set([
  "completed",
  "failed",
  "cancelled",
  "interrupted",
]);

const refused = (code: ChildPromptAnswerRefusal, reason: string): ChildPromptAnswerRefused => ({
  type: "refused",
  code,
  reason,
});

export const NOT_OWN_TASK: ChildPromptAnswerRefused = refused(
  "notOwnTask",
  "Only an open task this thread delegated can be answered from here.",
);

const isOpenTask = (task: CallerTask): boolean =>
  task.origin === "app_owned" &&
  task.result === null &&
  !SETTLED_TASK.has(task.status) &&
  task.completionDelivery?.state !== "disposed";

/**
 * The caller's open task that the target is, by the caller's own records: a local task by its
 * thread here, a linked one by machine and thread there. Never the caller's own thread.
 */
export const ownTaskOf = <Task extends CallerTask>(input: {
  readonly caller: Pick<ChildPromptAnswerInput["caller"], "threadId">;
  readonly callerTasks: ReadonlyArray<Task>;
  readonly target: ChildPromptAnswerInput["target"];
}): Task | undefined => {
  const { target } = input;
  if (target.environmentId === null && target.threadId === input.caller.threadId) return undefined;
  return input.callerTasks.find(
    (task) =>
      isOpenTask(task) &&
      (target.environmentId === null
        ? task.remoteChild === undefined && task.childThreadId === target.threadId
        : task.remoteChild?.environmentId === target.environmentId &&
          task.remoteChild.threadId === target.threadId),
  );
};

export const isOwnTask = (input: Parameters<typeof ownTaskOf>[0]): boolean =>
  ownTaskOf(input) !== undefined;

const runOfRequest = (
  records: Pick<OrchestrationV2ThreadProjection, "nodes" | "runtimeRequests">,
  requestId: RuntimeRequestId,
) => {
  const nodeId = records.runtimeRequests.find((request) => request.id === requestId)?.nodeId;
  return nodeId === undefined
    ? null
    : (records.nodes.find((node) => node.id === nodeId)?.runId ?? null);
};

type Run = OrchestrationV2ThreadProjection["runs"][number];

/**
 * The run whose message started this work: a server's restart or usage-limit continuation counts
 * as the run it continues. A continuation of a run that is gone, or a loop, has none (fails closed).
 */
const startingRun = (runs: ReadonlyArray<Run>, run: Run): Run | undefined => {
  const seen = new Set<string>();
  let current = run;
  while (!seen.has(current.id)) {
    seen.add(current.id);
    const source = current.restartContinuationOfRunId ?? current.usageLimitContinuationOfRunId;
    if (source === undefined) return current;
    const next = runs.find((candidate) => candidate.id === source);
    if (next === undefined) return undefined;
    current = next;
  }
  return undefined;
};

const startingMessage = (
  records: Pick<OrchestrationV2ThreadProjection, "runs" | "messages">,
  run: Run,
) => {
  const start = startingRun(records.runs, run);
  const message =
    start === undefined
      ? undefined
      : records.messages.find((candidate) => candidate.id === start.userMessageId);
  return start === undefined || message === undefined ? undefined : { run: start, message };
};

/**
 * Here: the request waits in a run of `task` that has not ended (localTaskPrompts.ts's rule) and
 * that the parent's own agent started. Upstream also marks with a task of the parent a run the
 * owner, another agent or a server wake started after the task's result; that run is not the task's.
 */
export const requestInLocalTask = (
  task: TaskRef,
  child: Pick<
    OrchestrationV2ThreadProjection,
    "runs" | "nodes" | "runtimeRequests" | "contextTransfers" | "messages"
  >,
  requestId: RuntimeRequestId,
): boolean => {
  const runId = runOfRequest(child, requestId);
  if (runId === null || !openTaskRuns(task, child).has(runId)) return false;
  const run = child.runs.find((candidate) => candidate.id === runId);
  const start = run === undefined ? undefined : startingMessage(child, run);
  return (
    start !== undefined &&
    start.message.createdBy === "agent" &&
    start.message.senderThreadId === task.threadId
  );
};

type LinkCall = {
  readonly sessionId: string;
  readonly senderThread?: OrchestrationV2LinkedSender | undefined;
};

/**
 * On a linked task's machine, for a link's call made for `senderThread`: that link delegated the
 * thread from that thread (`delegatedFrom`; a fork or plain launch has none).
 */
export const isLinkedTaskThread = (
  thread: Pick<OrchestrationV2ThreadProjection["thread"], "linkOrigin" | "delegatedFrom">,
  link: LinkCall,
): boolean => {
  const sender = link.senderThread;
  const from = thread.delegatedFrom;
  return (
    sender !== undefined &&
    thread.linkOrigin?.sessionId === link.sessionId &&
    from != null &&
    from.environmentId === sender.environmentId &&
    from.threadId === sender.threadId
  );
};

/**
 * There, in such a thread: the request is in an unended run the delegation started: the thread's
 * first run by the launch's own message, or one a message the link sent for that thread started
 * (only that link may name it: linkedSenderOwner.ts). Not a turn the owner, a thread here, a wake
 * or a client with no thread (a local MCP credential, a link call naming no sender) started.
 */
export const requestInLinkedTask = (
  records: Pick<
    OrchestrationV2ThreadProjection,
    "thread" | "runs" | "nodes" | "runtimeRequests" | "messages"
  >,
  requestId: RuntimeRequestId,
  link: LinkCall,
): boolean => {
  const sender = link.senderThread;
  if (sender === undefined || !isLinkedTaskThread(records.thread, link)) return false;
  const runId = runOfRequest(records, requestId);
  const run = records.runs.find((candidate) => candidate.id === runId);
  if (run === undefined || ThreadManagement.isTerminalRunStatus(run.status)) return false;
  const start = startingMessage(records, run);
  if (start === undefined) return false;
  const { message } = start;
  if (message.createdBy !== "agent" || message.senderThreadId !== undefined) return false;
  if (message.linkedSender !== undefined) {
    return (
      message.linkedSender.environmentId === sender.environmentId &&
      message.linkedSender.threadId === sender.threadId
    );
  }
  // No sender named: only the launch's own message, the thread's first run, is the delegation's.
  // t3_thread_launch gives that message the thread's own id (one launch command makes both), so a
  // wake or a send with no sender that started the first run of a thread launched empty is not it.
  if ((message.id as string) !== records.thread.id) return false;
  const first = records.runs.reduce<Run | undefined>(
    (earliest, candidate) =>
      earliest === undefined || candidate.ordinal < earliest.ordinal ? candidate : earliest,
    undefined,
  );
  return first !== undefined && first.id === start.run.id && message.creationSource === "mcp";
};

/** JSON-like text with object keys sorted at every level, so equal answers give equal text. */
const canonical = (value: unknown): string => {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value !== null && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>)
      .filter(([, entry]) => entry !== undefined)
      .toSorted(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    return `{${entries.map(([key, entry]) => `${JSON.stringify(key)}:${canonical(entry)}`).join(",")}}`;
  }
  // Not JSON: an undefined or non-finite value never reads as null.
  if (typeof value === "number" && !Number.isFinite(value)) return String(value);
  return JSON.stringify(value) ?? String(value);
};

/**
 * One id per caller, machine, thread, request and answer: a retry over a lost reply applies once.
 * A rejection's receipt is final for its id whatever the reason (the Orchestrator keeps it): the
 * same answer gets it again, so the owner answers the request.
 */
export const childPromptAnswerCommandId = (
  caller: Pick<ChildPromptAnswerInput["caller"], "environmentId" | "threadId">,
  target: ChildPromptAnswerInput["target"],
  requestId: RuntimeRequestId,
  answer: ChildPromptAnswerInput["answer"],
): CommandId => {
  const digest = NodeCrypto.createHash("sha256")
    .update(
      canonical({
        caller: { environmentId: caller.environmentId, threadId: caller.threadId },
        target: { environmentId: target.environmentId, threadId: target.threadId },
        requestId,
        answer,
      }),
    )
    .digest("hex")
    .slice(0, 32);
  return CommandId.make(`fork:child-answer:${digest}`);
};

const isText = (value: unknown): value is string => typeof value === "string";
const isTextList = (value: unknown): boolean => Array.isArray(value) && value.every(isText);
/** The shapes the Orchestrator takes for a question's answer (`decodeUserInputAnswers`). */
const isAnswerValue = (value: unknown): boolean =>
  isText(value) ||
  isTextList(value) ||
  (value !== null &&
    typeof value === "object" &&
    !Array.isArray(value) &&
    Object.keys(value).length === 1 &&
    isTextList((value as { readonly answers?: unknown }).answers));

const answersProblem = (answers: ProviderUserInputAnswers): string | undefined => {
  const given = Object.values(answers).filter((value) => value !== undefined);
  if (given.length === 0) return "Give at least one answer.";
  return given.every(isAnswerValue)
    ? undefined
    : "Each answer is text, a list of text, or { answers: [text] }.";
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
  if (!input.inTaskRun) {
    return refused(
      "notOwnTask",
      "That request is not in a run of the task (a turn someone else started there, or one that ended).",
    );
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
    const problem = answersProblem(answer.answers);
    if (problem !== undefined) return refused("wrongAnswer", problem);
    return answerWith(input, { answers: answer.answers });
  }
  if (!APPROVAL_KINDS.has(request.kind)) {
    return refused("notAnswerable", `A ${request.kind} request is not answered here.`);
  }
  if (request.responseCapability.type !== "live") {
    return refused("notAnswerable", "No provider waits on this approval; the owner answers.");
  }
  const approval = input.approval;
  if (
    approval === undefined ||
    approval.requestId !== request.id ||
    approval.requestKind !== request.kind
  ) {
    return refused("unread", "This approval's details could not be read; the owner answers.");
  }
  if (approval.fullAccessOverride !== undefined) {
    return refused(
      "ownerOnly",
      approval.fullAccessOverride === "ask_rule"
        ? "The owner's own rule asks a person for this approval."
        : "The provider asks a person for this approval even under full access.",
    );
  }
  if (answer.type !== "decision") {
    return refused("wrongAnswer", "An approval takes a decision, not answers.");
  }
  const decision = answer.decision;
  if (!ONE_REQUEST.has(decision)) {
    return refused("widens", `${decision} lasts past this request; only the owner gives it.`);
  }
  const options = approval.options;
  if (options !== undefined && !options.some((option) => option.decision === decision)) {
    return refused("notOffered", `This approval does not offer ${decision}.`);
  }
  if (decision === "accept") {
    const { runtimeMode, interactionMode } = input.caller;
    if (runtimeMode !== "full-access" || interactionMode !== "default") {
      return refused(
        "callerWouldAsk",
        `This thread runs ${runtimeMode}/${interactionMode} and would be asked itself; the owner answers.`,
      );
    }
    if (options === undefined) {
      return refused(
        "notOffered",
        "This approval lists no options, so an accept for this request alone is not known; the owner answers.",
      );
    }
    if (approval.agentMayAccept !== true) {
      return refused(
        "unattested",
        "The provider does not say that only the task's mode asked or that an accept ends with this request; the owner answers.",
      );
    }
  }
  return answerWith(input, { decision });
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
    commandId: childPromptAnswerCommandId(
      input.caller,
      input.target,
      input.requestId,
      input.answer,
    ),
    threadId: input.target.threadId,
    requestId: input.requestId,
    ...body,
  },
});
