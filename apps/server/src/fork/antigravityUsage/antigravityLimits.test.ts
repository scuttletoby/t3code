import * as NodeServices from "@effect/platform-node/NodeServices";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { describe, expect, it } from "@effect/vitest";
import {
  DEFAULT_SERVER_SETTINGS,
  ProviderDriverKind,
  ProviderInstanceId,
  ServerSettings,
  type ServerProvider,
} from "@t3tools/contracts";
import type { ManagedServerProvider } from "@t3tools/provider-core/server/snapshot";
import * as TestProviderHost from "@t3tools/provider-testing/TestProviderHost";
import * as Deferred from "effect/Deferred";
import type * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Fiber from "effect/Fiber";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as Ref from "effect/Ref";
import * as Schema from "effect/Schema";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";

import * as BackgroundPolicy from "../../background/BackgroundPolicy.ts";
import {
  type LimitsPolicy,
  makeAntigravityLimits,
  makeCliRun,
  overlay,
  type RunContext,
  SIGN_IN_FILE,
  STOPPED_MARKER,
} from "./antigravityLimits.ts";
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
  const snapshot = yield* Ref.make<ServerProvider>({ ...provider, ...options.snapshot });
  const enabled = yield* Ref.make(options.enabled ?? true);
  const backgroundIntervalMs = yield* Ref.make<number | null>(
    options.backgroundIntervalMs === undefined ? TEN_MINUTES : options.backgroundIntervalMs,
  );
  let baseUsageRefreshes = 0;
  const base: ManagedServerProvider = {
    resolveMaintenance: () => Effect.die("unused"),
    getSnapshot: Ref.get(snapshot),
    refresh: Ref.get(snapshot),
    refreshUsage: Effect.sync(() => {
      baseUsageRefreshes++;
    }),
    streamChanges: Stream.never,
    applyUsageLimits: () => Effect.void,
  };
  const contexts: Array<RunContext> = [];
  const run = (context: RunContext) =>
    Effect.gen(function* () {
      const outcome = outcomes[Math.min(contexts.length, outcomes.length - 1)]!;
      contexts.push(context);
      if (options.gate) yield* Deferred.await(options.gate);
      return outcome === "crash" ? yield* Effect.die("crashed") : outcome;
    });
  const policy: LimitsPolicy = {
    enabled: Ref.get(enabled),
    backgroundIntervalMs: Ref.get(backgroundIntervalMs),
  };
  const limits = yield* makeAntigravityLimits({ base, run, policy });
  return {
    limits,
    runs: () => contexts.length,
    contexts,
    baseUsageRefreshes: () => baseUsageRefreshes,
    setSnapshot: (patch: Partial<ServerProvider>) =>
      Ref.update(snapshot, (current) => ({ ...current, ...patch })),
    setEnabled: (next: boolean) => Ref.set(enabled, next),
    setBackgroundIntervalMs: (next: number | null) => Ref.set(backgroundIntervalMs, next),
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
      yield* limits.refreshUsage!;
      expect(runs()).toBe(1);
      yield* advance("1 minute");
      yield* limits.refreshUsage!;
      expect(runs()).toBe(2);
      // Upstream's own forced refresh still runs first.
      expect(baseUsageRefreshes()).toBe(2);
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
      const waiting = yield* Effect.forkChild(limits.refreshUsage!);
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
      yield* limits.refreshUsage!;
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
        yield* limits.refreshUsage!;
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
        yield* off.limits.refreshUsage!;
        yield* advance("1 minute");
        expect(off.runs()).toBe(0);
        expect((yield* off.limits.getSnapshot).usageLimits).toBeUndefined();

        const on = yield* fixture([reading]);
        yield* advance("1 minute");
        expect((yield* on.limits.getSnapshot).usageLimits?.windows).toHaveLength(3);
        yield* on.setEnabled(false);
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

  it.effect("checks on its timer under the default settings", () =>
    startedRuns().pipe(
      Effect.map((started) => expect(started).toBe(1)),
      Effect.scoped,
      Effect.provide(
        Layer.mergeAll(
          NodeServices.layer,
          hostWith(DEFAULT_SERVER_SETTINGS),
          backgroundPolicy(true),
        ),
      ),
    ),
  );

  it.effect.each([
    {
      name: "antigravityUsageLimits is false",
      settings: settingsWith({ antigravityUsageLimits: false }),
      hostMayWork: true,
    },
    {
      name: "headlessUsageRefreshInterval is 0",
      settings: settingsWith({ headlessUsageRefreshInterval: 0 }),
      hostMayWork: true,
    },
    {
      name: "the host is locked, on battery or in low power",
      settings: DEFAULT_SERVER_SETTINGS,
      hostMayWork: false,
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
      Effect.provide(Layer.mergeAll(NodeServices.layer, hostWith(DEFAULT_SERVER_SETTINGS))),
    ),
  );
});

describe("Antigravity /usage run", () => {
  /**
   * A fake CLI with the driver's spawn shape: ACP flags naming the instance's profile, its
   * environment (with the server's HOME) and a per-run temp folder. The profile holds a sign-in.
   */
  const fakeCli = Effect.fn("AntigravityLimitsTest.fakeCli")(function* (
    script: string,
    options: { readonly version?: string | null; readonly signIn?: boolean } = {},
  ) {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const directory = yield* fs.makeTempDirectoryScoped();
    const runTemp = path.join(directory, "run-temp");
    const profile = path.join(directory, "profile");
    const acp = path.join(profile, "antigravity-acp");
    const realHome = path.join(directory, "real-home");
    const globalCli = path.join(realHome, ".gemini", "antigravity-cli");
    for (const folder of [runTemp, acp, globalCli]) {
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
    yield* fs.writeFileString(reportFile, usageReport());
    yield* fs.writeFileString(command, `#!/bin/sh\n${script}\n`);
    yield* fs.chmod(command, 0o755);
    const prepareSpawn = (cwd: string, baseEnv: NodeJS.ProcessEnv) =>
      Effect.succeed({
        executable: { version: options.version === undefined ? "1.5.18" : options.version },
        spawn: {
          command,
          args: ["acp", "--gemini-dir", profile, "--app-data-dir", "antigravity-acp"],
          cwd,
          env: {
            ...baseEnv,
            PATH: process.env.PATH,
            GEMINI_HOME: profile,
            TMPDIR: runTemp,
            ARGS: argsFile,
            REPORT: reportFile,
          },
        },
      });
    const calls = fs
      .exists(argsFile)
      .pipe(
        Effect.flatMap((exists) => (exists ? fs.readFileString(argsFile) : Effect.succeed(""))),
      );
    const serverEnvironment = {
      HOME: realHome,
      USERPROFILE: realHome,
      XDG_CONFIG_HOME: path.join(realHome, ".config"),
    };
    return { prepareSpawn, calls, runTemp, profile, acp, realHome, globalCli, serverEnvironment };
  });
  const personal = { authMethod: "oauth-personal" } as const;
  const known = { version: undefined };

  it.effect.skipIf(IS_WINDOWS)(
    "runs /usage in print mode inside the run's temp folder and reads the report",
    () =>
      Effect.gen(function* () {
        const fs = yield* FileSystem.FileSystem;
        const { prepareSpawn, calls, runTemp } = yield* fakeCli(
          'printf "%s\\n" "$PWD" "$@" > "$ARGS"; cat "$REPORT"',
        );
        const outcome = yield* makeCliRun(prepareSpawn, {}, personal, known);
        expect(outcome).toEqual(reading);
        const [cwd, ...args] = (yield* calls).trim().split("\n");
        expect(yield* fs.realPath(cwd!)).toBe(yield* fs.realPath(runTemp));
        expect(args).toEqual(["-p", "/usage", "--output-format", "json", "--print-timeout", "25s"]);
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
        const { prepareSpawn, calls, runTemp, acp, realHome, globalCli, serverEnvironment } =
          yield* fakeCli(
            [
              'printf "%s\\n" "$HOME" "${GEMINI_HOME-unset}" "${XDG_CONFIG_HOME-unset}" > "$ARGS"',
              'token="$HOME/.gemini/antigravity-cli/antigravity-oauth-token"',
              'if [ "$(cat "$token")" != instance-account ]; then echo "Authentication required" >&2; exit 1; fi',
              'echo refreshed > "$token"; mkdir -p "$HOME/.gemini/config"',
              'cat "$REPORT"',
            ].join("\n"),
          );
        const outcome = yield* makeCliRun(prepareSpawn, serverEnvironment, personal, known);
        expect(outcome).toEqual(reading);
        const [home, geminiHome, xdgConfig] = (yield* calls).trim().split("\n");
        expect(path.dirname(home!)).toBe(runTemp);
        expect(geminiHome).toBe("unset");
        expect(xdgConfig).toBe("unset");
        // The instance's own file and the real home are as they were.
        expect(yield* fs.readFileString(path.join(acp, SIGN_IN_FILE))).toBe("instance-account");
        expect(yield* fs.readDirectory(acp)).toEqual([SIGN_IN_FILE]);
        expect(yield* fs.readFileString(path.join(globalCli, SIGN_IN_FILE))).toBe("global-account");
        expect((yield* fs.readDirectory(realHome, { recursive: true })).toSorted()).toEqual([
          ".gemini",
          path.join(".gemini", "antigravity-cli"),
          path.join(".gemini", "antigravity-cli", SIGN_IN_FILE),
        ]);
        // The copy is private to the server's user.
        const copy = yield* fs.stat(path.join(home!, ".gemini", "antigravity-cli", SIGN_IN_FILE));
        expect(copy.mode & 0o077).toBe(0);
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)("does not start a personal account's CLI without its sign-in", () =>
    Effect.gen(function* () {
      const { prepareSpawn, calls } = yield* fakeCli('echo called > "$ARGS"', { signIn: false });
      expect(yield* makeCliRun(prepareSpawn, {}, personal, known)).toEqual({
        _tag: "failed",
        message: MESSAGES.noSignIn,
      });
      expect(yield* calls).toBe("");
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)(
    "runs a business account without a file, as it may use the keyring",
    () =>
      Effect.gen(function* () {
        const { prepareSpawn } = yield* fakeCli('cat "$REPORT"', { signIn: false });
        expect(
          yield* makeCliRun(prepareSpawn, {}, { authMethod: "oauth-business" }, known),
        ).toEqual(reading);
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)("does not start a CLI below the checked version", () =>
    Effect.gen(function* () {
      for (const version of ["1.4.2", null, "unknown"]) {
        const { prepareSpawn, calls } = yield* fakeCli('echo called > "$ARGS"', { version });
        const outcome = yield* makeCliRun(prepareSpawn, {}, personal, known);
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
        expect(yield* makeCliRun(prepareSpawn, {}, personal, { version: "1.5.18" })).toEqual(
          reading,
        );
        const old = yield* fakeCli('cat "$REPORT"', { version: null });
        expect(yield* makeCliRun(old.prepareSpawn, {}, personal, { version: "1.5.2" })).toEqual({
          _tag: "failed",
          message: MESSAGES.tooOld("1.5.2"),
        });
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
        expect(yield* makeCliRun(prepareSpawn, {}, personal, known)).toEqual(stopped);
        const marker = path.join(profile, STOPPED_MARKER);
        expect(JSON.parse(yield* fs.readFileString(marker))).toEqual({ version: "1.5.18" });
        // A new instance (after a restart or a rebuild) does not start this CLI again.
        expect(yield* makeCliRun(prepareSpawn, {}, personal, known)).toEqual(stopped);
        expect((yield* calls).trim().split("\n")).toHaveLength(1);
        // A garbled marker is ignored, as is one for another version.
        for (const contents of ["{garbled", JSON.stringify({ version: "1.5.17" })]) {
          yield* fs.writeFileString(marker, contents);
          yield* makeCliRun(prepareSpawn, {}, personal, known);
        }
        expect((yield* calls).trim().split("\n")).toHaveLength(3);
      }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.live.skipIf(IS_WINDOWS)("stops a run that takes too long", () =>
    Effect.gen(function* () {
      const { prepareSpawn } = yield* fakeCli("exec sleep 30");
      const outcome = yield* makeCliRun(prepareSpawn, {}, personal, known, "300 millis");
      expect(outcome).toEqual({ _tag: "failed", message: MESSAGES.timedOut });
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect.skipIf(IS_WINDOWS)("reads a garbled report as a reason", () =>
    Effect.gen(function* () {
      const { prepareSpawn } = yield* fakeCli('echo "{garbled"');
      expect(yield* makeCliRun(prepareSpawn, {}, personal, known)).toEqual({
        _tag: "failed",
        message: MESSAGES.unreadable,
      });
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );

  it.effect("turns a crash while preparing the run into a reason", () =>
    Effect.gen(function* () {
      const prepare = () => Effect.die("crashed");
      expect(yield* makeCliRun(prepare, {}, personal, known)).toEqual({
        _tag: "failed",
        message: MESSAGES.unreadable,
      });
    }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
  );
});
