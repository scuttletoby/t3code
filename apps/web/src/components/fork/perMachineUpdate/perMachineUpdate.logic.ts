/**
 * Fork: pure rules for per-machine updates in the update dialog and composer update banner.
 * Keeps UI-host detection, per-machine target resolution, confirmation warnings, and web
 * "Update all" ordering (UI-hosting primary server last) in one testable place.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this fork add-on is English only; upstream's translation catalogs hold no fork keys. */
import type { ServerUpdateState } from "@t3tools/client-runtime/state/server";
import type { EnvironmentId } from "@t3tools/contracts";
import { managedUpdatesDenial } from "@t3tools/client-runtime/contract-labels";
import { cliReleaseChannelOf } from "@t3tools/shared/cliRelease";

import { isDesktopLocalConnectionTarget } from "~/connection/desktopLocal";
import type { EnvironmentPresentation } from "~/state/environments";
import {
  resolveServerSelfUpdateCapability,
  resolveVersionMismatch,
  supportsDesktopAppUpdate,
} from "~/versionSkew";
import type { ServerUpdateTarget } from "../../ServerUpdateAction";
import type { UpdateEverythingRow } from "../../sidebar/updateEverything.logic";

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

export function buildUiHostConfirmMessage({
  label,
  isThisApp,
  otherPendingCount,
  runningThreads,
}: {
  readonly label: string;
  readonly isThisApp: boolean;
  readonly otherPendingCount: number;
  readonly runningThreads: number;
}): string {
  const parts: string[] = [
    isThisApp
      ? `Updating ${label} will close and relaunch the T3 Code app you are using.`
      : `Updating ${label} will restart the server hosting the T3 Code UI you are using, briefly disconnecting this page.`,
  ];
  if (otherPendingCount > 0) {
    parts.push(
      otherPendingCount === 1
        ? "1 other machine still has an update waiting; you can update it first or after this restarts."
        : `${otherPendingCount} other machines still have updates waiting; you can update them first or after this restarts.`,
    );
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
  } = input;

  if (row.app === "this-app") {
    if (isUpdatingLocal || isDownloadingLocal) {
      return { kind: "running-local", buttonLabel: null, requiresConfirm: null };
    }
    if (isUpdatingProviders) {
      return { kind: "running-providers", buttonLabel: null, requiresConfirm: null };
    }
    if (canUpdateLocalApp || hasProviderUpdates) {
      return { kind: "ready", buttonLabel: "Update", requiresConfirm: "ui-host" };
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
  if (serverUpdateState.status === "running") {
    return { kind: "running-server", buttonLabel: null, requiresConfirm: null };
  }

  const canRun = serverTarget !== null || hasProviderUpdates;
  const requiresConfirm =
    serverTarget === null
      ? null
      : isUiHost
        ? "ui-host"
        : serverTarget.selfUpdate === "desktop-managed"
          ? "remote-desktop"
          : null;

  if (serverUpdateState.status === "failed") {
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
