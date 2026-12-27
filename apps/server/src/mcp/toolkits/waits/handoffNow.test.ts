/**
 * Fork (handoff, issue 877): the `handoff_now` tool as the server registers it, over a stand-in
 * handoff service. The service's own rules are tested in fork/handoff/HandoffService.test.ts; these
 * tests show the tool asks for the calling thread only, says each answer plainly, and answers off on
 * a server without the service. Also `state_now` (issue 851), which reads the handoff's part 1 now.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, describe, expect, it } from "@effect/vitest";
import { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2ThreadShell } from "@t3tools/contracts/orchestrationV2";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerSettingsError } from "@t3tools/contracts/settings";
import type { WaitListResult } from "@t3tools/contracts/waitFor";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as McpSchema from "effect/ai/McpSchema";
import * as McpServer from "effect/ai/McpServer";

import { HandoffService, type HandoffRequestAnswer } from "../../../fork/handoff/HandoffService.ts";
import { LaneStore } from "../../../fork/lanes/LaneStore.ts";
import {
  make as makeStateSources,
  OrchestratorStateSources,
} from "../../../fork/orchestratorStateSources.ts";
import * as ProjectStore from "../../../orchestration-v2/ProjectStore.ts";
import * as ThreadManagement from "../../../orchestration-v2/ThreadManagementService.ts";
import * as PeerForwarding from "../../../peer/PeerForwarding.ts";
import * as RemoteDelegation from "../../../peer/RemoteDelegation.ts";
import { Playtest } from "../../../playtest/PlaytestLayer.ts";
import * as ProcessRunner from "../../../processRunner.ts";
import { ProjectService } from "../../../project/ProjectService.ts";
import * as ProviderRegistry from "../../../provider/ProviderRegistry.ts";
import { ServerSettingsService } from "../../../serverSettings.ts";
import { ScheduledTaskService } from "../../../scheduledTasks/ScheduledTaskService.ts";
import { Waits } from "../../../waits/WaitWorker.ts";
import * as ForkToolsTestkit from "./forkTools.testkit.ts";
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

/** What `state_now` reads: the caller's shell and tasks, its waits list and scheduled tasks. */
interface ThreadState {
  readonly pullRequests?: OrchestrationV2ThreadShell["pullRequests"];
  readonly subagents?: ReadonlyArray<unknown>;
  readonly waits?: WaitListResult;
  readonly scheduled?: Layer.Layer<ScheduledTaskService>;
  /** Its settings come from a test settings layer, which may fail as the real one does. */
  readonly sources?: Layer.Layer<OrchestratorStateSources, ServerSettingsError>;
}

/** The fork's tools as the server registers them; `handoff` is the service behind them, if any. */
const toolsLayer = (
  handoff: Layer.Layer<never> | Layer.Layer<HandoffService>,
  state: ThreadState = {},
) =>
  ForkToolsTestkit.layer.pipe(
    Layer.provideMerge(
      Layer.mergeAll(
        ServerSettingsService.layerTest({}),
        Layer.mock(ThreadManagement.ThreadManagementService)({
          getThreadShell: (threadId) =>
            Effect.sync(() => ({
              ...McpToolAccessTestkit.liveThreadShell(threadId),
              ...(state.pullRequests === undefined ? {} : { pullRequests: state.pullRequests }),
            })),
          getThreadRecords: (threadId, fields) =>
            Effect.sync(() => {
              expect([threadId, fields]).toEqual([THREAD, ["subagents"]]);
              return { subagents: state.subagents ?? [] } as never;
            }),
        }),
        Layer.mock(Waits)({
          list: (input) =>
            Effect.sync(() => {
              expect(input).toEqual({
                threadId: THREAD,
                projectId: McpToolAccessTestkit.liveThreadShell(THREAD).projectId,
                scope: "thread",
              });
              return state.waits ?? { enabled: true, waits: [], checks: [] };
            }),
        }),
        state.scheduled ?? Layer.empty,
        state.sources ?? Layer.empty,
        // The other fork tools' services; these tests never call them.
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

const call = (
  scope: McpInvocationContext.McpInvocationScope = scopeOf(),
  name: "handoff_now" | "state_now" = "handoff_now",
) =>
  Effect.gen(function* () {
    const server = yield* McpServer.McpServer;
    return yield* server
      .callTool({ name, arguments: {} })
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

describe("state_now tool", () => {
  const stateOf = (state: ThreadState) =>
    call(scopeOf(), "state_now").pipe(
      Effect.map((result) => {
        assert.notStrictEqual(result.isError, true, JSON.stringify(result.content));
        return (result.structuredContent as { readonly state: string }).state;
      }),
      Effect.provide(toolsLayer(Layer.empty, state)),
    );

  it.effect("lists the calling thread's open child, wait, watched PR and unwatched PR", () =>
    Effect.gen(function* () {
      const state = yield* stateOf({
        subagents: [
          {
            id: "task-1",
            threadId: THREAD,
            origin: "app_owned",
            status: "running",
            title: "Build the thing",
            prompt: "Build the thing in full",
            childThreadId: "child-thread",
          },
        ],
        waits: {
          enabled: true,
          waits: [{ waitId: "wait-1", kind: "pr", target: "#7", state: "waiting" }],
        } as unknown as WaitListResult,
        pullRequests: [
          { number: 7, url: "https://example.test/pull/7", watch: { failedChecks: [] } },
          { number: 9, url: "https://example.test/pull/9" },
        ] as unknown as OrchestrationV2ThreadShell["pullRequests"],
        scheduled: Layer.mock(ScheduledTaskService)({
          list: () => Effect.succeed({ tasks: [] } as never),
        }),
      });
      expect(state).toBe(
        [
          "Open child tasks (their results arrive here as messages):",
          "- Build the thing (task task-1, thread child-thread, running)",
          "Open waits (their wakes arrive here):",
          "- wait-1: pr #7 (waiting)",
          "Scheduled tasks for this thread: none.",
          "Watched PRs (their wakes arrive here):",
          "- #7 https://example.test/pull/7: checks pending",
          "Linked PRs not watched (no wake comes here for them):",
          "- #9 https://example.test/pull/9",
        ].join("\n"),
      );
    }),
  );

  /** `orchestratorState.sources` run for real in the system's temporary folder, 1 s each. */
  const sources = (list: ReadonlyArray<{ readonly name: string; readonly script: string }>) =>
    Layer.effect(OrchestratorStateSources, makeStateSources({ timeoutSeconds: 1 })).pipe(
      Layer.provide(
        Layer.mergeAll(
          ServerSettingsService.layerTest({
            orchestratorState: {
              sources: list.map(({ name, script }) => ({
                name,
                command: [process.execPath, "-e", script],
              })),
            },
          }),
          Layer.mock(ProjectStore.ProjectStoreV2)({
            get: () =>
              Effect.succeedSome({
                workspaceRoot: process.cwd(),
              } as unknown as ProjectStore.ProjectRow),
          }),
          ProcessRunner.layer.pipe(Layer.provideMerge(NodeServices.layer)),
        ),
      ),
    );
  const NOTHING = [
    "Open child tasks: none.",
    "Open waits: none.",
    "Scheduled tasks: unread; check list_scheduled_tasks before setting one.",
    "Watched PRs: none.",
    "Linked PRs not watched: none.",
  ];

  it.live("adds each state source's output under its name, with the thread's id", () =>
    Effect.gen(function* () {
      const state = yield* stateOf({
        sources: sources([
          {
            name: "Slot filler",
            script: `console.log("queued w1: waits: CI on #7\\nfor " + process.env.T3CODE_THREAD_ID)`,
          },
        ]),
      });
      expect(state).toBe(
        [...NOTHING, "Slot filler:", "queued w1: waits: CI on #7", `for ${THREAD}`].join("\n"),
      );
    }),
  );

  it.live("a failing or slow source is a failed line, and the others still show", () =>
    Effect.gen(function* () {
      const state = yield* stateOf({
        sources: sources([
          { name: "broken", script: "process.exit(3)" },
          { name: "slow", script: "setTimeout(() => console.log('late'), 30000)" },
          { name: "fine", script: "console.log('ok')" },
        ]),
      });
      expect(state).toBe(
        [
          ...NOTHING,
          "broken: failed (exit code 3).",
          "slow: failed (timed out after 1s).",
          "fine:",
          "ok",
        ].join("\n"),
      );
    }),
  );

  it.effect(
    "says none for an empty list, off for waits switched off, unread where it cannot read",
    () =>
      Effect.gen(function* () {
        const state = yield* stateOf({ waits: { enabled: false, waits: [], checks: [] } });
        expect(state).toBe(
          [
            "Open child tasks: none.",
            "Open waits: off on this server (wait_for is not available).",
            "Scheduled tasks: unread; check list_scheduled_tasks before setting one.",
            "Watched PRs: none.",
            "Linked PRs not watched: none.",
          ].join("\n"),
        );
      }),
  );
});
