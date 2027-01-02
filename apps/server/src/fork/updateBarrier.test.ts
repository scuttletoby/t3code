import { describe, expect, it } from "@effect/vitest";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeHttpServer from "@effect/platform-node/NodeHttpServer";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { SpawnExecutableResolution } from "@t3tools/shared/shell";
import type { PtyProcess } from "@t3tools/shared/PtyAdapter";
import * as Deferred from "effect/Deferred";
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
import * as TestClock from "effect/testing/TestClock";
import { HttpClient, HttpClientRequest, HttpRouter } from "effect/http";

import type { HookInput } from "@anthropic-ai/claude-agent-sdk";
import { NodeId, ThreadId, TurnItemId, type UpdatePause } from "@t3tools/contracts";

import type {
  BuiltProviderEvents,
  ProviderEventBuilder,
} from "../../testkit/story/ProviderEvents.ts";
import { Provider, Story, Thread } from "../../testkit/story/Story.ts";
import { makeWithOptions } from "../terminal/Manager.ts";
import { ProcessRunner } from "../processRunner.ts";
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
        const codex = projection({ providerThreads: [session("codex")] });
        expect(whyNotPaused(codex)?.why).toContain("codex has no safe-point hook");
        const load = beginCodexLoad(ThreadId.make("thread-a"), Symbol());
        load.loaded("native-1");
        yield* safePointCall(Effect.succeed(ThreadId.make("thread-a")), load.loadId, "native-1");
        expect(whyNotPaused(codex)).toBeNull();
        const replacement = projection({ providerThreads: [session("codex", "native-2")] });
        expect(whyNotPaused(replacement)?.why).toContain("codex has no safe-point hook");
      }),
  );
});

describe("update barrier service", () => {
  const makeTerminalFixture = Effect.fnUntraced(function* (
    shell: string,
    subprocessPollIntervalMs: number,
  ) {
    const gate = yield* startedGate;
    const fs = yield* FileSystem.FileSystem;
    const cwd = yield* fs.makeTempDirectoryScoped();
    const writes: string[] = [];
    const outputs = new Set<(data: string) => void>();
    const exits = new Set<() => void>();
    let pid = 100;
    /** What each process scan finds under the shell, and which of its two sources work. */
    let scan: () => {
      readonly child?: string;
      readonly grandchild?: string;
      /** The child, not the shell, owns the terminal's foreground. */
      readonly foreground?: boolean;
      readonly shellMissing?: boolean;
      /** The resource monitor gives no table: at once, or after its own time limit with a slow ps. */
      readonly monitor?: "fails" | "hangs";
      readonly psFails?: boolean;
    } = () => ({});
    const table = ({ child, grandchild, shellMissing }: ReturnType<typeof scan>) => [
      ...Array.from({ length: shellMissing ? 0 : pid - 100 }, (_, index) => ({
        pid: 101 + index,
        ppid: 1,
        name: shell,
      })),
      ...(child === undefined ? [] : [{ pid: 201, ppid: 101, name: child }]),
      ...(grandchild === undefined ? [] : [{ pid: 301, ppid: 201, name: grandchild }]),
    ];
    let inspecting: Effect.Effect<void> = Effect.void;
    const manager = yield* makeWithOptions({
      logsDir: cwd,
      env: {},
      foregroundProcessGroup: () => Effect.sync(() => (scan().foreground ? 201 : 101)),
      shellResolver: () => `/bin/${shell}`,
      canonicalInput: () => Effect.succeed(false),
      subprocessPollIntervalMs,
      processTable: Effect.suspend(() => {
        const found = scan();
        return found.monitor === undefined
          ? Effect.succeed(table(found))
          : Effect.sleep(found.monitor === "hangs" ? "5 seconds" : 0).pipe(
              Effect.andThen(Effect.fail({ command: "resource-monitor" } as never)),
            );
      }).pipe(Effect.tap(() => inspecting)),
      ptyAdapter: {
        spawn: () =>
          Effect.sync((): PtyProcess => ({
            pid: ++pid,
            write: (data) => {
              writes.push(String(data));
            },
            resize: () => {},
            kill: () => exits.forEach((exit) => exit()),
            onData: (handler) => {
              outputs.add(handler);
              return () => outputs.delete(handler);
            },
            onExit: (handler) => {
              const done = () => handler({ exitCode: 0, signal: null });
              exits.add(done);
              return () => exits.delete(done);
            },
          })),
      },
    }).pipe(
      Effect.provideService(SpawnExecutableResolution, (command) => command),
      Effect.provideService(HostProcess.Platform, "linux"),
      Effect.provideService(ProcessRunner, {
        run: () =>
          Effect.suspend(() => {
            const found = scan();
            if (found.psFails) return Effect.fail({} as never);
            const stdout = table(found)
              .map(({ pid, ppid, name }) => `${pid} ${ppid} ${name}`)
              .join("\n");
            return Effect.succeed({
              code: 0,
              timedOut: false,
              stdoutTruncated: false,
              stdout,
            } as never).pipe(Effect.delay(found.monitor === "hangs" ? "1 second" : 0));
          }),
      }),
    );
    const barrier = makeUpdateBarrier({
      gate,
      terminals: manager.updateStop,
      projections: fakeProjections(
        yield* Ref.make<Record<string, never>>({ "thread-a": projection({ runs: [] }) }),
      ),
      outbox: fakeOutbox(),
      events: noEvents,
    });
    const target = { threadId: "thread-a", terminalId: "term-1" };
    yield* manager.open({ ...target, cwd });
    yield* TestClock.adjust("1 millis"); // the poll's first look
    return {
      gate,
      barrier,
      manager,
      target,
      writes,
      launch: manager.open({ ...target, terminalId: "term-2", cwd }),
      type: (data: string) => manager.write({ ...target, data }),
      print: (data = "$ ") => outputs.forEach((output) => output(data)),
      exit: () => exits.forEach((exit) => exit()),
      scans: (next: typeof scan) => {
        scan = next;
      },
      child: (name?: string) => {
        scan = () => (name === undefined ? {} : { child: name });
      },
      duringInspection: (action: Effect.Effect<void>) => {
        inspecting = action;
      },
    };
  }, Effect.provide(NodeServices.layer));
  /** The manager's own poll is off unless asked for, so that only the stop check's scans count. */
  const terminalFixture = (shell = "bash", pollMs = 7 * 24 * 3_600_000) =>
    makeTerminalFixture(shell, pollMs);
  const update = { by: "golive", targetVersion: "2" };
  const terminalWhy = (why: string) =>
    `in thread "Build thread"; close it, or update by hand: ${why}`;
  /** Runs `work` while `seconds` pass: the stop check waits one between its two scans. */
  const passing = Effect.fnUntraced(function* <A, E, R>(work: Effect.Effect<A, E, R>, seconds = 2) {
    const fiber = yield* Effect.forkChild(work, { startImmediately: true });
    yield* TestClock.adjust(`${seconds} seconds`);
    return yield* Fiber.join(fiber);
  });

  it.effect.each(["bash", "zsh", "fish", "sh", "pwsh"])(
    "%s: a command of the shell holds the stop; an idle shell or its prompt helper never does",
    (shell) =>
      Effect.gen(function* () {
        const t = yield* terminalFixture(shell);
        yield* t.barrier.raise(update);
        // Never used, and with half a line typed: both are idle.
        expect((yield* passing(t.barrier.status)).paused).toBe(true);
        yield* t.barrier.lift;
        yield* t.type("half a li");
        yield* t.barrier.raise(update);
        t.child("build");
        expect((yield* passing(t.barrier.status)).notPaused).toMatchObject([
          {
            threadId: "thread-a",
            title: "Terminal 1",
            why: terminalWhy("terminal command running"),
          },
        ]);
        // What the built-in updater says.
        expect(yield* passing(t.barrier.terminalReason)).toBe(
          `"Terminal 1" (${terminalWhy("terminal command running")})`,
        );
        // A child with the shell's own name is a prompt helper only without a child of its own and
        // while the shell has the foreground.
        t.scans(() => ({ child: shell, grandchild: "build" }));
        expect((yield* passing(t.barrier.status)).paused).toBe(false);
        t.scans(() => ({ child: shell, foreground: true }));
        expect((yield* passing(t.barrier.status)).paused).toBe(false);
        t.child(shell);
        expect(yield* passing(t.barrier.terminalReason)).toBeNull();
        expect((yield* passing(t.barrier.status)).paused).toBe(true);
        t.child();
        expect((yield* passing(t.barrier.status)).paused).toBe(true);
        yield* t.barrier.lift;
      }),
  );

  it.effect.each([
    ["a multi-line command", ["for i in 1 2 3\r", "do sleep 1\r", "done\r"], "sleep"],
    ["a heredoc", ["cat <<END\r", "one\r", "two\r", "END\r"], "cat"],
    ["an editor", ["vim notes\r", "ione\rtwo\x1b", ":wq\r"], "vim"],
  ] as const)("%s that has ended leaves the terminal idle", ([, lines, child]) =>
    Effect.gen(function* () {
      const t = yield* terminalFixture();
      yield* t.barrier.raise(update);
      for (const line of lines) {
        yield* t.type(line);
        t.print(line);
      }
      t.child(child);
      expect((yield* passing(t.barrier.status)).paused).toBe(false);
      t.child();
      t.print();
      expect((yield* passing(t.barrier.status)).paused).toBe(true);
      yield* t.barrier.lift;
    }),
  );

  it.effect("one clear scan is not idle: a loop, a new command, output and input all hold it", () =>
    Effect.gen(function* () {
      const t = yield* terminalFixture();
      yield* t.barrier.raise(update);
      // A loop of short commands: every other scan falls between two of them.
      let looks = 0;
      t.scans(() => (looks++ % 2 === 0 ? {} : { child: "sleep" }));
      for (let i = 0; i < 3; i++)
        expect(yield* passing(t.barrier.status)).toMatchObject({
          notPaused: [{ why: terminalWhy("terminal command running") }],
          onlyInUse: false,
        });
      // Both scans fall between two commands, but the loop printed meanwhile.
      t.child();
      const between = (action: Effect.Effect<void>) =>
        passing(
          Effect.all([t.barrier.status, Effect.sleep("500 millis").pipe(Effect.andThen(action))], {
            concurrency: 2,
          }).pipe(Effect.map(([status]) => status)),
        );
      expect(yield* between(Effect.sync(() => t.print("tick\r\n")))).toMatchObject({
        paused: false,
        notPaused: [{ why: terminalWhy("terminal in use a moment ago") }],
        cannotTell: null,
        onlyInUse: true,
      });
      // An Enter whose command the last scan does not see yet.
      expect((yield* between(Effect.orDie(t.type("build\r")))).paused).toBe(false);
      // A command started between the two scans.
      expect((yield* between(Effect.sync(() => t.child("build")))).paused).toBe(false);
      t.child();
      expect((yield* passing(t.barrier.status)).paused).toBe(true);
      yield* t.barrier.lift;
    }),
  );

  it.effect("an open paste holds the stop until it ends", () =>
    Effect.gen(function* () {
      const t = yield* terminalFixture();
      const paste = (bracketedPaste: "start" | "end", data: string) =>
        t.manager.write({ ...t.target, data, bracketedPaste }, "viewer");
      yield* paste("start", "\x1b[200~one");
      yield* t.barrier.raise(update);
      expect((yield* passing(t.barrier.status)).notPaused).toHaveLength(1);
      yield* paste("end", "\x1b[201~");
      expect((yield* passing(t.barrier.status)).paused).toBe(true);
      yield* t.barrier.lift;
    }),
  );

  it.effect("input closes before the last scan, waits for the lift and keeps its terminal", () =>
    Effect.gen(function* () {
      const t = yield* terminalFixture();
      yield* t.barrier.raise(update);
      // A write let in before the gate closed, still asking for its permission.
      const permission = yield* Deferred.make<boolean>();
      const writing = yield* t.manager
        .writeAuthorized({ ...t.target, data: "first\r" }, Deferred.await(permission))
        .pipe(Effect.forkChild({ startImmediately: true }));
      expect(yield* passing(t.barrier.status)).toMatchObject({ paused: false, startingWork: 1 });
      yield* Deferred.succeed(permission, true);
      expect(yield* Fiber.join(writing)).toBe(true);
      // Typed while the last scan runs: it waits, and that scan still decides.
      let looks = 0;
      const late = yield* Deferred.make<Fiber.Fiber<void>>();
      t.duringInspection(
        Effect.suspend(() =>
          ++looks === 2
            ? t.type("next\r").pipe(
                Effect.orDie,
                Effect.forkDetach({ startImmediately: true }),
                Effect.flatMap((fiber) => Deferred.succeed(late, fiber)),
                Effect.asVoid,
              )
            : Effect.void,
        ),
      );
      expect((yield* passing(t.barrier.status)).paused).toBe(true);
      const next = yield* Deferred.await(late);
      const opening = yield* Effect.forkChild(t.launch);
      const elsewhere = yield* Effect.forkChild(
        t.manager.write({ ...t.target, data: "x\r", expectedPid: 999 }).pipe(Effect.flip),
      );
      yield* TestClock.adjust("1 second");
      expect(next.pollUnsafe()).toBeUndefined();
      expect(opening.pollUnsafe()).toBeUndefined();
      // The last look before the stop keeps it closed.
      expect((yield* passing(t.barrier.status)).paused).toBe(true);
      expect(t.writes).toEqual(["first\r"]);
      yield* t.barrier.lift;
      yield* Fiber.join(next);
      yield* Fiber.join(opening);
      expect((yield* Fiber.join(elsewhere))._tag).toBe("TerminalProcessChangedError");
      expect(t.writes).toEqual(["first\r", "next\r"]);
    }),
  );

  it.effect("input opens again when the stop stays half-way", () =>
    Effect.gen(function* () {
      const t = yield* terminalFixture();
      const held = Effect.fnUntraced(function* (data: string) {
        const fiber = yield* Effect.forkChild(t.type(data), { startImmediately: true });
        yield* TestClock.adjust("1 second");
        expect(fiber.pollUnsafe()).toBeUndefined();
        return fiber;
      });
      // The updater went away after "paused": the next status that is not paused opens it.
      yield* t.barrier.raise(update);
      expect((yield* passing(t.barrier.status)).paused).toBe(true);
      const first = yield* held("one\r");
      t.child("build");
      expect((yield* passing(t.barrier.status)).paused).toBe(false);
      yield* Fiber.join(first);
      // A status cut off in its last scan opens it too.
      t.child();
      let looks = 0;
      t.duringInspection(Effect.suspend(() => (++looks === 2 ? Effect.never : Effect.void)));
      const cut = yield* Effect.forkChild(t.barrier.status, { startImmediately: true });
      yield* TestClock.adjust("1 second");
      const second = yield* held("two\r");
      yield* Fiber.interrupt(cut);
      yield* Fiber.join(second);
      // Nobody came back: the barrier lifts itself.
      t.duringInspection(Effect.void);
      expect((yield* passing(t.barrier.status)).paused).toBe(true);
      const third = yield* held("three\r");
      yield* TestClock.adjust("2 hours");
      yield* Fiber.join(third);
      expect(t.writes).toEqual(["one\r", "two\r", "three\r"]);
      // And the update can be tried again.
      expect(yield* passing(pauseRuns(t.barrier, { ...update, waitMs: 0 }))).toEqual({
        paused: true,
      });
      yield* t.barrier.lift;
    }),
  );

  it.effect("a retry waits for the same terminals the stop check names, and wakes when idle", () =>
    Effect.gen(function* () {
      const t = yield* terminalFixture("zsh", 1_000);
      t.child("build");
      const timeout = yield* passing(pauseRuns(t.barrier, { ...update, waitMs: 0 }));
      if (timeout.paused || !timeout.busy) throw new Error("expected timeout");
      const retry = yield* Effect.forkChild(t.barrier.whenEnded(timeout.busy));
      // Another command after it still blocks the stop, so a new pause would be for nothing.
      t.child("another");
      yield* TestClock.adjust("2 minutes");
      expect(retry.pollUnsafe()).toBeUndefined();
      t.child();
      yield* TestClock.adjust("15 seconds");
      expect(retry.pollUnsafe()).toBeDefined();
      expect(yield* Fiber.join(retry)).toBeNull();
      expect((yield* passing(pauseRuns(t.barrier, { ...update, waitMs: 0 }))).paused).toBe(true);
      yield* t.barrier.lift;
      // A closed terminal is no reason any more, whatever ran in it.
      t.child("build");
      const closing = yield* Effect.forkChild(t.barrier.whenEnded(timeout.busy));
      yield* TestClock.adjust("2 seconds");
      expect(closing.pollUnsafe()).toBeUndefined();
      t.exit();
      yield* TestClock.adjust("2 seconds");
      expect(yield* Fiber.join(closing)).toBeNull();
    }),
  );

  it.effect(
    "a terminal that only prints is asked about less and less, and its end is seen at once",
    () =>
      Effect.gen(function* () {
        const t = yield* terminalFixture();
        let scans = 0;
        t.scans(() => {
          scans++;
          return {};
        });
        const printing = yield* Effect.sync(() => t.print("tick\r\n")).pipe(
          Effect.andThen(Effect.sleep("500 millis")),
          Effect.forever,
          Effect.forkChild({ startImmediately: true }),
        );
        const busy = { threadIds: ["thread-a"], before: yield* DateTime.now };
        const retry = yield* Effect.forkChild(t.barrier.whenEnded(busy), {
          startImmediately: true,
        });
        yield* TestClock.adjust("50 seconds");
        // Two scans a look, 0, 6, 17 and 38 seconds after the start.
        expect(scans).toBe(8);
        yield* TestClock.adjust("2 seconds");
        expect(retry.pollUnsafe()).toBeUndefined();
        t.exit();
        yield* TestClock.adjust("2 seconds");
        expect(retry.pollUnsafe()).toBeDefined();
        yield* Fiber.interrupt(printing);
      }),
  );

  it.effect.each(["fails", "hangs"] as const)(
    "a resource monitor that %s leaves the answer to ps",
    (monitor) =>
      Effect.gen(function* () {
        const t = yield* terminalFixture();
        yield* t.barrier.raise(update);
        t.scans(() => ({ monitor }));
        expect((yield* passing(t.barrier.status, 15)).paused).toBe(true);
        t.scans(() => ({ monitor, child: "build" }));
        expect(yield* passing(t.barrier.status, 15)).toMatchObject({
          notPaused: [{ why: terminalWhy("terminal command running") }],
          cannotTell: null,
        });
        yield* t.barrier.lift;
      }),
  );

  it.effect("an inspection that fails is its own answer: no stop, no ended, no second pause", () =>
    Effect.gen(function* () {
      const t = yield* terminalFixture();
      const text =
        'T3 cannot tell whether the terminal "Terminal 1" in thread "Build thread" is idle: close it, or update by hand';
      // Once is no answer yet.
      let looks = 0;
      t.scans(() => (looks++ === 0 ? { shellMissing: true } : {}));
      yield* t.barrier.raise(update);
      expect(yield* passing(t.barrier.status)).toMatchObject({ paused: false, cannotTell: null });
      yield* t.barrier.lift;
      // A good table without the shell says as little as no table at all.
      const broken = { monitor: "fails", psFails: true } as const;
      for (const found of [{ shellMissing: true }, broken]) {
        t.scans(() => found);
        expect(yield* passing(pauseRuns(t.barrier, { ...update, waitMs: 600_000 }))).toEqual({
          paused: false,
          reason: text,
        });
      }
      expect(yield* t.gate.isHeld).toBe(false);
      yield* t.type("still open\r");
      expect(t.writes).toEqual(["still open\r"]);
      // What the built-in updater asks before it raises anything.
      expect(yield* passing(t.barrier.terminalReason)).toBe(text);
      // A command that ran until the inspection broke is no longer known to run.
      const busy = { threadIds: ["thread-a"], before: yield* DateTime.now };
      expect(yield* passing(t.barrier.whenEnded(busy))).toBe(text);
      t.child("build");
      const retry = yield* Effect.forkChild(t.barrier.whenEnded(busy));
      yield* TestClock.adjust("5 seconds");
      t.scans(() => broken);
      yield* TestClock.adjust("1 minute");
      expect(yield* Fiber.join(retry)).toBe(text);
      // Closing it is the way out.
      t.exit();
      yield* TestClock.adjust("1 second");
      expect((yield* passing(pauseRuns(t.barrier, { ...update, waitMs: 0 }))).paused).toBe(true);
      yield* t.barrier.lift;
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
        load.loaded("native-1");
        const hook = yield* Effect.forkChild(
          safePointCall(Effect.succeed(ThreadId.make("thread-c")), load.loadId, "native-1"),
        );
        yield* Effect.promise(() => waiting);
        expect(hook.pollUnsafe()).toBeUndefined();
        expect(yield* barrier.status).toMatchObject({ paused: true, notPaused: [] });
        expect([...heldAtUpdateBarrier().threadIds]).toEqual(["thread-c"]);
        // A copied input and a stale call must leave this wait alone.
        yield* safePointCall(Effect.succeed(ThreadId.make("thread-c")), load.loadId, undefined);
        yield* safePointCall(Effect.succeed(ThreadId.make("thread-c")), "stale", "native-1");
        expect(hook.pollUnsafe()).toBeUndefined();
        expect((yield* barrier.lift).state).toBe("lifted");
        expect(yield* Fiber.join(hook)).toEqual({});
        expect(heldAtUpdateBarrier().threadIds.size).toBe(0);
        // No barrier: the hook answers at once.
        expect(
          yield* safePointCall(Effect.succeed(ThreadId.make("thread-c")), load.loadId, "native-1"),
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
      const made = makeUpdateBarrier({
        gate,
        projections: fakeProjections(yield* Ref.make<Record<string, never>>({})),
        outbox: fakeOutbox(),
        events: noEvents,
      });
      let cannotTell: string | null = null;
      const barrier = { ...made, whenEnded: () => Effect.sync(() => cannotTell) };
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
      // Not a yes or no, so a caller that does not know the reason's name stops asking as well.
      cannotTell = "T3 cannot tell";
      expect((yield* ended({ threadIds: ["thread-a"], before: "2026-12-27T22:41:05Z" })).text).toBe(
        JSON.stringify({ ended: null, cannotTell }),
      );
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
