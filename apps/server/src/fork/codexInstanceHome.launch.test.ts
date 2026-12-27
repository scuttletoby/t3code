import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as NodeServices from "@effect/platform-node/NodeServices";
import { expect, it } from "@effect/vitest";
import { EnvironmentId, ProviderSessionId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as IdAllocator from "@t3tools/provider-core/server/IdAllocator";
import * as McpProviderSessions from "@t3tools/provider-core/server/McpProviderSessions";
import * as ProviderAdapter from "@t3tools/provider-core/server/ProviderAdapter";
import * as ProviderEventLoggers from "@t3tools/provider-core/server/ProviderEventLoggers";
import * as ProviderLatestVersions from "@t3tools/provider-core/server/ProviderLatestVersions";
import * as HostProcess from "@t3tools/shared/HostProcess";
import { symlinksSupported } from "@t3tools/shared/testing/symlinks";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as HttpClient from "effect/http/HttpClient";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";
import * as PlatformError from "effect/PlatformError";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";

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
  Layer.provideMerge(ServerSettings.layerTest()),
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
});
