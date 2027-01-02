/**
 * Fork: which T3 server updates wait on the owner, for the "Waiting on you" page.
 * Upstream's composer banner shows the same machines but can be dismissed; these rows stay
 * until the machine's server runs this app's version, so a dismissed or failed update is still
 * listed somewhere. Pure: the page passes what the app already holds for each machine.
 */
import { type EnvironmentId, runsNewestBuild, type ServerConfig } from "@t3tools/contracts";
import type { ServerUpdateState } from "@t3tools/client-runtime/state/server";

import {
  resolveServerSelfUpdateCapability,
  resolveVersionMismatch,
  supportsDesktopAppUpdate,
} from "~/versionSkew";

export interface ServerUpdateMachine {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  readonly connected: boolean;
  readonly serverConfig: Pick<ServerConfig, "environment"> | null | undefined;
  /** The machine's update state; undefined while it has not been read. */
  readonly state: ServerUpdateState | undefined;
}

/** How the owner updates it: from this app, by hand on the machine, or with that machine's desktop app. */
export type ServerUpdateRoute = "here" | "manual" | "desktop-app";

export interface ServerUpdateRow {
  readonly environmentId: EnvironmentId;
  readonly machineLabel: string;
  /** `behind`: no update started; `running` and `failed` follow the machine's update state. */
  readonly kind: "behind" | "running" | "failed";
  readonly serverVersion: string;
  readonly targetVersion: string;
  readonly route: ServerUpdateRoute;
  /** The running or failed update, for upstream's progress line; null when none started. */
  readonly state: Exclude<ServerUpdateState, { status: "idle" }> | null;
}

export interface ServerUpdatesView {
  readonly rows: ReadonlyArray<ServerUpdateRow>;
}

function routeOf(serverConfig: Pick<ServerConfig, "environment">): ServerUpdateRoute {
  const selfUpdate = resolveServerSelfUpdateCapability(serverConfig);
  if (selfUpdate === null) return "manual";
  if (selfUpdate === "desktop-managed" && !supportsDesktopAppUpdate(serverConfig)) {
    return "desktop-app";
  }
  return "here";
}

/**
 * A row per connected machine whose server is behind `clientVersion` (upstream's mismatch rule),
 * whose update runs, or whose update failed while the server is not on its version yet. A machine
 * not connected now (its config may be stale) or not read yet lists nothing, nor does one that has
 * no newer build for its system (issue 2828).
 */
export function serverUpdatesNeedYou(
  machines: ReadonlyArray<ServerUpdateMachine>,
  clientVersion: string,
): ServerUpdatesView {
  const rows: ServerUpdateRow[] = [];
  for (const machine of machines) {
    // A machine not connected now may have moved on since its last config: list nothing of it.
    if (!machine.connected) continue;
    const serverConfig = machine.serverConfig;
    if (!serverConfig || machine.state === undefined) continue;
    const serverVersion = serverConfig.environment.serverVersion;
    const route = routeOf(serverConfig);
    const state = machine.state;
    if (state.status === "running" || state.status === "failed") {
      if (state.status === "failed" && state.targetVersion === serverVersion) continue;
      rows.push({
        environmentId: machine.environmentId,
        machineLabel: machine.label,
        kind: state.status,
        serverVersion,
        targetVersion: state.targetVersion,
        route,
        state,
      });
      continue;
    }
    const mismatch = resolveVersionMismatch(serverVersion, clientVersion);
    if (!mismatch || runsNewestBuild(serverConfig, clientVersion)) continue;
    rows.push({
      environmentId: machine.environmentId,
      machineLabel: machine.label,
      kind: "behind",
      serverVersion,
      targetVersion: mismatch.clientVersion,
      route,
      state: null,
    });
  }
  return { rows };
}
