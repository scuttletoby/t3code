/**
 * Fork (issue 1824): the commands agent guards refused in a top orchestrator thread's tree, as one
 * banner above its composer, however many are open (issue 2404) (through the prompt mirror's hook, which ChatView already shows).
 * Read from the thread's own machine (fork issue 2269); the "Waiting on you" page lists every one.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentId, ScopedThreadRef } from "@t3tools/contracts";
import { ShieldAlertIcon } from "lucide-react";
import { createElement } from "react";

import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";
import { GuardApprovalLines, useGuardApprovals } from "./GuardApprovals";
import { approvalsForThread } from "./guardApprovals.logic";

const NONE: ReadonlyArray<ComposerBannerStackItem> = [];
const NO_MACHINES: ReadonlyArray<EnvironmentId> = [];

export function useGuardApprovalItems(
  threadRef: ScopedThreadRef | null,
): ReadonlyArray<ComposerBannerStackItem> {
  const environmentId = threadRef?.environmentId ?? null;
  const approvals = useGuardApprovals(environmentId === null ? NO_MACHINES : [environmentId]);
  if (threadRef === null) return NONE;
  const ids = new Set(
    approvalsForThread(
      approvals.rows.map((row) => row.approval),
      threadRef.threadId,
    ).map((approval) => approval.id),
  );
  const shown = approvals.rows.filter((row) => ids.has(row.approval.id));
  if (shown.length === 0) return NONE;
  const open = shown.filter((row) => row.unwoken === null).length;
  return [
    {
      id: "fork-guard-approvals",
      variant: "warning",
      icon: createElement(ShieldAlertIcon),
      title:
        open === 0
          ? "Decided, but the thread was not told"
          : open === 1
            ? "Allow this once?"
            : `Allow these once? ${open} requests`,
      description:
        "Review a request to see its exact call; Allow once lets the thread retry it once.",
      children: createElement(GuardApprovalLines, { rows: shown, approvals }),
    },
  ];
}
