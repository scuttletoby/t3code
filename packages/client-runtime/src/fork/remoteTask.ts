import { type OrchestrationV2RemoteTaskChild } from "@t3tools/contracts/orchestrationV2";
import {
  defaultInstanceIdForDriver,
  type ProviderInstanceId,
} from "@t3tools/contracts/providerInstance";
import { type RemoteTaskProvider } from "@t3tools/contracts/settings";
import { getProviderClient } from "../providerClients.ts";
import {
  normalizeProviderAccentColor,
  resolveProviderInstanceDisplayName,
} from "../state/providerInstanceDisplay.ts";

/** Instance ids are scoped to the child machine. A default id also names its driver. */
export function remoteTaskAppearance(
  remote: OrchestrationV2RemoteTaskChild | undefined,
  instanceId: ProviderInstanceId,
  live: RemoteTaskProvider | undefined,
  linked: ReadonlyArray<RemoteTaskProvider> | undefined,
) {
  if (!remote) return undefined;
  const account =
    live ??
    (linked ? linked.find((entry) => entry.instanceId === instanceId) : undefined) ??
    (remote.provider?.instanceId === instanceId ? remote.provider : undefined);
  const driver = account?.driver ?? getProviderClient(instanceId)?.driverKind;
  if (!driver) return undefined;
  const accentColor = normalizeProviderAccentColor(account?.accentColor);
  return {
    instanceId,
    driver,
    displayName: account ? resolveProviderInstanceDisplayName(account) : driver,
    accentColor,
    showBadge:
      account !== undefined &&
      (accentColor !== undefined || instanceId !== defaultInstanceIdForDriver(driver)),
  };
}

export type RemoteAccount = ReturnType<typeof remoteTaskAppearance>;

export function forSubagent(
  agent: {
    readonly remoteChild?: OrchestrationV2RemoteTaskChild | undefined;
    readonly providerInstanceId: ProviderInstanceId;
  },
  live: RemoteTaskProvider | undefined,
  linked: ReadonlyArray<RemoteTaskProvider> | undefined,
) {
  return remoteTaskAppearance(agent.remoteChild, agent.providerInstanceId, live, linked);
}

export function mobileBadge(account: RemoteAccount, size: number, iconUrl: string | undefined) {
  if (!account?.showBadge) return undefined;
  const { driver, displayName, accentColor } = account;
  return { driver, props: { size, iconUrl, displayName, accentColor, showBadge: true } };
}
