/**
 * Fork (issues 2714 and 3307): the way back from a sub-orchestrator or gardener to its orchestrator,
 * from the resolved mark (`threadRoles`), so an archived, deleted or moved orchestrator gives none.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import { scopedThreadKey, scopeThreadRef } from "@t3tools/client-runtime/environment";
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import type { EnvironmentId, ScopedThreadRef, ThreadId } from "@t3tools/contracts";
import { useNavigate } from "@tanstack/react-router";

import { useQuietThreadShellSelector } from "../../../state/entities";
import { buildThreadRouteParams } from "../../../threadRoutes";
import { forkThreadRolesAtom } from "../calmSidebar/threadRolesAtom";
import { pinnedUnder, type LineagePin } from "./lineagePins.logic";

const RELATION: Record<LineagePin["role"], string> = {
  subOrchestrator: "Sub-orchestrator of",
  gardener: "Gardener of",
};

const selectTitle = (shell: EnvironmentThreadShell | null) => shell?.title ?? null;

/**
 * Props spread after upstream's own `parentThreadLink`: empty unless the thread is a
 * sub-orchestrator or gardener, a top thread, so upstream has no parent to show for it anyway.
 */
export interface ForkOrchestratorLink {
  /** For ChatHeader: its breadcrumb opens a thread of this environment. */
  readonly header:
    | { readonly parentThreadLink: { readonly threadId: ThreadId; readonly title: string } }
    | Record<never, never>;
  /**
   * For MessagesTimeline: the parent row above the first message; also for ForkOpenParentRow.
   * `open` is absent when the orchestrator is the view around this one.
   */
  readonly row:
    | {
        readonly parentThreadLink: {
          readonly title: string;
          readonly relation: { readonly label: string; readonly actionLabel: string };
          readonly open?: () => void;
        };
      }
    | Record<never, never>;
}

const NONE: ForkOrchestratorLink = { header: {}, row: {} };

export function useForkOrchestratorLink(
  thread: { readonly environmentId: EnvironmentId; readonly id: ThreadId } | null | undefined,
  /** The thread whose panel this view is in, if any. */
  hostRef: ScopedThreadRef | undefined,
): ForkOrchestratorLink {
  const navigate = useNavigate();
  const roles = useAtomValue(forkThreadRolesAtom);
  const lead = thread == null ? null : pinnedUnder(thread.id, roles.get(thread.environmentId));
  const leadRef =
    thread == null || lead === null ? null : scopeThreadRef(thread.environmentId, lead.leader);
  const title = useQuietThreadShellSelector(leadRef, selectTitle) ?? "Orchestrator";
  if (leadRef === null || lead === null) return NONE;
  const insideLead = hostRef !== undefined && scopedThreadKey(hostRef) === scopedThreadKey(leadRef);
  return {
    header: { parentThreadLink: { threadId: leadRef.threadId, title } },
    row: {
      parentThreadLink: {
        title,
        relation: { label: RELATION[lead.role], actionLabel: "Open orchestrator" },
        ...(insideLead
          ? {}
          : {
              open: (): void => {
                void navigate({
                  to: "/$environmentId/$threadId",
                  params: buildThreadRouteParams(leadRef),
                });
              },
            }),
      },
    },
  };
}
