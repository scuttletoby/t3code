import { expect, it } from "@effect/vitest";
import { EnvironmentId, RunId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { type OrchestrationV2ThreadShell } from "@t3tools/contracts/orchestrationV2";
import { OrchestratorMcpFailure } from "@t3tools/contracts/orchestratorMcp";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as Layer from "effect/Layer";
import * as Schema from "effect/Schema";
import * as TestClock from "effect/testing/TestClock";
import * as McpSchema from "effect/ai/McpSchema";
import * as McpServer from "effect/ai/McpServer";
import * as Tool from "effect/ai/Tool";
import * as Toolkit from "effect/ai/Toolkit";

import * as McpHttpServer from "../mcp/McpHttpServer.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as McpToolAccess from "../mcp/McpToolAccess.ts";
import { liveThreadShell } from "../mcp/McpToolAccess.testkit.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as FillerParentRun from "./fillerParentRun.ts";

const threadId = ThreadId.make("thread:woken");
const otherThreadId = ThreadId.make("thread:other");
const runId = RunId.make("run:wake");

const queued = (): OrchestrationV2ThreadShell => ({
  ...liveThreadShell(threadId, { activeRunId: null }),
  latestRunId: runId,
  status: "queued",
});
const started = (): OrchestrationV2ThreadShell => ({
  ...liveThreadShell(threadId, { activeRunId: runId }),
  latestRunId: runId,
  status: "starting",
});
// The thread started moving to another machine while its run waited: the run starts nothing here.
const queuedMoving = (): OrchestrationV2ThreadShell => ({
  ...queued(),
  handoff: {
    state: "pending",
    handoffId: "handoff:1",
    environmentId: EnvironmentId.make("environment:other"),
    label: "other",
  },
});
// The owner lowered the thread's mode while its run waited.
const startedLowered = (): OrchestrationV2ThreadShell => ({
  ...liveThreadShell(threadId, { activeRunId: runId, runtimeMode: "approval-required" }),
  latestRunId: runId,
  status: "starting",
});

const scope = (providerInstanceId: string): McpInvocationContext.McpInvocationScope => ({
  environmentId: EnvironmentId.make("environment"),
  requestNamespace: `provider:${threadId}`,
  thread: {
    threadId,
    providerSessionId: `provider:${threadId}`,
    providerInstanceId: ProviderInstanceId.make(providerInstanceId),
  },
  client: undefined,
  capabilities: new Set(["orchestration"]),
  issuedAt: 0,
});

const probe = {
  success: Schema.Struct({ ran: Schema.String }),
  failure: OrchestratorMcpFailure,
  failureMode: "return" as const,
  dependencies: [
    McpInvocationContext.McpInvocationContext,
    ThreadManagement.ThreadManagementService,
  ],
};
const ProbeToolkit = Toolkit.make(
  Tool.make("acts_as_caller", probe).annotate(
    McpSchema.EnabledWhen,
    McpInvocationContext.hiddenFromOutsideClients,
  ),
  Tool.make("writes", probe),
  Tool.make("writes_threads", probe),
);
const ran = Effect.succeed({ ran: "ran" });

/** Each read answers the next value of its list; the last one repeats. */
const server = (
  captures: ReadonlyArray<boolean>,
  shells: ReadonlyArray<() => OrchestrationV2ThreadShell>,
  captureAt = { read: 0 },
) => {
  const next = <A>(values: ReadonlyArray<A>, at: { read: number }) =>
    values[Math.min(at.read++, values.length - 1)]!;
  const shellAt = { read: 0 };
  return McpHttpServer.toolkitRegistration(
    ProbeToolkit,
    McpToolAccess.toLayer(ProbeToolkit, {
      acts_as_caller: McpToolAccess.actsAsCaller(() => ran),
      writes: McpToolAccess.writes(() => ran),
      writes_threads: McpToolAccess.writesThreads(
        () => [otherThreadId],
        () => ran,
      ),
    }),
  ).pipe(
    Layer.provideMerge(McpHttpServer.layerInProcessMcpServer),
    Layer.provideMerge(
      Layer.mock(ThreadManagement.ThreadManagementService)({
        getThreadShell: (id) =>
          Effect.sync(() => (id === threadId ? next(shells, shellAt)() : liveThreadShell(id))),
        hasUnsettledCheckpointCapture: () => Effect.sync(() => next(captures, captureAt)),
      }),
    ),
  );
};

const decodeOutcome = Schema.decodeUnknownEffect(
  Schema.fromJsonString(
    Schema.Union([Schema.Struct({ ran: Schema.String }), Schema.Struct({ code: Schema.String })]),
  ),
);

/** Starts a call of `tool` on its own fiber. */
const startCall = (tool: string, caller: McpInvocationContext.McpInvocationScope) =>
  McpServer.McpServer.pipe(
    Effect.flatMap((mcp) => mcp.callTool({ name: tool, arguments: {} })),
    Effect.flatMap(({ content }) =>
      decodeOutcome(content.map((part) => (part.type === "text" ? part.text : "")).join("")),
    ),
    Effect.map((outcome) => ("code" in outcome ? outcome.code : outcome.ran)),
    Effect.provideService(McpInvocationContext.McpInvocationContext, caller),
    Effect.provideService(
      McpSchema.McpServerClient,
      McpSchema.McpServerClient.of({
        clientId: 1,
        protocolVersion: "2025-06-18",
        clientCapabilities: {},
        clientInfo: { name: "mcp-test", version: "1" },
        initializePayload: {
          protocolVersion: "2025-06-18",
          capabilities: {},
          clientInfo: { name: "mcp-test", version: "1" },
        },
        getClient: Effect.die("unused"),
      }),
    ),
    Effect.forkChild,
  );

/** Calls `tool`, letting the test clock run on while the call waits. */
const call = (tool: string, caller: McpInvocationContext.McpInvocationScope) =>
  Effect.gen(function* () {
    const fiber = yield* startCall(tool, caller);
    yield* TestClock.adjust("10 seconds");
    return yield* Fiber.join(fiber);
  });

it.effect.each([
  // The wake turn (or a background agent) calls while the last run's capture holds its run queued.
  [
    "a call waits for its queued run",
    "acts_as_caller",
    [true, true, false],
    [queued, started],
    "ran",
  ],
  ["a write waits for its queued run", "writes", [true, false], [queued, started], "ran"],
  // The start comes a while after the capture (a busy server): still no clock ends the wait.
  [
    "a run that starts late is waited for",
    "acts_as_caller",
    [false],
    [queued, queued, queued, queued, queued, queued, queued, queued, started],
    "ran",
  ],
  // The caller is loaded again after the wait: its limits are the thread's mode now.
  [
    "the limits are read after the wait",
    "writes_threads",
    [true, false],
    [queued, startedLowered],
    "runtime_mode_escalation_denied",
  ],
  // A queue that will not start here (the thread is moving away): refused as before, not held.
  [
    "a moving thread is refused",
    "acts_as_caller",
    [false],
    [queued, queuedMoving],
    "parent_not_active",
  ],
] as const)("%s (%s)", ([, tool, captures, shells, expected]) =>
  call(tool, scope("codex")).pipe(
    Effect.map((outcome) => expect(outcome).toBe(expected)),
    Effect.provide(server(captures, shells)),
  ),
);

// No clock ends the wait, so a call its client stops must stop reading: it never runs later.
it.effect("a stopped call stops waiting", () => {
  const captureAt = { read: 0 };
  return Effect.gen(function* () {
    const fiber = yield* startCall("acts_as_caller", scope("codex"));
    yield* TestClock.adjust("2 seconds");
    yield* Fiber.interrupt(fiber);
    const readsWhenStopped = captureAt.read;
    yield* TestClock.adjust("5 minutes");
    expect(readsWhenStopped).toBeGreaterThan(0);
    expect(captureAt.read).toBe(readsWhenStopped);
  }).pipe(Effect.provide(server([true], [queued], captureAt)));
});

// The slot filler's start is no turn of the parent: a queue that waits for minutes (a busy thread,
// a usage limit) must not hold it. It is refused at once, and the filler wakes the parent itself.
it.effect("a slot filler start does not wait for the parent's queued run", () => {
  const captureAt = { read: 0 };
  return call("acts_as_caller", scope("codex")).pipe(
    Effect.provideService(FillerParentRun.FillerStart, true),
    Effect.map((outcome) => {
      expect(outcome).toBe("parent_not_active");
      expect(captureAt.read).toBe(0);
    }),
    Effect.provide(server([false], [queued, started], captureAt)),
  );
});
