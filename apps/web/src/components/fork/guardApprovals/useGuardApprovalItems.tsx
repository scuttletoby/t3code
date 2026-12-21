/**
 * Fork (issue 1824): the commands agent guards refused in a top orchestrator thread's tree, as
 * banners above its composer (through the prompt mirror's hook, which ChatView already shows).
 * Read from the thread's own machine (fork issue 2269); the "Waiting on you" page lists every one.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentId, ScopedThreadRef } from "@t3tools/contracts";
import { ShieldAlertIcon } from "lucide-react";
import { createElement } from "react";

import type { ComposerBannerStackItem } from "../../chat/ComposerBannerStack";
import { GuardApprovalCard, guardApprovalRowKey, useGuardApprovals } from "./GuardApprovals";
import { approvalsForThread } from "./guardApprovals.logic";

const NONE: ReadonlyArray<ComposerBannerStackItem> = [];
const NO_MACHINES: ReadonlyArray<EnvironmentId> = [];

export function useGuardApprovalItems(
  threadRef: ScopedThreadRef | null,
): ReadonlyArray<ComposerBannerStackItem> {
  const environmentId = threadRef?.environmentId ?? null;
  const { rows, pressing, decide } = useGuardApprovals(
    environmentId === null ? NO_MACHINES : [environmentId],
  );
  if (threadRef === null) return NONE;
  const ids = new Set(
    approvalsForThread(
      rows.map((row) => row.approval),
      threadRef.threadId,
    ).map((approval) => approval.id),
  );
  const shown = rows.filter((row) => ids.has(row.approval.id));
  if (shown.length === 0) return NONE;
  return shown.map((row) => {
    const isOverride = row.approval.kind === "override";
    const taskLabel = row.approval.title ?? row.approval.toolName ?? "this start";
    return {
      id: `fork-guard-approval:${guardApprovalRowKey(row)}`,
      variant: "warning",
      icon: createElement(ShieldAlertIcon),
      title: isOverride ? "Allow this once?" : "A guard refused a command in this thread's work",
      description: isOverride
        ? `${row.approval.guard} blocked "${taskLabel}". Allow once lets this thread retry that exact call once.`
        : "Approve once and the thread that hit the guard is woken to run exactly this command; nothing waits meanwhile.",
      children: createElement(GuardApprovalCard, {
        row,
        pressing: pressing.has(guardApprovalRowKey(row)),
        decide,
      }),
    };
  });
}
