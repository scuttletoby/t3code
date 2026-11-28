// Fork: t3_pending_request lists approvals and answers a delegated task's approval with a decision
// (pendingRequestDecision.ts on childPromptAnswer.ts's rules), here and over a link.
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import { expect, it } from "@effect/vitest";
import {
  EnvironmentId,
  NodeId,
  ProviderSessionId,
  RuntimeRequestId,
  ThreadId,
  TurnItemId,
  type OrchestrationV2TurnItem,
  type OrchestrationV2RuntimeRequest,
  type OrchestrationV2ServerCommand,
  type OrchestrationV2ThreadShell,
  type RuntimeMode,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import { McpSchema, McpServer } from "effect/ai";

import * as McpHttpServer from "../mcp/McpHttpServer.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as McpToolAccessTestkit from "../mcp/McpToolAccess.testkit.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as ThreadSearch from "../orchestration-v2/ThreadSearch.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as PeerLinkRequests from "../peer/PeerLinkRequests.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import * as ScheduledTaskService from "../scheduledTasks/ScheduledTaskService.ts";
import { childPromptAnswerCommandId } from "./childPromptAnswer.ts";

const here = EnvironmentId.make("env-here");
const there = EnvironmentId.make("env-there");
const orchestrator = ThreadId.make("orchestrator");
const child = ThreadId.make("child-here");
const stranger = ThreadId.make("stranger-here");
const remoteChild = ThreadId.make("child-there");
const requestId = RuntimeRequestId.make("approval-1");
const LINK_SESSION = "link-session-1";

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

const threadScope = (): McpInvocationContext.McpInvocationScope => ({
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
});

/** The parent machine's peer link calling here, as a forwarded call arrives. */
const linkScope = (sessionId: string): McpInvocationContext.McpInvocationScope => ({
  environmentId: here,
  requestNamespace: "fork-approvals-link",
  thread: undefined,
  client: { sessionId, label: "parent", access: "full-access", linked: true },
  issuedAt: 0,
  capabilities: new Set(["orchestration"]),
});

const pendingApproval = (
  kind: OrchestrationV2RuntimeRequest["kind"] = "command",
): OrchestrationV2RuntimeRequest => ({
  id: requestId,
  nodeId: NodeId.make("root"),
  providerTurnId: null,
  nativeRequestRef: null,
  kind,
  status: "pending",
  responseCapability: { type: "live", providerSessionId: ProviderSessionId.make("session-1") },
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

interface World {
  readonly callerMode?: RuntimeMode;
  readonly request?: OrchestrationV2RuntimeRequest;
  readonly item?: OrchestrationV2TurnItem | null;
  readonly childLinkSession?: string;
}

const run = <A, E>(
  world: World,
  body: (calls: {
    readonly dispatched: Array<OrchestrationV2ServerCommand>;
    readonly forwarded: Array<{ environmentId: EnvironmentId; params: unknown }>;
  }) => Effect.Effect<A, E, McpServer.McpServer>,
) => {
  const dispatched: Array<OrchestrationV2ServerCommand> = [];
  const forwarded: Array<{ environmentId: EnvironmentId; params: unknown }> = [];
  const shell = (id: ThreadId): OrchestrationV2ThreadShell => ({
    ...McpToolAccessTestkit.liveThreadShell(id, {
      runtimeMode: id === orchestrator ? (world.callerMode ?? "full-access") : "approval-required",
    }),
    ...(id !== orchestrator && world.childLinkSession !== undefined
      ? {
          linkOrigin: {
            sessionId: world.childLinkSession,
            label: "parent",
            access: "full-access" as const,
          },
        }
      : {}),
  });
  const threads = Layer.mock(ThreadManagement.ThreadManagementService)({
    getThreadShell: (id) => Effect.succeed(shell(id)),
    getThreadRecords: ((id: ThreadId) =>
      Effect.succeed({
        subagents:
          id === orchestrator
            ? [
                { childThreadId: child },
                {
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
      })) as never,
    dispatch: (command) => {
      dispatched.push(command);
      return Effect.succeed({ sequence: dispatched.length } as never);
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
        Layer.provide(Layer.mock(PeerLinks.PeerLinks)({})),
        Layer.provide(
          Layer.mock(ProviderRegistry.ProviderRegistry)({ getProviders: Effect.succeed([]) }),
        ),
        Layer.provideMerge(McpHttpServer.layerInProcessMcpServer),
        Layer.provide(NodeCrypto.layer),
        Layer.provide(threads),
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
              decisions: ["accept", "decline"],
              ownerOnly: false,
            },
          ],
        });
      }),
  ),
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
  "does a full-access orchestrator accept its own task's approval with the fixed command id?",
  () =>
    run({}, ({ dispatched }) =>
      Effect.gen(function* () {
        const result = yield* call(decide("accept"));
        expect(result.isError).not.toBe(true);
        expect(dispatched).toEqual([
          {
            type: "runtime-request.respond",
            commandId: childPromptAnswerCommandId(child, requestId, {
              type: "decision",
              decision: "accept",
            }),
            threadId: child,
            requestId,
            decision: "accept",
          },
        ]);
        // Asked again (a lost reply): the same command, which the receipt applies once.
        yield* call(decide("accept"));
        expect(dispatched[1]?.commandId).toBe(dispatched[0]?.commandId);
      }),
    ),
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

it.effect("are the owner's approvals, a widening accept and an unread item refused?", () =>
  Effect.gen(function* () {
    const cases: ReadonlyArray<readonly [World, string, string]> = [
      [{ item: approvalItem({ fullAccessOverride: "provider_check" }) }, "decline", "ownerOnly"],
      [{ request: pendingApproval("mcp-elicitation") }, "decline", "ownerOnly"],
      [{}, "acceptAlways", "widens"],
      [{ item: null }, "decline", "unread"],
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
  "does the task's machine apply a linked decision only for a thread that link started?",
  () =>
    Effect.gen(function* () {
      yield* run({ childLinkSession: LINK_SESSION }, ({ dispatched }) =>
        Effect.gen(function* () {
          const result = yield* call(decide("accept"), linkScope(LINK_SESSION));
          expect(result.isError).not.toBe(true);
          expect(dispatched.map((command) => command.commandId)).toEqual([
            childPromptAnswerCommandId(child, requestId, { type: "decision", decision: "accept" }),
          ]);
        }),
      );
      for (const childLinkSession of [undefined, "another-link"]) {
        yield* run(childLinkSession === undefined ? {} : { childLinkSession }, ({ dispatched }) =>
          Effect.gen(function* () {
            const result = yield* call(decide("decline"), linkScope(LINK_SESSION));
            expect(failure(result)).toMatchObject({ code: "capability_denied" });
            expect(dispatched).toEqual([]);
          }),
        );
      }
    }),
);

it.effect("does a link whose caller would be asked itself pass a linked accept on?", () =>
  run({ childLinkSession: LINK_SESSION }, ({ dispatched }) =>
    Effect.gen(function* () {
      const scope = linkScope(LINK_SESSION);
      const narrowed = {
        ...scope,
        client: {
          ...scope.client!,
          narrowedTo: {
            runtimeMode: "approval-required" as const,
            interactionMode: "default" as const,
          },
        },
      };
      expect(failure(yield* call(decide("accept"), narrowed)).message).toContain("callerWouldAsk");
      expect(dispatched).toEqual([]);
    }),
  ),
);
