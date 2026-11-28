// Fork: when an orchestrator may answer its own delegated task's prompt (childPromptAnswer.ts).
import {
  EnvironmentId,
  ProviderSessionId,
  RuntimeRequestId,
  ThreadId,
  type ProviderApprovalDecision,
} from "@t3tools/contracts";
import { assert, describe, it } from "@effect/vitest";

import {
  childPromptAnswerCommandId,
  planChildPromptAnswer,
  type ChildPromptAnswerInput,
  type ChildPromptAnswerPlan,
} from "./childPromptAnswer.ts";

const caller = ThreadId.make("orchestrator");
const local = ThreadId.make("child-here");
const remote = ThreadId.make("child-there");
const linked = EnvironmentId.make("env-linked");
const requestId = RuntimeRequestId.make("request-1");

const pending = (
  kind: NonNullable<ChildPromptAnswerInput["request"]>["kind"],
): NonNullable<ChildPromptAnswerInput["request"]> => ({
  id: requestId,
  kind,
  status: "pending",
  responseCapability: { type: "live", providerSessionId: ProviderSessionId.make("session-1") },
});

const base = (overrides: Partial<ChildPromptAnswerInput> = {}): ChildPromptAnswerInput => ({
  caller: { threadId: caller, runtimeMode: "full-access" },
  callerTasks: [
    { childThreadId: local },
    {
      childThreadId: null,
      remoteChild: { environmentId: linked, threadId: remote, label: "linked" },
    },
  ],
  target: { environmentId: null, threadId: local },
  requestId,
  request: pending("command"),
  approval: {},
  answer: { type: "decision", decision: "accept" },
  ...overrides,
});

const refusal = (plan: ChildPromptAnswerPlan) => (plan.type === "refused" ? plan.code : "answer");

describe("planChildPromptAnswer", () => {
  it("does a full-access orchestrator accept its own local task's command approval, once?", () => {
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
      refusal(planChildPromptAnswer(base({ target: { environmentId: null, threadId: stranger } }))),
      "notOwnTask",
    );
    // The linked task's thread id, but on this machine: not the same thread.
    assert.strictEqual(
      refusal(planChildPromptAnswer(base({ target: { environmentId: null, threadId: remote } }))),
      "notOwnTask",
    );
    // The local task's thread id, but on the link.
    assert.strictEqual(
      refusal(planChildPromptAnswer(base({ target: { environmentId: linked, threadId: local } }))),
      "notOwnTask",
    );
    // Another machine holding a thread of the same id.
    assert.strictEqual(
      refusal(
        planChildPromptAnswer(
          base({ target: { environmentId: EnvironmentId.make("env-other"), threadId: remote } }),
        ),
      ),
      "notOwnTask",
    );
    assert.strictEqual(refusal(planChildPromptAnswer(base({ callerTasks: [] }))), "notOwnTask");
    // A linked task's record is a task there, whatever its local thread field holds.
    assert.strictEqual(
      refusal(
        planChildPromptAnswer(
          base({
            callerTasks: [
              {
                childThreadId: local,
                remoteChild: { environmentId: linked, threadId: remote, label: "linked" },
              },
            ],
          }),
        ),
      ),
      "notOwnTask",
    );
  });

  it("is a request that is missing, or another id, refused?", () => {
    assert.strictEqual(refusal(planChildPromptAnswer(base({ request: undefined }))), "notFound");
    assert.strictEqual(
      refusal(
        planChildPromptAnswer(
          base({ request: { ...pending("command"), id: RuntimeRequestId.make("request-2") } }),
        ),
      ),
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
        request: {
          ...pending("command"),
          responseCapability: { type: "not_resumable", reason: "The session ended." },
        },
      }),
    );
    assert.deepStrictEqual(plan, {
      type: "refused",
      code: "notResumable",
      reason: "The session ended.",
    });
  });

  it("are the owner's approvals (own ask rule, provider check) refused for every decision?", () => {
    for (const fullAccessOverride of ["ask_rule", "provider_check"] as const) {
      for (const decision of ["accept", "decline", "cancel"] as const) {
        assert.strictEqual(
          refusal(
            planChildPromptAnswer(
              base({ approval: { fullAccessOverride }, answer: { type: "decision", decision } }),
            ),
          ),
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
        assert.strictEqual(
          refusal(planChildPromptAnswer(base({ request: pending(kind), answer }))),
          "ownerOnly",
        );
      }
    }
  });

  it("is an approval whose own item was not read refused, for every decision (fails closed)?", () => {
    for (const decision of ["accept", "decline", "cancel"] as const) {
      assert.strictEqual(
        refusal(
          planChildPromptAnswer(
            base({ approval: undefined, answer: { type: "decision", decision } }),
          ),
        ),
        "unread",
      );
    }
  });

  it("is a dynamic tool call refused as not answerable here?", () => {
    assert.strictEqual(
      refusal(planChildPromptAnswer(base({ request: pending("dynamic_tool_call") }))),
      "notAnswerable",
    );
  });

  it("does an accept never last past the one request?", () => {
    for (const decision of ["acceptForSession", "acceptAlways"] as const) {
      assert.strictEqual(
        refusal(planChildPromptAnswer(base({ answer: { type: "decision", decision } }))),
        "widens",
      );
    }
  });

  it("does a caller that would itself be asked pass the accept to the owner, but may decline?", () => {
    for (const runtimeMode of ["approval-required", "auto-accept-edits", "auto"] as const) {
      const input = { caller: { threadId: caller, runtimeMode } };
      assert.strictEqual(refusal(planChildPromptAnswer(base(input))), "callerWouldAsk");
      for (const decision of ["decline", "cancel"] as const) {
        assert.strictEqual(
          refusal(
            planChildPromptAnswer(base({ ...input, answer: { type: "decision", decision } })),
          ),
          "answer",
        );
      }
    }
  });

  it("is every approval kind answered by the same rule?", () => {
    for (const kind of ["command", "file-read", "file-change", "permission"] as const) {
      assert.strictEqual(
        refusal(planChildPromptAnswer(base({ request: pending(kind) }))),
        "answer",
      );
    }
  });

  it("is a decision the approval does not offer refused?", () => {
    const approval = { options: [{ decision: "decline" as ProviderApprovalDecision }] };
    assert.strictEqual(refusal(planChildPromptAnswer(base({ approval }))), "notOffered");
    assert.strictEqual(
      refusal(
        planChildPromptAnswer(
          base({ approval, answer: { type: "decision", decision: "decline" } }),
        ),
      ),
      "answer",
    );
  });

  it("does a question take answers only, and at least one?", () => {
    const question = pending("user_input");
    const plan = planChildPromptAnswer(
      base({
        request: question,
        caller: { threadId: caller, runtimeMode: "approval-required" },
        answer: { type: "answers", answers: { size: "small" } },
      }),
    );
    assert.strictEqual(plan.type, "answer");
    if (plan.type === "answer") {
      assert.deepStrictEqual(plan.command.answers, { size: "small" });
      assert.strictEqual(plan.command.decision, undefined);
    }
    assert.strictEqual(refusal(planChildPromptAnswer(base({ request: question }))), "wrongAnswer");
    assert.strictEqual(
      refusal(
        planChildPromptAnswer(
          base({ request: question, answer: { type: "answers", answers: {} } }),
        ),
      ),
      "wrongAnswer",
    );
    assert.strictEqual(
      refusal(planChildPromptAnswer(base({ answer: { type: "answers", answers: { q: "yes" } } }))),
      "wrongAnswer",
    );
  });

  it("does a message-answered question get the same plan?", () => {
    const plan = planChildPromptAnswer(
      base({
        request: { ...pending("user_input"), responseCapability: { type: "message" } },
        answer: { type: "answers", answers: { q: "yes" } },
      }),
    );
    assert.strictEqual(plan.type, "answer");
  });
});

describe("one command id per request and answer", () => {
  it("is the same input planned twice the same command (a retry applies once)?", () => {
    assert.deepStrictEqual(planChildPromptAnswer(base()), planChildPromptAnswer(base()));
  });

  it("is the command id the same for answers whose keys come in another order?", () => {
    const answer = (answers: Record<string, unknown>) => ({ type: "answers" as const, answers });
    assert.strictEqual(
      childPromptAnswerCommandId(local, requestId, answer({ a: "1", b: { y: 2, x: 1 } })),
      childPromptAnswerCommandId(local, requestId, answer({ b: { x: 1, y: 2 }, a: "1" })),
    );
  });

  it("does a different answer, request or thread get a different command id?", () => {
    const accept = { type: "decision", decision: "accept" } as const;
    const ids = new Set([
      childPromptAnswerCommandId(local, requestId, accept),
      childPromptAnswerCommandId(local, requestId, { type: "decision", decision: "decline" }),
      childPromptAnswerCommandId(local, RuntimeRequestId.make("request-2"), accept),
      childPromptAnswerCommandId(remote, requestId, accept),
      childPromptAnswerCommandId(local, requestId, { type: "answers", answers: { q: "accept" } }),
      childPromptAnswerCommandId(local, requestId, { type: "answers", answers: { q: ["accept"] } }),
    ]);
    assert.strictEqual(ids.size, 6);
  });

  it("is the command id a plain fork id of fixed length?", () => {
    const id = childPromptAnswerCommandId(local, requestId, {
      type: "answers",
      answers: { long: "x".repeat(10_000) },
    });
    assert.match(id, /^fork:child-answer:[0-9a-f]{32}$/);
  });
});
