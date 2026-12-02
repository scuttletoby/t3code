/**
 * Fork: the "Waiting on you" page's T3 server updates: each connected machine whose
 * server is behind this app, or whose update failed, with the step and upstream's own Update (or
 * copy-the-command) button. serverUpdates.logic.ts decides the rows.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this page is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import { CircleArrowUpIcon } from "lucide-react";

import { APP_VERSION } from "~/branding";
import { ServerUpdateAction, ServerUpdateProgress } from "~/components/ServerUpdateAction";
import { environmentIdsKey } from "~/state/environmentAtomList";
import type { EnvironmentPresentation } from "~/state/environments";
import { environmentUpdateStatesAtom } from "~/state/server";
import { resolveServerSelfUpdateCapability, supportsDesktopAppUpdate } from "~/versionSkew";

import {
  serverUpdatesNeedYou,
  serverUpdatesTitle,
  type ServerUpdatesView,
} from "./serverUpdates.logic";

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

export function NeedsYouServerUpdates({
  view,
  environments,
}: {
  readonly view: ServerUpdatesView;
  readonly environments: ReadonlyArray<EnvironmentPresentation>;
}) {
  if (view.rows.length === 0) return null;
  const configOf = new Map(environments.map((e) => [e.environmentId, e.serverConfig] as const));
  return (
    <section aria-label="T3 updates on your machines" className="flex flex-col gap-1">
      <h2 className="px-3 text-xs font-medium text-muted-foreground">
        {serverUpdatesTitle(view.rows)}
      </h2>
      {view.rows.map((row) => {
        const serverConfig = configOf.get(row.environmentId);
        return (
          <div
            key={row.environmentId}
            className="flex items-start gap-3 rounded-md px-3 py-2 hover:bg-accent/40"
          >
            <CircleArrowUpIcon
              className={`mt-0.5 size-4 shrink-0 ${row.kind === "failed" ? "text-destructive" : "text-warning"}`}
              aria-hidden
            />
            <div className="flex min-w-0 flex-1 flex-col gap-0.5">
              <p className="text-sm">
                T3 on {row.machineLabel} is {row.serverVersion}, not {row.targetVersion}
              </p>
              {row.state ? (
                <div className="text-xs text-muted-foreground">
                  <ServerUpdateProgress state={row.state} />
                </div>
              ) : null}
              <p className="text-xs text-muted-foreground">{row.step}</p>
            </div>
            {row.kind === "running" ? null : (
              <ServerUpdateAction
                environmentId={row.environmentId}
                serverLabel={row.machineLabel}
                selfUpdate={resolveServerSelfUpdateCapability(serverConfig)}
                installation={serverConfig?.environment.capabilities.serverInstallation}
                desktopAppUpdate={supportsDesktopAppUpdate(serverConfig)}
                targetVersion={row.targetVersion}
                size="sm"
                {...(row.kind === "failed" ? { label: "Retry" } : {})}
              />
            )}
          </div>
        );
      })}
    </section>
  );
}
