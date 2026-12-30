/**
 * Fork (lineage pins, fork issue 2098): an orchestrator's gardener and sub-orchestrators, pinned on
 * top of its Lineage list with the list's own row look (provider logo, title, run time or status),
 * then a small gap. Idle ones stay; the rules are in lineagePins.logic.ts.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { parseThreadKey, threadKey } from "@t3tools/client-runtime/state/entities";
import * as Atom from "effect/reactivity/Atom";
import { useAtomValue } from "@effect/atom-react";
import type { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import type { OrchestrationV2ThreadShell } from "@t3tools/contracts/orchestrationV2";
import type { ServerProvider } from "@t3tools/contracts/server";
import * as DateTime from "effect/DateTime";
import { BotIcon, SproutIcon } from "lucide-react";
import { useMessages } from "gt-react";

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
import { forkThreadRolesAtom } from "../calmSidebar/threadRolesAtom";
import { type LineagePin, lineagePins } from "./lineagePins.logic";

type PinnedShell = OrchestrationV2ThreadShell;

// Like the relationship list, subscribe only to quiet shells. Tool ticks and unrelated
// threads should not redraw the open thread's controls.
const lineagePinsAtom = Atom.family((key: string) => {
  const ref = parseThreadKey(key);
  let previous: ReadonlyArray<LineagePin<PinnedShell>> = [];
  return Atom.make((get) => {
    const roles = get(forkThreadRolesAtom).get(ref.environmentId);
    const shell = (threadId: ThreadId) =>
      get(
        environmentThreadShells.quietThreadShellAtom({
          environmentId: ref.environmentId,
          threadId,
        }),
      )?.source;
    const next = lineagePins<PinnedShell>({
      roles,
      open: roles ? (shell(ref.threadId) ?? null) : null,
      threads: { get: shell },
    });
    if (
      previous.length === next.length &&
      next.every(
        ({ role, thread }, i) => previous[i]?.role === role && previous[i]?.thread === thread,
      )
    )
      return previous;
    previous = next;
    return next;
  }).pipe(Atom.withLabel(`fork-lineage-pins:${key}`));
});

/** The open thread's pins: none unless it is its project's orchestrator. */
export function useForkLineagePins(
  environmentId: EnvironmentId,
  threadId: ThreadId,
): ReadonlyArray<LineagePin<PinnedShell>> {
  return useAtomValue(lineagePinsAtom(threadKey({ environmentId, threadId })));
}

const ROLE_LABEL = { gardener: "Gardener", subOrchestrator: "Sub-orchestrator" } as const;

const isoOrNull = (value: DateTime.Utc | null | undefined) =>
  value == null ? null : DateTime.formatIso(value);

export function ForkLineagePinnedRows(props: {
  readonly environmentId: EnvironmentId;
  readonly pins: ReadonlyArray<LineagePin<PinnedShell>>;
  readonly providers: ReadonlyArray<ServerProvider> | undefined;
  readonly providerEntries: ReadonlyArray<ProviderInstanceEntry>;
  readonly onOpen: (threadId: ThreadId) => void;
}) {
  const m = useMessages();
  if (props.pins.length === 0) return null;
  return (
    <ul aria-label="Pinned threads" className="m-0 mb-1.5 list-none p-0" data-fork-lineage-pins>
      {props.pins.map(({ role, thread }) => {
        const status = thread.activityRunStatus ?? null;
        const providerInstanceId = thread.modelSelection.instanceId ?? thread.providerInstanceId;
        const provider = props.providers?.find((entry) => entry.instanceId === providerInstanceId);
        const run = {
          status: status === "waiting" ? ("waiting" as const) : ("running" as const),
          startedAt: isoOrNull(thread.activityRunStartedAt ?? thread.latestRunStartedAt),
          completedAt: null,
        };
        return (
          <li key={thread.id} className="group relative flex h-8 items-center rounded-lg">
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
                    <AgentElapsed environmentId={props.environmentId} agent={run} compact />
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
