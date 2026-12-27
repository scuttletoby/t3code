/**
 * Fork: how often background usage reads may run, shared by the headless refresher and by
 * providers that read usage on their own timer (Antigravity's `/usage`). No service imports, so a
 * driver can use it without importing the instance registry.
 */
import type { ServerSettings } from "@t3tools/contracts/settings";
import { resolveServerBackgroundActivitySettings } from "@t3tools/shared/backgroundActivitySettings";
import * as Duration from "effect/Duration";

/** The shortest interval honoured, whatever the settings say. */
const MIN_INTERVAL_MS = 60 * 1000;

/** The interval in ms, or null when the refresher is off. */
export function effectiveIntervalMs(settings: ServerSettings): number | null {
  const own = Duration.toMillis(settings.headlessUsageRefreshInterval);
  const client = Duration.toMillis(
    resolveServerBackgroundActivitySettings(settings).providerHealthRefreshInterval,
  );
  if (!(own > 0) || !(client > 0)) return null;
  return Math.max(own, client, MIN_INTERVAL_MS);
}
