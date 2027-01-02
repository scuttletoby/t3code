import {
  ProviderDriverKind,
  LOCAL_MODEL_INSTANCE,
  ProviderInstanceEnvironmentVariableName,
  type LocalModelMode,
  type LocalModelWish,
  type ServerProvider,
} from "@t3tools/contracts";
import {
  defaultProviderContinuationIdentity,
  type ProviderDriverCreateInput,
  type ProviderInstance,
} from "@t3tools/provider-core/server/driver";
import { ProviderDriverError } from "@t3tools/provider-core/server/errors";
import {
  makeLazyProviderAdapter,
  makeLazyProviderTextGeneration,
} from "@t3tools/provider-core/server/lazyAdapter";
import { ProviderHost } from "@t3tools/provider-core/server/ProviderHost";
import { turnScopedSelectionTransition } from "@t3tools/provider-core/server/selectionTransition";
import { buildServerProvider } from "@t3tools/provider-core/server/snapshotProbe";
import { mergeProviderInstanceEnvironment } from "@t3tools/provider-core/server/instanceEnvironment";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";
import * as Schema from "effect/Schema";
import * as Queue from "effect/Queue";
import * as Stream from "effect/Stream";
import * as SubscriptionRef from "effect/SubscriptionRef";
import type { PiSettings } from "../../settings.ts";
import { PiProviderCapabilities } from "../capabilities.ts";
import { hostPiFolderPolicy, PiFolderPolicyAt } from "../forkFolderPolicy.ts";
import { EMPTY_PI_MODEL_CAPABILITIES } from "../modelCapabilities.ts";
import { piVersion } from "./catalog.ts";
import { inspect, install, type Machine } from "./install.ts";
import { gateway, startLlama } from "./runtime.ts";

const driver = ProviderDriverKind.make("pi");
interface State {
  message: string;
  status: "warning" | "ready" | "error";
  name?: string;
}

const readMachine = Effect.gen(function* () {
  const machine: Machine = {
    platform: yield* HostProcess.Platform,
    arch: yield* HostProcess.Architecture,
    env: yield* HostProcess.Environment,
    totalMemory: yield* HostProcess.TotalMemoryBytes,
    availableMemory: yield* HostProcess.AvailableMemoryBytes,
  };
  return machine;
});

const setupError = (cause: unknown) =>
  new ProviderDriverError({
    driver,
    instanceId: LOCAL_MODEL_INSTANCE,
    cause,
    detail: cause instanceof Error ? cause.message : "Local model setup failed.",
  });
const encodeModels = Schema.encodeEffect(Schema.fromJsonString(Schema.Unknown));
const stops = new Map<string, () => Promise<void>>();
export const localModelCommand = Effect.fn("LocalPi.command")(function* (
  stateDir: string,
  input: { action: "inspect" | "stop"; mode: LocalModelMode; wish?: LocalModelWish },
) {
  const path = yield* Path.Path;
  const root = path.join(stateDir, "local-model");
  const machine = yield* readMachine;
  if (input.action === "stop") {
    const stop = stops.get(root);
    if (stop) yield* Effect.promise(stop);
    return { summary: "Stopped.", choices: [] };
  }
  return yield* Effect.tryPromise({
    try: (signal) => inspect(machine, input.mode, root, signal, input.wish),
    catch: setupError,
  }).pipe(Effect.catch((error) => Effect.succeed({ summary: error.detail, choices: [] })));
});

export function managedProfile(agentDir: string, platform: NodeJS.Platform, toolPath: string) {
  const shell = platform === "win32" ? "powershell" : "bash";
  return {
    launchArgs: `--offline --no-approve --provider t3-local --model coder --tools read,edit,write,grep,find,ls,${shell},tool_search,mcp__t3-code__*`,
    environment: [
      {
        name: ProviderInstanceEnvironmentVariableName.make("PATH"),
        value: toolPath,
        sensitive: false,
      },
      {
        name: ProviderInstanceEnvironmentVariableName.make("PI_CODING_AGENT_DIR"),
        value: agentDir,
        sensitive: false,
      },
      {
        name: ProviderInstanceEnvironmentVariableName.make("T3_PI_MANAGED_LOCAL"),
        value: "1",
        sensitive: false,
      },
    ],
  };
}

function piModels(baseUrl: string, key: string, name: string, contextWindow: number) {
  return {
    providers: {
      "t3-local": {
        baseUrl,
        apiKey: key,
        authHeader: true,
        api: "openai-completions",
        models: [
          { id: "coder", name, contextWindow, maxTokens: 8192, reasoning: false, input: ["text"] },
        ],
      },
    },
  };
}

export const makeLocalPi = Effect.fn("LocalPi.create")(function* (
  input: ProviderDriverCreateInput<PiSettings>,
  choice: NonNullable<PiSettings["managedLocal"]>,
) {
  const { instanceId, enabled, displayName, accentColor } = input;
  const host = yield* ProviderHost;
  const fs = yield* FileSystem.FileSystem;
  const path = yield* Path.Path;
  const machine = yield* readMachine;
  const root = path.join(host.paths.stateDir, "local-model");
  const continuationIdentity = defaultProviderContinuationIdentity({
    driverKind: driver,
    instanceId,
  });
  const snapshotFor = (state: State) =>
    DateTime.now.pipe(
      Effect.map((now): ServerProvider => ({
        ...buildServerProvider({
          enabled,
          checkedAt: DateTime.formatIso(now),
          presentation: {
            displayName: displayName ?? "Local model",
            supportedRuntimeModes: ["approval-required", "auto-accept-edits", "full-access"],
            reportsContextWindow: true,
            showInteractionModeToggle: false,
          },
          models: state.name
            ? [
                {
                  slug: "t3-local/coder",
                  name: state.name,
                  subProvider: "t3-local",
                  isCustom: false,
                  capabilities: EMPTY_PI_MODEL_CAPABILITIES,
                },
              ]
            : [],
          probe: {
            installed: state.status === "ready",
            version: state.name ? piVersion : null,
            status: state.status,
            auth: { status: state.name ? "authenticated" : "unknown" },
            message: state.message,
          },
        }),
        instanceId,
        driver,
        continuation: { groupKey: continuationIdentity.continuationKey },
      })),
    );
  const current = yield* SubscriptionRef.make(
    yield* snapshotFor({
      status: "warning",
      message: enabled ? "Checking memory and disk space…" : "Local model is off.",
    }),
  );
  const getSnapshot = SubscriptionRef.get(current);
  const changes = yield* Queue.unbounded<State>();
  yield* Stream.fromQueue(changes).pipe(
    Stream.runForEach((state) =>
      snapshotFor(state).pipe(Effect.flatMap((value) => SubscriptionRef.set(current, value))),
    ),
    Effect.forkScoped,
  );
  const error = (cause: unknown) =>
    new ProviderDriverError({ driver, instanceId, detail: "Local model is not ready.", cause });
  let ready:
    | { config: PiSettings; environment: ReturnType<typeof managedProfile>["environment"] }
    | undefined;
  if (enabled) {
    yield* fs.makeDirectory(root, { recursive: true, mode: 0o700 }).pipe(Effect.mapError(error));
    const agentDir = path.join(root, "agent");
    yield* fs
      .makeDirectory(agentDir, { recursive: true, mode: 0o700 })
      .pipe(Effect.mapError(error));

    const setup = async (signal: AbortSignal) => {
      const files = await install(machine, choice, root, signal, (message) =>
        Queue.offerUnsafe(changes, { status: "warning", message }),
      );
      const { name, context } = files.model;
      const report = (message: string) =>
        Queue.offerUnsafe(changes, { status: "ready", name, message });
      const server = await gateway((signal) => startLlama(machine, files, signal), report);
      return { server, files, report, name, context };
    };
    let pending: ReturnType<typeof setup> | undefined;
    yield* Effect.addFinalizer(() =>
      Effect.promise(async () => {
        const session = await pending?.catch(() => undefined);
        if (session && stops.get(root) === session.server.stop) stops.delete(root);
        await session?.server.close();
      }),
    );
    const signal = yield* Effect.abortSignal;
    yield* Effect.gen(function* () {
      const { server, files, report, name, context } = yield* Effect.tryPromise({
        try: () => (pending = setup(signal)),
        catch: setupError,
      });
      const models = piModels(server.baseUrl, server.key, name, context);
      yield* fs.writeFileString(path.join(agentDir, "models.json"), yield* encodeModels(models), {
        mode: 0o600,
      });

      const searchPath = [path.join(files.runtime, "tools"), machine.env.PATH ?? machine.env.Path]
        .filter(Boolean)
        .join(machine.platform === "win32" ? ";" : ":");
      const profile = managedProfile(agentDir, machine.platform, searchPath);
      ready = {
        environment: profile.environment,
        config: {
          ...input.config,
          enabled: true,
          binaryPath: files.piPath,
          launchArgs: profile.launchArgs,
        },
      };
      stops.set(root, server.stop);
      report("Ready. The first message starts the model.");
    }).pipe(
      Effect.catch((cause) =>
        Queue.offer(changes, {
          status: "error",
          message: cause._tag === "ProviderDriverError" ? cause.detail : cause.message,
        }),
      ),
      Effect.forkScoped,
    );
  }

  const launch = Effect.suspend(() => {
    if (!ready) return Effect.fail(error("Finish setup in Settings → Providers."));
    return Effect.succeed({
      ...input,
      config: ready.config,
      environment: ready.environment,
    });
  });
  const orchestrationAdapter = yield* makeLazyProviderAdapter({
    instanceId,
    driver,
    getCapabilities: () => Effect.succeed(PiProviderCapabilities),
    planSelectionTransition: () => Effect.succeed(turnScopedSelectionTransition()),
    loadModule: () => import("../adapter.ts"),
    create: ({ PiAdapterDriver }) => launch.pipe(Effect.flatMap(PiAdapterDriver.create)),
  });
  const textGeneration = yield* makeLazyProviderTextGeneration({
    driver,
    load: Effect.gen(function* () {
      const local = yield* launch;
      const { makePiTextGeneration } = yield* Effect.promise(() => import("../textGeneration.ts"));
      return yield* makePiTextGeneration(
        local.config,
        yield* mergeProviderInstanceEnvironment(local.environment),
        host.compatibility,
      );
    }).pipe(Effect.provideService(PiFolderPolicyAt, hostPiFolderPolicy(host))),
  });
  return {
    instanceId,
    driverKind: driver,
    continuationIdentity,
    displayName,
    accentColor,
    enabled,
    orchestrationAdapter,
    textGeneration,
    snapshot: {
      getSnapshot,
      refresh: getSnapshot,
      streamChanges: SubscriptionRef.changes(current),
      applyUsageLimits: () => Effect.void,
      resolveMaintenance: () =>
        Effect.succeed({ provider: driver, packageName: null, update: null }),
    },
  } satisfies ProviderInstance;
});
