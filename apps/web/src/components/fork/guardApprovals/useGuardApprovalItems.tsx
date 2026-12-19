/**
 * Fork (issue 1824): the commands agent guards refused in a top orchestrator thread's tree, as
 * banners above its composer (through the prompt mirror's hook, which ChatView already shows).
 * Primary environment only; the "Waiting on you" page lists every one.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { ScopedThreadRef } from "@t3tools/contracts";
import { ShieldAlertIcon } from "lucide-react";
import { createElement } from "react";

import { usePrimaryEnvironmentId } from "../../../state/environments";
import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";
import { GuardApprovalCard, useGuardApprovals } from "./GuardApprovals";
import { approvalsForThread } from "./guardApprovals.logic";

const NONE: ReadonlyArray<ComposerBannerStackItem> = [];

export function useGuardApprovalItems(
  threadRef: ScopedThreadRef | null,
): ReadonlyArray<ComposerBannerStackItem> {
  const primaryId = usePrimaryEnvironmentId();
  const here = threadRef !== null && primaryId !== null && threadRef.environmentId === primaryId;
  const { rows, pressing, decide } = useGuardApprovals(here);
  if (!here || threadRef === null) return NONE;
  const ids = new Set(
    approvalsForThread(
      rows.map((row) => row.approval),
      threadRef.threadId,
    ).map((approval) => approval.id),
  );
  const shown = rows.filter((row) => ids.has(row.approval.id));
  if (shown.length === 0) return NONE;
  return shown.map((row) => ({
    id: `fork-guard-approval:${row.approval.id}`,
    variant: "warning",
    icon: createElement(ShieldAlertIcon),
    title: "A guard refused a command in this thread's work",
    description:
      "Approve once and the thread that hit the guard is woken to run exactly this command; nothing waits meanwhile.",
    children: createElement(GuardApprovalCard, {
      row,
      pressing: pressing.has(row.approval.id),
      decide,
    }),
  }));
}
