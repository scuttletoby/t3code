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
 * Keep the query's previous success on a failed refresh, marked for the page to explain.
 */
export function readOfDetail(
  result: AsyncResult.AsyncResult<
    {
      readonly comments: ReadonlyArray<OwnerDecisionComment>;
      readonly events: Parameters<typeof labelEventsOf>[0];
    },
    unknown
  >,
): (OwnerQuestionRead & { readonly stale?: true }) | "unavailable" | null {
  const detail = selectEnvironmentQueryData(result);
  if (detail != null) {
    return {
      comments: detail.comments,
      labelEvents: labelEventsOf(detail.events),
      ...(AsyncResult.isFailure(result) ? { stale: true as const } : {}),
    };
  }
  return AsyncResult.isFailure(result) && !result.waiting ? "unavailable" : null;
}
