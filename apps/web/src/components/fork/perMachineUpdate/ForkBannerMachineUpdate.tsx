/**
 * Fork: per-machine Update/Retry button inside the auto-balance composer update banner popover.
 * Upstream only showed a per-machine button for manual-update machines there; remote-updatable
 * machines had no individual button alongside "Update all". Warns before restarting the primary
 * server hosting the web UI.
 */
import { useAtomValue } from "@effect/atom-react";
import { managedUpdatesDenial } from "@t3tools/client-runtime/contract-labels";
import type { ServerUpdateState } from "@t3tools/client-runtime/state/server";
import { useMessages } from "gt-react";

import { requestConfirmDialog } from "~/confirmDialog";
import { isElectron } from "~/env";
import type { EnvironmentPresentation } from "~/state/environments";
import { useManagedPolicy } from "~/state/managedPolicy";
import { environmentSession } from "~/state/session";
import {
  canUpdateServer,
  ServerUpdateAction,
  type ServerUpdateTarget,
  useServerUpdate,
} from "../../ServerUpdateAction";
import { Button } from "../../ui/button";
import { buildUiHostConfirmMessage, isUiHostEnvironment } from "./perMachineUpdate.logic";

export interface ForkBannerMachine extends ServerUpdateTarget {
  readonly connected: boolean;
  readonly remoteUpdate: boolean;
  readonly state: ServerUpdateState;
}

export function Action({
  machine,
  environments,
}: {
  readonly machine: ForkBannerMachine;
  readonly environments: readonly EnvironmentPresentation[];
}) {
  const messages = useMessages();
  const updateServer = useServerUpdate();
  const canUpdate = useAtomValue(
    environmentSession.sessionStateAtom(machine.environmentId),
    canUpdateServer,
  );
  const updatesDenial = managedUpdatesDenial(useManagedPolicy(machine.environmentId), messages);

  if (!machine.remoteUpdate || !machine.connected || machine.state.status === "running") {
    return null;
  }

  const label = machine.state.status === "failed" ? "Retry" : "Update";
  const environment = environments.find((env) => env.environmentId === machine.environmentId);
  const isWebUiHost =
    !isElectron && environment !== undefined && isUiHostEnvironment(environment, false);

  if (isWebUiHost && updatesDenial === undefined) {
    const handleWebUiHostUpdate = async () => {
      if (!canUpdate) return;
      const message = buildUiHostConfirmMessage({
        label: machine.serverLabel,
        isThisApp: false,
        otherPendingCount: 0,
        runningThreads: 0,
      });
      const dialogPromise = requestConfirmDialog(message, { initialFocus: "cancel" });
      const confirmed = dialogPromise !== undefined ? await dialogPromise : window.confirm(message);
      if (!confirmed) return;
      await updateServer(machine);
    };
    return (
      <Button
        size="xs"
        variant="outline"
        disabled={!canUpdate}
        aria-label={`${label} ${machine.serverLabel}`}
        onClick={() => void handleWebUiHostUpdate()}
      >
        {label}
      </Button>
    );
  }

  return <ServerUpdateAction {...machine} label={label} />;
}
