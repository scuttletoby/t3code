import type { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import type { CodexSettings } from "@t3tools/contracts/settings";
import * as Effect from "effect/Effect";
import * as Path from "effect/Path";
import { resolveCodexHomeLayout } from "./Drivers/CodexHomeLayout.ts";

/** Gives an added instance its own auth.json beside the shared Codex home, so sign-ins stay apart. */
const withCodexInstanceShadowHome = Effect.fn("withCodexInstanceShadowHome")(function* (
  stateDir: string,
  instanceId: ProviderInstanceId,
  config: CodexSettings,
) {
  if (config.shadowHomePath.trim() || instanceId === "codex") return config;
  const path = yield* Path.Path;
  return {
    ...config,
    shadowHomePath: path.join(stateDir, "providers", "codex", instanceId, "shadow"),
  };
});

/**
 * The home settings an instance runs with: an inherited CODEX_HOME fills an empty home, and an added
 * instance that names no home of its own gets its own shadow home. The driver and the instance's
 * terminals share this, so `codex login` in a terminal signs in to the auth.json the provider reads.
 */
export const resolveCodexInstanceHomeConfig = Effect.fn("resolveCodexInstanceHomeConfig")(
  function* (input: {
    readonly stateDir: string;
    readonly instanceId: ProviderInstanceId;
    readonly config: CodexSettings;
    readonly instanceEnvironment: ReadonlyArray<{ readonly name: string }>;
    readonly codexHome: string | undefined;
  }) {
    const { config } = input;
    const inheritedHomeConfig =
      !config.homePath.trim() && input.codexHome?.trim()
        ? { ...config, homePath: input.codexHome }
        : config;
    const ownsHome =
      config.homePath.trim().length > 0 ||
      input.instanceEnvironment.some((variable) => variable.name.toUpperCase() === "CODEX_HOME");
    const instanceShadowConfig =
      ownsHome || config.shadowHomePath.trim()
        ? undefined
        : yield* withCodexInstanceShadowHome(input.stateDir, input.instanceId, inheritedHomeConfig);
    return { inheritedHomeConfig, instanceShadowConfig };
  },
);

export const resolveManagedCodexHomeLayout = Effect.fn("resolveManagedCodexHomeLayout")(function* (
  stateDir: string,
  instanceId: ProviderInstanceId,
  config: CodexSettings,
) {
  return yield* resolveCodexHomeLayout(
    yield* withCodexInstanceShadowHome(stateDir, instanceId, config),
  );
});
