import type { PullRequestComment } from "@t3tools/contracts/pullRequest";
import type { evaluatePullRequestWatch } from "../orchestration-v2/pullRequestWatch.ts";
import { currentPullRequestHoldOf, withPullRequestHold } from "./pullRequestHold.ts";

function isReportOnly({ author, body }: PullRequestComment) {
  return (
    (author?.isBot === true || author?.login.endsWith("[bot]") === true) &&
    /^(?:<!--[^\n]*?-->\s*)?<!-- t3:report-only -->/.test(body)
  );
}

const skipReportOnly =
  (evaluate: typeof evaluatePullRequestWatch): typeof evaluatePullRequestWatch =>
  (watch, detail, remarks, now) => {
    const news = remarks?.filter((remark) => !isReportOnly(remark)) ?? null;
    const report = evaluate(watch, detail, news, now);
    if (news?.length === remarks?.length) return report;
    const { remarksThrough, remarkIds } = evaluate(watch, detail, remarks, now).next;
    return { ...report, next: { ...report.next, remarksThrough, remarkIds } };
  };

// Wrapped from outside: a migration imports pullRequestWatch.ts, so it must stay upstream's text.
/** Marked bot reports count as read without being news, and held pull requests do not wake on their hold check. */
export const passingReports = (
  evaluate: typeof evaluatePullRequestWatch,
): typeof evaluatePullRequestWatch =>
  withPullRequestHold(skipReportOnly(evaluate), currentPullRequestHoldOf);
