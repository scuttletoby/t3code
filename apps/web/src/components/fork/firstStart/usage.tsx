import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import type { ServerProvider } from "@t3tools/contracts/server";
import type { EnvironmentUsageStatus } from "@t3tools/client-runtime/state/usage-selection";
import { T } from "gt-react";
import type { UsageAccessPrompt } from "@t3tools/client-runtime/state/usage-access";

export function filterPrompts(
  prompts: UsageAccessPrompt[],
  environments: readonly EnvironmentUsageStatus[],
  presentations: ReadonlyMap<
    EnvironmentId,
    { serverConfig?: { providers: readonly ServerProvider[] } | null | undefined }
  >,
) {
  const providers = (id: EnvironmentId) => presentations.get(id)?.serverConfig?.providers;
  const installed = prompts.filter(
    (prompt) =>
      providers(prompt.environmentId)?.find((provider) => provider.instanceId === prompt.instanceId)
        ?.installed !== false,
  );
  if (installed.length === prompts.length) return false;
  prompts.splice(0, prompts.length, ...installed);
  return environments.every(
    (environment) =>
      !environment.error &&
      !environment.summary?.buckets.length &&
      providers(environment.environmentId)?.every((provider) => !provider.installed),
  );
}

export function UsageSetupHint() {
  return (
    <p className="text-sm text-muted-foreground">
      <T>Usage will appear here once you set up an agent.</T>
    </p>
  );
}
