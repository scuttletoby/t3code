/**
 * Fork: the "Waiting on you" page's T3 server updates: each connected machine whose
 * server is behind this app, or whose update failed, with the step and upstream's own Update (or
 * copy-the-command) button. serverUpdates.logic.ts decides the rows.
 */
import { useAtomValue } from "@effect/atom-react";
import { T, useGT } from "gt-react";
import { CircleArrowUpIcon } from "lucide-react";

import { APP_VERSION } from "~/branding";
import { ServerUpdateAction, ServerUpdateProgress } from "~/components/ServerUpdateAction";
import { environmentIdsKey } from "~/state/environmentAtomList";
import type { EnvironmentPresentation } from "~/state/environments";
import { environmentUpdateStatesAtom } from "~/state/server";
import { resolveServerSelfUpdateCapability, supportsDesktopAppUpdate } from "~/versionSkew";

import {
  type ServerUpdateRow,
  serverUpdatesNeedYou,
  type ServerUpdatesView,
} from "./serverUpdates.logic";
import type { WaitingPlace } from "./waitingList.logic";
import { WaitingRow } from "./WaitingRow";

export function useServerUpdatesNeedingYou(
  environments: ReadonlyArray<EnvironmentPresentation>,
): ServerUpdatesView {
  const states = useAtomValue(
    environmentUpdateStatesAtom(environmentIdsKey(environments.map((e) => e.environmentId))),
  );
  return serverUpdatesNeedYou(
    environments.map((environment, index) => ({
      environmentId: environment.environmentId,
      label: environment.label,
      connected: environment.connection.phase === "connected",
      serverConfig: environment.serverConfig,
      state: states[index],
    })),
    APP_VERSION,
  );
}

export function UpdateRow({
  place,
  row,
  serverConfig,
}: {
  readonly place: WaitingPlace;
  readonly row: ServerUpdateRow;
  readonly serverConfig: EnvironmentPresentation["serverConfig"] | undefined;
}) {
  const gt = useGT();
  const { machineLabel: machine, serverVersion: version, targetVersion: target } = row;
  return (
    <WaitingRow
      place={place}
      icon={CircleArrowUpIcon}
      title={gt`Update T3 Code on ${{ machine }}`}
      project={gt`All projects`}
      until={gt`Until then it runs ${{ version }}, not ${{ target }}`}
      button={
        row.kind === "running" ? null : (
          <ServerUpdateAction
            environmentId={row.environmentId}
            serverLabel={machine}
            selfUpdate={resolveServerSelfUpdateCapability(serverConfig)}
            installation={serverConfig?.environment.capabilities.serverInstallation}
            desktopAppUpdate={supportsDesktopAppUpdate(serverConfig)}
            targetVersion={target}
            size="sm"
            {...(row.kind === "failed" ? { label: gt`Retry` } : {})}
          />
        )
      }
    >
      {row.state ? (
        <div className="text-xs text-muted-foreground">
          <ServerUpdateProgress state={row.state} />
        </div>
      ) : null}
      {row.route === "manual" && row.kind !== "running" ? (
        <p className="text-xs text-muted-foreground">
          {gt`Run this command on ${{ machine }}.`} <T>Then restart T3 Code there.</T>
        </p>
      ) : null}
    </WaitingRow>
  );
}
