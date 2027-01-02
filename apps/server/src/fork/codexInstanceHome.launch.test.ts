import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import {
  DEFAULT_SERVER_SETTINGS,
  EnvironmentId,
  ProviderInstanceId,
  ProviderSessionId,
  ThreadId,
} from "@t3tools/contracts";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as McpProviderSessions from "@t3tools/provider-core/server/McpProviderSessions";
import * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as ProviderEventLoggers from "@t3tools/provider-core/server/ProviderEventLoggers";
import * as ProviderLatestVersions from "@t3tools/provider-core/server/ProviderLatestVersions";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { symlinksSupported } from "@t3tools/shared/testing/symlinks";
import type * as Cause from "effect/Cause";
import * as Clock from "effect/Clock";
import * as Deferred from "effect/Deferred";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as HttpClient from "effect/http/HttpClient";
import * as Layer from "effect/Layer";
import * as Logger from "effect/Logger";
import * as Path from "effect/Path";
import * as PlatformError from "effect/PlatformError";
import * as ChildProcess from "effect/process/ChildProcess";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";
import * as Queue from "effect/Queue";
import * as Sink from "effect/Sink";
import * as Stream from "effect/Stream";
import * as TestClock from "effect/testing/TestClock";

import * as ServerSecretStore from "../auth/ServerSecretStore.ts";
import * as BackgroundPolicy from "../background/BackgroundPolicy.ts";
import * as HostPowerMonitor from "../background/HostPowerMonitor.ts";
import * as ServerConfig from "../config.ts";
import * as ServerEnvironment from "../environment/ServerEnvironment.ts";
import * as CodexAdapterSupport from "../orchestration-v2/Adapters/CodexAdapterSupport.ts";
import * as PortScanner from "../preview/PortScanner.ts";
import * as CodexInstallation from "../provider/CodexInstallation.ts";
import * as CodexManagedTokenBroker from "../provider/CodexManagedTokenBroker.ts";
import { CodexDriver } from "../provider/Drivers/CodexDriver.ts";
import * as ModelManifest from "../provider/ModelManifest.ts";
import * as ProviderHostLive from "../provider/ProviderHostLive.ts";
import * as ResetCreditCoordinator from "../provider/resetCreditCoordinator.ts";
import * as ServerSettings from "../serverSettings.ts";
import * as HeadlessUsageRefresher from "../usage/HeadlessUsageRefresher.ts";

// Through the driver to the Codex launch: the home an added instance's threads really run in.

const layerDeps = ServerConfig.layerTest(process.cwd(), {
  prefix: "t3-fork-codex-launch-",
}).pipe(
  Layer.provideMerge(IdAllocator.layer),
  Layer.provideMerge(McpProviderSessions.layer),
  Layer.provideMerge(PortScanner.layerTest),
  Layer.provideMerge(
    Layer.succeed(
      CodexAdapterSupport.CodexAppServerClientFactory,
      CodexAdapterSupport.CodexAppServerClientFactory.of({
        open: () => Effect.die("Maintenance resolution must not open a Codex session"),
      }),
    ),
  ),
  Layer.provideMerge(
    Layer.succeed(
      CodexManagedTokenBroker.CodexManagedTokenBroker,
      CodexManagedTokenBroker.CodexManagedTokenBroker.of({
        endpoint: Effect.succeed("unused-private-pipe"),
        awaitIdle: Effect.void,
      }),
    ),
  ),
  Layer.provideMerge(
    Layer.succeed(ServerEnvironment.ServerEnvironmentIdentity, {
      getEnvironmentId: Effect.succeed(EnvironmentId.make("00000000-0000-4000-8000-000000000001")),
    }),
  ),
  Layer.provideMerge(
    BackgroundPolicy.layer.pipe(
      Layer.provide(Layer.effect(HostPowerMonitor.HostPowerMonitor, HostPowerMonitor.make())),
    ),
  ),
  Layer.provideMerge(ServerSettings.layerTest({ enableProviderUpdateChecks: false })),
  Layer.provideMerge(ModelManifest.layerTest),
  Layer.provideMerge(ResetCreditCoordinator.layerTest),
  Layer.provideMerge(
    Layer.succeed(
      ProviderEventLoggers.ProviderEventLoggers,
      ProviderEventLoggers.NoOpProviderEventLoggers,
    ),
  ),
  Layer.provideMerge(ProviderLatestVersions.layer),
  Layer.provideMerge(
    Layer.succeed(
      HttpClient.HttpClient,
      HttpClient.make(() => Effect.die("Disabled Codex must not make an HTTP request")),
    ),
  ),
  Layer.provideMerge(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer)),
);
const layerTest = ProviderHostLive.layer.pipe(
  Layer.provideMerge(
    CodexInstallation.CodexInstallation.layer.pipe(
      Layer.provide(Layer.succeed(HostProcess.Environment, {})),
    ),
  ),
  Layer.provideMerge(ServerSecretStore.layer),
  Layer.provideMerge(layerDeps),
);

type Launch = Parameters<CodexAdapterSupport.CodexAppServerClientFactoryShape["open"]>[0];

const noSpawn = ChildProcessSpawner.make(() => Effect.die("A disabled Codex must not spawn"));

/** A signed-in Codex app-server whose limits read answers or fails, counting those reads. */
const signedInCodex = (codexHome: string) => {
  const state = { reads: 0, failing: false, usedPercent: 40 };
  const answer = (method: string): unknown => {
    switch (method) {
      case "initialize":
        return { codexHome, platformFamily: "unix", platformOs: "linux", userAgent: "codex/test" };
      case "account/read":
        return {
          account: { type: "chatgpt", email: "someone@example.com", planType: "plus" },
          requiresOpenaiAuth: true,
        };
      case "config/read":
        return { config: {}, origins: {} };
      case "model/list":
      case "skills/list":
        return { data: [] };
      case "account/rateLimits/read":
        return {
          rateLimits: {
            primary: { usedPercent: state.usedPercent, windowDurationMins: 300, resetsAt: null },
            secondary: { usedPercent: 20, windowDurationMins: 10_080, resetsAt: null },
          },
        };
      default:
        return {};
    }
  };
  const spawner = ChildProcessSpawner.make((command) =>
    Effect.gen(function* () {
      const output = yield* Queue.unbounded<Uint8Array, Cause.Done>();
      const exited = yield* Deferred.make<ChildProcessSpawner.ExitCode>();
      const close = Deferred.succeed(exited, ChildProcessSpawner.ExitCode(0)).pipe(
        Effect.andThen(Queue.end(output)),
        Effect.asVoid,
      );
      yield* Effect.addFinalizer(() => close);
      // `codex --version` and the process lookups around the app-server answer nothing.
      if (!ChildProcess.isStandardCommand(command) || !command.args.includes("app-server")) {
        yield* close;
      }
      return ChildProcessSpawner.makeHandle({
        pid: ChildProcessSpawner.ProcessId(900_001),
        exitCode: Deferred.await(exited),
        exitStatus: Effect.map(Deferred.await(exited), (code) => ({ _tag: "Exited", code })),
        isRunning: Effect.map(Deferred.isDone(exited), (done) => !done),
        kill: () => close,
        unref: Effect.succeed(Effect.void),
        stdin: Sink.forEach((chunk: string | Uint8Array) =>
          Effect.forEach(
            (typeof chunk === "string" ? chunk : new TextDecoder().decode(chunk))
              .split("\n")
              .filter(Boolean),
            (line) => {
              const { id, method } = JSON.parse(line) as { id?: number; method: string };
              if (id === undefined) return Effect.void;
              const limits = method === "account/rateLimits/read";
              if (limits) state.reads += 1;
              const reply =
                limits && state.failing
                  ? { id, error: { code: -32_000, message: "limited" } }
                  : { id, result: answer(method) };
              return Queue.offer(output, new TextEncoder().encode(`${JSON.stringify(reply)}\n`));
            },
            { discard: true },
          ),
        ),
        stdout: Stream.fromQueue(output),
        stderr: Stream.empty,
        all: Stream.empty,
        getInputFd: () => Sink.drain,
        getOutputFd: () => Stream.empty,
      });
    }),
  );
  return { state, spawner };
};

const deniedSymlinks = (fs: FileSystem.FileSystem) =>
  FileSystem.FileSystem.of({
    ...fs,
    // As on Windows without Developer Mode.
    symlink: () =>
      Effect.fail(
        PlatformError.systemError({
          _tag: "PermissionDenied",
          module: "FileSystem",
          method: "symlink",
          description: "EPERM: operation not permitted, symlink",
        }),
      ),
  });

it.layer(layerTest)("fork Codex instance home through a launch", (it) => {
  const launchIn = Effect.fn(function* (id: string, sharedHome: string, launches: Array<Launch>) {
    const fs = yield* FileSystem.FileSystem;
    const cwd = yield* fs.makeTempDirectoryScoped({ prefix: "t3-fork-codex-launch-" });
    const instance = yield* CodexDriver.create({
      instanceId: ProviderInstanceId.make(id),
      displayName: "Codex",
      enabled: false,
      environment: [],
      // Settings → Providers → Add provider → Sign in to Codex saves exactly this config.
      config: { ...CodexDriver.defaultConfig(), setupMode: "existing" },
    }).pipe(
      Effect.provideService(HostProcess.Environment, { CODEX_HOME: sharedHome }),
      Effect.provideService(
        CodexAdapterSupport.CodexAppServerClientFactory,
        CodexAdapterSupport.CodexAppServerClientFactory.of({
          open: (launch) =>
            Effect.sync(() => launches.push(launch)).pipe(
              Effect.andThen(Effect.die("The fixture stops after recording the launch")),
            ),
        }),
      ),
    );
    yield* instance.orchestrationAdapter
      .openSession({
        threadId: ThreadId.make(`${id}-thread`),
        providerSessionId: ProviderSessionId.make(`${id}-session`),
        modelSelection: { instanceId: instance.instanceId, model: "gpt-5.4" },
        runtimePolicy: ProviderAdapter.ProviderAdapterRuntimePolicy.make({
          runtimeMode: "full-access",
          interactionMode: "default",
          cwd,
        }),
      })
      .pipe(Effect.scoped, Effect.exit);
  });
  const fixture = Effect.fn(function* () {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const { stateDir } = yield* ServerConfig.ServerConfig;
    const tempDir = yield* fs.makeTempDirectoryScoped({ prefix: "t3-fork-codex-launch-" });
    const sharedHome = path.join(tempDir, "shared");
    yield* fs.makeDirectory(sharedHome, { recursive: true });
    const shadowOf = (id: string) =>
      path.resolve(path.join(stateDir, "providers", "codex", id, "shadow"));
    return { fs, path, sharedHome, shadowOf, launches: [] as Array<Launch> };
  });

  it.effect.skipIf(!symlinksSupported)(
    "runs an added instance's threads in its own shadow home, keeping files Codex wrote there",
    () =>
      Effect.gen(function* () {
        const { fs, path, sharedHome, shadowOf, launches } = yield* fixture();
        // A config.toml Codex already wrote in the added instance's shadow home stays its own.
        yield* fs.writeFileString(path.join(sharedHome, "config.toml"), 'model = "shared"\n');
        yield* fs.makeDirectory(shadowOf("codex_2"), { recursive: true });
        yield* fs.writeFileString(path.join(shadowOf("codex_2"), "config.toml"), "local\n");

        yield* launchIn("codex", sharedHome, launches);
        yield* launchIn("codex_2", sharedHome, launches);

        expect(launches.map((launch) => launch.settings.homePath)).toEqual([
          sharedHome,
          shadowOf("codex_2"),
        ]);
        expect(yield* fs.readFileString(path.join(shadowOf("codex_2"), "config.toml"))).toBe(
          "local\n",
        );
      }).pipe(
        Effect.provideService(ChildProcessSpawner.ChildProcessSpawner, noSpawn),
        Effect.scoped,
      ),
  );

  it.effect("keeps an added instance's threads in a private home when symlinks are denied", () =>
    Effect.gen(function* () {
      const { fs, path, sharedHome, shadowOf, launches } = yield* fixture();
      const launch = launchIn("codex_no_symlinks", sharedHome, launches).pipe(
        Effect.provideService(FileSystem.FileSystem, deniedSymlinks(fs)),
      );
      const privateHome = shadowOf("codex_no_symlinks");

      yield* launch;
      // Codex records conversations in the private home; a restart must keep using it.
      yield* fs.makeDirectory(path.join(privateHome, "sessions"), { recursive: true });
      yield* launch;
      expect(launches.map((each) => each.settings.homePath)).toEqual([privateHome, privateHome]);
    }).pipe(Effect.provideService(ChildProcessSpawner.ChildProcessSpawner, noSpawn), Effect.scoped),
  );

  it.effect("rereads an idle account's limits, past a failed read and a restart", () =>
    Effect.gen(function* () {
      const { fs, path, sharedHome } = yield* fixture();
      // Codex rewrites its catalog at each start; the first check waits for that.
      yield* fs.writeFileString(
        path.join(sharedHome, "models_cache.json"),
        JSON.stringify({ fetched_at: "2100-01-01T00:00:00Z" }),
      );
      const { state, spawner } = signedInCodex(sharedHome);
      const logs: Array<string> = [];
      const logger = Logger.make(({ message }) => {
        logs.push(JSON.stringify(message));
      });
      const start = Effect.gen(function* () {
        const instance = yield* CodexDriver.create({
          instanceId: ProviderInstanceId.make("codex"),
          displayName: "Codex",
          enabled: true,
          environment: [],
          config: { ...CodexDriver.defaultConfig(), homePath: sharedHome, setupMode: "existing" },
        }).pipe(Effect.provideService(ChildProcessSpawner.ChildProcessSpawner, spawner));
        yield* instance.snapshot.refresh;
        const { sweep } = yield* HeadlessUsageRefresher.make({
          listTargets: Effect.succeed([instance]),
          getSettings: Effect.succeed(DEFAULT_SERVER_SETTINGS),
          clientRefreshes: () => Effect.succeed(false),
          hostConstrained: () => Effect.succeed(false),
        });
        const usage = instance.snapshot.getSnapshot.pipe(Effect.map((each) => each.usageLimits));
        /** Sweeps an idle server every minute; the oldest reading seen, in minutes. */
        const idle = Effect.fn(function* (minutes: number) {
          let oldest = 0;
          for (let minute = 0; minute < minutes; minute++) {
            yield* TestClock.adjust("1 minute");
            yield* sweep;
            const checkedAt = Date.parse((yield* usage)?.checkedAt ?? "");
            oldest = Math.max(oldest, ((yield* Clock.currentTimeMillis) - checkedAt) / 60_000);
          }
          return oldest;
        });
        return { instance, usage, idle };
      });

      yield* Effect.gen(function* () {
        const { instance, usage, idle } = yield* start;
        expect((yield* usage)?.windows).toHaveLength(2);
        // While a client watches, the provider's own loop does the rereading.
        expect(yield* instance.snapshot.checksOnInterval!).toBe(true);

        // A spent account is read like any other: that is how its reset is seen.
        state.usedPercent = 100;
        state.reads = 0;
        expect(yield* idle(180)).toBeLessThanOrEqual(10);
        expect(state.reads).toBe(18);
        expect((yield* usage)?.windows[0]?.usedPercent).toBe(100);

        // One failed read keeps the last reading, says why, and is tried again.
        state.failing = true;
        state.reads = 0;
        yield* idle(10);
        expect(state.reads).toBe(1);
        expect((yield* usage)?.windows).toHaveLength(2);
        expect(logs.join("\n")).toContain("Codex could not read usage (JSON-RPC -32000).");
        state.failing = false;
        expect(yield* idle(60)).toBeLessThan(45);
      }).pipe(Effect.scoped, Effect.provide(Logger.layer([logger])));

      // The server restarts and its first read fails, so it starts with no reading at all.
      state.failing = true;
      yield* Effect.gen(function* () {
        const { usage, idle } = yield* start;
        expect((yield* usage)?.unavailable?.reason).toBe("probeFailed");
        state.failing = false;
        yield* idle(10);
        expect((yield* usage)?.windows).toHaveLength(2);
        expect((yield* usage)?.unavailable).toBeUndefined();
      }).pipe(Effect.scoped);
    }).pipe(Effect.scoped),
  );
});
