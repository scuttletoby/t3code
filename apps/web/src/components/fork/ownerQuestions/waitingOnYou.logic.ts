/**
 * Fork: the web half of "Waiting on you". What the page lists is shared with the phone in
 * contracts (forkOwnerQuestionList.ts); this reads one question's detail query for the rule.
 */
import { selectEnvironmentQueryData } from "@t3tools/client-runtime/state/runtime";
import {
  labelEventsOf,
  type OwnerDecisionComment,
  type OwnerQuestionRead,
} from "@t3tools/contracts";
import { AsyncResult } from "effect/reactivity";

/**
 * What the rule reads of one question from its detail read. `null` while the first read runs.
 * Never offer an answer on the strength of missing or stale comments.
 */
export function readOfDetail(
  result: AsyncResult.AsyncResult<
    {
      readonly comments: ReadonlyArray<OwnerDecisionComment>;
      readonly events: Parameters<typeof labelEventsOf>[0];
    },
    unknown
  >,
): OwnerQuestionRead | "unavailable" | null {
  if (AsyncResult.isFailure(result)) return result.waiting ? null : "unavailable";
  const detail = selectEnvironmentQueryData(result);
  if (detail != null) {
    return { comments: detail.comments, labelEvents: labelEventsOf(detail.events) };
  }
  return null;
}
