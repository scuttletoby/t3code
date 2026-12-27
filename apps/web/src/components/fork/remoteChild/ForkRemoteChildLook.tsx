/**
 * Fork (remote child look, fork issue 1599): upstream's lineage row for a task delegated to a
 * linked machine (ThreadRelationshipsControl.tsx, RemoteSubagentRow) takes its icon's driver and
 * an "offline" mark from here. Logic: remoteChildLook.logic.ts.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import type { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import type { ServerProvider } from "@t3tools/contracts/server";

import { useAtomValue } from "@effect/atom-react";
import { getProviderClient } from "@t3tools/client-runtime/provider-clients";

import { environmentPresentations } from "../../../state/presentation";
import { machineUnreachable, remoteChildDriver } from "./remoteChildLook.logic";

const isKnownDriver = (kind: string) => getProviderClient(kind) !== undefined;

/** The row's props as upstream passes them: the task record and the provider there. */
export function useRemoteChildLook(row: {
  readonly agent: {
    readonly providerInstanceId: ProviderInstanceId;
    readonly remoteChild: { readonly environmentId: EnvironmentId };
  };
  readonly provider: ServerProvider | undefined;
}): { readonly driver: ProviderDriverKind | undefined; readonly offline: boolean } {
  const { agent } = row;
  // One boolean, like upstream's row reads its machine: other config updates do not re-render it.
  const offline = useAtomValue(
    environmentPresentations.presentationAtom(agent.remoteChild.environmentId),
    machineUnreachable,
  );
  return {
    driver: remoteChildDriver({
      remoteProvider: row.provider,
      providerInstanceId: agent.providerInstanceId,
      isDriver: isKnownDriver,
    }),
    offline,
  };
}

export function OfflineMark() {
  return (
    <span className="shrink-0" data-testid="fork-remote-child-offline">
      · offline
    </span>
  );
}
