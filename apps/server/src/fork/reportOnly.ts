import type { PullRequestComment } from "@t3tools/contracts";

export function isReportOnly({ author, body }: PullRequestComment) {
  return (
    (author?.isBot === true || author?.login.endsWith("[bot]") === true) &&
    /^(?:<!--[^\n]*?-->\s*)?<!-- t3:report-only -->/.test(body)
  );
}
