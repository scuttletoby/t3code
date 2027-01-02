import * as NodeServices from "@effect/platform-node/NodeServices";
import { describe, expect, it } from "@effect/vitest";
import {
  ServerSelfUpdateError,
  type ServerSelfUpdateProgressStage,
  ServerSettingsError,
  type ServerSelfUpdateResult,
  type TerminalMetadataStreamEvent,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";
import * as PubSub from "effect/PubSub";
import * as Ref from "effect/Ref";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";

import { makeUpdateBarrier } from "../fork/updateBarrier.ts";
import {
  AUTOMATIC_UPDATE_BY,
  makeWorkAdmissionGate,
  memoryUpdateHoldStore,
  UpdateHoldMarkerError,
  type UpdateHoldStore,
  WORK_ADMISSION_CONSUMERS,
  WorkAdmission,
  type WorkAdmissionGate,
} from "../workAdmission.ts";
import { ServiceLauncherRejectedError } from "./serviceLauncherClient.ts";
import {
  activityReason,
  afterCheck,
  afterFailure,
  afterProbe,
  AUTO_UPDATE_CHECK_INTERVAL_MS,
  AUTO_UPDATE_FAILURE_BACKOFF_MS,
  AUTO_UPDATE_FIRST_CHECK_DELAY_MS,
  AUTO_UPDATE_MAX_HOLD_MS,
  AUTO_UPDATE_MAX_QUIET_WAIT_MS,
  AUTO_UPDATE_QUIET_POLL_MS,
  decideRelease,
  hookReason,
  initialAutoUpdateState,
  type LauncherRecord,
  makeActivityBreakdown,
  busyThread,
  makeAutoUpdater,
  nextAutoUpdateStep,
  noActivity,
  readLauncherRecord,
  runningTerminalCommands,
  threadActivity,
  AUTO_UPDATE_UNCONFIRMED_GRACE_MS,
} from "./autoUpdate.ts";
import { SERVICE_LAUNCHER_PROTOCOL } from "./serviceProtocol.ts";

const CURRENT = "0.1.9-fork.1";
const TARGET = "0.1.9-fork.2";

const outcome = (status: "committed" | "rolled-back" | "failed", id = "update-1") => ({
  id,
  fromVersion: CURRENT,
  targetVersion: TARGET,
  status,
  reason: `${status}-reason`,
});
const pending = {
  id: "update-2",
  fromVersion: CURRENT,
  targetVersion: TARGET,
  dbPath: "/data/state.sqlite",
  status: "pending" as const,
};

describe("decideRelease", () => {
  const decide = (candidate: string | undefined, current = CURRENT) =>
    decideRelease({ current, candidate, lastUpdate: undefined, backedOffFailureId: undefined });

  it.each([
    { current: "0.1.9-fork.1", candidate: "0.1.9-fork.2", expected: "0.1.9-fork.2" },
    { current: "0.1.9-fork.3", candidate: "0.1.10-fork.1", expected: "0.1.10-fork.1" },
    { current: "0.1.9", candidate: "0.1.10", expected: "0.1.10" },
    { current: "0.1.9-fork.2", candidate: "0.1.9-fork.2", expected: undefined },
    { current: "0.1.9-fork.2", candidate: "0.1.9-fork.1", expected: undefined },
    { current: "0.1.9", candidate: "0.1.10-nightly.20261112.1", expected: undefined },
    { current: "0.1.9", candidate: "latest", expected: undefined },
    { current: "0.1.9", candidate: undefined, expected: undefined },
  ])("$current -> $candidate", ({ current, candidate, expected }) => {
    const decision = decide(candidate, current);
    expect(decision.type === "offer" ? decision.version : undefined).toBe(expected);
  });

  it("skips the release the launcher rolled back, but not a newer one", () => {
    const lastUpdate = outcome("rolled-back");
    expect(
      decideRelease({ current: CURRENT, candidate: TARGET, lastUpdate, backedOffFailureId: "x" }),
    ).toEqual({ type: "skip-rolled-back", version: TARGET, reason: "rolled-back-reason" });
    expect(
      decideRelease({
        current: CURRENT,
        candidate: "0.1.9-fork.3",
        lastUpdate,
        backedOffFailureId: undefined,
      }),
    ).toEqual({ type: "offer", version: "0.1.9-fork.3" });
  });

  it("backs off once from a failed attempt, then offers the release again", () => {
    const lastUpdate = outcome("failed", "failed-1");
    expect(
      decideRelease({
        current: CURRENT,
        candidate: TARGET,
        lastUpdate,
        backedOffFailureId: undefined,
      }),
    ).toEqual({
      type: "back-off-failed",
      version: TARGET,
      updateId: "failed-1",
      reason: "failed-reason",
    });
    expect(
      decideRelease({
        current: CURRENT,
        candidate: TARGET,
        lastUpdate,
        backedOffFailureId: "failed-1",
      }),
    ).toEqual({ type: "offer", version: TARGET });
  });

  it("does not offer while the launcher has an update pending", () => {
    expect(
      decideRelease({
        current: CURRENT,
        candidate: TARGET,
        lastUpdate: pending,
        backedOffFailureId: undefined,
      }).type,
    ).toBe("launcher-busy");
  });
});

it.layer(NodeServices.layer)("readLauncherRecord", (it) => {
  it.effect("reads rolled-back and failed records, and reports a file it cannot use", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const dir = yield* fs.makeTempDirectoryScoped();
      const file = path.join(dir, "service-state.json");
      const write = (update: unknown) =>
        fs.writeFileString(
          file,
          JSON.stringify({ protocol: SERVICE_LAUNCHER_PROTOCOL, activeVersion: CURRENT, update }),
        );

      expect(yield* readLauncherRecord(fs, file)).toEqual({ type: "none" });
      yield* write(outcome("rolled-back"));
      expect(yield* readLauncherRecord(fs, file)).toEqual({
        type: "update",
        update: outcome("rolled-back"),
      });
      yield* write(outcome("failed"));
      expect(yield* readLauncherRecord(fs, file)).toEqual({
        type: "update",
        update: outcome("failed"),
      });
      yield* fs.writeFileString(file, "{ not json");
      expect((yield* readLauncherRecord(fs, file)).type).toBe("unreadable");
    }).pipe(Effect.scoped),
  );
});

describe("threadActivity", () => {
  const run = (status: string, extra: Record<string, unknown> = {}) =>
    ({ id: `run-${status}`, ordinal: 1, status, ...extra }) as never;
  const projection = (
    input: {
      readonly runs?: ReadonlyArray<never>;
      readonly runtimeRequests?: ReadonlyArray<never>;
      readonly providerThreads?: ReadonlyArray<never>;
      readonly turnItems?: ReadonlyArray<never>;
    } = {},
  ) => ({
    thread: { activeProviderThreadId: null } as never,
    runs: input.runs ?? [],
    runtimeRequests: input.runtimeRequests ?? [],
    providerThreads: input.providerThreads ?? [],
    turnItems: input.turnItems ?? [],
  });

  it("counts waiting, preparing, starting and running runs as busy", () => {
    for (const status of ["preparing", "starting", "running", "waiting"]) {
      expect(threadActivity(projection({ runs: [run(status)] })).activeRuns).toBe(1);
    }
    expect(threadActivity(projection({ runs: [run("completed")] }))).toEqual(noActivity);
    expect(threadActivity(projection({ runs: [run("rolled_back")] }))).toEqual(noActivity);
  });

  it("counts unheld queued runs, not held ones", () => {
    expect(threadActivity(projection({ runs: [run("queued")] })).queuedRuns).toBe(1);
    expect(
      threadActivity(projection({ runs: [run("queued", { queueHeld: true })] })).queuedRuns,
    ).toBe(0);
  });

  it("counts pending approvals and questions", () => {
    const requests = [{ status: "pending" }, { status: "resolved" }] as never[];
    expect(threadActivity(projection({ runtimeRequests: requests })).pendingRequests).toBe(1);
  });

  it("counts background work the way upstream does, for every provider", () => {
    // A Codex-style command left running after its turn completed: a turn item, no roster.
    const codexCommand = {
      id: "item-1",
      type: "command_execution",
      status: "running",
      title: "npm run build",
      nativeItemRef: null,
      input: "npm run build",
    } as never;
    expect(
      threadActivity(projection({ runs: [run("completed")], turnItems: [codexCommand] }))
        .backgroundTasks,
    ).toBe(1);
    // A Claude-style roster on the provider thread.
    const roster = {
      id: "pt-1",
      pendingBackgroundTasks: [{ taskId: "bg-1", kind: "command" }],
    } as never;
    expect(
      threadActivity(projection({ runs: [run("completed")], providerThreads: [roster] }))
        .backgroundTasks,
    ).toBe(1);
  });
});

describe("busyThread", () => {
  const roster = [
    { id: "pt-1", pendingBackgroundTasks: [{ taskId: "bg-1", kind: "command" }] },
  ] as never;
  const build = {
    id: "item-1",
    type: "command_execution",
    status: "running",
    title: "npm run build",
    nativeItemRef: { nativeId: "bg-1" },
    input: "npm run build",
  } as never;
  const entry = (
    runs: ReadonlyArray<string>,
    options: {
      readonly activeProviderThreadId?: string;
      readonly providerThreads?: ReadonlyArray<never>;
      readonly turnItems?: ReadonlyArray<never>;
    } = {},
  ) =>
    busyThread("thread-a", {
      thread: {
        title: "Thread A",
        activeProviderThreadId: options.activeProviderThreadId ?? null,
      } as never,
      runs: runs.map((status, ordinal) => ({ id: `run-${ordinal}`, ordinal, status })) as never,
      runtimeRequests: [],
      providerThreads: options.providerThreads ?? roster,
      turnItems: options.turnItems ?? [build],
    });

  it("counts open background work whatever the turn does and whichever provider thread runs it", () => {
    expect(entry(["running"])).toEqual({
      threadId: "thread-a",
      activeRuns: 1,
      queuedRuns: 0,
      pendingRequests: 0,
      backgroundTasks: 1,
      // The roster task and its turn item are one task.
      openBackgroundTasks: 1,
      title: "Thread A",
      remoteDelegates: 0,
      backgroundWork: [{ kind: "command" }],
    });
    expect(entry(["completed", "queued"])).toMatchObject({
      queuedRuns: 1,
      backgroundTasks: 1,
      openBackgroundTasks: 1,
    });
    expect(entry(["completed"], { activeProviderThreadId: "pt-1" })).toMatchObject({
      backgroundTasks: 1,
      openBackgroundTasks: 1,
    });
    // Settled, with the build in an older provider session while a newer one is active.
    expect(
      entry(["completed"], {
        activeProviderThreadId: "pt-2",
        providerThreads: [...roster, { id: "pt-2", pendingBackgroundTasks: [] }] as never,
        turnItems: [],
      }),
    ).toMatchObject({ backgroundTasks: 1, openBackgroundTasks: 1 });
    // After a provider hand-off or a scheduled fresh run the old provider thread keeps its session and
    // its build running while a new provider thread is active: the build still counts.
    expect(
      entry(["running"], {
        activeProviderThreadId: "pt-2",
        providerThreads: [...roster, { id: "pt-2", pendingBackgroundTasks: [] }] as never,
        turnItems: [],
      }),
    ).toMatchObject({ activeRuns: 1, openBackgroundTasks: 1 });
  });

  it("leaves tasks delegated to another machine out of the busy counts and names the local work", () => {
    const task = (id: string, extra: Record<string, unknown>) => ({
      id: `item-${id}`,
      type: "subagent",
      status: "running",
      title: null,
      nativeItemRef: null,
      origin: "app_owned",
      subagentId: id,
      prompt: `Task ${id}`,
      ...extra,
    });
    // Settled: the parent waits only for its tasks' results.
    const settled = entry(["completed"], {
      providerThreads: [],
      turnItems: [
        task("on-box", {
          childThreadId: null,
          remoteChild: { environmentId: "env-box", threadId: "thread-there" },
        }),
        build,
      ] as never,
    });
    expect(settled).toMatchObject({
      backgroundTasks: 1,
      openBackgroundTasks: 1,
      remoteDelegates: 1,
      backgroundWork: [{ kind: "command", description: "npm run build" }],
    });
    // A task whose child thread runs here still counts.
    expect(
      entry(["completed"], {
        providerThreads: [],
        turnItems: [task("here", { childThreadId: "thread-child" })] as never,
      }),
    ).toMatchObject({
      backgroundTasks: 1,
      remoteDelegates: 0,
      backgroundWork: [{ kind: "subagent", description: "Task here" }],
    });
  });
});

describe("activityReason", () => {
  it("is null only when nothing is working", () => {
    expect(activityReason(noActivity)).toBeNull();
    expect(activityReason({ ...noActivity, activeRuns: 1 })).toBe("1 running turn");
    expect(activityReason({ ...noActivity, pendingRequests: 2, backgroundTasks: 1 })).toBe(
      "2 pending approval or questions, 1 background task",
    );
    expect(activityReason({ ...noActivity, queuedRuns: 1, terminalCommands: 2 })).toBe(
      "1 queued turn, 2 running terminal commands",
    );
  });
});

describe("hookReason", () => {
  it("allows only a clean exit", () => {
    expect(hookReason({ code: 0, stdout: "ok", stderr: "", timedOut: false })).toBeNull();
    expect(
      hookReason({ code: 1, stdout: "\n  deploy running  \nmore", stderr: "", timedOut: false }),
    ).toBe("the quiet hook said not now: deploy running");
    expect(hookReason({ code: 3, stdout: "", stderr: "busy", timedOut: false })).toBe(
      "the quiet hook said not now: busy",
    );
    expect(hookReason({ code: 1, stdout: "", stderr: "", timedOut: false })).toBe(
      "the quiet hook said not now",
    );
    expect(hookReason({ code: null, stdout: "", stderr: "", timedOut: true })).toBe(
      "the quiet hook did not answer in time",
    );
    expect(hookReason({ error: "ProcessSpawnError" })).toBe(
      "the quiet hook could not run (ProcessSpawnError)",
    );
  });
});

describe("auto-update schedule", () => {
  const start = 1_000_000;

  it("checks first after the startup delay, then hourly when nothing is newer", () => {
    const state = initialAutoUpdateState(start);
    expect(nextAutoUpdateStep(state, start)).toEqual({ type: "none" });
    const due = start + AUTO_UPDATE_FIRST_CHECK_DELAY_MS;
    expect(nextAutoUpdateStep(state, due)).toEqual({ type: "check" });
    const after = afterCheck(due, undefined);
    expect(after).toEqual({ phase: "idle", nextCheckAt: due + AUTO_UPDATE_CHECK_INTERVAL_MS });
  });

  it("waits for quiet once a minute, then updates", () => {
    const waiting = afterCheck(start, TARGET);
    expect(nextAutoUpdateStep(waiting, start)).toEqual({ type: "probe", version: TARGET });
    if (waiting.phase !== "waiting") throw new Error("expected waiting");
    const busy = afterProbe(waiting, start, "1 running turn");
    expect(busy.outcome).toBe("wait");
    expect(nextAutoUpdateStep(busy.state, start + 1)).toEqual({ type: "none" });
    expect(nextAutoUpdateStep(busy.state, start + AUTO_UPDATE_QUIET_POLL_MS)).toEqual({
      type: "probe",
      version: TARGET,
    });
    if (busy.state.phase !== "waiting") throw new Error("expected waiting");
    expect(afterProbe(busy.state, start + AUTO_UPDATE_QUIET_POLL_MS, null).outcome).toBe("update");
  });

  it("never forces: a bounded wait gives up until the next check", () => {
    const waiting = afterCheck(start, TARGET);
    if (waiting.phase !== "waiting") throw new Error("expected waiting");
    const late = start + AUTO_UPDATE_MAX_QUIET_WAIT_MS;
    const gaveUp = afterProbe(waiting, late, "1 running turn");
    expect(gaveUp.outcome).toBe("give-up");
    expect(gaveUp.state).toEqual({
      phase: "idle",
      nextCheckAt: late + AUTO_UPDATE_CHECK_INTERVAL_MS,
    });
    // Quiet at the bound still updates.
    expect(afterProbe(waiting, late, null).outcome).toBe("update");
  });

  it("backs off after a failed install, longer than a normal check", () => {
    const failed = afterFailure(start);
    expect(failed).toEqual({ phase: "idle", nextCheckAt: start + AUTO_UPDATE_FAILURE_BACKOFF_MS });
    expect(AUTO_UPDATE_FAILURE_BACKOFF_MS).toBeGreaterThan(AUTO_UPDATE_CHECK_INTERVAL_MS);
    expect(nextAutoUpdateStep(failed, start + AUTO_UPDATE_CHECK_INTERVAL_MS)).toEqual({
      type: "none",
    });
    expect(nextAutoUpdateStep(failed, start + AUTO_UPDATE_FAILURE_BACKOFF_MS)).toEqual({
      type: "check",
    });
  });
});

/** A gate as the server builds it: a marker store, and every consumer admits through it. */
const activeGate = Effect.fn("test.activeGate")(function* (
  marker?: UpdateHoldStore,
  consumers: ReadonlyArray<(typeof WORK_ADMISSION_CONSUMERS)[number]> = WORK_ADMISSION_CONSUMERS,
) {
  const gate = yield* makeWorkAdmissionGate({ marker: marker ?? (yield* memoryUpdateHoldStore) });
  for (const consumer of consumers) yield* gate.register(consumer);
  // Startup has started whatever the last update held.
  yield* gate.finishHeldWork;
  return gate;
});

const toolCall = (title: string, startedAt: number) => ({
  id: `item-${title}`,
  type: "command_execution",
  status: "running",
  title,
  runId: "run-1",
  nativeItemRef: null,
  startedAt: DateTime.makeUnsafe(startedAt),
});
/** A Claude thread in a turn: with no item it is between two steps. */
const threadWith = (threadId: string, turnItems: ReadonlyArray<unknown>) => ({
  thread: { id: threadId, title: threadId, activeProviderThreadId: null },
  runs: [
    {
      id: "run-1",
      status: "running",
      providerThreadId: "pt-1",
      requestedAt: DateTime.makeUnsafe(0),
      startedAt: DateTime.makeUnsafe(0),
    },
  ],
  runtimeRequests: [],
  providerThreads: [{ id: "pt-1", driver: "claudeAgent", nativeThreadRef: null }],
  turnItems,
});

/** The real update loop and barrier around a fake launcher, thread state, hook and self-update. */
const makeWorld = Effect.fn("test.makeWorld")(function* (
  options: {
    readonly bootService?: boolean;
    readonly gate?: WorkAdmissionGate;
    readonly marker?: Effect.Success<typeof memoryUpdateHoldStore>;
    /**
     * What the launcher does when asked: accept, refuse, or take the request without the answer
     * coming back (the 30 s reply timeout), with or without its record then showing it pending.
     */
    readonly launcher?: "accepts" | "rejects" | "answer-lost" | "answer-lost-then-pending";
    /** Fails the update before any stage, like the Update button's update already running. */
    readonly refuseBeforeStart?: boolean;
    /** `updateCommand` is set: that program installs updates here. */
    readonly updateCommand?: string;
    /** Every read of the settings fails, like a settings file the server cannot read. */
    readonly settingsUnreadable?: boolean;
  } = {},
) {
  const marker = options.marker ?? (yield* memoryUpdateHoldStore);
  const gate = options.gate ?? (yield* activeGate(marker));
  /** What runs in each thread, as the store has it; `threadChanged` commits one with its event. */
  const threads = yield* Ref.make<Record<string, unknown>>({});
  const committed = yield* PubSub.unbounded<{ readonly event: unknown }>();
  const threadChanged = (threadId: string, items: ReadonlyArray<unknown>) =>
    Ref.update(threads, (all) => ({ ...all, [threadId]: threadWith(threadId, items) })).pipe(
      Effect.andThen(
        PubSub.publish(committed, {
          event: { type: "turn-item.updated", threadId, payload: { status: "completed" } },
        }),
      ),
    );
  const barrier = makeUpdateBarrier({
    gate,
    projections: {
      getRecoveryThreadIds: () => Ref.get(threads).pipe(Effect.map(Object.keys)),
      getRuntimeRecoveryProjection: (threadId: string) =>
        Ref.get(threads).pipe(Effect.map((all) => all[threadId])),
    } as never,
    outbox: { get: () => Effect.succeedNone } as never,
    events: {
      latestSequence: () => Effect.succeed(0),
      stream: () => Stream.fromPubSub(committed),
    } as never,
  });
  const resets = yield* Ref.make(0);
  const terminals = yield* Ref.make<string | null>(null);
  /** Terminal commands at the last check, right before the handoff. */
  const terminalsAtInstall = yield* Ref.make<string | null>(null);
  const hook = yield* Ref.make<string | null>(null);
  const hookAtInstall = yield* Ref.make<string | null>(null);
  const installing = yield* Ref.make(false);
  const record = yield* Ref.make<LauncherRecord>({ type: "none" });
  const release = yield* Ref.make<string | undefined>(TARGET);
  const enabled = yield* Ref.make(true);
  /** The setting as read at the last check, right before the handoff. */
  const enabledAtInstall = yield* Ref.make(true);
  const calls = yield* Ref.make<Array<string>>([]);
  const note = (call: string) => Ref.update(calls, (all) => [...all, call]);

  const update = (
    input: { readonly targetVersion: string },
    report?: (stage: ServerSelfUpdateProgressStage) => Effect.Effect<void, ServerSelfUpdateError>,
    onHandoffAccepted?: () => Effect.Effect<void>,
  ): Effect.Effect<ServerSelfUpdateResult, ServerSelfUpdateError> =>
    Effect.gen(function* () {
      yield* note(`update ${input.targetVersion}`);
      if (options.refuseBeforeStart) {
        return yield* new ServerSelfUpdateError({
          reason: "A server update is already in progress.",
        });
      }
      yield* report?.("downloading") ?? Effect.void;
      yield* Ref.set(installing, true);
      yield* report?.("installing") ?? Effect.void;
      const launcher = options.launcher ?? "accepts";
      if (launcher === "rejects") {
        return yield* new ServerSelfUpdateError({
          reason: "Another server update is pending.",
          cause: new ServiceLauncherRejectedError({
            targetVersion: input.targetVersion,
            reason: "Another server update is pending.",
          }),
        });
      }
      if (launcher !== "accepts") {
        yield* note("launcher asked");
        if (launcher === "answer-lost-then-pending") {
          yield* Ref.set(record, { type: "update", update: pending });
        }
        return yield* new ServerSelfUpdateError({
          reason: "Could not ask the service launcher to activate the prepared update.",
          cause: new Error("timed out waiting for the launcher"),
        });
      }
      yield* note("handoff accepted");
      yield* Ref.set(record, { type: "update", update: pending });
      yield* onHandoffAccepted?.() ?? Effect.void;
      return { targetVersion: input.targetVersion, method: "boot-service" as const };
    }).pipe(Effect.ensuring(Ref.set(installing, false)));

  const updater = yield* makeAutoUpdater({
    currentVersion: CURRENT,
    bootService: options.bootService ?? true,
    gate,
    preferences: Effect.all([
      Ref.get(installing),
      Ref.get(enabled),
      Ref.get(enabledAtInstall),
    ]).pipe(
      Effect.map(([staging, enabledNow, enabledLate]) => (staging ? enabledLate : enabledNow)),
      Effect.map((automaticUpdates) => ({
        automaticUpdates,
        automaticUpdatesQuietCommand: "/usr/local/bin/quiet",
        updateCommand: options.updateCommand ?? "",
      })),
      Effect.andThen((preferences) =>
        options.settingsUnreadable
          ? Effect.fail(
              new ServerSettingsError({
                settingsPath: "/test/settings.json",
                operation: "read-file",
              }),
            )
          : Effect.succeed(preferences),
      ),
    ),
    newestRelease: Ref.get(release),
    launcherRecord: Ref.get(record),
    barrier,
    activity: Effect.gen(function* () {
      const active = Object.keys(yield* Ref.get(threads)).length;
      if (active > 0) return active + " running turn";
      yield* note("terminals");
      return yield* Ref.get((yield* Ref.get(installing)) ? terminalsAtInstall : terminals);
    }),
    askHook: () =>
      Effect.gen(function* () {
        yield* note("hook");
        return (yield* Ref.get(installing)) ? yield* Ref.get(hookAtInstall) : yield* Ref.get(hook);
      }),
    update,
    resetAfterDroppedHandoff: Ref.update(resets, (count) => count + 1),
  });
  const at = (ms: number) => TestClock.setTime(ms).pipe(Effect.andThen(updater.tick));
  return {
    ...updater,
    gate,
    marker,
    barrier,
    threads,
    threadChanged,
    finish: Ref.set(threads, {}),
    resets: Ref.get(resets),
    terminals,
    terminalsAtInstall,
    hook,
    hookAtInstall,
    record,
    release,
    enabled,
    enabledAtInstall,
    calls: Ref.get(calls),
    clearCalls: Ref.set(calls, []),
    at,
  };
});

const DUE = AUTO_UPDATE_FIRST_CHECK_DELAY_MS;
/** Lets the forked fibers run until they wait. */
const settle = Effect.yieldNow.pipe(Effect.repeat({ times: 100 }));

describe("auto-update loop", () => {
  it.effect("updates once the hook agrees and every run is paused, and leaves the barrier up", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld();
      yield* world.at(DUE);
      expect((yield* world.state).phase).toBe("waiting");
      yield* world.clearCalls;
      yield* world.at(DUE + 1);
      expect(yield* world.calls).toEqual([
        "hook",
        "terminals",
        `update ${TARGET}`,
        // Asked again right before the barrier goes up.
        "hook",
        "terminals",
        "terminals",
        "handoff accepted",
      ]);
      expect(yield* world.state).toEqual({
        phase: "handed-off",
        version: TARGET,
        since: DUE + 1,
        confirmed: true,
      });
      expect(yield* world.gate.isHeld).toBe(true);
      // The marker tells the next startup what waited for the restart, and whose barrier to lift.
      const raisedAt = DateTime.formatIso(DateTime.makeUnsafe(DUE + 1));
      expect(yield* world.marker.current).toEqual({
        heldAt: raisedAt,
        targetVersion: TARGET,
        barrier: { by: AUTOMATIC_UPDATE_BY, targetVersion: TARGET, raisedAt },
      });
    }),
  );

  it.effect("holds new work from the last check until exit", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld();
      yield* world.at(DUE);
      yield* world.at(DUE + 1);
      const started = yield* Ref.make(false);
      const fiber = yield* Effect.forkChild(world.gate.admit(Ref.set(started, true)));
      for (let i = 0; i < 10; i++) yield* Effect.yieldNow;
      expect(yield* Ref.get(started)).toBe(false);
      // Still pending at the launcher: the hold stays, whatever the settings say.
      yield* Ref.set(world.enabled, false);
      yield* world.at(DUE + AUTO_UPDATE_QUIET_POLL_MS * 5);
      for (let i = 0; i < 10; i++) yield* Effect.yieldNow;
      expect(yield* Ref.get(started)).toBe(false);
      yield* Fiber.interrupt(fiber);
    }),
  );

  it.effect(
    "opens the gate again when the launcher drops the handoff and the server lives on",
    () =>
      Effect.gen(function* () {
        const world = yield* makeWorld();
        yield* world.at(DUE);
        yield* world.at(DUE + 1);
        expect(yield* world.gate.isHeld).toBe(true);
        yield* Ref.set(world.record, { type: "update", update: outcome("failed", "update-2") });
        const later = DUE + 2 * AUTO_UPDATE_QUIET_POLL_MS;
        yield* world.at(later);
        expect(yield* world.gate.isHeld).toBe(false);
        expect(yield* world.state).toEqual(afterFailure(later));
        // Work released here starts now, not again after some later restart.
        expect(yield* world.marker.current).toBeUndefined();
        // The next update (the button's or an automatic one) may start.
        expect(yield* world.resets).toBe(1);
      }),
  );

  it.effect("waits while any agent runs and installs on the next poll once idle", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld();
      yield* world.threadChanged("thread-a", [toolCall("npm test", DUE)]);

      yield* world.at(DUE);
      yield* world.at(DUE + 1);
      // Never raises the barrier or stages while an agent is running.
      expect(yield* world.barrier.status).toMatchObject({ raised: false });
      expect(yield* world.calls).not.toContain("handoff accepted");
      expect(yield* world.state).toMatchObject({
        phase: "waiting",
        lastReason: "1 running turn",
      });
      yield* world.threadChanged("thread-a", []);
      yield* world.at(DUE + 1 + AUTO_UPDATE_QUIET_POLL_MS);
      expect(yield* world.gate.isHeld).toBe(false);
      yield* world.finish;
      yield* world.at(DUE + 1 + 2 * AUTO_UPDATE_QUIET_POLL_MS);
      expect(yield* world.calls).toContain("handoff accepted");
      expect((yield* world.state).phase).toBe("handed-off");
      expect((yield* world.barrier.status).raised).toBe(true);
    }),
  );

  it.effect("gives up waiting after 2 hours of busy agents and checks again later", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld();
      yield* world.threadChanged("thread-a", [toolCall("long build", DUE)]);
      yield* world.at(DUE);
      yield* world.at(DUE + 1);
      expect(yield* world.gate.isHeld).toBe(false);
      expect((yield* world.state).phase).toBe("waiting");
      yield* world.at(DUE + 2 * 60 * 60_000 + 1);
      expect((yield* world.state).phase).toBe("idle");
      expect(yield* world.gate.isHeld).toBe(false);
    }),
  );

  it.effect(
    "respects an active Not now put-off for an hour and rejects Not now after handoff",
    () =>
      Effect.gen(function* () {
        const world = yield* makeWorld();
        // Raise and immediately end a barrier to record a user's Not now put-off.
        yield* TestClock.setTime(DUE);
        const raised = yield* world.barrier.raise({
          by: AUTOMATIC_UPDATE_BY,
          targetVersion: TARGET,
        });
        expect(raised.state).toBe("raised");
        if (raised.state === "raised") {
          expect(yield* world.barrier.endPause(raised.barrier.raisedAt)).toMatchObject({
            state: "ended",
          });
        }
        yield* world.at(DUE);
        yield* world.clearCalls;
        for (const minutes of [1, 2, 58]) {
          yield* world.at(DUE + minutes * 60_000);
          expect(yield* world.gate.isHeld).toBe(false);
        }
        // Not even staged again meanwhile.
        expect(yield* world.calls).toEqual([]);
        yield* world.at(DUE + 61 * 60_000);
        expect((yield* world.state).phase).toBe("handed-off");
        // Handed over: too late, for as long as the launcher keeps the restart pending.
        yield* world.at(DUE + 90 * 60_000);
        const next = (yield* world.gate.barrier)!;
        expect(yield* world.barrier.endPause(next.raisedAt)).toEqual({ state: "tooLate" });
      }),
  );

  it.effect(
    "the start after its update lifts its barrier and starts held work; another's stays",
    () =>
      Effect.gen(function* () {
        for (const by of [AUTOMATIC_UPDATE_BY, "t3-golive 1"]) {
          const marker = yield* memoryUpdateHoldStore;
          const raisedAt = DateTime.formatIso(yield* DateTime.now);
          const barrier = { by, targetVersion: TARGET, raisedAt };
          yield* marker.write({ heldAt: raisedAt, targetVersion: TARGET, barrier });
          const gate = yield* makeWorkAdmissionGate({ marker });
          const starts = yield* Ref.make(0);
          yield* gate.setHeldWorkStarter(Ref.update(starts, (count) => count + 1));
          yield* gate.heldForUpdate;
          expect(yield* gate.isHeld).toBe(true);
          yield* gate.startHeldWork;
          const own = by === AUTOMATIC_UPDATE_BY;
          expect([yield* gate.isHeld, yield* Ref.get(starts)]).toEqual([!own, own ? 1 : 0]);
        }
      }),
  );

  it.effect(
    "never runs automatic updates when updateCommand is set (another tool updates here)",
    () =>
      Effect.gen(function* () {
        const world = yield* makeWorld({ updateCommand: "/opt/kit/update" });
        yield* world.at(DUE);
        yield* world.at(DUE + 1);
        expect(yield* world.calls).toEqual([]);
        expect(yield* world.gate.isHeld).toBe(false);
        expect((yield* world.state).phase).toBe("idle");
      }),
  );

  it.effect("waits, holding nothing, when a terminal command started while staging", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld();
      yield* Ref.set(world.terminalsAtInstall, "1 running terminal command");
      yield* world.at(DUE);
      yield* world.at(DUE + 1);
      expect((yield* world.calls).includes("handoff accepted")).toBe(false);
      const state = yield* world.state;
      expect(state.phase === "waiting" && state.lastReason).toBe("1 running terminal command");
      expect(yield* world.gate.isHeld).toBe(false);
    }),
  );

  it.effect("re-asks the hook right before the handoff", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld();
      yield* Ref.set(world.hookAtInstall, "the quiet hook said not now: deploy");
      yield* world.at(DUE);
      yield* world.at(DUE + 1);
      expect((yield* world.calls).includes("handoff accepted")).toBe(false);
      expect((yield* world.state).phase).toBe("waiting");
      expect(yield* world.gate.isHeld).toBe(false);
    }),
  );

  it.effect("stops at the handoff when the setting was turned off while staging", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld();
      yield* Ref.set(world.enabledAtInstall, false);
      yield* world.at(DUE);
      yield* world.at(DUE + 1);
      expect((yield* world.calls).includes("handoff accepted")).toBe(false);
      expect(yield* world.gate.isHeld).toBe(false);
    }),
  );

  it.effect.each(["finished", "between calls"] as const)(
    "rechecks admitted work after closing the gate when the turn is %s",
    (turn) =>
      Effect.gen(function* () {
        const world = yield* makeWorld();
        const { gate } = world;
        const admitted = yield* Deferred.make<void>();
        const fiber = yield* Effect.forkChild(
          gate.admit(Deferred.succeed(admitted, undefined).pipe(Effect.andThen(Effect.never))),
        );
        yield* Deferred.await(admitted);
        yield* world.at(DUE);
        const updating = yield* Effect.forkChild(world.at(DUE + 1));
        yield* settle;
        yield* TestClock.adjust("1 minute");
        expect(yield* gate.isHeld).toBe(true);
        expect((yield* world.calls).includes("handoff accepted")).toBe(false);
        // Admission can finish while the turn it launched is between tool calls.
        // The barrier can pause it, but an automatic update still needs an idle server.
        if (turn === "between calls") yield* world.threadChanged("late", []);
        yield* Fiber.interrupt(fiber);
        yield* TestClock.adjust("1 second");
        yield* Fiber.join(updating);
        if (turn === "between calls") {
          expect(yield* world.calls).not.toContain("handoff accepted");
          expect(yield* world.state).toMatchObject({
            phase: "waiting",
            lastReason: "1 running turn",
          });
          expect(yield* gate.isHeld).toBe(false);
          expect(yield* world.marker.current).toBeUndefined();
          yield* world.finish;
          yield* TestClock.adjust(AUTO_UPDATE_QUIET_POLL_MS);
          yield* world.tick;
        }
        yield* world.tick;
        expect((yield* world.calls).filter((call) => call === "handoff accepted")).toHaveLength(1);
        expect(yield* gate.isHeld).toBe(true);
      }),
  );

  it.effect("opens the gate again when the launcher rejects the handoff", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld({ launcher: "rejects" });
      yield* world.at(DUE);
      yield* world.at(DUE + 1);
      expect(yield* world.gate.isHeld).toBe(false);
      expect(yield* world.state).toEqual(afterFailure(DUE + 1));
      expect(yield* world.marker.current).toBeUndefined();
    }),
  );

  it.effect("waits a minute, not six hours, when the Update button's update is running", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld({ refuseBeforeStart: true });
      yield* world.at(DUE);
      yield* world.at(DUE + 1);
      const state = yield* world.state;
      expect(state.phase).toBe("waiting");
      expect(nextAutoUpdateStep(state, DUE + 1 + AUTO_UPDATE_QUIET_POLL_MS).type).toBe("probe");
    }),
  );

  it.effect("waits while a terminal command runs and never calls the update", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld();
      yield* Ref.set(world.terminals, "1 running terminal command");
      yield* world.at(DUE);
      for (let minute = 1; minute <= 5; minute++) {
        yield* world.at(DUE + minute * AUTO_UPDATE_QUIET_POLL_MS);
      }
      expect((yield* world.calls).some((call) => call.startsWith("update"))).toBe(false);
    }),
  );

  it.effect("runs only for a background service whose work all goes through the gate", () =>
    Effect.gen(function* () {
      // The default when nothing provides the server's gate.
      const passThrough = yield* WorkAdmission;
      // All four start on the same clock, so each is due at the same times.
      const desktop = yield* makeWorld({ bootService: false });
      const ungated = yield* makeWorld({ gate: passThrough });
      // Recovery built on some other gate: held work would be cancelled at the restart.
      const partly = yield* makeWorld({
        gate: yield* activeGate(undefined, ["outbox", "thread-launch"]),
      });
      const service = yield* makeWorld();
      for (const world of [desktop, ungated, partly, service]) {
        yield* world.at(DUE);
        yield* world.at(DUE + 1);
      }
      expect(yield* desktop.calls).toEqual([]);
      expect(yield* ungated.calls).toEqual([]);
      expect(yield* partly.calls).toEqual([]);
      // The same steps do update a background service with an enforcing gate.
      expect(yield* service.calls).toContain(`update ${TARGET}`);
    }),
  );

  it.effect("does nothing while the settings cannot be read", () =>
    Effect.gen(function* () {
      // Fork: an unreadable settings file never counts as "on" (forkDefaults.ts pins the switch off).
      const unreadable = yield* makeWorld({ settingsUnreadable: true });
      const readable = yield* makeWorld();
      const before = yield* unreadable.state;
      for (const world of [unreadable, readable]) {
        yield* world.at(DUE);
        yield* world.at(DUE + 1);
      }
      expect(yield* unreadable.state).toEqual(before);
      expect(yield* unreadable.calls).toEqual([]);
      expect(yield* unreadable.gate.isHeld).toBe(false);
      // The same steps do update when the settings can be read.
      expect(yield* readable.calls).toContain(`update ${TARGET}`);
    }),
  );

  it.effect("skips a rolled-back release and backs off from a failed one", () =>
    Effect.gen(function* () {
      const rolledBack = yield* makeWorld();
      const failed = yield* makeWorld();
      yield* Ref.set(rolledBack.record, { type: "update", update: outcome("rolled-back") });
      yield* rolledBack.at(DUE);
      expect(yield* rolledBack.state).toEqual(afterCheck(DUE, undefined));

      yield* Ref.set(failed.record, { type: "update", update: outcome("failed") });
      yield* failed.at(DUE);
      expect(yield* failed.state).toEqual(afterFailure(DUE));
      // After the back-off the same release is tried again.
      yield* failed.at(DUE + AUTO_UPDATE_FAILURE_BACKOFF_MS);
      expect((yield* failed.state).phase).toBe("waiting");
    }),
  );

  it.effect("does not update when the launcher state cannot be read", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld();
      yield* Ref.set(world.record, { type: "unreadable", reason: "bad file" });
      yield* world.at(DUE);
      expect(yield* world.state).toEqual(afterCheck(DUE, undefined));
    }),
  );

  it.effect("keeps new work waiting while the launcher state cannot be read", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld();
      yield* world.at(DUE);
      yield* world.at(DUE + 1);
      yield* Ref.set(world.record, { type: "unreadable", reason: "bad file" });
      for (let minute = 2; minute <= 20; minute++) {
        yield* world.at(DUE + minute * AUTO_UPDATE_QUIET_POLL_MS);
      }
      expect(yield* world.gate.isHeld).toBe(true);
      expect((yield* world.state).phase).toBe("handed-off");
      expect(yield* world.resets).toBe(0);
    }),
  );

  it.effect("keeps holding past the maximum hold while the launcher has this update pending", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld();
      yield* world.at(DUE);
      yield* world.at(DUE + 1);
      // A slow restart: the launcher's record still shows this update pending, so the restart is
      // still coming and work started now would be cut off by it.
      for (const extra of [0, 1, 10 * AUTO_UPDATE_QUIET_POLL_MS]) {
        yield* world.at(DUE + 1 + AUTO_UPDATE_MAX_HOLD_MS + extra);
        expect(yield* world.gate.isHeld).toBe(true);
      }
      expect((yield* world.state).phase).toBe("handed-off");
      expect(yield* world.resets).toBe(0);
      expect(yield* world.marker.current).toMatchObject({ targetVersion: TARGET });
      // Once the record says something else, the cap lets held work start.
      yield* Ref.set(world.record, { type: "update", update: outcome("rolled-back") });
      const due = DUE + 1 + AUTO_UPDATE_MAX_HOLD_MS + 11 * AUTO_UPDATE_QUIET_POLL_MS;
      yield* world.at(due);
      expect(yield* world.gate.isHeld).toBe(false);
      expect(yield* world.resets).toBe(1);
    }),
  );

  it.effect("starts held work after the maximum hold when the launcher record is unreadable", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld();
      yield* world.at(DUE);
      yield* world.at(DUE + 1);
      // A hung launcher whose record cannot be read: nothing shows a restart is still coming.
      const almost = DUE + 1 + AUTO_UPDATE_MAX_HOLD_MS - 1;
      yield* Ref.set(world.record, { type: "unreadable", reason: "bad file" });
      yield* world.at(almost);
      expect(yield* world.gate.isHeld).toBe(true);
      const due = DUE + 1 + AUTO_UPDATE_MAX_HOLD_MS;
      yield* world.at(due);
      expect(yield* world.gate.isHeld).toBe(false);
      expect(yield* world.state).toEqual(afterFailure(due));
      expect(yield* world.resets).toBe(1);
      expect(yield* world.marker.current).toBeUndefined();
    }),
  );

  it.effect("keeps work waiting when the launcher's answer is lost but its record shows it", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld({ launcher: "answer-lost-then-pending" });
      yield* world.at(DUE);
      yield* world.at(DUE + 1);
      expect(yield* world.gate.isHeld).toBe(true);
      expect(yield* world.state).toEqual({
        phase: "handed-off",
        version: TARGET,
        since: DUE + 1,
        confirmed: false,
      });
      yield* world.at(DUE + 2 * AUTO_UPDATE_QUIET_POLL_MS);
      expect((yield* world.state).phase === "handed-off" && (yield* world.state)).toMatchObject({
        confirmed: true,
      });
      // Past the grace period it is confirmed, so it keeps waiting for the restart.
      yield* world.at(DUE + 1 + AUTO_UPDATE_UNCONFIRMED_GRACE_MS + AUTO_UPDATE_QUIET_POLL_MS);
      expect(yield* world.gate.isHeld).toBe(true);
    }),
  );

  it.effect("drops a lost handoff only after the grace period shows nothing pending", () =>
    Effect.gen(function* () {
      const world = yield* makeWorld({ launcher: "answer-lost" });
      yield* world.at(DUE);
      yield* world.at(DUE + 1);
      expect(yield* world.calls).toContain("launcher asked");
      expect(yield* world.gate.isHeld).toBe(true);
      yield* world.at(DUE + 1 + AUTO_UPDATE_UNCONFIRMED_GRACE_MS - 1);
      expect(yield* world.gate.isHeld).toBe(true);
      const due = DUE + 1 + AUTO_UPDATE_UNCONFIRMED_GRACE_MS;
      yield* world.at(due);
      expect(yield* world.gate.isHeld).toBe(false);
      expect(yield* world.state).toEqual(afterFailure(due));
      expect(yield* world.resets).toBe(1);
    }),
  );

  it.effect("does not hold when the update marker cannot be written", () =>
    Effect.gen(function* () {
      const memory = yield* memoryUpdateHoldStore;
      const marker = {
        ...memory,
        write: () => Effect.fail(new UpdateHoldMarkerError({ reason: "disk full" })),
      };
      const world = yield* makeWorld({ marker });
      yield* world.at(DUE);
      yield* world.at(DUE + 1);
      expect((yield* world.calls).includes("handoff accepted")).toBe(false);
      const state = yield* world.state;
      expect(state.phase === "waiting" && state.lastReason).toContain("disk full");
      expect(yield* world.gate.isHeld).toBe(false);
    }),
  );

  it.effect("does not check for updates until work held by the last update has started", () =>
    Effect.gen(function* () {
      const marker = yield* memoryUpdateHoldStore;
      const left = { heldAt: DateTime.formatIso(DateTime.makeUnsafe(DUE)), targetVersion: CURRENT };
      yield* marker.write(left);
      const gate = yield* makeWorkAdmissionGate({ marker });
      for (const consumer of WORK_ADMISSION_CONSUMERS) yield* gate.register(consumer);
      const world = yield* makeWorld({ gate, marker });
      // Startup recovery kept the held work; the update is not committed yet, so none started.
      yield* TestClock.setTime(DUE);
      expect(yield* gate.heldForUpdate).toBeDefined();
      for (let minute = 0; minute < 5; minute++) {
        yield* world.at(DUE + minute * QUIET_TICK);
      }
      expect(yield* world.state).toEqual(initialAutoUpdateState(0));
      expect(yield* world.calls).toEqual([]);
      expect(yield* gate.isHeld).toBe(false);
      expect(yield* marker.current).toEqual(left);
      // Startup started it: updates go on as usual.
      yield* gate.finishHeldWork;
      yield* world.at(DUE + 5 * QUIET_TICK);
      expect((yield* world.state).phase).toBe("waiting");
      expect(yield* marker.current).toBeUndefined();
    }),
  );
});

const QUIET_TICK = AUTO_UPDATE_QUIET_POLL_MS;

describe("runningTerminalCommands", () => {
  const terminal = (terminalId: string, hasRunningSubprocess: boolean) => ({
    threadId: "thread-1",
    terminalId,
    cwd: "/work",
    worktreePath: null,
    status: "running" as const,
    pid: 10,
    exitCode: null,
    exitSignal: null,
    hasRunningSubprocess,
    label: terminalId,
    updatedAt: "2026-01-01T00:00:00.000Z",
  });

  it.effect("follows snapshots, upserts and removals", () =>
    Effect.gen(function* () {
      const listeners: Array<(event: TerminalMetadataStreamEvent) => Effect.Effect<void>> = [];
      let unsubscribed = 0;
      const send = (event: TerminalMetadataStreamEvent) =>
        Effect.forEach(listeners, (listener) => listener(event), { discard: true });
      yield* Effect.scoped(
        Effect.gen(function* () {
          const count = yield* runningTerminalCommands({
            subscribeMetadata: (listener) =>
              Effect.sync(() => {
                listeners.push(listener);
                return () => {
                  unsubscribed++;
                };
              }),
          });
          yield* send({
            type: "snapshot",
            terminals: [terminal("a", true), terminal("b", false), terminal("c", true)],
          });
          expect(yield* count).toBe(2);
          yield* send({ type: "upsert", terminal: terminal("b", true) });
          yield* send({ type: "upsert", terminal: terminal("a", false) });
          expect(yield* count).toBe(2);
          yield* send({ type: "remove", threadId: "thread-1", terminalId: "c" });
          expect(yield* count).toBe(1);
          // A new snapshot replaces everything seen before.
          yield* send({ type: "snapshot", terminals: [terminal("d", false)] });
          expect(yield* count).toBe(0);
        }),
      );
      expect(unsubscribed).toBe(1);
    }),
  );
});

describe("makeActivityBreakdown", () => {
  const runs: Record<string, ReadonlyArray<string>> = {
    "thread-a": ["running", "queued"],
    "thread-b": ["completed"],
    // Settled; the build it started runs on in an older provider session.
    "thread-c": ["completed"],
    // Settled, waiting only for a task it delegated to another machine.
    "thread-d": ["completed"],
  };
  const projections = (threadIds: ReadonlyArray<string>, fail = false) => ({
    getRecoveryThreadIds: () =>
      fail ? Effect.fail("projection store unreadable") : Effect.succeed(threadIds as never),
    getRuntimeRecoveryProjection: (threadId: string) =>
      Effect.succeed({
        thread: { activeProviderThreadId: threadId === "thread-c" ? "pt-new" : null },
        runs: (runs[threadId] ?? []).map((status, ordinal) => ({
          id: `${threadId}-${ordinal}`,
          ordinal,
          status,
        })),
        runtimeRequests: threadId === "thread-b" ? [{ status: "pending" }] : [],
        providerThreads:
          threadId === "thread-c"
            ? [
                { id: "pt-old", pendingBackgroundTasks: [{ taskId: "bg-1", kind: "command" }] },
                { id: "pt-new", pendingBackgroundTasks: [] },
              ]
            : [],
        turnItems:
          threadId === "thread-d"
            ? [
                {
                  id: "item-remote",
                  type: "subagent",
                  status: "running",
                  title: null,
                  nativeItemRef: null,
                  origin: "app_owned",
                  subagentId: "task-on-box",
                  childThreadId: null,
                  remoteChild: { environmentId: "env-box", threadId: "thread-there" },
                },
              ]
            : [],
      } as never),
  });
  const terminals = {
    subscribeMetadata: (listener: (event: TerminalMetadataStreamEvent) => Effect.Effect<void>) =>
      listener({
        type: "snapshot",
        terminals: [
          {
            threadId: "thread-a",
            terminalId: "t1",
            cwd: "/work",
            worktreePath: null,
            status: "running",
            pid: 10,
            exitCode: null,
            exitSignal: null,
            hasRunningSubprocess: true,
            label: "t1",
            updatedAt: "2026-01-01T00:00:00.000Z",
          },
        ],
      }).pipe(Effect.as(() => {})),
  };

  it.effect(
    "adds every thread's work to the running terminal commands, and lists the busy threads",
    () =>
      Effect.scoped(
        Effect.gen(function* () {
          const input = {
            projections: projections(["thread-a", "thread-b", "thread-c", "thread-d"]) as never,
            terminals,
          };
          const total = {
            ...noActivity,
            activeRuns: 1,
            queuedRuns: 1,
            pendingRequests: 1,
            backgroundTasks: 1,
            terminalCommands: 1,
          };
          // thread-d's task on another machine makes nothing busy; it is counted apart.
          expect(yield* yield* makeActivityBreakdown(input)).toEqual({
            ...total,
            remoteDelegates: 1,
            busyThreads: [
              {
                threadId: "thread-a",
                title: undefined,
                remoteDelegates: 0,
                backgroundWork: [],
                activeRuns: 1,
                queuedRuns: 1,
                pendingRequests: 0,
                backgroundTasks: 0,
                openBackgroundTasks: 0,
              },
              {
                threadId: "thread-b",
                title: undefined,
                remoteDelegates: 0,
                backgroundWork: [],
                activeRuns: 0,
                queuedRuns: 0,
                pendingRequests: 1,
                backgroundTasks: 0,
                openBackgroundTasks: 0,
              },
              {
                threadId: "thread-c",
                title: undefined,
                remoteDelegates: 0,
                backgroundWork: [{ kind: "command" }],
                activeRuns: 0,
                queuedRuns: 0,
                pendingRequests: 0,
                backgroundTasks: 1,
                openBackgroundTasks: 1,
              },
            ],
          });
        }),
      ),
  );

  it.effect("counts nothing on a server with no threads and no terminals", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const count = yield* makeActivityBreakdown({
          projections: projections([]) as never,
          terminals: { subscribeMetadata: () => Effect.succeed(() => {}) },
        });
        expect(yield* count).toEqual({ ...noActivity, busyThreads: [], remoteDelegates: 0 });
      }),
    ),
  );

  it.effect("fails, rather than counting zero, when thread state cannot be read", () =>
    Effect.scoped(
      Effect.gen(function* () {
        const count = yield* makeActivityBreakdown({
          projections: projections([], true) as never,
          terminals,
        });
        expect(yield* Effect.flip(count)).toBe("projection store unreadable");
      }),
    ),
  );
});
