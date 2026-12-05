/**
 * Fork (remote child look, fork issue 1599): upstream's lineage row for a task delegated to a
 * linked machine (ThreadRelationshipsControl.tsx, RemoteSubagentRow) takes its icon's driver and
 * an "offline" mark from here. Logic: remoteChildLook.logic.ts.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type {
  EnvironmentId,
  ProviderDriverKind,
  ProviderInstanceId,
  ServerProvider,
} from "@t3tools/contracts";

import { getProviderClient } from "@t3tools/client-runtime/provider-clients";

import { useEnvironment, useEnvironmentProviders } from "../../../state/environments";
import { machineUnreachable, remoteChildDriver } from "./remoteChildLook.logic";

export const isKnownDriver = (kind: string) => getProviderClient(kind) !== undefined;

/** The row's props as upstream passes them: the task record, its parent, the provider there. */
export function useRemoteChildLook(row: {
  readonly agent: {
    readonly providerInstanceId: ProviderInstanceId;
    readonly remoteChild: { readonly environmentId: EnvironmentId };
  };
  readonly parentRef: { readonly environmentId: EnvironmentId };
  readonly provider: ServerProvider | undefined;
}): { readonly driver: ProviderDriverKind | undefined; readonly offline: boolean } {
  const { agent } = row;
  const providers = useEnvironmentProviders();
  const machine = useEnvironment(agent.remoteChild.environmentId);
  return {
    driver: remoteChildDriver({
      remoteProvider: row.provider,
      providerInstanceId: agent.providerInstanceId,
      parentProviders: providers.get(row.parentRef.environmentId),
      isDriver: isKnownDriver,
    }),
    offline: machineUnreachable(machine?.connection.phase),
  };
}

export function OfflineMark() {
  return (
    <span className="shrink-0" data-testid="fork-remote-child-offline">
      · offline
    </span>
  );
}
