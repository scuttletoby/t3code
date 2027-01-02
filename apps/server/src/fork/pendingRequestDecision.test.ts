// Fork: t3_pending_request lists approvals and answers a delegated task's approval with a decision
// (pendingRequestDecision.ts on childPromptAnswer.ts's rules), here and over a link.
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import {
  EnvironmentId,
  MessageId,
  NodeId,
  ProviderSessionId,
  RunId,
  RuntimeRequestId,
  ThreadId,
  TurnItemId,
  type OrchestrationV2Run,
  type OrchestrationV2Subagent,
  type OrchestrationV2TurnItem,
  type OrchestrationV2RuntimeRequest,
  type OrchestrationV2ServerCommand,
  type OrchestrationV2ThreadShell,
  type ProviderInteractionMode,
  type RuntimeMode,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import { TestClock } from "effect/testing";
import { McpSchema, McpServer } from "effect/ai";
import { HttpClient, HttpClientResponse } from "effect/http";

import * as ServerConfig from "../config.ts";
import * as McpHttpServer from "../mcp/McpHttpServer.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as McpToolAccessTestkit from "../mcp/McpToolAccess.testkit.ts";
import { claudeApprovalPresentation } from "../orchestration-v2/Adapters/ClaudeAdapter.ts";
import {
  OrchestratorCommandPreviouslyRejectedError,
  OrchestratorDispatchError,
  type OrchestratorV2Error,
} from "../orchestration-v2/Orchestrator.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as ThreadSearch from "../orchestration-v2/ThreadSearch.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as PeerLinkRequests from "../peer/PeerLinkRequests.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as ScheduledTaskService from "../scheduledTasks/ScheduledTaskService.ts";
import * as ServerSettings from "../serverSettings.ts";
import { childPromptAnswerCommandId } from "./childPromptAnswer.ts";
import { makeCardWithdrawals } from "./cardWithdrawals.ts";
import { approvalSha } from "./guardApprovals/guardApprovalsStore.ts";
import { makeNeedsYouStore } from "./needsYou/needsYouStore.ts";
import { recordStep } from "./needsYou/needsYouSteps.ts";

const here = EnvironmentId.make("env-here");
const there = EnvironmentId.make("env-there");
const parentEnv = EnvironmentId.make("env-parent");
const orchestrator = ThreadId.make("orchestrator");
const child = ThreadId.make("child-here");
const stranger = ThreadId.make("stranger-here");
const remoteChild = ThreadId.make("child-there");
const subOrchestrator = ThreadId.make("sub-orchestrator");
const grandchild = ThreadId.make("grandchild");
const forked = ThreadId.make("fork-of-orchestrator");
const requestId = RuntimeRequestId.make("approval-1");
const LINK_SESSION = "link-session-1";
const localTaskId = NodeId.make("task-here");
const taskRun = RunId.make("run:task");
const taskMessage = MessageId.make("message:task");
const sender = { environmentId: parentEnv, threadId: orchestrator, title: "orchestrator" };

const client = McpSchema.McpServerClient.of({
  clientId: 1,
  protocolVersion: "2025-06-18",
  clientCapabilities: {},
  clientInfo: { name: "fork-approvals", version: "1" },
  initializePayload: {
    protocolVersion: "2025-06-18",
    capabilities: {},
    clientInfo: { name: "fork-approvals", version: "1" },
  },
  getClient: Effect.die("unused"),
});

const threadScope = (
  fields: Partial<McpInvocationContext.McpInvocationScope> = {},
): McpInvocationContext.McpInvocationScope => ({
  environmentId: here,
  requestNamespace: "fork-approvals",
  thread: {
    threadId: orchestrator,
    providerSessionId: "fork-approvals",
    providerInstanceId: McpToolAccessTestkit.liveThreadShell(orchestrator).providerInstanceId,
  },
  client: undefined,
  issuedAt: 0,
  capabilities: new Set(["orchestration"]),
  linkedEnvironments: true,
  ...fields,
});

/** The parent machine's peer link calling here for its thread, as a forwarded call arrives. */
const linkScope = (
  sessionId: string,
  senderThread: typeof sender | null = sender,
): McpInvocationContext.McpInvocationScope => ({
  environmentId: here,
  requestNamespace: "fork-approvals-link",
  thread: undefined,
  client: {
    sessionId,
    label: "parent",
    access: "full-access",
    linked: true,
    ...(senderThread === null ? {} : { senderThread }),
  },
  issuedAt: 0,
  capabilities: new Set(["orchestration"]),
});

const pendingApproval = (
  kind: OrchestrationV2RuntimeRequest["kind"] = "command",
  responseCapability: OrchestrationV2RuntimeRequest["responseCapability"] = {
    type: "live",
    providerSessionId: ProviderSessionId.make("session-1"),
  },
): OrchestrationV2RuntimeRequest => ({
  id: requestId,
  nodeId: NodeId.make("root"),
  providerTurnId: null,
  nativeRequestRef: null,
  kind,
  status: "pending",
  responseCapability,
  createdAt: McpToolAccessTestkit.liveThreadShell(child).createdAt,
  resolvedAt: null,
});

const approvalItem = (
  fields: Partial<Extract<OrchestrationV2TurnItem, { type: "approval_request" }>> = {},
) =>
  ({
    id: TurnItemId.make("approval-item-1"),
    type: "approval_request",
    requestId,
    requestKind: "command",
    prompt: "Run the tests?",
    ...fields,
  }) as unknown as OrchestrationV2TurnItem;

/** orchestrator -> child; orchestrator -> (mark) sub-orchestrator -> grandchild; and a fork of it. */
const lineageOf = (id: ThreadId): Partial<OrchestrationV2ThreadShell> => {
  const under = (parentThreadId: ThreadId, relationshipToParent: "subagent" | "fork") => ({
    lineage: { parentThreadId, rootThreadId: parentThreadId, relationshipToParent },
  });
  if (id === child) return under(orchestrator, "subagent");
  if (id === grandchild) return under(subOrchestrator, "subagent");
  return id === forked ? under(orchestrator, "fork") : {};
};

interface World {
  readonly callerMode?: RuntimeMode;
  readonly callerInteraction?: ProviderInteractionMode;
  readonly childInteraction?: ProviderInteractionMode;
  readonly request?: OrchestrationV2RuntimeRequest;
  readonly item?: OrchestrationV2TurnItem | null;
  readonly childLinkSession?: string;
  /** The linked thread's `delegatedFrom`: the sender by default; null for a fork or plain launch. */
  readonly delegatedFrom?: typeof sender | null;
  readonly taskStatus?: OrchestrationV2Subagent["status"];
  readonly runStatus?: OrchestrationV2Run["status"];
  /** The request's run started from the owner's own message, not the task's. */
  readonly ownerTurn?: boolean;
  /**
   * The owner wrote to the task's thread after its result: upstream opened a new task of the
   * parent and marked the owner's run with it.
   */
  readonly ownerAfterResult?: boolean;
  /** There: the run started from a message with no sender thread (a local MCP credential). */
  readonly noSenderThread?: boolean;
  readonly dispatchError?: OrchestratorV2Error;
  /** The linked machine does not answer. */
  readonly away?: boolean;
}

const run = <A, E>(
  world: World,
  body: (calls: {
    readonly dispatched: Array<OrchestrationV2ServerCommand>;
    readonly forwarded: Array<{ environmentId: EnvironmentId; params: unknown }>;
  }) => Effect.Effect<
    A,
    E,
    McpServer.McpServer | ServerConfig.ServerConfig | FileSystem.FileSystem | Path.Path
  >,
) => {
  const dispatched: Array<OrchestrationV2ServerCommand> = [];
  const forwarded: Array<{ environmentId: EnvironmentId; params: unknown }> = [];
  const linked = world.childLinkSession !== undefined;
  const shell = (id: ThreadId): OrchestrationV2ThreadShell => ({
    ...McpToolAccessTestkit.liveThreadShell(id, {
      runtimeMode: id === orchestrator ? (world.callerMode ?? "full-access") : "approval-required",
      interactionMode:
        id === orchestrator
          ? (world.callerInteraction ?? "default")
          : (world.childInteraction ?? "default"),
    }),
    ...lineageOf(id),
    ...(id !== orchestrator && world.childLinkSession !== undefined
      ? {
          linkOrigin: {
            sessionId: world.childLinkSession,
            label: "parent",
            access: "full-access" as const,
          },
          ...(world.delegatedFrom === null ? {} : { delegatedFrom: world.delegatedFrom ?? sender }),
        }
      : {}),
  });
  const task = {
    id: localTaskId,
    threadId: orchestrator,
    origin: "app_owned",
    status: world.taskStatus ?? "running",
    result: null,
  };
  const threads = Layer.mock(ThreadManagement.ThreadManagementService)({
    getThreadShell: (id) => Effect.succeed(shell(id)),
    getThreadRecords: ((id: ThreadId) =>
      Effect.succeed({
        subagents:
          id === orchestrator
            ? [
                { ...task, childThreadId: child },
                {
                  ...task,
                  id: NodeId.make("task-there"),
                  childThreadId: null,
                  remoteChild: { environmentId: there, threadId: remoteChild, label: "there" },
                },
              ]
            : [],
      })) as never,
    getProjectThreadRecords: ((input: { readonly threadId: ThreadId }) =>
      Effect.succeed({
        ...McpToolAccessTestkit.idleThreadProjection(shell(input.threadId)),
        runtimeRequests: [world.request ?? pendingApproval()],
        turnItems: world.item === null ? [] : [world.item ?? approvalItem()],
        runs: [
          // An earlier run first, so an unmarked run is never an older task's original one.
          {
            id: RunId.make("run:first"),
            ordinal: 1,
            status: "completed",
            userMessageId: taskMessage,
          },
          {
            id: taskRun,
            ordinal: 2,
            status: world.runStatus ?? "running",
            userMessageId: taskMessage,
            ...(linked || world.ownerTurn === true ? {} : { delegatedTaskId: localTaskId }),
          },
        ],
        nodes: [{ id: NodeId.make("root"), runId: taskRun }],
        messages: [
          world.ownerTurn === true || world.ownerAfterResult === true
            ? { id: taskMessage, createdBy: "user" }
            : world.noSenderThread === true
              ? { id: taskMessage, createdBy: "agent", creationSource: "mcp" }
              : linked
                ? { id: taskMessage, createdBy: "agent", linkedSender: sender }
                : { id: taskMessage, createdBy: "agent", senderThreadId: orchestrator },
        ],
        contextTransfers: [],
      })) as never,
    dispatch: (command) => {
      dispatched.push(command);
      return world.dispatchError === undefined
        ? Effect.succeed({ sequence: dispatched.length } as never)
        : Effect.fail(world.dispatchError);
    },
  });
  const forwarding = Layer.mock(PeerForwarding.PeerForwarding)({
    call: ((_scope: unknown, _tool: unknown, environmentId: EnvironmentId, params: unknown) => {
      forwarded.push({ environmentId, params });
      return Effect.succeed({ sequence: 41 });
    }) as never,
  });
  return body({ dispatched, forwarded }).pipe(
    Effect.provide(
      McpHttpServer.layerThreadToolkit.pipe(
        Layer.provide(Layer.mock(ThreadSearch.ThreadSearch)({})),
        Layer.provide(Layer.mock(ScheduledTaskService.ScheduledTaskService)({})),
        Layer.provide(forwarding),
        Layer.provide(Layer.mock(PeerLinkRequests.PeerLinkRequests)({})),
        Layer.provide(
          Layer.mergeAll(
            Layer.mock(PeerLinks.PeerLinks)({
              resolve: () => Effect.succeed({ url: "http://there.test", token: "link" } as never),
            }),
            Layer.succeed(
              HttpClient.HttpClient,
              HttpClient.make((request) =>
                Effect.succeed(
                  // An older machine has no such route: the call itself still goes there.
                  HttpClientResponse.fromWeb(
                    request,
                    new Response("", { status: world.away === true ? 503 : 404 }),
                  ),
                ),
              ),
            ),
          ),
        ),
        Layer.provide(
          Layer.mock(ProviderRegistry.ProviderRegistry)({ getProviders: Effect.succeed([]) }),
        ),
        Layer.provideMerge(McpHttpServer.layerInProcessMcpServer),
        Layer.provide(NodeCrypto.layer),
        Layer.provide(threads),
        // The orchestrator has a sub-orchestrator; the cards' files are in the state folder.
        Layer.provide(
          ServerSettings.layerTest({
            threadRoles: { subOrchestrators: { [subOrchestrator]: orchestrator } },
          }),
        ),
        Layer.provideMerge(
          ServerConfig.layerTest(process.cwd(), { prefix: "t3-open-cards-" }).pipe(
            Layer.provideMerge(NodeServices.layer),
          ),
        ),
      ),
    ),
  );
};

const call = (args: Record<string, unknown>, scope = threadScope()) =>
  Effect.flatMap(McpServer.McpServer, (server) =>
    server
      .callTool({ name: "t3_pending_request", arguments: args })
      .pipe(
        Effect.provideService(McpInvocationContext.McpInvocationContext, scope),
        Effect.provideService(McpSchema.McpServerClient, client),
      ),
  );

const failure = (result: McpSchema.CallToolResult) => {
  const text = result.content[0];
  return result.isError === true && text?.type === "text" ? JSON.parse(text.text) : undefined;
};

const decide = (decision: string, threadId: ThreadId = child) => ({
  action: "respond",
  threadId,
  requestId,
  decision,
});

it.effect("does list show a thread's pending approvals with their kind and decisions?", () =>
  run(
    {
      item: approvalItem({
        options: [
          { decision: "accept", label: "Yes" },
          { decision: "decline", label: "No" },
        ],
      }),
    },
    () =>
      Effect.gen(function* () {
        const result = yield* call({ action: "list", threadId: child });
        expect(result.isError).not.toBe(true);
        expect(result.structuredContent).toEqual({
          requestIds: [],
          approvals: [
            {
              requestId,
              kind: "command",
              prompt: "Run the tests?",
              decisions: ["decline"],
              ownerOnly: false,
            },
          ],
          cards: [],
        });
      }),
  ),
);

it.effect("does list offer an agent only decline and cancel, never accept?", () =>
  Effect.gen(function* () {
    const cases: ReadonlyArray<readonly [OrchestrationV2TurnItem, unknown]> = [
      // No options listed: both, and no accept or wider grant.
      [approvalItem(), { decisions: ["decline", "cancel"], ownerOnly: false }],
      // Only accepts offered: nothing for an agent, so the owner's.
      [
        approvalItem({ options: [{ decision: "accept", label: "Yes" }] }),
        { decisions: [], ownerOnly: true },
      ],
      [approvalItem({ fullAccessOverride: "ask_rule" }), { decisions: [], ownerOnly: true }],
    ];
    for (const [item, expected] of cases) {
      yield* run({ item }, () =>
        Effect.gen(function* () {
          const result = yield* call({ action: "list", threadId: child });
          expect(result.structuredContent).toMatchObject({ approvals: [expected] });
        }),
      );
    }
  }),
);

it.effect("does list mark the owner's approvals (own ask rule, or no item read)?", () =>
  Effect.gen(function* () {
    for (const item of [approvalItem({ fullAccessOverride: "ask_rule" }), null]) {
      yield* run({ item }, () =>
        Effect.gen(function* () {
          const result = yield* call({ action: "list", threadId: child });
          expect(result.structuredContent).toMatchObject({ approvals: [{ ownerOnly: true }] });
        }),
      );
    }
  }),
);

it.effect(
  "does list offer nothing for an approval the caller cannot answer (an owner-started run, a thread it did not delegate)?",
  () =>
    Effect.gen(function* () {
      const cases: ReadonlyArray<readonly [World, McpInvocationContext.McpInvocationScope]> = [
        // The owner's own turn in the task's thread, here or there.
        [{ ownerTurn: true }, threadScope()],
        [{ childLinkSession: LINK_SESSION, ownerTurn: true }, linkScope(LINK_SESSION)],
        // A thread this caller did not delegate: another link's, or a link call naming no thread.
        [{ childLinkSession: "another-link" }, linkScope(LINK_SESSION)],
        [{ childLinkSession: LINK_SESSION }, linkScope(LINK_SESSION, null)],
      ];
      for (const [world, scope] of cases) {
        yield* run(world, () =>
          Effect.gen(function* () {
            const result = yield* call({ action: "list", threadId: child }, scope);
            expect(result.structuredContent, JSON.stringify(world)).toMatchObject({
              approvals: [{ decisions: [], ownerOnly: true }],
            });
          }),
        );
      }
      // The delegation's own run, there, still offers both.
      yield* run({ childLinkSession: LINK_SESSION }, () =>
        Effect.gen(function* () {
          const result = yield* call({ action: "list", threadId: child }, linkScope(LINK_SESSION));
          expect(result.structuredContent).toMatchObject({
            approvals: [{ decisions: ["decline", "cancel"], ownerOnly: false }],
          });
        }),
      );
    }),
);

const localCaller = { environmentId: null, threadId: orchestrator };
const linkCaller = { environmentId: parentEnv, threadId: orchestrator };
const childTarget = { environmentId: null, threadId: child };
const decisionId = (callerRef: typeof localCaller | typeof linkCaller, decision: "decline") =>
  childPromptAnswerCommandId(callerRef, childTarget, requestId, { type: "decision", decision });

it.effect("does an orchestrator decline its own task's approval with the fixed command id?", () =>
  run({}, ({ dispatched }) =>
    Effect.gen(function* () {
      const result = yield* call(decide("decline"));
      expect(result.isError).not.toBe(true);
      expect(dispatched).toEqual([
        {
          type: "runtime-request.respond",
          commandId: decisionId(localCaller, "decline"),
          threadId: child,
          requestId,
          decision: "decline",
        },
      ]);
      // Asked again (a lost reply): the same command, which the receipt applies once.
      yield* call(decide("decline"));
      expect(dispatched[1]?.commandId).toBe(dispatched[0]?.commandId);
    }),
  ),
);

it.effect("is an accept refused while no provider says an agent may give it?", () =>
  run(
    {
      item: approvalItem({
        options: [
          { decision: "accept", label: "Yes" },
          { decision: "decline", label: "No" },
        ],
      }),
    },
    ({ dispatched }) =>
      Effect.gen(function* () {
        const result = yield* call(decide("accept"));
        expect(failure(result)).toMatchObject({ code: "capability_denied" });
        expect(failure(result).message).toContain("unattested");
        expect(dispatched).toEqual([]);
      }),
  ),
);

it.effect(
  "is an approval the owner's ask rule forced through a narrower Claude child never accepted?",
  () =>
    Effect.gen(function* () {
      const askRule = { source: "userSettings", toolName: "Bash", ruleContent: "git push:*" };
      for (const permissionMode of [
        "default",
        "acceptEdits",
        "auto",
        "bypassPermissions",
      ] as const) {
        for (const callbackOptions of [{ matchedAskRule: askRule }, {}]) {
          const presentation = claudeApprovalPresentation({
            permissionMode,
            prompt: "git push",
            callbackOptions,
          });
          const item = approvalItem({
            prompt: "git push",
            ...(presentation.fullAccessOverride === undefined
              ? {}
              : { fullAccessOverride: presentation.fullAccessOverride }),
            ...(presentation.options === undefined ? {} : { options: presentation.options }),
          });
          yield* run({ item }, ({ dispatched }) =>
            Effect.gen(function* () {
              const result = yield* call(decide("accept"));
              expect(result.isError, permissionMode).toBe(true);
              expect(dispatched).toEqual([]);
            }),
          );
        }
      }
    }),
);

it.effect(
  "is a decision for a thread the caller did not delegate refused, with nothing sent?",
  () =>
    run({}, ({ dispatched }) =>
      Effect.gen(function* () {
        const result = yield* call(decide("decline", stranger));
        expect(failure(result)).toMatchObject({ code: "capability_denied" });
        expect(failure(result).message).toContain("notOwnTask");
        // Its own thread is no task of its own either.
        expect(failure(yield* call(decide("decline", orchestrator)))).toMatchObject({
          code: "capability_denied",
        });
        expect(dispatched).toEqual([]);
      }),
    ),
);

it.effect("does a task that ended or was cancelled give no rights, here or for a link?", () =>
  Effect.gen(function* () {
    for (const taskStatus of ["completed", "failed", "cancelled", "interrupted"] as const) {
      yield* run({ taskStatus }, ({ dispatched, forwarded }) =>
        Effect.gen(function* () {
          const result = yield* call(decide("decline"));
          expect(failure(result)?.message, taskStatus).toContain("notOwnTask");
          const linked = yield* call({ ...decide("decline", remoteChild), environmentId: there });
          expect(failure(linked)?.message, taskStatus).toContain("notOwnTask");
          expect(dispatched).toEqual([]);
          expect(forwarded).toEqual([]);
        }),
      );
    }
  }),
);

it.effect(
  "is a request in the owner's own turn, or in an ended run, of the task's thread refused?",
  () =>
    Effect.gen(function* () {
      for (const world of [
        { ownerTurn: true },
        { ownerAfterResult: true },
        { noSenderThread: true },
        { runStatus: "completed" as const },
      ]) {
        yield* run(world, ({ dispatched }) =>
          Effect.gen(function* () {
            const result = yield* call(decide("decline"));
            expect(failure(result)?.message).toContain("notOwnTask");
            expect(dispatched).toEqual([]);
          }),
        );
      }
    }),
);

it.effect("does a caller that would be asked itself pass the accept on, but decline?", () =>
  run({ callerMode: "approval-required" }, ({ dispatched }) =>
    Effect.gen(function* () {
      const accepted = yield* call(decide("accept"));
      expect(failure(accepted).message).toContain("callerWouldAsk");
      expect(dispatched).toEqual([]);
      const declined = yield* call(decide("decline"));
      expect(declined.isError).not.toBe(true);
      expect(dispatched.map((command) => command.type)).toEqual(["runtime-request.respond"]);
    }),
  ),
);

it.effect("does a full-access caller in plan mode pass the accept on?", () =>
  run({ callerInteraction: "plan", childInteraction: "plan" }, ({ dispatched }) =>
    Effect.gen(function* () {
      expect(failure(yield* call(decide("accept"))).message).toContain("callerWouldAsk");
      expect(dispatched).toEqual([]);
    }),
  ),
);

it.effect("is a local caller held to the administrator's ceiling for an accept?", () =>
  run({}, ({ dispatched }) =>
    Effect.gen(function* () {
      const scope = threadScope({ runtimeModeCeiling: "approval-required" });
      expect(failure(yield* call(decide("accept"), scope)).message).toContain("callerWouldAsk");
      expect(dispatched).toEqual([]);
    }),
  ),
);

it.effect("are the owner's approvals, a widening accept and an unread item refused?", () =>
  Effect.gen(function* () {
    const cases: ReadonlyArray<readonly [World, string, string]> = [
      [{ item: approvalItem({ fullAccessOverride: "provider_check" }) }, "decline", "ownerOnly"],
      [{ request: pendingApproval("mcp-elicitation") }, "decline", "ownerOnly"],
      [{}, "acceptAlways", "widens"],
      [{ item: null }, "decline", "unread"],
      [{ item: approvalItem({ requestKind: "file-change" }) }, "decline", "unread"],
      [{ request: pendingApproval("command", { type: "message" }) }, "decline", "notAnswerable"],
    ];
    for (const [world, decision, code] of cases) {
      yield* run(world, ({ dispatched }) =>
        Effect.gen(function* () {
          expect(failure(yield* call(decide(decision))).message).toContain(code);
          expect(dispatched).toEqual([]);
        }),
      );
    }
  }),
);

it.effect("is a rejected answer said to be final, not one to try again?", () =>
  Effect.gen(function* () {
    const commandId = decisionId(localCaller, "decline");
    for (const dispatchError of [
      new OrchestratorDispatchError({
        commandId,
        commandType: "runtime-request.respond",
        cause: "Provider session session-1 was not found.",
      }),
      new OrchestratorCommandPreviouslyRejectedError({
        commandId,
        commandType: "runtime-request.respond",
        detail: "Provider session session-1 was not found.",
      }),
    ]) {
      yield* run({ dispatchError }, () =>
        Effect.gen(function* () {
          const message: string = failure(yield* call(decide("decline"))).message;
          expect(message).toContain("was not found");
          expect(message).toContain("stays refused for this request");
        }),
      );
    }
  }),
);

it.effect("is a respond with both answers and a decision refused?", () =>
  run({}, ({ dispatched }) =>
    Effect.gen(function* () {
      const result = yield* call({ ...decide("accept"), answers: { q: "yes" } });
      expect(failure(result)).toMatchObject({ code: "invalid_request" });
      expect(dispatched).toEqual([]);
    }),
  ),
);

it.effect("does a decision for a linked task go to its machine, and only for an own task?", () =>
  run({}, ({ dispatched, forwarded }) =>
    Effect.gen(function* () {
      const sent = yield* call({ ...decide("accept", remoteChild), environmentId: there });
      expect(sent.isError).not.toBe(true);
      expect(forwarded).toEqual([
        {
          environmentId: there,
          params: {
            action: "respond",
            threadId: remoteChild,
            requestId,
            decision: "accept",
            environmentId: there,
          },
        },
      ]);
      // The local task's id on the link, the linked task's id on another machine, no thread.
      for (const [threadId, environmentId] of [
        [child, there],
        [remoteChild, EnvironmentId.make("env-other")],
      ] as const) {
        const refused = yield* call({ ...decide("decline", threadId), environmentId });
        expect(failure(refused)).toMatchObject({ code: "capability_denied" });
      }
      const noThread = yield* call({
        action: "respond",
        requestId,
        decision: "decline",
        environmentId: there,
      });
      expect(failure(noThread)).toMatchObject({ code: "capability_denied" });
      expect(forwarded).toHaveLength(1);
      expect(dispatched).toEqual([]);
    }),
  ),
);

it.effect("does a forwarded question answer still go without the own-task check?", () =>
  run({}, ({ forwarded }) =>
    Effect.gen(function* () {
      const sent = yield* call({
        action: "respond",
        threadId: stranger,
        requestId,
        answers: { q: "yes" },
        environmentId: there,
      });
      expect(sent.isError).not.toBe(true);
      expect(forwarded).toHaveLength(1);
    }),
  ),
);

it.effect(
  "does the task's machine apply a linked decision only for a thread that link delegated?",
  () =>
    Effect.gen(function* () {
      yield* run({ childLinkSession: LINK_SESSION }, ({ dispatched }) =>
        Effect.gen(function* () {
          const result = yield* call(decide("decline"), linkScope(LINK_SESSION));
          expect(result.isError).not.toBe(true);
          expect(dispatched.map((command) => command.commandId)).toEqual([
            decisionId(linkCaller, "decline"),
          ]);
        }),
      );
      const refusedWorlds: ReadonlyArray<
        readonly [World, McpInvocationContext.McpInvocationScope]
      > = [
        // No link origin, or another link's.
        [{}, linkScope(LINK_SESSION)],
        [{ childLinkSession: "another-link" }, linkScope(LINK_SESSION)],
        // A fork or a t3_thread_launch thread: the link's origin, no delegatedFrom.
        [{ childLinkSession: LINK_SESSION, delegatedFrom: null }, linkScope(LINK_SESSION)],
        // Another thread there delegated it, or the call names no thread.
        [
          { childLinkSession: LINK_SESSION },
          linkScope(LINK_SESSION, { ...sender, threadId: ThreadId.make("another") }),
        ],
        [{ childLinkSession: LINK_SESSION }, linkScope(LINK_SESSION, null)],
        // The owner's own turn in that thread, or a run that ended.
        [{ childLinkSession: LINK_SESSION, ownerTurn: true }, linkScope(LINK_SESSION)],
        // A later run a client with no thread started (a local MCP credential, or a link call
        // that names no sender thread), not the delegation.
        [{ childLinkSession: LINK_SESSION, noSenderThread: true }, linkScope(LINK_SESSION)],
        [{ childLinkSession: LINK_SESSION, runStatus: "completed" }, linkScope(LINK_SESSION)],
      ];
      // Nothing about a request in a thread the link did not delegate, not even that it ended.
      yield* run(
        {
          childLinkSession: LINK_SESSION,
          delegatedFrom: null,
          request: { ...pendingApproval(), status: "resolved", decision: "accept" },
        },
        () =>
          Effect.gen(function* () {
            const result = yield* call(decide("decline"), linkScope(LINK_SESSION));
            expect(failure(result)?.message).toContain("notOwnTask");
            expect(failure(result)?.message).not.toContain("resolved");
          }),
      );
      for (const [world, scope] of refusedWorlds) {
        yield* run(world, ({ dispatched }) =>
          Effect.gen(function* () {
            const result = yield* call(decide("decline"), scope);
            expect(failure(result)?.code, JSON.stringify(world)).toBe("capability_denied");
            expect(dispatched).toEqual([]);
          }),
        );
      }
    }),
);

it.effect("is a linked accept from a full-access, default-mode caller still refused?", () =>
  run(
    {
      childLinkSession: LINK_SESSION,
      item: approvalItem({
        options: [
          { decision: "accept", label: "Yes" },
          { decision: "decline", label: "No" },
        ],
      }),
    },
    ({ dispatched }) =>
      Effect.gen(function* () {
        // The link is full access and not narrowed: no adapter says an agent may accept yet.
        const result = yield* call(decide("accept"), linkScope(LINK_SESSION));
        expect(failure(result)).toMatchObject({ code: "capability_denied" });
        expect(failure(result).message).toContain("unattested");
        expect(dispatched).toEqual([]);
      }),
  ),
);

it.effect(
  "does a link whose caller would be asked itself, or plans, pass a linked accept on?",
  () =>
    Effect.gen(function* () {
      for (const narrowedTo of [
        { runtimeMode: "approval-required" as const, interactionMode: "default" as const },
        { runtimeMode: "full-access" as const, interactionMode: "plan" as const },
      ]) {
        yield* run(
          { childLinkSession: LINK_SESSION, childInteraction: narrowedTo.interactionMode },
          ({ dispatched }) =>
            Effect.gen(function* () {
              const scope = linkScope(LINK_SESSION);
              const narrowed = { ...scope, client: { ...scope.client!, narrowedTo } };
              expect(failure(yield* call(decide("accept"), narrowed)).message).toContain(
                "callerWouldAsk",
              );
              expect(dispatched).toEqual([]);
            }),
        );
      }
    }),
);

const CARDS_AT = 1_800_000_000_000;

/** A refused command and a step of `threadId`, filed as a guard and `needs_you_step` do. */
const fileCards = Effect.fnUntraced(function* (threadId: ThreadId, id: string) {
  yield* TestClock.setTime(CARDS_AT);
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const requests = path.join(
    (yield* ServerConfig.ServerConfig).stateDir,
    "guard-approvals",
    "requests",
  );
  yield* fs.makeDirectory(requests, { recursive: true, mode: 0o700 });
  yield* fs.chmod(path.dirname(requests), 0o700);
  yield* fs.writeFileString(
    path.join(requests, `${id}.json`),
    JSON.stringify({
      version: 1,
      id,
      guard: "actions-disable-guard",
      threadId,
      command: "ls",
      commandSha256: approvalSha("ls", []),
      cwd: "/work",
      reason: "refused",
      createdAt: CARDS_AT,
      ask: { blocks: "this_task", why: "the build", until: "it is built", tried: "a mirror" },
    }),
    { mode: 0o600 },
  );
  yield* (yield* makeNeedsYouStore).update((records) => {
    const step = {
      threadId,
      step: "Sign in",
      why: "",
      ask: { blocks: "more", until: "signed in" } as const,
      now: CARDS_AT,
      newId: `step_${id}`,
    };
    const result = recordStep(records, step);
    return { records: result.type === "recorded" ? result.records : null, answer: null };
  });
  return requests;
});

const listed = (result: McpSchema.CallToolResult) =>
  (
    result.structuredContent as { readonly cards: ReadonlyArray<{ readonly requestId: string }> }
  ).cards
    .map((card) => card.requestId)
    .toSorted();

it.effect("does an agent see and take back only its own and its helpers' cards?", () =>
  run({ taskStatus: "completed", callerMode: "approval-required" }, ({ dispatched }) =>
    Effect.gen(function* () {
      let requests = "";
      const idOf = (at: number) => `${at}`.repeat(16);
      const threads = [orchestrator, child, grandchild, stranger, forked];
      for (const [at, threadId] of threads.entries())
        requests = yield* fileCards(threadId, idOf(at));
      const mine = [0, 1, 2].flatMap((at) => [idOf(at), `step_${idOf(at)}`]).toSorted();
      const asCaller = threadScope();
      expect(listed(yield* call({ action: "list" }, asCaller))).toEqual(mine);
      expect(listed(yield* call({ action: "list", threadId: child }))).toEqual([
        idOf(1),
        `step_${idOf(1)}`,
      ]);

      const take = (requestId: string, more: object = {}) =>
        call({ action: "respond", requestId, withdraw: "the task is done", ...more });
      for (const id of [idOf(3), `step_${idOf(3)}`, idOf(4), "nothing"]) {
        expect(failure(yield* take(id))).toMatchObject({ code: "invalid_request" });
      }
      // The id of another thread than the named one, no reason, or an answer beside it.
      for (const more of [{ threadId: grandchild }, { withdraw: " " }, { decision: "accept" }]) {
        expect(failure(yield* take(idOf(1), more))).toMatchObject({ code: "invalid_request" });
      }
      for (const id of mine) {
        expect((yield* take(id)).structuredContent).toEqual({ requestId: id, card: "withdrawn" });
      }
      expect(listed(yield* call({ action: "list" }))).toEqual([]);
      const left = yield* (yield* FileSystem.FileSystem).readDirectory(requests);
      expect(left.toSorted()).toEqual([`${idOf(3)}.json`, `${idOf(4)}.json`]);
      expect(dispatched).toEqual([]);
    }),
  ),
);

it.effect("does a linked machine's caller take back a card of the thread it delegated?", () =>
  run({ childLinkSession: LINK_SESSION, runStatus: "completed" }, () =>
    Effect.gen(function* () {
      const id = "a".repeat(16);
      yield* fileCards(child, id);
      const input = { action: "respond", threadId: child, requestId: id, withdraw: "done" };
      const other = { ...sender, threadId: stranger };
      for (const scope of [linkScope("another-link"), linkScope(LINK_SESSION, other)]) {
        expect((yield* call(input, scope)).isError).toBe(true);
      }
      expect((yield* call(input, linkScope(LINK_SESSION))).structuredContent).toEqual({
        requestId: id,
        card: "withdrawn",
      });
    }),
  ),
);

it.effect("does a finished linked task's card go to its machine, and only for an own task?", () =>
  run({ taskStatus: "completed" }, ({ forwarded }) =>
    Effect.gen(function* () {
      const input = { action: "respond", requestId: "a".repeat(16), withdraw: "done" };
      yield* call({ ...input, threadId: remoteChild, environmentId: there });
      expect(forwarded).toHaveLength(1);
      const refused = yield* call({ ...input, threadId: stranger, environmentId: there });
      expect(failure(refused)).toMatchObject({ code: "capability_denied" });
      expect(forwarded).toHaveLength(1);
    }),
  ),
);

it.effect("is a take-back for a machine that is away kept here, once, and the agent told?", () =>
  run({ taskStatus: "completed", away: true }, ({ forwarded }) =>
    Effect.gen(function* () {
      const take = (requestId: string, environmentId = there, threadId = remoteChild) =>
        call({ action: "respond", requestId, withdraw: "done", threadId, environmentId });
      for (let again = 0; again < 2; again++)
        expect(failure(yield* take("step_1")).message).toContain("Your take-back waits here");
      expect(failure(yield* take("step_1", there, stranger)).code).toBe("capability_denied");
      expect(forwarded).toEqual([]);
      const waiting = yield* (yield* makeCardWithdrawals).read;
      expect(
        waiting.map((each) => [
          each.environmentId,
          each.threadId,
          each.requestId,
          each.parentThreadId,
        ]),
      ).toEqual([[there, remoteChild, "step_1", orchestrator]]);
    }),
  ),
);
