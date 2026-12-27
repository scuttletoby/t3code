import * as NodeServices from "@effect/platform-node/NodeServices";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { describe, expect, it } from "@effect/vitest";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProvider } from "@t3tools/contracts/server";
import { DEFAULT_SERVER_SETTINGS, ServerSettings } from "@t3tools/contracts/settings";
import type { ManagedServerProvider } from "@t3tools/provider-core/server/snapshot";
import { makeUnavailableUsageLimits } from "@t3tools/provider-core/server/usageLimits";
import * as TestProviderHost from "@t3tools/provider-testing/TestProviderHost";
import * as Deferred from "effect/Deferred";
import type * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Path from "effect/Path";
import * as Ref from "effect/Ref";
import * as References from "effect/References";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";
import * as ChildProcess from "effect/process/ChildProcess";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";

import * as BackgroundPolicy from "../../background/BackgroundPolicy.ts";
import {
  accountDigest,
  type LimitsPolicy,
  makeAntigravityLimits,
  makeCliRun,
  overlay,
  type RunContext,
  type RunResult,
  SIGN_IN_FILE,
  STOPPED_MARKER,
} from "./antigravityLimits.ts";
import { retireAntigravityRuntimeTempDirs } from "../../provider/acp/AntigravitySessionFiles.ts";
import { buildAntigravityAcpSpawnInput } from "../../provider/antigravityAuthSupport.ts";
import { usageReport } from "./usageReport.fixture.ts";
import { MESSAGES, parseUsageReport, type UsageOutcome } from "./usageReport.ts";

const provider: ServerProvider = {
  driver: ProviderDriverKind.make("antigravity"),
  instanceId: ProviderInstanceId.make("antigravity"),
  enabled: true,
  installed: true,
  version: "1.5.18",
  status: "ready",
  checkedAt: "2026-11-27T00:00:00.000Z",
  auth: { status: "authenticated", type: "oauth-personal" },
  models: [],
  skills: [],
  slashCommands: [],
};
const reading = parseUsageReport(usageReport());
// The fake CLI is a shell script.
const IS_WINDOWS = HostProcess.Platform.defaultValue() === "win32";
// The fake CLI is a shell script: its spawn keeps the host PATH. Read once, outside Effect code.
const HOST_PATH = process.env.PATH;
const failed = (message: string, stop?: boolean): UsageOutcome =>
  stop ? { _tag: "failed", message, stop } : { _tag: "failed", message };
const TEN_MINUTES = 10 * 60_000;
const decodeServerSettings = Schema.decodeSync(ServerSettings);
const settingsWith = (input: Record<string, unknown>) => decodeServerSettings(input as never);

const fixture = Effect.fn("AntigravityLimitsTest.fixture")(function* (
  outcomes: ReadonlyArray<UsageOutcome | "crash">,
  options: {
    readonly snapshot?: Partial<ServerProvider>;
    readonly gate?: Deferred.Deferred<void>;
    readonly enabled?: boolean;
    readonly backgroundIntervalMs?: number | null;
  } = {},
) {
  // The account in the instance's sign-in file (a stand-in digest); a run reads it at its start.
  const account = yield* Ref.make<string | undefined>("account-a");
  const snapshot = yield* Ref.make<ServerProvider>({ ...provider, ...options.snapshot });
  const enabled = yield* Ref.make(options.enabled ?? true);
  const backgroundIntervalMs = yield* Ref.make<number | null>(
    options.backgroundIntervalMs === undefined ? TEN_MINUTES : options.backgroundIntervalMs,
  );
  const baseUsageRefreshes: Array<boolean> = [];
  const base: ManagedServerProvider = {
    resolveMaintenance: () => Effect.die("unused"),
    getSnapshot: Ref.get(snapshot),
    refresh: Ref.get(snapshot),
    refreshUsage: (refresh) =>
      Effect.sync(() => {
        baseUsageRefreshes.push(refresh?.fresh ?? false);
      }),
    streamChanges: Stream.never,
    applyUsageLimits: () => Effect.void,
  };
  const contexts: Array<RunContext> = [];
  const run = (context: RunContext) =>
    Effect.gen(function* () {
      const outcome = outcomes[Math.min(contexts.length, outcomes.length - 1)]!;
      contexts.push(context);
      const digest = yield* Ref.get(account);
      if (options.gate) yield* Deferred.await(options.gate);
      if (outcome === "crash") return yield* Effect.die("crashed");
      return digest === undefined
        ? { outcome }
        : { outcome, account: { signIn: "sign-in-file", digest } };
    });
  const policy: LimitsPolicy = {
    enabled: Ref.get(enabled),
    backgroundIntervalMs: Ref.get(backgroundIntervalMs),
  };
  const limits = yield* makeAntigravityLimits({
    base,
    run,
    accountIn: () => Ref.get(account),
    policy,
  });
  return {
    limits,
    runs: () => contexts.length,
    contexts,
    /** One entry per call of upstream's own refresh: whether it was a user's (`fresh`). */
    baseUsageRefreshes,
    setSnapshot: (patch: Partial<ServerProvider>) =>
      Ref.update(snapshot, (current) => ({ ...current, ...patch })),
    setEnabled: (next: boolean) => Ref.set(enabled, next),
    setBackgroundIntervalMs: (next: number | null) => Ref.set(backgroundIntervalMs, next),
    setAccount: (next: string | undefined) => Ref.set(account, next),
  };
});

/** Moves the test clock and lets the woken fibers finish. */
const advance = (duration: Duration.Input) =>
  TestClock.adjust(duration).pipe(Effect.andThen(Effect.yieldNow), Effect.andThen(Effect.yieldNow));

describe("Antigravity limits from /usage", () => {
  it.effect("asks at most every 10 minutes and stamps the reading onto every snapshot", () =>
    Effect.gen(function* () {
      const { limits, runs } = yield* fixture([reading]);
      expect((yield* limits.getSnapshot).usageLimits).toBeUndefined();
      yield* advance("1 minute");
      expect(runs()).toBe(1);
      const first = (yield* limits.getSnapshot).usageLimits;
      expect(first?.windows.map((window) => window.id).toSorted()).toEqual([
        "3p-weekly",
        "gemini-5h",
        "gemini-weekly",
      ]);
      expect(first?.unavailable).toBeUndefined();
      yield* advance("9 minutes");
      expect(runs()).toBe(1);
      yield* advance("1 minute");
      expect(runs()).toBe(2);
    }).pipe(Effect.scoped),
  );

  it.effect("passes the version the base snapshot reports, or none for the probe's unknown", () =>
    Effect.gen(function* () {
      const { contexts, setSnapshot } = yield* fixture([reading], {
        snapshot: { version: "unknown" },
      });
      yield* advance("1 minute");
      yield* setSnapshot({ version: "1.5.20" });
      yield* advance("10 minutes");
      expect(contexts).toEqual([{ version: undefined }, { version: "1.5.20" }]);
    }).pipe(Effect.scoped),
  );

  it.effect("asks on a refresh, such as opening the Usage tab, a minute after the last run", () =>
    Effect.gen(function* () {
      const { limits, runs } = yield* fixture([reading]);
      yield* advance("1 minute");
      expect(runs()).toBe(1);
      yield* advance("30 seconds");
      yield* limits.refresh;
      yield* Effect.yieldNow;
      expect(runs()).toBe(1);
      yield* advance("30 seconds");
      yield* limits.refresh;
      yield* advance("0 millis");
      expect(runs()).toBe(2);
    }).pipe(Effect.scoped),
  );

  it.effect("refreshUsage after a usage-limit turn asks again a minute after the last run", () =>
    Effect.gen(function* () {
      const { limits, runs, baseUsageRefreshes } = yield* fixture([reading]);
      yield* advance("1 minute");
      expect(runs()).toBe(1);
      yield* limits.refreshUsage!();
      expect(runs()).toBe(1);
      yield* advance("1 minute");
      yield* limits.refreshUsage!({ fresh: true });
      expect(runs()).toBe(2);
      // Upstream's own refresh still runs first, and hears when a user asked.
      expect(baseUsageRefreshes).toEqual([false, true]);
    }).pipe(Effect.scoped),
  );

  it.effect("tells the headless refresher to leave the instance to its own timer", () =>
    Effect.gen(function* () {
      const { limits } = yield* fixture([reading]);
      expect(yield* limits.checksOnInterval!).toBe(false);
    }).pipe(Effect.scoped),
  );

  it.effect("never starts a second run while one is going", () =>
    Effect.gen(function* () {
      const gate = yield* Deferred.make<void>();
      const { limits, runs } = yield* fixture([reading], { gate });
      yield* advance("1 minute");
      expect(runs()).toBe(1);
      // Ticks and refreshes during the run leave it be; refreshUsage waits for it.
      yield* advance("12 minutes");
      yield* limits.refresh;
      const waiting = yield* Effect.forkChild(limits.refreshUsage!());
      yield* advance("1 minute");
      expect(runs()).toBe(1);
      yield* Deferred.succeed(gate, undefined);
      yield* Fiber.join(waiting);
      // refreshUsage ran only after the first run ended.
      expect(runs()).toBe(2);
      expect((yield* limits.getSnapshot).usageLimits?.windows).toHaveLength(3);
    }).pipe(Effect.scoped),
  );

  it.effect("keeps the last reading and its time after a failure, and adds the reason", () =>
    Effect.gen(function* () {
      const { limits } = yield* fixture([reading, failed(MESSAGES.timedOut)]);
      yield* advance("1 minute");
      const good = (yield* limits.getSnapshot).usageLimits;
      yield* advance("10 minutes");
      const kept = (yield* limits.getSnapshot).usageLimits;
      expect(kept?.checkedAt).toBe(good?.checkedAt);
      expect(kept?.windows).toEqual(good?.windows);
      expect(kept?.unavailable).toEqual({ reason: "probeFailed", message: MESSAGES.timedOut });
    }).pipe(Effect.scoped),
  );

  it.effect("shows only the reason, with no window, when no reading came yet", () =>
    Effect.gen(function* () {
      const { limits } = yield* fixture([failed(MESSAGES.unreadable)]);
      yield* advance("1 minute");
      const limitsNow = (yield* limits.getSnapshot).usageLimits;
      expect(limitsNow?.windows).toEqual([]);
      expect(limitsNow?.unavailable).toEqual({
        reason: "probeFailed",
        message: MESSAGES.unreadable,
      });
    }).pipe(Effect.scoped),
  );

  it.effect("the first reading replaces a stored reason, from a cached snapshot or a run", () =>
    Effect.gen(function* () {
      // As after a restart: the cached snapshot still says the limits were unavailable.
      const stored = makeUnavailableUsageLimits({
        checkedAt: provider.checkedAt,
        reason: "probeFailed",
        message: MESSAGES.unreadable,
      });
      const { limits } = yield* fixture([failed(MESSAGES.notStarted), reading], {
        snapshot: { usageLimits: stored },
      });
      expect((yield* limits.getSnapshot).usageLimits).toEqual(stored);
      yield* advance("1 minute");
      // A failed run still shows limits as unavailable, so pacing keeps holding starts.
      expect((yield* limits.getSnapshot).usageLimits?.unavailable).toEqual({
        reason: "probeFailed",
        message: MESSAGES.notStarted,
      });
      yield* advance("10 minutes");
      const replaced = (yield* limits.getSnapshot).usageLimits;
      expect(replaced?.unavailable).toBeUndefined();
      expect(replaced?.windows).toHaveLength(3);
    }).pipe(Effect.scoped),
  );

  it.effect("a crashed run does not end the timer", () =>
    Effect.gen(function* () {
      const { limits, runs } = yield* fixture(["crash", reading]);
      yield* advance("1 minute");
      expect(runs()).toBe(1);
      yield* advance("10 minutes");
      expect(runs()).toBe(2);
      expect((yield* limits.getSnapshot).usageLimits?.windows).toHaveLength(3);
    }).pipe(Effect.scoped),
  );

  it.effect("stops once a CLI answers /usage with a model turn, until its version changes", () =>
    Effect.gen(function* () {
      const { limits, runs, setSnapshot } = yield* fixture([
        failed(MESSAGES.spentTurn, true),
        reading,
      ]);
      yield* advance("1 minute");
      yield* advance("30 minutes");
      yield* limits.refreshUsage!();
      yield* limits.refresh;
      yield* advance("1 minute");
      expect(runs()).toBe(1);
      expect((yield* limits.getSnapshot).usageLimits?.unavailable?.message).toBe(
        MESSAGES.spentTurn,
      );
      // An updated CLI may answer without a turn: ask it once more.
      yield* setSnapshot({ version: "1.5.19" });
      yield* advance("1 minute");
      expect(runs()).toBe(2);
      expect((yield* limits.getSnapshot).usageLimits?.unavailable).toBeUndefined();
    }).pipe(Effect.scoped),
  );

  it.effect("leaves a signed-out or disabled instance alone", () =>
    Effect.gen(function* () {
      for (const snapshot of [
        { auth: { status: "unauthenticated" as const } },
        { enabled: false },
      ]) {
        const { limits, runs } = yield* fixture([reading], { snapshot });
        yield* advance("11 minutes");
        yield* limits.refreshUsage!();
        expect(runs()).toBe(0);
        expect((yield* limits.getSnapshot).usageLimits).toBeUndefined();
      }
    }).pipe(Effect.scoped),
  );

  it.effect("forgets a reading on sign-out and reads again soon after the next sign-in", () =>
    Effect.gen(function* () {
      const { limits, runs, setSnapshot } = yield* fixture([reading]);
      yield* advance("1 minute");
      expect(runs()).toBe(1);
      yield* setSnapshot({ auth: { status: "unauthenticated" } });
      yield* advance("1 minute");
      // Signed in to another account: the old account's numbers are not shown meanwhile.
      yield* setSnapshot({ auth: { status: "authenticated", type: "oauth-personal" } });
      expect((yield* limits.getSnapshot).usageLimits).toBeUndefined();
      yield* advance("1 minute");
      expect(runs()).toBe(2);
      expect((yield* limits.getSnapshot).usageLimits?.windows).toHaveLength(3);
    }).pipe(Effect.scoped),
  );

  it.effect(
    "runs nothing while the setting is off, and drops a reading when it is switched off",
    () =>
      Effect.gen(function* () {
        const off = yield* fixture([reading], { enabled: false });
        yield* advance("11 minutes");
        yield* off.limits.refresh;
        yield* off.limits.refreshUsage!();
        yield* advance("1 minute");
        expect(off.runs()).toBe(0);
        expect((yield* off.limits.getSnapshot).usageLimits).toBeUndefined();

        const on = yield* fixture([reading]);
        yield* advance("1 minute");
        expect((yield* on.limits.getSnapshot).usageLimits?.windows).toHaveLength(3);
        yield* on.setEnabled(false);
        // Hidden on the next read, not a minute later at the tick.
        expect((yield* on.limits.getSnapshot).usageLimits).toBeUndefined();
        yield* advance("1 minute");
        expect((yield* on.limits.getSnapshot).usageLimits).toBeUndefined();
        yield* advance("20 minutes");
        expect(on.runs()).toBe(1);
      }).pipe(Effect.scoped),
  );

  it.effect("runs no scheduled check while background usage reads may not run", () =>
    Effect.gen(function* () {
      // null: headlessUsageRefreshInterval 0, or a locked, low-power or battery host.
      const { limits, runs, setBackgroundIntervalMs } = yield* fixture([reading], {
        backgroundIntervalMs: null,
      });
      yield* advance("31 minutes");
      expect(runs()).toBe(0);
      // Someone opening the Usage tab still gets a reading.
      yield* limits.refresh;
      yield* advance("0 millis");
      expect(runs()).toBe(1);
      yield* setBackgroundIntervalMs(30 * 60_000);
      yield* advance("20 minutes");
      expect(runs()).toBe(1);
      // A longer headless interval spaces the checks out the same way.
      yield* advance("10 minutes");
      expect(runs()).toBe(2);
    }).pipe(Effect.scoped),
  );

  it.effect("reads an instance whose sign-in is not checked yet, as after a restart", () =>
    Effect.gen(function* () {
      // The probe reports "unknown" until a chat starts; the registry shows the saved account.
      const { limits, runs } = yield* fixture([reading], {
        snapshot: { auth: { status: "unknown", type: "oauth-personal" } },
      });
      yield* advance("1 minute");
      expect(runs()).toBe(1);
      expect((yield* limits.getSnapshot).usageLimits?.windows).toHaveLength(3);
      yield* advance("10 minutes");
      expect(runs()).toBe(2);
      expect((yield* limits.getSnapshot).usageLimits?.windows).toHaveLength(3);
    }).pipe(Effect.scoped),
  );

  it.effect("hides a reading once the instance signs in to another account, and reads it", () =>
    Effect.gen(function* () {
      const { limits, runs, setAccount } = yield* fixture([reading, failed(MESSAGES.timedOut)]);
      yield* advance("1 minute");
      expect((yield* limits.getSnapshot).usageLimits?.windows).toHaveLength(3);
      // A sign-in over the old one: no sign-out between, so only the file tells.
      yield* setAccount("account-b");
      expect((yield* limits.getSnapshot).usageLimits).toBeUndefined();
      yield* advance("1 minute");
      expect(runs()).toBe(2);
      // The new account's first run failed: its reason, never the old account's windows.
      expect((yield* limits.getSnapshot).usageLimits).toMatchObject({
        windows: [],
        unavailable: { message: MESSAGES.timedOut },
      });
    }).pipe(Effect.scoped),
  );

  it.effect("does not show what a run read for an account signed out while it ran", () =>
    Effect.gen(function* () {
      const gate = yield* Deferred.make<void>();
      const { limits, runs, setAccount } = yield* fixture([reading], { gate });
      yield* advance("1 minute");
      expect(runs()).toBe(1);
      yield* setAccount("account-b");
      yield* Deferred.succeed(gate, undefined);
      yield* Effect.yieldNow;
      expect((yield* limits.getSnapshot).usageLimits).toBeUndefined();
      yield* advance("1 minute");
      expect(runs()).toBe(2);
      expect((yield* limits.getSnapshot).usageLimits?.windows).toHaveLength(3);
    }).pipe(Effect.scoped),
  );

  it.effect("publishes a fresh snapshot when a run finishes", () =>
    Effect.gen(function* () {
      const { limits } = yield* fixture([reading]);
      const next = yield* Effect.forkChild(Stream.runHead(limits.streamChanges));
      yield* Effect.yieldNow;
      yield* advance("1 minute");
      const published = yield* Fiber.join(next);
      expect(published._tag === "Some" && published.value.usageLimits?.windows).toHaveLength(3);
    }).pipe(Effect.scoped),
  );
});

/** A fake background policy whose host may or may not do background work. */
const backgroundPolicy = (hostMayWork: boolean) =>
  Layer.succeed(
    BackgroundPolicy.BackgroundPolicy,
    BackgroundPolicy.BackgroundPolicy.of({
      reportClientActivity: () => Effect.void,
      removeRpcClient: () => Effect.void,
      snapshot: Effect.die("unused"),
      shouldRunScopeWork: () => Effect.succeed(false),
      shouldRunOpportunisticWork: Effect.succeed(false),
      shouldRunHostWork: Effect.succeed(hostMayWork),
    }),
  );

describe("Antigravity limits overlay", () => {
  /** Counts the runs the overlay starts; each ends at prepareSpawn. */
  const startedRuns = Effect.fn("AntigravityLimitsTest.startedRuns")(function* () {
    const { limits } = yield* fixture([reading]);
    let started = 0;
    const prepare = () =>
      Effect.suspend(() => {
        started++;
        return Effect.die("not spawned in this test");
      });
    const wrapped = yield* overlay(limits, { authMethod: "oauth-personal" }, prepare, {});
    // Ten ticks: the first may run, the next ones are inside the 10-minute gap.
    yield* advance("10 minutes");
    expect(wrapped.snapshot).toBeDefined();
    return started;
  });
  const withAccess = (usageAccess: "allowed" | "denied", input: Record<string, unknown> = {}) =>
    settingsWith({
      ...input,
      providerInstances: { antigravity: { driver: "antigravity", usageAccess } },
    });
  const hostWith = (settings: ServerSettings) =>
    TestProviderHost.layer({ settings }).pipe(Layer.provide(NodeServices.layer));

  it.effect("wraps only Google account instances", () =>
    Effect.gen(function* () {
      const { limits } = yield* fixture([reading]);
      const prepare = () => Effect.die("never spawned");
      for (const authMethod of ["gemini-api-key", "agent-platform"] as const) {
        expect(yield* overlay(limits, { authMethod }, prepare, {})).toEqual({});
      }
      expect(
        (yield* overlay(limits, { authMethod: "oauth-business" }, prepare, {})).snapshot,
      ).toBeDefined();
    }).pipe(
      Effect.scoped,
      Effect.provide(Layer.mergeAll(NodeServices.layer, hostWith(DEFAULT_SERVER_SETTINGS))),
    ),
  );

  it.effect("checks on its timer under the default settings once usage access is allowed", () =>
    startedRuns().pipe(
      Effect.map((started) => expect(started).toBe(1)),
      Effect.scoped,
      Effect.provide(
        Layer.mergeAll(NodeServices.layer, hostWith(withAccess("allowed")), backgroundPolicy(true)),
      ),
    ),
  );

  it.effect.each([
    {
      name: "antigravityUsageLimits is false",
      settings: withAccess("allowed", { antigravityUsageLimits: false }),
      hostMayWork: true,
    },
    {
      name: "headlessUsageRefreshInterval is 0",
      settings: withAccess("allowed", { headlessUsageRefreshInterval: 0 }),
      hostMayWork: true,
    },
    {
      name: "the host is locked, on battery or in low power",
      settings: withAccess("allowed"),
      hostMayWork: false,
    },
    {
      name: "the user has not been asked for usage access",
      settings: DEFAULT_SERVER_SETTINGS,
      hostMayWork: true,
    },
    {
      name: "the user denied usage access",
      settings: withAccess("denied"),
      hostMayWork: true,
    },
  ])("runs no scheduled check while $name", ({ settings, hostMayWork }) =>
    startedRuns().pipe(
      Effect.map((started) => expect(started).toBe(0)),
      Effect.scoped,
      Effect.provide(
        Layer.mergeAll(NodeServices.layer, hostWith(settings), backgroundPolicy(hostMayWork)),
      ),
    ),
  );

  it.effect("runs no scheduled check without a background policy", () =>
    startedRuns().pipe(
      Effect.map((started) => expect(started).toBe(0)),
      Effect.scoped,
      Effect.provide(Layer.mergeAll(NodeServices.layer, hostWith(withAccess("allowed")))),
    ),
  );
});

describe("Antigravity /usage run", () => {
  /**
   * A fake CLI behind the driver's own spawn plan (buildAntigravityAcpSpawnInput): ACP flags
   * naming the instance's profile and its environment, which carries the server's HOME and no
   * temp folder of the driver's. The profile holds a sign-in.
   */
  const fakeCli = Effect.fn("AntigravityLimitsTest.fakeCli")(function* (
    script: string,
    options: {
      readonly version?: string | null;
      readonly signIn?: boolean;
    } = {},
  ) {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const directory = yield* fs.makeTempDirectoryScoped();
    const sharedTemp = path.join(directory, "shared-tmp");
    const profile = path.join(directory, "profile");
    const acp = path.join(profile, "antigravity-acp");
    const runsDirectory = path.join(acp, "usage-runs");
    const realHome = path.join(directory, "real-home");
    const globalCli = path.join(realHome, ".gemini", "antigravity-cli");
    for (const folder of [sharedTemp, acp, globalCli]) {
      yield* fs.makeDirectory(folder, { recursive: true });
    }
    // Stand-ins, never real tokens: the global CLI's sign-in and this instance's.
    yield* fs.writeFileString(path.join(globalCli, SIGN_IN_FILE), "global-account");
    if (options.signIn !== false) {
      yield* fs.writeFileString(path.join(acp, SIGN_IN_FILE), "instance-account");
    }
    const command = path.join(directory, "antigravity");
    const argsFile = path.join(directory, "args");
    const reportFile = path.join(directory, "report.json");
    const started = path.join(directory, "started");
    const go = path.join(directory, "go");
    yield* fs.writeFileString(reportFile, usageReport());
    yield* fs.writeFileString(command, `#!/bin/sh\n${script}\n`);
    yield* fs.chmod(command, 0o755);
    const prepareSpawn = (cwd: string, baseEnv: NodeJS.ProcessEnv) =>
      Effect.succeed({
        executable: { version: options.version === undefined ? "1.5.18" : options.version },
        spawn: buildAntigravityAcpSpawnInput({
          installation: { executablePath: command },
          profile: {
            platform: "linux",
            geminiHome: profile,
            acpDirectory: acp,
            tokenPath: path.join(acp, "acp_token.json"),
            browserCommand: "true",
          },
          cwd,
          baseEnv: {
            ...baseEnv,
            PATH: HOST_PATH,
            ARGS: argsFile,
            REPORT: reportFile,
            STARTED: started,
            GO: go,
          },
        }),
      });
    const calls = fs
      .exists(argsFile)
      .pipe(
        Effect.flatMap((exists) => (exists ? fs.readFileString(argsFile) : Effect.succeed(""))),
      );
    const listed = (folder: string) =>
      fs.readDirectory(folder).pipe(Effect.orElseSucceed((): Array<string> => []));
    /** What the runs left behind, in the profile's run folder and in a shared temp. */
    const leftovers = Effect.all([listed(runsDirectory), listed(sharedTemp)]);
    const markerWritten = fs.exists(path.join(profile, STOPPED_MARKER));
    const serverEnvironment = {
      HOME: realHome,
      USERPROFILE: realHome,
      XDG_CONFIG_HOME: path.join(realHome, ".config"),
    };
    return {
      prepareSpawn,
      command,
      started,
      go,
      calls,
      leftovers,
      markerWritten,
      runsDirectory,
      sharedTemp,
      profile,
      acp,
      realHome,
      globalCli,
      serverEnvironment,
    };
  });
  /** Runs `effect` and returns the reason tags it logged, with every logged text. */
  const withLogs = <A, E, R>(effect: Effect.Effect<A, E, R>) =>
    Effect.gen(function* () {
      const logs: Array<{ readonly message: unknown; readonly reason: unknown }> = [];
      const logger = Logger.make(({ fiber, message }) => {
        logs.push({ message, reason: fiber.getRef(References.CurrentLogAnnotations).reason });
      });
      const value = yield* effect.pipe(
        Effect.provide(Logger.layer([logger], { mergeWithExisting: false })),
      );
      return { value, logs };
    });
  const personal = { authMethod: "oauth-personal" } as const;
  const business = { authMethod: "oauth-business" } as const;
  const known = { version: undefined };
  const outcomeOf = <E, R>(run: Effect.Effect<RunResult, E, R>) =>
    Effect.map(run, (result) => result.outcome);

  it.effect.skipIf(IS_WINDOWS)(
    "runs /usage in print mode inside its own folder in the profile and reads the report",
    () =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        const { prepareSpawn, calls, runsDirectory } = yield* fakeCli(
          'printf "%s\\n" "$(pwd -P)" "$@" > "$ARGS"; cat "$REPORT"',
        );
        const result = yield* makeCliRun(prepareSpawn, {}, personal, known);
        expect(result).toEqual({
          outcome: reading,
          account: {
            signIn: expect.stringContaining(SIGN_IN_FILE),
            digest: accountDigest("instance-account"),
          },
        });
        const [cwd, ...args] = (yield* calls).trim().split("\n");
        expect(path.dirname(cwd!)).toBe(yield* fs.realPath(runsDirectory));
        expect(args).toEqual(["-p", "/usage", "--output-format", "json", "--print-timeout", "25s"]);
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)(
    "runs a T3-installed and a pinned (binaryPath) CLI on a server with no TMPDIR",
    () =>
      Effect.gen(function* () {
        // T3's own install records its version; a pinned CLI has none and uses the handshake's.
        for (const [version, context] of [
          ["1.5.18", known],
          [null, { version: "1.5.18" }],
        ] as const) {
          const { prepareSpawn, calls, serverEnvironment } = yield* fakeCli(
            'echo called > "$ARGS"; cat "$REPORT"',
            { version },
          );
          expect("TMPDIR" in serverEnvironment).toBe(false);
          expect(
            yield* outcomeOf(makeCliRun(prepareSpawn, serverEnvironment, personal, context)),
          ).toEqual(reading);
          expect(yield* calls).toBe("called\n");
        }
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)(
    "reads this instance's sign-in from a throwaway home, never the real home or its own file",
    () =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        // Print mode reads $HOME/.gemini/antigravity-cli and writes there (a refreshed token,
        // its config). The script answers only for this instance's sign-in, as the real CLI
        // would answer for whichever account it finds.
        const { prepareSpawn, calls, runsDirectory, acp, realHome, globalCli, serverEnvironment } =
          yield* fakeCli(
            [
              'token="$HOME/.gemini/antigravity-cli/antigravity-oauth-token"',
              'printf "%s\\n" "$HOME" "${GEMINI_HOME-unset}" "${XDG_CONFIG_HOME-unset}" \\',
              '  "${SSH_CONNECTION-unset}" "$(ls -l "$token" | cut -c1-10)" > "$ARGS"',
              'if [ "$(cat "$token")" != instance-account ]; then echo "Authentication required" >&2; exit 1; fi',
              'echo refreshed > "$token"; mkdir -p "$HOME/.gemini/config"',
              'cat "$REPORT"',
            ].join("\n"),
          );
        // A runs folder left with a wider mode (an older build, a hand-made one).
        yield* fs.makeDirectory(runsDirectory);
        yield* fs.chmod(runsDirectory, 0o755);
        const outcome = yield* outcomeOf(
          makeCliRun(prepareSpawn, serverEnvironment, personal, known),
        );
        expect(outcome).toEqual(reading);
        expect((yield* fs.stat(runsDirectory)).mode & 0o777).toBe(0o700);
        const [home, geminiHome, xdgConfig, ssh, copyMode] = (yield* calls).trim().split("\n");
        expect(path.dirname(home!)).toBe(runsDirectory);
        expect(geminiHome).toBe("unset");
        expect(xdgConfig).toBe("unset");
        // The 1.5 CLI reads the shared OS keyring first unless it believes it runs over SSH.
        expect(ssh).not.toBe("unset");
        // The copy is private to the server's user.
        expect(copyMode).toBe("-rw-------");
        // The instance's own file and the real home are as they were.
        expect(yield* fs.readFileString(path.join(acp, SIGN_IN_FILE))).toBe("instance-account");
        expect((yield* fs.readDirectory(acp)).toSorted()).toEqual([SIGN_IN_FILE, "usage-runs"]);
        expect(yield* fs.readDirectory(runsDirectory)).toEqual([]);
        expect(yield* fs.readFileString(path.join(globalCli, SIGN_IN_FILE))).toBe("global-account");
        expect((yield* fs.readDirectory(realHome, { recursive: true })).toSorted()).toEqual([
          ".gemini",
          path.join(".gemini", "antigravity-cli"),
          path.join(".gemini", "antigravity-cli", SIGN_IN_FILE),
        ]);
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)(
    "gives the CLI its own temp, never an inherited one, and drops case aliases",
    () =>
      Effect.gen(function* () {
        const path = yield* Path.Path;
        const { prepareSpawn, calls, leftovers, runsDirectory, sharedTemp, realHome } =
          yield* fakeCli(
            [
              'printf "%s\\n" "$HOME" "$TMPDIR" "$TEMP" "$TMP" "${Gemini_Home-unset}" \\',
              '  "${Xdg_Config_Home-unset}" "${UserProfile-unset}" "${Tmp_Dir-unset}" > "$ARGS"',
              'touch "$TMPDIR/cli-temp-file"; cat "$REPORT"',
            ].join("\n"),
          );
        // A shared temp the server inherited (Git Bash, MSYS), and Windows aliases, whose names
        // are case-insensitive there: they would reach the CLI as HOME and co.
        const serverEnvironment = {
          TMPDIR: sharedTemp,
          Temp: sharedTemp,
          TMP: sharedTemp,
          UserProfile: realHome,
          Gemini_Home: realHome,
          Xdg_Config_Home: realHome,
        };
        const outcome = yield* outcomeOf(
          makeCliRun(prepareSpawn, serverEnvironment, personal, known),
        );
        expect(outcome).toEqual(reading);
        const [home, tmpdir, temp, tmp, ...aliases] = (yield* calls).trim().split("\n");
        expect(path.dirname(home!)).toBe(runsDirectory);
        expect([tmpdir, temp, tmp]).toEqual([home, home, home]);
        expect(aliases).toEqual(["unset", "unset", "unset", "unset"]);
        expect(yield* leftovers).toEqual([[], []]);
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.live.skipIf(IS_WINDOWS)(
    "removes the run folder and the sign-in copy after a run, a timeout and a crash",
    () =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        const done = yield* fakeCli('cat "$REPORT"');
        // A home a crashed run left long ago, and one a run still going made just now.
        for (const name of ["usage-home-crashed", "usage-home-running"]) {
          const cli = path.join(done.runsDirectory, name, ".gemini", "antigravity-cli");
          yield* fs.makeDirectory(cli, { recursive: true });
          yield* fs.writeFileString(path.join(cli, SIGN_IN_FILE), "instance-account");
        }
        const longAgo = 1_767_225_600; // 2026-01-01, in seconds
        yield* fs.utimes(path.join(done.runsDirectory, "usage-home-crashed"), longAgo, longAgo);
        expect(yield* outcomeOf(makeCliRun(done.prepareSpawn, {}, personal, known))).toEqual(
          reading,
        );
        expect(yield* done.leftovers).toEqual([["usage-home-running"], []]);
        const slow = yield* fakeCli("exec sleep 30");
        expect(
          yield* outcomeOf(makeCliRun(slow.prepareSpawn, {}, personal, known, "300 millis")),
        ).toEqual({ _tag: "failed", message: MESSAGES.timedOut });
        expect(yield* slow.leftovers).toEqual([[], []]);
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.live.skipIf(IS_WINDOWS)("a driver start during a run leaves the run's home alone", () =>
    Effect.gen(function* () {
      const fs = yield* FileSystem.FileSystem;
      const path = yield* Path.Path;
      // The CLI writes its refreshed sign-in into its home late in the run. Two pipes hold it
      // between its start and that write.
      const { prepareSpawn, started, go, acp, leftovers } = yield* fakeCli(
        [
          'echo started > "$STARTED"',
          'read -r _ < "$GO"',
          'echo refreshed > "$HOME/.gemini/antigravity-cli/antigravity-oauth-token" || exit 1',
          'cat "$REPORT"',
        ].join("\n"),
      );
      const spawner = yield* ChildProcessSpawner.ChildProcessSpawner;
      expect(yield* spawner.exitCode(ChildProcess.make("mkfifo", [started, go]))).toBe(0);
      const run = yield* Effect.forkChild(outcomeOf(makeCliRun(prepareSpawn, {}, personal, known)));
      expect(yield* fs.readFileString(started)).toBe("started\n");
      // What the driver does with the profile's ACP temp folder at each start.
      const removeRetired = yield* retireAntigravityRuntimeTempDirs(path.join(acp, "tmp"));
      yield* removeRetired;
      yield* fs.writeFileString(go, "go\n");
      expect(yield* Fiber.join(run)).toEqual(reading);
      expect(yield* leftovers).toEqual([[], []]);
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)("does not start a personal account's CLI without its sign-in", () =>
    Effect.gen(function* () {
      const { prepareSpawn, calls } = yield* fakeCli('echo called > "$ARGS"', { signIn: false });
      expect(yield* makeCliRun(prepareSpawn, {}, personal, known)).toEqual({
        outcome: { _tag: "failed", message: MESSAGES.noSignIn },
      });
      expect(yield* calls).toBe("");
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)(
    "runs a business account only from its own sign-in file, never the shared keyring",
    () =>
      Effect.gen(function* () {
        const withFile = yield* fakeCli('cat "$REPORT"');
        expect(yield* outcomeOf(makeCliRun(withFile.prepareSpawn, {}, business, known))).toEqual(
          reading,
        );
        // Without its own file the CLI would read the keyring entry other accounts share.
        const keyring = yield* fakeCli('echo called > "$ARGS"', { signIn: false });
        expect(yield* outcomeOf(makeCliRun(keyring.prepareSpawn, {}, business, known))).toEqual({
          _tag: "failed",
          message: MESSAGES.keyringSignIn,
        });
        expect(yield* keyring.calls).toBe("");
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)("does not start a CLI below the checked version", () =>
    Effect.gen(function* () {
      for (const version of ["1.4.2", null, "unknown"]) {
        const { prepareSpawn, calls } = yield* fakeCli('echo called > "$ARGS"', { version });
        const outcome = yield* outcomeOf(makeCliRun(prepareSpawn, {}, personal, known));
        expect(outcome).toEqual({
          _tag: "failed",
          message: version === "1.4.2" ? MESSAGES.tooOld(version) : MESSAGES.noVersion,
        });
        expect(yield* calls).toBe("");
      }
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)(
    "uses the version the ACP handshake reported for a CLI T3 did not install",
    () =>
      Effect.gen(function* () {
        const { prepareSpawn } = yield* fakeCli('cat "$REPORT"', { version: null });
        expect(
          yield* outcomeOf(makeCliRun(prepareSpawn, {}, personal, { version: "1.5.18" })),
        ).toEqual(reading);
        const old = yield* fakeCli('cat "$REPORT"', { version: null });
        expect(
          yield* outcomeOf(makeCliRun(old.prepareSpawn, {}, personal, { version: "1.5.2" })),
        ).toEqual({ _tag: "failed", message: MESSAGES.tooOld("1.5.2") });
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)(
    "keeps a CLI that spent a model turn stopped across restarts, until its version changes",
    () =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const path = yield* Path.Path;
        const spent = JSON.stringify({ status: "SUCCESS", num_turns: 1 });
        const { prepareSpawn, calls, profile } = yield* fakeCli(
          `echo called >> "$ARGS"; echo '${spent}'`,
        );
        const stopped = { _tag: "failed", message: MESSAGES.spentTurn, stop: true };
        expect(yield* outcomeOf(makeCliRun(prepareSpawn, {}, personal, known))).toEqual(stopped);
        const marker = path.join(profile, STOPPED_MARKER);
        expect(JSON.parse(yield* fs.readFileString(marker))).toEqual({ version: "1.5.18" });
        // A new instance (after a restart or a rebuild) does not start this CLI again.
        expect(yield* outcomeOf(makeCliRun(prepareSpawn, {}, personal, known))).toEqual(stopped);
        expect((yield* calls).trim().split("\n")).toHaveLength(1);
        // A garbled marker is ignored, as is one for another version.
        for (const contents of ["{garbled", JSON.stringify({ version: "1.5.17" })]) {
          yield* fs.writeFileString(marker, contents);
          yield* makeCliRun(prepareSpawn, {}, personal, known);
        }
        expect((yield* calls).trim().split("\n")).toHaveLength(3);
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)("reads a garbled report as a reason", () =>
    Effect.gen(function* () {
      const { prepareSpawn } = yield* fakeCli('echo "{garbled"');
      expect(yield* outcomeOf(makeCliRun(prepareSpawn, {}, personal, known))).toEqual({
        _tag: "failed",
        message: MESSAGES.unreadable,
      });
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect("names a failed setup as its own reason, logged as a tag, with no stop marker", () =>
    Effect.gen(function* () {
      const { markerWritten } = yield* fakeCli('echo called > "$ARGS"');
      for (const prepare of [() => Effect.die("crashed"), () => Effect.fail("no executable")]) {
        const { value, logs } = yield* withLogs(makeCliRun(prepare, {}, personal, known));
        expect(value).toEqual({ outcome: { _tag: "failed", message: MESSAGES.notPrepared } });
        expect(logs.map((log) => log.reason)).toEqual(["notPrepared"]);
      }
      expect(yield* markerWritten).toBe(false);
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)(
    "names a spawn plan with no profile as its own reason, logged as a tag, with no stop marker",
    () =>
      Effect.gen(function* () {
        const { prepareSpawn, calls, markerWritten } = yield* fakeCli('echo called > "$ARGS"');
        // Neither `--gemini-dir` nor GEMINI_HOME: the run cannot tell which sign-in is the instance's.
        const noProfile = (cwd: string, baseEnv: NodeJS.ProcessEnv) =>
          Effect.map(prepareSpawn(cwd, baseEnv), ({ executable, spawn }) => {
            const { GEMINI_HOME: _profile, ...env } = spawn.env ?? {};
            return { executable, spawn: { ...spawn, args: ["acp"], env } };
          });
        const { value, logs } = yield* withLogs(makeCliRun(noProfile, {}, personal, known));
        expect(value).toEqual({ outcome: { _tag: "failed", message: MESSAGES.noProfile } });
        expect(logs.map((log) => log.reason)).toEqual(["noProfile"]);
        expect(yield* calls).toBe("");
        expect(yield* markerWritten).toBe(false);
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)(
    "names a CLI that cannot start as its own reason, never the account, with no stop marker",
    () =>
      Effect.gen(function* () {
        const { prepareSpawn, command, leftovers, markerWritten } = yield* fakeCli('cat "$REPORT"');
        const missing = (cwd: string, baseEnv: NodeJS.ProcessEnv) =>
          Effect.map(prepareSpawn(cwd, baseEnv), ({ executable, spawn }) => ({
            executable,
            spawn: { ...spawn, command: `${command}-missing` },
          }));
        const { value, logs } = yield* withLogs(makeCliRun(missing, {}, personal, known));
        expect(value).toEqual({ outcome: { _tag: "failed", message: MESSAGES.notStarted } });
        expect(logs.map((log) => log.reason)).toEqual(["notStarted"]);
        expect(JSON.stringify(logs)).not.toContain("instance-account");
        expect(yield* leftovers).toEqual([[], []]);
        expect(yield* markerWritten).toBe(false);
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it("names an account by its email, so a refreshed access token is the same account", () => {
    const signIn = (email: string, accessToken: string) =>
      JSON.stringify({
        token: { access_token: accessToken, refresh_token: "refresh" },
        id_token_email: email,
      });
    expect(accountDigest(signIn("a@example.invalid", "one"))).toBe(
      accountDigest(signIn("a@example.invalid", "two")),
    );
    expect(accountDigest(signIn("a@example.invalid", "one"))).not.toBe(
      accountDigest(signIn("b@example.invalid", "one")),
    );
    expect(accountDigest("not json")).toBe(accountDigest("not json"));
    expect(accountDigest("not json")).not.toBe(accountDigest("other"));
  });
});
