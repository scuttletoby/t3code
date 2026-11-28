/**
 * Fork: who wrote an issue's decision comments. Upstream's issue read asks GitHub for no comment
 * `authorAssociation`, so the owner-questions page (rule:
 * packages/contracts/src/forkOwnerQuestions.ts) could judge a decision by its words alone, and
 * anyone may comment on a public repository. `getIssue` hands its comments here (a seam in
 * GitHubIssueTracker.ts): each comment the rule reads as a decision gets GitHub's association from
 * the REST comment list (`author_association`), which needs no generated GraphQL type, so the
 * shared generated schema file stays upstream's. Only an issue with a decision asks it, from the
 * first decision on (`since`), so one request reads it as a rule. Every other comment, and every
 * other issue, is as upstream reads it.
 *
 * A failed read gives each decision `authorAssociation: null`, which decides nothing: the page
 * shows the question as waiting rather than take a stranger's word; so does a decision past the
 * last page read. Older comment pages (`getComments`) carry no association; the page reads only
 * the issue's detail. Decisions are read by the default rule, as the page reads them: a page that
 * reads a project's own rule must ask here with it.
 */
import {
  DEFAULT_OWNER_QUESTION_RULE,
  isOwnerDecision,
  type IssueComment,
} from "@t3tools/contracts";
import { decodeJsonResult } from "@t3tools/shared/schemaJson";
import * as Effect from "effect/Effect";
import * as Result from "effect/Result";
import * as Schema from "effect/Schema";

import * as GitHubRest from "./GitHubRest.ts";

/** GitHub's largest page of issue comments. */
const PER_PAGE = 100;
/** At most this many pages are read; a decision past them has no author (it decides nothing). */
const MAX_PAGES = 10;

const decodePage = decodeJsonResult(
  Schema.Array(
    Schema.Struct({
      node_id: Schema.String,
      html_url: Schema.String,
      author_association: Schema.String,
    }),
  ),
);

/** The issue the comments are on, as `getIssue` is asked for it. */
export interface ForkCommentAuthorsTarget {
  readonly host: string;
  readonly scope: string;
  readonly key: string;
}

/** The comments with their decisions' author association. */
export type ForkCommentAuthors = (
  target: ForkCommentAuthorsTarget,
  comments: ReadonlyArray<IssueComment>,
) => Effect.Effect<ReadonlyArray<IssueComment>>;

/** One second before the earliest decision (`since` is "updated after"), or none if unreadable. */
function sinceOf(decisions: ReadonlyArray<IssueComment>): string | undefined {
  const times = decisions.map((comment) => Date.parse(comment.createdAt));
  if (times.some((time) => Number.isNaN(time))) return undefined;
  return new Date(Math.min(...times) - 1000).toISOString();
}

/** A comment's association as read, by its node id or else its URL. */
function authorOf(found: ReadonlyMap<string, string>, comment: IssueComment): string | undefined {
  return found.get(comment.id) ?? (comment.url == null ? undefined : found.get(comment.url));
}

export const make = Effect.gen(function* () {
  const api = yield* GitHubRest.GitHubRest;

  /** Each read comment's association, by its node id and by its URL. */
  const associations = Effect.fn("ForkIssueCommentAuthors.associations")(function* (
    target: ForkCommentAuthorsTarget,
    decisions: ReadonlyArray<IssueComment>,
  ) {
    const since = sinceOf(decisions);
    const found = new Map<string, string>();
    const missing = () => decisions.some((comment) => authorOf(found, comment) === undefined);
    for (let page = 1; page <= MAX_PAGES && missing(); page += 1) {
      const after = since === undefined ? "" : `&since=${since}`;
      const query = `per_page=${PER_PAGE}&page=${page}${after}`;
      const response = yield* api.rest({
        host: target.host,
        operation: "getIssue",
        path: `repos/${target.scope}/issues/${target.key}/comments?${query}`,
      });
      const decoded = response.truncated ? undefined : decodePage(response.body);
      if (decoded === undefined || Result.isFailure(decoded)) {
        return yield* Effect.fail("GitHub returned an unreadable comment page.");
      }
      for (const comment of decoded.success) {
        found.set(comment.node_id, comment.author_association);
        found.set(comment.html_url, comment.author_association);
      }
      if (decoded.success.length < PER_PAGE) break;
    }
    return found;
  });

  const withAuthors: ForkCommentAuthors = (target, comments) => {
    const decisions = comments.filter((comment) =>
      isOwnerDecision(comment.body, DEFAULT_OWNER_QUESTION_RULE),
    );
    if (decisions.length === 0) return Effect.succeed(comments);
    return associations(target, decisions).pipe(
      Effect.orElseSucceed(() => new Map<string, string>()),
      Effect.map((found) =>
        comments.map((comment) =>
          decisions.includes(comment)
            ? {
                ...comment,
                authorAssociation: authorOf(found, comment) ?? null,
              }
            : comment,
        ),
      ),
    );
  };
  return withAuthors;
});
