/**
 * Fork (fleet activity, fork issue 1533): an orchestrator's work on every machine, in place of
 * upstream's lineage list, while `workPanelEnabled` is on and the "lineage" item shows. Upstream's
 * ThreadDetailsPanel.tsx calls `useTakesLineage` and renders it. Logic: fleetActivity.logic.ts.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import { threadRuntimeIsActive } from "@t3tools/client-runtime/state/shell";
import { threadRole } from "@t3tools/client-runtime/state/thread-roles";
import type { EnvironmentId, ThreadId } from "@t3tools/contracts";
import { Link } from "@tanstack/react-router";

import { useNowMinute } from "../../../hooks/useNowMinute";
import { useClientSettings } from "../../../hooks/useSettings";
import { useThreadShell, useThreadShells } from "../../../state/entities";
import { ThreadDetailsSection } from "../../chat/ThreadDetailsSection";
import { resolveThreadDetailsVisibility } from "../../chat/threadDetailsItems";
import { forkThreadRolesAtom } from "../calmSidebar/threadRolesAtom";
import { forkFleetAtom } from "../workPanel/workPanelAtom";
import {
  type FleetActivityView,
  type FleetThreadRef,
  fleetActivityView,
  fleetCountsText,
  gardenerRunText,
} from "./fleetActivity.logic";

interface ForkFleetActivityProps {
  readonly environmentId: EnvironmentId;
  readonly threadId: ThreadId;
  readonly draftId?: unknown;
  /** The side panel's density: the view shows only in `full`, as the lineage panel. */
  readonly density?: string;
}

/** Whether this panel shows the fleet activity view instead of upstream's lineage. */
export function useTakesLineage(props: ForkFleetActivityProps): boolean {
  const enabled = useClientSettings(
    (settings) =>
      settings.workPanelEnabled && resolveThreadDetailsVisibility(settings).lineage === true,
  );
  const thread = useThreadShell({ environmentId: props.environmentId, threadId: props.threadId });
  const roles = useAtomValue(forkThreadRolesAtom);
  if (!enabled || props.draftId || thread === null) return false;
  const role = threadRole(thread, roles.get(props.environmentId));
  return role === "orchestrator" || role === "subOrchestrator";
}

export function ForkFleetActivity(props: ForkFleetActivityProps) {
  const takes = useTakesLineage(props);
  if (!takes || props.density !== "full") return null;
  return <FleetActivityBody environmentId={props.environmentId} threadId={props.threadId} />;
}

function FleetActivityBody(props: {
  readonly environmentId: EnvironmentId;
  readonly threadId: ThreadId;
}) {
  const shells = useThreadShells();
  const roles = useAtomValue(forkThreadRolesAtom);
  const fleet = useAtomValue(forkFleetAtom(props.environmentId));
  const view = fleetActivityView({
    open: { environmentId: props.environmentId, threadId: props.threadId },
    shells: shells.map((shell) => ({
      environmentId: shell.environmentId,
      id: shell.id,
      projectId: shell.projectId,
      title: shell.title,
      lineage: shell.lineage,
      delegatedFrom: shell.delegatedFrom ?? null,
      running: threadRuntimeIsActive(shell.runtime),
    })),
    roles,
    machines: fleet.map((machine) => ({
      environmentId: machine.environmentId,
      label: machine.label,
      online: machine.status.kind !== "unreachable",
      slotQueue: machine.status.kind === "answered" ? machine.status.answer.slotQueue : undefined,
      gardeners: machine.status.kind === "answered" ? machine.status.answer.gardeners : undefined,
      supervisor: machine.status.kind === "answered" ? machine.status.answer.supervisor : undefined,
    })),
  });
  if (view === null) return null;
  return (
    <ThreadDetailsSection
      headingId="fork-fleet-activity-heading"
      title="Fleet activity"
      data-fork-fleet-activity
    >
      <FleetActivityList view={view} />
    </ThreadDetailsSection>
  );
}

function ThreadLink(props: { readonly thread: FleetThreadRef; readonly className?: string }) {
  return (
    <Link
      to="/$environmentId/$threadId"
      params={{ environmentId: props.thread.environmentId, threadId: props.thread.threadId }}
      className={props.className ?? "truncate underline-offset-2 hover:underline"}
      title={props.thread.title}
    >
      {props.thread.title}
    </Link>
  );
}

function FleetActivityList({ view }: { readonly view: FleetActivityView }) {
  const now = Date.parse(`${useNowMinute()}:00Z`);
  return (
    <div className="flex flex-col gap-1.5 px-2.5 text-xs">
      <p data-testid="fork-fleet-activity-counts">{fleetCountsText(view)}</p>
      {view.subOrchestrators.length > 0 ? (
        <ul className="flex flex-col gap-0.5" aria-label="Sub-orchestrators">
          {view.subOrchestrators.map((sub) => (
            <li key={`${sub.environmentId}/${sub.threadId}`} className="flex min-w-0 gap-1.5">
              <ThreadLink thread={sub} />
              <span className="shrink-0 text-muted-foreground">
                {sub.runningUnder} running{sub.running ? "" : " · idle"}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {view.gardener !== null ? (
        <div className="flex min-w-0 flex-col" data-testid="fork-fleet-activity-gardener">
          <span className="flex min-w-0 gap-1.5">
            <span className="shrink-0 text-muted-foreground">Gardener</span>
            <ThreadLink thread={view.gardener} />
            {view.gardener.name !== null ? (
              <span className="shrink-0 text-muted-foreground">{view.gardener.name}</span>
            ) : null}
            {view.gardener.reportUrl !== null ? (
              <a
                href={view.gardener.reportUrl}
                target="_blank"
                rel="noreferrer"
                className="shrink-0 underline-offset-2 hover:underline"
              >
                report
              </a>
            ) : null}
          </span>
          <span
            className={
              view.gardener.result === "failed"
                ? "text-2xs text-destructive"
                : "text-2xs text-muted-foreground"
            }
          >
            {gardenerRunText(view.gardener, now)}
          </span>
        </div>
      ) : null}
      {view.machines.map((machine) => (
        <details
          key={machine.environmentId}
          className="group"
          data-testid="fork-fleet-activity-machine"
        >
          <summary className="cursor-pointer list-none text-muted-foreground group-open:text-foreground">
            <span className="font-medium">{machine.label}</span>: {machine.running} running ·{" "}
            {machine.queued.length} queued
          </summary>
          <div className="mt-1 flex flex-col gap-1 pl-2">
            {machine.groups.map((group) => (
              <div key={`${group.lead.environmentId}/${group.lead.threadId}`}>
                <p className="text-2xs text-muted-foreground">Under {group.lead.title}</p>
                <ul className="flex flex-col">
                  {group.threads.map((thread) => (
                    <li key={thread.threadId} className="flex min-w-0">
                      <ThreadLink thread={thread} />
                    </li>
                  ))}
                </ul>
              </div>
            ))}
            {machine.queued.length > 0 ? (
              <ul className="flex flex-col gap-0.5" aria-label="Queued, not started">
                {machine.queued.map((item) => (
                  <li key={item.id} className="flex min-w-0 flex-col">
                    <span className="truncate">
                      {item.id} <span className="text-muted-foreground">for {item.lead.title}</span>
                    </span>
                    <span className="text-2xs text-muted-foreground">
                      {item.why ?? "starts on the slot filler's next run"}
                    </span>
                  </li>
                ))}
              </ul>
            ) : null}
            {machine.queueNote === undefined ? null : (
              <p className="text-2xs text-muted-foreground">{machine.queueNote}</p>
            )}
            {machine.supervisor === undefined ? null : (
              <div data-testid="fork-fleet-activity-supervisor">
                <p className="text-2xs text-muted-foreground">
                  Supervisor (dry run, sends nothing): {machine.supervisor.wouldSend} would send
                </p>
                <ul className="flex flex-col gap-0.5" aria-label="Supervisor dry run">
                  {machine.supervisor.rows.map((row) => (
                    <li key={row.key} className="flex min-w-0 flex-col">
                      <span className="break-words">
                        {row.kind}: {row.evidence}
                      </span>
                      <span className="text-2xs text-muted-foreground">{row.status}</span>
                    </li>
                  ))}
                </ul>
                {machine.supervisor.note === undefined ? null : (
                  <p className="text-2xs text-muted-foreground">{machine.supervisor.note}</p>
                )}
              </div>
            )}
            {machine.running === 0 && machine.queued.length === 0 ? (
              <p className="text-muted-foreground">Nothing running or queued here.</p>
            ) : null}
          </div>
        </details>
      ))}
      {view.offline.length > 0 ? (
        <p className="text-2xs text-muted-foreground">Offline: {view.offline.join(", ")}</p>
      ) : null}
    </div>
  );
}
