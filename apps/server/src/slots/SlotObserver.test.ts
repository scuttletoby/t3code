/**
 * Fork: the capacity rule beside the slot gate (`agentSlots.mode: "observe"`): it never changes or
 * delays a decision, reads nothing in `fixed` mode, and the state question (old settings, an unknown
 * mode, readings that fail, hang or come back half, a restart, two decisions at once).
 */
import { assert, describe, it } from "@effect/vitest";
import {
  DEFAULT_SERVER_SETTINGS,
  type OrchestrationV2ThreadShell,
  type OrchestrationV2ThreadShellSnapshot,
  ProviderInstanceId,
  type ServerSettings as ServerSettingsValue,
  ServerSettingsError,
  ThreadId,
} from "@t3tools/contracts";
import { type SlotRuleStatus, WaitToolFailure } from "@t3tools/contracts/waitFor";
import { AgentScope, type AgentScopeShape } from "@t3tools/shared/AgentScope";
import type { CapacityFileRead, CapacityHost } from "@t3tools/shared/capacityReadings";
import { CAPACITY_RULE } from "@t3tools/shared/capacityRule";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { AGENT_SETTLE_MS, type AgentPeaks } from "@t3tools/shared/slotObserve";
import type { DeepPartial } from "@t3tools/shared/Struct";
import { DISPATCH_SAFETY_MS, type SlotReservation } from "@t3tools/shared/agentSlots";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as Clock from "effect/Clock";
import * as Deferred from "effect/Deferred";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Path from "effect/Path";
import * as Queue from "effect/Queue";
import { TestClock } from "effect/testing";

import * as ServerConfig from "../config.ts";
import * as OrchestratorV2 from "../orchestration-v2/Orchestrator.ts";
import * as HostResources from "../resourceTelemetry/HostResources.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as ActiveRunShells from "./ActiveRunShells.ts";
import * as AgentPeaksFile from "./AgentPeaksFile.ts";
import type { KitBooking } from "./kitBookings.ts";
import * as KitFacts from "./KitFacts.ts";
import * as SlotGate from "./SlotGate.ts";
import {
  makeSlotObserver,
  OBSERVE_LOG_FILE,
  OBSERVE_MAX_HANGING,
  OBSERVE_MAX_WAITING,
  OBSERVE_READ_TIMEOUT,
  SlotCapacityHost,
  type SlotObserveInput,
  slicePath,
} from "./SlotObserver.ts";
import { withAccessDenied } from "../testUtils/forkFileAccess.ts";

const MAIN = ProviderInstanceId.make("codex");
const MB = 1024 * 1024;
const caller = ThreadId.make("thread:slot-caller");
const UID = 1000;
const SLICE = "app-t3code-agents-0123456789ab.slice";
const BOX = `/sys/fs/cgroup/user.slice/user-${UID}.slice/user@${UID}.service/app.slice/app-t3code.slice/app-t3code-agents.slice/${SLICE}`;
const CALM_PSI =
  "some avg10=0.00 avg60=0.00 avg300=0.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=1\n";

interface World {
  /** Threads the projection shows with an active run; `unit`: their own agent scope. */
  threads: Array<{ id: string; unit?: string; run?: string }>;
  snapshotReads: number;
  /** The thread list cannot be read (the count read fails). */
  snapshotFails?: boolean;
  /** The machine: files by path; a path not listed is missing. */
  files: Map<string, string>;
  hostReads: number;
  host: "ok" | "hang" | "throw";
  /** No agent scopes of their own (Linux without systemd, macOS, Windows). */
  noScopes?: boolean;
  /** A Windows machine with this much free memory (Node's `freemem`, in MB): no files to read. */
  windowsFreeMb?: number;
  /** The next this many scope lookups crash (a defect, not a failure). */
  scopeDies?: number;
  /** When each unit's scope folder was made (wall clock); absent: not known. */
  madeAtMs?: Record<string, number>;
  /** Threads with a scope but no run shown yet. */
  early?: Array<{ readonly id: string; readonly unit: string }>;
  /** What the gate told the agent scopes (`markKind`), in order. */
  marks?: Array<readonly [string, string | undefined]>;
}

/** 16 GB, 12 GB available, swap unused, no pressure: everything fits once the level is calm. */
const newWorld = (): World => ({
  threads: [],
  snapshotReads: 0,
  hostReads: 0,
  host: "ok",
  files: new Map([
    [
      "/proc/meminfo",
      "MemTotal:       16777216 kB\nMemFree:         8388608 kB\nMemAvailable:   12582912 kB\nSwapCached:            0 kB\nSwapTotal:       4194304 kB\nSwapFree:        4194304 kB\n",
    ],
    ["/proc/pressure/memory", CALM_PSI],
    [
      "/proc/self/cgroup",
      "0::/user.slice/user-1000.slice/user@1000.service/app.slice/t3.service\n",
    ],
    ["/sys/fs/cgroup/cgroup.controllers", "cpuset cpu io memory pids\n"],
  ]),
});

/** An agent scope using `mb` (anon), with its box. */
const scopeFiles = (world: World, unit: string, mb: number) => {
  world.files.set(`${BOX}/memory.pressure`, CALM_PSI);
  world.files.set(`${BOX}/${unit}/memory.stat`, `anon ${mb * MB}\nshmem 0\nfile 0\n`);
  world.files.set(`${BOX}/${unit}/memory.swap.current`, "0\n");
  world.files.set(`${BOX}/${unit}/memory.current`, `${mb * MB}\n`);
  world.files.set(`${BOX}/${unit}/memory.peak`, `${mb * MB}\n`);
};

const hostOf = (world: World): CapacityHost => ({
  platform: world.windowsFreeMb === undefined ? "linux" : "win32",
  readFile: (path) => {
    world.hostReads += 1;
    if (world.host === "hang") return new Promise<CapacityFileRead>(() => {});
    if (world.host === "throw") throw new Error("EIO");
    const text = world.files.get(path);
    return Promise.resolve(text === undefined ? { error: "missing" } : { text });
  },
  folderAtMs: (path) => {
    const unit = path.split("/").at(-1)!;
    return Promise.resolve(world.madeAtMs?.[unit] ?? (unit === OLD_UNIT ? -86_400_000 : null));
  },
  run: () => Promise.resolve(null),
  totalMemBytes: () => 16 * 1024 * MB,
  freeMemBytes: () => (world.windowsFreeMb ?? 8 * 1024) * MB,
  cpuCount: () => 8,
});

const scopesOf = (world: World): AgentScopeShape => ({
  wrap: ({ command, args }) => Effect.succeed({ command, args }),
  oomKilled: () => Effect.succeed(false),
  stop: () => Effect.void,
  hold: () => Effect.void,
  kill: () => Effect.succeed(false),
  controlGroups: Effect.undefined,
  clear: () => Effect.void,
  markKind: (threadId, kind) =>
    Effect.sync(() => {
      (world.marks ??= []).push([threadId, kind]);
    }),
  ...(world.noScopes === true
    ? {}
    : {
        ownScope: (threadId: string) =>
          (world.scopeDies ?? 0) > 0
            ? Effect.suspend(() => {
                world.scopeDies = (world.scopeDies ?? 0) - 1;
                return Effect.die(new Error("a crash in a reading"));
              })
            : Effect.sync(() => {
                const unit = [...world.threads, ...(world.early ?? [])].find(
                  (thread) => thread.id === threadId,
                )?.unit;
                return unit === undefined ? undefined : { unit, slice: SLICE };
              }),
      }),
});

const layerFor = (
  world: World,
  settings: DeepPartial<ServerSettingsValue>,
  settingsLayer: Layer.Layer<
    ServerSettings.ServerSettingsService,
    ServerSettingsError
  > = ServerSettings.layerTest(settings),
  // The agent peaks file the server's gate has; none: learned costs in memory only.
  peaksFile: Layer.Layer<AgentPeaksFile.AgentPeaksFile> | null = null,
  // The host kit (dynamic slots D8); none: no kit, the gate's own rule alone.
  kit: Layer.Layer<KitFacts.KitFacts> | null = null,
) =>
  SlotGate.layerOver.pipe(
    Layer.provideMerge(
      Layer.mergeAll(
        peaksFile ?? Layer.empty,
        kit ?? Layer.empty,
        settingsLayer,
        Layer.mock(ActiveRunShells.ActiveRunShells)({
          read: Effect.suspend(() => {
            world.snapshotReads += 1;
            if (world.snapshotFails) {
              return Effect.fail(
                new OrchestratorV2.OrchestratorProjectionError({ threadId: caller }),
              );
            }
            const shells = world.threads.map(
              (thread) =>
                ({
                  id: ThreadId.make(thread.id),
                  providerInstanceId: MAIN,
                  activeRunId: thread.run ?? `run:${thread.id}`,
                }) as unknown as OrchestrationV2ThreadShell,
            );
            const snapshot = {
              schemaVersion: 1,
              snapshotSequence: 1,
              threads: shells,
              archivedThreads: [],
            } satisfies OrchestrationV2ThreadShellSnapshot;
            return Effect.succeed(snapshot);
          }),
        }),
        Layer.mock(HostResources.HostResources)({
          read: Effect.succeed({
            sampledAt: 0,
            cpuUtilization: null,
            cpuCount: 8,
            availableMemoryBytes: 12_000 * MB,
            totalMemoryBytes: 16_000 * MB,
          }),
        }),
        Layer.succeed(SlotCapacityHost, hostOf(world)),
        Layer.succeed(AgentScope, scopesOf(world)),
        Layer.succeed(HostProcess.UserId, UID),
        Layer.succeed(HostProcess.Platform, "linux"),
      ),
    ),
  );

const runGate = <A, E>(
  world: World,
  settings: DeepPartial<ServerSettingsValue>,
  body: Effect.Effect<A, E, SlotGate.SlotGate | ServerSettings.ServerSettingsService>,
  peaksFile: Layer.Layer<AgentPeaksFile.AgentPeaksFile> | null = null,
  kit: Layer.Layer<KitFacts.KitFacts> | null = null,
) =>
  body.pipe(
    Effect.provide(layerFor(world, settings, ServerSettings.layerTest(settings), peaksFile, kit)),
  );
const run = runGate;

/** The server's agent peaks file in `baseDir`'s state folder: two gates over one are a restart. */
const peaksFileIn = (baseDir: string) =>
  AgentPeaksFile.layer.pipe(
    Layer.provide(ServerConfig.layerTest(process.cwd(), baseDir)),
    Layer.provide(NodeServices.layer),
    Layer.orDie,
  );

/**
 * `peaksFileIn`, with each finished `save` offered to `saved`: the file is real I/O, which the
 * scheduler turns of `settle` do not wait for.
 */
const peaksFileSavesIn = (baseDir: string, saved: Queue.Queue<boolean>) =>
  Layer.effect(
    AgentPeaksFile.AgentPeaksFile,
    Effect.gen(function* () {
      const file = yield* AgentPeaksFile.AgentPeaksFile;
      return {
        load: file.load,
        save: (peaks: AgentPeaks) =>
          file.save(peaks).pipe(Effect.tap((kept) => Queue.offer(saved, kept))),
      };
    }),
  ).pipe(Layer.provide(peaksFileIn(baseDir)));

const acquire = SlotGate.SlotGate.pipe(
  Effect.flatMap((gate) => gate.acquire({ callerThreadId: caller, targetInstanceId: MAIN })),
);

/** `acquire` for an agent of capacity `kind` (`kindOfRole`). */
const acquireKind = (kind: string) =>
  SlotGate.SlotGate.pipe(
    Effect.flatMap((gate) =>
      gate.acquire({ callerThreadId: caller, targetInstanceId: MAIN, kind }),
    ),
  );

/** The dispatch ended without naming a child (it failed before one existed). */
const release = (answer: SlotGate.SlotAcquire) =>
  SlotGate.SlotGate.pipe(
    Effect.flatMap((gate) => gate.release(answer.type === "allow" ? answer.token : null)),
  );

/** A dispatch that ends with no child; its answer. */
const acquireAndRelease = Effect.tap(acquire, release).pipe(Effect.map((answer) => answer.type));

/** Lets forked observations and the fake host's promises finish (scheduler turns, no real wait). */
const settle = Effect.forEach(Array.from({ length: 20 }), () => Effect.yieldNow, { discard: true });

/** `status` once `observed + skipped` reached `count` (scheduler turns only, at most 200). */
const counted = <S extends { readonly observed: number; readonly skipped: number }>(
  status: Effect.Effect<S | null>,
  count: number,
  name = "",
) =>
  Effect.gen(function* () {
    for (let turn = 0; turn < 200; turn += 1) {
      const current = yield* status;
      if (current !== null && current.observed + current.skipped >= count) return current;
      yield* settle;
    }
    return yield* Effect.die(new Error(`${name}fewer than ${count} observations`));
  });

/** The gate's status once `observed + skipped` reached `count`. */
const statusAfter = (count: number) =>
  SlotGate.SlotGate.pipe(Effect.flatMap((gate) => counted(gate.observed, count)));

const observe = (patch: Record<string, unknown> = {}) => ({
  agentSlots: { enabled: false, mode: "observe", maxPerMachine: 0, minFreeMemoryMb: 0, ...patch },
});

/** Two running agents without scopes of their own: past the rule's floor of two. */
/** A unit whose memory cannot be read and whose folder is hours old: an agent long past its start. */
const OLD_UNIT = "old.scope";
const TWO_RUNNING = [
  { id: "a", unit: OLD_UNIT },
  { id: "b", unit: OLD_UNIT },
];

/** The calm wait after a (re)start: the level is "elevated" until this much calm has passed. */
const CALM_WAIT = Duration.seconds(61);

/** The observer alone, its projection read as `readRunning` (the order rows drive it by hand). */
const observerFor = (
  world: World,
  readRunning: Effect.Effect<
    { readonly visible: ReadonlySet<string> } | undefined
  > = Effect.succeed({ visible: new Set<string>() }),
  host: CapacityHost = hostOf(world),
) =>
  makeSlotObserver(readRunning).pipe(
    Effect.provide(
      Layer.mergeAll(
        Layer.succeed(SlotCapacityHost, host),
        Layer.succeed(AgentScope, scopesOf(world)),
        Layer.succeed(HostProcess.UserId, UID),
        Layer.succeed(HostProcess.Platform, "linux"),
      ),
    ),
  );

describe("SlotGate observe mode", () => {
  it.effect("fixed mode, old files and unknown modes read nothing for the rule", () =>
    Effect.gen(function* () {
      for (const settings of [
        { agentSlots: { enabled: false, mode: "fixed" } },
        // Fixed mode with typed numbers.
        { agentSlots: { enabled: true, mode: "fixed", maxPerMachine: 5 } },
        // A mode of a newer build.
        { agentSlots: { mode: "dynamic", enabled: true, maxPerMachine: 5 } },
        { agentSlots: { enabled: false, mode: "dynamic" } },
      ]) {
        const world = newWorld();
        const status = yield* run(
          world,
          settings,
          Effect.gen(function* () {
            const gate = yield* SlotGate.SlotGate;
            assert.strictEqual((yield* acquire).type, "allow");
            yield* gate.grant([{ key: "w1", threadId: ThreadId.make("waiter") }]);
            yield* settle;
            return yield* gate.observed;
          }),
        );
        assert.strictEqual(status, null, JSON.stringify(settings));
        assert.strictEqual(world.hostReads, 0, JSON.stringify(settings));
      }
    }),
  );

  it.effect("off in observe mode observes; the answer stays today's", () =>
    Effect.gen(function* () {
      const world = newWorld();
      const status = yield* run(
        world,
        observe(),
        Effect.gen(function* () {
          const answer = yield* acquire;
          // A token for the rule's own record of the start (the gate keeps none while off).
          assert.strictEqual(answer.type, "allow");
          assert.isNumber(answer.type === "allow" ? answer.token : null);
          return yield* statusAfter(1);
        }),
      );
      assert.strictEqual(status.observed, 1);
      assert.strictEqual(status.last?.today, "allow");
      assert.isAbove(world.hostReads, 0);
    }),
  );

  it.effect(
    "a thread list that cannot be read: refused in observe mode too; the rule sees it",
    () =>
      Effect.gen(function* () {
        const world = newWorld();
        world.snapshotFails = true;
        const [refused, first, allowed, second] = yield* run(
          world,
          {
            agentSlots: { enabled: true, mode: "observe", maxPerMachine: 5, minFreeMemoryMb: 100 },
          },
          Effect.gen(function* () {
            const refused = yield* acquire;
            const first = yield* statusAfter(1);
            // Runs again: the list reads now, and the refusal left no record behind.
            world.snapshotFails = false;
            const allowed = yield* acquire;
            return [refused, first, allowed, yield* statusAfter(2)] as const;
          }),
        );
        assert.deepStrictEqual(refused, {
          type: "refuse",
          message: SlotGate.countUnreadRefusalText("error"),
          refusal: { type: "unread", problem: "error" },
        });
        // The rule beside it got today's refusal and could not read the pieces either.
        assert.deepInclude(first.last, { today: "refuse", readings: "failed", pieces: null });
        assert.strictEqual(allowed.type, "allow");
        // The refusal left no start in the gate's records: the allowed call sees none before it.
        assert.deepInclude(second.last, { today: "allow", pieces: 0 });
      }),
  );

  it.effect("the observation starts after the decision returns, never on the caller's stack", () =>
    Effect.gen(function* () {
      const world = newWorld();
      // The fake projection read is synchronous: forked to start at once, it would run before
      // the caller got its answer (inside the gate's lock).
      const readsAtAnswer = yield* run(
        world,
        observe(),
        Effect.gen(function* () {
          assert.strictEqual((yield* acquire).type, "allow");
          const reads = world.snapshotReads;
          yield* statusAfter(1);
          return reads;
        }),
      );
      assert.strictEqual(readsAtAnswer, 0);
      assert.strictEqual(world.snapshotReads, 1);
    }),
  );

  it.effect("the same decisions in fixed and observe mode, even with a hanging machine", () =>
    Effect.gen(function* () {
      // Two slots: allow, allow, refuse; a release frees one; a slot wait is granted, then full.
      const script = Effect.gen(function* () {
        const gate = yield* SlotGate.SlotGate;
        const answers: Array<unknown> = [];
        const first = yield* acquire;
        const second = yield* acquire;
        answers.push(first, second, yield* acquire);
        if (second.type === "allow") yield* gate.release(second.token);
        answers.push(
          yield* gate.grant([
            { key: "w1", threadId: ThreadId.make("waiter-1") },
            { key: "w2", threadId: ThreadId.make("waiter-2") },
          ]),
        );
        answers.push(yield* acquire, yield* gate.usage);
        return answers;
      });
      const outcomes = [];
      for (const [mode, host] of [
        ["fixed", "ok"],
        ["observe", "ok"],
        ["observe", "hang"],
        ["observe", "throw"],
      ] as const) {
        const world = newWorld();
        world.host = host;
        world.threads = [{ id: "a", unit: "t3code-claude-aaaa0000.scope" }];
        scopeFiles(world, "t3code-claude-aaaa0000.scope", 300);
        // No clock is moved: a decision that waited for the readings would never end here.
        outcomes.push(
          yield* run(
            world,
            {
              agentSlots: { enabled: true, mode, maxPerMachine: 3, reserveSeconds: 60 },
              waitFor: { enabled: true },
            },
            script,
          ),
        );
      }
      for (const outcome of outcomes.slice(1)) assert.deepStrictEqual(outcome, outcomes[0]);
      assert.deepStrictEqual(
        (outcomes[0] as Array<{ type?: string }>).slice(0, 3).map((answer) => answer.type),
        ["allow", "allow", "refuse"],
      );
    }),
  );

  it.effect("a restart starts elevated: the rule refuses until the machine stayed calm", () =>
    Effect.gen(function* () {
      const world = newWorld();
      // Two agents run, so the rule's floor (the first two always pass) does not apply.
      world.threads = TWO_RUNNING;
      const [first, second] = yield* run(
        world,
        observe(),
        Effect.gen(function* () {
          yield* acquire;
          const first = yield* statusAfter(1);
          yield* TestClock.adjust(CALM_WAIT);
          yield* acquire;
          return [first, yield* statusAfter(2)] as const;
        }),
      );
      assert.deepInclude(first.last, {
        today: "allow",
        rule: "refuse",
        reason: "elevated",
        level: "elevated",
        readings: "ok",
        pieces: 2,
        // What keeps it up, in the log: the start's level, held until calm.
        signals: ["held: calm 0 s of 60 s"],
      });
      assert.strictEqual(first.disagreed, 1);
      assert.deepInclude(second.last, { rule: "allow", reason: "fits", level: "ok" });
      assert.notProperty(second.last, "signals");
      assert.strictEqual(second.observed, 2);
      // A new gate (a server restart) remembers nothing: elevated again.
      const after = yield* run(world, observe(), Effect.andThen(acquire, statusAfter(1)));
      assert.deepInclude(after.last, { rule: "refuse", reason: "elevated" });
      assert.strictEqual(after.observed, 1);
    }),
  );

  it.effect(
    "a read-only start at elevated with memory and swap to spare: allowed, and logged",
    () =>
      Effect.gen(function* () {
        // A restart: the level is "elevated" until calm; 12 GB available, 4 GB swap free.
        const world = newWorld();
        world.threads = TWO_RUNNING;
        const shown = yield* run(
          world,
          observe(),
          Effect.andThen(acquireKind("agent-light"), statusAfter(1)),
        );
        assert.deepInclude(shown.last, {
          today: "allow",
          rule: "allow",
          reason: "read-only",
          level: "elevated",
          costMb: CAPACITY_RULE.kinds["agent-light"]!.startMb,
        });
        // The observe log keeps the answer, with its kind, past the trace's rotation.
        const { logsDir } = yield* ServerConfig.ServerConfig;
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        const lines = (yield* fs.readFileString(path.join(logsDir, OBSERVE_LOG_FILE)))
          .trim()
          .split("\n");
        assert.strictEqual(lines.length, 1);
        assert.deepInclude(JSON.parse(lines[0]!), {
          rule: "allow",
          reason: "read-only",
          kind: "agent-light",
        });
      }).pipe(
        Effect.provide(
          ServerConfig.layerTest(process.cwd(), { prefix: "t3-slot-observe-" }).pipe(
            Layer.provideMerge(NodeServices.layer),
          ),
        ),
      ),
  );

  it.effect("a read-only start below the read-only floor (512 MB swap free): refused", () =>
    Effect.gen(function* () {
      const world = newWorld();
      world.threads = TWO_RUNNING;
      const meminfo = world.files.get("/proc/meminfo")!;
      world.files.set(
        "/proc/meminfo",
        meminfo.replace(/SwapFree:\s+\d+ kB/, "SwapFree: 524288 kB"),
      );
      const shown = yield* run(
        world,
        observe(),
        Effect.andThen(acquireKind("agent-light"), statusAfter(1)),
      );
      assert.deepInclude(shown.last, { rule: "refuse", reason: "elevated", level: "elevated" });
    }),
  );

  it.effect("a writer, an unknown kind and no kind at elevated: refused, as before", () =>
    Effect.gen(function* () {
      const world = newWorld();
      world.threads = TWO_RUNNING;
      const shown = yield* run(
        world,
        observe(),
        Effect.gen(function* () {
          yield* acquireKind("agent-writer");
          const writer = yield* statusAfter(1);
          yield* acquireKind("agent-unknown");
          const unknown = yield* statusAfter(2);
          yield* acquire;
          return [writer, unknown, yield* statusAfter(3)] as const;
        }),
      );
      for (const status of shown) {
        assert.deepInclude(status.last, {
          rule: "refuse",
          reason: "elevated",
          level: "elevated",
          costMb: CAPACITY_RULE.kinds["agent-writer"]!.startMb,
        });
      }
    }),
  );

  it.effect("a hanging machine: never delays, reads as slow, then busy; skips past the queue", () =>
    Effect.gen(function* () {
      const world = newWorld();
      world.host = "hang";
      const count = OBSERVE_MAX_WAITING + 2;
      const status = yield* run(
        world,
        observe(),
        Effect.gen(function* () {
          // All answered at once, with the first observation's read still hanging.
          for (let index = 0; index < count; index += 1) {
            assert.strictEqual((yield* acquire).type, "allow");
          }
          const gate = yield* SlotGate.SlotGate;
          yield* settle;
          const queued = yield* gate.observed;
          assert.strictEqual(queued?.observed, 0);
          assert.strictEqual(queued?.skipped, count - OBSERVE_MAX_WAITING);
          for (let index = 0; index < OBSERVE_MAX_WAITING; index += 1) {
            yield* TestClock.adjust(OBSERVE_READ_TIMEOUT);
            yield* settle;
          }
          return yield* statusAfter(count);
        }),
      );
      assert.strictEqual(status.observed, OBSERVE_MAX_WAITING);
      assert.deepInclude(status.last, {
        today: "allow",
        rule: "refuse",
        reason: "unreadable",
        level: "elevated",
        freeMb: null,
        // The first reads hang for good; then no new read starts.
        readings: OBSERVE_MAX_WAITING > OBSERVE_MAX_HANGING ? "busy" : "slow",
      });
    }),
  );

  it.effect("readings that fail or come back half are unreadable, never fits", () =>
    Effect.gen(function* () {
      for (const breakIt of [
        (world: World) => {
          world.host = "throw";
        },
        (world: World) => {
          world.files.set("/proc/meminfo", "MemTotal:       16777216 kB\nMemFree:  ");
        },
        (world: World) => {
          world.files.delete("/sys/fs/cgroup/cgroup.controllers");
          world.files.set("/proc/pressure/memory", "some avg10=0.00");
        },
      ]) {
        const world = newWorld();
        world.threads = TWO_RUNNING;
        breakIt(world);
        const status = yield* run(
          world,
          observe(),
          Effect.gen(function* () {
            yield* TestClock.adjust(CALM_WAIT);
            yield* acquire;
            yield* TestClock.adjust(CALM_WAIT);
            yield* acquire;
            return yield* statusAfter(2);
          }),
        );
        // Never "fits": `enforce` counts against the fixed limit alone once readings failed for
        // `UNREADABLE_FIXED_MS` (an allow with reason "unreadable"), else it refuses.
        assert.include(["unreadable", "elevated"], status.last?.reason);
        assert.notStrictEqual(status.last?.level, "ok");
      }
    }),
  );

  it.effect("a scope that reads as gone keeps its piece while the records say it runs (#307)", () =>
    Effect.gen(function* () {
      const owed = [];
      for (const gone of [false, true]) {
        const world = newWorld();
        world.threads = [{ id: "a", unit: "t3code-claude-aaaa0000.scope" }];
        scopeFiles(world, "t3code-claude-aaaa0000.scope", 300);
        if (gone) world.files.delete(`${BOX}/t3code-claude-aaaa0000.scope/memory.stat`);
        const status = yield* run(world, observe(), Effect.andThen(acquire, statusAfter(1)));
        assert.strictEqual(status.last?.pieces, 1);
        owed.push(status.last?.owedMb);
      }
      // Measured at 300 MB it owes the rest of the writer's 768; gone (unsettled), it still counts
      // and owes its full writer cost so an unreadable start is never pooled away.
      assert.deepStrictEqual(owed, [468, 768]);
    }),
  );

  it.effect("no live piece of its own: no box pressure is read (a box that is not there yet)", () =>
    Effect.gen(function* () {
      const world = newWorld();
      // A running agent whose scope reads as gone, in a box with no pressure file.
      world.threads = [{ id: "a", unit: "t3code-claude-aaaa0000.scope" }];
      const status = yield* run(
        world,
        observe(),
        Effect.gen(function* () {
          yield* release(yield* acquire);
          yield* TestClock.adjust(CALM_WAIT);
          yield* acquire;
          return yield* statusAfter(2);
        }),
      );
      assert.deepInclude(status.last, { rule: "allow", level: "ok", pieces: 1 });
    }),
  );

  it.effect("logs the decision enforce would make, the host kit's busy too, with its numbers", () =>
    Effect.gen(function* () {
      const world = newWorld();
      const SAID = {
        detail: "agent-writer: budget",
        availableMb: 15_485,
        marginMb: 3194,
        owedMb: 9145,
        holdMb: 0,
        costMb: 1664,
        freeMb: 1482,
        level: "ok",
        jobs: 2,
        waiting: 1,
        agents: 14,
      };
      const asked: Array<KitFacts.KitAsk> = [];
      const kit = Layer.succeed(
        KitFacts.KitFacts,
        KitFacts.KitFacts.of({
          ask: (input) =>
            Effect.sync(() => {
              asked.push(input);
              return { type: "busy", reason: "agent-writer: budget", said: SAID } as const;
            }),
          reading: () => Effect.succeed({ costs: {}, tier: "full" }),
        }),
      );
      const [answer, status] = yield* run(
        world,
        observe(),
        Effect.gen(function* () {
          yield* release(yield* acquire);
          yield* TestClock.adjust(CALM_WAIT);
          const answer = yield* acquire;
          return [answer, yield* statusAfter(2)] as const;
        }),
        null,
        kit,
      );
      // Today's answer stands; the log shows that `enforce` would have waited on the kit.
      assert.strictEqual(answer.type, "allow");
      assert.deepInclude(status.last, { today: "allow", rule: "refuse", reason: "kit", kit: SAID });
      assert.deepInclude(asked.at(-1), { kind: "agent-writer" });
    }),
  );

  it.effect("agents in their scopes under a cap below the machine: the kit's narrow margin", () =>
    Effect.gen(function* () {
      const app = `/sys/fs/cgroup/user.slice/user-${UID}.slice/user@${UID}.service/app.slice`;
      const margins: Array<number | null> = [];
      for (const [capped, noScopes] of [
        [false, false],
        [true, false],
        [true, true],
      ] as const) {
        const world = newWorld();
        world.noScopes = noScopes;
        if (capped) {
          world.files.set(`${app}/memory.high`, `${12 * 1024 * MB}\n`);
          world.files.set(`${app}/memory.current`, `${1024 * MB}\n`);
          world.files.set(`${app}/memory.stat`, "anon 1\ninactive_file 0\n");
        }
        const status = yield* run(world, observe(), Effect.andThen(acquire, statusAfter(1)));
        margins.push(status.last?.marginMb ?? null);
      }
      // 16 GB uncapped: 10 % x 1.5 (no piece caps). Capped at 12 GB with scopes: 10 % of 12 GB.
      // Capped but no scopes of their own (an agent may run outside the box): the wide one.
      assert.deepStrictEqual(margins, [2458, 1229, 1844]);
    }),
  );

  it.effect("slots on: the gate's own records count a new start, once", () =>
    Effect.gen(function* () {
      const world = newWorld();
      const status = yield* run(
        world,
        {
          agentSlots: { enabled: true, mode: "observe", maxPerMachine: 5 },
        },
        Effect.gen(function* () {
          yield* acquire;
          yield* acquire;
          return yield* statusAfter(2);
        }),
      );
      // The first allow is in the gate's records when the second is decided; not counted twice.
      assert.deepInclude(status.last, { pieces: 1, owedMb: 768 });
    }),
  );

  it.effect("slots off: a start counts until its dispatch ends, then for the start grace", () =>
    Effect.gen(function* () {
      const world = newWorld();
      const [during, grace, gone] = yield* run(
        world,
        observe({ startGraceSeconds: 30 }),
        Effect.gen(function* () {
          const gate = yield* SlotGate.SlotGate;
          // A dispatch that has not named its child yet counts, however long it takes.
          const first = yield* acquire;
          yield* TestClock.adjust(Duration.seconds(45));
          yield* acquire;
          const during = yield* statusAfter(2);
          // The child is named and the dispatch ends; it shows no run yet (a queued run).
          const token = first.type === "allow" ? first.token : null;
          yield* gate.started(token, ThreadId.make("child-queued"));
          yield* gate.release(token);
          yield* TestClock.adjust(Duration.seconds(29));
          yield* release(yield* acquire);
          const grace = yield* statusAfter(3);
          yield* TestClock.adjust(Duration.seconds(2));
          yield* acquire;
          return [during, grace, yield* statusAfter(4)] as const;
        }),
      );
      assert.strictEqual(during.last?.pieces, 1);
      // At 74 s: the queued child is 29 s past its dispatch's end, inside its 30 s grace; the
      // second start (45 s) never ended.
      assert.strictEqual(grace.last?.pieces, 2);
      // At 76 s: the queued child's grace is over; the third start ended with no child at once.
      assert.strictEqual(gone.last?.pieces, 1);
    }),
  );

  it.effect("slots off: a start whose child shows its run counts once, as that run (#353)", () =>
    Effect.gen(function* () {
      const world = newWorld();
      const status = yield* run(
        world,
        observe({ startGraceSeconds: 30 }),
        Effect.gen(function* () {
          const gate = yield* SlotGate.SlotGate;
          const first = yield* acquire;
          const token = first.type === "allow" ? first.token : null;
          yield* gate.started(token, ThreadId.make("child"));
          // The child shows its run (300 MB in its own scope) inside the 30 s window.
          world.threads = [{ id: "child", unit: "t3code-claude-cccc0000.scope" }];
          scopeFiles(world, "t3code-claude-cccc0000.scope", 300);
          yield* TestClock.adjust(Duration.seconds(5));
          // A start whose dispatch ends with no child, so only the first agent is left.
          yield* release(yield* acquire);
          const running = yield* statusAfter(2);
          // Its dispatch ends after the run showed: still counted once, as the run.
          yield* gate.release(token);
          yield* TestClock.adjust(Duration.seconds(5));
          yield* acquire;
          return [running, yield* statusAfter(3)] as const;
        }),
      );
      // Not also as starting: that would be 2 pieces, owing 768 MB more.
      for (const observed of status) assert.deepInclude(observed.last, { pieces: 1, owedMb: 468 });
    }),
  );

  it.effect("slots off: a start whose run showed and ended stops counting, grace or not", () =>
    Effect.gen(function* () {
      const world = newWorld();
      const status = yield* run(
        world,
        observe({ startGraceSeconds: 30 }),
        Effect.gen(function* () {
          const gate = yield* SlotGate.SlotGate;
          const first = yield* acquire;
          const token = first.type === "allow" ? first.token : null;
          yield* gate.started(token, ThreadId.make("child"));
          yield* gate.release(token);
          // Its run shows, then ends, all inside the 30 s grace of its dispatch's end.
          world.threads = [{ id: "child", unit: "t3code-claude-cccc0000.scope" }];
          scopeFiles(world, "t3code-claude-cccc0000.scope", 300);
          yield* TestClock.adjust(Duration.seconds(5));
          yield* release(yield* acquire);
          yield* statusAfter(2);
          world.threads = [];
          yield* TestClock.adjust(Duration.seconds(5));
          yield* release(yield* acquire);
          return yield* statusAfter(3);
        }),
      );
      // A finished agent: not counted again as starting for the rest of its grace.
      assert.strictEqual(status.last?.pieces, 0);
    }),
  );

  it.effect("slots off: a child named while the observation waits is not counted twice", () =>
    Effect.gen(function* () {
      const world = newWorld();
      const status = yield* run(
        world,
        observe({ startGraceSeconds: 30 }),
        Effect.gen(function* () {
          const gate = yield* SlotGate.SlotGate;
          const first = yield* acquire;
          yield* statusAfter(1);
          yield* TestClock.adjust(Duration.seconds(5));
          // Decided while the first start has no child yet; observed after it shows its run.
          yield* acquire;
          yield* gate.started(first.type === "allow" ? first.token : null, ThreadId.make("child"));
          world.threads = [{ id: "child", unit: "t3code-claude-cccc0000.scope" }];
          scopeFiles(world, "t3code-claude-cccc0000.scope", 300);
          return yield* statusAfter(2);
        }),
      );
      assert.deepInclude(status.last, { pieces: 1, owedMb: 468 });
    }),
  );

  it.effect("slots off: a dispatch that ends with no child stops counting at once", () =>
    Effect.gen(function* () {
      const world = newWorld();
      const status = yield* run(
        world,
        observe({ startGraceSeconds: 30 }),
        Effect.gen(function* () {
          yield* release(yield* acquire);
          yield* TestClock.adjust(Duration.seconds(1));
          yield* acquire;
          return yield* statusAfter(2);
        }),
      );
      assert.deepInclude(status.last, { pieces: 0 });
    }),
  );

  it.effect("held slots in the wait store count as the gate counts them (a restart, #353)", () =>
    Effect.gen(function* () {
      const HOLD = { key: "w_held", threadId: "waiter", untilMs: 60_000 };
      const cases = [
        // After a restart the store has the only copy of a delivered slot wait's hold.
        { name: "slots off", agentSlots: {}, holds: [HOLD], caller, pieces: 1, reads: 1 },
        {
          name: "slots on",
          agentSlots: { enabled: true, maxPerMachine: 5 },
          holds: [HOLD],
          caller,
          pieces: 1,
          // The gate's own decision reads it too.
          reads: 2,
        },
        // The holder's own delegation uses its hold up: counted once, as the new start.
        {
          name: "the holder",
          agentSlots: {},
          holds: [HOLD],
          caller: "waiter",
          pieces: 0,
          reads: 1,
        },
        {
          name: "an ended hold",
          agentSlots: {},
          holds: [{ ...HOLD, untilMs: 0 }],
          caller,
          pieces: 0,
          reads: 1,
        },
        { name: "an empty store", agentSlots: {}, holds: [], caller, pieces: 0, reads: 1 },
        // Waits off: the gate counts no hold, and nothing of the store is read.
        {
          name: "waits off",
          agentSlots: {},
          holds: [HOLD],
          caller,
          pieces: 0,
          reads: 0,
          waitsOff: true,
        },
      ];
      for (const entry of cases) {
        const world = newWorld();
        let reads = 0;
        const status = yield* run(
          world,
          {
            agentSlots: {
              enabled: false,
              mode: "observe",
              maxPerMachine: 0,
              minFreeMemoryMb: 0,
              ...entry.agentSlots,
            },
            waitFor: { enabled: entry.waitsOff !== true },
          },
          Effect.gen(function* () {
            const gate = yield* SlotGate.SlotGate;
            yield* gate.attachReservations({
              read: Effect.sync(() => {
                reads += 1;
                return entry.holds;
              }),
              used: () => Effect.void,
            });
            const answer = yield* gate.acquire({
              callerThreadId: ThreadId.make(entry.caller),
              targetInstanceId: MAIN,
            });
            assert.strictEqual(answer.type, "allow", entry.name);
            return yield* statusAfter(1);
          }),
        );
        assert.strictEqual(status.last?.pieces, entry.pieces, entry.name);
        assert.strictEqual(reads, entry.reads, entry.name);
      }
    }),
  );

  it.effect("a held slot its holder's start used up counts once, slots off as on (#381)", () =>
    Effect.gen(function* () {
      const HOLD = { key: "w_held", threadId: "waiter", untilMs: 100_000 };
      const waiter = ThreadId.make("waiter");
      const cases = [
        { name: "slots on", agentSlots: { enabled: true, maxPerMachine: 5 }, slowFirst: false },
        // Slots off: the gate never uses the hold up, so it stays in the store.
        { name: "slots off", agentSlots: {}, slowFirst: false },
        // The holder's own observation reads the store too late: the next one still sees the start.
        { name: "slots off, first read slow", agentSlots: {}, slowFirst: true },
      ];
      for (const entry of cases) {
        const world = newWorld();
        let reads = 0;
        const counts = yield* run(
          world,
          {
            agentSlots: {
              enabled: false,
              mode: "observe",
              maxPerMachine: 0,
              minFreeMemoryMb: 0,
              startGraceSeconds: 30,
              ...entry.agentSlots,
            },
            waitFor: { enabled: true },
          },
          Effect.gen(function* () {
            const gate = yield* SlotGate.SlotGate;
            yield* gate.attachReservations({
              read: Effect.suspend(() => {
                reads += 1;
                return entry.slowFirst && reads === 1 ? Effect.never : Effect.succeed([HOLD]);
              }),
              used: () => Effect.void,
            });
            const answers: Array<string> = [];
            // The holder delegates; another thread delegates 5 s later.
            const own = yield* gate.acquire({ callerThreadId: waiter, targetInstanceId: MAIN });
            answers.push(own.type);
            if (entry.slowFirst) {
              yield* settle;
              yield* TestClock.adjust(OBSERVE_READ_TIMEOUT);
              yield* statusAfter(1);
            }
            yield* TestClock.adjust(Duration.seconds(5));
            answers.push(yield* acquireAndRelease);
            const started = (yield* statusAfter(2)).last?.pieces;
            // Its child shows its run: counted as that run, the hold still used up.
            const token = own.type === "allow" ? own.token : null;
            yield* gate.started(token, ThreadId.make("child"));
            world.threads = [{ id: "child" }];
            yield* TestClock.adjust(Duration.seconds(5));
            answers.push(yield* acquireAndRelease);
            const running = (yield* statusAfter(3)).last?.pieces;
            // The child's run ends: nothing of it counts, nor the hold it used.
            yield* gate.release(token);
            world.threads = [];
            yield* TestClock.adjust(Duration.seconds(5));
            answers.push(yield* acquireAndRelease);
            const ended = (yield* statusAfter(4)).last?.pieces;
            // Observe data only: every answer stays today's allow.
            assert.deepStrictEqual(answers, ["allow", "allow", "allow", "allow"], entry.name);
            return [started, running, ended];
          }),
        );
        assert.deepStrictEqual(counts, [1, 1, 0], entry.name);
      }
      // The holder's dispatch ends with no child before anyone else asks: nothing counts.
      for (const agentSlots of [{ enabled: true, maxPerMachine: 5 }, {}]) {
        const status = yield* run(
          newWorld(),
          {
            agentSlots: {
              enabled: false,
              mode: "observe",
              maxPerMachine: 0,
              minFreeMemoryMb: 0,
              ...agentSlots,
            },
            waitFor: { enabled: true },
          },
          Effect.gen(function* () {
            const gate = yield* SlotGate.SlotGate;
            yield* gate.attachReservations({
              read: Effect.succeed([HOLD]),
              used: () => Effect.void,
            });
            yield* release(yield* gate.acquire({ callerThreadId: waiter, targetInstanceId: MAIN }));
            yield* TestClock.adjust(Duration.seconds(5));
            yield* acquireAndRelease;
            return yield* statusAfter(2);
          }),
        );
        assert.strictEqual(status.last?.pieces, 0, JSON.stringify(agentSlots));
      }
    }),
  );

  it.effect("slots off: a start uses its thread's hold up in every order", () =>
    Effect.gen(function* () {
      const HOLD = { key: "w_held", threadId: "waiter", untilMs: 100_000 };
      // What another thread's decision 5 s after the holder's start counts. Slots on reads the
      // same, as the gate uses the hold up at the holder's decision (the gate test above: 0 once
      // the dispatch ended with no child, 1 while the child runs).
      const cases = [
        // The holder's own store read is slow, or its projection read fails; then its dispatch
        // ends with no child, so the start stops counting before any read sees it.
        { own: "slow", after: "no child", pieces: 0 },
        { own: "fails", after: "no child", pieces: 0 },
        // The holder's observation is skipped (the queue is full); its child shows its run
        // before the next decision, while the queued observations still read.
        { own: "skipped", after: "child runs", pieces: 1 },
        // The child's run shows before the next store read: the start no longer counts, but it
        // still used its hold up (counted as the child's run, once).
        { own: "slow", after: "child runs", pieces: 1 },
      ] as const;
      const got: Array<string> = [];
      for (const entry of cases) {
        const name = `own ${entry.own}, ${entry.after}`;
        const world = newWorld();
        let visible = new Set<string>();
        let runningFails = false;
        const observer = yield* observerFor(
          world,
          Effect.sync(() => (runningFails ? undefined : { visible })),
        );
        const decide = (atMs: number, patch: Partial<SlotObserveInput>) =>
          observer.observe({
            today: ["allow"],
            atMs,
            starting: [],
            held: Effect.succeed([HOLD]),
            startGraceMs: 30_000,
            gateRecords: false,
            ...patch,
          });
        const done = (count: number) => counted(observer.status, count, `${name}: `);
        let decisions = 0;
        if (entry.own === "skipped") {
          // Other threads' observations fill the queue; the first one's store read takes 1 s.
          for (let index = 0; index < OBSERVE_MAX_WAITING; index += 1) {
            yield* decide(0, {
              callerThreadId: `other-${index}`,
              held: Effect.as(Effect.sleep(Duration.seconds(1)), [HOLD]),
            });
            decisions += 1;
          }
        }
        runningFails = entry.own === "fails";
        yield* decide(0, {
          callerThreadId: "waiter",
          ownStart: { token: 1, instanceId: MAIN, atMs: 0 },
          held: entry.own === "slow" ? Effect.never : Effect.succeed([HOLD]),
        });
        decisions += 1;
        yield* settle;
        if (entry.own === "slow") yield* TestClock.adjust(OBSERVE_READ_TIMEOUT);
        if (entry.own !== "skipped") yield* done(decisions);
        runningFails = false;
        if (entry.after === "no child") {
          yield* observer.released(1, 1_000);
        } else {
          yield* observer.started(1, "child");
          visible = new Set(["child"]);
        }
        for (let index = 0; entry.own === "skipped" && index < OBSERVE_MAX_WAITING; index += 1) {
          yield* TestClock.adjust(Duration.seconds(1));
          yield* settle;
        }
        yield* done(decisions);
        yield* decide(5_000, { callerThreadId: "other" });
        const status = yield* done(decisions + 1);
        assert.strictEqual(status.skipped, entry.own === "skipped" ? 1 : 0, name);
        assert.strictEqual(status.last?.readings, "ok", name);
        got.push(`${name}: ${status.last?.pieces}`);
      }
      assert.deepStrictEqual(
        got,
        cases.map((entry) => `own ${entry.own}, ${entry.after}: ${entry.pieces}`),
      );
    }).pipe(Effect.scoped),
  );

  it.effect("a wait store read that hangs never delays the decision; the rule reads slow", () =>
    Effect.gen(function* () {
      const world = newWorld();
      const status = yield* run(
        world,
        { ...observe(), waitFor: { enabled: true } },
        Effect.gen(function* () {
          const gate = yield* SlotGate.SlotGate;
          yield* gate.attachReservations({ read: Effect.never, used: () => Effect.void });
          // No clock is moved before the answer: a decision that waited would never end here.
          assert.strictEqual((yield* acquire).type, "allow");
          yield* settle;
          yield* TestClock.adjust(OBSERVE_READ_TIMEOUT);
          return yield* statusAfter(1);
        }),
      );
      assert.deepInclude(status.last, { rule: "refuse", reason: "unreadable", readings: "slow" });
    }),
  );

  it.effect("two decisions at once: each observed in order, the second counting the first", () =>
    Effect.gen(function* () {
      const world = newWorld();
      const status = yield* run(
        world,
        observe(),
        Effect.gen(function* () {
          yield* TestClock.adjust(CALM_WAIT);
          yield* release(yield* acquire);
          yield* TestClock.adjust(CALM_WAIT);
          const both = yield* Effect.all([acquire, acquire], { concurrency: "unbounded" });
          assert.deepStrictEqual(
            both.map((answer) => answer.type),
            ["allow", "allow"],
          );
          return yield* statusAfter(3);
        }),
      );
      assert.strictEqual(status.observed, 3);
      // The second of the pair saw the first one's starting entry: 768 MB more owed.
      assert.strictEqual(status.last?.pieces, 1);
      assert.strictEqual(status.last?.owedMb, 768);
    }),
  );

  it.effect("slot waits: each granted one counts for the next in the same call", () =>
    Effect.gen(function* () {
      const world = newWorld();
      const status: SlotRuleStatus = yield* run(
        world,
        {
          agentSlots: { enabled: true, mode: "observe", maxPerMachine: 5, reserveSeconds: 60 },
          waitFor: { enabled: true },
        },
        Effect.gen(function* () {
          const gate = yield* SlotGate.SlotGate;
          const grants = yield* gate.grant([
            { key: "w1", threadId: ThreadId.make("waiter-1") },
            { key: "w2", threadId: ThreadId.make("waiter-2") },
          ]);
          assert.deepStrictEqual(
            grants.map((answer) => answer.type),
            ["granted", "granted"],
          );
          return yield* statusAfter(2);
        }),
      );
      assert.strictEqual(status.observed, 2);
      assert.strictEqual(status.last?.owedMb, 768);
      assert.strictEqual(status.last?.pieces, 0);
    }),
  );

  it.effect("the reading's file reads start together: every agent's files at once", () =>
    Effect.gen(function* () {
      // A busy server's event loop runs other work between two turns; reads that each waited for
      // the one before took seconds there. Here a read answers a turn later: count those in flight.
      const world = newWorld();
      world.threads = Array.from({ length: 8 }, (_, index) => ({
        id: `t${index}`,
        unit: `t3code-claude-${index}.scope`,
      }));
      for (const thread of world.threads) scopeFiles(world, thread.unit!, 300);
      const base = hostOf(world);
      let inFlight = 0;
      let most = 0;
      const host: CapacityHost = {
        ...base,
        readFile: (path) => {
          inFlight += 1;
          most = Math.max(most, inFlight);
          return Promise.resolve().then(() => {
            inFlight -= 1;
            return base.readFile(path);
          });
        },
      };
      const observer = yield* observerFor(world, undefined, host);
      const reading = yield* observer.enforceReading(world.threads.map((thread) => thread.id));
      assert.deepStrictEqual(
        [...(reading.facts?.demand.values() ?? [])],
        world.threads.map(() => 300),
      );
      // Four files per agent, all asked before the first answer.
      assert.isAtLeast(most, 4 * world.threads.length);
    }),
  );

  it.effect("the rule's memory keeps only what still counts (#381)", () =>
    Effect.gen(function* () {
      const world = newWorld();
      const HOLD = { key: "w_held", threadId: "waiter", untilMs: 60_000 };
      const observer = yield* observerFor(world);
      let decided = 0;
      /** One decision, observed to the end. */
      const decide = (input: Partial<SlotObserveInput> & { atMs: number }) =>
        Effect.gen(function* () {
          yield* observer.observe({
            today: ["allow"],
            starting: [],
            held: Effect.succeed([HOLD]),
            startGraceMs: 30_000,
            gateRecords: false,
            ...input,
          });
          decided += 1;
          yield* counted(observer.status, decided);
        });
      // Slots off: the holder starts (a dispatch that never ends: a lost release).
      yield* decide({
        atMs: 0,
        callerThreadId: "waiter",
        ownStart: { token: 1, instanceId: MAIN, atMs: 0 },
      });
      assert.deepStrictEqual(yield* observer.kept, { starts: 1, usedHolds: 1, notes: 0 }, "kept");
      // Past its hold's end and the dispatch's safety limit: the next decision lets both go.
      yield* decide({ atMs: DISPATCH_SAFETY_MS, held: Effect.succeed([]) });
      assert.deepStrictEqual(yield* observer.kept, { starts: 0, usedHolds: 0, notes: 0 }, "ended");
      // Slots switched on (the gate keeps the records): the rule's own go at once.
      yield* decide({
        atMs: DISPATCH_SAFETY_MS + 1,
        callerThreadId: "waiter",
        ownStart: { token: 2, instanceId: MAIN, atMs: DISPATCH_SAFETY_MS + 1 },
        held: Effect.succeed([{ ...HOLD, untilMs: 2 * DISPATCH_SAFETY_MS }]),
      });
      yield* decide({ atMs: DISPATCH_SAFETY_MS + 2, gateRecords: true });
      assert.deepStrictEqual(
        yield* observer.kept,
        { starts: 0, usedHolds: 0, notes: 0 },
        "slots on",
      );
      // Switched on while a slots-off observation still waits: the slots-on one counts the hold
      // as the gate does (the gate never used it up).
      const ON = DISPATCH_SAFETY_MS + 3;
      yield* observer.observe({
        today: ["allow"],
        atMs: ON,
        starting: [],
        held: Effect.succeed([{ ...HOLD, untilMs: 2 * DISPATCH_SAFETY_MS }]),
        callerThreadId: "waiter",
        startGraceMs: 30_000,
        gateRecords: false,
        ownStart: { token: 3, instanceId: MAIN, atMs: ON },
      });
      decided += 1;
      yield* decide({
        atMs: ON,
        gateRecords: true,
        held: Effect.succeed([{ ...HOLD, untilMs: 2 * DISPATCH_SAFETY_MS }]),
      });
      assert.strictEqual((yield* observer.status).last?.pieces, 1, "switched on");
      // A start's note that no store read could take (every read hangs): it goes after the
      // dispatch's safety limit, or at once when slots switch on.
      const slow = yield* observerFor(world);
      let slowDecided = 0;
      const decideSlow = (input: Partial<SlotObserveInput> & { atMs: number }) =>
        Effect.gen(function* () {
          yield* slow.observe({
            today: ["allow"],
            starting: [],
            held: Effect.never,
            startGraceMs: 30_000,
            gateRecords: false,
            ...input,
          });
          slowDecided += 1;
          yield* settle;
          yield* TestClock.adjust(OBSERVE_READ_TIMEOUT);
          yield* counted(slow.status, slowDecided);
        });
      const startAt = (atMs: number, token: number) => ({
        atMs,
        callerThreadId: "waiter",
        ownStart: { token, instanceId: MAIN, atMs },
      });
      yield* decideSlow(startAt(0, 1));
      assert.deepStrictEqual(yield* slow.kept, { starts: 1, usedHolds: 0, notes: 1 }, "unread");
      yield* decideSlow({ atMs: DISPATCH_SAFETY_MS });
      assert.deepStrictEqual(yield* slow.kept, { starts: 0, usedHolds: 0, notes: 0 }, "limit");
      yield* decideSlow(startAt(DISPATCH_SAFETY_MS + 1, 2));
      yield* decideSlow({ atMs: DISPATCH_SAFETY_MS + 2, gateRecords: true });
      assert.deepStrictEqual(yield* slow.kept, { starts: 0, usedHolds: 0, notes: 0 }, "slots on");
    }).pipe(Effect.scoped),
  );

  it.effect("a wait store that cannot be read is no good read: the start's note stays (#415)", () =>
    Effect.gen(function* () {
      const world = newWorld();
      const HOLD = { key: "w_held", threadId: caller, untilMs: 100_000 };
      let failing = true;
      const statuses = yield* run(
        world,
        { ...observe(), waitFor: { enabled: true } },
        Effect.gen(function* () {
          const gate = yield* SlotGate.SlotGate;
          yield* gate.attachReservations({
            read: Effect.suspend(() =>
              failing
                ? Effect.fail(
                    new WaitToolFailure({ code: "store_unavailable", message: "newer version" }),
                  )
                : Effect.succeed([HOLD]),
            ),
            used: () => Effect.void,
          });
          // The holder starts while the store cannot be read; its dispatch keeps running.
          assert.strictEqual((yield* acquire).type, "allow");
          const unread = yield* statusAfter(1);
          failing = false;
          // Another thread's decision: the start counts once, its hold is used up (not both).
          yield* gate.acquire({ callerThreadId: ThreadId.make("other"), targetInstanceId: MAIN });
          return [unread, yield* statusAfter(2)] as const;
        }),
      );
      assert.deepInclude(statuses[0].last, { readings: "failed", pieces: null });
      assert.deepInclude(statuses[1].last, { readings: "ok", pieces: 1 });
    }),
  );

  it.effect(
    "a decision outside observe mode drops the notes: a later hold still counts (#415)",
    () =>
      Effect.gen(function* () {
        const world = newWorld();
        let hang = true;
        let inStore: ReadonlyArray<SlotReservation> = [];
        const status = yield* run(
          world,
          { ...observe(), waitFor: { enabled: true } },
          Effect.gen(function* () {
            const gate = yield* SlotGate.SlotGate;
            const settings = yield* ServerSettings.ServerSettingsService;
            yield* gate.attachReservations({
              read: Effect.suspend(() => (hang ? Effect.never : Effect.succeed(inStore))),
              used: () => Effect.void,
            });
            // Slots off: the caller starts (a note), its store read hangs so no read takes the
            // note, and its dispatch ends with no child.
            yield* release(yield* acquire);
            yield* settle;
            yield* TestClock.adjust(OBSERVE_READ_TIMEOUT);
            yield* statusAfter(1);
            // Fixed mode with a limit: the same thread is granted a new hold, which is written.
            hang = false;
            yield* settings.updateSettings({
              agentSlots: { mode: "fixed", enabled: true, maxPerMachine: 5 },
            });
            const grants = yield* gate.grant([{ key: "w_new", threadId: caller }]);
            assert.deepStrictEqual(
              grants.map((grant) => grant.type),
              ["granted"],
            );
            yield* gate.keep(["w_new"]);
            inStore = [
              {
                key: "w_new",
                threadId: caller,
                untilMs: (grants[0] as { untilMs: number }).untilMs,
              },
            ];
            // Back to observe with slots off, well inside the note's 10 minutes.
            yield* settings.updateSettings({ agentSlots: { mode: "observe", enabled: false } });
            yield* gate.acquire({ callerThreadId: ThreadId.make("other"), targetInstanceId: MAIN });
            return yield* statusAfter(2);
          }),
        );
        // The new hold was granted after the start: it counts.
        assert.deepInclude(status.last, { readings: "ok", pieces: 1 });
      }),
  );

  it.effect("a second start of the same thread renews its note's time (#415)", () =>
    Effect.gen(function* () {
      const world = newWorld();
      const slow = yield* observerFor(world);
      let decided = 0;
      const decideSlow = (input: Partial<SlotObserveInput> & { atMs: number }) =>
        Effect.gen(function* () {
          yield* slow.observe({
            today: ["allow"],
            starting: [],
            held: Effect.never,
            startGraceMs: 30_000,
            gateRecords: false,
            ...input,
          });
          decided += 1;
          yield* settle;
          yield* TestClock.adjust(OBSERVE_READ_TIMEOUT);
          yield* counted(slow.status, decided);
        });
      const startAt = (atMs: number, token: number) => ({
        atMs,
        callerThreadId: "waiter",
        ownStart: { token, instanceId: MAIN, atMs },
      });
      // A hold may outlive the note's limit (`reserveSeconds` over 600): the later start's note
      // must still take it.
      yield* decideSlow(startAt(0, 1));
      yield* decideSlow(startAt(DISPATCH_SAFETY_MS / 2, 2));
      yield* decideSlow({ atMs: DISPATCH_SAFETY_MS });
      assert.strictEqual((yield* slow.kept).notes, 1, "renewed");
      yield* decideSlow({ atMs: DISPATCH_SAFETY_MS * 1.5 });
      assert.strictEqual((yield* slow.kept).notes, 0, "ended");
    }).pipe(Effect.scoped),
  );

  it("nests a systemd slice the way systemd does", () => {
    assert.strictEqual(
      slicePath("app-t3code-agents-0123.slice"),
      "/app.slice/app-t3code.slice/app-t3code-agents.slice/app-t3code-agents-0123.slice",
    );
  });
});

describe("SlotGate enforce mode", () => {
  const ENFORCE_BASE = {
    enabled: false,
    mode: "enforce",
    maxPerMachine: 0,
    minFreeMemoryMb: 0,
  };
  const run = <A, E>(
    world: World,
    settings: DeepPartial<ServerSettingsValue>,
    body: Effect.Effect<A, E, SlotGate.SlotGate | ServerSettings.ServerSettingsService>,
    peaksFile: Layer.Layer<AgentPeaksFile.AgentPeaksFile> | null = null,
    kit: Layer.Layer<KitFacts.KitFacts> | null = null,
  ) =>
    runGate(
      world,
      { ...settings, agentSlots: { ...ENFORCE_BASE, ...settings.agentSlots } },
      body,
      peaksFile,
      kit,
    );
  // Literal names (capacity-rule.json), so these fail on a build without the kinds.
  const LIGHT_KIND = "agent-light";
  const WRITER_KIND = "agent-writer";
  /** `availableMb` free on the 16 GB machine, and the kernel's OOM kill count. */
  const enforceWorld = (availableMb: number, oomKills = 0) => {
    const world = newWorld();
    world.files.set(
      "/proc/meminfo",
      `MemTotal:       16777216 kB\nMemFree:         1048576 kB\nMemAvailable:   ${availableMb * 1024} kB\nSwapCached:            0 kB\nSwapTotal:       4194304 kB\nSwapFree:        4194304 kB\n`,
    );
    world.files.set("/proc/vmstat", `nr_free_pages 1\noom_kill ${oomKills}\n`);
    return world;
  };
  const ask = (kind?: string) =>
    SlotGate.SlotGate.pipe(
      Effect.flatMap((gate) =>
        gate.acquire({
          callerThreadId: caller,
          targetInstanceId: MAIN,
          ...(kind === undefined ? {} : { kind }),
        }),
      ),
    );
  const status = SlotGate.SlotGate.pipe(Effect.flatMap((gate) => gate.observed));
  /**
   * The first writer decision after a (re)start is "elevated" (under the floor of two it may still
   * start: released at once); past the calm wait the rule decides. Its answer.
   */
  const warmUp = Effect.gen(function* () {
    const first = yield* ask(WRITER_KIND);
    yield* SlotGate.SlotGate.pipe(
      Effect.flatMap((gate) => gate.release(first.type === "allow" ? first.token : null)),
    );
    yield* TestClock.adjust(CALM_WAIT);
    return first;
  });

  it.effect("no settings: the rule decides, and wait_list shows it with the fallback", () =>
    Effect.gen(function* () {
      const world = enforceWorld(12_000);
      world.threads = TWO_RUNNING;
      const [allowed, shown] = yield* run(
        world,
        {},
        Effect.gen(function* () {
          const first = yield* warmUp;
          assert.strictEqual(first.type, "refuse");
          // Right after a start the reason says so, not "under pressure".
          if (first.type === "refuse") {
            assert.include(first.message, "started a short while ago");
            assert.notInclude(first.message, "under pressure");
          }
          return [yield* ask(), yield* status] as const;
        }),
      );
      assert.strictEqual(allowed.type, "allow");
      assert.deepInclude(shown, { mode: "enforce", fallback: true, observed: 2 });
      assert.deepInclude(shown?.last, { rule: "allow", reason: "fits", pieces: 2 });
    }),
  );

  it.effect("two starts in one second: the second counts the first", () =>
    Effect.gen(function* () {
      // Margin 2458 MB; two running agents with no reading owe a writer's growth each (2 x 384):
      // 574 MB left, one agent. Beside it the first start owes its whole cost (384): 190.
      const world = enforceWorld(3_800);
      world.threads = TWO_RUNNING;
      const [first, second, shown] = yield* run(
        world,
        {},
        Effect.gen(function* () {
          yield* warmUp;
          const first = yield* ask(LIGHT_KIND);
          const second = yield* ask(LIGHT_KIND);
          return [first, second, yield* status] as const;
        }),
      );
      assert.strictEqual(first.type, "allow");
      assert.strictEqual(second.type, "refuse");
      if (second.type === "refuse") {
        assert.include(second.message, "only 190 MB of memory is free for new work");
        assert.deepInclude(second.refusal, { type: "full" });
      }
      assert.deepInclude(shown?.last, { rule: "refuse", reason: "budget", owedMb: 1152 });
    }),
  );

  it.effect(
    "a restart mid-run counts every running agent as a writer, elevated and in fallback",
    () =>
      Effect.gen(function* () {
        const world = enforceWorld(12_000);
        world.threads = [];
        const before = yield* run(
          world,
          {},
          Effect.gen(function* () {
            const gate = yield* SlotGate.SlotGate;
            yield* warmUp;
            for (const id of ["l1", "l2", "l3", "l4"]) {
              const allowed = yield* ask(LIGHT_KIND);
              assert.strictEqual(allowed.type, "allow", id);
              yield* gate.started(
                allowed.type === "allow" ? allowed.token : null,
                ThreadId.make(id),
              );
              world.threads.push({ id, unit: `${id}.scope` });
              scopeFiles(world, `${id}.scope`, 200);
            }
            return [yield* ask(WRITER_KIND), yield* status] as const;
          }),
        );
        // Light at 200 MB, just started: each owes the rest of its cost (184).
        assert.strictEqual(before[0].type, "allow");
        assert.deepInclude(before[1]?.last, { pieces: 4, owedMb: 4 * 184 });
        // A new gate (a server restart, the four still running) knows no kinds: four writers, each
        // new to it, so 568 MB short of a writer's cost. Memory decides, no count.
        const after = yield* run(
          world,
          {},
          Effect.gen(function* () {
            yield* warmUp;
            return [yield* ask(WRITER_KIND), yield* status] as const;
          }),
        );
        assert.strictEqual(after[0].type, "allow");
        assert.deepInclude(after[1]?.last, {
          reason: "fits",
          pieces: 4,
          owedMb: 4 * 568,
        });
        assert.strictEqual(after[1]?.fallback, true);
      }),
  );

  /**
   * One light child `id` the gate starts runs at `mb` (`null`: a shared scope, none of its own, so
   * its memory cannot be read; `"never"`: it never shows a run), then ends. It lasts `lasts`
   * seconds: read by an ask beside it at its start and again at its end (`null`: read once, a
   * child that failed at its start). Two agents run beside it throughout.
   */
  const lightRun = (
    world: World,
    id: string,
    mb: number | null | "never",
    lasts: number | null = 30,
  ) =>
    Effect.gen(function* () {
      const gate = yield* SlotGate.SlotGate;
      const allowed = yield* ask(LIGHT_KIND);
      assert.strictEqual(allowed.type, "allow");
      const token = allowed.type === "allow" ? allowed.token : null;
      yield* gate.started(token, ThreadId.make(id));
      yield* gate.release(token);
      if (mb !== "never") {
        world.threads.push(mb === null ? { id } : { id, unit: `${id}.scope` });
        if (mb !== null) scopeFiles(world, `${id}.scope`, mb);
        // Each ask while it runs reads its memory (and its start entry ends: it shows a run).
        const askBeside = ask(LIGHT_KIND).pipe(
          Effect.flatMap((beside) => gate.release(beside.type === "allow" ? beside.token : null)),
        );
        yield* askBeside;
        if (lasts !== null) {
          yield* TestClock.adjust(Duration.seconds(lasts));
          yield* askBeside;
        }
      } else {
        // Its start entry ends only past the dispatch's safety time.
        yield* TestClock.adjust(Duration.millis(DISPATCH_SAFETY_MS + 1));
      }
      world.threads = [...TWO_RUNNING];
    });

  /**
   * Light children run one after another, one at each of `runs`; then the next light start beside
   * two running agents. Margin 2458 MB; the two owe 768 MB: 574 MB free.
   */
  const afterRuns = (
    runs: ReadonlyArray<number | null | "never">,
    peaksFile: Layer.Layer<AgentPeaksFile.AgentPeaksFile> | null = null,
    lasts: number | null = 30,
  ) =>
    Effect.gen(function* () {
      const world = enforceWorld(3_800);
      world.threads = [...TWO_RUNNING];
      return yield* run(
        world,
        {},
        Effect.gen(function* () {
          yield* warmUp;
          for (const [index, mb] of runs.entries()) {
            yield* lightRun(world, `l${index + 1}`, mb, lasts);
          }
          return [yield* ask(LIGHT_KIND), yield* status] as const;
        }),
        peaksFile,
      );
    });

  /** Two light children run at `mb` (one run never sets a cost); then the next light start. */
  const afterTwoRuns = (
    mb: number,
    peaksFile: Layer.Layer<AgentPeaksFile.AgentPeaksFile> | null = null,
  ) => afterRuns([mb, mb], peaksFile);

  /** Each kind's run peaks (MB) of `peaks`, without the times the runs ended. */
  const mbsOf = (peaks: AgentPeaks | undefined) =>
    peaks === undefined
      ? undefined
      : Object.fromEntries(
          Object.entries(peaks).map(([kind, runs]) => [kind, runs.map((r) => r.mb)]),
        );

  /** A peaks file in memory: `loaded` to load, and each write kept in `saves`, after `writable`. */
  const memoryPeaksFile = (
    saves: Array<AgentPeaks>,
    writable: Deferred.Deferred<void> | null = null,
    loaded: AgentPeaks = {},
  ) =>
    Layer.succeed(AgentPeaksFile.AgentPeaksFile, {
      load: () => Effect.succeed(loaded),
      save: (peaks) =>
        (writable === null ? Effect.void : Deferred.await(writable)).pipe(
          Effect.andThen(Effect.sync(() => saves.push(peaks) > 0)),
        ),
    });

  /** A new gate (a restart) over `peaksFile`: the next light start beside two running agents. */
  const afterRestart = (peaksFile: Layer.Layer<AgentPeaksFile.AgentPeaksFile>) =>
    Effect.gen(function* () {
      const world = enforceWorld(3_800);
      world.threads = [...TWO_RUNNING];
      return yield* run(
        world,
        {},
        Effect.gen(function* () {
          yield* warmUp;
          return [yield* ask(LIGHT_KIND), yield* status] as const;
        }),
        peaksFile,
      );
    });

  /** A fresh state folder (a real path: macOS temp dirs sit behind a symlink). */
  const stateBase = Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    return yield* fs.realPath(yield* fs.makeTempDirectoryScoped({ prefix: "t3-agent-peaks-" }));
  });

  it.effect("the light cost learned from two 1000 MB runs still applies after a restart", () =>
    Effect.gen(function* () {
      const baseDir = yield* stateBase;
      const [first] = yield* afterTwoRuns(1000, peaksFileIn(baseDir));
      assert.strictEqual(first.type, "refuse");
      // The runs' peaks are on disk, in the server's state folder.
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const text = yield* fs.readFileString(
        path.join(baseDir, "userdata", AgentPeaksFile.AGENT_PEAKS_FILE),
      );
      const file = JSON.parse(text) as { version: number; peaks: AgentPeaks };
      assert.strictEqual(file.version, 2);
      assert.deepStrictEqual(mbsOf(file.peaks), { [LIGHT_KIND]: [1000, 1000] });
      // A new gate over the same folder still owes 1152 MB (on main: back to 384 MB, allowed).
      const [next, shown] = yield* afterRestart(peaksFileIn(baseDir));
      assert.strictEqual(next.type, "refuse");
      if (next.type === "refuse") assert.include(next.message, "574 MB of memory is free");
      assert.deepInclude(shown?.last, { rule: "refuse", reason: "budget", costMb: 1152 });
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect("a peaks file that does not decode leaves the rule's start costs", () =>
    Effect.gen(function* () {
      const baseDir = yield* stateBase;
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const stateDir = path.join(baseDir, "userdata");
      yield* fs.makeDirectory(stateDir, { recursive: true });
      yield* fs.writeFileString(path.join(stateDir, AgentPeaksFile.AGENT_PEAKS_FILE), "{ not json");
      const [next, shown] = yield* afterRestart(peaksFileIn(baseDir));
      assert.strictEqual(next.type, "allow");
      assert.deepInclude(shown?.last, { rule: "allow", reason: "fits", costMb: 384 });
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect("two light runs that used 1000 MB make the next light start owe 1152 MB", () =>
    Effect.gen(function* () {
      const [next, shown] = yield* afterTwoRuns(1000);
      assert.strictEqual(next.type, "refuse");
      if (next.type === "refuse") assert.include(next.message, "574 MB of memory is free");
      assert.deepInclude(shown?.last, { rule: "refuse", reason: "budget", costMb: 1152 });
    }),
  );

  it.effect("light runs that stayed small keep the rule's light cost", () =>
    Effect.gen(function* () {
      const [next, shown] = yield* afterTwoRuns(200);
      assert.strictEqual(next.type, "allow");
      assert.deepInclude(shown?.last, { rule: "allow", reason: "fits", costMb: 384 });
    }),
  );

  it.effect("ten light runs that stayed small lower the light cost below its start cost", () =>
    Effect.gen(function* () {
      // Nine runs at 200 MB keep the start cost (384 MB); the tenth lowers it to 256 MB (230, up to
      // 128 MB). On main: 384 MB however many runs.
      const [nine] = yield* afterRuns(Array(9).fill(200)).pipe(Effect.map(([, shown]) => [shown]));
      assert.deepInclude(nine?.last, { rule: "allow", reason: "fits", costMb: 384 });
      const [next, shown] = yield* afterRuns(Array(10).fill(200));
      assert.strictEqual(next.type, "allow");
      assert.deepInclude(shown?.last, { rule: "allow", reason: "fits", costMb: 256 });
    }),
  );

  it.effect("one big run leaves a lowered light cost as it is, the second raises it", () =>
    Effect.gen(function* () {
      const [, one] = yield* afterRuns([...Array(10).fill(200), 5000]);
      assert.deepInclude(one?.last, { rule: "allow", reason: "fits", costMb: 256 });
      const [next, shown] = yield* afterRuns([...Array(10).fill(200), 5000, 1000]);
      assert.strictEqual(next.type, "refuse");
      assert.deepInclude(shown?.last, { rule: "refuse", reason: "budget", costMb: 1152 });
    }),
  );

  it.effect("children with no memory of their own to read, or no run shown, teach nothing", () =>
    Effect.gen(function* () {
      // A shared scope (no `ownScope`: its demand is unread) or a child that never shows a run
      // records no peak: ten of them keep the start cost and write nothing. A guard: as on main.
      const saves: Array<AgentPeaks> = [];
      const [next, shown] = yield* afterRuns(
        [...Array(5).fill(null), ...Array(5).fill("never")],
        memoryPeaksFile(saves),
      );
      assert.strictEqual(next.type, "allow");
      assert.deepInclude(shown?.last, { rule: "allow", reason: "fits", costMb: 384 });
      assert.deepStrictEqual(saves, []);
    }),
  );

  it.effect("a run's end is learned at the next 30 s reading, with no decision in between", () =>
    Effect.gen(function* () {
      const world = enforceWorld(3_800);
      world.threads = [...TWO_RUNNING];
      const saves: Array<AgentPeaks> = [];
      yield* run(
        world,
        {},
        Effect.gen(function* () {
          yield* warmUp;
          yield* lightRun(world, "l1", 1000);
          assert.deepStrictEqual(saves, []);
          // No ask: the timer's reading sees l1 gone (on main only the next decision did).
          yield* TestClock.adjust(Duration.seconds(30));
          yield* settle;
          assert.deepStrictEqual(saves.map(mbsOf), [{ [LIGHT_KIND]: [1000] }]);
        }),
        memoryPeaksFile(saves),
      );
    }),
  );

  it.effect("tells a started child's agent scope its kind, and forgets it once the run ended", () =>
    Effect.gen(function* () {
      const world = enforceWorld(3_800);
      world.threads = [...TWO_RUNNING];
      yield* run(
        world,
        {},
        Effect.gen(function* () {
          yield* warmUp;
          yield* lightRun(world, "l1", 1000);
          // The host kit learns each kind from the units named so (agent-units.json).
          assert.deepStrictEqual(world.marks, [["l1", LIGHT_KIND]]);
          yield* TestClock.adjust(Duration.seconds(30));
          yield* settle;
          assert.deepStrictEqual(world.marks, [
            ["l1", LIGHT_KIND],
            ["l1", undefined],
          ]);
        }),
      );
    }),
  );

  it.effect("a save that hangs never blocks an admission; the stop still writes the newest", () =>
    Effect.gen(function* () {
      const world = enforceWorld(3_800);
      world.threads = [...TWO_RUNNING];
      const saves: Array<AgentPeaks> = [];
      const writable = yield* Deferred.make<void>();
      const answers = yield* run(
        world,
        {},
        Effect.gen(function* () {
          yield* warmUp;
          yield* lightRun(world, "l1", 1000);
          // This ask ends l1's run, and its save hangs (on main: under the gate's lock, so the
          // ask, and every later one, waits for the disk).
          const asks = yield* Effect.forkChild(
            Effect.all([ask(LIGHT_KIND), ask(LIGHT_KIND), status]),
          );
          for (let turn = 0; turn < 200 && asks.pollUnsafe() === undefined; turn += 1) {
            yield* settle;
          }
          const answered = asks.pollUnsafe() !== undefined;
          yield* Deferred.succeed(writable, undefined);
          assert.isTrue(answered, "an ask waited for the hung save");
          return yield* Fiber.join(asks);
        }),
        memoryPeaksFile(saves, writable, { [LIGHT_KIND]: [{ mb: 1000, atMs: 0 }] }),
      );
      // The learned cost applied at once, and the newest peaks reached the disk by the stop.
      assert.deepStrictEqual(
        answers.slice(0, 2).map((answer) => (answer as { type: string }).type),
        ["refuse", "refuse"],
      );
      assert.deepInclude(answers[2]?.last, { reason: "budget", costMb: 1152 });
      assert.deepStrictEqual(mbsOf(saves.at(-1)), { [LIGHT_KIND]: [1000, 1000] });
    }),
  );

  it.effect(
    "ten small runs kept on disk lower the cost after a restart, never under the floor",
    () =>
      Effect.gen(function* () {
        const baseDir = yield* stateBase;
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        const stateDir = path.join(baseDir, "userdata");
        const file = path.join(stateDir, AgentPeaksFile.AGENT_PEAKS_FILE);
        yield* fs.makeDirectory(stateDir, { recursive: true });
        // Twenty 1 MB runs (a tiny or hostile file) learn 128 MB: the floor, 50 % of 384, wins.
        const runs = (mb: number) => Array.from({ length: 20 }, () => ({ mb, atMs: 0 }));
        yield* fs.writeFileString(
          file,
          JSON.stringify({ version: 2, peaks: { [LIGHT_KIND]: runs(1) } }),
        );
        const [, floor] = yield* afterRestart(peaksFileIn(baseDir));
        assert.deepInclude(floor?.last, { rule: "allow", reason: "fits", costMb: 192 });
        // Runs that are no readings (zero, negative) are no runs: the start cost.
        yield* fs.writeFileString(
          file,
          `{ "version": 2, "peaks": { "${LIGHT_KIND}": ${JSON.stringify(runs(0)).slice(0, -1)}, { "mb": -1, "atMs": 0 }, { "mb": 1e400, "atMs": 0 }] } }`,
        );
        const [, bad] = yield* afterRestart(peaksFileIn(baseDir));
        assert.deepInclude(bad?.last, { rule: "allow", reason: "fits", costMb: 384 });
        // A version 1 file's runs have no time: old, no runs, the start cost (never their highest).
        yield* fs.writeFileString(
          file,
          JSON.stringify({ version: 1, peaks: { [LIGHT_KIND]: Array(20).fill(1) } }),
        );
        const [, old] = yield* afterRestart(peaksFileIn(baseDir));
        assert.deepInclude(old?.last, { rule: "allow", reason: "fits", costMb: 384 });
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect("a newer server's peaks file is left as it is: start costs, never written over", () =>
    Effect.gen(function* () {
      const baseDir = yield* stateBase;
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const stateDir = path.join(baseDir, "userdata");
      const file = path.join(stateDir, AgentPeaksFile.AGENT_PEAKS_FILE);
      yield* fs.makeDirectory(stateDir, { recursive: true });
      const newer = JSON.stringify({ version: 3, kinds: { [LIGHT_KIND]: { runs: [5000] } } });
      yield* fs.writeFileString(file, newer);
      // This server still learns in memory (1152 MB after two 1000 MB runs)...
      const [next, shown] = yield* afterTwoRuns(1000, peaksFileIn(baseDir));
      assert.strictEqual(next.type, "refuse");
      assert.deepInclude(shown?.last, { reason: "budget", costMb: 1152 });
      // ...and leaves the newer file alone (on main: written over as version 2).
      assert.strictEqual(yield* fs.readFileString(file), newer);
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect("a newer server's file written after this server started is never written over", () =>
    Effect.gen(function* () {
      const baseDir = yield* stateBase;
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const stateDir = path.join(baseDir, "userdata");
      const file = path.join(stateDir, AgentPeaksFile.AGENT_PEAKS_FILE);
      const newer = JSON.stringify({ version: 3, kinds: { [LIGHT_KIND]: { runs: [5000] } } });
      const world = enforceWorld(3_800);
      world.threads = [...TWO_RUNNING];
      yield* run(
        world,
        {},
        Effect.gen(function* () {
          yield* warmUp;
          // No file at load; a newer server writes its own before this one's next write.
          yield* fs.makeDirectory(stateDir, { recursive: true });
          yield* fs.writeFileString(file, newer);
          yield* lightRun(world, "l1", 1000);
          yield* ask(LIGHT_KIND);
        }),
        peaksFileIn(baseDir),
      );
      // On main: written over as version 2 (the newer file was checked for only at load).
      assert.strictEqual(yield* fs.readFileString(file), newer);
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect("a peaks file that cannot be read is never written over", () =>
    Effect.gen(function* () {
      // As root every file reads: nothing to show.
      if (process.getuid?.() === 0) return;
      const baseDir = yield* stateBase;
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const stateDir = path.join(baseDir, "userdata");
      const file = path.join(stateDir, AgentPeaksFile.AGENT_PEAKS_FILE);
      yield* fs.makeDirectory(stateDir, { recursive: true });
      const kept = JSON.stringify({
        version: 2,
        peaks: { [LIGHT_KIND]: Array.from({ length: 20 }, () => ({ mb: 5000, atMs: 0 })) },
      });
      yield* fs.writeFileString(file, kept);
      // The read fails (EACCES): start costs, learned in memory only...
      const [next, shown] = yield* withAccessDenied(
        file,
        "read",
        afterTwoRuns(1000, peaksFileIn(baseDir)),
      );
      assert.strictEqual(next.type, "refuse");
      assert.deepInclude(shown?.last, { reason: "budget", costMb: 1152 });
      // ...and the twenty runs it holds are still there (on main: replaced by this server's own).
      assert.strictEqual(yield* fs.readFileString(file), kept);
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.each(["stop", "sample"] as const)(
    "a write that failed is tried again by the %s",
    (retryBefore) =>
      Effect.gen(function* () {
        // The first write fails (a full disk), every later one works.
        const tries: Array<AgentPeaks> = [];
        const file = Layer.succeed(AgentPeaksFile.AgentPeaksFile, {
          load: () => Effect.succeed({}),
          save: (peaks) => Effect.sync(() => tries.push(peaks) > 1),
        });
        const world = enforceWorld(3_800);
        world.threads = [...TWO_RUNNING];
        yield* run(
          world,
          {},
          Effect.gen(function* () {
            yield* warmUp;
            yield* lightRun(world, "l1", 1000);
            // This ask ends l1's run; the writer's write fails before the stop.
            yield* ask(LIGHT_KIND);
            yield* settle;
            assert.strictEqual(tries.length, 1);
            if (retryBefore === "sample") {
              // The next 30 s reading wakes the writer: it tries again (on main: never).
              yield* TestClock.adjust(Duration.seconds(30));
              yield* settle;
              assert.strictEqual(tries.length, 2);
            }
          }),
          file,
        );
        // The second try worked: the stop writes nothing more.
        // On main: one try; the stop took the failed write for written.
        assert.deepStrictEqual(tries.map(mbsOf), [
          { [LIGHT_KIND]: [1000] },
          { [LIGHT_KIND]: [1000] },
        ]);
      }),
  );

  it.effect("runs read only once never lower a cost; two big ones still raise it", () =>
    Effect.gen(function* () {
      // Ten children that failed soon after starting (one reading each, 200 MB): no runs, the
      // start cost (on main: lowered to 256 MB, toward the 50 % floor).
      const saves: Array<AgentPeaks> = [];
      const [, short] = yield* afterRuns(Array(10).fill(200), memoryPeaksFile(saves), null);
      assert.deepInclude(short?.last, { rule: "allow", reason: "fits", costMb: 384 });
      assert.deepStrictEqual(saves, []);
      // Two runs read once at 1000 MB raise it, as longer runs do.
      const [next, shown] = yield* afterRuns([1000, 1000], null, null);
      assert.strictEqual(next.type, "refuse");
      assert.deepInclude(shown?.last, { reason: "budget", costMb: 1152 });
    }),
  );

  it.effect("runs read twice within one sample interval never lower a cost either", () =>
    Effect.gen(function* () {
      // Ten failed starts, each read by two asks a moment apart (a slot filler retrying): no
      // runs, the start cost (at ecd57978: two readings counted as a real run, 256 MB).
      const [, quick] = yield* afterRuns(Array(10).fill(200), null, 0);
      assert.deepInclude(quick?.last, { rule: "allow", reason: "fits", costMb: 384 });
      const [, almost] = yield* afterRuns(Array(10).fill(200), null, 29);
      assert.deepInclude(almost?.last, { rule: "allow", reason: "fits", costMb: 384 });
      // Runs whose readings span the 30 s sample interval lower it (as "ten light runs ...").
      const [, lasted] = yield* afterRuns(Array(10).fill(200), null, 30);
      assert.deepInclude(lasted?.last, { rule: "allow", reason: "fits", costMb: 256 });
    }),
  );

  it.effect("a peaks file that can no longer be read after load is left alone, logged once", () =>
    Effect.gen(function* () {
      if (process.getuid?.() === 0) return;
      const baseDir = yield* stateBase;
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      const stateDir = path.join(baseDir, "userdata");
      const file = path.join(stateDir, AgentPeaksFile.AGENT_PEAKS_FILE);
      yield* fs.makeDirectory(stateDir, { recursive: true });
      const kept = JSON.stringify({ version: 2, peaks: { [LIGHT_KIND]: [{ mb: 300, atMs: 0 }] } });
      yield* fs.writeFileString(file, kept);
      const warnings: Array<string> = [];
      const saved = yield* Queue.unbounded<boolean>();
      const world = enforceWorld(3_800);
      world.threads = [...TWO_RUNNING];
      yield* run(
        world,
        {},
        Effect.gen(function* () {
          yield* warmUp;
          // Read at load; then it can no longer be read (mode changed, EIO).
          yield* withAccessDenied(
            file,
            "read",
            Effect.gen(function* () {
              yield* lightRun(world, "l1", 1000);
              yield* ask(LIGHT_KIND);
              yield* settle;
              for (let sample = 0; sample < 3; sample += 1) {
                yield* TestClock.adjust(Duration.seconds(30));
                yield* settle;
              }
              // The writer met the unreadable file (its save is real I/O, not a scheduler turn).
              yield* Queue.take(saved);
            }),
          );
          // Readable again: memory only still, so nothing is written over.
          yield* TestClock.adjust(Duration.seconds(30));
          yield* settle;
        }),
        peaksFileSavesIn(baseDir, saved),
      ).pipe(
        Effect.provide(
          Logger.layer(
            [
              Logger.make((entry) => {
                const message = String(entry.message);
                if (message.includes("learned agent costs")) warnings.push(message);
              }),
            ],
            { mergeWithExisting: false },
          ),
        ),
      );
      // At ecd57978: the same warning at every 30 s reading, and the file written over once
      // readable again.
      assert.strictEqual(yield* fs.readFileString(file), kept);
      assert.strictEqual(
        warnings.filter((message) => message.includes("could not be read")).length,
        1,
        warnings.join("\n"),
      );
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect("a light role whose growth cannot be read counts as a writer", () =>
    Effect.gen(function* () {
      // Four agents started as light, with no scopes to read (growth unseen): while fresh each
      // owes its full unread writer cost (4 x 768); once settled
      // (after AGENT_SETTLE_MS), four writers at a light start with two growths (768).
      const world = enforceWorld(12_000);
      world.threads = [];
      const [light, freshShown, settledShown] = yield* run(
        world,
        {},
        Effect.gen(function* () {
          const gate = yield* SlotGate.SlotGate;
          yield* warmUp;
          for (const id of ["l1", "l2", "l3", "l4"]) {
            const allowed = yield* ask(LIGHT_KIND);
            assert.strictEqual(allowed.type, "allow", id);
            yield* gate.started(allowed.type === "allow" ? allowed.token : null, ThreadId.make(id));
            world.threads.push({ id });
          }
          const light = yield* ask(LIGHT_KIND);
          const freshShown = yield* status;
          yield* release(light);
          yield* TestClock.adjust(Duration.millis(AGENT_SETTLE_MS));
          yield* ask(LIGHT_KIND);
          return [light, freshShown, yield* status] as const;
        }),
      );
      assert.strictEqual(light.type, "allow");
      assert.deepInclude(freshShown?.last, { pieces: 4, owedMb: 4 * 768 });
      assert.deepInclude(settledShown?.last, { pieces: 4, owedMb: 2 * 384 });
    }),
  );

  it.effect("the fallback ends after ten calm minutes and trips again on a new OOM kill", () =>
    Effect.gen(function* () {
      const world = enforceWorld(12_000, 7);
      world.threads = Array.from({ length: 10 }, (_, index) => ({ id: `r${index}` }));
      const [fixed, lifted, tripped, shown] = yield* run(
        world,
        {},
        Effect.gen(function* () {
          yield* warmUp;
          // Ten running: the fixed ceiling while in fallback (after a start too).
          const fixed = yield* ask(LIGHT_KIND);
          yield* TestClock.adjust(Duration.minutes(10));
          // Kills from before the start are no new kill: the derived ceiling (24) applies.
          const lifted = yield* ask(LIGHT_KIND);
          yield* SlotGate.SlotGate.pipe(
            Effect.flatMap((gate) => gate.release(lifted.type === "allow" ? lifted.token : null)),
          );
          world.files.set("/proc/vmstat", "oom_kill 8\n");
          const tripped = yield* ask(LIGHT_KIND);
          return [fixed, lifted, tripped, yield* status] as const;
        }),
      );
      assert.strictEqual(fixed.type, "refuse");
      if (fixed.type === "refuse") assert.include(fixed.message, "the limit is 10 now");
      assert.strictEqual(lifted.type, "allow");
      assert.strictEqual(tripped.type, "refuse");
      assert.deepInclude(shown, { fallback: true });
      assert.deepInclude(shown?.last, { reason: "ceiling" });
    }),
  );

  it.effect("readings that fail refuse (unreadable), never fit; it recovers after calm", () =>
    Effect.gen(function* () {
      const world = enforceWorld(12_000);
      world.threads = TWO_RUNNING;
      const [thrown, shown, calming, back] = yield* run(
        world,
        {},
        Effect.gen(function* () {
          yield* warmUp;
          world.host = "throw";
          const thrown = yield* ask(LIGHT_KIND);
          const shown = yield* status;
          world.host = "ok";
          // Unreadable left the level elevated: calm again before the rule says yes to a writer.
          const calming = yield* ask(WRITER_KIND);
          yield* TestClock.adjust(CALM_WAIT);
          return [thrown, shown, calming, yield* ask(LIGHT_KIND)] as const;
        }),
      );
      assert.strictEqual(thrown.type, "refuse");
      if (thrown.type === "refuse") {
        assert.include(
          thrown.message,
          "cannot be read now and 2 agents are running or starting; only 2 start without readings",
        );
      }
      assert.deepInclude(shown?.last, { rule: "refuse", reason: "unreadable", level: "elevated" });
      assert.strictEqual(calming.type, "refuse");
      assert.strictEqual(back.type, "allow");
    }),
  );

  it.effect("Windows: its free memory decides, starts count each other, no reading refuses", () =>
    Effect.gen(function* () {
      const world: World = {
        ...newWorld(),
        files: new Map(),
        noScopes: true,
        windowsFreeMb: 12_000,
      };
      world.threads = TWO_RUNNING;
      const answers = yield* run(
        world,
        {},
        Effect.gen(function* () {
          yield* warmUp;
          const roomy = yield* ask(WRITER_KIND);
          yield* SlotGate.SlotGate.pipe(
            Effect.flatMap((gate) => gate.release(roomy.type === "allow" ? roomy.token : null)),
          );
          yield* TestClock.adjust(Duration.millis(AGENT_SETTLE_MS)); // the two are past their start
          world.windowsFreeMb = 3_800; // as "two starts in one second", on Windows
          const first = yield* ask(LIGHT_KIND);
          const second = yield* ask(LIGHT_KIND);
          yield* SlotGate.SlotGate.pipe(
            Effect.flatMap((gate) => gate.release(first.type === "allow" ? first.token : null)),
          );
          world.windowsFreeMb = Number.NaN;
          return { roomy, first, second, unread: yield* ask(LIGHT_KIND) };
        }),
      );
      assert.strictEqual(answers.roomy.type, "allow");
      assert.strictEqual(answers.first.type, "allow");
      assert.strictEqual(answers.second.type, "refuse");
      if (answers.second.type === "refuse") {
        assert.include(answers.second.message, "of memory is free for new work");
      }
      assert.strictEqual(answers.unread.type, "refuse");
      if (answers.unread.type === "refuse") {
        assert.include(answers.unread.message, "cannot be read now");
      }
    }),
  );

  it.effect("a restart lifts on the gate's own readings, with no asks in between", () =>
    Effect.gen(function* () {
      const world = enforceWorld(12_000);
      world.threads = TWO_RUNNING;
      const first = yield* run(
        world,
        {},
        Effect.gen(function* () {
          // No ask for a minute and a half: the timer reads the machine every 30 s.
          yield* TestClock.adjust(Duration.seconds(91));
          return yield* ask(LIGHT_KIND);
        }),
      );
      assert.strictEqual(first.type, "allow");
    }),
  );

  it.effect("a reading of the timer that crashes does not end the timer", () =>
    Effect.gen(function* () {
      const world = enforceWorld(12_000);
      world.threads = TWO_RUNNING;
      // The timer's first reading (at the start) crashes; the next ones still come every 30 s,
      // so the calm wait starts at 30 s and the level lifts at 90 s without any ask.
      world.scopeDies = 1;
      const first = yield* run(
        world,
        {},
        Effect.gen(function* () {
          yield* TestClock.adjust(Duration.seconds(91));
          const reads = world.hostReads;
          const answer = yield* ask(LIGHT_KIND);
          return { answer, reads };
        }),
      );
      assert.strictEqual(world.scopeDies, 0, "the crash happened");
      assert.isAbove(first.reads, 0, "the timer read the machine after the crash");
      assert.strictEqual(first.answer.type, "allow");
    }),
  );

  it.effect(
    "readings that fail: the floor starts with none running, then the fixed 10 by count",
    () =>
      Effect.gen(function* () {
        const huge = enforceWorld(12_000);
        // More than 1 TiB of RAM: read, but out of the rule's range (unreadable).
        huge.files.set(
          "/proc/meminfo",
          "MemTotal:       2147483648 kB\nMemFree:         1048576 kB\nMemAvailable:   1073741824 kB\nSwapTotal:       0 kB\nSwapFree:        0 kB\n",
        );
        const thrown = enforceWorld(12_000);
        thrown.host = "throw";
        for (const [name, world] of [
          ["throw", thrown],
          ["over 1 TiB", huge],
        ] as const) {
          world.threads = [];
          const answers = yield* run(
            world,
            {},
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              const one = (id: string) =>
                Effect.gen(function* () {
                  const answer = yield* ask(LIGHT_KIND);
                  if (answer.type === "allow") {
                    yield* gate.started(answer.token, ThreadId.make(id));
                    world.threads.push({ id });
                  }
                  return answer;
                });
              // None running, a restart, nothing readable: the floor of two starts at once.
              const floor = [yield* one("f1"), yield* one("f2")];
              const third = yield* one("f3");
              // Runs again: the same refusal.
              const again = yield* one("f3");
              // Past the 2 minutes unread (the timer reads every 30 s meanwhile).
              yield* TestClock.adjust(Duration.seconds(125));
              const counted: Array<SlotGate.SlotAcquire> = [];
              for (let index = 3; index <= 11; index += 1) counted.push(yield* one(`f${index}`));
              return { floor, third, again, counted };
            }),
          );
          assert.deepStrictEqual(
            answers.floor.map((answer) => answer.type),
            ["allow", "allow"],
            name,
          );
          assert.strictEqual(answers.third.type, "refuse", name);
          assert.strictEqual(answers.again.type, "refuse", name);
          if (answers.third.type === "refuse") {
            assert.include(answers.third.message, "only 2 start without readings", name);
          }
          // After 2 minutes unread: by count up to the fixed 10, never a wait without end.
          assert.deepStrictEqual(
            answers.counted.map((answer) => answer.type),
            [...Array.from({ length: 8 }, () => "allow"), "refuse"],
            name,
          );
          const last = answers.counted.at(-1)!;
          if (last.type === "refuse") assert.include(last.message, "the limit is 10 now", name);
        }
      }),
  );

  it.effect("hung readings: the floor still starts, no ask waits past the read's time limit", () =>
    Effect.gen(function* () {
      const world = enforceWorld(12_000);
      world.host = "hang";
      world.threads = [];
      const answers = yield* run(
        world,
        {},
        Effect.gen(function* () {
          const both = yield* Effect.forkChild(Effect.all([ask(LIGHT_KIND), ask(LIGHT_KIND)]));
          // Each read gives up after its time limit; with two hanging, no new read starts (busy).
          for (let turn = 0; turn < 6; turn += 1) {
            yield* TestClock.adjust(OBSERVE_READ_TIMEOUT);
            yield* settle;
          }
          return yield* Fiber.join(both);
        }),
      );
      assert.deepStrictEqual(
        answers.map((answer) => answer.type),
        ["allow", "allow"],
      );
    }),
  );

  it.effect("no OOM counter (basic tier): the fixed 10 stays, however long it is calm", () =>
    Effect.gen(function* () {
      // The control first: with the counter (full tier) the rule's own ceiling lets an 11th start.
      // Then no counter line, no /proc/vmstat, and a counter but no agent scopes (no systemd).
      for (const [vmstat, noScopes] of [
        ["nr_free_pages 1\noom_kill 0\n", false],
        ["nr_free_pages 1\n", false],
        [undefined, false],
        ["nr_free_pages 1\noom_kill 0\n", true],
      ] as const) {
        const world = enforceWorld(12_000);
        world.noScopes = noScopes;
        if (vmstat === undefined) world.files.delete("/proc/vmstat");
        else world.files.set("/proc/vmstat", vmstat);
        world.threads = Array.from({ length: 10 }, (_, index) => ({ id: `r${index}` }));
        const [answer, shown] = yield* run(
          world,
          {},
          Effect.gen(function* () {
            yield* warmUp;
            yield* TestClock.adjust(Duration.minutes(30));
            return [yield* ask(LIGHT_KIND), yield* status] as const;
          }),
        );
        if (vmstat?.includes("oom_kill") === true && !noScopes) {
          assert.strictEqual(answer.type, "allow", "full tier");
          assert.deepInclude(shown, { fallback: false });
          continue;
        }
        assert.strictEqual(answer.type, "refuse", `${vmstat} ${noScopes}`);
        if (answer.type === "refuse") assert.include(answer.message, "the limit is 10 now");
      }
    }),
  );

  it.effect("a held slot owes as a writer: a start that fits only without it is refused", () =>
    Effect.gen(function* () {
      // Margin 2458 MB; two running agents with no reading owe 768 MB, 968 MB more is free: a
      // light start (384) fits, not beside a held slot (a writer's cost, 768).
      const results: Array<string> = [];
      for (const holds of [
        [],
        [{ key: "w_held", threadId: ThreadId.make("waiter"), untilMs: 600_000 }],
      ]) {
        const world = enforceWorld(2458 + 768 + 968);
        world.threads = TWO_RUNNING;
        const answer = yield* run(
          world,
          { waitFor: { enabled: true } },
          Effect.gen(function* () {
            const gate = yield* SlotGate.SlotGate;
            yield* gate.attachReservations({
              read: Effect.succeed(holds),
              used: () => Effect.void,
            });
            yield* TestClock.adjust(CALM_WAIT);
            return yield* ask(LIGHT_KIND);
          }),
        );
        results.push(
          answer.type === "refuse" ? `refuse: ${answer.message}` : `allow (${holds.length})`,
        );
      }
      assert.strictEqual(results[0], "allow (0)");
      assert.include(results[1], "only 200 MB of memory is free for new work");
    }),
  );

  it.effect("a start that never completes gives its owed cost back when its dispatch ends", () =>
    Effect.gen(function* () {
      // Past the floor: two running owe 768 MB; 500 MB more: one light start (384) fits, not two.
      const world = enforceWorld(2458 + 768 + 500);
      world.threads = TWO_RUNNING;
      const answers = yield* run(
        world,
        {},
        Effect.gen(function* () {
          const gate = yield* SlotGate.SlotGate;
          yield* TestClock.adjust(CALM_WAIT);
          const first = yield* ask(LIGHT_KIND);
          const second = yield* ask(LIGHT_KIND);
          // Stopped half-way: the dispatch ended with no child.
          yield* gate.release(first.type === "allow" ? first.token : null);
          return [first, second, yield* ask(LIGHT_KIND)].map((answer) => answer.type);
        }),
      );
      assert.deepStrictEqual(answers, ["allow", "refuse", "allow"]);
    }),
  );

  it.effect(
    "an OOM kill in the agents' slice raises the costs; one elsewhere does not; calm lowers them",
    () =>
      Effect.gen(function* () {
        const world = enforceWorld(12_000);
        world.threads = [{ id: "w1", unit: "w1.scope" }];
        scopeFiles(world, "w1.scope", 500);
        world.files.set(`${BOX}/memory.events`, "low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\n");
        const costs = yield* run(
          world,
          {},
          Effect.gen(function* () {
            yield* warmUp;
            const cost = Effect.gen(function* () {
              const answer = yield* ask(WRITER_KIND);
              yield* SlotGate.SlotGate.pipe(
                Effect.flatMap((gate) =>
                  gate.release(answer.type === "allow" ? answer.token : null),
                ),
              );
              return (yield* status)?.last?.costMb;
            });
            const before = yield* cost;
            // A kill in the agents' slice (the kernel counts it too): one raise.
            world.files.set(`${BOX}/memory.events`, "oom 1\noom_kill 1\n");
            world.files.set("/proc/vmstat", "oom_kill 1\n");
            const agentKill = yield* cost;
            // A kill elsewhere (a build box at its own cap): the fallback, no raise.
            world.files.set("/proc/vmstat", "oom_kill 2\n");
            const otherKill = yield* cost;
            // Ten calm minutes (the timer's readings): the fallback lifts and keeps the raise, so
            // a kill again soon after is not met at the lower cost.
            yield* TestClock.adjust(Duration.minutes(11));
            const lifted = yield* cost;
            // Ten calm minutes more: one raise comes off.
            yield* TestClock.adjust(Duration.minutes(11));
            const calm = yield* cost;
            return { before, agentKill, otherKill, lifted, calm, shown: yield* status };
          }),
        );
        assert.deepStrictEqual(
          [costs.before, costs.agentKill, costs.otherKill, costs.lifted, costs.calm],
          [768, 960, 960, 960, 768],
        );
        assert.deepInclude(costs.shown, { fallback: false });
      }),
  );

  it.effect("settings that cannot be read: the fixed limit of 10, never no limit", () =>
    Effect.gen(function* () {
      const world = enforceWorld(12_000);
      world.threads = Array.from({ length: 9 }, (_, index) => ({ id: `r${index}` }));
      let unreadable = true;
      const failing = Layer.mock(ServerSettings.ServerSettingsService)({
        getSettings: Effect.suspend(() =>
          unreadable
            ? Effect.fail(
                new ServerSettingsError({ settingsPath: "<test>", operation: "read-file" }),
              )
            : Effect.succeed({
                ...DEFAULT_SERVER_SETTINGS,
                agentSlots: { ...DEFAULT_SERVER_SETTINGS.agentSlots, ...ENFORCE_BASE },
              }),
        ),
      });
      const [nine, ten, readAgain] = yield* SlotGate.SlotGate.pipe(
        Effect.flatMap((gate) =>
          Effect.gen(function* () {
            const nine = yield* gate.acquire({ callerThreadId: caller, targetInstanceId: MAIN });
            world.threads.push({ id: "r9" });
            const ten = yield* gate.acquire({ callerThreadId: caller, targetInstanceId: MAIN });
            unreadable = false;
            // Read again: the default (enforce) decides once more.
            yield* TestClock.adjust(CALM_WAIT);
            const readAgain = yield* gate.observed;
            return [nine, ten, readAgain] as const;
          }),
        ),
        Effect.provide(layerFor(world, {}, failing)),
      );
      assert.strictEqual(nine.type, "allow");
      assert.strictEqual(ten.type, "refuse");
      if (ten.type === "refuse") assert.include(ten.message, "the limit is 10");
      assert.deepInclude(readAgain, { mode: "enforce" });
    }),
  );

  it.effect("mode fixed and mode enforce: each keeps its own way", () =>
    Effect.gen(function* () {
      const cases = [
        // Fixed mode with typed numbers: exact typed limit, no observer.
        {
          settings: {
            agentSlots: { enabled: true, mode: "fixed", maxPerMachine: 3, minFreeMemoryMb: 0 },
          },
          mode: null,
          limit: 3,
        },
        { settings: { agentSlots: { enabled: false, mode: "fixed" } }, mode: null, limit: null },
        // Enforce mode: the capacity rule decides.
        {
          settings: {
            agentSlots: { enabled: false, mode: "enforce", maxPerMachine: 0, minFreeMemoryMb: 0 },
          },
          mode: "enforce",
          limit: null,
        },
      ];
      for (const entry of cases) {
        const world = enforceWorld(12_000);
        world.threads = [{ id: "a" }, { id: "b" }, { id: "c" }];
        const [answer, shown] = yield* runGate(
          world,
          entry.settings,
          Effect.gen(function* () {
            yield* TestClock.adjust(CALM_WAIT);
            return [yield* ask(LIGHT_KIND), yield* status] as const;
          }),
        );
        assert.strictEqual(shown?.mode ?? null, entry.mode, JSON.stringify(entry.settings));
        assert.strictEqual(
          answer.type,
          entry.limit === 3 ? "refuse" : "allow",
          JSON.stringify(entry.settings),
        );
        if (answer.type === "refuse") assert.include(answer.message, "the limit is 3");
      }
    }),
  );

  describe("the host kit (dynamic slots D8)", () => {
    const WRITER_MB = CAPACITY_RULE.kinds[WRITER_KIND]!.startMb;
    const LIGHT_MB = CAPACITY_RULE.kinds[LIGHT_KIND]!.startMb;
    /**
     * A kit that answers `answers` in turn (the last one again after), noting each ask. Its learned
     * agent costs: `costs.of(n)` at its n-th read (none by default; `null`: that read never ends),
     * and its tier then: `costs.tier(n)`.
     */
    const kitSaying = (...answers: ReadonlyArray<KitFacts.KitAnswer>) => {
      const asked: Array<KitFacts.KitAsk> = [];
      /** Each read of its learned agent costs: the kinds it was asked for. */
      const costsAsked: Array<ReadonlyArray<string>> = [];
      const costs: {
        of: (read: number) => Record<string, number> | null;
        tier: (read: number) => string;
        growth: () => KitFacts.KitReading["agentGrowth"];
        starts: KitFacts.KitReading["startGrowth"];
      } = { of: () => ({}), tier: () => "full", growth: () => undefined, starts: undefined };
      const layer = Layer.succeed(
        KitFacts.KitFacts,
        KitFacts.KitFacts.of({
          ask: (input) =>
            Effect.sync(() => {
              asked.push(input);
              return answers[Math.min(asked.length, answers.length) - 1]!;
            }),
          reading: (kinds) =>
            Effect.suspend((): Effect.Effect<KitFacts.KitReading> => {
              costsAsked.push(kinds);
              const read = costs.of(costsAsked.length);
              const tier = costs.tier(costsAsked.length);
              const agentGrowth = costs.growth();
              return read === null
                ? Effect.never
                : Effect.succeed({
                    costs: read,
                    tier,
                    ...(agentGrowth === undefined ? {} : { agentGrowth }),
                    ...(costs.starts === undefined ? {} : { startGrowth: costs.starts }),
                  });
            }),
        }),
      );
      return { asked, costsAsked, costs, layer };
    };
    const BUSY = {
      type: "busy",
      reason: "agent-writer: budget (900 MB free, 1536 MB needed)",
    } as const;

    it.effect(
      "a start the gate's rule allows waits when the kit answers busy, with its reason",
      () =>
        Effect.gen(function* () {
          const world = enforceWorld(12_000);
          world.threads = TWO_RUNNING;
          const kit = kitSaying(BUSY);
          const answer = yield* run(
            world,
            {},
            Effect.gen(function* () {
              yield* warmUp;
              return yield* ask();
            }),
            null,
            kit.layer,
          );
          assert.strictEqual(answer.type, "refuse");
          if (answer.type === "refuse") {
            assert.include(answer.message, "No free agent slot: the host kit's capacity check");
            assert.include(answer.message, "900 MB free, 1536 MB needed");
            assert.deepInclude(answer.refusal, { type: "full" });
            if (answer.refusal.type === "full") {
              assert.deepInclude(answer.refusal.decision, { rule: "capacity", capacity: "kit" });
            }
          }
          // Asked once, for the start that the gate's own rule let through (the warm-up was refused).
          assert.deepStrictEqual(kit.asked, [{ kind: WRITER_KIND, mb: WRITER_MB, pending: [] }]);
        }),
    );

    it.effect(
      "free: it starts, and the next ask tells the kit of the start it cannot see yet",
      () =>
        Effect.gen(function* () {
          const world = enforceWorld(12_000);
          world.threads = TWO_RUNNING;
          const kit = kitSaying({ type: "free" });
          const [first, second] = yield* run(
            world,
            {},
            Effect.gen(function* () {
              yield* warmUp;
              return [yield* ask(LIGHT_KIND), yield* ask()] as const;
            }),
            null,
            kit.layer,
          );
          assert.strictEqual(first.type, "allow");
          assert.strictEqual(second.type, "allow");
          assert.deepStrictEqual(kit.asked, [
            { kind: LIGHT_KIND, mb: LIGHT_MB, pending: [] },
            {
              kind: WRITER_KIND,
              mb: WRITER_MB,
              pending: [{ kind: LIGHT_KIND, count: 1, mb: LIGHT_MB }],
            },
          ]);
        }),
    );

    it.effect(
      "pending starts go to the kit by kind and leave as soon as their scope is there, run shown or not",
      () =>
        Effect.gen(function* () {
          const world = enforceWorld(12_000);
          world.threads = TWO_RUNNING;
          const kit = kitSaying({ type: "free" });
          const c1Unit = "t3code-claude-light-00000001.scope";
          const pieces = yield* run(
            world,
            {},
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              const light = yield* ask(LIGHT_KIND);
              yield* gate.started(light.type === "allow" ? light.token : null, ThreadId.make("c1"));
              yield* ask(LIGHT_KIND);
              const named = (yield* status)?.last?.pieces;
              yield* ask(); // two light starts that show no run yet
              const both = (yield* status)?.last?.pieces;
              // c1's scope reads live, its run does not show yet: the kit's fresh reading has it.
              world.early = [{ id: "c1", unit: c1Unit }];
              scopeFiles(world, c1Unit, 200);
              yield* ask();
              const early = (yield* status)?.last?.pieces;
              world.threads = [...TWO_RUNNING, { id: "c1", unit: c1Unit }];
              yield* ask();
              return [named, both, early, (yield* status)?.last?.pieces] as const;
            }),
            null,
            kit.layer,
          );
          const writer = { kind: WRITER_KIND, count: 1, mb: WRITER_MB };
          assert.deepStrictEqual(
            kit.asked.slice(-4).map((asked) => asked.pending),
            [
              [{ kind: LIGHT_KIND, count: 1, mb: LIGHT_MB }],
              [{ kind: LIGHT_KIND, count: 2, mb: LIGHT_MB }],
              [{ kind: LIGHT_KIND, count: 1, mb: LIGHT_MB }, writer],
              [
                { kind: LIGHT_KIND, count: 1, mb: LIGHT_MB },
                { kind: WRITER_KIND, count: 2, mb: WRITER_MB },
              ],
            ],
          );
          // The gate's own count: c1 once, pending before and running after (2 + 1, 2 + 2, 2 + 3, 3 + 3).
          assert.deepStrictEqual(pieces, [3, 4, 5, 6]);
        }),
    );

    it.effect(
      "the kit's growth amount for all agents decides in the gate's own rule until the kit stops giving it",
      () =>
        Effect.gen(function* () {
          // Two writers that may each grow to 3072 MB: no room for a third while each is held its
          // growth, room with 1000 MB for both.
          const world = enforceWorld(8_500);
          world.threads = TWO_RUNNING;
          const kit = kitSaying({ type: "free" });
          let growth: KitFacts.KitReading["agentGrowth"];
          kit.costs.of = () => ({ [WRITER_KIND]: 3072 });
          kit.costs.growth = () => growth;
          const answers = yield* run(
            world,
            {},
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              const next = Effect.gen(function* () {
                yield* TestClock.adjust(SlotGate.KIT_COSTS_FRESH);
                yield* gate.kitReading; // stale: a new read behind it
                yield* settle;
                const answer = yield* ask();
                yield* release(answer);
                return answer.type;
              });
              yield* warmUp;
              const reserve = yield* next;
              growth = [{ agents: 2, mb: 1000 }];
              const real = yield* next;
              growth = undefined; // the mode was set back
              return [reserve, real, yield* next] as const;
            }),
            null,
            kit.layer,
          );
          assert.deepStrictEqual(answers, ["refuse", "allow", "refuse"]);
        }),
    );

    it.effect(
      "the kit's learned agent costs price the gate's own rule and its ask; none, or older than KIT_COSTS_MAX_AGE: the gate's own",
      () =>
        Effect.gen(function* () {
          // Two writers running: room for a writer at the rule file's 768 MB, none at the kit's 3072.
          const world = enforceWorld(6_000);
          world.threads = TWO_RUNNING;
          const kit = kitSaying({ type: "free" });
          let costs: Record<string, number> | null = { [LIGHT_KIND]: 512 }; // no writer cost
          kit.costs.of = () => costs;
          const answers = yield* run(
            world,
            {},
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp; // its decision starts the first read
              yield* settle;
              const own = yield* ask();
              const light = yield* ask(LIGHT_KIND);
              yield* release(own);
              yield* release(light);
              costs = { [WRITER_KIND]: 3072 };
              yield* TestClock.adjust(SlotGate.KIT_COSTS_FRESH);
              yield* gate.kitReading; // stale: a new read behind it
              yield* settle;
              const kits = yield* ask();
              // The next read never ends: the costs read grow old, and then are not used.
              costs = null;
              yield* TestClock.adjust(
                Duration.sum(SlotGate.KIT_COSTS_MAX_AGE, Duration.seconds(1)),
              );
              const aged = yield* ask();
              return [own.type, light.type, kits.type, aged.type] as const;
            }),
            null,
            kit.layer,
          );
          assert.deepStrictEqual(answers, ["allow", "allow", "refuse", "allow"]);
          // The kit is asked at the costs the gate's rule used: the kit's light cost, the gate's
          // own writer cost where the kit gave none (the writer it refused was never asked).
          assert.deepStrictEqual(kit.asked, [
            { kind: WRITER_KIND, mb: WRITER_MB, pending: [] },
            {
              kind: LIGHT_KIND,
              mb: 512,
              pending: [{ kind: WRITER_KIND, count: 1, mb: WRITER_MB }],
            },
            { kind: WRITER_KIND, mb: WRITER_MB, pending: [] },
          ]);
        }),
    );

    it.effect("a kit that gives no answer leaves the gate's rule to decide, warned once", () =>
      Effect.gen(function* () {
        const world = enforceWorld(12_000);
        world.threads = TWO_RUNNING;
        const kit = kitSaying(
          { type: "unavailable", reason: "heavy facts: exit 1" },
          { type: "unavailable", reason: "heavy facts: exit 1" },
          { type: "free" },
        );
        const logged: Array<string> = [];
        const logger = Logger.make(({ logLevel, message }) => {
          const text = String(Array.isArray(message) ? message[0] : message);
          if (text.includes("host kit")) logged.push(`${logLevel}: ${text}`);
        });
        const answers = yield* run(
          world,
          {},
          Effect.gen(function* () {
            yield* warmUp;
            const answers = [];
            for (let index = 0; index < 3; index += 1) {
              // Past the back-off after no answer, so each start asks the kit again.
              if (index > 0) yield* TestClock.adjust(SlotGate.KIT_RETRY_AFTER);
              const answer = yield* ask(LIGHT_KIND);
              answers.push(answer.type);
              yield* release(answer);
            }
            return answers;
          }).pipe(Effect.provide(Logger.layer([logger], { mergeWithExisting: false }))),
          null,
          kit.layer,
        );
        assert.deepStrictEqual(answers, ["allow", "allow", "allow"]);
        assert.strictEqual(kit.asked.length, 3);
        assert.deepStrictEqual(logged, [
          "Warn: agent slots: the host kit's heavy facts gives no answer; the gate's own rule decides until it does",
          "Info: agent slots: the host kit's heavy facts answers again",
        ]);
      }),
    );

    it.effect(
      "a kit that keeps giving no answer is not asked again before KIT_RETRY_AFTER has passed",
      () =>
        Effect.gen(function* () {
          const world = enforceWorld(12_000);
          world.threads = TWO_RUNNING;
          // No answer twice, then busy: a hung kit must not cost each start its timeout.
          const kit = kitSaying(
            { type: "unavailable", reason: "heavy facts: no answer within 5 s" },
            { type: "unavailable", reason: "heavy facts: no answer within 5 s" },
            BUSY,
          );
          const answers = yield* run(
            world,
            {},
            Effect.gen(function* () {
              yield* warmUp;
              const answers: Array<string> = [];
              const start = Effect.gen(function* () {
                const answer = yield* ask(LIGHT_KIND);
                answers.push(answer.type);
                yield* release(answer);
              });
              // Three starts close together: only the first asks the kit.
              yield* start;
              yield* start;
              yield* TestClock.adjust(
                Duration.millis(Duration.toMillis(SlotGate.KIT_RETRY_AFTER) - 1),
              );
              yield* start;
              // The window has passed: asked again (no answer), then held off again.
              yield* TestClock.adjust(Duration.millis(1));
              yield* start;
              yield* start;
              // Past the next window, the kit answers busy and refuses the start.
              yield* TestClock.adjust(SlotGate.KIT_RETRY_AFTER);
              yield* start;
              return answers;
            }),
            null,
            kit.layer,
          );
          assert.deepStrictEqual(answers, ["allow", "allow", "allow", "allow", "allow", "refuse"]);
          assert.strictEqual(kit.asked.length, 3);
        }),
    );

    it.effect("a start the gate's own rule refuses never asks the kit", () =>
      Effect.gen(function* () {
        // Room for one light agent (see "two starts in one second"): the second is refused first.
        const world = enforceWorld(3_800);
        world.threads = TWO_RUNNING;
        const kit = kitSaying({ type: "free" });
        const [first, second] = yield* run(
          world,
          {},
          Effect.gen(function* () {
            yield* warmUp;
            return [yield* ask(LIGHT_KIND), yield* ask(LIGHT_KIND)] as const;
          }),
          null,
          kit.layer,
        );
        assert.strictEqual(first.type, "allow");
        assert.strictEqual(second.type, "refuse");
        if (second.type === "refuse")
          assert.include(second.message, "only 190 MB of memory is free");
        assert.strictEqual(kit.asked.length, 1);
      }),
    );

    it.effect(
      "the kit's learned agent costs: never waited on, read in the background at most once a minute",
      () =>
        Effect.gen(function* () {
          const kit = kitSaying(BUSY);
          kit.costs.of = (read) => ({ [WRITER_KIND]: 2048 + read });
          // `observe`: only `kitReading` asks here, no sample.
          const byHand = { agentSlots: { enabled: true, mode: "observe" } } as const;
          const [first, read, fresh, stale, again] = yield* run(
            enforceWorld(12_000),
            byHand,
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              const first = yield* gate.kitReading; // none read yet: the read starts behind it
              yield* settle;
              const read = yield* gate.kitReading;
              yield* TestClock.adjust(Duration.seconds(30));
              const fresh = yield* gate.kitReading; // fresh: the kit is not asked again
              yield* settle;
              yield* TestClock.adjust(SlotGate.KIT_COSTS_FRESH);
              const stale = yield* gate.kitReading; // stale: the last answer, a new read behind it
              yield* settle;
              return [first, read, fresh, stale, yield* gate.kitReading] as const;
            }),
            null,
            kit.layer,
          );
          assert.deepStrictEqual(first, { costs: {}, tier: "unknown" });
          assert.deepStrictEqual(
            [read, fresh, stale],
            Array.from({ length: 3 }, (): KitFacts.KitReading => ({
              costs: { [WRITER_KIND]: 2049 },
              tier: "full",
            })),
          );
          assert.deepStrictEqual(again, { costs: { [WRITER_KIND]: 2050 }, tier: "full" });
          // Every agent kind of the rule, nothing else.
          assert.deepStrictEqual(
            kit.costsAsked.map((kinds) => [...kinds].toSorted()),
            Array.from({ length: 2 }, () => [LIGHT_KIND, WRITER_KIND].toSorted()),
          );
          // No kit here: none, and nothing waits.
          const none = yield* run(
            enforceWorld(12_000),
            {},
            SlotGate.SlotGate.pipe(Effect.flatMap((gate) => gate.kitReading)),
          );
          assert.deepStrictEqual(none, { costs: {}, tier: "unknown" });

          // Reads in turn: each ask gets the last one and, unless it is fresh, wakes the next.
          const W = WRITER_KIND;
          const L = LIGHT_KIND;
          const NO_ANSWER = { costs: {}, tier: "unknown" };
          const turns: ReadonlyArray<KitFacts.KitReading> = [
            NO_ANSWER, // just after a start
            { costs: { [W]: 2048, [L]: 512 }, tier: "full" },
            NO_ANSWER,
            { costs: { [W]: 3072 }, tier: "full" }, // the light kind's answer was cut
            NO_ANSWER,
            NO_ANSWER,
            { costs: { [W]: 3072 }, tier: "basic" },
            { costs: {}, tier: "none" }, // the kit was removed
          ];
          const failing = kitSaying(BUSY);
          failing.costs.of = (read) => turns[read - 1]!.costs;
          failing.costs.tier = (read) => turns[read - 1]!.tier;
          const said = yield* run(
            enforceWorld(12_000),
            byHand,
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              const said: Array<KitFacts.KitReading> = [];
              const askAfter = Effect.fnUntraced(function* (wait: Duration.Duration) {
                yield* TestClock.adjust(wait);
                said.push(yield* gate.kitReading);
                yield* settle;
              });
              const maxAge = Duration.toMillis(SlotGate.KIT_COSTS_MAX_AGE);
              yield* askAfter(Duration.zero); // wakes read 1
              yield* askAfter(Duration.zero); // no answer yet: asked again at once (read 2)
              yield* askAfter(SlotGate.KIT_COSTS_FRESH); // the good one; read 3 fails
              yield* askAfter(Duration.zero); // still the good one; read 4 is good again
              yield* askAfter(Duration.millis(maxAge - 60_000)); // light at its limit; read 5 fails
              yield* askAfter(Duration.millis(60_000)); // the writer's and the tier's limit; read 6 fails
              yield* askAfter(Duration.millis(1)); // past it: nothing is kept; read 7 names another tier
              yield* askAfter(SlotGate.KIT_COSTS_FRESH); // taken at once; read 8: no kit
              yield* askAfter(Duration.zero); // taken at once, with no cost kept
              return said;
            }),
            null,
            failing.layer,
          );
          assert.deepStrictEqual(said, [
            NO_ANSWER,
            NO_ANSWER,
            { costs: { [W]: 2048, [L]: 512 }, tier: "full" },
            { costs: { [W]: 2048, [L]: 512 }, tier: "full" },
            { costs: { [W]: 3072, [L]: 512 }, tier: "full" },
            { costs: { [W]: 3072 }, tier: "full" },
            NO_ANSWER,
            { costs: { [W]: 3072 }, tier: "basic" },
            { costs: {}, tier: "none" },
          ]);
          assert.strictEqual(failing.costsAsked.length, turns.length);

          // `enforce`: the sample keeps it read, so the first ask after a quiet time has the costs.
          const quiet = kitSaying(BUSY);
          quiet.costs.of = () => ({ [WRITER_KIND]: 2048 });
          yield* run(
            enforceWorld(12_000),
            {},
            Effect.andThen(TestClock.adjust(Duration.minutes(10)), settle),
            null,
            quiet.layer,
          );
          assert.isAtLeast(quiet.costsAsked.length, 2);
        }),
    );

    it.effect("observe and fixed: the kit is never asked", () =>
      Effect.gen(function* () {
        for (const agentSlots of [{ mode: "observe" }, { mode: "fixed", maxPerMachine: 5 }]) {
          const world = enforceWorld(12_000);
          world.threads = TWO_RUNNING;
          const kit = kitSaying(BUSY);
          const answer = yield* run(
            world,
            { agentSlots } as DeepPartial<ServerSettingsValue>,
            Effect.gen(function* () {
              yield* TestClock.adjust(CALM_WAIT);
              return yield* ask();
            }),
            null,
            kit.layer,
          );
          assert.strictEqual(answer.type, "allow", agentSlots.mode);
          assert.deepStrictEqual(kit.asked, [], agentSlots.mode);
        }
      }),
    );

    it.effect(
      "enforce mode with fixed limit: a live hold honors the start when memory fits, never when the memory rule refuses (#3057)",
      () =>
        Effect.gen(function* () {
          const holder = ThreadId.make("thread:enforce-holder");
          const idleTarget = ThreadId.make("thread:enforce-target");
          for (const mode of ["delegate", "send"] as const) {
            const world = enforceWorld(12_000);
            world.threads = [];
            yield* run(
              world,
              {
                agentSlots: {
                  enabled: true,
                  mode: "enforce",
                  maxPerMachine: 2,
                  reserveSeconds: 180,
                },
                waitFor: { enabled: true },
              },
              Effect.gen(function* () {
                const gate = yield* SlotGate.SlotGate;
                yield* warmUp;
                const [granted] = yield* gate.grant([{ key: "w1", threadId: holder }]);
                assert.strictEqual(granted?.type, "granted");
                yield* gate.keep(["w1"]);
                // Over the fixed machine limit (3 running vs 2), but memory rule fits.
                world.threads = [{ id: "busy-1" }, { id: "busy-2" }, { id: holder }];
                const act = () =>
                  mode === "delegate"
                    ? gate.acquire({ callerThreadId: holder, targetInstanceId: MAIN })
                    : gate.acquire({
                        callerThreadId: holder,
                        targetInstanceId: MAIN,
                        intoThreadId: idleTarget,
                      });
                // Tight memory (3800 MB > 1.5x margin so level stays ok, but 3800 - 2458 - 3*384 = 190 MB < 768 MB):
                // memory rule refuses with budget even while a live hold exists.
                world.files.set(
                  "/proc/meminfo",
                  "MemTotal:       16777216 kB\nMemFree:         1048576 kB\nMemAvailable:    3891200 kB\nSwapCached:            0 kB\nSwapTotal:       4194304 kB\nSwapFree:        4194304 kB\n",
                );
                assert.strictEqual((yield* act()).type, "refuse", `${mode} memory refuses`);
                // Once memory fits: the live hold gets its one start past maxPerMachine, and uses it up.
                world.files.set(
                  "/proc/meminfo",
                  "MemTotal:       16777216 kB\nMemFree:         1048576 kB\nMemAvailable:   12288000 kB\nSwapCached:            0 kB\nSwapTotal:       4194304 kB\nSwapFree:        4194304 kB\n",
                );
                assert.strictEqual((yield* act()).type, "allow", `${mode} memory allows`);
                assert.strictEqual((yield* act()).type, "refuse", `${mode} hold spent`);
              }),
            );
          }
        }),
    );

    it.effect(
      "enforce mode without fixed limit: running callers count in memory/ceiling, and idle slot waits fit wake-up plus agent (#3057)",
      () =>
        Effect.gen(function* () {
          // Margin 2458 MB; 2 running agents (including caller) owe 2 x 384 = 768 MB;
          // at 3700 MB available -> freeMb = 3700 - 2458 - 768 = 474 MB (< 768 MB writer cost).
          // Excluding caller would compute freeMb = 858 MB (false allow!).
          const world = enforceWorld(3_700);
          world.threads = [{ id: "busy-1" }, { id: caller }];
          yield* run(
            world,
            { waitFor: { enabled: true } },
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              // Both delegate_task and t3_thread_send count the running caller in enforce mode.
              assert.strictEqual(
                (yield* gate.acquire({ callerThreadId: caller, targetInstanceId: MAIN })).type,
                "refuse",
              );
              assert.strictEqual(
                (yield* gate.acquire({
                  callerThreadId: caller,
                  targetInstanceId: MAIN,
                  intoThreadId: ThreadId.make("thread:idle-target"),
                })).type,
                "refuse",
              );
              // Idle waiter: 3900 MB available, 1 running agent (owes 384) -> freeMb = 1058 MB:
              // fits 1 writer (768 MB), NOT wake-up + held agent (1536 MB). Must not grant yet.
              world.threads = [{ id: "busy-1" }];
              world.files.set(
                "/proc/meminfo",
                "MemTotal:       16777216 kB\nMemFree:         1048576 kB\nMemAvailable:    3993600 kB\nSwapCached:            0 kB\nSwapTotal:       4194304 kB\nSwapFree:        4194304 kB\n",
              );
              const waiter = ThreadId.make("thread:enforce-waiter");
              const [tight] = yield* gate.grant([{ key: "w-tight", threadId: waiter }]);
              assert.strictEqual(tight?.type, "full");
              // Once memory fits both wake-up and agent, grant succeeds and the woken thread starts.
              world.files.set(
                "/proc/meminfo",
                "MemTotal:       16777216 kB\nMemFree:         1048576 kB\nMemAvailable:    6144000 kB\nSwapCached:            0 kB\nSwapTotal:       4194304 kB\nSwapFree:        4194304 kB\n",
              );
              const [fits] = yield* gate.grant([{ key: "w-fits", threadId: waiter }]);
              assert.strictEqual(fits?.type, "granted");
              yield* gate.keep(["w-fits"]);
              world.threads = [{ id: "busy-1" }, { id: waiter }];
              assert.strictEqual(
                (yield* gate.acquire({ callerThreadId: waiter, targetInstanceId: MAIN })).type,
                "allow",
              );
            }),
          );
        }),
    );

    describe("burst: every admitted agent has room for all it will grow to", () => {
      const AVAILABLE_MB = 24_576;
      const MARGIN_MB = 3277;
      const GROWN_MB = 1400;
      const agentsBox = BOX.slice(0, BOX.lastIndexOf("/"));
      const peaks = Layer.succeed(AgentPeaksFile.AgentPeaksFile, {
        load: () =>
          Effect.succeed({ [WRITER_KIND]: [1, 2].map(() => ({ mb: GROWN_MB, atMs: 0 })) }),
        save: () => Effect.succeed(true),
      });
      /** `count` starts within 3 s, then 12 more at each later wave; how many got in. */
      const burst = (count: number, own: boolean, kit: ReturnType<typeof kitSaying> | null) =>
        Effect.gen(function* () {
          const world = enforceWorld(AVAILABLE_MB);
          world.threads = [];
          world.madeAtMs = {};
          const starts: Array<number> = [];
          // Wave 0's allowed starts stay pending (`input.starting` non-empty) until wave 0 ends.
          const pendingThreads: Array<{ id: string; unit?: string }> = [];
          // Each agent: 150 MB from its first reading, 1400 MB five minutes later.
          const measure = (atMs: number) => {
            let usedMb = 0;
            for (const [index, thread] of world.threads.entries()) {
              const startedAtMs = starts[index]!;
              const demandMb = atMs - startedAtMs >= 300_000 ? GROWN_MB : 150;
              usedMb += demandMb;
              if (thread.unit !== undefined) scopeFiles(world, thread.unit, demandMb);
            }
            world.files.set(
              "/proc/meminfo",
              `MemTotal: ${32_768 * 1024} kB\nMemFree: 1024000 kB\nMemAvailable: ${(AVAILABLE_MB - usedMb) * 1024} kB\nSwapCached: 0 kB\nSwapTotal: 4194304 kB\nSwapFree: 4194304 kB\n`,
            );
            world.files.set(`${agentsBox}/memory.max`, `${32_767 * MB}\n`);
            world.files.set(`${agentsBox}/memory.current`, `${usedMb * MB}\n`);
            world.files.set(`${agentsBox}/memory.stat`, `anon ${usedMb * MB}\ninactive_file 0\n`);
          };
          measure(0);
          yield* run(
            world,
            {},
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              yield* TestClock.adjust(Duration.minutes(10));
              yield* settle;
              assert.isFalse((yield* status)?.fallback);
              let lastMs = 0;
              for (const waveMs of [0, 6100, 14_000, 60_000, 180_000, 400_000, 604_000]) {
                if (waveMs > 0 && pendingThreads.length > 0) {
                  world.threads.push(...pendingThreads.splice(0));
                }
                const asks = waveMs === 0 ? count : 12;
                for (let index = 0; index < asks; index++) {
                  const atMs = waveMs + Math.floor((index * 3000) / asks);
                  yield* TestClock.adjust(Duration.millis(atMs - lastMs));
                  lastMs = atMs;
                  measure(atMs);
                  const answer = yield* ask(WRITER_KIND);
                  const last = (yield* status)?.last;
                  assert.strictEqual(last?.marginMb, MARGIN_MB);
                  assert.isNumber(last?.owedMb);
                  if (answer.type === "allow") {
                    const id = `burst-${starts.length}`;
                    yield* gate.started(answer.token, ThreadId.make(id));
                    const unit = `t3code-claude-writer-${String(starts.length).padStart(8, "0")}.scope`;
                    if (own) world.madeAtMs![unit] = yield* Clock.currentTimeMillis;
                    const entry = own ? { id, unit } : { id };
                    if (waveMs === 0) pendingThreads.push(entry);
                    else world.threads.push(entry);
                    starts.push(atMs);
                  }
                  assert.isAtLeast(
                    AVAILABLE_MB - starts.length * GROWN_MB,
                    MARGIN_MB,
                    `${starts.length} admitted at ${atMs} ms`,
                  );
                }
              }
            }),
            peaks,
            kit?.layer ?? null,
          );
          return starts.length;
        });
      it.effect.each([
        { name: "own scopes, a kit", own: true, withKit: true },
        { name: "own scopes, no kit", own: true, withKit: false },
        { name: "shared scopes, a kit", own: false, withKit: true },
        { name: "shared scopes, no kit", own: false, withKit: false },
      ])("$name", ({ own, withKit }) =>
        Effect.gen(function* () {
          for (const count of [12, 48]) {
            const kit = kitSaying({ type: "free" });
            kit.costs.of = () => ({ [WRITER_KIND]: 1664 });
            kit.costs.growth = () => [
              { agents: 6, mb: 2100 },
              { agents: 11, mb: 3400 },
            ];
            const admitted = yield* burst(count, own, withKit ? kit : null);
            assert.isAtLeast(admitted, 10);
          }
        }),
      );

      it.effect("scope folder age protects a burst when runStarts already looks settled", () =>
        Effect.gen(function* () {
          const world = enforceWorld(AVAILABLE_MB);
          world.threads = [];
          world.madeAtMs = {};
          const kit = kitSaying({ type: "free" });
          kit.costs.of = () => ({ [WRITER_KIND]: 1664 });
          kit.costs.growth = () => [
            { agents: 6, mb: 2100 },
            { agents: 11, mb: 3400 },
          ];
          // 10 existing own-scope threads seen during the 10-minute warm-up (`runStarts` looks
          // settled), whose scopes are recreated 1 minute before the burst (150 MB -> 1,400 MB).
          const pre = 10;
          for (let i = 0; i < pre; i++) {
            const unit = `t3code-claude-writer-000010${String(i).padStart(2, "0")}.scope`;
            world.threads.push({ id: `pre-${i}`, unit });
            scopeFiles(world, unit, 150);
          }
          const setMem = (usedMb: number) => {
            world.files.set(
              "/proc/meminfo",
              `MemTotal: ${32_768 * 1024} kB\nMemFree: 1024000 kB\nMemAvailable: ${(AVAILABLE_MB - usedMb) * 1024} kB\nSwapCached: 0 kB\nSwapTotal: 4194304 kB\nSwapFree: 4194304 kB\n`,
            );
            world.files.set(`${agentsBox}/memory.max`, `${32_767 * MB}\n`);
            world.files.set(`${agentsBox}/memory.current`, `${usedMb * MB}\n`);
            world.files.set(`${agentsBox}/memory.stat`, `anon ${usedMb * MB}\ninactive_file 0\n`);
          };
          setMem(pre * 150);
          let total = pre;
          yield* run(
            world,
            {},
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              yield* TestClock.adjust(Duration.minutes(10));
              yield* settle;
              assert.isFalse((yield* status)?.fallback);
              // Recreated scope folders: 1 minute old (must owe full startup debt via folderAtMs).
              const youngAtMs = (yield* Clock.currentTimeMillis) - 60_000;
              for (const thread of world.threads) {
                world.madeAtMs![thread.unit!] = youngAtMs;
              }
              for (let i = 0; i < 12; i++) {
                setMem(total * 150);
                const answer = yield* ask(WRITER_KIND);
                if (answer.type === "allow") {
                  const id = `extra-${i}`;
                  yield* gate.started(answer.token, ThreadId.make(id));
                  const unit = `t3code-claude-writer-000020${String(i).padStart(2, "0")}.scope`;
                  world.madeAtMs![unit] = yield* Clock.currentTimeMillis;
                  world.threads.push({ id, unit });
                  scopeFiles(world, unit, 150);
                  total += 1;
                }
                assert.isAtLeast(
                  AVAILABLE_MB - total * GROWN_MB,
                  MARGIN_MB,
                  `${total} agents with young scope folders`,
                );
              }
            }),
            peaks,
            kit.layer,
          );
          assert.isAtMost(total, 13);
        }),
      );
    });

    it.effect("an agent's age is its scope's, so a restarted server knows it at once", () =>
      Effect.gen(function* () {
        const owed = (ageMs: number, starts?: KitFacts.KitReading["startGrowth"]) =>
          Effect.gen(function* () {
            const world = enforceWorld(12_000);
            const units = [1, 2].map((n) => `t3code-claude-writer-0000000${n}.scope`);
            world.threads = units.map((unit, index) => ({ id: `t${index}`, unit }));
            for (const unit of units) scopeFiles(world, unit, 150);
            const madeAtMs = (yield* Clock.currentTimeMillis) - ageMs;
            world.madeAtMs = Object.fromEntries(units.map((unit) => [unit, madeAtMs]));
            const kit = kitSaying({ type: "free" });
            kit.costs.of = () => ({ [WRITER_KIND]: 1664 });
            kit.costs.growth = () => [{ agents: 2, mb: 500 }];
            kit.costs.starts = starts;
            return yield* run(
              world,
              {},
              Effect.gen(function* () {
                yield* warmUp;
                yield* release(yield* ask());
                const fresh = (yield* status)?.last?.owedMb;
                yield* TestClock.adjust(Duration.millis(AGENT_SETTLE_MS));
                yield* release(yield* ask());
                return [fresh, (yield* status)?.last?.owedMb];
              }),
              null,
              kit.layer,
            );
          });
        assert.deepStrictEqual(yield* owed(0), [2 * (1664 - 150), 500]);
        assert.deepStrictEqual(yield* owed(AGENT_SETTLE_MS), [500, 500]);
        // The kit measured all agents while that many started; measured for one, two owe it in proportion.
        assert.deepStrictEqual(yield* owed(0, [{ agents: 2, mb: 900 }]), [900, 500]);
        assert.deepStrictEqual(yield* owed(0, [{ agents: 1, mb: 900 }]), [1800, 500]);
      }),
    );

    // A projection for writers alone can overstate room. Only the exact ask is binding.
    const hostBudget = (room: () => number) =>
      Layer.succeed(
        KitFacts.KitFacts,
        KitFacts.KitFacts.of({
          ask: ({ pending }) =>
            Effect.sync(() =>
              (pending ?? []).reduce((n, item) => n + item.count, 1) <= room()
                ? { type: "free", fits: 3 }
                : BUSY,
            ),
          reading: () => Effect.succeed({ costs: {}, tier: "full" }),
        }),
      );

    it.effect("a slot wake and the start it promises must fit the same host budget", () =>
      Effect.gen(function* () {
        const world = enforceWorld(12_000);
        world.threads = TWO_RUNNING;
        const holder = ThreadId.make("slot-holder");
        let room = 1;
        const kit = hostBudget(() => room);
        yield* run(
          world,
          { waitFor: { enabled: true } },
          Effect.gen(function* () {
            const gate = yield* SlotGate.SlotGate;
            yield* warmUp;
            const grant = gate.grant([{ key: "slot", threadId: holder }]);
            assert.strictEqual((yield* grant)[0]?.type, "full");
            assert.isNull(yield* gate.heldUntil("slot"));
            assert.deepInclude((yield* gate.observed)?.last, {
              today: "refuse",
              rule: "refuse",
              reason: "kit",
            });
            room = 2;
            assert.strictEqual((yield* grant)[0]?.type, "granted");
            yield* gate.keep(["slot"]);
            const deliver = gate.acquire({
              callerThreadId: holder,
              intoThreadId: holder,
              targetInstanceId: MAIN,
              keepsHeld: true,
            });
            room = 1;
            assert.strictEqual((yield* deliver).type, "refuse");
            yield* TestClock.adjust(SlotGate.KIT_BUSY_HOLD);
            room = 2;
            assert.strictEqual((yield* deliver).type, "allow");
            assert.strictEqual((yield* ask()).type, "refuse");
            assert.strictEqual(
              (yield* gate.acquire({ callerThreadId: holder, targetInstanceId: MAIN })).type,
              "allow",
            );
          }),
          null,
          kit,
        );
      }),
    );

    /**
     * A host whose own queue starts jobs beside the gate: `freeMb` before anything booked. The kit
     * keeps every booking from an ask, except the one the ask is made for.
     */
    const sharedHost = (freeMb: number) => {
      const host = {
        freeMb,
        level: "ok",
        bookings: [] as ReadonlyArray<KitBooking>,
        /** Runs once the next answer was given: what happens on the host right after it. */
        afterAnswer: () => {},
        /** A job of heavy's queue, which knows nothing of the gate: whether it started. */
        job: (mb: number) => {
          const fits = host.freeMb - host.bookings.reduce((sum, each) => sum + each.mb, 0) >= mb;
          if (fits) host.freeMb -= mb;
          return fits;
        },
      };
      const layer = Layer.succeed(
        KitFacts.KitFacts,
        KitFacts.KitFacts.of({
          ask: ({ mb, pending, bookedFor }) =>
            Effect.sync((): KitFacts.KitAnswer => {
              const kept = host.bookings.filter((each) => each.holder !== bookedFor);
              const spareMb =
                host.freeMb -
                kept.reduce((sum, each) => sum + each.mb, 0) -
                (pending ?? []).reduce((sum, each) => sum + each.count * each.mb, 0);
              const answer: KitFacts.KitAnswer =
                host.level !== "ok"
                  ? { type: "busy", reason: "agent-writer: pressure" }
                  : spareMb >= mb
                    ? { type: "free" }
                    : { type: "busy", reason: "agent-writer: budget (short)", spareMb };
              const after = host.afterAnswer;
              host.afterAnswer = () => {};
              after();
              return answer;
            }),
          reading: () => Effect.succeed({ costs: {}, tier: "full" }),
          book: (bookings) =>
            Effect.sync(() => {
              host.bookings = bookings;
              return true;
            }),
        }),
      );
      return { host, layer };
    };
    const slotHolder = ThreadId.make("slot-holder");
    const grantSlot = SlotGate.SlotGate.pipe(
      Effect.flatMap((gate) =>
        gate
          .grant([{ key: "slot", threadId: slotHolder }])
          .pipe(
            Effect.tap((grants) =>
              grants[0]?.type === "granted" ? gate.keep(["slot"]) : Effect.void,
            ),
          ),
      ),
      Effect.map((grants) => grants[0]?.type),
    );
    /** The wait's own wake-up, as its delivery asks. */
    const wakeHolder = SlotGate.SlotGate.pipe(
      Effect.flatMap((gate) =>
        gate.acquire({
          callerThreadId: slotHolder,
          intoThreadId: slotHolder,
          targetInstanceId: MAIN,
          keepsHeld: true,
        }),
      ),
      Effect.map((answer) => answer.type),
    );
    /** The `t3_thread_send` the woken thread makes. */
    const sendAsHolder = SlotGate.SlotGate.pipe(
      Effect.flatMap((gate) =>
        gate.acquire({
          callerThreadId: slotHolder,
          intoThreadId: ThreadId.make("send-target"),
          targetInstanceId: MAIN,
        }),
      ),
      Effect.map((answer) => answer.type),
    );
    const withWaits = { waitFor: { enabled: true }, agentSlots: { reserveSeconds: 120 } } as const;

    it.effect("a job in the host's own queue cannot take a held slot's memory (#3057)", () =>
      Effect.gen(function* () {
        const world = enforceWorld(12_000);
        world.threads = TWO_RUNNING;
        const { host, layer } = sharedHost(2 * WRITER_MB + 100);
        yield* run(
          world,
          withWaits,
          Effect.gen(function* () {
            yield* warmUp;
            assert.strictEqual(yield* grantSlot, "granted");
            // The wake-up and the start it promised are both kept from the queue.
            assert.isFalse(host.job(WRITER_MB), "a job before the wake-up");
            assert.strictEqual(yield* wakeHolder, "allow");
            assert.isFalse(host.job(WRITER_MB), "a job before the wake-up shows");
            assert.strictEqual(yield* sendAsHolder, "allow");
            // Used once: nothing stays booked.
            assert.deepStrictEqual(host.bookings, []);
            assert.isTrue(host.job(WRITER_MB));
          }),
          null,
          layer,
        );
      }),
    );

    it.effect("a held slot survives a wobble of free memory, never more than that (#3057)", () =>
      Effect.gen(function* () {
        const world = enforceWorld(12_000);
        world.threads = TWO_RUNNING;
        const { host, layer } = sharedHost(2 * WRITER_MB);
        yield* run(
          world,
          withWaits,
          Effect.gen(function* () {
            yield* warmUp;
            assert.strictEqual(yield* grantSlot, "granted");
            // 81 MB less between the promise and the start, as measured.
            host.freeMb -= 81;
            assert.strictEqual(yield* wakeHolder, "allow");
            host.freeMb = WRITER_MB - 81;
            yield* TestClock.adjust(SlotGate.KIT_BUSY_HOLD);
            // Another thread's start is refused, and that answer is not the holder's.
            assert.strictEqual((yield* ask()).type, "refuse");
            // Pressure and a budget overdrawn without this start still refuse it.
            host.level = "elevated";
            assert.strictEqual(yield* sendAsHolder, "refuse");
            host.level = "ok";
            host.freeMb = -1;
            assert.strictEqual(yield* sendAsHolder, "refuse");
            host.freeMb = 2 * WRITER_MB - 81;
            assert.strictEqual(yield* sendAsHolder, "allow");
            // One start for one promise.
            host.freeMb = WRITER_MB - 81;
            assert.strictEqual(yield* sendAsHolder, "refuse");
          }),
          null,
          layer,
        );
      }),
    );

    it.effect("a job that starts before the booking is written ends no slot wait (#3057)", () =>
      Effect.gen(function* () {
        const world = enforceWorld(12_000);
        world.threads = TWO_RUNNING;
        const { host, layer } = sharedHost(2 * WRITER_MB);
        yield* run(
          world,
          withWaits,
          Effect.gen(function* () {
            const gate = yield* SlotGate.SlotGate;
            yield* warmUp;
            host.afterAnswer = () => void host.job(WRITER_MB);
            assert.strictEqual(yield* grantSlot, "full");
            assert.deepStrictEqual(host.bookings, []);
            assert.isNull(yield* gate.heldUntil("slot"));
            host.freeMb = 2 * WRITER_MB;
            assert.strictEqual(yield* grantSlot, "granted");
            // A dropped hold leaves the host with the next reading.
            yield* gate.drop(["slot"]);
            yield* gate.attachReservations({ read: Effect.succeed([]), used: () => Effect.void });
            yield* TestClock.adjust("30 seconds");
            assert.deepStrictEqual(host.bookings, []);
          }),
          null,
          layer,
        );
      }),
    );

    it.effect("after a restart the stored holds are booked and the last server's rest goes", () =>
      Effect.gen(function* () {
        const world = enforceWorld(12_000);
        world.threads = TWO_RUNNING;
        const { host, layer } = sharedHost(2 * WRITER_MB);
        const left = [{ holder: "gone", mb: WRITER_MB, untilMs: 90_000 }];
        host.bookings = left;
        yield* run(
          world,
          withWaits,
          Effect.gen(function* () {
            const gate = yield* SlotGate.SlotGate;
            // Until the wait store is there, no one knows which holds still live.
            yield* TestClock.adjust("30 seconds");
            assert.deepStrictEqual(host.bookings, left);
            yield* gate.attachReservations({
              read: Effect.succeed([{ key: "stored", threadId: slotHolder, untilMs: 85_000 }]),
              used: () => Effect.void,
            });
            yield* TestClock.adjust("30 seconds");
            // Its wait was delivered before the restart: no wake-up is booked.
            assert.deepStrictEqual(
              host.bookings.map(({ holder, untilMs }) => ({ holder, untilMs })),
              [{ holder: slotHolder, untilMs: 85_000 }],
            );
            yield* TestClock.adjust("30 seconds");
            assert.deepStrictEqual(host.bookings, []);
          }),
          null,
          layer,
        );
      }),
    );

    it.effect("without a host command a held slot survives the same wobble (#3057)", () =>
      Effect.gen(function* () {
        const world = enforceWorld(12_000);
        world.threads = TWO_RUNNING;
        const availableMb = (mb: number) => {
          const meminfo = enforceWorld(mb).files.get("/proc/meminfo")!;
          world.files.set("/proc/meminfo", meminfo);
        };
        yield* run(
          world,
          withWaits,
          Effect.gen(function* () {
            yield* warmUp;
            yield* release(yield* ask());
            const last = (yield* status)?.last;
            const paid = last!.marginMb! + last!.owedMb!;
            assert.strictEqual(yield* grantSlot, "granted");
            assert.strictEqual(yield* wakeHolder, "allow");
            // The woken run owes a writer too; a little less than one more is free beside it.
            availableMb(paid + 2 * WRITER_MB - 81);
            assert.strictEqual((yield* ask()).type, "refuse");
            availableMb(paid + WRITER_MB - 200);
            assert.strictEqual(yield* sendAsHolder, "refuse");
            availableMb(paid + 2 * WRITER_MB - 81);
            assert.strictEqual(yield* sendAsHolder, "allow");
            assert.strictEqual(yield* sendAsHolder, "refuse");
          }),
        );
      }),
    );

    it.effect(
      "a memory-refused external wake keeps one writer through a handoff and a newer delegate",
      () =>
        Effect.gen(function* () {
          const receiver = ThreadId.make("waiting-parent");
          const world = enforceWorld(12_000);
          world.threads = [...TWO_RUNNING];
          let room = 0;
          const kit = hostBudget(() => room);
          yield* run(
            world,
            {},
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              const wake = gate.acquire({
                callerThreadId: null,
                targetInstanceId: MAIN,
                intoThreadId: receiver,
                place: {
                  key: "external-send:parent",
                  staleAfter: "6 minutes",
                  retryHoldFor: "6 minutes",
                  reserveMemory: true,
                },
              });
              assert.strictEqual((yield* wake).type, "refuse");
              yield* TestClock.adjust("5 minutes");
              assert.strictEqual((yield* wake).type, "refuse");
              world.threads.push({ id: receiver });
              room = 1;
              yield* TestClock.adjust("2 minutes");
              assert.strictEqual((yield* ask(WRITER_KIND)).type, "refuse");
              assert.strictEqual((yield* ask(LIGHT_KIND)).type, "refuse");
              world.threads.pop();
              yield* TestClock.adjust("1 minute");
              assert.strictEqual(
                (yield* gate.acquire({ callerThreadId: receiver, targetInstanceId: MAIN })).type,
                "refuse",
              );
              // The wake alone fits. It can take that room immediately.
              const first = yield* wake;
              assert.strictEqual(first.type, "allow");
              yield* release(first);
              yield* TestClock.adjust("1 minute");
              room = 0;
              assert.strictEqual((yield* wake).type, "refuse");
              room = 2;
              yield* TestClock.adjust(SlotGate.KIT_BUSY_HOLD);
              const spare = yield* ask();
              const resumed = yield* wake;
              assert.strictEqual(spare.type, "allow");
              assert.strictEqual(resumed.type, "allow");
              yield* release(spare);
              yield* release(resumed);
              room = 0;
              assert.strictEqual((yield* wake).type, "refuse");
              yield* TestClock.adjust("7 minutes");
              room = 1;
              assert.strictEqual((yield* ask()).type, "allow");
            }),
            null,
            kit,
          );
        }),
    );

    it.effect("a refused writer keeps its turn before and after a local refusal on retry", () =>
      Effect.gen(function* () {
        const world = enforceWorld(12_000);
        world.threads = [...TWO_RUNNING];
        const kit = kitSaying(BUSY, { type: "free" });
        const answers = yield* run(
          world,
          { agentSlots: { enabled: true, maxPerMachine: 3 } },
          Effect.gen(function* () {
            const gate = yield* SlotGate.SlotGate;
            yield* warmUp;
            const older = gate.acquire({
              callerThreadId: null,
              targetInstanceId: MAIN,
              intoThreadId: ThreadId.make("older"),
              kind: WRITER_KIND,
              place: { key: "wake:older" },
            });
            const first = yield* older;
            const young = yield* ask(WRITER_KIND);
            yield* release(young);
            world.threads.push({ id: "third" });
            const retry = yield* older;
            world.threads.pop();
            const again = yield* ask(WRITER_KIND);
            yield* release(again);
            yield* TestClock.adjust(SlotGate.KIT_BUSY_HOLD);
            return [first, young, retry, again, yield* older].map((answer) => answer.type);
          }),
          null,
          kit.layer,
        );
        assert.deepStrictEqual(answers, ["refuse", "refuse", "refuse", "refuse", "allow"]);
      }),
    );

    it.effect("grant: the one writer that fits goes to the awake wait behind an idle one", () =>
      Effect.gen(function* () {
        const idle = { key: "idle", threadId: ThreadId.make("idle"), sinceMs: 1 };
        const awake = { key: "awake", threadId: ThreadId.make("awake"), sinceMs: 2, awake: true };
        for (const waits of [
          [idle, awake],
          [awake, idle],
        ]) {
          const world = enforceWorld(12_000);
          world.threads = TWO_RUNNING;
          // Room for one writer, whatever it is asked with.
          let asked = 0;
          const kit = Layer.succeed(
            KitFacts.KitFacts,
            KitFacts.KitFacts.of({
              ask: ({ pending }) =>
                Effect.sync(() => {
                  asked += 1;
                  return (pending ?? []).length === 0 ? { type: "free", fits: 1 } : BUSY;
                }),
              reading: () => Effect.succeed({ costs: {}, tier: "full" }),
            }),
          );
          const grants = yield* run(
            world,
            { waitFor: { enabled: true } },
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              return yield* gate.grant(waits);
            }),
            null,
            kit,
          );
          assert.deepStrictEqual(
            grants.map((grant) => grant.type),
            waits.map((wait) => (wait === awake ? "granted" : "full")),
          );
          assert.strictEqual(asked, 2);
        }
      }),
    );

    it.effect("fixed mode forgets the starts whose runs ended", () =>
      Effect.gen(function* () {
        const world = enforceWorld(12_000);
        world.threads = [];
        yield* run(
          world,
          { agentSlots: { enabled: true, mode: "fixed", maxPerMachine: 500 } },
          Effect.gen(function* () {
            const gate = yield* SlotGate.SlotGate;
            for (let index = 0; index < 120; index++) {
              const answer = yield* ask(LIGHT_KIND);
              const token = answer.type === "allow" ? answer.token : null;
              yield* gate.started(token, ThreadId.make(`ended-${index}`));
              yield* gate.release(token);
            }
            yield* TestClock.adjust(Duration.minutes(5));
            yield* settle;
          }),
        );
        const forgotten = (world.marks ?? []).filter(([, kind]) => kind === undefined);
        assert.strictEqual(forgotten.length, 120);
      }),
    );

    it.effect(
      "line: an idle slot wait that needs two writers does not block a younger writer when only one writer fits",
      () =>
        Effect.gen(function* () {
          // 16 GB host without pieceCaps -> margin 2458 MB.
          // 1 settled running writer owes 384 MB -> at 3900 MB available: freeMb = 1058 MB.
          // Fits 1 writer (768 MB), NOT 2 writers (1536 MB).
          const world = enforceWorld(3_900);
          world.threads = [{ id: "busy-1" }];
          const waiter = ThreadId.make("thread:line-idle-waiter");
          const younger = ThreadId.make("thread:line-younger-writer");
          const outcomes = yield* run(
            world,
            { waitFor: { enabled: true } },
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              // Idle slot wait joins the line and is refused (needs 2 writers).
              const [grantRes] = yield* gate.grant([{ key: "w-idle", threadId: waiter }]);
              // Younger writer needs only 1 writer: must NOT be blocked by w-idle!
              const youngRes = yield* gate.acquire({
                callerThreadId: younger,
                targetInstanceId: MAIN,
                kind: WRITER_KIND,
              });
              return { grantType: grantRes?.type, youngType: youngRes.type };
            }),
          );
          assert.deepStrictEqual(outcomes, { grantType: "full", youngType: "allow" });
        }),
    );

    it.effect(
      "line: a waiter the kit refused does not hold a place that blocks a light agent",
      () =>
        Effect.gen(function* () {
          const world = enforceWorld(12_000);
          world.threads = TWO_RUNNING;
          const kitAsked: Array<KitFacts.KitAsk> = [];
          const kitLayer = Layer.succeed(
            KitFacts.KitFacts,
            KitFacts.KitFacts.of({
              ask: (input) =>
                Effect.sync(() => {
                  kitAsked.push(input);
                  // Kit refuses writers (e.g. a heavy build is running), allows light agents.
                  return input.kind === LIGHT_KIND && (input.pending ?? []).length === 0
                    ? { type: "free" }
                    : BUSY;
                }),
              reading: () => Effect.succeed({ costs: {}, tier: "full" }),
            }),
          );
          const waiter = ThreadId.make("thread:kit-refused-writer");
          const lightCaller = ThreadId.make("thread:light-caller");
          const outcomes = yield* run(
            world,
            { waitFor: { enabled: true } },
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              // Writer with a place in line is refused by the kit.
              const wakeRefused = yield* gate.acquire({
                callerThreadId: null,
                targetInstanceId: MAIN,
                intoThreadId: waiter,
                kind: WRITER_KIND,
                place: { key: "wake:writer" },
              });
              // Light agent asks next: must NOT be blocked by the kit-refused writer, nor pass it in --pending.
              const lightAllowed = yield* gate.acquire({
                callerThreadId: lightCaller,
                targetInstanceId: MAIN,
                kind: LIGHT_KIND,
              });
              return { wakeType: wakeRefused.type, lightType: lightAllowed.type };
            }),
            null,
            kitLayer,
          );
          assert.deepStrictEqual(outcomes, { wakeType: "refuse", lightType: "allow" });
          const lightAsk = kitAsked.find((entry) => entry.kind === LIGHT_KIND);
          assert.deepStrictEqual(lightAsk?.pending, []);
        }),
    );

    it.effect(
      "grantLocked asks the kit before granting in enforce mode, keeping it to one question per sweep where possible",
      () =>
        Effect.gen(function* () {
          const world = enforceWorld(12_000);
          world.threads = TWO_RUNNING;
          const busyKit = kitSaying(BUSY);
          const w1 = ThreadId.make("thread:grant-kit-1");
          const w2 = ThreadId.make("thread:grant-kit-2");
          const w3 = ThreadId.make("thread:grant-kit-3");
          // When kit refuses, none of the three waiters are granted, and only 1 kit question runs.
          const refused = yield* run(
            world,
            { waitFor: { enabled: true } },
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              return yield* gate.grant([
                { key: "g1", threadId: w1 },
                { key: "g2", threadId: w2 },
                { key: "g3", threadId: w3 },
              ]);
            }),
            null,
            busyKit.layer,
          );
          assert.deepStrictEqual(
            refused.map((g) => g.type),
            ["full", "full", "full"],
          );
          for (const g of refused) {
            if (g.type === "full") {
              assert.deepInclude(g.decision, { rule: "capacity", capacity: "kit" });
            }
          }
          assert.strictEqual(busyKit.asked.length, 1);

          // When kit allows a single waiter, only 1 kit question runs.
          const singleFreeKit = kitSaying({ type: "free", fits: 2 });
          const singleGranted = yield* run(
            world,
            { waitFor: { enabled: true } },
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              return yield* gate.grant([{ key: "g1", threadId: w1 }]);
            }),
            null,
            singleFreeKit.layer,
          );
          assert.deepStrictEqual(
            singleGranted.map((g) => g.type),
            ["granted"],
          );
          assert.strictEqual(singleFreeKit.asked.length, 1);
          // The wake and its promised writer go to the host together.
          assert.deepStrictEqual(singleFreeKit.asked[0], {
            kind: WRITER_KIND,
            mb: WRITER_MB,
            pending: [{ kind: WRITER_KIND, mb: WRITER_MB, count: 1 }],
          });

          // Partial grant: three writers fit, one idle waiter (2 writers) and not a second.
          const partialAsked: Array<KitFacts.KitAsk> = [];
          const partialKit = Layer.succeed(
            KitFacts.KitFacts,
            KitFacts.KitFacts.of({
              ask: (input) =>
                Effect.sync(() => {
                  partialAsked.push(input);
                  const pendingCount = (input.pending ?? []).reduce((s, e) => s + e.count, 0);
                  return pendingCount <= 1 ? { type: "free", fits: 3 } : BUSY;
                }),
              reading: () => Effect.succeed({ costs: {}, tier: "full" }),
            }),
          );
          const partial = yield* run(
            world,
            { waitFor: { enabled: true } },
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              return yield* gate.grant([
                { key: "g1", threadId: w1 },
                { key: "g2", threadId: w2 },
              ]);
            }),
            null,
            partialKit,
          );
          assert.deepStrictEqual(
            partial.map((g) => g.type),
            ["granted", "full"],
          );
          assert.deepStrictEqual(
            partialAsked.map((ask) => ask.pending?.[0]?.count),
            [1, 3],
          );

          // Kit-refused slotWait in line must also not block a light agent.
          const lightAfterKitRefusedWait = yield* run(
            world,
            { waitFor: { enabled: true } },
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              const [grantRefused] = yield* gate.grant([{ key: "g-ref", threadId: w1 }]);
              const lightAllowed = yield* gate.acquire({
                callerThreadId: ThreadId.make("thread:light-after-wait"),
                targetInstanceId: MAIN,
                kind: LIGHT_KIND,
              });
              return { grantType: grantRefused?.type, lightType: lightAllowed.type };
            }),
            null,
            Layer.succeed(
              KitFacts.KitFacts,
              KitFacts.KitFacts.of({
                ask: (input) =>
                  Effect.succeed(
                    input.kind === LIGHT_KIND && (input.pending ?? []).length === 0
                      ? { type: "free" }
                      : BUSY,
                  ),
                reading: () => Effect.succeed({ costs: {}, tier: "full" }),
              }),
            ),
          );
          assert.deepStrictEqual(lightAfterKitRefusedWait, {
            grantType: "full",
            lightType: "allow",
          });
        }),
    );

    it.effect(
      "observe mode decides strictly by today's typed limits (never blocked by capacity rule, kit, or idle-waiter doubling)",
      () =>
        Effect.gen(function* () {
          // Very tight memory + busy kit, but maxPerMachine: 16 with 14 running -> observe must allow & grant.
          const world = enforceWorld(1_000);
          world.threads = Array.from({ length: 14 }, (_, i) => ({ id: `observe-${i}` }));
          const busyKit = kitSaying(BUSY);
          const waiter = ThreadId.make("thread:observe-waiter");
          const result = yield* run(
            world,
            {
              agentSlots: { enabled: true, mode: "observe", maxPerMachine: 16, reserveSeconds: 60 },
              waitFor: { enabled: true },
            },
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              const first = yield* gate.acquire({
                callerThreadId: null,
                targetInstanceId: MAIN,
                kind: WRITER_KIND,
              });
              const [granted] = yield* gate.grant([{ key: "obs-1", threadId: waiter }]);
              const third = yield* gate.acquire({
                callerThreadId: null,
                targetInstanceId: MAIN,
                kind: WRITER_KIND,
              });
              return { first: first.type, granted: granted?.type, third: third.type };
            }),
            null,
            busyKit.layer,
          );
          assert.deepStrictEqual(result, { first: "allow", granted: "granted", third: "refuse" });
        }),
    );

    it.effect(
      "lifecycle and restart: a shared scope is pending and owes in full until AGENT_SETTLE_MS, one that ran before the restart is never pending",
      () =>
        Effect.gen(function* () {
          const TOTAL_MB = 32_768;
          const AVAIL_MB = 24_576;
          const WRITER_LEARNED = 1664;
          const GROWTH = [
            { agents: 1, mb: 500 },
            { agents: 2, mb: 500 },
          ];
          const world = enforceWorld(AVAIL_MB);
          world.files.set(
            "/proc/meminfo",
            `MemTotal:       ${TOTAL_MB * 1024} kB\nMemFree:         ${AVAIL_MB * 1024} kB\nMemAvailable:   ${AVAIL_MB * 1024} kB\nSwapCached:            0 kB\nSwapTotal:       4194304 kB\nSwapFree:        4194304 kB\n`,
          );
          // Pre-existing shared-scope agent already running when T3 starts (restart state).
          world.threads = [{ id: "pre-existing" }];
          const kit = kitSaying({ type: "free" });
          kit.costs.of = () => ({ [WRITER_KIND]: WRITER_LEARNED });
          kit.costs.growth = () => GROWTH;
          const out = yield* run(
            world,
            {},
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              // Seen since the start, so settled by now.
              yield* TestClock.adjust(Duration.millis(AGENT_SETTLE_MS));
              yield* gate.kitReading;
              yield* settle;
              // Start 1 shared-scope agent through the gate; pre-existing must NOT be in --pending.
              const first = yield* ask(WRITER_KIND);
              const pendingOnFirst = kit.asked[kit.asked.length - 1]?.pending ?? [];
              assert.strictEqual(first.type, "allow");
              if (first.type !== "allow") return assert.fail("expected allow");
              yield* gate.started(first.token, ThreadId.make("gate-shared"));
              world.threads.push({ id: "gate-shared" });
              // 1 s later: gate-shared is in --pending (count 1), pre-existing is not.
              yield* TestClock.adjust(Duration.seconds(1));
              const second = yield* ask(WRITER_KIND);
              const pendingAt1s = kit.asked[kit.asked.length - 1]?.pending ?? [];
              assert.strictEqual(second.type, "allow");
              if (second.type !== "allow") return assert.fail("expected allow");
              yield* gate.release(second.token, { unused: true });
              const owedBeforeSettle = (yield* status)?.last?.owedMb ?? null;
              yield* TestClock.adjust(Duration.millis(AGENT_SETTLE_MS));
              const fourth = yield* ask(WRITER_KIND);
              assert.strictEqual(fourth.type, "allow");
              if (fourth.type !== "allow") return assert.fail("expected allow");
              yield* gate.release(fourth.token, { unused: true });
              const owedAfterSettle = (yield* status)?.last?.owedMb ?? null;
              return {
                pendingOnFirst,
                pendingAt1s,
                pendingAfterSettle: kit.asked.at(-1)?.pending,
                owedBeforeSettle,
                owedAfterSettle,
              };
            }),
            null,
            kit.layer,
          );
          assert.deepStrictEqual(out.pendingOnFirst, []);
          assert.deepStrictEqual(out.pendingAt1s, [
            { kind: WRITER_KIND, count: 1, mb: WRITER_LEARNED },
          ]);
          assert.deepStrictEqual(out.pendingAfterSettle, []);
          // pre-existing is settled (500 MB pool), gate-shared owes full 1664 MB outside pool.
          assert.strictEqual(out.owedBeforeSettle, WRITER_LEARNED + 500);
          // After AGENT_SETTLE_MS both are settled inside the 500 MB pool.
          assert.strictEqual(out.owedAfterSettle, 500);
        }),
    );

    it.effect(
      "line: a smaller ask passing a kit-refused waiter does not reset or revive its hold timer",
      () =>
        Effect.gen(function* () {
          const world = enforceWorld(12_000);
          world.threads = [];
          let kitBusyForWriters = true;
          const kit = Layer.succeed(
            KitFacts.KitFacts,
            KitFacts.KitFacts.of({
              ask: (input) =>
                Effect.succeed(
                  kitBusyForWriters && input.kind === WRITER_KIND
                    ? BUSY
                    : { type: "free", fits: 10 },
                ),
              reading: () => Effect.succeed({ costs: {}, tier: "full" }),
            }),
          );
          const out = yield* run(
            world,
            { agentSlots: { enabled: true, mode: "enforce", maxPerMachine: 1 } },
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              // Infrequent writer (e.g. pull request watch) refused by the kit.
              const pr = yield* gate.acquire({
                callerThreadId: null,
                targetInstanceId: MAIN,
                intoThreadId: ThreadId.make("pr-watch"),
                kind: WRITER_KIND,
                place: {
                  key: "pr:1",
                  staleAfter: Duration.seconds(180),
                  holdFor: Duration.seconds(15),
                },
              });
              kitBusyForWriters = false;
              // Equal writer starts the 15 s offer timer.
              yield* TestClock.adjust(Duration.seconds(1));
              const w2At1s = yield* ask(WRITER_KIND);
              // Light agent passes at +9 s: must NOT reset the waiter's offeredAtMs.
              yield* TestClock.adjust(Duration.seconds(9));
              const l1 = yield* ask(LIGHT_KIND);
              yield* release(l1);
              // Still within the 15 s offer (+10 s): equal writer waits.
              yield* TestClock.adjust(Duration.seconds(1));
              const w2At11s = yield* ask(WRITER_KIND);
              // Past the 15 s offer (+16 s since t=1 s): equal writer must pass now.
              yield* TestClock.adjust(Duration.seconds(6));
              const w2At17s = yield* ask(WRITER_KIND);
              yield* release(w2At17s);
              // Another light agent passes after expiry: must NOT revive the expired hold.
              yield* TestClock.adjust(Duration.seconds(1));
              const l2 = yield* ask(LIGHT_KIND);
              yield* release(l2);
              yield* TestClock.adjust(Duration.seconds(1));
              const w3At19s = yield* ask(WRITER_KIND);
              yield* release(w3At19s);
              return {
                pr: pr.type,
                w2At1s: w2At1s.type,
                l1: l1.type,
                w2At11s: w2At11s.type,
                w2At17s: w2At17s.type,
                l2: l2.type,
                w3At19s: w3At19s.type,
              };
            }),
            null,
            kit,
          );
          assert.deepStrictEqual(out, {
            pr: "refuse",
            w2At1s: "refuse",
            l1: "allow",
            w2At11s: "refuse",
            w2At17s: "allow",
            l2: "allow",
            w3At19s: "allow",
          });
        }),
    );

    it.effect(
      "grant: a refused idle re-ask keeps its live hold counted once (never letting a younger wait over-grant, and never double-counted)",
      () =>
        Effect.gen(function* () {
          const world = enforceWorld(12_000);
          world.threads = [];
          let kitFits = 4;
          const kit = Layer.succeed(
            KitFacts.KitFacts,
            KitFacts.KitFacts.of({
              ask: ({ pending }) =>
                Effect.sync(() => {
                  const waiting = (pending ?? []).reduce((s, e) => s + e.count, 0);
                  return waiting + 1 <= kitFits ? { type: "free", fits: kitFits } : BUSY;
                }),
              reading: () => Effect.succeed({ costs: {}, tier: "full" }),
            }),
          );
          const out = yield* run(
            world,
            { waitFor: { enabled: true } },
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              const threadA = ThreadId.make("reask-a");
              const threadB = ThreadId.make("reask-b");
              // A acquires and keeps a live hold.
              const [initial] = yield* gate.grant([
                { key: "oldA", threadId: threadA, awake: true },
              ]);
              assert.strictEqual(initial?.type, "granted");
              yield* gate.keep(["oldA"]);

              // Kit only fits 1 writer total (occupied by oldA): idle re-ask for A is refused,
              // keeps oldA, and younger awake wait B must NOT be granted on that room.
              kitFits = 1;
              const tight = yield* gate.grant([
                { key: "newA", threadId: threadA, sinceMs: 1 },
                { key: "waitB", threadId: threadB, sinceMs: 2, awake: true },
              ]);
              const oldAStillHeld = (yield* gate.heldUntil("oldA")) !== null;
              yield* gate.leave(["newA", "waitB"]);

              // Kit fits 2 writers total: awake re-ask for A + awake wait B must both be granted
              // (oldA is counted once, never twice).
              kitFits = 2;
              const fitsTwo = yield* gate.grant([
                { key: "moveA", threadId: threadA, sinceMs: 1, awake: true },
                { key: "waitB2", threadId: threadB, sinceMs: 2, awake: true },
              ]);
              return {
                tight: tight.map((g) => g.type),
                oldAStillHeld,
                fitsTwo: fitsTwo.map((g) => g.type),
              };
            }),
            null,
            kit,
          );
          assert.deepStrictEqual(out, {
            tight: ["full", "full"],
            oldAStillHeld: true,
            fitsTwo: ["granted", "granted"],
          });
        }),
    );

    it.effect(
      "isStarting: a reused old scope and a forward wall-clock jump stay starting for AGENT_SETTLE_MS on gate-started runs",
      () =>
        Effect.gen(function* () {
          const world = enforceWorld(12_000);
          const reusedUnit = "t3code-claude-writer-000000aa.scope";
          const freshUnit = "t3code-claude-writer-000000bb.scope";
          const preUnit = "t3code-claude-writer-000000cc.scope";
          scopeFiles(world, reusedUnit, 150);
          scopeFiles(world, freshUnit, 150);
          scopeFiles(world, preUnit, 150);
          world.threads = [{ id: "pre", unit: preUnit }];
          world.madeAtMs = {
            [reusedUnit]: -2 * AGENT_SETTLE_MS,
            [preUnit]: -2 * AGENT_SETTLE_MS,
          };
          const kit = kitSaying({ type: "free" });
          kit.costs.of = () => ({ [WRITER_KIND]: 1664 });
          kit.costs.growth = () => [{ agents: 3, mb: 500 }];
          const out = yield* run(
            world,
            {},
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              yield* warmUp;
              // Pre-existing run not started by this gate stays settled via its old scope age.
              yield* release(yield* ask());
              const preOwed = (yield* status)?.last?.owedMb;

              // New turn on an already-old own scope (reused idle session): must count as starting.
              const reusedAsk = yield* gate.acquire({
                callerThreadId: null,
                targetInstanceId: MAIN,
                intoThreadId: ThreadId.make("reused"),
                kind: WRITER_KIND,
              });
              assert.strictEqual(reusedAsk.type, "allow");
              world.threads.push({ id: "reused", unit: reusedUnit });
              yield* TestClock.adjust(Duration.seconds(1));
              yield* release(yield* ask());
              const reusedAtStart = (yield* status)?.last?.owedMb;

              // Gate-started fresh scope, then forward wall-clock jump (+15 min while monotonic
              // age is 10 s): must still count as starting via monotonic runStarts.
              const freshAsk = yield* ask(WRITER_KIND);
              assert.strictEqual(freshAsk.type, "allow");
              if (freshAsk.type === "allow") {
                yield* gate.started(freshAsk.token, ThreadId.make("fresh"));
              }
              world.madeAtMs![freshUnit] = yield* Clock.currentTimeMillis;
              world.threads.push({ id: "fresh", unit: freshUnit });
              yield* TestClock.adjust(Duration.seconds(10));
              // Simulate a +15 min forward wall-clock jump relative to the scope directory's mtime.
              world.madeAtMs![freshUnit] = (yield* Clock.currentTimeMillis) - 15 * 60_000;
              yield* release(yield* ask());
              const afterForwardJump = (yield* status)?.last?.owedMb;

              // After AGENT_SETTLE_MS monotonic time, both gate-started runs settle into the pool.
              yield* TestClock.adjust(Duration.millis(AGENT_SETTLE_MS));
              yield* release(yield* ask());
              const afterSettle = (yield* status)?.last?.owedMb;
              return { preOwed, reusedAtStart, afterForwardJump, afterSettle };
            }),
            null,
            kit.layer,
          );
          assert.deepStrictEqual(out, {
            preOwed: 500,
            reusedAtStart: 500 + (1664 - 150),
            afterForwardJump: 500 + 2 * (1664 - 150),
            afterSettle: 500,
          });
        }),
    );

    it.effect(
      "acquire reuses a kit busy answer for at most 1 s for asks at least as large, never in grant, and clears on free, unavailable, or settings switch",
      () =>
        Effect.gen(function* () {
          const world = enforceWorld(12_000);
          world.threads = [];
          let kitCalls = 0;
          let kitReply: (input: KitFacts.KitAsk) => KitFacts.KitAnswer = () => BUSY;
          const kit = Layer.succeed(
            KitFacts.KitFacts,
            KitFacts.KitFacts.of({
              ask: (input) =>
                Effect.sync(() => {
                  kitCalls += 1;
                  return kitReply(input);
                }),
              reading: () => Effect.succeed({ costs: {}, tier: "full" }),
            }),
          );
          const out = yield* run(
            world,
            { waitFor: { enabled: true } },
            Effect.gen(function* () {
              const gate = yield* SlotGate.SlotGate;
              const settings = yield* ServerSettings.ServerSettingsService;
              yield* warmUp;
              kitCalls = 0;

              // 1. Burst of 48 concurrent writer acquires while kit is busy -> 1 kit call, 48 refuses.
              const burstFibers = yield* Effect.forEach(
                Array.from({ length: 48 }, (_, i) => i),
                () =>
                  Effect.forkChild(
                    gate.acquire({
                      callerThreadId: null,
                      targetInstanceId: MAIN,
                      kind: WRITER_KIND,
                    }),
                  ),
              );
              const burstRes = yield* Effect.forEach(burstFibers, Fiber.join);
              const burstRefuses = burstRes.filter((r) => r.type === "refuse").length;
              const burstCalls = kitCalls;

              // 2. Strictly smaller ask (light) bypasses busy cache; free answer allows AND clears cache.
              yield* TestClock.adjust(Duration.millis(100));
              kitReply = (input) => (input.kind === LIGHT_KIND ? { type: "free", fits: 4 } : BUSY);
              const lightAns = yield* ask(LIGHT_KIND);
              yield* release(lightAns);
              const callsAfterLight = kitCalls;
              // Because free cleared busy cache, writer immediately asks kit again.
              const writerAfterFree = yield* ask(WRITER_KIND);
              const callsAfterWriter = kitCalls;

              // 3. Busy cache holds for < 1 s and expires at 1 s.
              yield* TestClock.adjust(Duration.millis(500));
              yield* ask(WRITER_KIND);
              const callsAt500ms = kitCalls;
              yield* TestClock.adjust(Duration.millis(500));
              yield* ask(WRITER_KIND);
              const callsAt1000ms = kitCalls;

              // 4. grant() NEVER reuses busy cache; a free grant clears it for the next acquire.
              kitReply = () => ({ type: "free", fits: 4 });
              yield* TestClock.adjust(Duration.millis(100));
              const [grantAns] = yield* gate.grant([
                { key: "g1", threadId: ThreadId.make("g1"), awake: true },
              ]);
              yield* gate.drop(["g1"]);
              const callsAfterGrant = kitCalls;
              const writerAfterGrantFree = yield* ask(WRITER_KIND);
              yield* release(writerAfterGrantFree);
              const callsAfterGrantAcquire = kitCalls;

              // 5. unavailable clears busy cache.
              kitReply = () => BUSY;
              yield* ask(WRITER_KIND);
              kitReply = () => ({ type: "unavailable", reason: "timeout" });
              yield* ask(LIGHT_KIND); // smaller ask hits kit -> unavailable -> clears busy cache & sets backoff
              yield* TestClock.adjust(Duration.seconds(31)); // past KIT_RETRY_AFTER
              kitReply = () => ({ type: "free", fits: 4 });
              const writerAfterUnavail = yield* ask(WRITER_KIND);
              yield* release(writerAfterUnavail);

              // 6. Settings switch out of enforce clears busy cache.
              kitReply = () => BUSY;
              yield* ask(WRITER_KIND);
              const callsBeforeSwitch = kitCalls;
              yield* settings.updateSettings({
                agentSlots: { enabled: true, mode: "observe", maxPerMachine: 16 },
              });
              yield* release(yield* ask(WRITER_KIND));
              yield* settings.updateSettings({
                agentSlots: { enabled: true, mode: "enforce", maxPerMachine: 0 },
              });
              kitReply = () => ({ type: "free", fits: 4 });
              const writerAfterSwitch = yield* ask(WRITER_KIND);
              yield* release(writerAfterSwitch);
              const callsAfterSwitch = kitCalls;

              return {
                burstRefuses,
                burstCalls,
                lightAns: lightAns.type,
                callsAfterLight,
                writerAfterFree: writerAfterFree.type,
                callsAfterWriter,
                callsAt500ms,
                callsAt1000ms,
                grantAns: grantAns?.type,
                callsAfterGrant,
                writerAfterGrantFree: writerAfterGrantFree.type,
                callsAfterGrantAcquire,
                writerAfterUnavail: writerAfterUnavail.type,
                writerAfterSwitch: writerAfterSwitch.type,
                switchAskedKit: callsAfterSwitch - callsBeforeSwitch,
              };
            }),
            null,
            kit,
          );
          assert.deepStrictEqual(out, {
            burstRefuses: 48,
            burstCalls: 1,
            lightAns: "allow",
            callsAfterLight: 2,
            writerAfterFree: "refuse",
            callsAfterWriter: 3,
            callsAt500ms: 3,
            callsAt1000ms: 4,
            grantAns: "granted",
            callsAfterGrant: 5,
            writerAfterGrantFree: "allow",
            callsAfterGrantAcquire: 6,
            writerAfterUnavail: "allow",
            writerAfterSwitch: "allow",
            switchAskedKit: 1,
          });
        }),
    );
  });
});
