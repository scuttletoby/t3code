/**
 * Fork (issue 1824): a machine's commands its agent guards refused, and a person's Approve or
 * Decline, over that machine's `fork.ownerRead` / `fork.ownerAct` (fork issue 2269), so each is
 * decided on the machine that keeps it.
 */
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import type {
  GuardApproval,
  GuardApprovalDecideAnswer,
  GuardApprovalDecision,
  GuardApprovals,
} from "@t3tools/contracts/settings";

import { actOwnerView, readOwnerView } from "../ownerViews/ownerViewsApi";

/** `"not_run"`: that machine keeps none. `null`: not read (offline, an older server, refused). */
export async function readGuardApprovals(
  environmentId: EnvironmentId,
  options: { readonly signal?: AbortSignal } = {},
): Promise<GuardApprovals | "not_run" | null> {
  const answer = await readOwnerView(environmentId, { view: "guardApprovals" }, options);
  return answer === null || answer === "not_run" ? answer : answer.approvals;
}

/** Rejects with what to show when the machine did not take it. */
export async function decideGuardApproval(
  environmentId: EnvironmentId,
  shown: Pick<GuardApproval, "id" | "commandSha256" | "cwd">,
  decision: GuardApprovalDecision,
): Promise<GuardApprovalDecideAnswer> {
  const answer = await actOwnerView(environmentId, {
    act: "guardDecide",
    id: shown.id,
    decision,
    commandSha256: shown.commandSha256,
    cwd: shown.cwd,
  });
  if (answer.act !== "guardDecide") throw new Error("The machine's answer could not be read.");
  return answer.answer;
}
