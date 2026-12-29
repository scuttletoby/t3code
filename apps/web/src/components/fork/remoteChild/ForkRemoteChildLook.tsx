/**
 * Fork (remote child look, fork issue 1599): upstream's lineage row for a task delegated to a
 * linked machine (ThreadRelationshipsControl.tsx, RemoteSubagentRow) takes its icon's driver and
 * an "offline" mark from here. Logic: remoteChildLook.logic.ts.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import type { OrchestrationV2RemoteTaskChild } from "@t3tools/contracts/orchestrationV2";
import type { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import type { RemoteTaskProvider } from "@t3tools/contracts/settings";
import { useAtomValue } from "@effect/atom-react";
import { remoteTaskAppearance, type RemoteAccount } from "@t3tools/client-runtime/fork/remote-task";
import { serverEnvironment } from "../../../state/server";
import { environmentPresentations } from "../../../state/presentation";
import { machineUnreachable } from "./remoteChildLook.logic";

export function badge(account: RemoteAccount) {
  if (!account?.showBadge) return {};
  const { displayName, accentColor } = account;
  return { displayName, accentColor, showBadge: true };
}

export function relationship(account: RemoteAccount) {
  if (!account) return {};
  return {
    driver: account.driver,
    remoteAccount: account,
    ...(account.showBadge && { anyInstanceBadge: true }),
  };
}

export function avatar(account: RemoteAccount) {
  return account
    ? {
        driver: account.driver,
        ...badge(account),
        ...(account.showBadge && { anyInstanceBadge: true }),
      }
    : {};
}

export function tooltip(account: RemoteAccount) {
  return account?.showBadge
    ? { ...badge(account), badgeContent: "initials" as const, badgeClassName: "" }
    : {};
}

export type { RemoteAccount };

export function useAccount(
  parentId: EnvironmentId,
  remote: OrchestrationV2RemoteTaskChild | undefined,
  instanceId: ProviderInstanceId,
  live: RemoteTaskProvider | undefined,
) {
  const linked = useAtomValue(
    serverEnvironment.remoteProviders(parentId, live ? undefined : remote?.environmentId),
  );
  return remoteTaskAppearance(remote, instanceId, live, linked);
}

export function useRemoteChildLook(row: {
  readonly parentRef: { readonly environmentId: EnvironmentId };
  readonly agent: {
    readonly providerInstanceId: ProviderInstanceId;
    readonly remoteChild: OrchestrationV2RemoteTaskChild;
  };
  readonly provider: RemoteTaskProvider | undefined;
}) {
  const { agent } = row;
  const account = useAccount(
    row.parentRef.environmentId,
    agent.remoteChild,
    agent.providerInstanceId,
    row.provider,
  );
  const offline = useAtomValue(
    environmentPresentations.presentationAtom(agent.remoteChild.environmentId),
    machineUnreachable,
  );
  return { account, offline };
}

export function OfflineMark() {
  return (
    <span className="shrink-0" data-testid="fork-remote-child-offline">
      · offline
    </span>
  );
}
