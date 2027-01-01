// oxlint-disable effecttsgo/node-builtin-import -- the evaluator is synchronous; Effect's Crypto is not.
/**
 * Fork: a bot can save the same status comment again, and each save has a new edit time.
 * Such a save is news only when something else changed: the text, the head, a review or a check
 * attempt. Goes once upstream's own comparison arrives.
 */
import type {
  PullRequestComment,
  PullRequestDetail,
  PullRequestRef,
  ThreadPullRequestWatch,
} from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as NodeCrypto from "node:crypto";

import type { evaluatePullRequestWatch } from "../orchestration-v2/pullRequestWatch.ts";
import type * as PullRequestService from "../pullRequest/PullRequestService.ts";
import { isReportOnly } from "./reportOnly.ts";

type Evaluate = typeof evaluatePullRequestWatch;
type Detail = Parameters<Evaluate>[1] &
  Partial<Pick<PullRequestDetail, "state" | "reviewDecision" | "observedAt">>;

const digest = (value: unknown) =>
  NodeCrypto.createHash("sha256").update(JSON.stringify(value)).digest("base64url");

// A rerun gets a new job ID. Other checks can keep their URL, so a new attempt would not show.
const ATTEMPT_URL = /\/actions\/runs\/\d+\/job\/\d+/;

/** What a repeated save must leave unchanged; undefined when a new attempt could be missed. */
function evidenceOf(detail: Detail): string | undefined {
  const { checks } = detail;
  if (
    (detail.state !== undefined && detail.state !== "open") ||
    detail.headSha === undefined ||
    detail.mergeability !== "mergeable" ||
    detail.rebaseRequired === true ||
    detail.reviewDecision === undefined ||
    checks.length === 0 ||
    !checks.every(
      (check) =>
        check.placeholder !== true &&
        check.status !== "pending" &&
        check.status !== "action-required" &&
        ATTEMPT_URL.test(check.url ?? ""),
    )
  ) {
    return undefined;
  }
  return digest([
    detail.headSha,
    detail.reviewDecision,
    detail.mergeQueueRemoval?.id ?? null,
    checks.map((check) => [check.name, check.status, check.url].join("\n")).toSorted(),
  ]);
}

// Kept in the watch's `remarkIds` beside the comment's own ID: saved in one step with the wake, so a
// restart does not repeat it, and a server without this file matches it to no comment.
const TOLD = "told:";

const skipRepeatedSaves =
  (evaluate: Evaluate, onRepeat: () => void): Evaluate =>
  (watch, detail, remarks, now) => {
    const report = evaluate(watch, detail, remarks, now);
    const through = Date.parse(watch.remarksThrough);
    const recent = (remarks ?? []).filter((remark) => {
      const at = Date.parse(remark.editedAt ?? remark.createdAt);
      return (
        (at > through || (at === through && !watch.remarkIds.includes(remark.id))) &&
        !isReportOnly(remark)
      );
    });
    const before = watch.remarkIds.filter((id) => id.startsWith(TOLD));
    const withTold = (told: ReadonlyArray<string>) => ({
      ...report.next,
      remarkIds: [...report.next.remarkIds.filter((id) => !id.startsWith(TOLD)), ...told],
    });
    if (recent.length === 0) return { ...report, next: withTold(before) };
    const evidence = evidenceOf(detail);
    const news = report.changes.find((change) => change.kind === "remarks")?.remarks ?? [];
    const saves = news.filter(
      ({ kind, author, body }) =>
        kind === "issue-comment" && author?.isBot === true && body.trim() !== "",
    );
    if (evidence === undefined) return { ...report, next: withTold([]) };
    const told = saves.map(({ id, body }) => {
      const comment = `${TOLD}${evidence}:${digest(id)}:`;
      return { comment, save: `${comment}${digest(body)}` };
    });
    // Any other comment, the agent's own too, may ask a bot to look again: its answer is news.
    const onlySaves = saves.length === recent.length;
    const next = withTold([
      ...before.filter(
        (save) =>
          onlySaves &&
          save.startsWith(`${TOLD}${evidence}:`) &&
          !told.some(({ comment }) => save.startsWith(comment)),
      ),
      ...told.map(({ save }) => save),
    ]);
    if (
      !onlySaves ||
      report.changes.length > 1 ||
      !told.every(({ save }) => before.includes(save))
    ) {
      return { ...report, next };
    }
    onRepeat();
    return { changes: [], next: { ...next, wakes: watch.wakes }, exhausted: false };
  };

/**
 * The evaluator for one read. The detail loads beside the comments, so a retry can finish after it
 * and the save then reports that retry. A repeat is skipped only if a detail read after the
 * comments shows the same evidence; otherwise the save is news and the first detail is outdated.
 */
export const confirmRepeatedSaves = Effect.fn("RepeatedSaves.confirm")(function* (
  evaluate: Evaluate,
  pullRequests: Pick<PullRequestService.PullRequestService["Service"], "detail" | "invalidate">,
  read: {
    readonly reference: PullRequestRef;
    readonly targets: ReadonlyArray<{ readonly watch: ThreadPullRequestWatch }>;
    readonly detail: Detail;
    readonly remarks: ReadonlyArray<PullRequestComment> | null;
    readonly now: number;
  },
) {
  let repeated = false;
  const skipping = skipRepeatedSaves(evaluate, () => {
    repeated = true;
  });
  for (const { watch } of read.targets) skipping(watch, read.detail, read.remarks, read.now);
  if (!repeated) return { evaluate: skipping, outdated: false };
  const askedAt = yield* Clock.currentTimeMillis;
  const { reference } = read;
  const latest: Detail | undefined = yield* pullRequests
    .invalidate({ reference })
    .pipe(
      Effect.andThen(pullRequests.detail({ ...reference, allowStale: false })),
      Effect.option,
      Effect.map(Option.getOrUndefined),
    );
  // A cached answer, kept when the cache could not be cleared, proves nothing about now.
  const confirmed =
    latest !== undefined &&
    (latest.observedAt ?? Number.NEGATIVE_INFINITY) >= askedAt &&
    evidenceOf(latest) === evidenceOf(read.detail);
  return confirmed ? { evaluate: skipping, outdated: false } : { evaluate, outdated: true };
});
