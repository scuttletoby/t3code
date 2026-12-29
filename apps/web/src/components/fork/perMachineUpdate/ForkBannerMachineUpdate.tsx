/**
 * Fork: per-machine Update/Retry button inside the auto-balance composer update banner popover.
 * Warns before restarting the web UI host with live pending/running counts and guards double-clicks.
 */
import { useAtomValue } from "@effect/atom-react";
import { managedUpdatesDenial } from "@t3tools/client-runtime/contract-labels";
import { settlePromise } from "@t3tools/client-runtime/state/runtime";
import type { ServerUpdateState } from "@t3tools/client-runtime/state/server";
import { runsNewestBuild } from "@t3tools/contracts/rpc";
import { useMessages } from "gt-react";
import { useRef, useState } from "react";

import { requestConfirmDialog } from "~/confirmDialog";
import { isElectron } from "~/env";
import { appAtomRegistry } from "~/rpc/atomRegistry";
import { environmentIdsKey } from "~/state/environmentAtomList";
import type { EnvironmentPresentation } from "~/state/environments";
import { useManagedPolicy } from "~/state/managedPolicy";
import { environmentUpdateStatesAtom } from "~/state/server";
import { environmentSession } from "~/state/session";
import { environmentThreadShells } from "~/state/threads";
import {
  buildVersionMismatchDismissalKey,
  isServerUpdateFailureDismissed,
  isVersionMismatchDismissed,
  resolveServerConfigVersionMismatch,
  resolveVersionMismatch,
} from "~/versionSkew";
import {
  canUpdateServer,
  ServerUpdateAction,
  type ServerUpdateTarget,
  useServerUpdate,
} from "../../ServerUpdateAction";
import { Button } from "../../ui/button";
import {
  buildUiHostConfirmMessage,
  countOtherBannerMachines,
  isUiHostEnvironment,
} from "./perMachineUpdate.logic";

const isThreadRunning = (status: string) =>
  status === "preparing" || status === "starting" || status === "running";

const countRunningThreads = (threads: ReadonlyArray<{ readonly status: string }>) =>
  threads.filter((thread) => isThreadRunning(thread.status)).length;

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
  const environmentIds = environmentIdsKey(environments.map(({ environmentId }) => environmentId));
  const updateStates = useAtomValue(environmentUpdateStatesAtom(environmentIds));
  const runningThreads = useAtomValue(
    environmentThreadShells.environmentThreadsAtom(machine.environmentId),
    countRunningThreads,
  );
  const pendingRef = useRef(false);
  const [isPending, setIsPending] = useState(false);

  if (!machine.remoteUpdate || !machine.connected || machine.state.status === "running") {
    return null;
  }

  const label = machine.state.status === "failed" ? "Retry" : "Update";
  const environment = environments.find((env) => env.environmentId === machine.environmentId);
  const isWebUiHost =
    !isElectron && environment !== undefined && isUiHostEnvironment(environment, false);

  if (isWebUiHost && updatesDenial === undefined) {
    const handleWebUiHostUpdate = async () => {
      if (pendingRef.current || !canUpdate) return;
      pendingRef.current = true;
      setIsPending(true);
      await settlePromise(async () => {
        const updateStateById = new Map(
          environments.map((env, index) => [env.environmentId, updateStates[index]!]),
        );
        const { otherPendingCount, otherRunningCount } = countOtherBannerMachines(
          machine.environmentId,
          environments,
          updateStateById,
          (env, state) => {
            if (state.status === "failed") {
              return !isServerUpdateFailureDismissed(state);
            }
            if (runsNewestBuild(env.serverConfig, machine.targetVersion)) return false;
            const mismatch =
              resolveServerConfigVersionMismatch(env.serverConfig, messages) ??
              resolveVersionMismatch(
                env.serverConfig?.environment.serverVersion,
                machine.targetVersion,
                messages,
              );
            if (mismatch === null) return false;
            return !isVersionMismatchDismissed(
              buildVersionMismatchDismissalKey(env.environmentId, mismatch),
            );
          },
        );
        const message = buildUiHostConfirmMessage({
          label: machine.serverLabel,
          isThisApp: false,
          otherPendingCount,
          otherRunningCount,
          runningThreads,
        });
        const dialogPromise = requestConfirmDialog(message, { initialFocus: "cancel" });
        const confirmed =
          dialogPromise !== undefined ? await dialogPromise : window.confirm(message);
        if (!confirmed) return;
        if (
          !canUpdateServer(
            appAtomRegistry.get(environmentSession.sessionStateAtom(machine.environmentId)),
          )
        ) {
          return;
        }
        await updateServer(machine);
      });
      pendingRef.current = false;
      setIsPending(false);
    };
    return (
      <Button
        size="xs"
        variant="outline"
        disabled={!canUpdate || isPending}
        aria-label={`${label} ${machine.serverLabel}`}
        onClick={() => void handleWebUiHostUpdate()}
      >
        {label}
      </Button>
    );
  }

  return <ServerUpdateAction {...machine} label={label} />;
}
