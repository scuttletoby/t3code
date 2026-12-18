/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
/**
 * Fork (issue 1824): what the page and the top thread's banner show of the commands agent guards
 * refused. Pure, so it is tested without the page.
 */
import type { GuardApproval, GuardApprovalDecideAnswer, GuardApprovals } from "@t3tools/contracts";

/** The banner's requests in this thread: those whose top orchestrator thread it is. */
export function approvalsForThread(
  approvals: ReadonlyArray<GuardApproval>,
  threadId: string,
): ReadonlyArray<GuardApproval> {
  return approvals.filter((approval) => approval.topThreadId === threadId);
}

/** What a read shows besides the rows; `null` when nothing is wrong. */
export function guardApprovalsProblem(read: GuardApprovals | null | undefined): string | null {
  if (read === undefined) return null;
  if (read === null) return "The guard approvals could not be read from this app's server.";
  if (read.state === "unreadable")
    return `The guard approvals folder cannot be read: ${read.issue}`;
  const notes = [
    read.more > 0 ? `${read.more} more waiting; decide these first.` : null,
    ...read.skipped.map((skip) => `Skipped ${skip.file}: ${skip.issue}`),
  ];
  const shown = notes.filter((note) => note !== null);
  return shown.length === 0 ? null : shown.join("\n");
}

/** One line for what a tap did. `retry`: the wake failed, so another tap may send it. */
export function decideAnswerText(answer: GuardApprovalDecideAnswer): {
  readonly text: string;
  readonly retry: boolean;
} {
  switch (answer.state) {
    case "unknown":
      return { text: "This request is gone or too old: nothing was decided.", retry: false };
    case "unreadable":
      return { text: `Not decided: ${answer.issue}`, retry: false };
    case "decided":
    case "already": {
      const verb = answer.decision === "approved" ? "Approved" : "Declined";
      const head = answer.state === "already" ? `${verb} earlier` : verb;
      const wake = answer.wake;
      switch (wake.type) {
        case "woken":
          return {
            text: `${head}. ${wake.top ? "Its thread is gone, so its top thread was" : "The thread was"} ${wake.held ? "told (it gets the message when an agent slot frees)" : "woken"}.`,
            retry: false,
          };
        case "nobody":
          return {
            text: `${head}. Its thread and top thread are gone: nobody was woken.`,
            retry: false,
          };
        case "failed":
          return { text: `${head}. ${wake.message}`, retry: true };
        case "earlier":
          return { text: `${head}. Its thread was told then.`, retry: false };
      }
    }
  }
}
