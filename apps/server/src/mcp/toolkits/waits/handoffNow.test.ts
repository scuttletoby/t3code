/**
 * Fork (handoff, issue 877): the `handoff_now` tool as the server registers it, over a stand-in
 * handoff service. The service's own rules are tested in fork/handoff/HandoffService.test.ts; these
 * tests show the tool asks for the calling thread only, says each answer plainly, and answers off on
 * a server without the service.
 */
import { assert, describe, expect, it } from "@effect/vitest";
import { EnvironmentId, ProviderInstanceId, ThreadId } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import { McpSchema, McpServer } from "effect/ai";

import { HandoffService, type HandoffRequestAnswer } from "../../../fork/handoff/HandoffService.ts";
import { LaneStore } from "../../../fork/lanes/LaneStore.ts";
import * as ThreadManagement from "../../../orchestration-v2/ThreadManagementService.ts";
import * as PeerForwarding from "../../../peer/PeerForwarding.ts";
import * as RemoteDelegation from "../../../peer/RemoteDelegation.ts";
import { Playtest } from "../../../playtest/PlaytestLayer.ts";
import { ProjectService } from "../../../project/ProjectService.ts";
import * as ProviderRegistry from "../../../provider/ProviderRegistry.ts";
import { ServerSettingsService } from "../../../serverSettings.ts";
import { Waits } from "../../../waits/WaitWorker.ts";
import * as McpHttpServer from "../../McpHttpServer.ts";
import * as McpInvocationContext from "../../McpInvocationContext.ts";
import * as McpToolAccessTestkit from "../../McpToolAccess.testkit.ts";
import { BackgroundPolicy } from "../../../background/BackgroundPolicy.ts";
import { SessionStore } from "../../../auth/SessionStore.ts";

const THREAD = ThreadId.make("handoff-caller");

const scopeOf = (
  overrides: Partial<McpInvocationContext.McpInvocationScope> = {},
): McpInvocationContext.McpInvocationScope => ({
  environmentId: EnvironmentId.make("handoff-environment"),
  requestNamespace: "handoff-session",
  thread: {
    threadId: THREAD,
    providerSessionId: "handoff-session",
    providerInstanceId: ProviderInstanceId.make("codex"),
  },
  client: undefined,
  issuedAt: 0,
  capabilities: new Set(["orchestration"]),
  ...overrides,
});

const client = McpSchema.McpServerClient.of({
  clientId: 1,
  protocolVersion: "2025-06-18",
  clientCapabilities: {},
  clientInfo: { name: "handoff", version: "1" },
  initializePayload: {
    protocolVersion: "2025-06-18",
    capabilities: {},
    clientInfo: { name: "handoff", version: "1" },
  },
  getClient: Effect.die("unused"),
});

/** The fork's tools as the server registers them; `handoff` is the service behind them, if any. */
const toolsLayer = (handoff: Layer.Layer<never> | Layer.Layer<HandoffService>) =>
  McpHttpServer.layerForkTools.pipe(
    Layer.provideMerge(McpHttpServer.layerInProcessMcpServer),
    Layer.provideMerge(
      Layer.mergeAll(
        ServerSettingsService.layerTest({}),
        Layer.mock(ThreadManagement.ThreadManagementService)({
          getThreadShell: (threadId) =>
            Effect.sync(() => McpToolAccessTestkit.liveThreadShell(threadId)),
        }),
        // The other fork tools' services; these tests never call them.
        Layer.mock(Waits)({}),
        Layer.mock(RemoteDelegation.RemoteDelegation)({}),
        Layer.mock(PeerForwarding.PeerForwarding)({}),
        Layer.mock(Playtest)({ filePath: "unused" }),
        Layer.mock(LaneStore)({}),
        Layer.mock(BackgroundPolicy)({}),
        Layer.mock(SessionStore)({ cookieName: "unused", legacyCookieName: undefined }),
        Layer.mock(ProjectService)({}),
        Layer.mock(ProviderRegistry.ProviderRegistry)({}),
        handoff,
      ),
    ),
  );

/** A stand-in service that answers `answer` and records the threads it was asked for. */
const service = (answer: HandoffRequestAnswer, asked: Array<string>) =>
  Layer.mock(HandoffService)({
    request: (threadId) =>
      Effect.sync(() => {
        asked.push(threadId);
        return answer;
      }),
  });

const call = (scope: McpInvocationContext.McpInvocationScope = scopeOf()) =>
  Effect.gen(function* () {
    const server = yield* McpServer.McpServer;
    return yield* server
      .callTool({ name: "handoff_now", arguments: {} })
      .pipe(
        Effect.provideService(McpInvocationContext.McpInvocationContext, scope),
        Effect.provideService(McpSchema.McpServerClient, client),
      );
  });

const succeeded = (result: McpSchema.CallToolResult) => {
  assert.notStrictEqual(result.isError, true, JSON.stringify(result.content));
  return result.structuredContent as {
    readonly outcome: string;
    readonly reason?: string;
    readonly message: string;
  };
};

describe("handoff_now tool", () => {
  it.effect.each([
    {
      answer: { kind: "queued" },
      outcome: "queued",
      says: "once this turn ends and the thread is quiet",
    },
    { answer: { kind: "started" }, outcome: "started", says: "once it is quiet" },
    { answer: { kind: "already" }, outcome: "already", says: "already under way" },
    { answer: { kind: "off" }, outcome: "off", says: "Only a person can turn handoff on" },
    {
      answer: { kind: "skip", reason: "too-small" },
      outcome: "skipped",
      reason: "too-small",
      says: "under 20,000 tokens",
    },
  ] as const)("asks for the calling thread and says $outcome plainly", (row) =>
    Effect.gen(function* () {
      const asked: Array<string> = [];
      const result = yield* call().pipe(Effect.provide(toolsLayer(service(row.answer, asked))));
      const answer = succeeded(result);
      expect(answer.outcome).toBe(row.outcome);
      expect(answer.reason).toBe("reason" in row ? row.reason : undefined);
      assert.include(answer.message, row.says);
      // The caller's own thread, from its credential: the tool takes no thread.
      expect(asked).toEqual([THREAD]);
    }),
  );

  it.effect("a server without the handoff service answers off", () =>
    Effect.gen(function* () {
      const answer = succeeded(yield* call().pipe(Effect.provide(toolsLayer(Layer.empty))));
      expect(answer.outcome).toBe("off");
    }),
  );

  it.effect("outside a thread the tool is not offered", () =>
    Effect.gen(function* () {
      const asked: Array<string> = [];
      const noThread = scopeOf({
        thread: undefined,
        client: { sessionId: "client-2", label: "Outside", access: "full-access" },
      });
      const outside = yield* call(noThread).pipe(
        Effect.flip,
        Effect.provide(toolsLayer(service({ kind: "queued" }, asked))),
      );
      assert.include(String(outside.message), "not found");
      expect(asked).toEqual([]);
    }),
  );
});
