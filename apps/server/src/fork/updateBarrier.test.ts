import { describe, expect, it } from "@effect/vitest";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeHttpServer from "@effect/platform-node/NodeHttpServer";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Context from "effect/Context";
import * as DateTime from "effect/DateTime";
import * as Base64Url from "effect/encoding/Base64Url";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Ref from "effect/Ref";
import * as Stream from "effect/Stream";
import * as SubscriptionRef from "effect/SubscriptionRef";
import * as TestClock from "effect/testing/TestClock";
import { HttpClient, HttpClientRequest, HttpRouter } from "effect/http";

import type { HookInput } from "@anthropic-ai/claude-agent-sdk";
import { NodeId, ThreadId, TurnItemId, type UpdatePause } from "@t3tools/contracts";

import type {
  BuiltProviderEvents,
  ProviderEventBuilder,
} from "../../testkit/story/ProviderEvents.ts";
import { Provider, Story, Thread } from "../../testkit/story/Story.ts";
import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as ServerConfig from "../config.ts";
import {
  makeWorkAdmissionGate,
  memoryUpdateHoldStore,
  WORK_ADMISSION_CONSUMERS,
  WorkAdmission,
} from "../workAdmission.ts";
import {
  layerRoute,
  layerSafePoint,
  makeUpdateBarrier,
  pauseRuns,
  UPDATE_STOP_WINDOW_MS,
  UPDATE_BARRIER_ENDED_PATH,
  UPDATE_BARRIER_LIFT_PATH,
  UPDATE_BARRIER_PATH,
  UPDATE_BARRIER_RAISE_PATH,
  UPDATE_BARRIER_TOKEN_SECRET,
  UpdateBarrierService,
  whyNotPaused,
} from "./updateBarrier.ts";
import { cleanPauseHook, heldAtUpdateBarrier } from "./cleanPauseGate.ts";
import { beginCodexLoad, safePointCall } from "./codexSafePoint.ts";

const at = (iso: string) => DateTime.makeUnsafe(iso);
const run = (id: string, status: string) => ({
  id,
  status,
  providerThreadId: "pt-1",
  requestedAt: at("2026-12-22T10:00:00Z"),
  startedAt: null,
});
/** The run's provider session, on `driver`; Claude's has its safe point. */
const session = (driver: string, nativeId = "native-1") => ({
  id: "pt-1",
  driver,
  nativeThreadRef: { driver, nativeId, strength: "strong" },
});
const item = (fields: Record<string, unknown>) => ({
  id: "item-1",
  type: "command_execution",
  status: "running",
  title: "npm run build",
  runId: "run-1",
  nativeItemRef: null,
  input: "npm run build",
  startedAt: at("2026-12-22T10:01:00Z"),
  ...fields,
});
const projection = (fields: Record<string, ReadonlyArray<unknown>> = {}) =>
  ({
    thread: { id: "thread-a", title: "Build thread", activeProviderThreadId: null },
    runs: [run("run-1", "running")],
    runtimeRequests: [],
    providerThreads: [session("claudeAgent")],
    turnItems: [],
    ...fields,
  }) as never;

/** A gate after a startup that started what the last update held, every consumer on it. */
const startedGate = Effect.gen(function* () {
  const gate = yield* makeWorkAdmissionGate({ marker: yield* memoryUpdateHoldStore });
  for (const consumer of WORK_ADMISSION_CONSUMERS) yield* gate.register(consumer);
  yield* gate.finishHeldWork;
  return gate;
});

const noEvents = { latestSequence: () => Effect.succeed(0), stream: () => Stream.never } as never;

const fakeProjections = (threads: Ref.Ref<Record<string, never>>) =>
  ({
    getRecoveryThreadIds: () => Ref.get(threads).pipe(Effect.map(Object.keys)),
    getRuntimeRecoveryProjection: (threadId: string) =>
      Ref.get(threads).pipe(Effect.map((current) => current[threadId]!)),
  }) as never;

/** The outbox's restart continuations by source run id, with their status. */
const fakeOutbox = (continuations: Record<string, string> = {}) =>
  ({
    get: (effectId: string) => {
      const status = continuations[effectId.replace("effect:restart-continuation:", "")];
      return Effect.succeed(status === undefined ? Option.none() : Option.some({ status }));
    },
  }) as never;

// A native command has its own tool node under the runless child root.
function nativeCommand(parent: ThreadId, child: ThreadId, leftover: boolean): ProviderEventBuilder {
  const started = Provider.nativeChild(parent, {
    child,
    status: leftover ? "completed" : "running",
    nativeTaskId: "worker",
  });
  return {
    ...started,
    build: Effect.fn("nativeCommand")(function* (
      ...args: Parameters<ProviderEventBuilder["build"]>
    ) {
      const [turn, ctx] = args;
      const { events } = yield* started.build(turn, ctx);
      const root = events.find((event) => event.type === "node.updated")!.node;
      const nodeId = NodeId.make("node:build");
      const id = TurnItemId.make("item:build");
      return {
        events: [
          ...events,
          {
            type: "node.updated",
            driver: turn.driver,
            node: {
              ...root,
              id: nodeId,
              parentNodeId: root.id,
              kind: "tool_call",
              status: "running",
              completedAt: null,
            },
          },
          {
            type: "turn_item.updated",
            driver: turn.driver,
            turnItem: {
              id,
              threadId: child,
              nodeId,
              runId: null,
              providerThreadId: null,
              providerTurnId: null,
              nativeItemRef: null,
              parentItemId: null,
              ordinal: 1,
              type: "command_execution",
              status: "running",
              input: "npm run build",
              title: null,
              startedAt: root.startedAt,
              updatedAt: yield* DateTime.now,
              completedAt: null,
            },
          },
        ],
        ingested: (event) => event.type === "turn-item.updated" && event.payload.id === id,
      } satisfies BuiltProviderEvents;
    }),
  };
}

describe("whyNotPaused", () => {
  it.effect.each(["stop", "completion", "restart"] as const)(
    "releases a native child's unfinished command on %s",
    (end) => {
      const story = Story.make({
        name: "native-command",
        providers: { claudeAgent: { driver: "claudeAgent" } },
      });
      const parent = Thread.ref("parent");
      const child = Thread.ref("child");
      return story(
        Story.runningTurn(parent, "start a build"),
        Story.emit(nativeCommand(parent, child, end === "restart")),
        Story.projection(child, (p) => {
          expect(whyNotPaused(p)?.why).toContain("command execution");
        }),
        ...(end === "stop"
          ? [
              Story.when(Thread.stopSubagent(parent, child)),
              Story.call(Provider.stopSubagent, { threadId: parent, nativeTaskId: "worker" }),
              Story.succeed(Provider.stopSubagent, {
                status: "cancelled",
                completedAt: at("2026-12-22T10:02:00Z"),
                result: "Stopped",
              }),
            ]
          : end === "completion"
            ? [
                Story.emit(
                  Provider.nativeChild(parent, {
                    child,
                    status: "completed",
                    nativeTaskId: "worker",
                  }),
                ),
              ]
            : [
                Story.emit(Provider.turnCompleted(parent)),
                Story.reconcile("startup"),
                Story.reconcile("startup"),
              ]),
        Story.projection(child, (p) => {
          expect(whyNotPaused(p)).toBeNull();
          const status = end === "completion" ? "failed" : "cancelled";
          expect(p.turnItems.find((i) => i.id === "item:build")?.status).toBe(status);
          expect(p.nodes.find((n) => n.kind === "tool_call")?.status).toBe(status);
        }),
      );
    },
  );

  it("cuts own session work, not a delegated child, a wait or model output", () => {
    // Between model outputs: the restart continues the turn in its session.
    expect(whyNotPaused(projection())).toBeNull();
    const childOf = item({ type: "subagent", origin: "app_owned", subagentId: "task-1" });
    const wait = item({
      type: "dynamic_tool",
      toolName: "mcp__t3-code__t3_thread_wait",
      input: {},
    });
    expect(whyNotPaused(projection({ turnItems: [childOf, wait] }))).toBeNull();
    // An approval is asked again after the restart, and its call has not started. Another call has.
    const asks = projection({
      runtimeRequests: [
        {
          status: "pending",
          createdAt: at("2026-12-22T10:02:00Z"),
          nativeRequestRef: { nativeId: "call-1" },
        },
      ],
      turnItems: [item({ nativeItemRef: { nativeId: "call-1" } })],
    });
    expect(whyNotPaused(asks)).toBeNull();
    const both = { ...(asks as object), turnItems: [item({ nativeItemRef: { nativeId: "x" } })] };
    expect(whyNotPaused(both as never)?.why).toBe("tool call running: npm run build");
    // A machine drain holds no answer, so there the request still counts.
    expect(whyNotPaused(asks, new Set(), () => true, true)).toEqual({
      why: "waiting for an approval or answer",
      since: "2026-12-22T10:02:00.000Z",
    });
    expect(whyNotPaused(projection({ runs: [run("run-1", "starting")] }))?.why).toBe(
      "turn starting",
    );
    const ended = [run("run-1", "completed")];
    const native = item({ type: "subagent", origin: "provider_native", title: "Worker" });
    expect(whyNotPaused(projection({ runs: ended, turnItems: [native] }))?.why).toBe(
      "background work running: Worker",
    );
    expect(whyNotPaused(projection({ runs: ended, turnItems: [item({})] }))?.why).toBe(
      "background work running: npm run build",
    );
    // A build an older provider thread still runs after its turn ended.
    const roster = {
      id: "pt-old",
      pendingBackgroundTasks: [{ taskId: "bg-1", kind: "command", description: "vp run build" }],
    };
    expect(
      whyNotPaused(projection({ runs: [run("run-1", "completed")], providerThreads: [roster] })),
    ).toEqual({ why: "background work running: vp run build", since: null });
  });

  // A provider whose next tool call nothing holds (Antigravity) is paused only once its turn ends;
  // Codex is held only on a thread this server loaded with its hook (issue 886 B6).
  it.effect(
    "a turn with no safe-point hook pauses only when it ends; Codex only with its hook",
    () =>
      Effect.gen(function* () {
        expect(whyNotPaused(projection({ providerThreads: [session("antigravity")] }))).toEqual({
          why: "turn running: antigravity has no safe-point hook, so it pauses only when its turn ends",
          since: "2026-12-22T10:00:00.000Z",
        });
        expect(
          whyNotPaused(
            projection({
              runs: [run("run-1", "completed")],
              providerThreads: [session("antigravity")],
            }),
          ),
        ).toBeNull();
        // A run whose provider session T3 cannot find has no known hold either.
        expect(whyNotPaused(projection({ providerThreads: [] }))?.why).toContain(
          "its provider has no safe-point hook",
        );
        // Codex: only once its hook has reached T3, the proof Codex runs it.
        const codex = projection({ providerThreads: [session("codex")] });
        expect(whyNotPaused(codex)?.why).toContain("codex has no safe-point hook");
        const load = beginCodexLoad(ThreadId.make("thread-a"), Symbol());
        load.nativeId = "native-1";
        yield* safePointCall(Effect.succeed(ThreadId.make("thread-a")), load.loadId);
        expect(whyNotPaused(codex)).toBeNull();
        const replacement = projection({ providerThreads: [session("codex", "native-2")] });
        expect(whyNotPaused(replacement)?.why).toContain("codex has no safe-point hook");
      }),
  );
});

describe("update barrier service", () => {
  it.effect("rechecks terminals before stopping and follows them after a timeout", () =>
    Effect.gen(function* () {
      const gate = yield* startedGate;
      const commands = yield* SubscriptionRef.make(
        new Map<string, { threadId: string; since: DateTime.Utc }>(),
      );
      const barrier = makeUpdateBarrier({
        gate,
        commands,
        projections: fakeProjections(
          yield* Ref.make<Record<string, never>>({
            "thread-a": projection({ runs: [] }),
          }),
        ),
        outbox: fakeOutbox(),
        events: noEvents,
      });
      const update = { by: "golive", targetVersion: "2" };
      yield* barrier.raise(update);
      expect((yield* barrier.status).paused).toBe(true);
      const running = new Map([["terminal", { threadId: "thread-a", since: yield* DateTime.now }]]);
      yield* SubscriptionRef.set(commands, running);
      expect(yield* barrier.terminalCommands).toBe(1);
      expect(yield* barrier.status).toMatchObject({
        paused: false,
        notPaused: [{ threadId: "thread-a", why: "terminal command running" }],
      });
      yield* barrier.lift;
      const result = yield* pauseRuns(barrier, { ...update, waitMs: 0 });
      if (result.paused || !result.busy) throw new Error("expected a timeout");
      expect(yield* gate.isHeld).toBe(false);
      const retry = yield* Effect.forkChild(barrier.whenEnded(result.busy));
      yield* TestClock.adjust("1 second");
      expect(retry.pollUnsafe()).toBeUndefined();
      // A new command on that thread must block the next stop, without extending this wait.
      yield* SubscriptionRef.set(
        commands,
        new Map([["new", { threadId: "thread-a", since: yield* DateTime.now }]]),
      );
      yield* Fiber.join(retry);
      yield* barrier.raise(update);
      expect((yield* barrier.status).paused).toBe(false);
      yield* SubscriptionRef.set(commands, new Map());
      expect(yield* barrier.terminalCommands).toBe(0);
      expect((yield* barrier.status).paused).toBe(true);
    }),
  );

  it.effect("names a running tool call, reads paused once it ends, and only while raised", () =>
    Effect.gen(function* () {
      const gate = yield* startedGate;
      const threads = yield* Ref.make<Record<string, never>>({
        "thread-a": projection({ turnItems: [item({})] }),
      });
      const barrier = makeUpdateBarrier({
        gate,
        projections: fakeProjections(threads),
        outbox: fakeOutbox(),
        events: noEvents,
      });
      expect(yield* barrier.raise({ by: "golive", targetVersion: "2" })).toMatchObject({
        state: "raised",
        alreadyRaised: false,
      });
      expect(yield* barrier.status).toMatchObject({
        raised: true,
        paused: false,
        notPaused: [
          {
            threadId: "thread-a",
            title: "Build thread",
            why: "tool call running: npm run build",
            since: "2026-12-22T10:01:00.000Z",
          },
        ],
      });
      yield* Ref.set(threads, {
        "thread-a": projection({ turnItems: [item({ status: "completed" })] }),
      });
      expect(yield* barrier.status).toMatchObject({ paused: true, notPaused: [] });
      // Lifted without a stop: the run it saw live is still running.
      expect(yield* barrier.lift).toEqual({
        state: "lifted",
        heldRuns: [],
        runs: [{ threadId: "thread-a", runId: "run-1", outcome: "running" }],
      });
      expect(yield* barrier.status).toMatchObject({ raised: false, paused: false });
      expect(yield* barrier.lift).toEqual({ state: "none" });
    }),
  );

  it.effect("a Claude call held before it starts reads paused and runs after the lift", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const gate = yield* startedGate;
        const native = (nativeId: string) => ({
          driver: "claudeAgent",
          nativeId,
          strength: "strong",
        });
        const threads = yield* Ref.make<Record<string, never>>({
          "thread-a": projection({
            turnItems: [
              item({ nativeItemRef: native("toolu_main"), title: "Bash" }),
              // A Claude sub-agent: its item carries its agent id.
              item({
                id: "item-2",
                type: "subagent",
                origin: "provider_native",
                nativeItemRef: native("agent-1"),
                title: "Explore",
              }),
            ],
          }),
        });
        const barrier = makeUpdateBarrier({
          gate,
          projections: fakeProjections(threads),
          outbox: fakeOutbox(),
          events: noEvents,
        });
        const reached: Array<() => void> = [];
        // The route's own registration, on a gate that says when a call reaches its wait.
        yield* Layer.build(layerSafePoint).pipe(
          Effect.provideService(WorkAdmission, {
            ...gate,
            waitForBarrierLift: Effect.sync(() => reached.shift()?.()).pipe(
              Effect.andThen(gate.waitForBarrierLift),
            ),
          }),
        );
        const ask = (id: string, agentId?: string) =>
          Effect.gen(function* () {
            const waiting = new Promise<void>((resolve) => reached.push(resolve));
            const call = yield* Effect.forkChild(
              Effect.promise(() =>
                cleanPauseHook(ThreadId.make("thread-a")).hooks[0]!(
                  {
                    hook_event_name: "PreToolUse",
                    tool_name: "Bash",
                    tool_input: {},
                    tool_use_id: id,
                    ...(agentId === undefined ? {} : { agent_id: agentId }),
                  } as unknown as HookInput,
                  id,
                  { signal: new AbortController().signal },
                ),
              ),
            );
            yield* Effect.promise(() => waiting);
            return call;
          });
        yield* barrier.raise({ by: "golive", targetVersion: "2" });
        expect((yield* barrier.status).notPaused[0]?.why).toBe("tool call running: Bash (+1 more)");
        const main = yield* ask("toolu_main");
        const sub = yield* ask("toolu_sub", "agent-1");
        expect(main.pollUnsafe()).toBeUndefined();
        expect(yield* barrier.status).toMatchObject({ paused: true, notPaused: [] });
        // The supervisor reads no progress sample for it, so it never reads silent.
        expect([...heldAtUpdateBarrier().threadIds]).toEqual(["thread-a"]);
        // Once the parent finishes there is no restart continuation. Let the worker drain.
        yield* Ref.set(threads, {
          "thread-a": projection({
            runs: [run("run-1", "completed")],
            turnItems: [
              item({
                type: "subagent",
                origin: "provider_native",
                nativeItemRef: native("agent-1"),
                title: "Explore",
              }),
            ],
          }),
        });
        expect((yield* barrier.status).notPaused[0]?.why).toBe("background work running: Explore");
        expect(yield* Fiber.join(sub)).toEqual({});
        expect(yield* gate.isHeld).toBe(true);
        expect((yield* barrier.lift).state).toBe("lifted");
        expect(yield* Fiber.join(main)).toEqual({});
        expect(heldAtUpdateBarrier().threadIds.size).toBe(0);
      }),
    ),
  );

  // Does a Codex call wait in its hook while the barrier is up, read as paused, its thread held for
  // the supervisor, and go on at the lift (issue 886 B6)?
  it.effect("a Codex call held in its hook reads paused and goes on after the lift", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const gate = yield* startedGate;
        const threads = yield* Ref.make<Record<string, never>>({
          "thread-c": projection({
            thread: { id: "thread-c", title: "Codex thread" } as never,
            providerThreads: [session("codex")],
          } as never),
        });
        const barrier = makeUpdateBarrier({
          gate,
          projections: fakeProjections(threads),
          outbox: fakeOutbox(),
          events: noEvents,
        });
        let reached: (() => void) | undefined;
        yield* Layer.build(layerSafePoint).pipe(
          Effect.provideService(WorkAdmission, {
            ...gate,
            waitForBarrierLift: Effect.sync(() => reached?.()).pipe(
              Effect.andThen(gate.waitForBarrierLift),
            ),
          }),
        );
        yield* barrier.raise({ by: "golive", targetVersion: "2" });
        // Not proven yet: its turn could start a call nothing holds.
        expect((yield* barrier.status).notPaused[0]?.why).toContain("codex has no safe-point hook");
        const waiting = new Promise<void>((resolve) => (reached = resolve));
        const load = beginCodexLoad(ThreadId.make("thread-c"), Symbol());
        load.nativeId = "native-1";
        const hook = yield* Effect.forkChild(
          safePointCall(Effect.succeed(ThreadId.make("thread-c")), load.loadId),
        );
        yield* Effect.promise(() => waiting);
        expect(hook.pollUnsafe()).toBeUndefined();
        expect(yield* barrier.status).toMatchObject({ paused: true, notPaused: [] });
        expect([...heldAtUpdateBarrier().threadIds]).toEqual(["thread-c"]);
        expect((yield* barrier.lift).state).toBe("lifted");
        expect(yield* Fiber.join(hook)).toEqual({});
        expect(heldAtUpdateBarrier().threadIds.size).toBe(0);
        // No barrier: the hook answers at once.
        expect(
          yield* safePointCall(Effect.succeed(ThreadId.make("thread-c")), load.loadId),
        ).toEqual({});
      }),
    ),
  );

  it.effect("the lift's resume check says what became of each run seen live, after a restart", () =>
    Effect.gen(function* () {
      const marker = yield* memoryUpdateHoldStore;
      const gate = yield* makeWorkAdmissionGate({ marker });
      for (const consumer of WORK_ADMISSION_CONSUMERS) yield* gate.register(consumer);
      yield* gate.finishHeldWork;
      const live = (id: string) => projection({ runs: [run(id, "running")] });
      const threads = yield* Ref.make<Record<string, never>>({
        "thread-a": live("run-a"),
        "thread-b": live("run-b"),
        "thread-c": live("run-c"),
        "thread-d": live("run-d"),
      });
      const before = makeUpdateBarrier({
        gate,
        projections: fakeProjections(threads),
        outbox: fakeOutbox(),
        events: noEvents,
      });
      yield* before.raise({ by: "golive", targetVersion: "2" });
      expect(yield* before.status).toMatchObject({ paused: true });
      // The stop and the restart: the new process boots behind the barrier the marker holds.
      const restarted = yield* makeWorkAdmissionGate({ marker });
      yield* restarted.heldForUpdate;
      yield* Ref.set(threads, {
        "thread-a": projection({ runs: [run("run-a", "interrupted")] }),
        "thread-b": projection({ runs: [run("run-b", "interrupted")] }),
        "thread-c": projection({ runs: [run("run-c", "completed")] }),
        "thread-d": projection({ runs: [run("run-d", "interrupted")] }),
      });
      const after = makeUpdateBarrier({
        gate: restarted,
        projections: fakeProjections(threads),
        outbox: fakeOutbox({ "run-a": "pending", "run-d": "cancelled" }),
        events: noEvents,
      });
      expect(yield* after.status).toMatchObject({ raised: true, paused: true });
      const lifted = yield* after.lift;
      expect(lifted).toMatchObject({
        state: "lifted",
        runs: [
          { runId: "run-a", outcome: "continues" },
          { runId: "run-b", outcome: "not-continued" },
          { runId: "run-c", outcome: "ended" },
          { runId: "run-d", outcome: "not-continued", why: "its restart continuation cancelled" },
        ],
      });
      // Startup has not started what the update held yet: the marker keeps that, not the barrier.
      expect(yield* marker.current).not.toHaveProperty("barrier");
    }),
  );

  it.effect("is not paused while work the gate let in before it closed still starts", () =>
    Effect.gen(function* () {
      const gate = yield* startedGate;
      const barrier = makeUpdateBarrier({
        gate,
        // A message sent while the barrier is up: its turn cannot begin, so once the gate is idle
        // it is no reason to wait.
        projections: fakeProjections(
          yield* Ref.make<Record<string, never>>({
            "thread-a": projection({ runs: [run("run-1", "starting")] }),
          }),
        ),
        outbox: fakeOutbox(),
        events: noEvents,
      });
      const starting = yield* Effect.forkChild(gate.admit(Effect.never));
      for (let i = 0; i < 20; i++) yield* Effect.yieldNow;
      yield* barrier.raise({ by: "golive", targetVersion: "2" });
      expect(yield* barrier.status).toMatchObject({
        paused: false,
        startingWork: 1,
        notPaused: [{ why: "turn starting" }],
      });
      yield* Fiber.interrupt(starting);
      expect(yield* barrier.status).toMatchObject({ paused: true, startingWork: 0 });
    }),
  );

  // What the app shows (issue 886 S14): pushed as it changes, and gone with the barrier.
  it.effect("shows a person what it waits for, and their Not now ends that pause once", () =>
    Effect.gen(function* () {
      const gate = yield* startedGate;
      const barrier = makeUpdateBarrier({
        gate,
        projections: fakeProjections(
          yield* Ref.make<Record<string, never>>({
            "thread-a": projection({ turnItems: [item({})] }),
          }),
        ),
        outbox: fakeOutbox(),
        events: noEvents,
      });
      const shown: Array<UpdatePause | null> = [];
      const viewer = yield* Effect.forkChild(
        Stream.runForEach(barrier.watchPause, (pause) => Effect.sync(() => shown.push(pause))),
      );
      yield* TestClock.adjust("1 minute");
      expect(shown).toEqual([null]);
      yield* barrier.raise({ by: "golive", targetVersion: "2" });
      yield* barrier.status;
      yield* TestClock.adjust("1 second");
      const raisedAt = (yield* gate.barrier)!.raisedAt;
      expect(shown.at(-1)).toEqual({
        raisedAt,
        phase: "pausing",
        waitingFor: [{ threadId: "thread-a", title: "Build thread" }],
      });
      // Two people press: one ends it, the other's press finds it over.
      const answers = yield* Effect.all([barrier.endPause(raisedAt), barrier.endPause(raisedAt)], {
        concurrency: 2,
      });
      expect(answers.map((answer) => answer.state).toSorted()).toEqual(["ended", "none"]);
      expect(yield* gate.isHeld).toBe(false);
      yield* TestClock.adjust("1 second");
      expect(shown.at(-1)).toBeNull();
      // Automatic updates wait an hour; one a person asks for does not, and an old press spares it.
      const again = { by: "golive", targetVersion: "2" };
      yield* TestClock.adjust("59 minutes");
      expect(yield* barrier.raise({ ...again, automatic: true })).toMatchObject({
        state: "refused",
        reason: expect.stringContaining("a person put automatic updates off until"),
      });
      expect(yield* barrier.raise(again)).toMatchObject({ state: "raised" });
      expect(yield* barrier.endPause(raisedAt)).toEqual({ state: "none" });
      yield* barrier.lift;
      yield* TestClock.adjust("1 minute");
      expect(yield* barrier.raise({ ...again, automatic: true })).toMatchObject({
        state: "raised",
      });
      yield* Fiber.interrupt(viewer);
    }),
  );

  it.effect(
    "is too late for Not now while T3 is about to stop or being checked, not for good",
    () =>
      Effect.gen(function* () {
        const gate = yield* startedGate;
        const raised = yield* gate.raiseBarrier({ by: "golive", targetVersion: "2" });
        const { raisedAt } = raised.barrier;
        const make = (bootedBehind?: { readonly raisedAt: string; readonly atMs: number }) =>
          Effect.map(Ref.make<Record<string, never>>({}), (threads) =>
            makeUpdateBarrier({
              gate,
              projections: fakeProjections(threads),
              outbox: fakeOutbox(),
              events: noEvents,
              bootedBehind,
            }),
          );
        const phase = (barrier: typeof UpdateBarrierService.Service) =>
          Stream.runHead(barrier.watchPause).pipe(
            Effect.map((pause) => Option.getOrNull(pause)?.phase),
          );
        const before = yield* make();
        expect(yield* phase(before)).toBe("pausing");
        expect((yield* before.status).paused).toBe(true);
        expect(yield* phase(before)).toBe("stopping");
        expect(yield* before.endPause(raisedAt)).toEqual({ state: "tooLate" });
        // The restart: the program that raised it checks the new T3, and its look changes nothing.
        const now = DateTime.toEpochMillis(yield* DateTime.now);
        const after = yield* make({ raisedAt, atMs: now });
        yield* after.status;
        expect(yield* phase(after)).toBe("finishing");
        expect(yield* after.endPause(raisedAt)).toEqual({ state: "tooLate" });
        // Whoever was to stop T3 died: people are not locked out until the barrier lifts itself.
        yield* TestClock.adjust(UPDATE_STOP_WINDOW_MS);
        expect(yield* phase(before)).toBe("pausing");
        expect(yield* before.endPause(raisedAt)).toMatchObject({ state: "ended" });
        expect(yield* gate.isHeld).toBe(false);
      }),
  );

  it.effect("refuses to raise on a gate some work does not go through", () =>
    Effect.gen(function* () {
      const gate = yield* makeWorkAdmissionGate();
      yield* gate.finishHeldWork;
      yield* gate.register("outbox");
      const barrier = makeUpdateBarrier({
        gate,
        projections: fakeProjections(yield* Ref.make<Record<string, never>>({})),
        outbox: fakeOutbox(),
        events: noEvents,
      });
      expect(yield* barrier.raise({ by: "golive", targetVersion: "2" })).toEqual({
        state: "refused",
        reason:
          "new work cannot be held: thread-launch, recovery, scheduler not using the work gate",
      });
      expect(yield* gate.isHeld).toBe(false);
    }),
  );
});

describe("update barrier route", () => {
  it.effect("answers only a local program with the home's 0600 token", () =>
    Effect.gen(function* () {
      const gate = yield* startedGate;
      const barrier = makeUpdateBarrier({
        gate,
        projections: fakeProjections(yield* Ref.make<Record<string, never>>({})),
        outbox: fakeOutbox(),
        events: noEvents,
      });
      const services = yield* Layer.build(
        HttpRouter.serve(layerRoute, { disableListenLog: true, disableLogger: true }).pipe(
          Layer.provideMerge(Layer.succeed(UpdateBarrierService, barrier)),
          Layer.provideMerge(
            ServerSecretStore.layer.pipe(Layer.provide(NodeCrypto.layerSecureRandom)),
          ),
          Layer.provideMerge(NodeHttpServer.layerTest),
        ),
      );
      const client = Context.get(services, HttpClient.HttpClient);
      const secrets = Context.get(services, ServerSecretStore.ServerSecretStore);
      const config = yield* ServerConfig.ServerConfig;
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const tokenFile = path.join(config.secretsDir, `${UPDATE_BARRIER_TOKEN_SECRET}.bin`);
      if ((yield* HostProcess.Platform) !== "win32") {
        expect((yield* fs.stat(tokenFile)).mode & 0o777).toBe(0o600);
      }
      const bytes = yield* secrets.getOrCreateRandom(UPDATE_BARRIER_TOKEN_SECRET, 32);
      const token = { authorization: `Bearer ${Base64Url.encode(bytes)}` };
      const send = (request: HttpClientRequest.HttpClientRequest) =>
        client
          .execute(request)
          .pipe(
            Effect.flatMap((response) =>
              response.text.pipe(Effect.map((text) => ({ status: response.status, text }))),
            ),
          );

      expect(yield* send(HttpClientRequest.get(UPDATE_BARRIER_PATH))).toMatchObject({
        status: 401,
      });
      expect(
        yield* send(
          HttpClientRequest.post(UPDATE_BARRIER_LIFT_PATH, {
            headers: { authorization: "Bearer AAAA" },
          }),
        ),
      ).toMatchObject({ status: 401 });
      // A browser page on this machine learns nothing.
      expect(
        yield* send(
          HttpClientRequest.get(UPDATE_BARRIER_PATH, {
            headers: { ...token, origin: "http://evil" },
          }),
        ),
      ).toEqual({ status: 404, text: "Not Found" });
      expect(
        (yield* send(
          HttpClientRequest.post(UPDATE_BARRIER_RAISE_PATH, { headers: token }).pipe(
            HttpClientRequest.bodyJsonUnsafe({ by: "" }),
          ),
        )).status,
      ).toBe(400);
      const raised = yield* send(
        HttpClientRequest.post(UPDATE_BARRIER_RAISE_PATH, { headers: token }).pipe(
          HttpClientRequest.bodyJsonUnsafe({ by: "golive", targetVersion: "2" }),
        ),
      );
      expect(raised.status).toBe(200);
      expect(JSON.parse(raised.text)).toMatchObject({ state: "raised", alreadyRaised: false });
      const status = yield* send(HttpClientRequest.get(UPDATE_BARRIER_PATH, { headers: token }));
      expect(JSON.parse(status.text)).toMatchObject({ raised: true, paused: true });
      const ended = (body: unknown) =>
        send(
          HttpClientRequest.post(UPDATE_BARRIER_ENDED_PATH, { headers: token }).pipe(
            HttpClientRequest.bodyJsonUnsafe(body),
          ),
        );
      expect((yield* ended({ threadIds: "thread-a" })).status).toBe(400);
      expect((yield* ended({ threadIds: ["thread-a"], before: "soon" })).status).toBe(400);
      expect(yield* ended({ threadIds: [], before: "2026-12-27T22:41:05.123456+00:00" })).toEqual({
        status: 200,
        text: JSON.stringify({ ended: true }),
      });
      const lifted = yield* send(
        HttpClientRequest.post(UPDATE_BARRIER_LIFT_PATH, { headers: token }),
      );
      expect(JSON.parse(lifted.text)).toEqual({ state: "lifted", heldRuns: [], runs: [] });
      expect(yield* gate.isHeld).toBe(false);
    }).pipe(
      Effect.scoped,
      Effect.provide(
        ServerConfig.layerTest(process.cwd(), { prefix: "t3-update-barrier-" }).pipe(
          Layer.provideMerge(NodeServices.layer),
        ),
      ),
    ),
  );
});
