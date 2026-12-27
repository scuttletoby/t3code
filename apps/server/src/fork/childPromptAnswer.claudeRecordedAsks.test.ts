// Fork: a real Claude CLI's recorded asks (raw `can_use_tool` requests, CLI 2.1.326, no allow rules;
// fixtures/claudeRecordedAsks), through the adapter's presentation, are never an approval an
// orchestrator may accept: none carries decision_reason_type "mode" or requires_user_interaction,
// the only signals a mark could read, so Claude approvals stay the owner's.
import { ProviderSessionId, RuntimeRequestId, ThreadId } from "@t3tools/contracts/baseSchemas";
import {
  type ProviderApprovalDecision,
  type ProviderRequestKind,
} from "@t3tools/contracts/providerPolicy";
import { assert, describe, it } from "@effect/vitest";

import { claudeApprovalPresentation } from "../orchestration-v2/Adapters/ClaudeAdapter.ts";
import { type ChildPromptAnswerInput, planChildPromptAnswer } from "./childPromptAnswer.ts";
import bashTouch from "./fixtures/claudeRecordedAsks/default.json" with { type: "json" };
import planNoAsk from "./fixtures/claudeRecordedAsks/plan2.json" with { type: "json" };
import pythonAcceptEdits from "./fixtures/claudeRecordedAsks/py-acceptEdits.json" with { type: "json" };
import pythonAuto from "./fixtures/claudeRecordedAsks/py-auto.json" with { type: "json" };
import pythonPlan from "./fixtures/claudeRecordedAsks/py-plan.json" with { type: "json" };
import python from "./fixtures/claudeRecordedAsks/py.json" with { type: "json" };
import askRule from "./fixtures/claudeRecordedAsks/rule.json" with { type: "json" };
import write from "./fixtures/claudeRecordedAsks/write.json" with { type: "json" };

/** A raw `can_use_tool` request as the CLI sends it (the fields the SDK reads). */
interface RecordedAsk {
  readonly tool_name: string;
  readonly input: Record<string, unknown>;
  readonly title?: string;
  readonly description?: string;
  readonly decision_reason?: string;
  readonly decision_reason_type?: string;
  readonly requires_user_interaction?: boolean;
  readonly suppress_always_allow_rule?: boolean;
  readonly matched_ask_rule?: {
    readonly source: string;
    readonly tool_name: string;
    readonly rule_content?: string;
  };
}
interface Recording {
  readonly initPermissionMode: "default" | "acceptEdits" | "plan" | "auto";
  readonly recorded: ReadonlyArray<{ readonly request: RecordedAsk }>;
}

const recordings: Record<string, Recording> = {
  bashTouch,
  planNoAsk,
  pythonAcceptEdits,
  pythonAuto,
  pythonPlan,
  python,
  askRule,
  write,
} as Record<string, Recording>;

/** The canUseTool options the SDK (sdk.mjs, `can_use_tool`) builds from a raw request. */
const callbackOptionsOf = (ask: RecordedAsk) => ({
  ...(ask.title === undefined ? {} : { title: ask.title }),
  ...(ask.description === undefined ? {} : { description: ask.description }),
  ...(ask.decision_reason === undefined ? {} : { decisionReason: ask.decision_reason }),
  ...(ask.suppress_always_allow_rule === undefined
    ? {}
    : { suppressAlwaysAllowRule: ask.suppress_always_allow_rule }),
  ...(typeof ask.decision_reason_type === "string"
    ? { decisionReasonType: ask.decision_reason_type }
    : {}),
  ...(typeof ask.requires_user_interaction === "boolean"
    ? { requiresUserInteraction: ask.requires_user_interaction }
    : {}),
  ...(ask.matched_ask_rule === undefined
    ? {}
    : {
        matchedAskRule: {
          source: ask.matched_ask_rule.source,
          toolName: ask.matched_ask_rule.tool_name,
          ...(ask.matched_ask_rule.rule_content === undefined
            ? {}
            : { ruleContent: ask.matched_ask_rule.rule_content }),
        },
      }),
});

// The adapter's classification of the recorded tools (CLAUDE_KNOWN_TOOL_CLASSIFICATIONS).
const REQUEST_KIND: Record<string, ProviderRequestKind> = {
  Bash: "command",
  Write: "file-change",
};

const caller = ThreadId.make("orchestrator");
const child = ThreadId.make("child-here");
const requestId = RuntimeRequestId.make("request-1");

/** The approval item the Claude adapter writes for an ask (approval_request turn item). */
const approvalOf = (permissionMode: Recording["initPermissionMode"], ask: RecordedAsk) => {
  const requestKind = REQUEST_KIND[ask.tool_name];
  assert.isDefined(requestKind, `no request kind for ${ask.tool_name}`);
  const command = ask.input.command;
  const options = callbackOptionsOf(ask);
  const prompt =
    (typeof command === "string" && command.trim() !== "" ? command : undefined) ??
    options.title ??
    options.description ??
    options.decisionReason ??
    ask.tool_name;
  const presentation = claudeApprovalPresentation({
    permissionMode,
    prompt,
    callbackOptions: options,
  });
  return {
    requestKind: requestKind as ProviderRequestKind,
    approval: {
      requestId,
      requestKind: requestKind as ProviderRequestKind,
      // The whole presentation: a field the adapter adds later (an accept mark) reaches the planner too.
      ...presentation,
    } satisfies NonNullable<ChildPromptAnswerInput["approval"]>,
  };
};

/** A full-access orchestrator answering its own open local task's pending, live approval. */
const codeOf = (
  requestKind: ProviderRequestKind,
  approval: NonNullable<ChildPromptAnswerInput["approval"]>,
  decision: ProviderApprovalDecision,
) => {
  const plan = planChildPromptAnswer({
    caller: {
      environmentId: null,
      threadId: caller,
      runtimeMode: "full-access",
      interactionMode: "default",
    },
    callerTasks: [{ origin: "app_owned", status: "running", result: null, childThreadId: child }],
    target: { environmentId: null, threadId: child },
    requestId,
    request: {
      id: requestId,
      kind: requestKind,
      status: "pending",
      responseCapability: { type: "live", providerSessionId: ProviderSessionId.make("s-1") },
    },
    inTaskRun: true,
    approval,
    answer: { type: "decision", decision },
  });
  return plan.type === "refused" ? plan.code : "answer";
};

const asks = Object.entries(recordings).flatMap(([name, recording]) =>
  recording.recorded.map(({ request }) => ({
    name,
    permissionMode: recording.initPermissionMode,
    ask: request,
  })),
);

describe("Claude's recorded asks", () => {
  it("are the recordings the ones the premise check reported: five asks, none in plan or auto?", () => {
    assert.deepStrictEqual(
      asks.map(({ name, permissionMode, ask }) => [
        name,
        permissionMode,
        ask.tool_name,
        ask.decision_reason_type ?? null,
      ]),
      [
        ["bashTouch", "default", "Bash", null],
        ["pythonAcceptEdits", "acceptEdits", "Bash", "other"],
        ["python", "default", "Bash", "other"],
        ["askRule", "default", "Bash", "rule"],
        ["write", "default", "Write", null],
      ],
    );
    for (const recording of [planNoAsk, pythonPlan, pythonAuto] as ReadonlyArray<Recording>) {
      assert.deepStrictEqual(recording.recorded, []);
    }
  });

  it("does no ask carry a signal a mode-only mark could read (reason type mode, user interaction)?", () => {
    for (const { name, ask } of asks) {
      const options = callbackOptionsOf(ask);
      assert.notStrictEqual(options.decisionReasonType, "mode", name);
      assert.notProperty(options, "requiresUserInteraction", name);
    }
  });

  it("is no recorded ask one an orchestrator may accept, though it may decline each?", () => {
    for (const { name, permissionMode, ask } of asks) {
      const { requestKind, approval } = approvalOf(permissionMode, ask);
      assert.strictEqual(codeOf(requestKind, approval, "accept"), "notOffered", name);
      // The setup reaches the accept rules: the same request is the orchestrator's to decline.
      assert.strictEqual(codeOf(requestKind, approval, "decline"), "answer", name);
    }
  });

  it("is each still refused if the adapter listed one-request options, as no adapter marks it?", () => {
    for (const { name, permissionMode, ask } of asks) {
      const { requestKind, approval } = approvalOf(permissionMode, ask);
      const listed = {
        ...approval,
        options: [{ decision: "accept" }, { decision: "decline" }, { decision: "cancel" }] as const,
      };
      assert.strictEqual(codeOf(requestKind, listed, "accept"), "unattested", name);
    }
  });
});
