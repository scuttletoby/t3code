// Fork: when an orchestrator may answer its own delegated task's prompt (childPromptAnswer.ts).
import {
  EnvironmentId,
  MessageId,
  NodeId,
  ProviderSessionId,
  RunId,
  RuntimeRequestId,
  ThreadId,
} from "@t3tools/contracts/baseSchemas";
import { type ProviderApprovalDecision } from "@t3tools/contracts/providerPolicy";
import { assert, describe, it } from "@effect/vitest";

import { claudeApprovalPresentation } from "../orchestration-v2/Adapters/ClaudeAdapter.ts";
import {
  type CallerTask,
  childPromptAnswerCommandId,
  type ChildPromptAnswerInput,
  type ChildPromptAnswerPlan,
  isOwnTask,
  planChildPromptAnswer,
  requestInLinkedTask,
  requestInLocalTask,
} from "./childPromptAnswer.ts";

const caller = ThreadId.make("orchestrator");
const local = ThreadId.make("child-here");
const remote = ThreadId.make("child-there");
const linked = EnvironmentId.make("env-linked");
const requestId = RuntimeRequestId.make("request-1");

type Request = NonNullable<ChildPromptAnswerInput["request"]>;
const pending = (
  kind: Request["kind"],
  responseCapability: Request["responseCapability"] = {
    type: "live",
    providerSessionId: ProviderSessionId.make("session-1"),
  },
): Request => ({ id: requestId, kind, status: "pending", responseCapability });

const openTask = (fields: Partial<CallerTask>): CallerTask => ({
  origin: "app_owned",
  status: "running",
  result: null,
  childThreadId: null,
  ...fields,
});
const localTask = openTask({ childThreadId: local });
const linkedTask = openTask({
  remoteChild: { environmentId: linked, threadId: remote, label: "linked" },
});

/** An approval item as an adapter that says an agent may accept it would write it. */
type Approval = NonNullable<ChildPromptAnswerInput["approval"]>;
const attested = (kind: Approval["requestKind"] = "command"): Approval => ({
  requestId,
  requestKind: kind,
  options: [{ decision: "accept" }, { decision: "decline" }, { decision: "cancel" }],
  agentMayAccept: true,
});

const fullAccess = {
  environmentId: null,
  threadId: caller,
  runtimeMode: "full-access",
  interactionMode: "default",
} as const;

const base = (overrides: Partial<ChildPromptAnswerInput> = {}): ChildPromptAnswerInput => ({
  caller: fullAccess,
  callerTasks: [localTask, linkedTask],
  target: { environmentId: null, threadId: local },
  requestId,
  request: pending("command"),
  inTaskRun: true,
  approval: attested(),
  answer: { type: "decision", decision: "accept" },
  ...overrides,
});
const decide = (decision: ProviderApprovalDecision) => ({
  answer: { type: "decision" as const, decision },
});

const refusal = (plan: ChildPromptAnswerPlan) => (plan.type === "refused" ? plan.code : "answer");
const codeOf = (overrides: Partial<ChildPromptAnswerInput>) =>
  refusal(planChildPromptAnswer(base(overrides)));

describe("planChildPromptAnswer", () => {
  it("does a full-access orchestrator accept its own local task's attested approval, once?", () => {
    const plan = planChildPromptAnswer(base());
    assert.strictEqual(plan.type, "answer");
    if (plan.type !== "answer") return;
    assert.strictEqual(plan.environmentId, null);
    assert.deepStrictEqual(
      { ...plan.command, commandId: undefined },
      {
        type: "runtime-request.respond",
        commandId: undefined,
        threadId: local,
        requestId,
        decision: "accept",
      },
    );
  });

  it("does an answer to a linked task go to that machine, for that thread?", () => {
    const plan = planChildPromptAnswer(
      base({ target: { environmentId: linked, threadId: remote } }),
    );
    assert.strictEqual(plan.type, "answer");
    if (plan.type !== "answer") return;
    assert.strictEqual(plan.environmentId, linked);
    assert.strictEqual(plan.command.threadId, remote);
  });

  it("is a thread the caller did not delegate refused, here and on a link?", () => {
    const stranger = ThreadId.make("someone-else");
    assert.strictEqual(
      codeOf({ target: { environmentId: null, threadId: stranger } }),
      "notOwnTask",
    );
    // The linked task's thread id, but on this machine: not the same thread.
    assert.strictEqual(codeOf({ target: { environmentId: null, threadId: remote } }), "notOwnTask");
    // The local task's thread id, but on the link.
    assert.strictEqual(
      codeOf({ target: { environmentId: linked, threadId: local } }),
      "notOwnTask",
    );
    // Another machine holding a thread of the same id.
    assert.strictEqual(
      codeOf({ target: { environmentId: EnvironmentId.make("env-other"), threadId: remote } }),
      "notOwnTask",
    );
    assert.strictEqual(codeOf({ callerTasks: [] }), "notOwnTask");
    // A linked task's record is a task there, whatever its local thread field holds.
    assert.strictEqual(
      codeOf({
        callerTasks: [
          openTask({
            childThreadId: local,
            remoteChild: { environmentId: linked, threadId: remote, label: "linked" },
          }),
        ],
      }),
      "notOwnTask",
    );
  });

  it("does a task that ended, was cancelled or let go, or a provider's own subagent, give no rights?", () => {
    for (const status of ["completed", "failed", "cancelled", "interrupted"] as const) {
      for (const decision of ["accept", "decline"] as const) {
        assert.strictEqual(
          codeOf({ callerTasks: [{ ...localTask, status }], ...decide(decision) }),
          "notOwnTask",
          status,
        );
      }
    }
    assert.strictEqual(codeOf({ callerTasks: [{ ...localTask, result: "done" }] }), "notOwnTask");
    assert.strictEqual(
      codeOf({ callerTasks: [{ ...localTask, origin: "provider_native" }] }),
      "notOwnTask",
    );
    assert.strictEqual(
      codeOf({
        callerTasks: [
          {
            ...localTask,
            completionDelivery: { state: "disposed" } as CallerTask["completionDelivery"],
          },
        ],
      }),
      "notOwnTask",
    );
    for (const status of ["idle", "pending", "running", "waiting"] as const) {
      assert.strictEqual(codeOf({ callerTasks: [{ ...localTask, status }] }), "answer", status);
    }
  });

  it("is the caller's own thread never its own task, even with a record naming it?", () => {
    assert.strictEqual(
      codeOf({
        callerTasks: [openTask({ childThreadId: caller })],
        target: { environmentId: null, threadId: caller },
      }),
      "notOwnTask",
    );
  });

  it("is a request outside a run of the task (an owner's turn, or an ended run) refused?", () => {
    for (const decision of ["accept", "decline", "cancel"] as const) {
      assert.strictEqual(codeOf({ inTaskRun: false, ...decide(decision) }), "notOwnTask");
    }
    assert.strictEqual(
      codeOf({
        inTaskRun: false,
        request: pending("user_input"),
        answer: { type: "answers", answers: { q: "yes" } },
      }),
      "notOwnTask",
    );
  });

  it("is a request that is missing, or another id, refused?", () => {
    assert.strictEqual(codeOf({ request: undefined }), "notFound");
    assert.strictEqual(
      codeOf({ request: { ...pending("command"), id: RuntimeRequestId.make("request-2") } }),
      "notFound",
    );
  });

  it("is a request already answered (by the owner or an earlier call), expired or cancelled refused?", () => {
    for (const status of ["resolved", "expired", "cancelled"] as const) {
      const plan = planChildPromptAnswer(
        base({ request: { ...pending("command"), status, decision: "decline" } }),
      );
      assert.strictEqual(refusal(plan), "answered");
      if (plan.type === "refused") assert.include(plan.reason, `${status} (decline)`);
    }
  });

  it("is a request the asking machine can no longer answer refused with its reason?", () => {
    const plan = planChildPromptAnswer(
      base({
        request: pending("command", { type: "not_resumable", reason: "The session ended." }),
      }),
    );
    assert.deepStrictEqual(plan, {
      type: "refused",
      code: "notResumable",
      reason: "The session ended.",
    });
  });

  it("is an approval only a message could answer refused (no provider waits on it)?", () => {
    for (const decision of ["accept", "decline", "cancel"] as const) {
      assert.strictEqual(
        codeOf({ request: pending("command", { type: "message" }), ...decide(decision) }),
        "notAnswerable",
      );
    }
  });

  it("are the owner's approvals (own ask rule, provider check) refused for every decision?", () => {
    for (const fullAccessOverride of ["ask_rule", "provider_check"] as const) {
      for (const decision of ["accept", "decline", "cancel"] as const) {
        assert.strictEqual(
          codeOf({ approval: { ...attested(), fullAccessOverride }, ...decide(decision) }),
          "ownerOnly",
        );
      }
    }
  });

  it("are an MCP server's input request and a sign-in the owner's?", () => {
    for (const kind of ["mcp-elicitation", "auth_refresh"] as const) {
      for (const answer of [
        { type: "decision", decision: "decline" },
        { type: "answers", answers: { q: "yes" } },
      ] as const) {
        assert.strictEqual(codeOf({ request: pending(kind), answer }), "ownerOnly");
      }
    }
  });

  it("is an approval whose own item was not read, or is another request's, refused (fails closed)?", () => {
    for (const decision of ["accept", "decline", "cancel"] as const) {
      assert.strictEqual(codeOf({ approval: undefined, ...decide(decision) }), "unread");
      assert.strictEqual(
        codeOf({
          approval: { ...attested(), requestId: RuntimeRequestId.make("request-2") },
          ...decide(decision),
        }),
        "unread",
      );
      assert.strictEqual(
        codeOf({ approval: { ...attested(), requestKind: "file-read" }, ...decide(decision) }),
        "unread",
      );
    }
  });

  it("is a dynamic tool call refused as not answerable here?", () => {
    assert.strictEqual(codeOf({ request: pending("dynamic_tool_call") }), "notAnswerable");
  });

  it("does an accept never last past the one request?", () => {
    for (const decision of ["acceptForSession", "acceptAlways"] as const) {
      assert.strictEqual(codeOf(decide(decision)), "widens");
    }
  });

  it("does a caller that would itself be asked pass the accept to the owner, but may decline?", () => {
    for (const runtimeMode of ["approval-required", "auto-accept-edits", "auto"] as const) {
      const input = { caller: { ...fullAccess, runtimeMode } };
      assert.strictEqual(codeOf(input), "callerWouldAsk");
      for (const decision of ["decline", "cancel"] as const) {
        assert.strictEqual(codeOf({ ...input, ...decide(decision) }), "answer");
      }
    }
  });

  it("does a full-access caller in plan mode, which runs nothing itself, pass the accept to the owner?", () => {
    const input = { caller: { ...fullAccess, interactionMode: "plan" as const } };
    assert.strictEqual(codeOf(input), "callerWouldAsk");
    assert.strictEqual(codeOf({ ...input, ...decide("decline") }), "answer");
  });

  it("is every approval kind answered by the same rule?", () => {
    for (const kind of ["command", "file-read", "file-change", "permission"] as const) {
      assert.strictEqual(codeOf({ request: pending(kind), approval: attested(kind) }), "answer");
      assert.strictEqual(
        codeOf({
          request: pending(kind),
          approval: { requestId, requestKind: kind, options: attested(kind).options },
        }),
        "unattested",
      );
    }
  });

  it("is a decision the approval does not offer refused, and an accept it lists no options for?", () => {
    const approval = { ...attested(), options: [{ decision: "decline" as const }] };
    assert.strictEqual(codeOf({ approval }), "notOffered");
    assert.strictEqual(codeOf({ approval, ...decide("decline") }), "answer");
    // No options listed: the provider may offer no accept for this request alone.
    const unlisted = { ...attested(), options: undefined };
    assert.strictEqual(codeOf({ approval: unlisted }), "notOffered");
    for (const decision of ["decline", "cancel"] as const) {
      assert.strictEqual(codeOf({ approval: unlisted, ...decide(decision) }), "answer");
    }
  });

  it("is an accept refused unless the asking adapter says an agent may give it?", () => {
    // Codex's permission request (accept lasts the turn) and ACP's execute approval (a turn grant)
    // carry no such word, nor does any approval an adapter writes today.
    const unsaid = { requestId, requestKind: "command" as const, options: attested().options };
    assert.strictEqual(codeOf({ approval: unsaid }), "unattested");
    assert.strictEqual(codeOf({ approval: unsaid, ...decide("decline") }), "answer");
  });

  it("does a question take answers only, at least one, each of a shape the Orchestrator takes?", () => {
    const question = pending("user_input");
    const ask = (answers: Record<string, unknown>) =>
      codeOf({ request: question, answer: { type: "answers", answers } });
    const plan = planChildPromptAnswer(
      base({
        request: question,
        caller: { ...fullAccess, runtimeMode: "approval-required" },
        answer: { type: "answers", answers: { size: "small" } },
      }),
    );
    assert.strictEqual(plan.type, "answer");
    if (plan.type === "answer") {
      assert.deepStrictEqual(plan.command.answers, { size: "small" });
      assert.strictEqual(plan.command.decision, undefined);
    }
    assert.strictEqual(codeOf({ request: question }), "wrongAnswer");
    assert.strictEqual(ask({}), "wrongAnswer");
    assert.strictEqual(ask({ q1: undefined }), "wrongAnswer");
    for (const bad of [5, null, true, [1], { other: ["a"] }, { answers: "a" }]) {
      assert.strictEqual(ask({ q1: bad }), "wrongAnswer", JSON.stringify(bad));
    }
    for (const good of ["a", ["a", "b"], { answers: ["a"] }]) {
      assert.strictEqual(ask({ q1: good }), "answer", JSON.stringify(good));
    }
    assert.strictEqual(ask({ q1: "a", q2: undefined }), "answer");
    assert.strictEqual(
      codeOf({ answer: { type: "answers", answers: { q: "yes" } } }),
      "wrongAnswer",
    );
  });

  it("does a message-answered question get the same plan?", () => {
    const plan = planChildPromptAnswer(
      base({
        request: pending("user_input", { type: "message" }),
        answer: { type: "answers", answers: { q: "yes" } },
      }),
    );
    assert.strictEqual(plan.type, "answer");
  });
});

describe("Claude's approvals, in every permission mode (lens probe)", () => {
  const askRule = { source: "userSettings", toolName: "Bash", ruleContent: "git push:*" };
  const approvalFrom = (presentation: ReturnType<typeof claudeApprovalPresentation>) => ({
    requestId,
    requestKind: "command" as const,
    fullAccessOverride: presentation.fullAccessOverride,
    options: presentation.options,
  });

  it("is an approval the owner's ask rule forced never accepted, in any mode?", () => {
    for (const permissionMode of [
      "default",
      "acceptEdits",
      "auto",
      "dontAsk",
      "plan",
      "bypassPermissions",
    ] as const) {
      for (const callbackOptions of [
        { matchedAskRule: askRule },
        { matchedAskRule: askRule, suppressAlwaysAllowRule: true },
        // A plain ask rule, or a safety check: the SDK says nothing a host can read.
        {},
        { decisionReason: "Dangerous command" },
      ]) {
        const presentation = claudeApprovalPresentation({
          permissionMode,
          prompt: "git push",
          callbackOptions,
        });
        assert.notStrictEqual(
          codeOf({ approval: approvalFrom(presentation) }),
          "answer",
          `${permissionMode} ${JSON.stringify(callbackOptions)}`,
        );
      }
    }
  });

  it("is a bypass child's every ask the owner's, for decline too?", () => {
    for (const callbackOptions of [{ matchedAskRule: askRule }, {}]) {
      const presentation = claudeApprovalPresentation({
        permissionMode: "bypassPermissions",
        prompt: "git push",
        callbackOptions,
      });
      assert.strictEqual(
        codeOf({ approval: approvalFrom(presentation), ...decide("decline") }),
        "ownerOnly",
      );
    }
  });
});

describe("own task and own run, by the records", () => {
  const task = { id: NodeId.make("node:task"), threadId: caller, childThreadId: local };
  const taskRun = RunId.make("run:task");
  const ownerRun = RunId.make("run:owner");
  const taskNode = NodeId.make("node:task-run");
  const ownerNode = NodeId.make("node:owner-run");
  const ownerRequest = RuntimeRequestId.make("request-owner");

  const parentMessage = MessageId.make("message:from-parent");
  const ownerTyped = MessageId.make("message:owner-typed");
  const otherAgent = MessageId.make("message:other-agent");
  const serverWake = MessageId.make("message:server-wake");

  type LocalRun = {
    id: RunId;
    status: string;
    delegatedTaskId?: NodeId;
    userMessageId?: MessageId;
    restartContinuationOfRunId?: RunId;
    usageLimitContinuationOfRunId?: RunId;
  };
  const childRecords = (runs: ReadonlyArray<LocalRun>) =>
    ({
      // The task's run starts from the parent's message, the owner's from the owner's.
      runs: runs.map((run) => ({
        userMessageId: run.id === ownerRun ? ownerTyped : parentMessage,
        ...run,
      })),
      nodes: [
        { id: taskNode, runId: taskRun },
        { id: ownerNode, runId: ownerRun },
      ],
      runtimeRequests: [
        { id: requestId, nodeId: taskNode },
        { id: ownerRequest, nodeId: ownerNode },
      ],
      messages: [
        { id: parentMessage, createdBy: "agent", senderThreadId: caller },
        { id: ownerTyped, createdBy: "user" },
        { id: otherAgent, createdBy: "agent", senderThreadId: ThreadId.make("another-agent") },
        // As a wait's wake writes it (waits/WaitDelivery.ts): no sender thread.
        { id: serverWake, createdBy: "agent", creationSource: "mcp" },
      ],
      contextTransfers: [],
    }) as never as Parameters<typeof requestInLocalTask>[1];

  it("here: is a request of the task's open run its own, and the owner's later turn not?", () => {
    const records = childRecords([
      { id: taskRun, status: "running", delegatedTaskId: task.id },
      { id: ownerRun, status: "running" },
    ]);
    assert.isTrue(requestInLocalTask(task, records, requestId));
    assert.isFalse(requestInLocalTask(task, records, ownerRequest));
    assert.isFalse(requestInLocalTask(task, records, RuntimeRequestId.make("request-none")));
    // Another task's run.
    assert.isFalse(
      requestInLocalTask({ ...task, id: NodeId.make("node:other") }, records, requestId),
    );
  });

  it("here: does a run that ended give the task no request?", () => {
    for (const status of ["completed", "failed", "cancelled", "interrupted"]) {
      const records = childRecords([{ id: taskRun, status, delegatedTaskId: task.id }]);
      assert.isFalse(requestInLocalTask(task, records, requestId), status);
    }
  });

  it("here: does an older task with no run marked own only its original run?", () => {
    const records = childRecords([
      { id: taskRun, status: "running" },
      { id: ownerRun, status: "running" },
    ]);
    assert.isTrue(requestInLocalTask(task, records, requestId));
    assert.isFalse(requestInLocalTask(task, records, ownerRequest));
  });

  it("here: is a run upstream marks with a new task of the parent, but someone else started, not the task's?", () => {
    // The owner (or another agent, or a server wake) writes to a task's thread after its result:
    // upstream opens a new task of the parent and marks that run with it.
    for (const userMessageId of [ownerTyped, otherAgent, serverWake]) {
      const records = childRecords([
        { id: taskRun, status: "running", delegatedTaskId: task.id, userMessageId },
      ]);
      assert.isFalse(requestInLocalTask(task, records, requestId), userMessageId);
    }
  });

  it("here: is a server restart or usage-limit continuation the run it continues?", () => {
    const earlier = RunId.make("run:earlier");
    for (const field of ["restartContinuationOfRunId", "usageLimitContinuationOfRunId"] as const) {
      for (const [userMessageId, own] of [
        [parentMessage, true],
        [ownerTyped, false],
      ] as const) {
        const records = childRecords([
          { id: earlier, status: "interrupted", delegatedTaskId: task.id, userMessageId },
          {
            id: taskRun,
            status: "running",
            delegatedTaskId: task.id,
            userMessageId: serverWake,
            [field]: earlier,
          },
        ]);
        assert.strictEqual(requestInLocalTask(task, records, requestId), own, field);
      }
      // A continuation of a run that is gone, or of itself, fails closed.
      for (const source of [RunId.make("run:gone"), taskRun]) {
        const records = childRecords([
          { id: taskRun, status: "running", delegatedTaskId: task.id, [field]: source },
        ]);
        assert.isFalse(requestInLocalTask(task, records, requestId), `${field} ${source}`);
      }
    }
  });

  const here = EnvironmentId.make("env-here");
  const sender = { environmentId: here, threadId: caller, title: "orchestrator" };
  const link = { sessionId: "link-session", senderThread: sender };
  // t3_thread_launch gives the launch's own message the thread's id.
  const firstMessage = MessageId.make(remote);
  const linkMessage = MessageId.make("message:link");
  const ownerMessage = MessageId.make("message:owner");
  const otherThreadMessage = MessageId.make("message:other-thread");

  const noThreadMessage = MessageId.make("message:no-thread");
  const wakeMessage = MessageId.make("message:wake");

  const linkedRecords = (
    fields: {
      thread?: Record<string, unknown>;
      runStatus?: string;
      message?: MessageId;
      /** The request's run is the thread's second (its first is the delegation's), or continues it. */
      later?: boolean | "restart" | "usageLimit";
    } = {},
  ) => {
    const first = RunId.make("run:first");
    const later = fields.later;
    return {
      thread: {
        id: remote,
        linkOrigin: { sessionId: "link-session" },
        delegatedFrom: { environmentId: here, threadId: caller, title: "orchestrator" },
        ...fields.thread,
      },
      runs: [
        ...(later === undefined || later === false
          ? []
          : [{ id: first, ordinal: 1, status: "completed", userMessageId: firstMessage }]),
        {
          id: taskRun,
          ordinal: later === undefined || later === false ? 1 : 2,
          status: fields.runStatus ?? "running",
          userMessageId: fields.message ?? firstMessage,
          ...(later === "restart" ? { restartContinuationOfRunId: first } : {}),
          ...(later === "usageLimit" ? { usageLimitContinuationOfRunId: first } : {}),
        },
      ],
      nodes: [{ id: taskNode, runId: taskRun }],
      runtimeRequests: [{ id: requestId, nodeId: taskNode }],
      messages: [
        { id: firstMessage, createdBy: "agent", creationSource: "mcp" },
        { id: linkMessage, createdBy: "agent", linkedSender: sender },
        { id: ownerMessage, createdBy: "user" },
        { id: otherThreadMessage, createdBy: "agent", senderThreadId: ThreadId.make("t-here") },
        // A local MCP client with no thread, or a link call that names no sender thread.
        { id: noThreadMessage, createdBy: "agent", creationSource: "mcp" },
        // A wait's wake (waits/WaitDelivery.ts) writes the same shape as a send with no sender.
        { id: wakeMessage, createdBy: "agent", creationSource: "mcp" },
      ],
    } as never as Parameters<typeof requestInLinkedTask>[0];
  };

  it("there: is a run the delegating thread's agent started the task's, the owner's turn not?", () => {
    assert.isTrue(requestInLinkedTask(linkedRecords(), requestId, link));
    assert.isTrue(requestInLinkedTask(linkedRecords({ message: linkMessage }), requestId, link));
    assert.isFalse(requestInLinkedTask(linkedRecords({ message: ownerMessage }), requestId, link));
    assert.isFalse(
      requestInLinkedTask(linkedRecords({ message: otherThreadMessage }), requestId, link),
    );
    assert.isFalse(requestInLinkedTask(linkedRecords({ runStatus: "completed" }), requestId, link));
  });

  it("there: is only a run the delegation started the task's, not one a thread-less client started?", () => {
    // The delegation's own first message, a later one the link sent for the sender, and a server
    // continuation of either.
    assert.isTrue(
      requestInLinkedTask(linkedRecords({ later: true, message: linkMessage }), requestId, link),
    );
    for (const later of ["restart", "usageLimit"] as const) {
      assert.isTrue(
        requestInLinkedTask(linkedRecords({ later, message: wakeMessage }), requestId, link),
        later,
      );
    }
    // A later run from a message with no sender thread: a local MCP credential, a link call that
    // names no sender, or a server wake.
    for (const message of [noThreadMessage, wakeMessage, firstMessage]) {
      assert.isFalse(
        requestInLinkedTask(linkedRecords({ later: true, message }), requestId, link),
        message,
      );
    }
  });

  it("there: is the first run of a thread launched empty not the task's when a wake or a send with no sender started it?", () => {
    // The launch sent no message, so the first run's message is not the launch's own.
    for (const message of [noThreadMessage, wakeMessage]) {
      assert.isFalse(requestInLinkedTask(linkedRecords({ message }), requestId, link), message);
    }
    assert.isTrue(requestInLinkedTask(linkedRecords({ message: firstMessage }), requestId, link));
  });

  it("there: is a thread the link did not delegate from this sender refused?", () => {
    // A fork or a t3_thread_launch thread keeps the link's origin but has no delegatedFrom.
    assert.isFalse(
      requestInLinkedTask(linkedRecords({ thread: { delegatedFrom: undefined } }), requestId, link),
    );
    assert.isFalse(
      requestInLinkedTask(linkedRecords({ thread: { delegatedFrom: null } }), requestId, link),
    );
    assert.isFalse(
      requestInLinkedTask(
        linkedRecords({ thread: { linkOrigin: { sessionId: "other-link" } } }),
        requestId,
        link,
      ),
    );
    assert.isFalse(
      requestInLinkedTask(linkedRecords(), requestId, {
        sessionId: "link-session",
        senderThread: { ...sender, threadId: ThreadId.make("another-thread") },
      }),
    );
    assert.isFalse(requestInLinkedTask(linkedRecords(), requestId, { sessionId: "link-session" }));
  });

  it("does isOwnTask use the same open-task rule as the plan?", () => {
    const target = { environmentId: null, threadId: local };
    assert.isTrue(isOwnTask({ caller: fullAccess, callerTasks: [localTask], target }));
    assert.isFalse(
      isOwnTask({
        caller: fullAccess,
        callerTasks: [{ ...localTask, status: "cancelled" }],
        target,
      }),
    );
  });
});

describe("one command id per caller, request and answer", () => {
  const here = { environmentId: null, threadId: local };
  const accept = { type: "decision", decision: "accept" } as const;

  it("is the same input planned twice the same command (a retry applies once)?", () => {
    assert.deepStrictEqual(planChildPromptAnswer(base()), planChildPromptAnswer(base()));
  });

  it("is the command id the same for answers whose keys come in another order?", () => {
    const answer = (answers: Record<string, unknown>) => ({ type: "answers" as const, answers });
    assert.strictEqual(
      childPromptAnswerCommandId(
        fullAccess,
        here,
        requestId,
        answer({ a: "1", b: { y: 2, x: 1 } }),
      ),
      childPromptAnswerCommandId(
        fullAccess,
        here,
        requestId,
        answer({ b: { x: 1, y: 2 }, a: "1" }),
      ),
    );
  });

  it("does a different answer, request, thread, machine or caller get a different command id?", () => {
    const ids = new Set([
      childPromptAnswerCommandId(fullAccess, here, requestId, accept),
      childPromptAnswerCommandId(fullAccess, here, requestId, {
        type: "decision",
        decision: "decline",
      }),
      childPromptAnswerCommandId(fullAccess, here, RuntimeRequestId.make("request-2"), accept),
      childPromptAnswerCommandId(fullAccess, { ...here, threadId: remote }, requestId, accept),
      childPromptAnswerCommandId(fullAccess, { ...here, environmentId: linked }, requestId, accept),
      childPromptAnswerCommandId(
        { ...fullAccess, threadId: ThreadId.make("another-orchestrator") },
        here,
        requestId,
        accept,
      ),
      childPromptAnswerCommandId({ ...fullAccess, environmentId: linked }, here, requestId, accept),
      childPromptAnswerCommandId(fullAccess, here, requestId, {
        type: "answers",
        answers: { q: "accept" },
      }),
      childPromptAnswerCommandId(fullAccess, here, requestId, {
        type: "answers",
        answers: { q: ["accept"] },
      }),
    ]);
    assert.strictEqual(ids.size, 9);
  });

  it("do a local and a linked task of the same thread id plan different command ids?", () => {
    const a = planChildPromptAnswer(
      base({
        callerTasks: [
          openTask({ childThreadId: remote }),
          openTask({ remoteChild: { environmentId: linked, threadId: remote, label: "r" } }),
        ],
        target: { environmentId: null, threadId: remote },
      }),
    );
    const b = planChildPromptAnswer(
      base({
        callerTasks: [
          openTask({ remoteChild: { environmentId: linked, threadId: remote, label: "r" } }),
        ],
        target: { environmentId: linked, threadId: remote },
      }),
    );
    assert.strictEqual(a.type, "answer");
    assert.strictEqual(b.type, "answer");
    if (a.type === "answer" && b.type === "answer") {
      assert.notStrictEqual(a.command.commandId, b.command.commandId);
    }
  });

  it("is undefined, null or a non-finite number never the same text in the id?", () => {
    const id = (q: unknown) =>
      childPromptAnswerCommandId(fullAccess, here, requestId, {
        type: "answers",
        answers: { q },
      });
    const ids = new Set([id([undefined]), id([null]), id([Number.NaN]), id([Infinity])]);
    assert.strictEqual(ids.size, 4);
  });

  it("is the command id a plain fork id of fixed length?", () => {
    const id = childPromptAnswerCommandId(fullAccess, here, requestId, {
      type: "answers",
      answers: { long: "x".repeat(10_000) },
    });
    assert.match(id, /^fork:child-answer:[0-9a-f]{32}$/);
  });
});
