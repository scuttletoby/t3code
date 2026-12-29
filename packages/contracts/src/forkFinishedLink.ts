import * as Schema from "effect/Schema";
import { IsoDateTime } from "./baseSchemas.ts";
import type {
  ThreadPullRequestLinkSource,
  ThreadPullRequestSnapshot,
  ThreadPullRequestStack,
} from "./threadPullRequest.ts";

/** Details retained for settlement on an automatically dismissed link. */
export function historyFields(
  source: typeof ThreadPullRequestLinkSource,
  snapshot: typeof ThreadPullRequestSnapshot,
  stack: typeof ThreadPullRequestStack,
) {
  return {
    finishedLink: Schema.optional(
      Schema.Struct({
        source,
        snapshot,
        stack: Schema.NullOr(stack),
        linkedAt: IsoDateTime,
        reviewTarget: Schema.optional(Schema.Boolean),
      }),
    ),
  };
}
