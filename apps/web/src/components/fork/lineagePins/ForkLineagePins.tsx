/**
 * Fork (lineage pins, fork issue 2098): an orchestrator's gardener and sub-orchestrators, pinned on
 * top of its Lineage list with the list's own row look (provider logo, title, run time or status),
 * then a small gap. Idle ones stay; the rules are in lineagePins.logic.ts.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import type {
  EnvironmentId,
  OrchestrationV2ThreadShell,
  ServerProvider,
  ThreadId,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";
import { BotIcon, SproutIcon } from "lucide-react";
import { useMessages } from "gt-react";

import { contextMenuSourceOf } from "../../../contextMenuSource";
import type { ProviderInstanceEntry } from "../../../providerInstances";
import { environmentThreadShells } from "../../../state/threads";
import { textDirection } from "~/textDirection";
import { AgentElapsed } from "../../chat/AgentElapsed";
import { ThreadDetailsControl } from "../../chat/ThreadDetailsControl";
import {
  ThreadRelationshipIcon,
  threadRelationshipStatusLabel,
} from "../../chat/ThreadRelationshipIcon";
import { Tooltip, TooltipPopup, TooltipTrigger } from "../../ui/tooltip";
import { openThreadRoleMenu } from "../calmSidebar/openThreadRoleMenu";
import { forkThreadRolesAtom } from "../calmSidebar/threadRolesAtom";
import { type LineagePin, lineagePins } from "./lineagePins.logic";

type PinnedShell = OrchestrationV2ThreadShell;

export interface ForkLineagePin extends LineagePin<PinnedShell> {
  readonly environmentId: EnvironmentId;
}

/** The open thread's pins: none unless it is its project's orchestrator. */
export function useForkLineagePins(
  environmentId: EnvironmentId,
  threadId: ThreadId,
): ReadonlyArray<ForkLineagePin> {
  const roles = useAtomValue(forkThreadRolesAtom);
  const threads = useAtomValue(environmentThreadShells.environmentThreadIndexAtom(environmentId));
  return lineagePins({
    open: threads.get(threadId) ?? null,
    threads,
    roles: roles.get(environmentId),
  }).map((pin) => ({ ...pin, environmentId }));
}

const ROLE_LABEL = { gardener: "Gardener", subOrchestrator: "Sub-orchestrator" } as const;

const isoOrNull = (value: DateTime.Utc | null | undefined) =>
  value == null ? null : DateTime.formatIso(value);

export function ForkLineagePinnedRows(props: {
  readonly pins: ReadonlyArray<ForkLineagePin>;
  readonly providers: ReadonlyArray<ServerProvider> | undefined;
  readonly providerEntries: ReadonlyArray<ProviderInstanceEntry>;
  readonly onOpen: (threadId: ThreadId) => void;
}) {
  const m = useMessages();
  if (props.pins.length === 0) return null;
  return (
    <ul aria-label="Pinned threads" className="m-0 mb-1.5 list-none p-0" data-fork-lineage-pins>
      {props.pins.map(({ role, thread, environmentId }) => {
        const status = thread.activityRunStatus ?? null;
        const providerInstanceId = thread.modelSelection.instanceId ?? thread.providerInstanceId;
        const provider = props.providers?.find((entry) => entry.instanceId === providerInstanceId);
        const run = {
          status: status === "waiting" ? ("waiting" as const) : ("running" as const),
          startedAt: isoOrNull(thread.activityRunStartedAt ?? thread.latestRunStartedAt),
          completedAt: null,
        };
        return (
          <li
            key={thread.id}
            className="group relative flex h-8 items-center rounded-lg"
            // The sidebar does not list these threads, so their role is changed here.
            onContextMenu={(event) => {
              event.preventDefault();
              event.stopPropagation(); // The details card around it has a right-click menu of its own.
              void openThreadRoleMenu(
                { environmentId, threadId: thread.id },
                { x: event.clientX, y: event.clientY },
                contextMenuSourceOf(event),
              );
            }}
          >
            <Tooltip>
              <TooltipTrigger
                delay={200}
                render={
                  <ThreadDetailsControl
                    size="sm"
                    variant="ghost"
                    part="row"
                    onClick={() => props.onOpen(thread.id)}
                  />
                }
              >
                <ThreadRelationshipIcon
                  driver={provider?.driver}
                  provider={provider}
                  providerEntries={props.providerEntries}
                  fallbackIcon={role === "gardener" ? SproutIcon : BotIcon}
                  status={status}
                />
                <span className="min-w-0 flex-1">
                  <span
                    className="block truncate text-left text-sm font-medium leading-4 text-foreground/85"
                    dir={textDirection(thread.title)}
                  >
                    {thread.title}
                  </span>
                </span>
                <span className="shrink-0 text-2xs font-normal tabular-nums text-muted-foreground">
                  {status === null ? (
                    threadRelationshipStatusLabel("idle", m)
                  ) : (
                    <AgentElapsed agent={run} compact />
                  )}
                </span>
              </TooltipTrigger>
              <TooltipPopup side="left">
                {ROLE_LABEL[role]}: {thread.title}
              </TooltipPopup>
            </Tooltip>
          </li>
        );
      })}
    </ul>
  );
}
