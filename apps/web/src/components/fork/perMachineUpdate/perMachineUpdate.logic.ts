/**
 * Fork: pure rules for per-machine updates in the update dialog and composer update banner.
 * Keeps UI-host detection, per-machine target resolution, visible-row retention, confirmation
 * warnings, and web "Update all" ordering (UI-hosting primary server last) in one testable place.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this fork add-on is English only; upstream's translation catalogs hold no fork keys. */
import type { ServerUpdateState } from "@t3tools/client-runtime/state/server";
import type { DesktopUpdateState, EnvironmentId } from "@t3tools/contracts";
import { managedUpdatesDenial } from "@t3tools/client-runtime/contract-labels";
import { cliReleaseChannelOf } from "@t3tools/shared/cliRelease";

import { isDesktopLocalConnectionTarget } from "~/connection/desktopLocal";
import type { EnvironmentPresentation } from "~/state/environments";
import {
  resolveServerSelfUpdateCapability,
  resolveVersionMismatch,
  supportsDesktopAppUpdate,
} from "~/versionSkew";
import {
  getDesktopUpdateDownloadedVersion,
  type DesktopUpdateButtonAction,
} from "../../desktopUpdate.logic";
import type { ServerUpdateTarget } from "../../ServerUpdateAction";
import {
  closeFinishedUpdateRun,
  type UpdateEverythingRow,
  type UpdateEverythingRun,
  type UpdateRunMachine,
} from "../../sidebar/updateEverything.logic";

export type PerMachineEnvironment = Pick<
  EnvironmentPresentation,
  "environmentId" | "label" | "connection" | "serverConfig" | "entry"
>;

/** True when this environment hosts the T3 Code UI the user is currently using. */
export function isUiHostEnvironment(
  environment: Pick<PerMachineEnvironment, "entry">,
  isDesktop: boolean,
): boolean {
  const target = environment.entry.target;
  if (isDesktop) {
    return target._tag === "PrimaryConnectionTarget" || isDesktopLocalConnectionTarget(target);
  }
  return target._tag === "PrimaryConnectionTarget";
}

/** True when updating this dialog row restarts the UI the user is currently using. */
export function isUiHostRow(
  row: Pick<UpdateEverythingRow, "environmentId" | "app">,
  environments: ReadonlyArray<PerMachineEnvironment>,
  isDesktop: boolean,
): boolean {
  if (row.app === "this-app") return true;
  if (row.environmentId === null) return false;
  const environment = environments.find((env) => env.environmentId === row.environmentId);
  return environment !== undefined && isUiHostEnvironment(environment, isDesktop);
}

function inferServerRowApp(
  environment: PerMachineEnvironment | undefined,
  isDesktop: boolean,
): UpdateEverythingRow["app"] {
  if (environment === undefined) return "server";
  if (isDesktop && isUiHostEnvironment(environment, true)) return "this-app";
  const selfUpdate = resolveServerSelfUpdateCapability(environment.serverConfig);
  return selfUpdate === "desktop-managed" ? "desktop-app" : "server";
}

/**
 * Keeps active, failed, and completed machine rows visible in the main dialog table even after
 * upstream's `collectServerUpdateTargets` moves a running server to `skipped` ("already updating")
 * or drops a finished machine/provider row from `rows`.
 */
export function buildVisibleDialogRows(input: {
  readonly rows: ReadonlyArray<UpdateEverythingRow>;
  readonly rememberedRows: ReadonlyMap<string, UpdateEverythingRow>;
  readonly environments: ReadonlyArray<PerMachineEnvironment>;
  readonly updateStateById: ReadonlyMap<EnvironmentId, ServerUpdateState>;
  readonly updatingProvidersIds: ReadonlySet<EnvironmentId>;
  readonly runningServerKeys: ReadonlySet<string>;
  readonly completedKeys: ReadonlySet<string>;
  readonly failedProviderKeys: ReadonlySet<string>;
  readonly failedServerKeys: ReadonlySet<string>;
  readonly hasLocalFailure: boolean;
  readonly isUpdatingLocal: boolean;
  readonly isDownloadingLocal: boolean;
  readonly isDesktop: boolean;
}): {
  readonly visibleRows: ReadonlyArray<UpdateEverythingRow>;
  readonly skippedRows: ReadonlyArray<UpdateEverythingRow>;
} {
  const {
    rows,
    rememberedRows,
    environments,
    updateStateById,
    updatingProvidersIds,
    runningServerKeys,
    completedKeys,
    failedProviderKeys,
    failedServerKeys,
    hasLocalFailure,
    isUpdatingLocal,
    isDownloadingLocal,
    isDesktop,
  } = input;

  const envById = new Map(environments.map((env) => [env.environmentId, env]));
  const visibleByKey = new Map<string, UpdateEverythingRow>();

  const isRowTracked = (
    key: string,
    envId: EnvironmentId | null,
    app: UpdateEverythingRow["app"],
  ): boolean => {
    const localTracked =
      (envId === null || app === "this-app") &&
      (isUpdatingLocal || isDownloadingLocal || hasLocalFailure);
    if (localTracked || completedKeys.has(key) || failedProviderKeys.has(key)) {
      return true;
    }
    if (envId === null) {
      return false;
    }
    const serverStatus = updateStateById.get(envId)?.status;
    return (
      serverStatus === "running" ||
      serverStatus === "failed" ||
      updatingProvidersIds.has(envId) ||
      runningServerKeys.has(key) ||
      failedServerKeys.has(key)
    );
  };

  for (const row of rows) {
    const key = row.environmentId ?? "this-app";
    const remembered = rememberedRows.get(key);
    const serverStatus =
      row.environmentId !== null ? updateStateById.get(row.environmentId)?.status : undefined;
    const serverActiveOrFailed =
      serverStatus === "running" ||
      serverStatus === "failed" ||
      runningServerKeys.has(key) ||
      failedServerKeys.has(key);
    const localActiveOrFailed =
      (row.app === "this-app" || remembered?.app === "this-app") &&
      (isUpdatingLocal || isDownloadingLocal || hasLocalFailure);

    if (row.app !== null || row.providers.length > 0) {
      const resolvedApp =
        row.app ??
        (localActiveOrFailed
          ? "this-app"
          : serverActiveOrFailed
            ? (remembered?.app ??
              inferServerRowApp(
                row.environmentId !== null ? envById.get(row.environmentId) : undefined,
                isDesktop,
              ))
            : null);
      visibleByKey.set(key, {
        ...row,
        app: resolvedApp,
        skipped: serverActiveOrFailed ? null : row.skipped,
      });
      continue;
    }

    if (isRowTracked(key, row.environmentId, remembered?.app ?? null)) {
      const resolvedApp =
        remembered?.app ??
        (serverActiveOrFailed
          ? inferServerRowApp(
              row.environmentId !== null ? envById.get(row.environmentId) : undefined,
              isDesktop,
            )
          : null);
      visibleByKey.set(key, {
        environmentId: row.environmentId,
        label: row.label,
        app: resolvedApp,
        skipped: null,
        providers: remembered?.providers ?? [],
      });
    }
  }

  for (const [key, remembered] of rememberedRows) {
    if (visibleByKey.has(key)) continue;
    if (!isRowTracked(key, remembered.environmentId, remembered.app)) continue;
    visibleByKey.set(key, remembered);
  }

  const skippedRows = rows.filter((row) => {
    if (row.skipped === null) return false;
    const key = row.environmentId ?? "this-app";
    const serverStatus =
      row.environmentId !== null ? updateStateById.get(row.environmentId)?.status : undefined;
    // Do not duplicate an actively updating server under the collapsed "skipped" section.
    if (serverStatus === "running" || runningServerKeys.has(key)) return false;
    return true;
  });

  return { visibleRows: [...visibleByKey.values()], skippedRows };
}

/**
 * Resolves the single-machine `ServerUpdateTarget` for a connected remote/server row.
 * Returns null when the row is handled by the local desktop app, is disconnected, already at
 * `targetVersion`, denied by policy, on another release track, or requires a manual update.
 */
export function resolveRowServerTarget(
  row: Pick<UpdateEverythingRow, "environmentId" | "label" | "app">,
  environments: ReadonlyArray<PerMachineEnvironment>,
  targetVersion: string | null,
  isDesktop: boolean,
  canMaintain: boolean,
): ServerUpdateTarget | null {
  if (row.app === null || row.app === "this-app" || row.environmentId === null) return null;
  if (targetVersion === null) return null;
  const environment = environments.find((env) => env.environmentId === row.environmentId);
  if (environment === undefined || environment.connection.phase !== "connected") return null;
  if (isDesktop && isUiHostEnvironment(environment, true)) return null;
  const config = environment.serverConfig;
  if (config === null || !canMaintain) return null;
  if (resolveVersionMismatch(config.environment.serverVersion, targetVersion) === null) return null;
  if (managedUpdatesDenial(config.managedPolicy) !== undefined) return null;

  const selfUpdate = resolveServerSelfUpdateCapability(config);
  const desktopAppUpdate = supportsDesktopAppUpdate(config);
  if (selfUpdate === null) return null;
  if (selfUpdate === "desktop-managed" && !desktopAppUpdate) return null;

  const serverChannel = cliReleaseChannelOf(config.environment.serverVersion);
  if (
    serverChannel !== cliReleaseChannelOf(targetVersion) &&
    (selfUpdate !== "desktop-managed" || serverChannel === "stable")
  ) {
    return null;
  }

  return {
    environmentId: environment.environmentId,
    serverLabel: environment.label,
    selfUpdate,
    installation: config.environment.capabilities.serverInstallation,
    desktopAppUpdate,
    targetVersion,
  };
}

/**
 * For a skipped connected machine that needs a manual update (`selfUpdate === null`), returns the
 * `ServerUpdateTarget` so `<ServerUpdateAction>` can offer "Copy update command" right in the
 * dialog instead of sending the user to Settings -> Connections.
 */
export function resolveSkippedManualTarget(
  row: Pick<UpdateEverythingRow, "environmentId" | "label" | "skipped">,
  environments: ReadonlyArray<PerMachineEnvironment>,
  targetVersion: string | null,
): ServerUpdateTarget | null {
  if (row.skipped === null || row.environmentId === null || targetVersion === null) return null;
  const environment = environments.find((env) => env.environmentId === row.environmentId);
  if (environment === undefined || environment.connection.phase !== "connected") return null;
  const config = environment.serverConfig;
  if (config === null) return null;
  if (resolveVersionMismatch(config.environment.serverVersion, targetVersion) === null) return null;
  if (managedUpdatesDenial(config.managedPolicy) !== undefined) return null;
  const selfUpdate = resolveServerSelfUpdateCapability(config);
  if (selfUpdate !== null) return null;
  return {
    environmentId: environment.environmentId,
    serverLabel: environment.label,
    selfUpdate: null,
    installation: config.environment.capabilities.serverInstallation,
    desktopAppUpdate: false,
    targetVersion,
  };
}

/**
 * Splits server targets for "Update all" so that when using the web UI (`!isDesktop`), the
 * primary server hosting the UI always updates LAST, after every other server has finished or
 * handed off. Never puts the UI host in `first`.
 */
export function planUpdateAllOrder<T extends { readonly environmentId: EnvironmentId }>(
  targets: ReadonlyArray<T>,
  uiHostEnvironmentId: EnvironmentId | null,
): {
  readonly first: ReadonlyArray<T>;
  readonly last: T | null;
} {
  if (uiHostEnvironmentId === null) {
    return { first: targets, last: null };
  }
  const first: T[] = [];
  let last: T | null = null;
  for (const target of targets) {
    if (target.environmentId === uiHostEnvironmentId) {
      last = target;
    } else {
      first.push(target);
    }
  }
  return { first, last };
}

export function countOtherBannerMachines(
  currentEnvironmentId: EnvironmentId,
  environments: ReadonlyArray<PerMachineEnvironment>,
  updateStateById: ReadonlyMap<EnvironmentId, ServerUpdateState>,
  isPendingUpdate: (env: PerMachineEnvironment, state: ServerUpdateState) => boolean,
): { readonly otherPendingCount: number; readonly otherRunningCount: number } {
  let otherPendingCount = 0;
  let otherRunningCount = 0;
  for (const env of environments) {
    if (env.environmentId === currentEnvironmentId) continue;
    const state = updateStateById.get(env.environmentId) ?? ({ status: "idle" } as const);
    if (state.status === "running") {
      otherRunningCount += 1;
    } else if (isPendingUpdate(env, state)) {
      otherPendingCount += 1;
    }
  }
  return { otherPendingCount, otherRunningCount };
}

export function buildUiHostConfirmMessage({
  label,
  isThisApp,
  otherPendingCount,
  otherRunningCount = 0,
  runningThreads,
  isFleetUpdateAll = false,
}: {
  readonly label: string;
  readonly isThisApp: boolean;
  readonly otherPendingCount: number;
  readonly otherRunningCount?: number;
  readonly runningThreads: number;
  readonly isFleetUpdateAll?: boolean;
}): string {
  const parts: string[] = [];
  if (isFleetUpdateAll && !isThisApp && otherPendingCount > 0) {
    parts.push(
      otherPendingCount === 1
        ? `Updating all machines will update 1 other machine first, then restart ${label}, which hosts the T3 Code UI you are using, briefly disconnecting this page.`
        : `Updating all machines will update ${otherPendingCount} other machines first, then restart ${label}, which hosts the T3 Code UI you are using, briefly disconnecting this page.`,
    );
  } else {
    parts.push(
      isThisApp
        ? `Updating ${label} will close and relaunch the T3 Code app you are using.`
        : `Updating ${label} will restart the server hosting the T3 Code UI you are using, briefly disconnecting this page.`,
    );
    if (otherRunningCount > 0) {
      parts.push(
        otherRunningCount === 1
          ? "1 other machine is currently updating; restarting now may interrupt tracking its progress."
          : `${otherRunningCount} other machines are currently updating; restarting now may interrupt tracking their progress.`,
      );
    }
    if (otherPendingCount > 0) {
      parts.push(
        otherPendingCount === 1
          ? "1 other machine still has an update waiting; you can update it first or after this restarts."
          : `${otherPendingCount} other machines still have updates waiting; you can update them first or after this restarts.`,
      );
    }
  }
  if (runningThreads > 0) {
    parts.push(
      runningThreads === 1
        ? "1 running thread on this machine will be interrupted."
        : `${runningThreads} running threads on this machine will be interrupted.`,
    );
  }
  return parts.join(" ");
}

export function buildRemoteDesktopConfirmMessage(label: string): string {
  return `Update the T3 Code desktop app on ${label}? It will close and relaunch on that machine.`;
}

export type MachineRowActionKind =
  | "running-local"
  | "running-providers"
  | "running-server"
  | "failed"
  | "ready"
  | "done"
  | "unavailable";

export interface MachineRowActionState {
  readonly kind: MachineRowActionKind;
  readonly buttonLabel: "Update" | "Retry" | null;
  readonly requiresConfirm: "ui-host" | "remote-desktop" | null;
}

export function resolveMachineRowActionState(input: {
  readonly row: Pick<UpdateEverythingRow, "app" | "providers">;
  readonly serverTarget: ServerUpdateTarget | null;
  readonly serverUpdateState: ServerUpdateState;
  readonly hasProviderUpdates: boolean;
  readonly isUpdatingProviders: boolean;
  readonly isUpdatingLocal: boolean;
  readonly isDownloadingLocal: boolean;
  readonly canUpdateLocalApp: boolean;
  readonly isUiHost: boolean;
  readonly completedLocally: boolean;
  readonly isRunningServerLocal?: boolean;
  readonly hasProviderFailure?: boolean;
  readonly hasServerFailure?: boolean;
  readonly hasLocalFailure?: boolean;
  readonly serverCompletedLocally?: boolean;
}): MachineRowActionState {
  const {
    row,
    serverTarget,
    serverUpdateState,
    hasProviderUpdates,
    isUpdatingProviders,
    isUpdatingLocal,
    isDownloadingLocal,
    canUpdateLocalApp,
    isUiHost,
    completedLocally,
    isRunningServerLocal = false,
    hasProviderFailure = false,
    hasServerFailure = false,
    hasLocalFailure = false,
    serverCompletedLocally = false,
  } = input;

  if (row.app === "this-app") {
    if (isUpdatingLocal || isDownloadingLocal) {
      return { kind: "running-local", buttonLabel: null, requiresConfirm: null };
    }
    if (isUpdatingProviders) {
      return { kind: "running-providers", buttonLabel: null, requiresConfirm: null };
    }
    const canRun = canUpdateLocalApp || hasProviderUpdates || hasProviderFailure;
    const requiresConfirm = canUpdateLocalApp ? "ui-host" : null;
    if (hasLocalFailure || hasProviderFailure) {
      return {
        kind: "failed",
        buttonLabel: canRun ? "Retry" : null,
        requiresConfirm: canRun ? requiresConfirm : null,
      };
    }
    if (canRun) {
      return { kind: "ready", buttonLabel: "Update", requiresConfirm };
    }
    return {
      kind: completedLocally ? "done" : "unavailable",
      buttonLabel: null,
      requiresConfirm: null,
    };
  }

  if (isUpdatingProviders) {
    return { kind: "running-providers", buttonLabel: null, requiresConfirm: null };
  }
  if (serverUpdateState.status === "running" || isRunningServerLocal) {
    return { kind: "running-server", buttonLabel: null, requiresConfirm: null };
  }

  const effectiveServerTarget = serverCompletedLocally ? null : serverTarget;
  const canRun = effectiveServerTarget !== null || hasProviderUpdates || hasProviderFailure;
  const requiresConfirm =
    effectiveServerTarget === null
      ? null
      : isUiHost
        ? "ui-host"
        : effectiveServerTarget.selfUpdate === "desktop-managed"
          ? "remote-desktop"
          : null;

  if (serverUpdateState.status === "failed" || hasServerFailure || hasProviderFailure) {
    return {
      kind: "failed",
      buttonLabel: canRun ? "Retry" : null,
      requiresConfirm: canRun ? requiresConfirm : null,
    };
  }

  if (canRun) {
    return { kind: "ready", buttonLabel: "Update", requiresConfirm };
  }

  return {
    kind: completedLocally ? "done" : "unavailable",
    buttonLabel: null,
    requiresConfirm: null,
  };
}

/**
 * Returns the desktop version to hold in `UpdateEverythingRun.localVersion` while a fork-owned
 * remote run is active on desktop, preventing `SidebarUpdatePill` from exposing an unconfirmed
 * `Restart to update` button during a remote download.
 */
export function resolveLocalGuardVersion(
  isDesktop: boolean,
  desktopState: DesktopUpdateState | null,
  desktopAction: DesktopUpdateButtonAction,
): string | null {
  if (!isDesktop || desktopState === null) return null;
  if (desktopAction === "install" || desktopState.status === "downloading") {
    return getDesktopUpdateDownloadedVersion(desktopState) ?? desktopState.availableVersion;
  }
  return null;
}

/**
 * Registers machines in `updateEverythingRun` for a fork-owned individual or web-batch run.
 */
export function registerForkUpdateRunMachines(
  current: UpdateEverythingRun | null,
  machines: ReadonlyArray<UpdateRunMachine>,
  phase: "providers" | "servers",
  localGuardVersion: string | null,
): UpdateEverythingRun | null {
  if (machines.length === 0) return current;
  if (current === null) {
    return {
      localVersion: localGuardVersion,
      phase,
      restartAt: null,
      machines,
    };
  }
  const incomingById = new Map(machines.map((machine) => [machine.environmentId, machine]));
  const merged = current.machines.map(
    (existing) => incomingById.get(existing.environmentId) ?? existing,
  );
  for (const machine of machines) {
    if (!current.machines.some((existing) => existing.environmentId === machine.environmentId)) {
      merged.push(machine);
    }
  }
  return {
    ...current,
    localVersion: current.localVersion ?? localGuardVersion,
    phase: current.phase === "providers" || phase === "providers" ? "providers" : "servers",
    machines: merged,
  };
}

/**
 * Marks a machine's provider phase finished and advances the run to `servers` once no unsettled
 * machine is still updating providers.
 */
export function finishForkRunMachineProviders(
  run: UpdateEverythingRun | null,
  environmentId: EnvironmentId,
): UpdateEverythingRun | null {
  if (run === null) return null;
  const machines = run.machines.map((machine) =>
    machine.environmentId === environmentId ? { ...machine, updatesProviders: false } : machine,
  );
  const stillUpdatingProviders = machines.some(
    (machine) => machine.result === null && machine.updatesProviders,
  );
  return {
    ...run,
    phase: run.phase === "providers" && !stillUpdatingProviders ? "servers" : run.phase,
    machines,
  };
}

/**
 * Settles a machine in a fork-owned run: advances `phase` out of `providers` once no unsettled
 * machine is still updating providers, strips `server` when capsule Retry must not fire (web UI
 * host or desktop local-restart guard), and clears `localVersion` once all machines are done so
 * `closeFinishedUpdateRun` releases the sidebar slot cleanly.
 */
export function settleForkUpdateRunMachine(
  run: UpdateEverythingRun | null,
  input: {
    readonly environmentId: EnvironmentId;
    readonly failure: string | null;
    readonly serverUpdated?: boolean;
    readonly providerFailure?: string | null;
    readonly preventCapsuleRetry?: boolean;
  },
): UpdateEverythingRun | null {
  if (run === null) return null;
  const clearServer =
    input.serverUpdated === true || input.preventCapsuleRetry === true || run.localVersion !== null;
  const machines = run.machines.map((machine) =>
    machine.environmentId === input.environmentId
      ? {
          ...machine,
          updatesProviders: false,
          result: input.failure === null ? ("done" as const) : ("failed" as const),
          failure: input.failure,
          ...(clearServer ? { server: null } : {}),
          ...(input.providerFailure === undefined
            ? {}
            : { providerFailure: input.providerFailure }),
        }
      : machine,
  );
  const stillUpdatingProviders = machines.some(
    (machine) => machine.result === null && machine.updatesProviders,
  );
  const nextPhase = run.phase === "providers" && !stillUpdatingProviders ? "servers" : run.phase;
  const allDone = machines.every((machine) => machine.result === "done");
  return closeFinishedUpdateRun({
    ...run,
    phase: nextPhase,
    localVersion: allDone ? null : run.localVersion,
    machines,
  });
}

/**
 * Keeps a fork-owned run synchronized while the dialog is closed (for example, releasing the run
 * after the user clicks Dismiss or finishes a capsule Retry on desktop, or applying the local
 * restart guard if a background desktop download completes mid-run).
 */
export function syncForkUpdateRunState(
  run: UpdateEverythingRun | null,
  {
    isDesktop,
    localGuardVersion,
  }: {
    readonly isDesktop: boolean;
    readonly localGuardVersion: string | null;
  },
): UpdateEverythingRun | null {
  if (run === null || (run.phase !== "providers" && run.phase !== "servers")) return run;
  if (run.machines.every((machine) => machine.result === "done")) {
    return closeFinishedUpdateRun({
      ...run,
      phase: "servers",
      localVersion: null,
    });
  }
  if (!isDesktop) return run;
  if (localGuardVersion !== null && run.localVersion === null) {
    return {
      ...run,
      localVersion: localGuardVersion,
      machines: run.machines.map((machine) =>
        machine.result === "failed" ? { ...machine, server: null } : machine,
      ),
    };
  }
  if (localGuardVersion === null && run.localVersion !== null) {
    return {
      ...run,
      localVersion: null,
    };
  }
  return run;
}
