/**
 * Fork (fleet activity, fork issues 1533, 1572, 1599): an orchestrator's work on every machine, each
 * machine one line with its capacity, in place of upstream's lineage list while `workPanelEnabled`
 * is on and the "lineage" item shows. ThreadDetailsPanel.tsx calls `useTakesLineage` and renders it.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import { threadRuntimeIsActive } from "@t3tools/client-runtime/state/shell";
import { threadRole } from "@t3tools/client-runtime/state/thread-roles";
import { scopeThreadRef } from "@t3tools/client-runtime/environment";
import type { EnvironmentId, ThreadId } from "@t3tools/contracts";
import { Link, useNavigate } from "@tanstack/react-router";

import { useClientSettings } from "../../../hooks/useSettings";
import { useNowMinute } from "../../../hooks/useNowMinute";
import { deriveProviderInstanceEntries } from "../../../providerInstances";
import { useEnvironmentProviders } from "../../../state/environments";
import { useQuietThreadProjection, useThreadShell } from "../../../state/entities";
import { useThreadShells } from "../forkThreadShells";
import { ThreadDetailsSection } from "../../chat/ThreadDetailsSection";
import { ThreadRelationshipIcon } from "../../chat/ThreadRelationshipIcon";
import { Tooltip, TooltipPopup, TooltipTrigger } from "../../ui/tooltip";
import { resolveThreadDetailsVisibility } from "../../chat/threadDetailsItems";
import { forkThreadRolesAtom } from "../calmSidebar/threadRolesAtom";
import { ForkLineagePinnedRows, useForkLineagePins } from "../lineagePins/ForkLineagePins";
import { isKnownDriver } from "../remoteChild/ForkRemoteChildLook";
import { remoteChildDriver } from "../remoteChild/remoteChildLook.logic";
import { capacityLine, machineCapacity } from "../workPanel/capacity.logic";
import { forkFleetAtom } from "../workPanel/workPanelAtom";
import {
  type FleetActivityView,
  type FleetThreadRef,
  fleetActivityView,
  fleetCountsText,
  fleetRemoteTasks,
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
  const fleet = useAtomValue(forkFleetAtom);
  const providers = useEnvironmentProviders();
  const pins = useForkLineagePins(props.environmentId, props.threadId);
  const navigate = useNavigate();
  const records =
    useQuietThreadProjection(scopeThreadRef(props.environmentId, props.threadId))?.projection
      ?.subagents ?? [];
  // The minute tick is UTC, truncated to the minute.
  const now = Date.parse(`${useNowMinute()}:00Z`);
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
    remoteTasks: fleetRemoteTasks(records, (record) =>
      remoteChildDriver({
        remoteProvider: providers
          .get(record.remoteChild!.environmentId)
          ?.find((provider) => provider.instanceId === record.providerInstanceId),
        providerInstanceId: record.providerInstanceId,
        isDriver: isKnownDriver,
      }),
    ),
  });
  if (view === null) return null;
  const capacities = new Map(
    fleet.map((machine) => [machine.environmentId, capacityLine(machineCapacity(machine, now))]),
  );
  return (
    <ThreadDetailsSection
      headingId="fork-fleet-activity-heading"
      title="Fleet activity"
      data-fork-fleet-activity
    >
      {/* The same pinned rows as the Lineage list this view replaces (fork issue 2098). */}
      <ForkLineagePinnedRows
        pins={pins}
        providers={providers.get(props.environmentId)}
        providerEntries={deriveProviderInstanceEntries(providers.get(props.environmentId) ?? [])}
        onOpen={(threadId) =>
          void navigate({
            to: "/$environmentId/$threadId",
            params: { environmentId: props.environmentId, threadId },
          })
        }
      />
      <FleetActivityList view={view} capacities={capacities} now={now} pinned={pins.length > 0} />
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

function FleetActivityList(props: {
  readonly view: FleetActivityView;
  readonly capacities: ReadonlyMap<EnvironmentId, ReturnType<typeof capacityLine>>;
  readonly now: number;
  /** The sub-orchestrators and gardener already show as pinned rows above: no second link. */
  readonly pinned: boolean;
}) {
  const { view, now } = props;
  return (
    <div className="flex flex-col gap-1 px-2.5 text-xs">
      <p data-testid="fork-fleet-activity-counts">{fleetCountsText(view)}</p>
      {view.subOrchestrators.length > 0 && !props.pinned ? (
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
            {props.pinned ? null : <ThreadLink thread={view.gardener} />}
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
      {view.machines.map((machine) => {
        const capacity = props.capacities.get(machine.environmentId);
        const line = (
          <>
            <span className="font-medium text-foreground">{machine.label}</span> ·{" "}
            {capacity?.unknownReason ? (
              <Tooltip>
                <TooltipTrigger delay={200} render={<span />}>
                  {capacity.text}
                </TooltipTrigger>
                <TooltipPopup side="left">{capacity.unknownReason}</TooltipPopup>
              </Tooltip>
            ) : (
              (capacity?.text ?? "capacity unknown")
            )}
          </>
        );
        if (
          machine.running === 0 &&
          machine.queued.length === 0 &&
          machine.queueNote === undefined &&
          machine.supervisor === undefined
        ) {
          return (
            <p
              key={machine.environmentId}
              className="truncate text-muted-foreground"
              data-testid="fork-fleet-activity-machine"
            >
              {line}
            </p>
          );
        }
        return (
          <details
            key={machine.environmentId}
            className="group"
            data-testid="fork-fleet-activity-machine"
          >
            <summary className="cursor-pointer truncate text-muted-foreground">{line}</summary>
            <div className="flex flex-col gap-0.5 pl-2">
              {machine.groups.map((group) => (
                <div key={`${group.lead.environmentId}/${group.lead.threadId}`}>
                  <p className="text-muted-foreground">Under {group.lead.title}</p>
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
                <ul className="flex flex-col" aria-label="Queued, not started">
                  {machine.queued.map((item) => (
                    <li key={item.id} className="truncate">
                      {item.id}{" "}
                      <span className="text-muted-foreground">
                        queued for {item.lead.title}
                        {item.why === null ? "" : `: ${item.why}`}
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
            </div>
          </details>
        );
      })}
      {view.offline.map((machine) => (
        <div key={machine.environmentId} data-testid="fork-fleet-activity-offline">
          <p className="truncate text-muted-foreground">
            <span className="font-medium">{machine.label}</span> · offline
          </p>
          {machine.tasks.length > 0 ? (
            <ul className="flex flex-col pl-2" aria-label={`Tasks on ${machine.label}`}>
              {machine.tasks.map((task) => (
                <li
                  key={task.threadId}
                  className="flex min-w-0 items-center gap-1.5"
                  data-testid="fork-fleet-activity-offline-task"
                >
                  <ThreadRelationshipIcon driver={task.driver} status={task.status} />
                  <span className="truncate">{task.title}</span>
                  <span className="shrink-0 text-muted-foreground">· offline</span>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ))}
    </div>
  );
}
