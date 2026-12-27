/**
 * Fork (calm sidebar, issue 1222): `t3_thread_organize` settle from an agent whose own thread holds
 * a role is refused, through the production tool registration. A thread with no role, a pointer
 * whose thread fails the role rule, and a settle of another thread still settle.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import { expect, it } from "@effect/vitest";
import { EnvironmentId, ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ThreadRoles } from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as McpSchema from "effect/ai/McpSchema";
import * as McpServer from "effect/ai/McpServer";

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
import * as ServerSettings from "../serverSettings.ts";
import { refusalMessage } from "./roleThreadSettle.ts";

const OWN = ThreadId.make("role-settle-own");
const OTHER = ThreadId.make("role-settle-other");
const PROJECT = McpToolAccessTestkit.liveThreadShell(OWN).projectId;
const ELSEWHERE = ProjectId.make("project:elsewhere");

const scope: McpInvocationContext.McpInvocationScope = {
  environmentId: EnvironmentId.make("role-settle-environment"),
  requestNamespace: "role-settle-session",
  thread: {
    threadId: OWN,
    providerSessionId: "role-settle-session",
    providerInstanceId: ProviderInstanceId.make("codex"),
  },
  client: undefined,
  issuedAt: 0,
  capabilities: new Set(["orchestration"]),
};
const client = McpSchema.McpServerClient.of({
  clientId: 1,
  protocolVersion: "2025-06-18",
  clientCapabilities: {},
  clientInfo: { name: "role-settle", version: "1" },
  initializePayload: {
    protocolVersion: "2025-06-18",
    capabilities: {},
    clientInfo: { name: "role-settle", version: "1" },
  },
  getClient: Effect.die("unused"),
});

const declaredFailure = (result: McpSchema.CallToolResult) => {
  const text = result.content[0];
  return result.isError === true && text?.type === "text" ? JSON.parse(text.text) : undefined;
};

/** Settles `target` (omitted: the caller's own thread) with these roles; returns the result and the settles that reached the service. */
const settle = (
  roles: Partial<ThreadRoles>,
  options: {
    readonly target?: ThreadId;
    readonly settings?: boolean;
  } = {},
) => {
  const settled: Array<ThreadId> = [];
  const shellOf = McpToolAccessTestkit.liveThreadShell;
  const threads = Layer.mock(ThreadManagement.ThreadManagementService)({
    getThreadShell: (id) => Effect.succeed(shellOf(id)),
    getProjectThreadRecords: ({ threadId }) =>
      Effect.succeed(McpToolAccessTestkit.idleThreadProjection(shellOf(threadId))),
    closeThread: (input) =>
      Effect.sync(() => {
        settled.push(input.threadId);
        return { settlesWhenTurnEnds: true } as const;
      }),
  });
  const layer = McpHttpServer.layerThreadToolkit.pipe(
    Layer.provide(Layer.mock(ThreadSearch.ThreadSearch)({})),
    Layer.provide(Layer.mock(ScheduledTaskService.ScheduledTaskService)({})),
    Layer.provide(Layer.mock(PeerForwarding.PeerForwarding)({})),
    Layer.provide(Layer.mock(PeerLinkRequests.PeerLinkRequests)({})),
    Layer.provide(Layer.mock(PeerLinks.PeerLinks)({})),
    Layer.provide(
      Layer.mock(ProviderRegistry.ProviderRegistry)({ getProviders: Effect.succeed([]) }),
    ),
    Layer.provideMerge(McpHttpServer.layerInProcessMcpServer),
    Layer.provide(NodeCrypto.layer),
    Layer.provide(threads),
  );
  const withSettings =
    options.settings === false
      ? layer
      : layer.pipe(
          Layer.provideMerge(
            ServerSettings.ServerSettingsService.layerTest({ threadRoles: roles as never }),
          ),
        );
  return Effect.gen(function* () {
    const server = yield* McpServer.McpServer;
    const result = yield* server
      .callTool({
        name: "t3_thread_organize",
        arguments: {
          action: "settle",
          ...(options.target === undefined ? {} : { threadId: options.target }),
        },
      })
      .pipe(
        Effect.provideService(McpInvocationContext.McpInvocationContext, scope),
        Effect.provideService(McpSchema.McpServerClient, client),
      );
    return { result, settled };
  }).pipe(Effect.provide(withSettings));
};

it.effect("refuses an agent settling its own thread while it holds the assistant role", () =>
  Effect.gen(function* () {
    const { result, settled } = yield* settle({ assistant: OWN });
    expect(declaredFailure(result)).toEqual({
      _tag: "OrchestratorMcpFailure",
      code: "invalid_request",
      message: refusalMessage("assistant"),
    });
    expect(settled).toEqual([]);
  }),
);

it.effect("refuses an agent settling its own thread while it is its project's orchestrator", () =>
  Effect.gen(function* () {
    const { result, settled } = yield* settle({ orchestrators: { [PROJECT]: OWN } });
    expect(declaredFailure(result)).toMatchObject({
      code: "invalid_request",
      message: refusalMessage("orchestrator"),
    });
    expect(settled).toEqual([]);
  }),
);

it.effect(
  "refuses an agent settling its own thread while it is a sub-orchestrator or gardener",
  () =>
    Effect.gen(function* () {
      for (const role of ["subOrchestrator", "gardener"] as const) {
        const { result, settled } = yield* settle({
          orchestrators: { [PROJECT]: OTHER },
          [role === "gardener" ? "gardeners" : "subOrchestrators"]: { [OWN]: OTHER },
        });
        expect(declaredFailure(result)).toMatchObject({
          code: "invalid_request",
          message: refusalMessage(role),
        });
        expect(settled).toEqual([]);
      }
    }),
);

it.effect(
  "refuses when a stale pointer from the thread's old project comes before the live one",
  () =>
    Effect.gen(function* () {
      // Made A's orchestrator, moved to B, made B's orchestrator: A's old pointer stays listed first.
      const { result, settled } = yield* settle({
        orchestrators: { [ELSEWHERE]: OWN, [PROJECT]: OWN },
      });
      expect(declaredFailure(result)).toMatchObject({
        code: "invalid_request",
        message: refusalMessage("orchestrator"),
      });
      expect(settled).toEqual([]);
    }),
);

it.effect("settles its own thread when the thread holds no role now", () =>
  Effect.gen(function* () {
    for (const roles of [
      {},
      // Another thread holds the roles.
      { assistant: OTHER, orchestrators: { [PROJECT]: OTHER } },
      // A pointer whose thread fails the role rule (here: moved to another project) gives none.
      { orchestrators: { [ELSEWHERE]: OWN } },
    ]) {
      const { result, settled } = yield* settle(roles);
      expect(declaredFailure(result)).toBeUndefined();
      expect(settled).toEqual([OWN]);
    }
  }),
);

it.effect(
  "settles a role thread that is not the caller's own, and on a host without settings",
  () =>
    Effect.gen(function* () {
      const other = yield* settle({ assistant: OTHER }, { target: OTHER });
      expect(other.result.isError).toBe(false);
      expect(other.settled).toEqual([OTHER]);
      const bare = yield* settle({ assistant: OWN }, { settings: false });
      expect(bare.result.isError).toBe(false);
      expect(bare.settled).toEqual([OWN]);
    }),
);
