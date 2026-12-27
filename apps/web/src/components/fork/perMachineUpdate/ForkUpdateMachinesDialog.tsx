/**
 * Fork: per-machine Update buttons in the sidebar update dialog alongside "Update all".
 * Keeps active/failed/completed rows visible, blocks fleet restarts on active remotes,
 * and warns first + updates the web UI host last.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this dialog extension is the fork's own and its new text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import { settlePromise } from "@t3tools/client-runtime/state/runtime";
import { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import * as Atom from "effect/reactivity/Atom";
import { ChevronRightIcon } from "lucide-react";
import { msg, part, plural, T, useGT, useMessages } from "gt-react";
import { Fragment, type RefObject, useEffect, useRef, useState } from "react";

import { APP_VERSION } from "~/branding";
import { isElectron } from "~/env";
import { appAtomRegistry } from "~/rpc/atomRegistry";
import { useDesktopUpdateState } from "~/state/desktopUpdate";
import { environmentIdsKey } from "~/state/environmentAtomList";
import { useEnvironments } from "~/state/environments";
import { environmentPresentations } from "~/state/presentation";
import { environmentUpdateStatesAtom, serverEnvironment } from "~/state/server";
import { environmentSessionStatesAtom } from "~/state/session";
import { environmentThreadShells } from "~/state/threads";
import { useAtomCommand } from "~/state/use-atom-command";
import {
  getDesktopUpdateDownloadedVersion,
  resolveDesktopUpdateButtonAction,
} from "../../desktopUpdate.logic";
import {
  getProviderUpdateRunOutcome,
  getProviderUpdateRunToastView,
  type ProviderUpdateRun,
} from "@t3tools/client-runtime/provider-update-all";
import { useProviderUpdates } from "../../ProviderUpdatesAction";
import {
  canUpdateServer,
  ServerUpdateAction,
  ServerUpdateProgress,
  type ServerUpdateTarget,
  useServerUpdate,
} from "../../ServerUpdateAction";
import { downloadLocalUpdate, installLocalUpdate } from "../../sidebar/SidebarUpdatePill";
import {
  isServerUpdateHandedOff,
  type RestartingMachine,
  type UpdateEverythingRow,
  type UpdateRunMachine,
} from "../../sidebar/updateEverything.logic";
import {
  setUpdateEverythingRun,
  useUpdateEverythingRun,
  waitForServerUpdateHandoff,
} from "../../sidebar/updateEverythingRun";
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
import { SharedTooltipTrigger } from "../../ui/shared-tooltip";
import { stackedThreadToast, toastManager } from "../../ui/toast";
import {
  buildRemoteDesktopConfirmMessage,
  buildUiHostConfirmMessage,
  buildVisibleDialogRows,
  finishForkRunMachineProviders,
  isUiHostEnvironment,
  isUiHostRow,
  planUpdateAllOrder,
  registerForkUpdateRunMachines,
  resolveLocalGuardVersion,
  resolveMachineRowActionState,
  resolveRowServerTarget,
  resolveSkippedManualTarget,
  settleForkUpdateRunMachine,
  syncForkUpdateRunState,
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

type ProviderCandidates = ReturnType<typeof useProviderUpdates>["machines"][number]["candidates"];

interface ProviderRunTarget {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  readonly candidates: ProviderCandidates;
}

interface FailedProviderRetry extends ProviderRunTarget {
  readonly message: string;
}

type PendingConfirmTarget =
  | { readonly kind: "row"; readonly key: string }
  | { readonly kind: "web-update-all" };

function collectUpdatingRowsMap(
  rows: ReadonlyArray<UpdateEverythingRow>,
): ReadonlyMap<string, UpdateEverythingRow> {
  const next = new Map<string, UpdateEverythingRow>();
  for (const row of rows) {
    if (row.app !== null || row.providers.length > 0) {
      next.set(row.environmentId ?? "this-app", row);
    }
  }
  return next;
}

function mergeUpdatingRows(
  previous: ReadonlyMap<string, UpdateEverythingRow>,
  rows: ReadonlyArray<UpdateEverythingRow>,
): ReadonlyMap<string, UpdateEverythingRow> {
  let next: Map<string, UpdateEverythingRow> | null = null;
  for (const row of rows) {
    if (row.app === null && row.providers.length === 0) continue;
    const key = row.environmentId ?? "this-app";
    const existing = previous.get(key);
    const merged: UpdateEverythingRow = {
      environmentId: row.environmentId,
      label: row.label,
      app: row.app ?? existing?.app ?? null,
      skipped: row.skipped,
      providers: row.providers.length > 0 ? row.providers : (existing?.providers ?? []),
    };
    if (
      existing === undefined ||
      existing.label !== merged.label ||
      existing.app !== merged.app ||
      existing.providers.length !== merged.providers.length
    ) {
      next ??= new Map(previous);
      next.set(key, merged);
    }
  }
  return next ?? previous;
}

const LOCAL_APP_IN_FLIGHT_KEY = "__this-app__";

let forkRunOwned = false;

function releaseForkRunOwnership(): void {
  forkRunOwned = false;
}

function reconcileForkRunOwnership(
  run: ReturnType<typeof useUpdateEverythingRun>,
  isDesktop: boolean,
  localGuardVersion: string | null,
): void {
  if (!forkRunOwned) return;
  if (run === null) {
    forkRunOwned = false;
    return;
  }
  const next = syncForkUpdateRunState(run, { isDesktop, localGuardVersion });
  if (next !== run) {
    setUpdateEverythingRun((current) => {
      const synced = syncForkUpdateRunState(current, {
        isDesktop,
        localGuardVersion,
      });
      if (synced === null) forkRunOwned = false;
      return synced;
    });
  }
}

function isDesktopRuntime(): boolean {
  return isElectron || (typeof window !== "undefined" && window.desktopBridge !== undefined);
}

function registerTrackedRunMachines(
  machines: ReadonlyArray<Omit<UpdateRunMachine, "startedAt">>,
  localGuardVersion: string | null,
): void {
  if (machines.length === 0) return;
  forkRunOwned = true;
  const startedAt = Date.now();
  const stamped: UpdateRunMachine[] = machines.map((machine) => ({ ...machine, startedAt }));
  setUpdateEverythingRun((current) =>
    registerForkUpdateRunMachines(current, stamped, localGuardVersion),
  );
}

function settleTrackedRunMachine(input: {
  readonly environmentId: EnvironmentId;
  readonly failure: string | null;
  readonly serverUpdated?: boolean;
  readonly providerFailure?: string | null;
  readonly preventCapsuleRetry?: boolean;
}): void {
  setUpdateEverythingRun((current) => {
    const next = settleForkUpdateRunMachine(current, input);
    if (next === null) forkRunOwned = false;
    return next;
  });
}

function waitForExistingServerHandoff(environmentId: EnvironmentId): Promise<void> {
  return new Promise((resolve) => {
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      queueMicrotask(() => unsubscribe());
      resolve();
    };
    const unsubscribe = appAtomRegistry.subscribe(
      serverEnvironment.updateStateAtom(environmentId),
      (state) => {
        if (state.status !== "running" || isServerUpdateHandedOff(state)) finish();
      },
      { immediate: true },
    );
  });
}

function waitForExistingServerCompletion(
  environmentId: EnvironmentId,
): Promise<
  { readonly status: "updated" } | { readonly status: "failed"; readonly message: string }
> {
  return new Promise((resolve) => {
    let done = false;
    const finish = (
      result:
        | { readonly status: "updated" }
        | { readonly status: "failed"; readonly message: string },
    ) => {
      if (done) return;
      done = true;
      queueMicrotask(() => unsubscribe());
      resolve(result);
    };
    const unsubscribe = appAtomRegistry.subscribe(
      serverEnvironment.updateStateAtom(environmentId),
      (state) => {
        if (state.status === "running") return;
        if (state.status === "failed") {
          finish({ status: "failed", message: state.message });
          return;
        }
        finish({ status: "updated" });
      },
      { immediate: true },
    );
  });
}

function collectLiveRemoteEnvironmentIds(
  excludedEnvironmentId: EnvironmentId | null,
  fallbackRemoteIds: ReadonlyArray<EnvironmentId>,
): ReadonlyArray<EnvironmentId> {
  const ids = new Set<EnvironmentId>(fallbackRemoteIds);
  const presentations = appAtomRegistry.get(environmentPresentations.presentationsAtom);
  if (presentations instanceof Map) {
    for (const envId of presentations.keys()) {
      ids.add(envId);
    }
  }
  if (excludedEnvironmentId !== null) {
    ids.delete(excludedEnvironmentId);
  }
  return [...ids];
}

async function waitForAllLiveRemoteHandoffs(
  excludedEnvironmentId: EnvironmentId | null,
  fallbackRemoteIds: ReadonlyArray<EnvironmentId>,
): Promise<void> {
  while (true) {
    const remoteIds = collectLiveRemoteEnvironmentIds(excludedEnvironmentId, fallbackRemoteIds);
    const activeBeforeHandoff = remoteIds.filter((envId) => {
      const state = appAtomRegistry.get(serverEnvironment.updateStateAtom(envId));
      return state.status === "running" && !isServerUpdateHandedOff(state);
    });
    if (activeBeforeHandoff.length === 0) return;
    await Promise.all(activeBeforeHandoff.map((envId) => waitForExistingServerHandoff(envId)));
  }
}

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
  const isDesktop = isDesktopRuntime();
  const run = useUpdateEverythingRun();
  const desktopState = useDesktopUpdateState();
  const desktopAction = desktopState ? resolveDesktopUpdateButtonAction(desktopState) : "none";
  const localGuardVersion = resolveLocalGuardVersion(isDesktop, desktopState, desktopAction);

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- Syncs the external appAtomRegistry updateEverythingRun atom when upstream SidebarUpdateCapsule actions (Dismiss/Retry) or background desktop download transitions settle a fork-owned run while the dialog is closed.
  useEffect(() => {
    reconcileForkRunOwnership(run, isDesktop, localGuardVersion);
  }, [run, isDesktop, localGuardVersion]);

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
  const isDesktop = isDesktopRuntime();
  const desktopState = useDesktopUpdateState();
  const desktopAction = desktopState ? resolveDesktopUpdateButtonAction(desktopState) : "none";
  const localUpdateVersion =
    desktopState && desktopAction !== "none"
      ? getDesktopUpdateDownloadedVersion(desktopState)
      : null;
  const localGuardVersion = resolveLocalGuardVersion(isDesktop, desktopState, desktopAction);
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

  const [syncedRows, setSyncedRows] = useState(rows);
  const [rememberedRows, setRememberedRows] = useState<ReadonlyMap<string, UpdateEverythingRow>>(
    () => collectUpdatingRowsMap(rows),
  );
  if (syncedRows !== rows) {
    setSyncedRows(rows);
    const merged = mergeUpdatingRows(rememberedRows, rows);
    if (merged !== rememberedRows) {
      setRememberedRows(merged);
    }
  }

  const [updatingProvidersIds, setUpdatingProvidersIds] = useState<ReadonlySet<EnvironmentId>>(
    () => new Set(),
  );
  const [runningServerKeys, setRunningServerKeys] = useState<ReadonlySet<string>>(() => new Set());
  const [completedKeys, setCompletedKeys] = useState<ReadonlySet<string>>(() => new Set());
  const [completedServerKeys, setCompletedServerKeys] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  /** Of the completed ones: the machines whose update found nothing newer, so they did not change. */
  const [nothingNewerKeys, setNothingNewerKeys] = useState<ReadonlySet<string>>(() => new Set());
  const [failedProvidersByKey, setFailedProvidersByKey] = useState<
    ReadonlyMap<string, FailedProviderRetry>
  >(() => new Map());
  const [failedServerByKey, setFailedServerByKey] = useState<ReadonlyMap<string, string>>(
    () => new Map(),
  );
  const [localFailure, setLocalFailure] = useState<string | null>(null);
  const [isUpdatingLocal, setIsUpdatingLocal] = useState(false);
  const [isRunningWebAll, setIsRunningWebAll] = useState(false);
  const [pendingConfirm, setPendingConfirm] = useState<PendingConfirmTarget | null>(null);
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
  const isDownloadingLocal = desktopState?.status === "downloading";

  const { visibleRows, skippedRows } = buildVisibleDialogRows({
    rows,
    rememberedRows,
    environments,
    updateStateById,
    updatingProvidersIds,
    runningServerKeys,
    completedKeys,
    failedProviderKeys: new Set(failedProvidersByKey.keys()),
    failedServerKeys: new Set(failedServerByKey.keys()),
    hasLocalFailure: localFailure !== null,
    isUpdatingLocal,
    isDownloadingLocal,
    isDesktop,
  });

  const uiHostEnv = environments.find((env) => isUiHostEnvironment(env, isDesktop)) ?? null;
  const uiHostRunningThreads = useAtomValue(
    runningThreadCountAtom(
      isDesktop
        ? environments
            .filter((env) => isUiHostEnvironment(env, true))
            .map((env) => env.environmentId)
            .join("\n")
        : (uiHostEnv?.environmentId ?? ""),
    ),
  );

  const rowEntries = visibleRows.map((row) => {
    const key = row.environmentId ?? "this-app";
    const envId = row.environmentId;
    const isUiHost = isUiHostRow(row, environments, isDesktop);
    const serverCompletedLocally = completedServerKeys.has(key);
    const serverTarget = resolveRowServerTarget(
      row,
      environments,
      targetVersion,
      isDesktop,
      envId !== null ? (canMaintainById.get(envId) ?? false) : false,
    );
    const effectiveServerTarget = serverCompletedLocally ? null : serverTarget;
    const serverUpdateState =
      (envId !== null ? updateStateById.get(envId) : undefined) ?? ({ status: "idle" } as const);
    const liveProviderMachine =
      row.app === "this-app"
        ? ((envId !== null ? providersByEnvId.get(envId) : undefined) ??
          (envId === null
            ? providerUpdates.machines.find((machine) => {
                const env = environments.find((e) => e.environmentId === machine.environmentId);
                return env !== undefined && isUiHostEnvironment(env, true);
              })
            : undefined))
        : envId !== null
          ? providersByEnvId.get(envId)
          : undefined;
    const failedProvider = failedProvidersByKey.get(key) ?? null;
    const providerRunTarget: ProviderRunTarget | null =
      liveProviderMachine !== undefined
        ? liveProviderMachine
        : failedProvider !== null
          ? {
              environmentId: failedProvider.environmentId,
              label: failedProvider.label,
              candidates: failedProvider.candidates,
            }
          : null;
    const failedServerMessage = failedServerByKey.get(key) ?? null;
    const canUpdateLocalApp =
      row.app === "this-app" &&
      typeof window !== "undefined" &&
      window.desktopBridge !== undefined &&
      desktopAction !== "none";
    const localProviderUpdating =
      row.app === "this-app" &&
      (envId !== null
        ? updatingProvidersIds.has(envId)
        : environments.some(
            (env) => isUiHostEnvironment(env, true) && updatingProvidersIds.has(env.environmentId),
          ));
    const actionState = resolveMachineRowActionState({
      row,
      serverTarget: effectiveServerTarget,
      serverUpdateState,
      hasProviderUpdates: liveProviderMachine !== undefined,
      isUpdatingProviders:
        localProviderUpdating || (envId !== null && updatingProvidersIds.has(envId)),
      isUpdatingLocal,
      isDownloadingLocal,
      canUpdateLocalApp,
      isUiHost,
      completedLocally: completedKeys.has(key),
      isRunningServerLocal: runningServerKeys.has(key),
      hasProviderFailure: failedProvider !== null,
      hasServerFailure: failedServerMessage !== null,
      hasLocalFailure: row.app === "this-app" && localFailure !== null,
      serverCompletedLocally,
    });
    return {
      key,
      row,
      isUiHost,
      serverTarget: effectiveServerTarget,
      serverUpdateState,
      providerRunTarget,
      failedProvider,
      failedServerMessage,
      serverCompletedLocally,
      actionState,
    };
  });

  const readyEntries = rowEntries.filter(
    ({ actionState }) => actionState.kind === "ready" || actionState.kind === "failed",
  );
  const anyProvidersUpdating = updatingProvidersIds.size > 0;
  const anyServerRunning =
    runningServerKeys.size > 0 ||
    environments.some((env) => updateStateById.get(env.environmentId)?.status === "running");
  const anyIndividualRunning =
    isUpdatingLocal ||
    isDownloadingLocal ||
    isRunningWebAll ||
    anyProvidersUpdating ||
    anyServerRunning;

  const updateProvidersForMachine = async (
    environmentId: EnvironmentId,
    label: string,
    candidates: ProviderCandidates,
  ): Promise<{
    readonly ok: boolean;
    readonly failedCandidates: ProviderCandidates;
    readonly failureMessage: string | null;
  }> => {
    setUpdatingProvidersIds((prev) => new Set(prev).add(environmentId));
    let runs: ProviderUpdateRun[] = [];
    await settlePromise(async () => {
      runs = await Promise.all(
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
    });
    setUpdatingProvidersIds((prev) => {
      const next = new Set(prev);
      next.delete(environmentId);
      return next;
    });

    const failedCandidates: Array<ProviderCandidates[number]> = [];
    const failureLines: string[] = [];
    for (let index = 0; index < candidates.length; index++) {
      const candidate = candidates[index]!;
      const run = runs[index];
      if (!run) {
        failedCandidates.push(candidate);
        failureLines.push(`${label}: Provider update failed.`);
        continue;
      }
      const outcome = getProviderUpdateRunOutcome(run);
      if (outcome.status !== "updated") {
        failedCandidates.push(candidate);
        failureLines.push(
          outcome.status === "failed" ? outcome.line : `${label}: Provider update interrupted.`,
        );
      }
    }
    return {
      ok: failedCandidates.length === 0,
      failedCandidates,
      failureMessage: failureLines.length > 0 ? failureLines.join("\n") : null,
    };
  };

  const runLocalAppUpdate = async (
    rowKey: string,
    rowEnvId: EnvironmentId | null,
  ): Promise<boolean> => {
    if (inFlightKeysRef.current.has(LOCAL_APP_IN_FLIGHT_KEY)) return false;
    inFlightKeysRef.current.add(LOCAL_APP_IN_FLIGHT_KEY);
    setIsUpdatingLocal(true);
    setLocalFailure(null);
    let ok = true;
    const settled = await settlePromise(async () => {
      // Update providers only on servers hosted by this desktop app, never remote machines.
      const localProviderMachines: Array<ProviderRunTarget> = providerUpdates.machines.filter(
        (machine) => {
          if (rowEnvId !== null) return machine.environmentId === rowEnvId;
          const env = environments.find((e) => e.environmentId === machine.environmentId);
          return env !== undefined && isUiHostEnvironment(env, true);
        },
      );
      const savedLocalFailure = failedProvidersByKey.get(rowKey);
      if (localProviderMachines.length === 0 && savedLocalFailure !== undefined) {
        localProviderMachines.push({
          environmentId: savedLocalFailure.environmentId,
          label: savedLocalFailure.label,
          candidates: savedLocalFailure.candidates,
        });
      }
      setFailedProvidersByKey((prev) => {
        if (!prev.has(rowKey)) return prev;
        const next = new Map(prev);
        next.delete(rowKey);
        return next;
      });
      let allProvidersOk = true;
      for (const machine of localProviderMachines) {
        const result = await updateProvidersForMachine(
          machine.environmentId,
          machine.label,
          machine.candidates,
        );
        if (!result.ok) {
          allProvidersOk = false;
          ok = false;
          setFailedProvidersByKey((prev) => {
            const next = new Map(prev);
            next.set(rowKey, {
              environmentId: machine.environmentId,
              label: machine.label,
              candidates: result.failedCandidates,
              message: result.failureMessage ?? "Provider update failed.",
            });
            return next;
          });
        }
      }
      const bridge = window.desktopBridge;
      if (bridge && desktopAction !== "none") {
        // The installer must stay on the version this download fetched (or the one already ready).
        const ready =
          desktopAction === "download"
            ? await downloadLocalUpdate(bridge, { notifyDownloaded: false })
            : localUpdateVersion;
        if (ready === null) {
          ok = false;
          setLocalFailure("Could not download update.");
          return;
        }
        const installed = await installLocalUpdate(bridge, ready);
        if (!installed) {
          ok = false;
          setLocalFailure("Could not install update.");
        }
      } else if (allProvidersOk) {
        setCompletedKeys((prev) => new Set(prev).add(rowKey));
      }
    });
    inFlightKeysRef.current.delete(LOCAL_APP_IN_FLIGHT_KEY);
    setIsUpdatingLocal(false);
    return settled._tag === "Success" && ok;
  };

  const runSingleRemoteMachine = async (
    key: string,
    label: string,
    serverTarget: ServerUpdateTarget | null,
    providerRunTarget: ProviderRunTarget | null,
    {
      registerInBatch = true,
      preventCapsuleRetry = false,
      beforeServerStart,
    }: {
      readonly registerInBatch?: boolean;
      readonly preventCapsuleRetry?: boolean;
      readonly beforeServerStart?: () => Promise<void>;
    } = {},
  ): Promise<{
    readonly ok: boolean;
    readonly serverOk: boolean;
    readonly providersOk: boolean;
  }> => {
    if (inFlightKeysRef.current.has(key)) {
      return { ok: false, serverOk: false, providersOk: false };
    }
    inFlightKeysRef.current.add(key);
    const trackedEnvId = serverTarget?.environmentId ?? providerRunTarget?.environmentId ?? null;
    if (registerInBatch && trackedEnvId !== null) {
      registerTrackedRunMachines(
        [
          {
            environmentId: trackedEnvId,
            label,
            updatesProviders: providerRunTarget !== null,
            server: serverTarget,
            handedOffVersion: null,
            result: null,
            failure: null,
            providerFailure: null,
          },
        ],
        localGuardVersion,
      );
    }

    let providersOk = true;
    let providerFailure: string | null = null;
    let serverOk = true;
    let serverFailure: string | null = null;
    let serverUpdated = false;

    const settled = await settlePromise(async () => {
      if (providerRunTarget !== null) {
        setFailedProvidersByKey((prev) => {
          if (!prev.has(key)) return prev;
          const next = new Map(prev);
          next.delete(key);
          return next;
        });
        const providerResult = await updateProvidersForMachine(
          providerRunTarget.environmentId,
          providerRunTarget.label,
          providerRunTarget.candidates,
        );
        providersOk = providerResult.ok;
        providerFailure = providerResult.failureMessage;
        if (!providerResult.ok) {
          setFailedProvidersByKey((prev) => {
            const next = new Map(prev);
            next.set(key, {
              environmentId: providerRunTarget.environmentId,
              label: providerRunTarget.label,
              candidates: providerResult.failedCandidates,
              message: providerResult.failureMessage ?? "Provider update failed.",
            });
            return next;
          });
        }
        if (serverTarget !== null && trackedEnvId !== null) {
          setUpdateEverythingRun((run) => finishForkRunMachineProviders(run, trackedEnvId));
        }
      }

      if (serverTarget !== null) {
        if (beforeServerStart) {
          await beforeServerStart();
        }
        setFailedServerByKey((prev) => {
          if (!prev.has(key)) return prev;
          const next = new Map(prev);
          next.delete(key);
          return next;
        });
        setRunningServerKeys((prev) => new Set(prev).add(key));
        const outcome = await updateServer(serverTarget);
        if (outcome.status === "updated") {
          if ("nothingNewer" in outcome) setNothingNewerKeys((prev) => new Set(prev).add(key));
          serverOk = true;
          serverUpdated = true;
          setCompletedServerKeys((prev) => new Set(prev).add(key));
        } else if (outcome.status === "skipped") {
          const liveState = appAtomRegistry.get(
            serverEnvironment.updateStateAtom(serverTarget.environmentId),
          );
          if (liveState.status === "running") {
            const externalOutcome = await waitForExistingServerCompletion(
              serverTarget.environmentId,
            );
            if (externalOutcome.status === "updated") {
              serverOk = true;
              serverUpdated = true;
              setCompletedServerKeys((prev) => new Set(prev).add(key));
            } else {
              serverOk = false;
              serverFailure = externalOutcome.message;
              setFailedServerByKey((prev) => {
                const next = new Map(prev);
                next.set(key, serverFailure!);
                return next;
              });
            }
          } else {
            serverOk = false;
            serverFailure = "Could not start the update.";
            setFailedServerByKey((prev) => {
              const next = new Map(prev);
              next.set(key, serverFailure!);
              return next;
            });
          }
        } else if (outcome.status === "failed") {
          serverOk = false;
          serverFailure = outcome.message;
          setFailedServerByKey((prev) => {
            const next = new Map(prev);
            next.set(key, serverFailure!);
            return next;
          });
        }
        setRunningServerKeys((prev) => {
          if (!prev.has(key)) return prev;
          const next = new Set(prev);
          next.delete(key);
          return next;
        });
      }

      if (providersOk && serverOk) {
        setCompletedKeys((prev) => new Set(prev).add(key));
      }
      if (trackedEnvId !== null) {
        settleTrackedRunMachine({
          environmentId: trackedEnvId,
          failure: serverFailure ?? providerFailure,
          serverUpdated,
          providerFailure,
          preventCapsuleRetry,
        });
      }
    });

    if (settled._tag === "Failure") {
      serverOk = false;
      if (trackedEnvId !== null) {
        settleTrackedRunMachine({
          environmentId: trackedEnvId,
          failure: "Update failed.",
          preventCapsuleRetry,
        });
      }
    }

    inFlightKeysRef.current.delete(key);
    setRunningServerKeys((prev) => {
      if (!prev.has(key)) return prev;
      const next = new Set(prev);
      next.delete(key);
      return next;
    });
    return { ok: settled._tag === "Success" && providersOk && serverOk, serverOk, providersOk };
  };

  const executeRowEntry = (entry: (typeof rowEntries)[number]) => {
    if (entry.row.app === "this-app") {
      void runLocalAppUpdate(entry.key, entry.row.environmentId);
      return;
    }
    void runSingleRemoteMachine(
      entry.key,
      entry.row.label,
      entry.serverTarget,
      entry.providerRunTarget,
      { preventCapsuleRetry: !isDesktop && entry.isUiHost },
    );
  };

  const handleRowButtonClick = (entry: (typeof rowEntries)[number]) => {
    if (entry.actionState.requiresConfirm !== null) {
      setPendingConfirm({ kind: "row", key: entry.key });
      return;
    }
    executeRowEntry(entry);
  };

  const webBatchPlan = (() => {
    if (isDesktop || uiHostEnv === null) return null;
    const serverEntries = readyEntries.filter((entry) => entry.serverTarget !== null);
    const providerOnlyEntries = readyEntries.filter(
      (entry) => entry.serverTarget === null && entry.providerRunTarget !== null,
    );
    const ordered = planUpdateAllOrder(
      serverEntries.map((entry) => ({
        environmentId: entry.serverTarget!.environmentId,
        entry,
      })),
      uiHostEnv.environmentId,
    );
    if (ordered.last === null) return null;
    return { ordered, providerOnlyEntries, lastEntry: ordered.last.entry };
  })();

  const runWebUpdateAllWithUiHostLast = async () => {
    if (webBatchPlan === null || anyServerRunning) return;
    const { ordered, providerOnlyEntries, lastEntry } = webBatchPlan;
    const uiHostEnvironmentId = lastEntry.serverTarget!.environmentId;
    const batchMachines: Array<Omit<UpdateRunMachine, "startedAt">> = [
      ...providerOnlyEntries.map((entry) => ({
        environmentId: entry.providerRunTarget!.environmentId,
        label: entry.row.label,
        updatesProviders: true,
        server: null,
        handedOffVersion: null,
        result: null,
        failure: null,
        providerFailure: null,
      })),
      ...ordered.first.map(({ entry }) => ({
        environmentId: entry.serverTarget!.environmentId,
        label: entry.row.label,
        updatesProviders: entry.providerRunTarget !== null,
        server: entry.serverTarget,
        handedOffVersion: null,
        result: null,
        failure: null,
        providerFailure: null,
      })),
      {
        environmentId: uiHostEnvironmentId,
        label: lastEntry.row.label,
        updatesProviders: lastEntry.providerRunTarget !== null,
        server: lastEntry.serverTarget,
        handedOffVersion: null,
        result: null,
        failure: null,
        providerFailure: null,
      },
    ];
    registerTrackedRunMachines(batchMachines, null);

    const fallbackRemoteIds = [
      ...new Set([
        ...environments
          .filter((env) => env.environmentId !== uiHostEnvironmentId)
          .map((env) => env.environmentId),
        ...ordered.first.map(({ environmentId }) => environmentId),
      ]),
    ];

    setIsRunningWebAll(true);
    let allSucceeded = false;
    const settled = await settlePromise(async () => {
      const providerResults = await Promise.all(
        providerOnlyEntries.map((entry) =>
          runSingleRemoteMachine(entry.key, entry.row.label, null, entry.providerRunTarget, {
            registerInBatch: false,
          }),
        ),
      );
      const firstRuns = ordered.first.map(({ entry }) =>
        runSingleRemoteMachine(
          entry.key,
          entry.row.label,
          entry.serverTarget,
          entry.providerRunTarget,
          { registerInBatch: false },
        ),
      );
      await Promise.all(
        ordered.first.map(({ environmentId }, index) =>
          waitForServerUpdateHandoff(environmentId, firstRuns[index]!),
        ),
      );
      await waitForAllLiveRemoteHandoffs(uiHostEnvironmentId, fallbackRemoteIds);
      const lastResult = await runSingleRemoteMachine(
        lastEntry.key,
        lastEntry.row.label,
        lastEntry.serverTarget,
        lastEntry.providerRunTarget,
        {
          registerInBatch: false,
          preventCapsuleRetry: true,
          beforeServerStart: () =>
            waitForAllLiveRemoteHandoffs(uiHostEnvironmentId, fallbackRemoteIds),
        },
      );
      const firstResults = await Promise.all(firstRuns);
      allSucceeded =
        lastResult.ok &&
        providerResults.every((result) => result.ok) &&
        firstResults.every((result) => result.ok);
    });
    if (settled._tag === "Failure") {
      for (const machine of batchMachines) {
        settleTrackedRunMachine({
          environmentId: machine.environmentId,
          failure: "Update failed.",
          preventCapsuleRetry: machine.environmentId === uiHostEnvironmentId,
        });
      }
    }
    setIsRunningWebAll(false);
    if (allSucceeded) {
      onClose();
    }
  };

  const runForkReadyBatch = async (
    remoteEntries: ReadonlyArray<(typeof rowEntries)[number]>,
    thisAppEntry: (typeof rowEntries)[number] | null,
  ) => {
    const providerOnlyEntries = remoteEntries.filter(
      (entry) => entry.serverTarget === null && entry.providerRunTarget !== null,
    );
    const serverEntries = remoteEntries.filter((entry) => entry.serverTarget !== null);
    const batchMachines: Array<Omit<UpdateRunMachine, "startedAt">> = [
      ...providerOnlyEntries.map((entry) => ({
        environmentId: entry.providerRunTarget!.environmentId,
        label: entry.row.label,
        updatesProviders: true,
        server: null,
        handedOffVersion: null,
        result: null,
        failure: null,
        providerFailure: null,
      })),
      ...serverEntries.map((entry) => ({
        environmentId: entry.serverTarget!.environmentId,
        label: entry.row.label,
        updatesProviders: entry.providerRunTarget !== null,
        server: entry.serverTarget,
        handedOffVersion: null,
        result: null,
        failure: null,
        providerFailure: null,
      })),
    ];
    const batchLocalGuard =
      thisAppEntry !== null ? (localUpdateVersion ?? localGuardVersion) : localGuardVersion;
    registerTrackedRunMachines(batchMachines, batchLocalGuard);

    const fallbackRemoteIds = [
      ...new Set([
        ...environments
          .filter((env) => !isUiHostEnvironment(env, isDesktop))
          .map((env) => env.environmentId),
        ...serverEntries.map((entry) => entry.serverTarget!.environmentId),
      ]),
    ];

    setIsRunningWebAll(true);
    let allSucceeded = false;
    const settled = await settlePromise(async () => {
      const providerResults = await Promise.all(
        providerOnlyEntries.map((entry) =>
          runSingleRemoteMachine(entry.key, entry.row.label, null, entry.providerRunTarget, {
            registerInBatch: false,
            preventCapsuleRetry: !isDesktop && entry.isUiHost,
          }),
        ),
      );
      const serverRuns = serverEntries.map((entry) =>
        runSingleRemoteMachine(
          entry.key,
          entry.row.label,
          entry.serverTarget,
          entry.providerRunTarget,
          {
            registerInBatch: false,
            preventCapsuleRetry: !isDesktop && entry.isUiHost,
          },
        ),
      );
      let localOk = true;
      if (thisAppEntry !== null) {
        await Promise.all(
          serverEntries.map((entry, index) =>
            waitForServerUpdateHandoff(entry.serverTarget!.environmentId, serverRuns[index]!),
          ),
        );
        await waitForAllLiveRemoteHandoffs(thisAppEntry.row.environmentId, fallbackRemoteIds);
        localOk = await runLocalAppUpdate(thisAppEntry.key, thisAppEntry.row.environmentId);
      }
      const serverResults = await Promise.all(serverRuns);
      allSucceeded =
        localOk &&
        providerResults.every((result) => result.ok) &&
        serverResults.every((result) => result.ok);
    });
    if (settled._tag === "Failure") {
      for (const machine of batchMachines) {
        settleTrackedRunMachine({
          environmentId: machine.environmentId,
          failure: "Update failed.",
        });
      }
    }
    setIsRunningWebAll(false);
    if (allSucceeded) {
      onClose();
    }
  };

  const hasForkRetryTargets = readyEntries.some(
    (entry) =>
      entry.failedProvider !== null ||
      entry.failedServerMessage !== null ||
      entry.serverCompletedLocally ||
      (entry.row.app === "this-app" && localFailure !== null),
  );

  const handleUpdateAll = () => {
    if (anyIndividualRunning) return;
    if (webBatchPlan !== null) {
      const { ordered, providerOnlyEntries, lastEntry } = webBatchPlan;
      if (ordered.first.length === 0 && providerOnlyEntries.length === 0) {
        setPendingConfirm({ kind: "row", key: lastEntry.key });
        return;
      }
      setPendingConfirm({ kind: "web-update-all" });
      return;
    }
    if (hasForkRetryTargets) {
      const thisAppEntry = readyEntries.find((entry) => entry.row.app === "this-app") ?? null;
      const remoteEntries = readyEntries.filter((entry) => entry.row.app !== "this-app");
      if (remoteEntries.length === 0 && thisAppEntry !== null) {
        if (thisAppEntry.actionState.requiresConfirm !== null) {
          setPendingConfirm({ kind: "row", key: thisAppEntry.key });
          return;
        }
        setPendingConfirm(null);
        void runLocalAppUpdate(thisAppEntry.key, thisAppEntry.row.environmentId);
        return;
      }
      setPendingConfirm(null);
      void runForkReadyBatch(remoteEntries, thisAppEntry);
      return;
    }
    releaseForkRunOwnership();
    setPendingConfirm(null);
    onConfirm();
  };

  // Resolve confirmation copy and runner from LIVE render state rather than a stale click snapshot.
  const pendingConfirmView = (() => {
    if (pendingConfirm === null) return null;
    if (pendingConfirm.kind === "row") {
      const entry = rowEntries.find((candidate) => candidate.key === pendingConfirm.key);
      if (
        entry === undefined ||
        entry.actionState.buttonLabel === null ||
        entry.actionState.requiresConfirm === null
      ) {
        return null;
      }
      if (entry.actionState.requiresConfirm === "ui-host") {
        const otherPendingCount = readyEntries.filter((other) => other.key !== entry.key).length;
        const otherRunningCount = rowEntries.filter(
          (other) =>
            other.key !== entry.key &&
            (other.actionState.kind === "running-server" ||
              other.actionState.kind === "running-providers" ||
              other.actionState.kind === "running-local"),
        ).length;
        return {
          kind: "row" as const,
          entry,
          message: buildUiHostConfirmMessage({
            label: entry.row.label,
            isThisApp: entry.row.app === "this-app",
            otherPendingCount,
            otherRunningCount,
            runningThreads: uiHostRunningThreads,
          }),
          confirmText: `${entry.actionState.buttonLabel} ${entry.row.label}`,
        };
      }
      return {
        kind: "row" as const,
        entry,
        message: buildRemoteDesktopConfirmMessage(entry.row.label),
        confirmText: `${entry.actionState.buttonLabel} ${entry.row.label}`,
      };
    }

    if (webBatchPlan === null || anyIndividualRunning) return null;
    const otherPendingCount =
      webBatchPlan.ordered.first.length + webBatchPlan.providerOnlyEntries.length;
    return {
      kind: "web-update-all" as const,
      message: buildUiHostConfirmMessage({
        label: webBatchPlan.lastEntry.row.label,
        isThisApp: false,
        otherPendingCount,
        runningThreads: uiHostRunningThreads,
        isFleetUpdateAll: true,
      }),
      confirmText: "Update all",
    };
  })();

  if (pendingConfirm !== null && pendingConfirmView === null) {
    setPendingConfirm(null);
  }

  const allReadyFailed =
    readyEntries.length > 0 &&
    readyEntries.every(({ actionState }) => actionState.kind === "failed");
  const updateAllLabel =
    confirmLabel ??
    (allReadyFailed
      ? readyEntries.length > 1
        ? "Retry all"
        : "Retry"
      : visibleRows.length > 1
        ? "Update all"
        : gt({ context: "verb, confirms the update" })`Update`);
  const updateAllDisabled =
    visibleRows.length === 0 ||
    disabledReason !== null ||
    busy ||
    anyIndividualRunning ||
    pendingConfirmView !== null ||
    (environments.length > 0 && readyEntries.length === 0);

  return (
    <>
      <AlertDialogHeader className="shrink-0">
        <AlertDialogTitle>
          {visibleRows.length === 0
            ? checking
              ? gt`Checking for updates…`
              : skippedRows.length > 0
                ? gt`Nothing to update`
                : gt`Up to date`
            : gt`${plural({ count: visibleRows.length }, { one: part`Update ${{ count: visibleRows.length }} machine?`, other: part`Update ${{ count: visibleRows.length }} machines?` })}`}
        </AlertDialogTitle>
        <AlertDialogDescription>
          {version !== null ? (
            <>
              T3 Code <span className="font-mono text-xs">{version}</span>
            </>
          ) : null}
          {version !== null && providerCount > 0 ? " · " : null}
          {providerCount > 0
            ? gt`${plural({ count: providerCount }, { one: part`${{ count: providerCount }} provider update`, other: part`${{ count: providerCount }} provider updates` })}`
            : null}
          {checking
            ? `${version !== null || providerCount > 0 ? " · " : ""}${gt`Checking for more…`}`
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
          {pendingConfirmView !== null ? (
            <div
              role="alert"
              className="flex flex-col gap-2 rounded-md border border-warning/40 bg-warning/8 p-3 text-sm"
            >
              <p>{pendingConfirmView.message}</p>
              <div className="flex justify-end gap-2">
                <Button size="xs" variant="outline" onClick={() => setPendingConfirm(null)}>
                  Cancel
                </Button>
                <Button
                  size="xs"
                  onClick={() => {
                    setPendingConfirm(null);
                    if (pendingConfirmView.kind === "row") {
                      executeRowEntry(pendingConfirmView.entry);
                    } else {
                      void runWebUpdateAllWithUiHostLast();
                    }
                  }}
                >
                  {pendingConfirmView.confirmText}
                </Button>
              </div>
            </div>
          ) : null}
          {/* Machine names truncate first. Provider lists wrap between names, never inside one. */}
          {rowEntries.length > 0 ? (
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
                const {
                  key,
                  row,
                  isUiHost,
                  serverUpdateState,
                  failedProvider,
                  failedServerMessage,
                  actionState,
                } = entry;
                const inlineFailureMessage =
                  serverUpdateState.status === "failed"
                    ? null
                    : (failedServerMessage ??
                      failedProvider?.message ??
                      (row.app === "this-app" ? localFailure : null));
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
                      ) : actionState.kind === "running-server" ? (
                        serverUpdateState.status === "running" ? (
                          <ServerUpdateProgress state={serverUpdateState} />
                        ) : (
                          <span className="text-muted-foreground text-xs">Updating…</span>
                        )
                      ) : actionState.kind === "done" ? (
                        <span className="text-muted-foreground text-xs">
                          {nothingNewerKeys.has(key) ? "Up to date" : "Updated"}
                        </span>
                      ) : actionState.buttonLabel !== null ? (
                        <>
                          {actionState.kind === "failed" &&
                          serverUpdateState.status === "failed" ? (
                            <ServerUpdateProgress state={serverUpdateState} />
                          ) : actionState.kind === "failed" && inlineFailureMessage !== null ? (
                            <SharedTooltipTrigger
                              render={
                                <span className="max-w-44 truncate text-xs text-destructive">
                                  {inlineFailureMessage}
                                </span>
                              }
                              label={inlineFailureMessage}
                            />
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
                      ) : actionState.kind === "failed" && inlineFailureMessage !== null ? (
                        <SharedTooltipTrigger
                          render={
                            <span className="max-w-44 truncate text-xs text-destructive">
                              {inlineFailureMessage}
                            </span>
                          }
                          label={inlineFailureMessage}
                        />
                      ) : null}
                    </span>
                  </div>
                );
              })}
            </div>
          ) : null}
          {skippedRows.length > 0 ? (
            <Collapsible>
              <CollapsibleTrigger className="flex items-center gap-1 text-muted-foreground text-xs hover:text-foreground data-panel-open:[&_svg]:rotate-90">
                <ChevronRightIcon className="size-3.5 transition-transform" aria-hidden />
                {gt`${plural({ count: skippedRows.length }, { one: part`${{ count: skippedRows.length }} skipped`, other: part`${{ count: skippedRows.length }} skipped` })}`}
              </CollapsibleTrigger>
              <CollapsiblePanel>
                <div className="grid grid-cols-[minmax(0,max-content)_1fr_max-content] items-center gap-x-3 gap-y-1 pt-1.5 ps-4.5 text-muted-foreground text-xs">
                  {skippedRows.map((row) => {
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
              ? gt`${plural({ count: running }, { one: part`${{ count: running }} running thread will be interrupted and can resume after the restart.`, other: part`${{ count: running }} running threads will be interrupted and can resume after the restart.` })}`
              : continuing === 0
                ? gt`${plural({ count: running }, { one: part`${{ count: running }} running thread will be interrupted.`, other: part`${{ count: running }} running threads will be interrupted.` })}`
                : `${gt`${plural({ count: running }, { one: part`${{ count: running }} running thread will be interrupted.`, other: part`${{ count: running }} running threads will be interrupted.` })}`} ${gt`${plural({ count: continuing }, { one: part`${{ count: continuing }} can resume after the restart.`, other: part`${{ count: continuing }} can resume after the restart.` })}`}`}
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
      {gt`${plural({ count: count }, { one: part`${{ count: count }} running`, other: part`${{ count: count }} running` })}`}
    </span>
  ) : null;
}
