/**
 * Fork (issue 2714): a sub-orchestrator's way back to the orchestrator it works for, as a child's
 * thread has to its parent: the header breadcrumb and the timeline's parent row. The link is the
 * stored sub-orchestrator mark (`threadRoles`, lineage pins), resolved, so an archived, deleted or
 * moved orchestrator gives no link. ChatView spreads it after upstream's parent props.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import { scopeThreadRef } from "@t3tools/client-runtime/environment";
import type { EnvironmentThreadShell } from "@t3tools/client-runtime/state/shell";
import type { EnvironmentId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { useNavigate } from "@tanstack/react-router";

import { useQuietThreadShellSelector } from "../../../state/entities";
import { buildThreadRouteParams } from "../../../threadRoutes";
import { forkThreadRolesAtom } from "../calmSidebar/threadRolesAtom";
import { pinnedUnder } from "./lineagePins.logic";

const selectTitle = (shell: EnvironmentThreadShell | null) => shell?.title ?? null;

/**
 * Props spread after upstream's own origin props: empty unless the thread is a sub-orchestrator,
 * a top thread, so upstream shows at most the thread that launched it, which the link replaces.
 */
export interface ForkOrchestratorLink {
  /** For ChatHeader: its origin breadcrumb opens the orchestrator. */
  readonly header:
    | {
        readonly originTitle: string;
        readonly originDescription: string;
        readonly onOpenOrigin: () => void;
        readonly originThreadEnvironmentId: EnvironmentId;
        readonly originThreadId: ThreadId;
      }
    | Record<never, never>;
  /** For MessagesTimeline: the parent row above the first message. */
  readonly row:
    | {
        readonly parentThreadLink: {
          readonly title: string;
          readonly relation: { readonly label: string; readonly actionLabel: string };
          readonly open: () => void;
        };
      }
    | Record<never, never>;
}

const NONE: ForkOrchestratorLink = { header: {}, row: {} };

export function useForkOrchestratorLink(
  thread: { readonly environmentId: EnvironmentId; readonly id: ThreadId } | null | undefined,
): ForkOrchestratorLink {
  const navigate = useNavigate();
  const roles = useAtomValue(forkThreadRolesAtom);
  const lead = thread == null ? null : pinnedUnder(thread.id, roles.get(thread.environmentId));
  const leadRef =
    thread == null || lead === null ? null : scopeThreadRef(thread.environmentId, lead);
  const title = useQuietThreadShellSelector(leadRef, selectTitle) ?? "Orchestrator";
  if (leadRef === null) return NONE;
  const open = (): void => {
    void navigate({
      to: "/$environmentId/$threadId",
      params: buildThreadRouteParams(leadRef),
    });
  };
  return {
    header: {
      originTitle: title,
      originDescription: `Open orchestrator: ${title}`,
      onOpenOrigin: open,
      originThreadEnvironmentId: leadRef.environmentId,
      originThreadId: leadRef.threadId,
    },
    row: {
      parentThreadLink: {
        title,
        relation: { label: "Sub-orchestrator of", actionLabel: "Open orchestrator" },
        open,
      },
    },
  };
}
