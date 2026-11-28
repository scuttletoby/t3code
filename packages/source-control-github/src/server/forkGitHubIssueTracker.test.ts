/**
 * Fork: what the owner-questions page (packages/contracts/src/forkOwnerQuestions.ts) needs from
 * GitHub's issue read, through the real tracker and GitHub's answer shape: a bot's label is marked
 * as a bot's (the re-ask rule).
 */
import { describe, expect, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Redacted from "effect/Redacted";
import * as Schema from "effect/Schema";
import { HttpClient, HttpClientResponse } from "effect/http";
import * as SourceControlRateLimit from "@t3tools/source-control-core/server/SourceControlRateLimit";
import { DEFAULT_OWNER_QUESTION_RULE, ownerQuestionStatus } from "@t3tools/contracts";

import * as GitHubAppSignIn from "./GitHubAppSignIn.ts";
import * as GitHubCredentials from "./GitHubCredentials.ts";
import * as GitHubIssueTracker from "./GitHubIssueTracker.ts";
import * as GitHubQuota from "./GitHubQuota.ts";
import * as GitHubRest from "./GitHubRest.ts";

const PAGE = { hasNextPage: false, endCursor: null };
const OWNER = { __typename: "User", login: "octo-owner", avatarUrl: "https://avatars/octo-owner" };
const BOT = { __typename: "Bot", login: "github-actions", avatarUrl: "https://avatars/actions" };

const comment = (id: string, body: string, createdAt: string) => ({
  __typename: "IssueComment",
  id,
  author: OWNER,
  body,
  createdAt,
  url: `https://github.com/acme/web/issues/7#issuecomment-${id}`,
  reactionGroups: [],
});

/** GitHub's answer to the issue detail query: an owner question with these comments and events. */
function detailAnswer(
  comments: ReadonlyArray<ReturnType<typeof comment>>,
  timeline: ReadonlyArray<unknown>,
) {
  return {
    data: {
      viewer: { login: "octo-owner" },
      repository: {
        viewerPermission: "ADMIN",
        planningStatuses: null,
        issue: {
          __typename: "Issue",
          viewerCanSetStatus: true,
          status: null,
          number: 7,
          title: "Owner question: may agents merge?",
          url: "https://github.com/acme/web/issues/7",
          author: { ...OWNER, name: null },
          state: "OPEN",
          stateReason: null,
          createdAt: "2026-11-01T00:00:00Z",
          updatedAt: "2026-11-20T00:00:00Z",
          closedAt: null,
          comments: {
            totalCount: comments.length,
            pageInfo: { hasPreviousPage: false, startCursor: null },
            nodes: comments,
          },
          assignees: { pageInfo: PAGE, nodes: [] },
          labels: {
            pageInfo: PAGE,
            nodes: [{ name: "status:needs-owner-decision", color: "ededed" }],
          },
          body: "",
          viewerCanUpdate: true,
          viewerCanClose: true,
          viewerCanReopen: false,
          reactionGroups: [],
          closedByPullRequestsReferences: { pageInfo: PAGE, nodes: [] },
          timelineItems: { nodes: timeline },
        },
      },
    },
  };
}

const labeled = (id: string, actor: unknown, createdAt: string) => ({
  __typename: "LabeledEvent",
  id,
  createdAt,
  actor,
  label: { name: "status:needs-owner-decision" },
});

const decodeRequest = Schema.decodeUnknownSync(
  Schema.fromJsonString(
    Schema.Struct({
      query: Schema.String,
      variables: Schema.Record(Schema.String, Schema.Unknown),
    }),
  ),
);

interface GraphQlRequest {
  readonly operation: string;
  readonly variables: Record<string, unknown>;
}

/** The tracker, answering each GraphQL operation with `answer`; each one asked is recorded. */
function trackerAnswering(
  answer: (request: GraphQlRequest) => unknown,
  asked: GraphQlRequest[] = [],
) {
  const http = HttpClient.make((request) => {
    if (request.body._tag !== "Uint8Array") return Effect.die("Expected a GraphQL JSON request.");
    const { query, variables } = decodeRequest(new TextDecoder().decode(request.body.body));
    const operation = query.match(/(?:query|mutation)\s+(\w+)/)?.[1] ?? "";
    const entry = { operation, variables };
    asked.push(entry);
    return Effect.succeed(
      HttpClientResponse.fromWeb(
        request,
        new Response(JSON.stringify(answer(entry)), {
          headers: { "content-type": "application/json" },
        }),
      ),
    );
  });
  return GitHubIssueTracker.make.pipe(
    Effect.provide(
      GitHubRest.layer.pipe(
        Layer.provideMerge(
          Layer.mergeAll(
            GitHubQuota.layer,
            SourceControlRateLimit.layer,
            Layer.mock(GitHubCredentials.GitHubCredentials)({
              saved: () => Effect.succeedNone,
              get: (host) =>
                Effect.succeed({
                  host,
                  token: Redacted.make("test-token"),
                  source: "gh" as const,
                  fingerprint: "test",
                }),
            }),
            Layer.mock(GitHubAppSignIn.GitHubAppSignIn)({
              enabled: false,
              token: () => Effect.succeedNone,
              invalidate: () => Effect.void,
            }),
            Layer.succeed(HttpClient.HttpClient, http),
          ),
        ),
      ),
    ),
  );
}

const NO_STATUSES = {
  data: {
    repository: { planningStatuses: null, issue: { viewerCanSetStatus: true, status: null } },
  },
};

const TARGET = { cwd: "/w", host: "github.com", scope: "acme/web", key: "7" };

describe("GitHub issue read for owner questions (fork)", () => {
  it.effect("marks a bot's label event as a bot's, and a person's as not", () =>
    Effect.gen(function* () {
      const detail = detailAnswer(
        [comment("IC_1", "Owner decision: yes.", "2026-11-10T00:00:00Z")],
        [
          labeled("LE_1", OWNER, "2026-11-01T00:00:00Z"),
          labeled("LE_2", BOT, "2026-11-12T00:00:00Z"),
        ],
      );
      const api = yield* trackerAnswering(({ operation }) =>
        operation === "IssueStatuses" ? NO_STATUSES : detail,
      );
      const issue = yield* api.getIssue(TARGET);
      const actors = issue.events.map((event) => [event.id, event.actor?.isBot === true]);
      expect(actors).toEqual([
        ["LE_1", false],
        ["LE_2", true],
      ]);
      // A bot carries the mark, a person no key at all (as upstream's pull request actors).
      expect(issue.events[0]?.actor).not.toHaveProperty("isBot");
      expect(issue.author).not.toHaveProperty("isBot");
      // The page's reading: the action's label after the decision does not ask again.
      const labelEvents = issue.events.flatMap((event) =>
        event.kind === "labeled"
          ? [
              {
                label: event.detail,
                byBot: event.actor?.isBot === true,
                createdAt: event.createdAt,
              },
            ]
          : [],
      );
      expect(
        ownerQuestionStatus(issue, issue.comments, DEFAULT_OWNER_QUESTION_RULE, labelEvents),
      ).toBe("answered");
    }),
  );
});
