/**
 * Fork: only the link session that launched a thread may name its delegating thread as the sender
 * of a message to it (`linkedSenderOwner.ts`), checked in ThreadManagementService.dispatch.
 */
import { assert, describe, it } from "@effect/vitest";
import {
  CommandId,
  EnvironmentId,
  MessageId,
  ProjectId,
  ThreadId,
} from "@t3tools/contracts/baseSchemas";
import {
  type OrchestrationV2ServerCommand,
  type OrchestrationV2ThreadProjection,
} from "@t3tools/contracts/orchestrationV2";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";

import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as CommandReceiptStore from "../orchestration-v2/CommandReceiptStore.ts";
import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import * as ProviderSessionManager from "../orchestration-v2/ProviderSessionManager.ts";
import * as ThreadManagementService from "../orchestration-v2/ThreadManagementService.ts";
import * as SqlitePersistence from "../persistence/Sqlite.ts";
import * as ServerSettings from "../serverSettings.ts";
import { linkedSenderProblem } from "./linkedSenderOwner.ts";

const TASK = ThreadId.make("thread:task");
const INSTANCE = ProviderInstanceId.make("claudeAgent");
const LAUNCHING_LINK = "link-session-a";
const OTHER_LINK = "link-session-c";
const delegator = {
  environmentId: EnvironmentId.make("environment-a"),
  threadId: ThreadId.make("thread:parent"),
  title: "orchestrator",
};
const taskThread = {
  id: TASK,
  projectId: ProjectId.make("project:linked"),
  deletedAt: null,
  modelSelection: { instanceId: INSTANCE, model: "claude-opus-5-5" },
  linkOrigin: { sessionId: LAUNCHING_LINK, label: "a", access: "full-access" as const },
  delegatedFrom: delegator,
};

describe("linkedSenderProblem", () => {
  it("may only the launching link name the thread's delegating thread?", () => {
    assert.isUndefined(linkedSenderProblem(taskThread, delegator, LAUNCHING_LINK));
    assert.isString(linkedSenderProblem(taskThread, delegator, OTHER_LINK));
    // Another sender, or a thread with no delegating thread: not this rule's.
    const other = { ...delegator, threadId: ThreadId.make("thread:other") };
    assert.isUndefined(linkedSenderProblem(taskThread, other, OTHER_LINK));
    assert.isUndefined(
      linkedSenderProblem({ ...taskThread, delegatedFrom: undefined }, delegator, OTHER_LINK),
    );
  });
});

const linkScope = (sessionId: string): McpInvocationContext.McpInvocationScope => ({
  environmentId: EnvironmentId.make("environment-b"),
  requestNamespace: `client:${sessionId}`,
  issuedAt: 0,
  capabilities: new Set(["orchestration" as const]),
  thread: undefined,
  client: {
    sessionId,
    label: "linked",
    access: "full-access",
    linked: true,
    senderThread: delegator,
  },
});

const sendNamingDelegator = (commandId: string) =>
  ({
    type: "message.dispatch",
    commandId: CommandId.make(commandId),
    threadId: TASK,
    messageId: MessageId.make(`message:${commandId}`),
    linkedSender: delegator,
    text: "go on",
    attachments: [],
    dispatchMode: { type: "queue_after_active" },
    createdBy: "agent",
    creationSource: "mcp",
  }) as unknown as OrchestrationV2ServerCommand;

/** ThreadManagementService with the fork's dispatch step, over a thread the launching link started. */
const threadsLayer = (dispatched: Array<string>) =>
  ThreadManagementService.layer.pipe(
    Layer.provide(Layer.mock(ProviderSessionManager.ProviderSessionManagerV2)({})),
    Layer.provide(
      Layer.mock(Orchestrator.OrchestratorV2)({
        getThreadRecords: () =>
          Effect.succeed({ thread: taskThread } as unknown as OrchestrationV2ThreadProjection),
        dispatch: (command) =>
          Effect.sync(() => {
            dispatched.push(String(command.commandId));
            return { sequence: 1, storedEvents: [] } as never;
          }),
      }),
    ),
    Layer.provide(
      ServerSettings.layerTest({
        providerInstances: { [INSTANCE]: { driver: "claudeAgent", enabled: true } },
        modelPolicy: { mode: "off", allow: [] },
      } as never),
    ),
    Layer.provideMerge(
      CommandReceiptStore.layer.pipe(Layer.provide(SqlitePersistence.layerMemory)),
    ),
  );

describe("in ThreadManagementService.dispatch", () => {
  it.effect(
    "is a second link's send naming the delegating thread as sender refused, and the launching link's sent?",
    () => {
      const dispatched: Array<string> = [];
      return Effect.gen(function* () {
        const threads = yield* ThreadManagementService.ThreadManagementService;
        const refused = yield* Effect.flip(
          threads
            .dispatch(sendNamingDelegator("command:other-link"))
            .pipe(
              Effect.provideService(
                McpInvocationContext.McpInvocationContext,
                linkScope(OTHER_LINK),
              ),
            ),
        );
        assert.strictEqual(refused._tag, "OrchestratorCommandRejectedError");
        assert.deepStrictEqual(dispatched, []);
        yield* threads
          .dispatch(sendNamingDelegator("command:launching-link"))
          .pipe(
            Effect.provideService(
              McpInvocationContext.McpInvocationContext,
              linkScope(LAUNCHING_LINK),
            ),
          );
        assert.deepStrictEqual(dispatched, ["command:launching-link"]);
      }).pipe(Effect.provide(threadsLayer(dispatched)));
    },
  );
});
