/**
 * Fork (placement design rows P3 and P4, facts out): `t3_environment_read` on this machine returns
 * `hostResources` (an upstream pull request's field) and the fork's `placement`, through upstream's real
 * environment handlers. A linked machine's read is in `environmentFacts.linked.test.ts`.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { CALM_HOST_PRESSURE } from "@t3tools/contracts/resourceTelemetry";
import { ENVIRONMENT_FILE_LINK_AGENT_HINT, ServerSettings } from "@t3tools/contracts/settings";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Deferred from "effect/Deferred";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";

import * as ServerConfig from "../config.ts";
import * as Environment from "../environment/ServerEnvironment.ts";
import * as McpSignIn from "../mcpApps/McpSignIn.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import * as McpToolAccess from "../mcp/McpToolAccess.ts";
import { liveThreadShell } from "../mcp/McpToolAccess.testkit.ts";
import * as EnvironmentHandlers from "../mcp/toolkits/environment/handlers.ts";
import { EnvironmentToolkit } from "../mcp/toolkits/environment/tools.ts";
import * as ThreadCommandExecutor from "../orchestration-v2/ThreadCommandExecutor.ts";
import * as ThreadManagement from "../orchestration-v2/ThreadManagementService.ts";
import * as HostResources from "../resourceTelemetry/HostResources.ts";
import * as NativeTelemetryClient from "../resourceTelemetry/NativeTelemetryClient.ts";
import * as WindowsFixedDrives from "../resourceTelemetry/windowsFixedDrives.ts";
import * as Settings from "../serverSettings.ts";
import type { KitReading } from "../slots/KitFacts.ts";
import * as SlotGate from "../slots/SlotGate.ts";
import { makeWorkAdmissionGate, memoryDrainStore, WorkAdmission } from "../workAdmission.ts";
import * as EnvironmentFacts from "./environmentFacts.ts";
import { type FactsCommandResult, FactsCommands } from "./factsCommand.ts";

const environmentId = EnvironmentId.make("environment:facts");
const threadId = ThreadId.make("thread:facts");
const fromFile = Schema.decodeUnknownSync(ServerSettings);

const SLOTS_ON = fromFile({
  agentSlots: { enabled: true, maxPerMachine: 3, minFreeMemoryMb: 512 },
});

const host = {
  sampledAt: 1_700_000_000_000,
  cpuUtilization: 0.25,
  cpuCount: 8,
  availableMemoryBytes: 4096 * 1024 * 1024,
  totalMemoryBytes: 16 * 1024 ** 3,
};

const usageOf = (used: number, freeMemoryMb = 4096): SlotGate.SlotUsage => ({
  machine: { used, max: 3 },
  accounts: [],
  freeMemoryMb,
});

interface World {
  /** The slot gate's status read; `"missing"`: no gate on this server. */
  readonly usage?: Effect.Effect<SlotGate.SlotUsage | null> | "missing";
  /** `"missing"`: no host sampler on this server; `"hangs"`: its read never answers. */
  readonly host?: "missing" | "hangs";
  /**
   * `"unreadable"`: the settings file can no longer be read once upstream's part of the read has
   * read it (upstream's read fails the whole call when its own settings read fails).
   */
  readonly settings?: ServerSettings | "unreadable";
  /** This server's `factsCommand` runs; `"missing"`: no runner here. Default: never asked. */
  readonly facts?: ((factsCommand: string) => Effect.Effect<FactsCommandResult>) | "missing";
  /** The slot gate's last read of the host kit's learned agent costs. Default: none yet. */
  readonly kit?: KitReading;
  /** This machine was drained (issue 884). */
  readonly drained?: boolean;
}

const settingsGoneAfterFirstRead = () => {
  let reads = 0;
  return Effect.suspend(() =>
    ++reads === 1
      ? Effect.succeed(SLOTS_ON)
      : Effect.fail({ _tag: "ServerSettingsError" } as never),
  );
};

const layerWorld = (world: World) =>
  Layer.mergeAll(
    ThreadCommandExecutor.layer,
    // Environment tools now name the MCP sign-in service; these tests never sign in.
    Layer.mock(McpSignIn.McpSignIn)({}),
    Layer.succeed(McpInvocationContext.McpInvocationContext, {
      environmentId,
      requestNamespace: "provider:facts",
      thread: {
        threadId,
        providerSessionId: "provider:facts",
        providerInstanceId: ProviderInstanceId.make("codex"),
      },
      client: undefined,
      capabilities: new Set(["orchestration" as const]),
      issuedAt: 0,
    }),
    Layer.mock(ThreadManagement.ThreadManagementService)({
      getThreadShell: () => Effect.succeed(liveThreadShell(threadId)),
    }),
    Layer.mock(Environment.ServerEnvironment)({
      getDescriptor: Effect.succeed({
        environmentId,
        label: "Facts",
        platform: { os: "linux", arch: "x64" },
        serverVersion: "0.0.0",
        capabilities: { repositoryIdentity: false },
      }),
    }),
    Layer.mock(Settings.ServerSettingsService)({
      getSettings:
        world.settings === "unreadable"
          ? settingsGoneAfterFirstRead()
          : Effect.succeed(world.settings ?? SLOTS_ON),
    }),
    world.usage === "missing"
      ? Layer.empty
      : Layer.mock(SlotGate.SlotGate)({
          usage: world.usage ?? Effect.succeed(usageOf(1)),
          kitReading: Effect.succeed(world.kit ?? { costs: {}, tier: "unknown" }),
        }),
    world.facts === "missing"
      ? Layer.empty
      : Layer.mock(FactsCommands)({
          run: world.facts ?? (() => Effect.die("factsCommand runs only when one is set")),
        }),
    world.drained === true
      ? Layer.effect(
          WorkAdmission,
          Effect.gen(function* () {
            const gate = yield* makeWorkAdmissionGate({ drainStore: yield* memoryDrainStore });
            yield* gate.startDrain({ by: "owner", trigger: "owner" });
            return gate;
          }),
        )
      : Layer.empty,
  );

/**
 * The host sampler. Upstream's handler needs one and reads it itself (its `machine` field), so a
 * world with no sampler or a hanging one is read through the fork's facts alone (`readFactsAlone`).
 */
const layerHost = (world: World) =>
  Layer.mock(HostResources.HostResources)({
    read: world.host === "hangs" ? Effect.never : Effect.succeed(host),
    readPressure: Effect.succeed(CALM_HOST_PRESSURE),
  });

/** The fork's own facts, as the handler spreads them into its answer. */
const readFactsAlone = (world: World) =>
  EnvironmentFacts.read.pipe(
    Effect.provide(
      world.host === "missing"
        ? layerWorld(world)
        : Layer.merge(layerWorld(world), layerHost(world)),
    ),
  );

/** Calls the tool as the MCP server does: the handler's result, then its JSON encoding. */
const readFacts = (world: World) =>
  Effect.gen(function* () {
    const toolkit = yield* EnvironmentToolkit;
    const results = yield* toolkit
      .handle("t3_environment_read", {})
      .pipe(Stream.unwrap, Stream.runCollect);
    const last = results.at(-1)!;
    expect(last.isFailure).toBe(false);
    const result = last.encodedResult as {
      readonly hostResources?: unknown;
      readonly placement?: Record<string, unknown>;
      readonly fileLinks?: unknown;
      readonly agentCostMb?: unknown;
      readonly capacityTier?: unknown;
    };
    // The host's own key is checked once, below; the other facts are compared without it.
    const { hostKey, ...placement } = result.placement ?? {};
    return { ...result, ...(result.placement === undefined ? {} : { placement }), hostKey };
  }).pipe(
    Effect.provide(
      McpToolAccess.HandlersLayer.layer(EnvironmentHandlers.layer).pipe(
        Layer.provideMerge(Layer.merge(layerWorld(world), layerHost(world))),
      ),
    ),
  );

it.effect("a Linux machine says how much of its available memory is file cache", () =>
  Effect.gen(function* () {
    const read = (meminfo: string) =>
      readFactsAlone({}).pipe(
        Effect.provide(
          FileSystem.layerNoop({
            readFileString: (path) =>
              path === "/proc/meminfo" ? Effect.succeed(meminfo) : Effect.die(path),
          }),
        ),
        Effect.map((facts) => facts.fileCacheMb),
      );
    const wsl = "MemTotal: 16252928 kB\nMemFree:  2097152 kB\nMemAvailable:  9879552 kB\n";
    expect(yield* read(wsl)).toBe(7600);
    expect(yield* read("MemTotal: 1 kB\n")).toBeUndefined();
  }),
);

it.effect("on Windows hostResources is Node's available memory, and when it was read", () =>
  Effect.gen(function* () {
    yield* TestClock.setTime(1_800_000_000_000);
    const windows = HostResources.layer.pipe(
      Layer.provide(
        Layer.mergeAll(
          Layer.succeed(HostProcess.Platform, "win32"),
          Layer.succeed(WindowsFixedDrives.NativeModulePath, null),
          Layer.succeed(HostResources.HostSystemProbes, {
            ...HostResources.HostSystemProbes.defaultValue(),
            statfs: () => Promise.resolve({ blocks: 4, bsize: 4096, bavail: 2 }),
            realpath: (path) => Promise.resolve(path),
            totalmem: () => 16 * 1024 ** 3,
            freemem: () => 3 * 1024 ** 3,
          }),
          FileSystem.layerNoop({}),
          Layer.mock(ChildProcessSpawner.ChildProcessSpawner)({
            string: () => Effect.succeed(""),
          }),
          NativeTelemetryClient.layerTest(),
          ServerConfig.layerTest(process.cwd(), { prefix: "windows-facts-" }).pipe(
            Layer.provide(NodeServices.layer),
          ),
        ),
      ),
    );
    const read = yield* Effect.gen(function* () {
      const sample = yield* Effect.forkChild((yield* HostResources.HostResources).read);
      yield* TestClock.adjust(Duration.millis(200)); // its two CPU readings
      return yield* Fiber.join(sample);
    }).pipe(Effect.provide(windows));
    expect(read.availableMemoryBytes).toBe(3 * 1024 ** 3);
    expect(read.sampledAt).toBeGreaterThanOrEqual(1_800_000_000_000);
  }),
);

it.effect("this machine's read carries hostResources, placement and its kit's costs and tier", () =>
  Effect.gen(function* () {
    yield* TestClock.setTime(1_800_000_000_000);
    const result = yield* readFacts({
      kit: { costs: { "agent-writer": 2048, "agent-light": 384 }, tier: "full" },
    });
    expect(result.agentCostMb).toEqual({ "agent-writer": 2048, "agent-light": 384 });
    expect(result.capacityTier).toBe("full");
    // No kit, or none read yet: no costs, never an empty object; the tier says which.
    const unread = yield* readFacts({});
    expect(unread.agentCostMb).toBeUndefined();
    expect(unread.capacityTier).toBe("unknown");
    // Windows has no kit to wait for: its tier is there before the gate's first read (a restart).
    const windows = yield* readFacts({}).pipe(Effect.provideService(HostProcess.Platform, "win32"));
    expect(windows.capacityTier).toBe("windows");
    expect(result.hostResources).toEqual(host);
    // The same on every server of this host, and no host name in it.
    expect(result.hostKey).toMatch(/^[0-9a-f]{16}$/u);
    expect(result.placement).toEqual({
      labels: [],
      available: true,
      runningAgents: 1,
      slotsFree: 2,
      memoryFloorMb: 512,
      freeMemoryMb: 4096,
      factsAt: 1_800_000_000_000,
    });
  }),
);

it.effect("this machine's placement labels are its facts' labels, as the settings hold them", () =>
  Effect.gen(function* () {
    const labelled = fromFile({
      agentSlots: { enabled: true, maxPerMachine: 3, minFreeMemoryMb: 512 },
      placement: { mode: "advise", labels: ["GPU", "gpu", "ci-runner"] },
    });
    const { placement } = yield* readFacts({ settings: labelled });
    expect(placement?.labels).toEqual(["gpu", "ci-runner"]);
    // A placement value the file holds as unreadable reads as off: no labels are claimed.
    const broken = fromFile({ placement: { mode: "advise", labels: "gpu" } });
    expect((yield* readFacts({ settings: broken })).placement?.labels).toEqual([]);
  }),
);

it.effect("a slot gate that cannot count says unavailable with a reason, never slots free", () =>
  Effect.gen(function* () {
    for (const usage of [
      Effect.succeed(null),
      Effect.die("the thread list read crashed"),
      // Longer than the gate's own read may take: the read gives up and says so.
      Effect.never,
    ]) {
      const fiber = yield* readFacts({ usage }).pipe(Effect.forkChild);
      yield* TestClock.adjust(Duration.seconds(7));
      const { placement } = yield* Fiber.join(fiber);
      expect(placement).toMatchObject({
        available: false,
        reason: EnvironmentFacts.REASON_GATE_UNREAD,
      });
      expect(placement).not.toHaveProperty("slotsFree");
      expect(placement).not.toHaveProperty("runningAgents");
      expect(placement?.factsAt).toBeTypeOf("number");
    }
  }),
);

it.effect("no slot gate, or settings that cannot be read, give no count either", () =>
  Effect.gen(function* () {
    const missing = yield* readFacts({ usage: "missing" });
    expect(missing.placement).toEqual({
      labels: [],
      available: false,
      reason: EnvironmentFacts.REASON_GATE_MISSING,
      factsAt: 0,
    });
    const unreadable = yield* readFacts({ settings: "unreadable" });
    expect(unreadable.placement).toEqual({
      labels: [],
      available: false,
      reason: EnvironmentFacts.REASON_SETTINGS_UNREAD,
      factsAt: 0,
    });
  }),
);

it.effect("slots off count nothing and limit nothing", () =>
  Effect.gen(function* () {
    const { placement } = yield* readFacts({
      settings: fromFile({ agentSlots: { enabled: false } }),
      usage: Effect.die("not asked"),
    });
    expect(placement).toEqual({
      labels: [],
      available: true,
      reason: EnvironmentFacts.REASON_SLOTS_OFF,
      factsAt: 0,
    });
  }),
);

it.effect("a full machine, or one below its memory floor, is not available", () =>
  Effect.gen(function* () {
    const full = yield* readFacts({ usage: Effect.succeed(usageOf(4)) });
    expect(full.placement).toMatchObject({
      available: false,
      reason: EnvironmentFacts.REASON_FULL,
      runningAgents: 4,
      slotsFree: 0,
    });
    const low = yield* readFacts({ usage: Effect.succeed(usageOf(1, 100)) });
    expect(low.placement).toMatchObject({
      available: false,
      reason: EnvironmentFacts.REASON_LOW_MEMORY,
      slotsFree: 2,
      freeMemoryMb: 100,
      memoryFloorMb: 512,
    });
    const noLimit = yield* readFacts({
      settings: fromFile({
        agentSlots: {
          enabled: true,
          maxPerMachine: 0,
          minFreeMemoryMb: 0,
          maxPerAccount: { codex: 2 },
        },
      }),
      usage: Effect.succeed({ ...usageOf(1), machine: { used: 1, max: null } }),
    });
    expect(noLimit.placement).toMatchObject({
      available: true,
      slotsFree: null,
      memoryFloorMb: null,
    });
  }),
);

it.effect("no host sampler leaves hostResources out; placement still comes", () =>
  Effect.gen(function* () {
    const result = yield* readFactsAlone({ host: "missing" });
    expect(result).not.toHaveProperty("hostResources");
    expect(result.placement).toMatchObject({ available: true, slotsFree: 2 });
  }),
);

it.effect("a host read that hangs is given up at its own limit; placement still comes", () =>
  Effect.gen(function* () {
    const fiber = yield* readFactsAlone({ host: "hangs" }).pipe(Effect.forkChild);
    yield* TestClock.adjust(EnvironmentFacts.HOST_READ_TIMEOUT);
    const result = yield* Fiber.join(fiber);
    expect(result).not.toHaveProperty("hostResources");
    expect(result.placement).toMatchObject({ available: true, slotsFree: 2 });
  }),
);

it.effect("runs again: the same shape, measured again each time", () =>
  Effect.gen(function* () {
    let asked = 0;
    const usage = Effect.sync(() => usageOf(++asked));
    const first = yield* readFacts({ usage });
    yield* TestClock.adjust(Duration.seconds(30));
    const second = yield* readFacts({ usage });
    expect(Object.keys(second).toSorted()).toEqual(Object.keys(first).toSorted());
    expect(Object.keys(second.placement!).toSorted()).toEqual(
      Object.keys(first.placement!).toSorted(),
    );
    expect(first.placement).toMatchObject({ runningAgents: 1, slotsFree: 2, factsAt: 0 });
    expect(second.placement).toMatchObject({ runningAgents: 2, slotsFree: 1, factsAt: 30_000 });
  }),
);

it.effect("a read stopped half-way leaves nothing behind: the next one reads afresh", () =>
  Effect.gen(function* () {
    const asked = yield* Deferred.make<void>();
    let calls = 0;
    const usage = Effect.suspend(() =>
      ++calls === 1
        ? Deferred.succeed(asked, undefined).pipe(Effect.andThen(Effect.never))
        : Effect.succeed(usageOf(2)),
    );
    const stopped = yield* readFacts({ usage }).pipe(Effect.forkChild);
    yield* Deferred.await(asked);
    yield* Fiber.interrupt(stopped);
    const next = yield* readFacts({ usage });
    expect(calls).toBe(2);
    expect(next.placement).toMatchObject({ available: true, runningAgents: 2, slotsFree: 1 });
  }),
);

it.effect("this machine's read says how to link a file on it from another environment", () =>
  Effect.gen(function* () {
    const result = yield* readFacts({});
    expect(result.fileLinks).toBe(ENVIRONMENT_FILE_LINK_AGENT_HINT);
    expect(result.fileLinks).toContain("/t3-environment/<environmentId>/<absolute path>");
  }),
);

/** A full path on this system, as the setting needs. */
const FACTS_COMMAND =
  HostProcess.Platform.defaultValue() === "win32" ? "C:\\opt\\facts.exe" : "/opt/facts";

const withPlacement = (placement: Record<string, unknown>) =>
  fromFile({ agentSlots: { enabled: true, maxPerMachine: 3, minFreeMemoryMb: 512 }, placement });

it.effect("labels are this machine's setting and its factsCommand's lines, canonical", () =>
  Effect.gen(function* () {
    const asked: Array<string> = [];
    const { placement } = yield* readFacts({
      settings: withPlacement({ labels: ["owner-logins", "GPU"], factsCommand: FACTS_COMMAND }),
      facts: (command) =>
        Effect.sync(() => {
          asked.push(command);
          return { available: true, labels: ["gpu", "ci-runner"] };
        }),
    });
    expect(asked).toEqual([FACTS_COMMAND]);
    expect(placement).toEqual({
      labels: ["owner-logins", "gpu", "ci-runner"],
      available: true,
      runningAgents: 1,
      slotsFree: 2,
      memoryFloorMb: 512,
      freeMemoryMb: 4096,
      factsAt: 0,
    });
  }),
);

it.effect("no factsCommand set: the labels alone, nothing runs, even with no runner here", () =>
  Effect.gen(function* () {
    const settings = withPlacement({ labels: ["gpu"] });
    for (const facts of [undefined, "missing"] as const) {
      const { placement } = yield* readFacts({ settings, ...(facts ? { facts } : {}) });
      expect(placement).toMatchObject({ labels: ["gpu"], available: true, slotsFree: 2 });
      expect(placement).not.toHaveProperty("reason");
    }
  }),
);

it.effect("a factsCommand that says busy makes the machine not available, with its reason", () =>
  Effect.gen(function* () {
    const { placement } = yield* readFacts({
      settings: withPlacement({ labels: ["gpu"], factsCommand: FACTS_COMMAND }),
      facts: () =>
        Effect.succeed({ available: false, reason: "factsCommand exited with code 1: in a game" }),
    });
    // The slot counts stay: they are still true; only the answer changes.
    expect(placement).toEqual({
      labels: ["gpu"],
      available: false,
      reason: "factsCommand exited with code 1: in a game",
      runningAgents: 1,
      slotsFree: 2,
      memoryFloorMb: 512,
      freeMemoryMb: 4096,
      factsAt: 0,
    });
  }),
);

it.effect("a full machine whose factsCommand also says no keeps both reasons, slots first", () =>
  Effect.gen(function* () {
    const { placement } = yield* readFacts({
      settings: withPlacement({ factsCommand: FACTS_COMMAND }),
      usage: Effect.succeed(usageOf(3)),
      facts: () => Effect.succeed({ available: false, reason: "factsCommand did not answer" }),
    });
    expect(placement).toMatchObject({
      available: false,
      reason: `${EnvironmentFacts.REASON_FULL} factsCommand did not answer`,
      slotsFree: 0,
    });
  }),
);

it.effect("slots off, factsCommand says no: not available, the command's reason", () =>
  Effect.gen(function* () {
    const { placement } = yield* readFacts({
      settings: fromFile({
        agentSlots: { enabled: false },
        placement: { factsCommand: FACTS_COMMAND },
      }),
      usage: Effect.die("not asked"),
      facts: () => Effect.succeed({ available: false, reason: "factsCommand exited with code 2" }),
    });
    expect(placement).toEqual({
      labels: [],
      available: false,
      reason: "factsCommand exited with code 2",
      factsAt: 0,
    });
  }),
);

it.effect("a factsCommand with no runner here, or a run that dies, is never free", () =>
  Effect.gen(function* () {
    const settings = withPlacement({ labels: ["gpu"], factsCommand: FACTS_COMMAND });
    const missing = yield* readFacts({ settings, facts: "missing" });
    expect(missing.placement).toMatchObject({
      labels: ["gpu"],
      available: false,
      reason: EnvironmentFacts.REASON_FACTS_RUNNER_MISSING,
    });
    const died = yield* readFacts({ settings, facts: () => Effect.die("spawn crashed") });
    expect(died.placement).toMatchObject({
      labels: [],
      available: false,
      reason: EnvironmentFacts.REASON_FACTS_UNREAD,
      slotsFree: 2,
    });
  }),
);

it.effect(
  "a factsCommand this OS cannot run is not available with the problem; it never runs",
  () =>
    Effect.gen(function* () {
      const { placement } = yield* readFacts({
        settings: withPlacement({ labels: ["gpu"], factsCommand: "C:\\tools\\facts.exe" }),
      }).pipe(Effect.provideService(HostProcess.Platform, "linux"));
      expect(placement).toMatchObject({ labels: [], available: false, slotsFree: 2 });
      expect(placement?.reason).toMatch(
        /^This machine's placement setting is not valid on it, so it reads as not available: .*factsCommand/u,
      );
    }),
);

it.effect("a placement setting the file could not read is not available, never free", () =>
  Effect.gen(function* () {
    const { placement } = yield* readFacts({
      settings: withPlacement({ labels: ["gpu"], mode: "sometimes" }),
    });
    expect(placement).toMatchObject({ labels: [], available: false });
    expect(placement?.reason).toContain("placement setting is not valid");
  }),
);

it.effect(
  "a drained machine is not available, the drain's reason first; undrained it is again",
  () =>
    Effect.gen(function* () {
      const { placement } = yield* readFacts({
        drained: true,
        settings: withPlacement({ factsCommand: FACTS_COMMAND }),
        facts: () => Effect.succeed({ available: false, reason: "factsCommand did not answer" }),
      });
      expect(placement).toMatchObject({ available: false, slotsFree: 2 });
      expect(placement?.reason).toMatch(
        /^This machine is draining \(since [^,]+, owner\): it takes no new work until it is undrained\. factsCommand did not answer$/,
      );
      expect((yield* readFacts({})).placement).toMatchObject({ available: true });
    }),
);
