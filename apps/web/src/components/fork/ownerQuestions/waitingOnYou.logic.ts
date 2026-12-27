/**
 * Fork: the web half of "Waiting on you". What the page lists is shared with the phone in
 * contracts (forkOwnerQuestionList.ts); this reads one question's detail query for the rule.
 */
import { selectEnvironmentQueryData } from "@t3tools/client-runtime/state/runtime";
import {
  labelEventsOf,
  type OwnerDecisionComment,
  type OwnerQuestionRead,
} from "@t3tools/contracts/settings";
import * as AsyncResult from "effect/reactivity/AsyncResult";

/**
 * What the rule reads of one question from its detail read. `null` while the first read runs. A
 * read that failed counts as no answer (no comments), so the question shows rather than hiding
 * behind the error.
 */
export function readOfDetail(
  result: AsyncResult.AsyncResult<
    {
      readonly comments: ReadonlyArray<OwnerDecisionComment>;
      readonly events: Parameters<typeof labelEventsOf>[0];
    },
    unknown
  >,
): OwnerQuestionRead | null {
  const detail = selectEnvironmentQueryData(result);
  if (detail != null) {
    return { comments: detail.comments, labelEvents: labelEventsOf(detail.events) };
  }
  return AsyncResult.isFailure(result) && !result.waiting
    ? { comments: [], labelEvents: [] }
    : null;
}
