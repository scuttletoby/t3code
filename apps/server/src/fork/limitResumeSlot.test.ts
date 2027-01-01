/**
 * Fork: agent slots (issue 711) for upstream's usage-limit resume (fork/limitResumeSlot.ts):
 * upstream's own recovery worker and scheduler, through the wrapper, over a gate with a set
 * number of free slots. At a reset the resumes over the limit wait; each is sent once, as slots
 * free, also after a restart. A resume long past its reset still waits and keeps its one id.
 */
import { assert, describe, expect, it } from "@effect/vitest";
import {
  type OrchestrationV2ServerCommand,
  ProviderInstanceId,
  RunId,
  ThreadId,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Option from "effect/Option";
import * as Path from "effect/Path";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";
import * as NodeServices from "@effect/platform-node/NodeServices";

import * as Orchestrator from "../orchestration-v2/Orchestrator.ts";
import { ProviderRegistry } from "../provider/ProviderRegistry.ts";
import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as UsageLimitRecoveryWorker from "../orchestration-v2/UsageLimitRecoveryWorker.ts";
import { limitRecoveryCommand } from "../orchestration-v2/usageLimitRecovery.ts";
import * as Scheduler from "../scheduling/Scheduler.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as ActiveRunShells from "../slots/ActiveRunShells.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import * as WaitWorker from "../waits/WaitWorker.ts";
import { handoffPlace } from "./handoff/handoffDispatch.ts";
import * as LimitResumeHold from "./limitResumeHold.ts";
import * as LimitResumeSlot from "./limitResumeSlot.ts";
import * as LimitResumeTurn from "./limitResumeTurn.ts";
import * as SpentAccountHold from "./spentAccountHold.ts";

const INSTANCE = ProviderInstanceId.make("codex");
const RESET_MS = Date.parse("2026-10-19T12:00:00.000Z");

/** The candidate as the store returns it: upstream adds the latest run's model. */
type Candidate = ProjectionStore.ProjectionLimitRecoveryCandidate & {
  readonly latestRunModel: string;
};

/** A thread that failed on a usage limit, armed to resume at `RESET_MS`. */
const armed = (name: string): Candidate => {
  const failedAt = DateTime.makeUnsafe(RESET_MS - 60 * 60 * 1000);
  const resetAt = DateTime.formatIso(DateTime.makeUnsafe(RESET_MS));
  const runId = RunId.make(`run:${name}`);
  return {
    id: ThreadId.make(`thread:${name}`),
    providerInstanceId: INSTANCE,
    latestRunModel: "gpt-5",
    status: "failed",
    lastErrorClass: "usage_limit",
    usageLimitResetAt: resetAt,
    latestRunId: runId,
    latestRunCompletedAt: failedAt,
    updatedAt: failedAt,
    archivedAt: null,
    settledOverride: null,
    pendingRuntimeRequest: null,
    limitRecovery: { runId, resetAt, autoResume: true, snooze: false },
    snoozedUntil: null,
  } as Candidate;
};

const threadOf = (command: OrchestrationV2ServerCommand) =>
  "threadId" in command ? command.threadId : undefined;

/** A gate with `free` slots: each allowed start takes one; the test frees them. */
const countingGate = (free: number) => {
  const state = { free, asks: [] as Array<SlotGate.SlotAcquireInput> };
  const layer = Layer.mock(SlotGate.SlotGate)({
    acquire: (input) =>
      Effect.sync((): SlotGate.SlotAcquire => {
        state.asks.push(input);
        if (state.free === 0)
          return {
            type: "refuse",
            message: "full",
            refusal: { type: "unread", problem: "timeout" },
          };
        state.free -= 1;
        return { type: "allow", token: state.asks.length };
      }),
    started: () => Effect.void,
    release: () => Effect.void,
  });
  return { state, layer };
};

const infoLogs = (into: Array<string>) =>
  Logger.layer(
    [
      Logger.make(({ message, logLevel }) => {
        if (logLevel === "Info") into.push(JSON.stringify(message));
      }),
    ],
    { mergeWithExisting: false },
  );

/**
 * Upstream's worker over `candidates` (a resumed thread leaves them, as its run then shows) and
 * a thread management that records each resume, through the wrapper over `gate`.
 */
const worker = (
  candidates: Array<Candidate>,
  sent: Array<OrchestrationV2ServerCommand>,
  gate: Layer.Layer<SlotGate.SlotGate>,
) =>
  UsageLimitRecoveryWorker.layer.pipe(
    Layer.provide(LimitResumeSlot.layerOver),
    Layer.provide(
      Layer.mergeAll(
        Scheduler.layer,
        gate,
        Layer.mock(ProjectionStore.ProjectionStoreV2)({
          getLimitRecoveryCandidates: () => Effect.sync(() => [...candidates]),
          getLimitRecoveryWakeAt: () => Effect.succeed(null),
        }),
        Layer.mock(ThreadManagement.ThreadManagementService)({
          getThreadShell: (threadId) =>
            Effect.succeed({ id: threadId, modelSelection: { instanceId: INSTANCE } } as never),
          dispatch: (command) =>
            Effect.sync(() => {
              sent.push(command);
              const at = candidates.findIndex((thread) => thread.id === threadOf(command));
              if (at >= 0) candidates.splice(at, 1);
              return { sequence: sent.length, storedEvents: [] };
            }),
        }),
        Layer.mock(Orchestrator.OrchestratorV2)({ streamDomainEvents: Stream.never }),
        Layer.mock(ServerSettings.ServerSettingsService)({
          getSettings: Effect.succeed({
            autoResumeLimitedThreads: true,
            snoozeLimitedThreads: false,
          } as never),
          streamChanges: Stream.never,
        }),
      ),
    ),
  );

const resumedThreads = (sent: ReadonlyArray<OrchestrationV2ServerCommand>) => sent.map(threadOf);

describe("usage-limit resumes take an agent slot", () => {
  it.effect("at a reset only the free slots resume; the rest wait and resume once each", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(RESET_MS);
      const candidates = [armed("a"), armed("b"), armed("c")];
      const sent: Array<OrchestrationV2ServerCommand> = [];
      const gate = countingGate(1);
      const logs: Array<string> = [];
      yield* Effect.gen(function* () {
        // The first tick runs at once: one slot, one resume.
        yield* TestClock.adjust("0 seconds");
        expect(resumedThreads(sent)).toEqual([ThreadId.make("thread:a")]);
        // Ticks with no free slot: nothing more, logged once per waiting resume.
        yield* TestClock.adjust("1 minute");
        expect(resumedThreads(sent)).toEqual([ThreadId.make("thread:a")]);
        expect(logs.filter((log) => log.includes("resume waits for an agent slot"))).toHaveLength(
          2,
        );
        gate.state.free = 1;
        yield* TestClock.adjust("5 seconds");
        expect(resumedThreads(sent)).toEqual([
          ThreadId.make("thread:a"),
          ThreadId.make("thread:b"),
        ]);
        gate.state.free = 5;
        yield* TestClock.adjust("5 seconds");
        yield* TestClock.adjust("1 minute");
        expect(resumedThreads(sent)).toEqual(["thread:a", "thread:b", "thread:c"]);
        // Each with upstream's one id per failed run and reset.
        expect(sent.map((command) => command.commandId)).toEqual(
          [armed("a"), armed("b"), armed("c")].map(
            (thread) => limitRecoveryCommand(thread, true, RESET_MS)?.commandId,
          ),
        );
        // Each asked as the thread's own start, in its place in the gate's line.
        expect(gate.state.asks[0]).toEqual({
          callerThreadId: ThreadId.make("thread:a"),
          targetInstanceId: INSTANCE,
          intoThreadId: ThreadId.make("thread:a"),
          keepsHeld: true,
          place: {
            key: `limit-resume:${limitRecoveryCommand(armed("a"), true, RESET_MS)?.commandId}`,
          },
        });
      }).pipe(
        Effect.provide(
          worker(candidates, sent, gate.layer).pipe(Layer.provideMerge(infoLogs(logs))),
        ),
      );
    }),
  );

  it.effect("a restart while resumes wait loses none and sends none twice", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(RESET_MS);
      const candidates = [armed("d"), armed("e")];
      const sent: Array<OrchestrationV2ServerCommand> = [];
      const gate = countingGate(0);
      yield* TestClock.adjust("0 seconds").pipe(
        Effect.andThen(TestClock.adjust("30 seconds")),
        Effect.provide(worker(candidates, sent, gate.layer)),
      );
      expect(sent).toEqual([]);
      // A new server: the stored threads are still failed and armed.
      gate.state.free = 1;
      yield* Effect.gen(function* () {
        yield* TestClock.adjust("0 seconds");
        expect(resumedThreads(sent)).toEqual(["thread:d"]);
        gate.state.free = 1;
        yield* TestClock.adjust("5 seconds");
        yield* TestClock.adjust("1 minute");
        expect(resumedThreads(sent)).toEqual(["thread:d", "thread:e"]);
      }).pipe(Effect.provide(worker(candidates, sent, gate.layer)));
      yield* TestClock.adjust("0 seconds").pipe(
        Effect.andThen(TestClock.adjust("1 minute")),
        Effect.provide(worker(candidates, sent, countingGate(5).layer)),
      );
      expect(resumedThreads(sent)).toEqual(["thread:d", "thread:e"]);
    }),
  );

  it("an armed resume days past its reset is still sent, with the same id", () => {
    const thread = armed("late");
    const atReset = limitRecoveryCommand(thread, true, RESET_MS);
    const late = limitRecoveryCommand(thread, true, RESET_MS + 3 * 24 * 60 * 60 * 1000);
    assert.equal(late?.type, "message.dispatch");
    assert.equal(late?.commandId, atReset?.commandId);
  });

  it.effect(
    "other commands pass; a thread that cannot be read waits; with no gate it is upstream's",
    () =>
      Effect.gen(function* () {
        const sent: Array<OrchestrationV2ServerCommand> = [];
        const inner = {
          dispatch: (command: OrchestrationV2ServerCommand) =>
            Effect.sync(() => {
              sent.push(command);
              return { sequence: 1, storedEvents: [] };
            }),
        } as unknown as ThreadManagement.ThreadManagementService["Service"];
        const gate = countingGate(0);
        const slots = yield* Effect.serviceOption(SlotGate.SlotGate).pipe(
          Effect.provide(gate.layer),
        );
        const resume = limitRecoveryCommand(armed("f"), true, RESET_MS)!;
        const other = { type: "thread.stop", threadId: ThreadId.make("thread:f") } as never;
        const unreadable = LimitResumeSlot.gateLimitResumes(inner, slots, () =>
          Effect.fail("down"),
        );
        expect(yield* unreadable.dispatch(other)).toEqual({ sequence: 1, storedEvents: [] });
        expect(yield* unreadable.dispatch(resume as never)).toEqual({
          sequence: 0,
          storedEvents: [],
        });
        expect(sent).toEqual([other]);
        expect(gate.state.asks).toEqual([]);
        // A thread that is gone is upstream's to refuse.
        const gone = LimitResumeSlot.gateLimitResumes(inner, slots, () => Effect.succeed(null));
        yield* gone.dispatch(resume as never);
        expect(sent).toEqual([other, resume]);
        expect(
          LimitResumeSlot.gateLimitResumes(inner, Option.none(), () => Effect.succeed(null)),
        ).toBe(inner);
      }),
  );

  it.effect("runtime wiring: upstream's recovery worker gets the gated service first", () =>
    Effect.gen(function* () {
      expect(WaitWorker.limitResumeSlot).toBe(LimitResumeSlot.layer);
      const path = yield* Path.Path;
      const fileSystem = yield* FileSystem.FileSystem;
      const runtime = yield* fileSystem.readFileString(
        yield* path.fromFileUrl(new URL("../orchestration-v2/runtimeLayer.ts", import.meta.url)),
      );
      const start = runtime.indexOf("  UsageLimitRecoveryWorker.layer.pipe(\n");
      expect(start).toBeGreaterThan(-1);
      const firstInPipe = runtime.slice(
        start,
        runtime.indexOf("\n", runtime.indexOf("\n", start) + 1),
      );
      expect(firstInPipe).toContain("Layer.provide(WaitWorker.limitResumeSlot)");
      expect(runtime.split("UsageLimitRecoveryWorker.layer")).toHaveLength(2);
    }).pipe(Effect.provide(NodeServices.layer)),
  );
});

const DAY_MS = 24 * 60 * 60 * 1000;
const PARENT = ThreadId.make("thread:parent");

/** One server's records for the checks of limitResumeHold.ts; dispatch stores a command id once, as the engine does. */
interface World {
  readonly candidates: Array<Candidate>;
  readonly records: Map<string, { thread: unknown; runs: unknown[]; turnItems: unknown[] }>;
  /** Every command the engine stored, once per id. */
  readonly stored: Array<OrchestrationV2ServerCommand>;
  /** Every dispatch asked, repeats too. */
  readonly asked: Array<string>;
  providers: Array<unknown>;
  /** Threads with an active run, and their accounts. */
  readonly live: Map<string, ProviderInstanceId>;
  /** Id prefixes whose next dispatch fails (a stop between two sends). */
  readonly failNext: Set<string>;
}

/** A thread stopped `stoppedAgoMs` before the reset; a child of `PARENT` when `delegated`. */
const stopped = (world: World, name: string, stoppedAgoMs: number, delegated: boolean) => {
  const base = armed(name);
  const failedAt = DateTime.makeUnsafe(RESET_MS - stoppedAgoMs);
  const candidate = {
    ...base,
    latestRunCompletedAt: failedAt,
    updatedAt: failedAt,
    limitRecovery: { ...base.limitRecovery!, requestId: `limit-arm:${name}` },
  } as Candidate;
  world.candidates.push(candidate);
  world.records.set(candidate.id, {
    thread: {
      id: candidate.id,
      title: `Task ${name}`,
      creationSource: delegated ? "mcp" : "web",
      lineage: delegated
        ? { relationshipToParent: "subagent", parentThreadId: PARENT }
        : { relationshipToParent: null, parentThreadId: null },
      providerInstanceId: INSTANCE,
      modelSelection: { instanceId: INSTANCE, model: "gpt-5" },
      get limitRecovery() {
        return candidate.limitRecovery;
      },
    },
    runs: [{ id: candidate.latestRunId, completedAt: failedAt }],
    turnItems: [],
  });
  return candidate;
};

const makeWorld = (): World => ({
  candidates: [],
  records: new Map([
    [
      PARENT,
      {
        thread: { id: PARENT, archivedAt: null, deletedAt: null },
        runs: [],
        turnItems: [],
        subagents: [{ id: "task:1", title: null, prompt: "Install the jar on the server." }],
      } as never,
    ],
  ]),
  stored: [],
  asked: [],
  providers: [],
  live: new Map(),
  failNext: new Set(),
});

/** Upstream's worker through both fork wrappers (as WaitWorker.limitResumeSlot) over `world`. */
const heldWorker = (
  world: World,
  gate: Layer.Layer<SlotGate.SlotGate>,
  maxAge = DAY_MS,
  resumesPerAccount = 0,
) =>
  UsageLimitRecoveryWorker.layer.pipe(
    Layer.provide(
      LimitResumeHold.layerOver.pipe(
        Layer.provide(LimitResumeSlot.layerOver),
        Layer.merge(LimitResumeSlot.layerOrdered),
        Layer.provide(LimitResumeTurn.layerOver),
      ),
    ),
    Layer.provide(
      Layer.mergeAll(
        Scheduler.layer,
        gate,
        Layer.mock(ProjectionStore.ProjectionStoreV2)({
          getLimitRecoveryCandidates: () => Effect.sync(() => [...world.candidates]),
          getLimitRecoveryWakeAt: () => Effect.succeed(null),
        }),
        Layer.mock(ThreadManagement.ThreadManagementService)({
          getThreadShell: (threadId) =>
            Effect.sync(() => {
              const record = world.records.get(threadId);
              return record === undefined
                ? null
                : ({
                    modelSelection: { instanceId: INSTANCE },
                    ...(record.thread as object),
                  } as never);
            }),
          getThreadRecords: ((
            threadId: ThreadId,
            _fields: unknown,
            filter?: { turnItemRunIds?: unknown[] },
          ) =>
            Effect.sync(() => {
              const record = world.records.get(threadId)!;
              return {
                ...record,
                turnItems: record.turnItems.filter((item) =>
                  (filter?.turnItemRunIds ?? []).includes((item as { runId: unknown }).runId),
                ),
              };
            })) as never,
          dispatch: (command) =>
            Effect.suspend(() => {
              world.asked.push(command.commandId);
              const failing = [...world.failNext].find((prefix) =>
                command.commandId.startsWith(prefix),
              );
              if (failing !== undefined) {
                world.failNext.delete(failing);
                return Effect.fail("stopped" as never);
              }
              if (!world.stored.some((one) => one.commandId === command.commandId)) {
                world.stored.push(command);
                const candidate = world.candidates.find((one) => one.id === threadOf(command));
                if (command.type === "thread.metadata.update" && candidate !== undefined)
                  (candidate as { limitRecovery: unknown }).limitRecovery = {
                    ...candidate.limitRecovery,
                    autoResume: command.limitRecovery?.autoResume,
                    requestId: command.commandId,
                  };
                if (command.type === "message.dispatch" && candidate !== undefined) {
                  world.candidates.splice(world.candidates.indexOf(candidate), 1);
                  world.live.set(candidate.id, INSTANCE);
                }
              }
              return Effect.succeed({ sequence: world.stored.length, storedEvents: [] });
            }),
        }),
        Layer.mock(Orchestrator.OrchestratorV2)({ streamDomainEvents: Stream.never }),
        Layer.mock(ProviderRegistry)({ getProviders: Effect.sync(() => world.providers as never) }),
        Layer.mock(ActiveRunShells.ActiveRunShells)({
          read: Effect.sync(
            () =>
              ({
                threads: [...world.live].map(([id, providerInstanceId]) => ({
                  id,
                  providerInstanceId,
                  activeRunId: `run:${id}`,
                })),
                archivedThreads: [],
              }) as never,
          ),
        }),
        Layer.mock(ServerSettings.ServerSettingsService)({
          getSettings: Effect.succeed({
            autoResumeLimitedThreads: true,
            snoozeLimitedThreads: false,
            limitResumeChildMaxAge: Duration.millis(maxAge),
            limitResumesPerAccount: resumesPerAccount,
          } as never),
          streamChanges: Stream.never,
        }),
      ),
    ),
  );

const resumesOf = (world: World) =>
  world.stored
    .filter((one) => one.type === "message.dispatch" && one.threadId !== PARENT)
    .map(threadOf);
const noticesOf = (world: World) =>
  world.stored.filter((one) => one.type === "message.dispatch" && one.threadId === PARENT);

describe("usage-limit resumes of old delegated children and spent accounts (#2542)", () => {
  it.effect(
    "an old child asks its parent once, also after a restart; recent and person's threads resume",
    () =>
      Effect.gen(function* () {
        yield* TestClock.setTime(RESET_MS);
        const world = makeWorld();
        const old = stopped(world, "old", 5 * DAY_MS, true);
        stopped(world, "recent", 60 * 60 * 1000, true);
        stopped(world, "person", 5 * DAY_MS, false);
        // The server stops between the parent's notice and switching the child's resume off.
        world.failNext.add("fork-limit-old-child-off:");
        const gate = countingGate(5);
        yield* TestClock.adjust("0 seconds").pipe(Effect.provide(heldWorker(world, gate.layer)));
        expect(resumesOf(world)).toEqual(["thread:person", "thread:recent"]);
        expect(noticesOf(world)).toHaveLength(1);
        expect(old.limitRecovery?.autoResume).toBe(true);
        // A new server sends the notice again with its one id (stored once) and switches it off.
        yield* TestClock.adjust("5 seconds").pipe(Effect.provide(heldWorker(world, gate.layer)));
        expect(world.asked.filter((id) => id.startsWith("fork-limit-old-child:"))).toHaveLength(2);
        expect(old.limitRecovery?.autoResume).toBe(false);
        // Later ticks and the next reset ask nothing more and never resume it.
        yield* TestClock.adjust("1 minute").pipe(
          Effect.andThen(TestClock.adjust(Duration.days(7))),
          Effect.provide(heldWorker(world, gate.layer)),
        );
        const notices = noticesOf(world);
        expect(notices).toHaveLength(1);
        expect(resumesOf(world)).toEqual(["thread:person", "thread:recent"]);
        const notice = notices[0] as Extract<
          OrchestrationV2ServerCommand,
          { type: "message.dispatch" }
        >;
        expect(notice.notification?.source).toEqual({
          kind: "delegated_task",
          taskIds: ["task:1"],
        });
        expect(notice.text).toContain("Install the jar on the server.");
        expect(notice.text).toContain(
          DateTime.formatIso(DateTime.makeUnsafe(RESET_MS - 5 * DAY_MS)),
        );
        // The held resume asked for no slot.
        expect(gate.state.asks.map((ask) => ask.intoThreadId)).not.toContain(old.id);
      }),
  );

  it.effect(
    "age counts from the last real work, not from an automatic resume that did nothing",
    () =>
      Effect.gen(function* () {
        yield* TestClock.setTime(RESET_MS);
        const world = makeWorld();
        for (const [name, worked] of [
          ["idle", false],
          ["busy", true],
        ] as const) {
          const child = stopped(world, name, 2 * 60 * 60 * 1000, true);
          const record = world.records.get(child.id)!;
          const first = RunId.make(`run:${name}:first`);
          // The first run stopped 3 days ago; the latest is upstream's resume of it, 2 hours ago.
          record.runs.unshift({
            id: first,
            completedAt: DateTime.makeUnsafe(RESET_MS - 3 * DAY_MS),
          });
          (
            record.runs[1] as { usageLimitContinuationOfRunId?: RunId }
          ).usageLimitContinuationOfRunId = first;
          if (worked)
            record.turnItems.push({ type: "assistant_message", runId: child.latestRunId });
        }
        yield* TestClock.adjust("0 seconds").pipe(
          Effect.provide(heldWorker(world, countingGate(5).layer)),
        );
        expect(resumesOf(world)).toEqual(["thread:busy"]);
        expect(noticesOf(world)).toHaveLength(1);
      }),
  );

  it.effect(
    "a resume waits while its account reads spent until a later reset, then resumes once",
    () =>
      Effect.gen(function* () {
        yield* TestClock.setTime(RESET_MS);
        const world = makeWorld();
        stopped(world, "spent", 60 * 60 * 1000, false);
        const reading = (usedPercent: number) => [
          {
            instanceId: INSTANCE,
            driver: "codex",
            usageLimits: {
              checkedAt: DateTime.formatIso(DateTime.makeUnsafe(RESET_MS)),
              windows: [
                {
                  id: "primary",
                  kind: "weekly",
                  label: "Weekly",
                  usedPercent,
                  resetsAt: DateTime.formatIso(DateTime.makeUnsafe(RESET_MS + 4 * DAY_MS)),
                  windowDurationMins: 10080,
                },
              ],
            },
          },
        ];
        world.providers = reading(100);
        const gate = countingGate(5);
        const logs: Array<string> = [];
        yield* Effect.gen(function* () {
          yield* TestClock.adjust("0 seconds");
          yield* TestClock.adjust("1 minute");
          expect(resumesOf(world)).toEqual([]);
          expect(gate.state.asks).toEqual([]);
          expect(logs.filter((log) => log.includes("account still reads spent"))).toHaveLength(1);
          world.providers = reading(3);
          yield* TestClock.adjust("5 seconds");
          yield* TestClock.adjust("1 minute");
          expect(resumesOf(world)).toEqual(["thread:spent"]);
        }).pipe(
          Effect.provide(heldWorker(world, gate.layer).pipe(Layer.provideMerge(infoLogs(logs)))),
        );
      }),
  );
});

describe("usage-limit resumes take turns on their account (#3169)", () => {
  const OTHER = ProviderInstanceId.make("other_account");
  const tick = TestClock.adjust("5 seconds");

  it.effect(
    "a few resume at a time, a person's threads first, the next as one ends; also after a restart",
    () =>
      Effect.gen(function* () {
        yield* TestClock.setTime(RESET_MS);
        const world = makeWorld();
        const HOUR = 60 * 60 * 1000;
        stopped(world, "child-late", 1 * HOUR, true);
        stopped(world, "child-early", 4 * HOUR, true);
        stopped(world, "person-late", 2 * HOUR, false);
        stopped(world, "person-early", 3 * HOUR, false);
        // Live already, whoever started it: it takes one of the three places. Another account's does not.
        world.live.set("thread:filler", INSTANCE).set("thread:elsewhere", OTHER);
        const gate = countingGate(10);
        const logs: Array<string> = [];
        yield* Effect.gen(function* () {
          yield* TestClock.adjust("0 seconds");
          yield* TestClock.adjust("1 minute");
        }).pipe(
          Effect.provide(
            heldWorker(world, gate.layer, DAY_MS, 3).pipe(Layer.provideMerge(infoLogs(logs))),
          ),
        );
        expect(resumesOf(world)).toEqual(["thread:person-early", "thread:person-late"]);
        expect(logs.filter((log) => log.includes("waits for its turn"))).toHaveLength(2);
        // A waiting resume takes no agent slot and no place in the slot line.
        expect(gate.state.asks).toHaveLength(2);
        // A new server keeps the order, and does not start the rest at once.
        yield* Effect.gen(function* () {
          yield* tick;
          expect(resumesOf(world)).toHaveLength(2);
          // One stops on the limit again: it holds no place and blocks nobody.
          world.live.delete("thread:person-early");
          yield* TestClock.adjust("15 seconds");
          expect(resumesOf(world).slice(2)).toEqual(["thread:child-early"]);
          world.live.delete("thread:filler");
          yield* TestClock.adjust("15 seconds");
          expect(resumesOf(world).slice(2)).toEqual(["thread:child-early", "thread:child-late"]);
        }).pipe(Effect.provide(heldWorker(world, gate.layer, DAY_MS, 3)));
      }),
  );

  it.effect("a refused slot or a failed send gives the turn to nobody for good", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(RESET_MS);
      const world = makeWorld();
      stopped(world, "first", 2000, false);
      stopped(world, "second", 1000, false);
      world.failNext.add("limit-resume:thread:first");
      const gate = countingGate(0);
      yield* Effect.gen(function* () {
        yield* TestClock.adjust("0 seconds");
        expect(resumesOf(world)).toEqual([]);
        gate.state.free = 10;
        // The first one's send fails, so the second goes; the first follows when that one ends.
        yield* tick;
        expect(resumesOf(world)).toEqual(["thread:second"]);
        world.live.delete("thread:second");
        yield* TestClock.adjust("15 seconds");
        expect(resumesOf(world)).toEqual(["thread:second", "thread:first"]);
      }).pipe(Effect.provide(heldWorker(world, gate.layer, DAY_MS, 1)));
    }),
  );

  it.effect(
    "an account that stays over the limit still lets one go every 2 minutes, in order",
    () =>
      Effect.gen(function* () {
        yield* TestClock.setTime(RESET_MS);
        const world = makeWorld();
        stopped(world, "child", 3000, true);
        stopped(world, "late", 1000, false);
        stopped(world, "early", 2000, false);
        for (const name of ["a", "b", "c", "d"]) world.live.set(`thread:busy-${name}`, INSTANCE);
        const gate = countingGate(10);
        yield* Effect.gen(function* () {
          yield* TestClock.adjust("115 seconds");
          expect(resumesOf(world)).toEqual([]);
          // The turn came, but no agent slot is free: it is given back and costs no 2 minutes.
          gate.state.free = 0;
          yield* TestClock.adjust("30 seconds");
          expect(gate.state.asks.length).toBeGreaterThan(0);
          expect(resumesOf(world)).toEqual([]);
          gate.state.free = 10;
          yield* tick;
          expect(resumesOf(world)).toEqual(["thread:early"]);
          yield* TestClock.adjust("115 seconds");
          expect(resumesOf(world)).toHaveLength(1);
          yield* tick;
          expect(resumesOf(world)).toEqual(["thread:early", "thread:late"]);
          yield* TestClock.adjust("2 minutes");
          expect(resumesOf(world)).toEqual(["thread:early", "thread:late", "thread:child"]);
        }).pipe(Effect.provide(heldWorker(world, gate.layer, DAY_MS, 3)));
      }),
  );

  it.effect("a resume a person switched on does not wait; 0 resumes all at once", () =>
    Effect.gen(function* () {
      yield* TestClock.setTime(RESET_MS);
      const world = makeWorld();
      world.live.set("thread:busy", INSTANCE);
      stopped(world, "waits", 2000, false);
      const pressed = stopped(world, "pressed", 1000, false);
      (pressed as { limitRecovery: unknown }).limitRecovery = {
        ...pressed.limitRecovery,
        requestId: "command:person",
      };
      const gate = countingGate(10);
      yield* TestClock.adjust("0 seconds").pipe(
        Effect.provide(heldWorker(world, gate.layer, DAY_MS, 1)),
      );
      expect(resumesOf(world)).toEqual(["thread:pressed"]);
      yield* tick.pipe(Effect.provide(heldWorker(world, gate.layer, DAY_MS, 0)));
      expect(resumesOf(world)).toEqual(["thread:pressed", "thread:waits"]);
    }),
  );
});

// Issue 3118: what the gate asks first of an automatic message, over a gate with free slots.
const CLAUDE = ProviderInstanceId.make("claude");
const CODEX = ProviderInstanceId.make("codex");
const NOON = Date.parse("2026-12-30T12:00:00.000Z");
const OPENS = NOON + 3_600_000;
const opensAt = DateTime.formatIso(DateTime.makeUnsafe(OPENS));
const A = ThreadId.make("thread:a");
const B = ThreadId.make("thread:b");

interface AccountThread {
  instanceId: ProviderInstanceId;
  model: string;
  running: boolean;
}

const makeAccountWorld = () => ({
  used: { session: 100, fable: 0 },
  threads: new Map<ThreadId, AccountThread>([
    [A, { instanceId: CLAUDE, model: "claude-opus-5-5", running: false }],
    [B, { instanceId: CLAUDE, model: "claude-opus-5-5", running: false }],
  ]),
  /** Threads the gate let start. */
  started: [] as Array<ThreadId | undefined>,
  /** Line keys the gate was told to drop. */
  left: [] as Array<string>,
  slotFree: true,
});
type AccountWorld = ReturnType<typeof makeAccountWorld>;

const shellOf = (id: ThreadId, thread: AccountThread) => ({
  id,
  providerInstanceId: thread.instanceId,
  modelSelection: { instanceId: thread.instanceId, model: thread.model },
  activeRunId: thread.running ? RunId.make(`run:${id}`) : null,
});

const usageWindow = (id: string, label: string, usedPercent: number) => ({
  id,
  label,
  kind: "session",
  usedPercent,
  resetsAt: opensAt,
});

const layerOf = (world: AccountWorld) =>
  SlotGate.layerAccounts.pipe(
    Layer.provideMerge(SpentAccountHold.layerOver),
    Layer.provide(LimitResumeTurn.layerOver),
    Layer.provide(
      Layer.mergeAll(
        Layer.mock(SlotGate.SlotGate)({
          acquire: (input) =>
            Effect.sync((): SlotGate.SlotAcquire => {
              if (!world.slotFree)
                return {
                  type: "refuse",
                  message: "full",
                  refusal: { type: "unread", problem: "timeout" },
                };
              world.started.push(input.intoThreadId);
              return { type: "allow", token: world.started.length };
            }),
          leave: (keys) => Effect.sync(() => void world.left.push(...keys)),
        }),
        Layer.mock(ProviderRegistry)({
          getProviders: Effect.sync(
            () =>
              [
                {
                  instanceId: CLAUDE,
                  driver: "claudeAgent",
                  displayName: "Claude 1",
                  auth: { status: "authenticated" },
                  usageLimits: {
                    windows: [
                      usageWindow("five_hour", "5-hour limit", world.used.session),
                      usageWindow("seven_day_fable", "Weekly Fable", world.used.fable),
                    ],
                  },
                },
                { instanceId: CODEX, driver: "codex", auth: { status: "authenticated" } },
              ] as never,
          ),
        }),
        Layer.mock(ThreadManagement.ThreadManagementService)({
          getThreadShell: (id) =>
            Effect.sync(() => {
              const thread = world.threads.get(id);
              return (thread === undefined ? null : shellOf(id, thread)) as never;
            }),
        }),
        Layer.mock(ActiveRunShells.ActiveRunShells)({
          read: Effect.sync(
            () =>
              ({
                threads: [...world.threads]
                  .filter(([, thread]) => thread.running)
                  .map(([id, thread]) => shellOf(id, thread)),
                archivedThreads: [],
              }) as never,
          ),
        }),
        ServerSettings.layerTest({ limitResumesPerAccount: 1 } as never),
      ),
    ),
  );

const withAccounts = <E>(
  world: AccountWorld,
  body: Effect.Effect<void, E, SlotGate.SlotGate | SpentAccountHold.SpentAccountHold>,
) =>
  TestClock.setTime(NOON).pipe(
    Effect.andThen(body.pipe(Effect.provide(Layer.fresh(layerOf(world))))),
  );

/** One ask of an automatic message to `threadId`, as its asker repeats it. */
const ask = (
  world: AccountWorld,
  threadId: ThreadId,
  over: Partial<SlotGate.SlotAcquireInput> = {},
) =>
  Effect.gen(function* () {
    const gate = yield* SlotGate.SlotGate;
    const answer = yield* gate.acquire({
      callerThreadId: threadId,
      targetInstanceId: world.threads.get(threadId)!.instanceId,
      intoThreadId: threadId,
      place: { key: `wait:${threadId}` },
      ...over,
    });
    return answer.type === "allow"
      ? "sent"
      : answer.refusal.type === "account"
        ? answer.refusal.spent === null
          ? "turn"
          : "spent"
        : "slot";
  });

describe("automatic messages and the account's usage (#3118)", () => {
  it.effect("wait for the reset, then go a few at a time, each once", () => {
    const world = makeAccountWorld();
    return withAccounts(
      world,
      Effect.gen(function* () {
        const hold = yield* SpentAccountHold.SpentAccountHold;
        assert.equal(yield* ask(world, A), "spent");
        assert.equal(yield* ask(world, B), "spent");
        // It keeps no place in the slot line, so no free slot is kept for it.
        assert.deepEqual(world.left, [`wait:${A}`, `wait:${B}`]);
        assert.deepEqual((yield* hold.waitOf(A))?.spent, {
          label: "5-hour limit",
          resetsAt: opensAt,
        });

        // An asker asks every few seconds.
        yield* TestClock.setTime(OPENS - 5_000);
        assert.equal(yield* ask(world, A), "spent");
        assert.equal(yield* ask(world, B), "spent");
        yield* TestClock.setTime(OPENS);
        assert.equal(yield* ask(world, A), "sent");
        assert.equal(yield* hold.waitOf(A), null);
        assert.equal(yield* ask(world, B), "turn");
        assert.deepEqual(yield* hold.waitOf(B), {
          type: "account",
          instanceId: CLAUDE,
          name: "Claude 1",
          spent: null,
        });
        world.threads.get(A)!.running = true;
        yield* TestClock.adjust("15 seconds");
        assert.equal(yield* ask(world, B), "turn");
        world.threads.get(A)!.running = false;
        yield* TestClock.adjust("15 seconds");
        assert.equal(yield* ask(world, B), "sent");
        assert.deepEqual(world.started, [A, B]);
      }),
    );
  });

  it.effect(
    "one goes every 2 minutes on an account that stays busy, never while it is spent",
    () => {
      const world = makeAccountWorld();
      world.threads.set(ThreadId.make("thread:busy"), {
        instanceId: CLAUDE,
        model: "claude-opus-5-5",
        running: true,
      });
      return withAccounts(
        world,
        Effect.gen(function* () {
          // Spent for longer than 2 minutes: only the time after the reset counts.
          for (const before of [180_000, 60_000, 5_000]) {
            yield* TestClock.setTime(OPENS - before);
            assert.equal(yield* ask(world, A), "spent");
            assert.equal(yield* ask(world, B), "spent");
          }
          yield* TestClock.setTime(OPENS);
          assert.equal(yield* ask(world, A), "turn");
          assert.equal(yield* ask(world, B), "turn");
          yield* TestClock.adjust("2 minutes");
          assert.equal(yield* ask(world, A), "sent");
          assert.equal(yield* ask(world, B), "turn");
          yield* TestClock.adjust("2 minutes");
          assert.equal(yield* ask(world, B), "sent");
        }),
      );
    },
  );

  it.effect("a refused slot gives the turn back to the next one", () => {
    const world = makeAccountWorld();
    return withAccounts(
      world,
      Effect.gen(function* () {
        yield* TestClock.setTime(OPENS - 5_000);
        yield* ask(world, A);
        yield* ask(world, B);
        yield* TestClock.setTime(OPENS);
        world.slotFree = false;
        assert.equal(yield* ask(world, A), "slot");
        world.slotFree = true;
        assert.equal(yield* ask(world, B), "sent");
        assert.equal(yield* ask(world, A), "turn");
      }),
    );
  });

  it.effect(
    "go at once when the usage is back early or the thread moves to another account",
    () => {
      const world = makeAccountWorld();
      return withAccounts(
        world,
        Effect.gen(function* () {
          assert.equal(yield* ask(world, A), "spent");
          assert.equal(yield* ask(world, B), "spent");
          world.threads.get(A)!.instanceId = CODEX;
          assert.equal(yield* ask(world, A), "sent");
          world.used.session = 4;
          assert.equal(yield* ask(world, B), "sent");
        }),
      );
    },
  );

  it.effect("a model's own window holds only that model", () => {
    const world = makeAccountWorld();
    world.used = { session: 20, fable: 100 };
    world.threads.get(B)!.model = "claude-fable-5-2";
    return withAccounts(
      world,
      Effect.gen(function* () {
        assert.equal(yield* ask(world, A), "sent");
        assert.equal(yield* ask(world, B), "spent");
        // A new thread's start names its model.
        const fresh = { intoThreadId: undefined, place: { key: "scheduled-run:1" } };
        assert.equal(yield* ask(world, A, { ...fresh, model: "claude-opus-5-5" }), "sent");
        assert.equal(yield* ask(world, A, { ...fresh, model: "claude-fable-5-2" }), "spent");
      }),
    );
  });

  it.effect(
    "a running thread's message queues, and a start with no place in line is not held",
    () => {
      const world = makeAccountWorld();
      world.threads.get(A)!.running = true;
      return withAccounts(
        world,
        Effect.gen(function* () {
          assert.equal(yield* ask(world, A), "sent");
          assert.equal(yield* ask(world, B, { place: undefined }), "sent");
          const sender = { key: "outside", reserveMemory: true };
          assert.equal(yield* ask(world, B, { place: sender }), "sent");
          // A handoff moves on to the next account itself, after the spent one refused it.
          assert.equal(yield* ask(world, B, { place: handoffPlace("command:1") }), "sent");
        }),
      );
    },
  );
});
