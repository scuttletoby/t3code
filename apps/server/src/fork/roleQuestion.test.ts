// Fork: a role thread's question does not hold its turn (roleQuestion.ts).
import { ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2UserInputQuestion } from "@t3tools/contracts/orchestrationV2";
import { EMPTY_THREAD_ROLES, type ThreadRoles } from "@t3tools/contracts/settings";
import { assert, describe, it } from "@effect/vitest";

import {
  answerOwnerQuestion,
  type OwnerQuestionRecord,
  ownerQuestionId,
  planRoleQuestion,
  type RoleQuestionInput,
  type RoleQuestionThread,
  roleHeldBy,
  sentAnswers,
  withdrawOwnerQuestion,
} from "./roleQuestion.ts";

const project = ProjectId.make("project-1");
const assistantId = ThreadId.make("thread-assistant");
const orchestratorId = ThreadId.make("thread-orchestrator");
const workerId = ThreadId.make("thread-worker");

const roles: ThreadRoles = {
  assistant: assistantId,
  orchestrators: { [project]: orchestratorId },
};

const thread = (id: ThreadId, extra: Partial<RoleQuestionThread> = {}): RoleQuestionThread => ({
  id,
  projectId: project,
  lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: id },
  ...extra,
});

const question = (
  id: string,
  text: string,
  options: OrchestrationV2UserInputQuestion["options"] = [],
): OrchestrationV2UserInputQuestion => ({ id, header: id, question: text, options });

const which = question("which", "Which branch?", [
  { label: "main", description: "the default branch" },
  { label: "next", description: "the next release" },
]);
const why = question("why", "Why?");

const input = (extra: Partial<RoleQuestionInput> = {}): RoleQuestionInput => ({
  enabled: true,
  roles,
  thread: thread(orchestratorId),
  toolCallId: "toolu_1",
  questions: [which],
  askedAt: "2026-11-29T10:00:00.000Z",
  ...extra,
});

const kept = (extra: Partial<RoleQuestionInput> = {}): OwnerQuestionRecord => {
  const plan = planRoleQuestion(input(extra));
  assert.strictEqual(plan.type, "keep");
  if (plan.type !== "keep") throw new Error("not kept");
  return plan.record;
};

describe("roleHeldBy", () => {
  it("reads the assistant and a project's orchestrator", () => {
    assert.strictEqual(roleHeldBy(roles, thread(assistantId)), "assistant");
    assert.strictEqual(roleHeldBy(roles, thread(assistantId), false), null);
    assert.strictEqual(roleHeldBy(roles, thread(orchestratorId)), "orchestrator");
    assert.strictEqual(roleHeldBy(roles, thread(orchestratorId), false), "orchestrator");
  });

  it("gives no role to another thread, no setting or no thread", () => {
    assert.strictEqual(roleHeldBy(roles, thread(workerId)), null);
    assert.strictEqual(roleHeldBy(EMPTY_THREAD_ROLES, thread(orchestratorId)), null);
    assert.strictEqual(roleHeldBy(null, thread(orchestratorId)), null);
    assert.strictEqual(roleHeldBy(roles, null), null);
  });

  it("gives no role to a pointer's thread that does not hold it now", () => {
    const at = "2026-11-29T09:00:00.000Z";
    assert.strictEqual(roleHeldBy(roles, thread(orchestratorId, { archivedAt: at })), null);
    assert.strictEqual(roleHeldBy(roles, thread(assistantId, { deletedAt: at })), null);
    assert.strictEqual(roleHeldBy(roles, thread(orchestratorId, { delegatedFrom: {} })), null);
    const subagent = thread(orchestratorId, {
      lineage: {
        parentThreadId: workerId,
        relationshipToParent: "subagent",
        rootThreadId: workerId,
      },
    });
    assert.strictEqual(roleHeldBy(roles, subagent), null);
    // Moved to another project: that project's orchestrator pointer does not name it.
    const moved = thread(orchestratorId, { projectId: ProjectId.make("project-2") });
    assert.strictEqual(roleHeldBy(roles, moved), null);
  });
});

describe("planRoleQuestion", () => {
  it("keeps a role thread's question and replies not answered yet", () => {
    const plan = planRoleQuestion(input());
    assert.strictEqual(plan.type, "keep");
    if (plan.type !== "keep") return;
    assert.deepStrictEqual(plan.record, {
      id: ownerQuestionId(orchestratorId, "toolu_1"),
      threadId: orchestratorId,
      role: "orchestrator",
      toolCallId: "toolu_1",
      questions: [which],
      askedAt: "2026-11-29T10:00:00.000Z",
      status: "open",
    });
    assert.match(plan.reply, /^Not answered yet\. Your question is kept as an open owner question/);
    assert.include(plan.reply, plan.record.id);
    assert.include(plan.reply, "this orchestrator thread does not wait");
    assert.include(plan.reply, "arrives later as a message in this thread");
    assert.include(plan.reply, "Do not ask it again.");
  });

  it("keeps the assistant's questions too", () => {
    const plan = planRoleQuestion(input({ thread: thread(assistantId), questions: [which, why] }));
    assert.strictEqual(plan.type, "keep");
    if (plan.type !== "keep") return;
    assert.strictEqual(plan.record.role, "assistant");
    assert.include(plan.reply, "Your questions are kept");
    assert.include(plan.reply, "this assistant thread");
  });

  it("waits as upstream does when off, outside a role, or with nothing to keep", () => {
    assert.deepStrictEqual(planRoleQuestion(input({ enabled: false })), { type: "wait" });
    assert.deepStrictEqual(planRoleQuestion(input({ thread: thread(workerId) })), {
      type: "wait",
    });
    assert.deepStrictEqual(planRoleQuestion(input({ thread: null })), { type: "wait" });
    assert.deepStrictEqual(planRoleQuestion(input({ roles: null })), { type: "wait" });
    assert.deepStrictEqual(planRoleQuestion(input({ questions: [] })), { type: "wait" });
    assert.deepStrictEqual(planRoleQuestion(input({ toolCallId: " " })), { type: "wait" });
  });

  it("gives one record per thread and tool call", () => {
    assert.strictEqual(kept().id, kept().id);
    assert.notStrictEqual(kept().id, kept({ toolCallId: "toolu_2" }).id);
    assert.notStrictEqual(kept().id, kept({ thread: thread(assistantId) }).id);
    assert.match(kept().id, /^owner-question:[0-9a-f]{32}$/);
  });
});

describe("answerOwnerQuestion", () => {
  const at = "2026-11-29T12:00:00.000Z";

  it("answers an open record once, with the message its thread gets", () => {
    const record = kept({ questions: [which, why] });
    const plan = answerOwnerQuestion(record, { which: ["next"], why: " the release " }, at);
    assert.strictEqual(plan.type, "answered");
    if (plan.type !== "answered") return;
    assert.strictEqual(plan.record.status, "answered");
    assert.strictEqual(plan.record.answeredAt, at);
    assert.strictEqual(
      plan.message,
      [
        `The owner answered the question you asked at 2026-11-29T10:00:00.000Z (${record.id}):`,
        "- Which branch? next",
        "- Why? the release",
      ].join("\n"),
    );
    assert.deepStrictEqual(answerOwnerQuestion(plan.record, { which: "main" }, at), {
      type: "refused",
      reason: "answered",
    });
  });

  it("marks a question left blank, as long as one has an answer", () => {
    const record = kept({ questions: [which, why] });
    const plan = answerOwnerQuestion(record, { which: ["main", "next"], why: "" }, at);
    assert.strictEqual(plan.type, "answered");
    if (plan.type !== "answered") return;
    assert.include(plan.message, "- Which branch? main, next");
    assert.include(plan.message, "- Why? (no answer)");
  });

  it("turns an answer that is not text into text, as upstream's Claude answers do", () => {
    const record = kept({ questions: [which, why] });
    const plan = answerOwnerQuestion(record, { which: 42, why: true }, at);
    assert.strictEqual(plan.type, "answered");
    if (plan.type !== "answered") return;
    assert.include(plan.message, "- Which branch? 42");
    assert.include(plan.message, "- Why? true");
    // A list keeps its text items only, as upstream's does; null is no answer.
    const listed = answerOwnerQuestion(record, { which: ["main", 7], why: null }, at);
    assert.strictEqual(listed.type, "answered");
    if (listed.type !== "answered") return;
    assert.include(listed.message, "- Which branch? main");
    assert.include(listed.message, "- Why? (no answer)");
  });

  it("refuses an empty answer and one for a question the record has not", () => {
    const record = kept();
    assert.deepStrictEqual(answerOwnerQuestion(record, {}, at), {
      type: "refused",
      reason: "empty",
    });
    assert.deepStrictEqual(answerOwnerQuestion(record, { which: [" ", 3] }, at), {
      type: "refused",
      reason: "empty",
    });
    assert.deepStrictEqual(answerOwnerQuestion(record, { which: "main", other: "x" }, at), {
      type: "refused",
      reason: "unknown_question",
    });
  });

  it("reads a sent message back into its answers; another text is kept whole", () => {
    const record = kept({ questions: [which, why] });
    const plan = answerOwnerQuestion(record, { which: ["main", "next"], why: "a\nb" }, at);
    if (plan.type !== "answered") throw new Error("not answered");
    assert.deepStrictEqual(sentAnswers(record, plan.message), { which: "main, next", why: "a\nb" });
    assert.deepStrictEqual(sentAnswers(record, "Use main."), { which: "Use main." });
    assert.include(String(sentAnswers(record, null)["which"]), "answered earlier");
  });

  it("refuses a withdrawn record; withdrawing leaves a closed record as it is", () => {
    const record = kept();
    const withdrawn = withdrawOwnerQuestion(record, "thread_gone", at);
    assert.strictEqual(withdrawn.status, "withdrawn");
    if (withdrawn.status !== "withdrawn") return;
    assert.strictEqual(withdrawn.reason, "thread_gone");
    assert.strictEqual(withdrawn.withdrawnAt, at);
    assert.deepStrictEqual(answerOwnerQuestion(withdrawn, { which: "main" }, at), {
      type: "refused",
      reason: "withdrawn",
    });
    assert.strictEqual(withdrawOwnerQuestion(withdrawn, "dismissed", "later"), withdrawn);
    const answered = answerOwnerQuestion(record, { which: "main" }, at);
    if (answered.type !== "answered") throw new Error("not answered");
    assert.strictEqual(
      withdrawOwnerQuestion(answered.record, "dismissed", "later"),
      answered.record,
    );
  });
});
