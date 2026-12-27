// Fork-owned: work an automatic update held starts only once the launcher committed the update.
import * as DirectEndpoints from "./environment/DirectEndpoints.ts";
import * as GitWorkflowService from "./git/GitWorkflowService.ts";
import { assert, it } from "@effect/vitest";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { DEFAULT_SERVER_SETTINGS } from "@t3tools/contracts/settings";
import { DEFAULT_SIGNAL_EXPORT } from "@t3tools/shared/observability";
import * as OtelEnvironment from "@t3tools/shared/otelEnvironment";
import * as HttpServer from "effect/http/HttpServer";
import * as NetAddress from "effect/net/NetAddress";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";
import * as FileSystem from "effect/FileSystem";
import * as Layer from "effect/Layer";
import * as Path from "effect/Path";

import * as BackgroundPolicy from "./background/BackgroundPolicy.ts";
import * as GitVcsDriver from "./vcs/GitVcsDriver.ts";
import * as ServerConfig from "./config.ts";
import * as DeviceService from "./device/DeviceService.ts";
import * as ServerRuntimeStartup from "./serverRuntimeStartup.ts";
import * as EnvironmentAuth from "./auth/EnvironmentAuth.ts";
import * as ServiceLauncherClient from "./cloud/serviceLauncherClient.ts";
import { SERVICE_LAUNCHER_PROTOCOL } from "./cloud/serviceProtocol.ts";
import * as ServerEnvironment from "./environment/ServerEnvironment.ts";
import * as Keybindings from "./keybindings.ts";
import * as EffectWorker from "./orchestration-v2/EffectWorker.ts";
import * as LegacyV1ThreadImporter from "./orchestration-v2/legacy/LegacyV1ThreadImporter.ts";
import * as Orchestrator from "./orchestration-v2/Orchestrator.ts";
import * as ProjectStore from "./orchestration-v2/ProjectStore.ts";
import * as ProjectionStore from "./orchestration-v2/ProjectionStore.ts";
import * as ProviderRuntimeRecovery from "./orchestration-v2/ProviderRuntimeRecoveryService.ts";
import * as ProviderSessionManager from "./orchestration-v2/ProviderSessionManager.ts";
import * as ThreadLaunch from "./orchestration-v2/ThreadLaunchService.ts";
import * as ThreadManagement from "./orchestration-v2/ThreadManagementService.ts";
import * as ExternalLauncher from "./process/externalLauncher.ts";
import * as ManagedProjectFolders from "./project/ManagedProjectFolders.ts";
import * as ProjectService from "./project/ProjectService.ts";
import * as ProviderRegistry from "./provider/ProviderRegistry.ts";
import * as AgentAwarenessRelay from "./relay/AgentAwarenessRelay.ts";
import { ServerActivation } from "./serverActivation.ts";
import * as ServerLifecycleEvents from "./serverLifecycleEvents.ts";
import * as ServerSettings from "./serverSettings.ts";
import * as ServerSecretStore from "./auth/ServerSecretStore.ts";
import * as AnalyticsService from "./telemetry/AnalyticsService.ts";
import {
  makeWorkAdmissionGate,
  memoryUpdateHoldStore,
  WORK_ADMISSION_CONSUMERS,
  WorkAdmission,
} from "./workAdmission.ts";

it.effect.each([
  { name: "committed", trial: "committed" },
  { name: "failing before the commit", trial: "fails" },
] as const)("starts held work only after the update trial, $name", ({ trial }) =>
  Effect.scoped(
    Effect.gen(function* () {
      const order: Array<string> = [];
      const recovery = {
        terminalizedRuns: 0,
        stoppedSessions: 0,
        closedRequests: 0,
        retiredEffects: 0,
        requeuedEffects: 0,
      };
      const imports = { importedThreadCount: 0, importedMessageCount: 0 };
      const gate = yield* makeWorkAdmissionGate();
      yield* gate.setHeldWorkStarter(Effect.sync(() => order.push("start held work")));
      const dependencies = Layer.mergeAll(
        NodeCrypto.layer,
        Path.layer,
        Layer.mock(BackgroundPolicy.BackgroundPolicy)({}), // upstream's startup reads it since v0.1.14
        Layer.mock(ServerConfig.ServerConfig)({
          ...(yield* ServerConfig.deriveServerPaths("/update-hold-project", undefined).pipe(
            Effect.provide(Path.layer),
          )),
          baseDir: "/update-hold-project",
          logLevel: "Error",
          traceMinLevel: "Info",
          traceTimingEnabled: false,
          traceBatchWindowMs: 200,
          traceMaxBytes: 1024,
          traceMaxFiles: 1,
          otlpTracesUrl: undefined,
          otlpMetricsUrl: undefined,
          otlpLogsUrl: undefined,
          otlpTracesExport: DEFAULT_SIGNAL_EXPORT,
          otlpMetricsExport: DEFAULT_SIGNAL_EXPORT,
          otlpLogsExport: DEFAULT_SIGNAL_EXPORT,
          otelEnvironment: OtelEnvironment.none,
          staticDir: undefined,
          devAllowedOrigins: [],
          desktopBootstrapToken: undefined,
          logWebSocketEvents: false,
          tailscaleServeEnabled: false,
          tailscaleServePort: 443,
          mode: "web",
          cwd: "/update-hold-project",
          host: "localhost",
          port: 3773,
          devUrl: undefined,
          noBrowser: true,
          startupPresentation: "browser",
          autoBootstrapProjectFromCwd: false,
        }),
        Layer.mock(Keybindings.Keybindings)({ start: Effect.void }),
        Layer.mock(DirectEndpoints.DirectEndpoints)({}),
        Layer.mock(GitWorkflowService.GitWorkflowService)({}),
        Layer.mock(LegacyV1ThreadImporter.LegacyV1ThreadImporter)({
          pendingThreadCount: Effect.succeed(0),
          reconcileShells: Effect.succeed(imports),
          importPendingTranscripts: Effect.succeed(imports),
        }),
        Layer.mock(ProviderRuntimeRecovery.ProviderRuntimeRecoveryService)({
          recover: Effect.sync(() => {
            order.push("recover");
            return recovery;
          }),
          prepareForShutdown: Effect.void,
          reconcile: () => Effect.succeed(recovery),
        }),
        Layer.mock(Orchestrator.OrchestratorV2)({ recoverDelegatedTasks: Effect.void }),
        Layer.mock(ProviderSessionManager.ProviderSessionManagerV2)({ shutdown: Effect.void }),
        // Upstream's startup moves the scratch project before the worker and reads providers for
        // the welcome thread: neither happens here.
        Layer.mock(ManagedProjectFolders.ManagedProjectFolders)({
          namedProjectsRoot: "/projects",
          relocateScratchProject: Effect.void,
        }),
        Layer.mock(ProviderRegistry.ProviderRegistry)({}),
        Layer.mock(DeviceService.DeviceService)({ stopLocalHelpers: Effect.void }), // upstream's startup reads it since v0.1.17
        Layer.mock(AgentAwarenessRelay.AgentAwarenessRelay)({ start: () => Effect.void }),
        Layer.mock(EffectWorker.OrchestrationEffectWorkerV2)({ runOnce: () => Effect.never }),
        Layer.mock(ServerLifecycleEvents.ServerLifecycleEvents)({
          publish: (event) => Effect.succeed({ ...event, sequence: 1 }),
        }),
        Layer.mock(ServerSettings.ServerSettingsService)({
          start: Effect.void,
          getSettings: Effect.succeed(DEFAULT_SERVER_SETTINGS),
        }),
        Layer.mock(ServerEnvironment.ServerEnvironment)({
          getDescriptor: Effect.succeed({
            environmentId: EnvironmentId.make("update-hold-environment"),
            label: "Test environment",
            platform: { os: "linux", arch: "x64" },
            serverVersion: "0.0.0-test",
            capabilities: { repositoryIdentity: true },
          }),
        }),
        Layer.mock(ProjectStore.ProjectStoreV2)({}),
        Layer.mock(ProjectionStore.ProjectionStoreV2)({}), // upstream's welcome targets read it
        Layer.mock(ProjectService.ProjectService)({}),
        Layer.mock(ThreadManagement.ThreadManagementService)({
          countThreads: () => Effect.succeed(0),
          listActiveShellIndex: () => Effect.succeed([]),
        }),
        Layer.mock(ThreadLaunch.ThreadLaunchService)({}),
        Layer.mock(ServiceLauncherClient.ServiceLauncherClient)({
          managed: true,
          protocol: SERVICE_LAUNCHER_PROTOCOL,
          prepareTrial: () =>
            Effect.suspend(() => {
              order.push("prepare trial");
              return trial === "committed"
                ? Effect.succeed({
                    id: "update-1",
                    fromVersion: "1.0.0",
                    targetVersion: "1.0.1",
                    status: "committed" as const,
                  })
                : Effect.fail(
                    new ServiceLauncherClient.ServiceLauncherClientError({
                      operation: "disconnect",
                    }),
                  );
            }),
        }),
        Layer.mock(GitVcsDriver.GitVcsDriver)({}),
        Layer.mock(AnalyticsService.AnalyticsService)({}),
        FileSystem.layerNoop({}),
        Layer.mock(ServerSecretStore.ServerSecretStore)({ get: () => Effect.succeedNone }),
        Layer.mock(EnvironmentAuth.EnvironmentAuth)({}),
        Layer.mock(ExternalLauncher.ExternalLauncher)({}),
        Layer.mock(HttpServer.HttpServer)({
          address: NetAddress.inetAddressFromIpStringUnsafe("127.0.0.1", 3773),
        }),
      );
      yield* Effect.gen(function* () {
        const startup = yield* ServerRuntimeStartup.ServerRuntimeStartup;
        yield* startup.markHttpListening;
        const ready = yield* Effect.exit(startup.awaitCommandReady);
        assert.equal(Exit.isSuccess(ready), trial === "committed");
      }).pipe(
        Effect.provide(ServerRuntimeStartup.layerWithOptions().pipe(Layer.provide(dependencies))),
        Effect.provideService(ServerActivation, Effect.never),
        Effect.provideService(WorkAdmission, gate),
      );
      // A trial that fails before the commit is rolled back: the version that runs next starts
      // the held work, so this one must not have.
      assert.deepEqual(
        order,
        trial === "committed"
          ? ["recover", "prepare trial", "start held work"]
          : ["recover", "prepare trial"],
      );
    }),
  ),
);

// Fork (`serve --hold-work`): the boot check refuses to serve unless the gate is held from boot and
// every consumer registered with it. holdWork.boot.test.ts runs it through the real CLI.
it.effect("a held boot serves only on a held gate that every consumer uses", () =>
  Effect.gen(function* () {
    const marker = yield* memoryUpdateHoldStore;
    const refusal = (exit: Exit.Exit<unknown, unknown>) =>
      Exit.isFailure(exit) ? String(exit.cause) : "served";
    const held = yield* makeWorkAdmissionGate({ marker, heldFromBoot: true });
    for (const consumer of WORK_ADMISSION_CONSUMERS.filter((name) => name !== "scheduler")) {
      yield* held.register(consumer);
    }
    assert.include(
      refusal(yield* Effect.exit(ServerRuntimeStartup.checkHoldWork(held))),
      "not using the shared gate: scheduler",
    );
    yield* held.register("scheduler");
    assert.strictEqual(
      refusal(yield* Effect.exit(ServerRuntimeStartup.checkHoldWork(held))),
      "served",
    );

    const open = yield* makeWorkAdmissionGate({ marker, heldFromBoot: false });
    for (const consumer of WORK_ADMISSION_CONSUMERS) yield* open.register(consumer);
    assert.include(
      refusal(yield* Effect.exit(ServerRuntimeStartup.checkHoldWork(open))),
      "the shared work gate is not held",
    );
  }),
);
