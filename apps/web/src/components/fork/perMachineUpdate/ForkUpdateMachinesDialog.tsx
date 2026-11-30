/**
 * Fork: per-machine Update buttons in the sidebar update dialog alongside "Update all".
 * Preserves upstream's table layout, focus behavior, and running-thread warnings while letting
 * the user update any single machine independently without restarting others, and ensuring the
 * UI-hosting machine warns first when updated alone or updates last in "Update all".
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this dialog extension is the fork's own and its new text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import { EnvironmentId } from "@t3tools/contracts";
import { Atom } from "effect/reactivity";
import { ChevronRightIcon } from "lucide-react";
import { msg, T, useGT, useMessages } from "gt-react";
import { Fragment, type RefObject, useRef, useState } from "react";

import { APP_VERSION } from "~/branding";
import { isElectron } from "~/env";
import { useDesktopUpdateState } from "~/state/desktopUpdate";
import { environmentIdsKey } from "~/state/environmentAtomList";
import { useEnvironments } from "~/state/environments";
import { environmentUpdateStatesAtom, serverEnvironment } from "~/state/server";
import { environmentSessionStatesAtom } from "~/state/session";
import { environmentThreadShells } from "~/state/threads";
import { useAtomCommand } from "~/state/use-atom-command";
import {
  getDesktopUpdateDownloadedVersion,
  resolveDesktopUpdateButtonAction,
} from "../../desktopUpdate.logic";
import {
  getProviderUpdateRunToastView,
  type ProviderUpdateRun,
} from "../../ProviderUpdateLaunchNotification.logic";
import { useProviderUpdates } from "../../ProviderUpdatesAction";
import {
  canUpdateServer,
  ServerUpdateAction,
  ServerUpdateProgress,
  type ServerUpdateTarget,
  useServerUpdate,
} from "../../ServerUpdateAction";
import { downloadLocalUpdate, installLocalUpdate } from "../../sidebar/SidebarUpdatePill";
import type { RestartingMachine, UpdateEverythingRow } from "../../sidebar/updateEverything.logic";
import { waitForServerUpdateHandoff } from "../../sidebar/updateEverythingRun";
import {
  AlertDialog,
  AlertDialogClose,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogPopup,
  AlertDialogTitle,
} from "../../ui/alert-dialog";
import { Button } from "../../ui/button";
import { Collapsible, CollapsiblePanel, CollapsibleTrigger } from "../../ui/collapsible";
import { MiddleTruncate } from "../../ui/middle-truncate";
import { ScrollArea } from "../../ui/scroll-area";
import { stackedThreadToast, toastManager } from "../../ui/toast";
import {
  buildRemoteDesktopConfirmMessage,
  buildUiHostConfirmMessage,
  isUiHostEnvironment,
  isUiHostRow,
  planUpdateAllOrder,
  resolveMachineRowActionState,
  resolveRowServerTarget,
  resolveSkippedManualTarget,
} from "./perMachineUpdate.logic";

const isRunning = (status: string) =>
  status === "preparing" || status === "starting" || status === "running";

const runningThreadCountAtom = Atom.family((environmentIds: string) =>
  Atom.make((get) =>
    environmentIds
      .split("\n")
      .filter((id) => id !== "")
      .reduce(
        (count, id) =>
          count +
          get(environmentThreadShells.environmentThreadsAtom(EnvironmentId.make(id))).filter(
            (thread) => isRunning(thread.status),
          ).length,
        0,
      ),
  ).pipe(Atom.withLabel(`fork-per-machine-update-running-threads:${environmentIds}`)),
);

export interface ForkUpdateMachinesDialogProps {
  readonly open: boolean;
  readonly onOpenChange: (open: boolean) => void;
  readonly cancelRef: RefObject<HTMLButtonElement | null>;
  readonly version: string | null;
  readonly providerCount: number;
  readonly rows: ReadonlyArray<UpdateEverythingRow>;
  readonly restarts: ReadonlyArray<RestartingMachine>;
  readonly onConfirm: () => void;
  readonly title?: string;
  readonly confirmLabel?: string;
  readonly notes?: ReadonlyArray<string>;
  readonly disabledReason?: string | null;
  readonly busy?: boolean;
  readonly checking?: boolean;
}

export function Dialog({
  open,
  onOpenChange,
  cancelRef,
  ...content
}: ForkUpdateMachinesDialogProps) {
  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      {/* Refocusing the trigger after a pointer close shows its focus ring and opens its tooltip. */}
      <AlertDialogPopup
        className="sm:max-w-2xl"
        initialFocus={cancelRef}
        finalFocus={(closeType) => closeType === "keyboard"}
      >
        <ForkUpdateMachinesDialogContent
          {...content}
          cancelRef={cancelRef}
          onClose={() => onOpenChange(false)}
        />
      </AlertDialogPopup>
    </AlertDialog>
  );
}

const APP_LABELS = {
  "this-app": msg("This app"),
  server: msg("Server"),
  "desktop-app": msg("Desktop app"),
} as const;

interface PendingConfirm {
  readonly key: string;
  readonly label: string;
  readonly message: string;
  readonly confirmText: string;
  readonly run: () => Promise<void>;
}

function ForkUpdateMachinesDialogContent({
  version,
  providerCount,
  rows,
  restarts,
  onConfirm,
  cancelRef,
  onClose,
  confirmLabel,
  notes = [],
  disabledReason = null,
  busy = false,
  checking = false,
}: Omit<ForkUpdateMachinesDialogProps, "open" | "onOpenChange" | "title"> & {
  readonly onClose: () => void;
}) {
  const gt = useGT();
  const m = useMessages();
  const { environments } = useEnvironments();
  const desktopState = useDesktopUpdateState();
  const desktopAction = desktopState ? resolveDesktopUpdateButtonAction(desktopState) : "none";
  const localUpdateVersion =
    desktopState && desktopAction !== "none"
      ? getDesktopUpdateDownloadedVersion(desktopState)
      : null;
  const targetVersion = version ?? localUpdateVersion ?? APP_VERSION;

  const environmentIds = environmentIdsKey(environments.map(({ environmentId }) => environmentId));
  const sessionStates = useAtomValue(environmentSessionStatesAtom(environmentIds));
  const updateStates = useAtomValue(environmentUpdateStatesAtom(environmentIds));
  const canMaintainById = new Map(
    environments.map((env, index) => [env.environmentId, canUpdateServer(sessionStates[index]!)]),
  );
  const updateStateById = new Map(
    environments.map((env, index) => [env.environmentId, updateStates[index]!]),
  );

  const providerUpdates = useProviderUpdates();
  const providersByEnvId = new Map(
    providerUpdates.machines.map((machine) => [machine.environmentId, machine] as const),
  );
  const updateServer = useServerUpdate();
  const updateProvider = useAtomCommand(serverEnvironment.updateProvider, {
    reportFailure: false,
  });

  const [updatingProvidersIds, setUpdatingProvidersIds] = useState<ReadonlySet<EnvironmentId>>(
    () => new Set(),
  );
  const [completedKeys, setCompletedKeys] = useState<ReadonlySet<string>>(() => new Set());
  const [isUpdatingLocal, setIsUpdatingLocal] = useState(false);
  const [isRunningWebAll, setIsRunningWebAll] = useState(false);
  const [pendingConfirm, setPendingConfirm] = useState<PendingConfirm | null>(null);
  const inFlightKeysRef = useRef(new Set<string>());

  const stopped = useAtomValue(
    runningThreadCountAtom(
      restarts
        .filter((machine) => !machine.continuesThreads)
        .map((machine) => machine.environmentId)
        .join("\n"),
    ),
  );
  const continuing = useAtomValue(
    runningThreadCountAtom(
      restarts
        .filter((machine) => machine.continuesThreads)
        .map((machine) => machine.environmentId)
        .join("\n"),
    ),
  );
  const running = stopped + continuing;
  const restarting = new Set(restarts.map((machine) => machine.environmentId));
  const updating = rows.filter((row) => row.app !== null || row.providers.length > 0);
  const skipped = rows.filter((row) => row.skipped !== null);

  const uiHostEnv = environments.find((env) => isUiHostEnvironment(env, isElectron)) ?? null;
  const uiHostRunningThreads = useAtomValue(
    runningThreadCountAtom(
      isElectron
        ? environments
            .filter((env) => isUiHostEnvironment(env, true))
            .map((env) => env.environmentId)
            .join("\n")
        : (uiHostEnv?.environmentId ?? ""),
    ),
  );

  const rowEntries = updating.map((row) => {
    const key = row.environmentId ?? "this-app";
    const envId = row.environmentId;
    const isUiHost = isUiHostRow(row, environments, isElectron);
    const serverTarget = resolveRowServerTarget(
      row,
      environments,
      targetVersion,
      isElectron,
      envId !== null ? (canMaintainById.get(envId) ?? false) : false,
    );
    const serverUpdateState =
      (envId !== null ? updateStateById.get(envId) : undefined) ?? ({ status: "idle" } as const);
    const providerMachine =
      row.app === "this-app"
        ? providerUpdates.machines.find((machine) => {
            const env = environments.find((e) => e.environmentId === machine.environmentId);
            return env !== undefined && isUiHostEnvironment(env, true);
          })
        : envId !== null
          ? providersByEnvId.get(envId)
          : undefined;
    const hasProviderUpdates = providerMachine !== undefined;
    const canUpdateLocalApp =
      row.app === "this-app" &&
      typeof window !== "undefined" &&
      window.desktopBridge !== undefined &&
      desktopAction !== "none";
    const actionState = resolveMachineRowActionState({
      row,
      serverTarget,
      serverUpdateState,
      hasProviderUpdates,
      isUpdatingProviders: envId !== null && updatingProvidersIds.has(envId),
      isUpdatingLocal,
      isDownloadingLocal: desktopState?.status === "downloading",
      canUpdateLocalApp,
      isUiHost,
      completedLocally: completedKeys.has(key),
    });
    return {
      key,
      row,
      isUiHost,
      serverTarget,
      serverUpdateState,
      providerMachine,
      actionState,
    };
  });

  const readyEntries = rowEntries.filter(
    ({ actionState }) => actionState.kind === "ready" || actionState.kind === "failed",
  );
  const anyProvidersUpdating = updatingProvidersIds.size > 0;
  const anyIndividualRunning = isUpdatingLocal || isRunningWebAll || anyProvidersUpdating;

  const updateProvidersForMachine = (
    environmentId: EnvironmentId,
    label: string,
    candidates: NonNullable<(typeof rowEntries)[number]["providerMachine"]>["candidates"],
  ) => {
    setUpdatingProvidersIds((prev) => new Set(prev).add(environmentId));
    return (async () => {
      const runs = await Promise.all(
        candidates.map(async (candidate): Promise<ProviderUpdateRun> => ({
          environmentId,
          machineLabel: label,
          driver: candidate.driver,
          instanceId: candidate.instanceId,
          result: await updateProvider({
            environmentId,
            input: { provider: candidate.driver, instanceId: candidate.instanceId },
          }),
        })),
      );
      const toastView = getProviderUpdateRunToastView(runs);
      if (toastView) {
        toastManager.add(
          stackedThreadToast({
            ...toastView,
            description: <span className="whitespace-pre-line">{toastView.description}</span>,
          }),
        );
      }
      return runs;
    })().finally(() => {
      setUpdatingProvidersIds((prev) => {
        const next = new Set(prev);
        next.delete(environmentId);
        return next;
      });
    });
  };

  const runLocalAppUpdate = () => {
    const key = "this-app";
    if (inFlightKeysRef.current.has(key)) return Promise.resolve();
    inFlightKeysRef.current.add(key);
    setIsUpdatingLocal(true);
    return (async () => {
      // Update providers only on servers hosted by this desktop app, never remote machines.
      const localProviderMachines = providerUpdates.machines.filter((machine) => {
        const env = environments.find((e) => e.environmentId === machine.environmentId);
        return env !== undefined && isUiHostEnvironment(env, true);
      });
      for (const machine of localProviderMachines) {
        await updateProvidersForMachine(machine.environmentId, machine.label, machine.candidates);
      }
      const bridge = window.desktopBridge;
      if (bridge && desktopAction !== "none") {
        let ready = desktopAction === "install";
        if (desktopAction === "download") {
          ready = await downloadLocalUpdate(bridge, { notifyDownloaded: false });
        }
        if (ready) {
          await installLocalUpdate(bridge);
        }
      } else {
        setCompletedKeys((prev) => new Set(prev).add(key));
      }
    })().finally(() => {
      inFlightKeysRef.current.delete(key);
      setIsUpdatingLocal(false);
    });
  };

  const runSingleRemoteMachine = (
    key: string,
    serverTarget: ServerUpdateTarget | null,
    providerMachine: (typeof rowEntries)[number]["providerMachine"],
  ) => {
    if (inFlightKeysRef.current.has(key)) return Promise.resolve();
    inFlightKeysRef.current.add(key);
    return (async () => {
      if (providerMachine) {
        await updateProvidersForMachine(
          providerMachine.environmentId,
          providerMachine.label,
          providerMachine.candidates,
        );
      }
      if (serverTarget !== null) {
        const outcome = await updateServer(serverTarget);
        if (outcome.status === "updated") {
          setCompletedKeys((prev) => new Set(prev).add(key));
        }
      } else {
        setCompletedKeys((prev) => new Set(prev).add(key));
      }
    })().finally(() => {
      inFlightKeysRef.current.delete(key);
    });
  };

  const handleRowButtonClick = (entry: (typeof rowEntries)[number]) => {
    const { key, row, serverTarget, providerMachine, actionState } = entry;
    const execute =
      row.app === "this-app"
        ? () => runLocalAppUpdate()
        : () => runSingleRemoteMachine(key, serverTarget, providerMachine);

    if (actionState.requiresConfirm === "ui-host") {
      const otherPendingCount = readyEntries.filter((other) => other.key !== key).length;
      setPendingConfirm({
        key,
        label: row.label,
        message: buildUiHostConfirmMessage({
          label: row.label,
          isThisApp: row.app === "this-app",
          otherPendingCount,
          runningThreads: uiHostRunningThreads,
        }),
        confirmText: `Update ${row.label}`,
        run: execute,
      });
      return;
    }

    if (actionState.requiresConfirm === "remote-desktop") {
      setPendingConfirm({
        key,
        label: row.label,
        message: buildRemoteDesktopConfirmMessage(row.label),
        confirmText: `Update ${row.label}`,
        run: execute,
      });
      return;
    }

    void execute();
  };

  const runWebUpdateAllWithUiHostLast = () => {
    const serverEntries = readyEntries.filter((entry) => entry.serverTarget !== null);
    const providerOnlyEntries = readyEntries.filter(
      (entry) => entry.serverTarget === null && entry.providerMachine !== undefined,
    );
    const uiHostId = uiHostEnv?.environmentId ?? null;
    const ordered = planUpdateAllOrder(
      serverEntries.map((entry) => ({
        environmentId: entry.serverTarget!.environmentId,
        entry,
      })),
      uiHostId,
    );

    if (ordered.last === null) {
      onConfirm();
      return Promise.resolve();
    }

    const lastEntry = ordered.last.entry;

    // If only the UI-hosting primary server is left, warn before restarting this page's host.
    if (ordered.first.length === 0 && providerOnlyEntries.length === 0) {
      handleRowButtonClick(lastEntry);
      return Promise.resolve();
    }

    setIsRunningWebAll(true);
    return (async () => {
      await Promise.all(
        providerOnlyEntries.map((entry) =>
          runSingleRemoteMachine(entry.key, null, entry.providerMachine),
        ),
      );
      const firstRuns = ordered.first.map(({ entry }) =>
        runSingleRemoteMachine(entry.key, entry.serverTarget, entry.providerMachine),
      );
      await Promise.all(
        ordered.first.map(({ environmentId }, index) =>
          waitForServerUpdateHandoff(environmentId, firstRuns[index]!),
        ),
      );
      await runSingleRemoteMachine(
        lastEntry.key,
        lastEntry.serverTarget,
        lastEntry.providerMachine,
      );
      onClose();
    })().finally(() => {
      setIsRunningWebAll(false);
    });
  };

  const handleUpdateAll = () => {
    setPendingConfirm(null);
    if (!isElectron && uiHostEnv !== null) {
      const includesUiHost = readyEntries.some(
        (entry) => entry.serverTarget?.environmentId === uiHostEnv.environmentId,
      );
      if (includesUiHost) {
        void runWebUpdateAllWithUiHostLast();
        return;
      }
    }
    onConfirm();
  };

  const updateAllLabel =
    confirmLabel ??
    (updating.length > 1 ? "Update all" : gt("Update", { $context: "verb, confirms the update" }));
  const updateAllDisabled =
    disabledReason !== null ||
    busy ||
    anyIndividualRunning ||
    pendingConfirm !== null ||
    (environments.length > 0 && readyEntries.length === 0);

  return (
    <>
      <AlertDialogHeader className="shrink-0">
        <AlertDialogTitle>
          {gt("{count, plural, one {Update {count} machine?} other {Update {count} machines?}}", {
            count: updating.length,
          })}
        </AlertDialogTitle>
        <AlertDialogDescription>
          {version !== null ? (
            <>
              T3 Code <span className="font-mono text-xs">{version}</span>
            </>
          ) : null}
          {version !== null && providerCount > 0 ? " · " : null}
          {providerCount > 0
            ? gt(
                "{count, plural, one {{count} provider update} other {{count} provider updates}}",
                { count: providerCount },
              )
            : null}
          {checking
            ? `${version !== null || providerCount > 0 ? " · " : ""}${gt("Checking for more…")}`
            : null}
        </AlertDialogDescription>
      </AlertDialogHeader>
      <ScrollArea scrollFade>
        <div className="flex flex-col gap-3 px-6 pb-4">
          {notes.map((note) => (
            <p key={note} className="text-muted-foreground text-sm">
              {note}
            </p>
          ))}
          {pendingConfirm !== null ? (
            <div
              role="alert"
              className="flex flex-col gap-2 rounded-md border border-warning/40 bg-warning/8 p-3 text-sm"
            >
              <p>{pendingConfirm.message}</p>
              <div className="flex justify-end gap-2">
                <Button size="xs" variant="outline" onClick={() => setPendingConfirm(null)}>
                  Cancel
                </Button>
                <Button
                  size="xs"
                  onClick={() => {
                    const confirm = pendingConfirm;
                    setPendingConfirm(null);
                    void confirm.run();
                  }}
                >
                  {pendingConfirm.confirmText}
                </Button>
              </div>
            </div>
          ) : null}
          {/* Machine names truncate first. Provider lists wrap between names, never inside one. */}
          <div
            role="table"
            className="grid grid-cols-[minmax(4rem,max-content)_max-content_minmax(min-content,1fr)_max-content_max-content] items-center gap-x-4 text-sm"
          >
            <div
              role="row"
              className="col-span-full grid grid-cols-subgrid border-b pb-1.5 text-muted-foreground text-xs"
            >
              <span role="columnheader">
                <T>Machine</T>
              </span>
              <span role="columnheader">T3 Code</span>
              <span role="columnheader">
                <T>Providers</T>
              </span>
              <span role="columnheader" />
              <span role="columnheader" className="sr-only">
                Action
              </span>
            </div>
            {rowEntries.map((entry) => {
              const { key, row, isUiHost, serverUpdateState, actionState } = entry;
              return (
                <div
                  key={key}
                  role="row"
                  className="col-span-full grid grid-cols-subgrid items-center border-b border-border/50 py-1.5 last:border-b-0"
                >
                  <span role="cell" className="max-w-32 min-w-0">
                    <span className="sr-only">{row.label}</span>
                    <MiddleTruncate value={row.label} aria-hidden />
                  </span>
                  <span role="cell">
                    {row.app !== null ? m(APP_LABELS[row.app]) : null}
                    {row.app === null && row.skipped !== null ? (
                      <span className="text-muted-foreground">
                        <T>Skipped</T>
                      </span>
                    ) : null}
                    {row.app === "this-app" ? (
                      <span className="block text-muted-foreground text-xs">
                        <T>restarts last</T>
                      </span>
                    ) : isUiHost ? (
                      <span className="block text-muted-foreground text-xs">
                        hosts this UI · restarts last
                      </span>
                    ) : null}
                  </span>
                  <span role="cell">
                    {row.providers.map((provider, index) => (
                      <Fragment key={provider}>
                        <span className="whitespace-nowrap">{provider}</span>
                        {index < row.providers.length - 1 ? ", " : null}
                      </Fragment>
                    ))}
                  </span>
                  <span role="cell" className="text-right">
                    {row.environmentId !== null && restarting.has(row.environmentId) ? (
                      <RunningThreads environmentId={row.environmentId} />
                    ) : null}
                  </span>
                  <span role="cell" className="flex items-center justify-end gap-2">
                    {actionState.kind === "running-local" ? (
                      <span className="text-muted-foreground text-xs">
                        {desktopState?.status === "downloading" &&
                        desktopState.downloadPercent !== null
                          ? `Downloading ${Math.floor(desktopState.downloadPercent)}%`
                          : "Updating…"}
                      </span>
                    ) : actionState.kind === "running-providers" ? (
                      <span className="text-muted-foreground text-xs">Updating providers…</span>
                    ) : actionState.kind === "running-server" &&
                      serverUpdateState.status === "running" ? (
                      <ServerUpdateProgress state={serverUpdateState} />
                    ) : actionState.kind === "done" ? (
                      <span className="text-muted-foreground text-xs">Updated</span>
                    ) : actionState.buttonLabel !== null ? (
                      <>
                        {actionState.kind === "failed" && serverUpdateState.status === "failed" ? (
                          <ServerUpdateProgress state={serverUpdateState} />
                        ) : null}
                        <Button
                          size="xs"
                          variant="outline"
                          disabled={busy || isRunningWebAll}
                          aria-label={`${actionState.buttonLabel} ${row.label}`}
                          onClick={() => handleRowButtonClick(entry)}
                        >
                          {actionState.buttonLabel}
                        </Button>
                      </>
                    ) : actionState.kind === "failed" && serverUpdateState.status === "failed" ? (
                      <ServerUpdateProgress state={serverUpdateState} />
                    ) : null}
                  </span>
                </div>
              );
            })}
          </div>
          {skipped.length > 0 ? (
            <Collapsible>
              <CollapsibleTrigger className="flex items-center gap-1 text-muted-foreground text-xs hover:text-foreground data-panel-open:[&_svg]:rotate-90">
                <ChevronRightIcon className="size-3.5 transition-transform" aria-hidden />
                {gt("{count, plural, one {{count} skipped} other {{count} skipped}}", {
                  count: skipped.length,
                })}
              </CollapsibleTrigger>
              <CollapsiblePanel>
                <div className="grid grid-cols-[minmax(0,max-content)_1fr_max-content] items-center gap-x-3 gap-y-1 pt-1.5 ps-4.5 text-muted-foreground text-xs">
                  {skipped.map((row) => {
                    const manualTarget = resolveSkippedManualTarget(
                      row,
                      environments,
                      targetVersion,
                    );
                    return (
                      <Fragment key={row.environmentId ?? "this-app"}>
                        <span className="max-w-32 min-w-0">
                          <MiddleTruncate value={row.label} />
                        </span>
                        <span className="wrap-anywhere">{row.skipped}</span>
                        <span>
                          {manualTarget !== null ? <ServerUpdateAction {...manualTarget} /> : null}
                        </span>
                      </Fragment>
                    );
                  })}
                </div>
              </CollapsiblePanel>
            </Collapsible>
          ) : null}
        </div>
      </ScrollArea>
      <AlertDialogFooter>
        {disabledReason !== null ? (
          <p className="self-center text-sm max-sm:order-1 max-sm:text-center sm:flex-1">
            {disabledReason}
          </p>
        ) : running > 0 ? (
          <p className="self-center text-muted-foreground text-sm max-sm:order-1 max-sm:text-center sm:flex-1">
            {stopped === 0
              ? gt(
                  "{count, plural, one {{count} running thread will be interrupted and can resume after the restart.} other {{count} running threads will be interrupted and can resume after the restart.}}",
                  { count: running },
                )
              : continuing === 0
                ? gt(
                    "{count, plural, one {{count} running thread will be interrupted.} other {{count} running threads will be interrupted.}}",
                    { count: running },
                  )
                : `${gt(
                    "{count, plural, one {{count} running thread will be interrupted.} other {{count} running threads will be interrupted.}}",
                    { count: running },
                  )} ${gt(
                    "{count, plural, one {{count} can resume after the restart.} other {{count} can resume after the restart.}}",
                    { count: continuing },
                  )}`}
          </p>
        ) : null}
        <AlertDialogClose ref={cancelRef} render={<Button variant="outline" disabled={busy} />}>
          <T>Cancel</T>
        </AlertDialogClose>
        <Button disabled={updateAllDisabled} onClick={handleUpdateAll}>
          {updateAllLabel}
        </Button>
      </AlertDialogFooter>
    </>
  );
}

function RunningThreads({ environmentId }: { readonly environmentId: EnvironmentId }) {
  const count = useAtomValue(runningThreadCountAtom(environmentId));
  const gt = useGT();
  return count > 0 ? (
    <span className="whitespace-nowrap text-warning">
      {gt("{count, plural, one {{count} running} other {{count} running}}", { count })}
    </span>
  ) : null;
}
