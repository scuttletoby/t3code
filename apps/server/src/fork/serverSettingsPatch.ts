/**
 * Fork: upstream's `applyServerSettingsPatch`, then the project keys an entry leaves out kept as
 * stored, and no entry for a removed built-in instance (forkRemovedProviderInstances.ts).
 * serverSettings.ts imports this under upstream's name, so every write path uses it.
 */
import {
  type ServerSettings,
  type ServerSettingsPatch,
  withoutRemovedProviderInstances,
} from "@t3tools/contracts/settings";
import { keepLeftOutForkProjectKeys } from "@t3tools/shared/forkSettingsPatch";
import { applyServerSettingsPatch } from "@t3tools/shared/serverSettings";

export const applyServerSettingsPatchKeepingForkProjectKeys = (
  current: ServerSettings,
  patch: ServerSettingsPatch,
): ServerSettings =>
  withoutRemovedProviderInstances(
    keepLeftOutForkProjectKeys(current, patch, applyServerSettingsPatch(current, patch)),
  );
