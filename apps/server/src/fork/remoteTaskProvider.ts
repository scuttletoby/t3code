import { type EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { type ModelSelection } from "@t3tools/contracts/modelSelection";
import { OrchestratorMcpCapabilitiesResult } from "@t3tools/contracts/orchestratorMcp";
import { type RemoteTaskProvider } from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import { PeerLinks } from "../peer/PeerLinks.ts";
import { PeerMcpClient } from "../peer/PeerMcpClient.ts";
import { ProviderRegistry } from "../provider/ProviderRegistry.ts";

export const forkLaunchProvider = Effect.fn("RemoteTaskProvider.launch")(function* ({
  instanceId,
}: ModelSelection) {
  const providers = yield* (yield* ProviderRegistry).getProviders;
  const entry = providers.find((candidate) => candidate.instanceId === instanceId);
  if (!entry) return {};
  const { driver, displayName, accentColor } = entry;
  return { provider: { instanceId, driver, displayName, accentColor } };
});

export type ReadProviders = (input: {
  readonly environmentId: EnvironmentId;
}) => Effect.Effect<{ readonly providers: ReadonlyArray<RemoteTaskProvider> }>;

// A failed or expired link leaves the launch snapshot in charge. Never relay the model catalog.
export const makeReadProviders = Effect.gen(function* () {
  const client = yield* PeerMcpClient;
  const links = yield* PeerLinks;
  return Effect.fn("RemoteTaskProvider.read")(function* ({
    environmentId,
  }: {
    environmentId: EnvironmentId;
  }) {
    if (links.disabled !== undefined) return { providers: [] };
    const result = yield* client
      .call({
        environmentId,
        tool: "orchestrator_capabilities",
        arguments: {},
        limits: { runtimeMode: "approval-required", interactionMode: "default" },
        success: OrchestratorMcpCapabilitiesResult,
      })
      .pipe(Effect.timeout("5 seconds"), Effect.option);
    if (Option.isNone(result)) return { providers: [] };
    return {
      providers: result.value.providers.map(
        ({ providerInstanceId, driverKind, displayName, accentColor }) => ({
          instanceId: providerInstanceId,
          driver: driverKind,
          displayName: displayName ?? undefined,
          accentColor,
        }),
      ),
    };
  });
});
