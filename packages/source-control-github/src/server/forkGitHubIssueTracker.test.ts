/**
 * Fork: what the owner-questions page (packages/contracts/src/forkOwnerQuestions.ts) needs from
 * GitHub's issue read, through the real tracker and GitHub's answer shape: a bot's label is marked
 * as a bot's (the re-ask rule), and a decision comment carries who wrote it (the author check, fork
 * file forkIssueCommentAuthors.ts).
 */
import { describe, expect, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Redacted from "effect/Redacted";
import * as Schema from "effect/Schema";
import * as HttpClient from "effect/http/HttpClient";
import * as HttpClientResponse from "effect/http/HttpClientResponse";
import * as SourceControlRateLimit from "@t3tools/source-control-core/server/SourceControlRateLimit";
import { DEFAULT_OWNER_QUESTION_RULE, ownerQuestionStatus } from "@t3tools/contracts/settings";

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
  isMinimized: false,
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
  /** The GraphQL operation, or "REST" for a REST read. */
  readonly operation: string;
  readonly variables: Record<string, unknown>;
  /** A REST read's path and query, after the API root. */
  readonly path?: string;
}

/** The tracker, answering each GraphQL operation and REST read with `answer`; each is recorded. */
function trackerAnswering(
  answer: (request: GraphQlRequest) => unknown,
  asked: GraphQlRequest[] = [],
) {
  const http = HttpClient.make((request) => {
    let entry: GraphQlRequest;
    if (request.body._tag === "Uint8Array") {
      const { query, variables } = decodeRequest(new TextDecoder().decode(request.body.body));
      const operation = query.match(/(?:query|mutation)\s+(\w+)/)?.[1] ?? "";
      entry = { operation, variables };
    } else {
      const url = new URL(request.url);
      entry = { operation: "REST", variables: {}, path: `${url.pathname}${url.search}` };
    }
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

/** GitHub's REST comment list: these comments' associations, 100 a page (`page` in the path). */
function authorsAnswer(path: string | undefined, associations: Record<string, string>) {
  const page = Number(new URLSearchParams(path?.split("?")[1]).get("page") ?? "1");
  return Object.entries(associations)
    .slice((page - 1) * 100, page * 100)
    .map(([id, association]) => ({
      id: 1,
      node_id: id,
      html_url: `https://github.com/acme/web/issues/7#issuecomment-${id}`,
      body: "",
      author_association: association,
    }));
}

const restReads = (asked: ReadonlyArray<GraphQlRequest>) =>
  asked.filter(({ operation }) => operation === "REST").map(({ path }) => path);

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
      const api = yield* trackerAnswering(({ operation, path }) =>
        operation === "IssueStatuses"
          ? NO_STATUSES
          : operation === "REST"
            ? authorsAnswer(path, { IC_1: "OWNER" })
            : detail,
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

  it.effect("gives each decision comment its author association, and asks for nothing else", () =>
    Effect.gen(function* () {
      const asked: GraphQlRequest[] = [];
      const detail = detailAnswer(
        [
          comment("IC_1", "A note before the decision.", "2026-11-09T00:00:00Z"),
          comment("IC_2", "**Owner decision:** yes.", "2026-11-10T00:00:00Z"),
          comment("IC_3", "Owner decision 2026-11-11: no, after all.", "2026-11-11T00:00:00Z"),
        ],
        [labeled("LE_1", OWNER, "2026-11-01T00:00:00Z")],
      );
      const api = yield* trackerAnswering(
        ({ operation, path }) =>
          operation === "IssueStatuses"
            ? NO_STATUSES
            : operation === "REST"
              ? authorsAnswer(path, { IC_2: "OWNER", IC_3: "NONE" })
              : detail,
        asked,
      );
      const issue = yield* api.getIssue(TARGET);
      expect(issue.comments.map((entry) => [entry.id, entry.authorAssociation])).toEqual([
        ["IC_1", undefined],
        ["IC_2", "OWNER"],
        ["IC_3", "NONE"],
      ]);
      // A comment that is no decision is as upstream reads it: no key at all.
      expect(issue.comments[0]).not.toHaveProperty("authorAssociation");
      // One read more, from just before the first decision on.
      expect(restReads(asked)).toEqual([
        "/repos/acme/web/issues/7/comments?per_page=100&page=1&since=2026-11-09T23:59:59.000Z",
      ]);
      // The owner decided; a stranger's newer "decision" does not answer for them.
      expect(ownerQuestionStatus(issue, issue.comments, DEFAULT_OWNER_QUESTION_RULE)).toBe(
        "answered",
      );
    }),
  );

  it.effect("keeps a question decided only by a stranger waiting", () =>
    Effect.gen(function* () {
      const detail = detailAnswer(
        [comment("IC_1", "Owner decision: closed, not needed.", "2026-11-10T00:00:00Z")],
        [],
      );
      const api = yield* trackerAnswering(({ operation, path }) =>
        operation === "IssueStatuses"
          ? NO_STATUSES
          : operation === "REST"
            ? authorsAnswer(path, { IC_1: "NONE" })
            : detail,
      );
      const issue = yield* api.getIssue(TARGET);
      expect(issue.comments[0]?.authorAssociation).toBe("NONE");
      expect(ownerQuestionStatus(issue, issue.comments, DEFAULT_OWNER_QUESTION_RULE)).toBe(
        "waiting",
      );
    }),
  );

  it.effect("asks no read more for an issue with no decision comment", () =>
    Effect.gen(function* () {
      const asked: GraphQlRequest[] = [];
      const detail = detailAnswer(
        [comment("IC_1", "Owner decision needed: which way?", "2026-11-10T00:00:00Z")],
        [],
      );
      const api = yield* trackerAnswering(
        ({ operation }) => (operation === "IssueStatuses" ? NO_STATUSES : detail),
        asked,
      );
      const issue = yield* api.getIssue(TARGET);
      expect(asked.map(({ operation }) => operation)).toEqual(["IssueDetailWithStatus"]);
      expect(issue.comments[0]).not.toHaveProperty("authorAssociation");
    }),
  );

  it.effect("gives decisions no author when the author read fails, so the question waits", () =>
    Effect.gen(function* () {
      const detail = detailAnswer(
        [comment("IC_1", "Owner decision: yes.", "2026-11-10T00:00:00Z")],
        [],
      );
      const api = yield* trackerAnswering(({ operation }) =>
        operation === "IssueStatuses"
          ? NO_STATUSES
          : operation === "REST"
            ? { message: "Something went wrong." }
            : detail,
      );
      const issue = yield* api.getIssue(TARGET);
      expect(issue.comments[0]?.authorAssociation).toBeNull();
      expect(ownerQuestionStatus(issue, issue.comments, DEFAULT_OWNER_QUESTION_RULE)).toBe(
        "waiting",
      );
    }),
  );

  it.effect("reads the next page of comments while a decision's author is missing", () =>
    Effect.gen(function* () {
      const asked: GraphQlRequest[] = [];
      const many = Array.from({ length: 101 }, (_, index) =>
        comment(`IC_${index}`, "Owner decision: yes.", "2026-11-10T00:00:00Z"),
      );
      const detail = detailAnswer(many, []);
      const owners = Object.fromEntries(many.map((entry) => [entry.id, "OWNER"]));
      const api = yield* trackerAnswering(
        ({ operation, path }) =>
          operation === "IssueStatuses"
            ? NO_STATUSES
            : operation === "REST"
              ? authorsAnswer(path, owners)
              : detail,
        asked,
      );
      const issue = yield* api.getIssue(TARGET);
      expect(
        restReads(asked).map((path) => new URLSearchParams(path?.split("?")[1]).get("page")),
      ).toEqual(["1", "2"]);
      expect(issue.comments.every((entry) => entry.authorAssociation === "OWNER")).toBe(true);
    }),
  );
});
