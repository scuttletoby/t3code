/**
 * Fork (issue 880): the armed PR sweep's GitHub request and answer. Questions: does each search ask
 * one repository for our pull requests only, with real repository names? Is an answer with an
 * error refused whole, except one search (that repository alone) or an id GitHub no longer
 * resolves? Does a refusal say why?
 */
import { describe, expect, it } from "@effect/vitest";

import { buildRequest, parseAnswer, pullOf, searchQueries } from "./armedGitHub.ts";

const node = (overrides: Record<string, unknown> = {}) => ({
  id: "PR_1",
  number: 1,
  url: "https://github.com/acme/app/pull/1",
  title: "One",
  state: "OPEN",
  merged: false,
  headRefOid: "a".repeat(40),
  mergeable: "MERGEABLE",
  repository: { nameWithOwner: "acme/app" },
  autoMergeRequest: { enabledAt: "2026-11-27T00:00:00Z" },
  commits: { nodes: [] },
  ...overrides,
});

describe("searchQueries", () => {
  it("one search per repository, each once, only our open pull requests (never all of them)", () => {
    const repositories = Array.from(
      { length: 30 },
      (_, index) => `owner-${index}/repository-${index}`,
    );
    const searches = searchQueries([...repositories, repositories[0]!]);
    expect(searches).toHaveLength(30);
    for (const search of searches) {
      expect(search.query.length).toBeLessThanOrEqual(256);
      expect(search.query).toContain("author:@me");
      expect(search.query.match(/repo:/g)).toHaveLength(1);
      expect(search.query).toContain(`repo:${search.repository}`);
    }
  });

  it("never sends a name that is not owner/name", () => {
    expect(searchQueries(['acme/app" OR x', "acme/app"])).toEqual([
      {
        repository: "acme/app",
        query: "is:pr is:open archived:false author:@me repo:acme/app",
        after: null,
      },
    ]);
    expect(searchQueries([])).toEqual([]);
  });
});

describe("parseAnswer", () => {
  const searches = [
    { repository: "acme/app", query: "is:pr repo:acme/app", after: null },
    { repository: "acme/big", query: "is:pr repo:acme/big", after: null },
  ];
  const empty = { nodes: [] };

  it("reads pull requests and the next page of a search", () => {
    const parsed = parseAnswer(searches, {
      data: {
        s0: { pageInfo: { hasNextPage: true, endCursor: "c1" }, nodes: [node()] },
        s1: empty,
      },
    });
    expect(parsed).toMatchObject({
      pulls: [{ id: "PR_1", armed: true, state: "open", mergeable: "mergeable" }],
      more: [{ repository: "acme/app", query: "is:pr repo:acme/app", after: "c1" }],
      failed: [],
    });
  });

  it("refuses an answer without data or with an error outside one search, and says why", () => {
    expect(parseAnswer(searches, { errors: [{ message: "rate limited" }], data: null })).toEqual({
      error: "GitHub gave no data: rate limited",
    });
    // An HTTP refusal: gh prints GitHub's JSON body, with a message and no data.
    expect(
      parseAnswer(searches, {
        message: "You have exceeded a secondary rate limit.",
        documentation_url: "https://docs.github.com",
      }),
    ).toEqual({ error: "GitHub gave no data: You have exceeded a secondary rate limit." });
    expect(parseAnswer(searches, { message: "Bad credentials" })).toEqual({
      error: "GitHub gave no data: Bad credentials",
    });
    expect(
      parseAnswer(searches, { errors: [{ message: "boom" }], data: { s0: empty, s1: empty } }),
    ).toHaveProperty("error");
  });

  it("an error in one search leaves out that repository alone", () => {
    const parsed = parseAnswer(searches, {
      errors: [{ message: "boom", path: ["s1"] }],
      data: { s0: { nodes: [node()] }, s1: null },
    });
    expect(parsed).toMatchObject({
      pulls: [{ id: "PR_1" }],
      failed: [{ repository: "acme/big", message: "boom" }],
    });
    expect(parseAnswer(searches, { data: { s0: empty } })).toMatchObject({
      failed: [{ repository: "acme/big", message: "GitHub gave no list" }],
    });
  });

  it("takes an unresolved followed id as unknown, not as a refusal", () => {
    const parsed = parseAnswer(searches, {
      errors: [{ message: "Could not resolve to a node", path: ["followed", 0] }],
      data: {
        s0: empty,
        s1: empty,
        followed: [null, node({ id: "PR_2", state: "CLOSED" })],
      },
    });
    expect(parsed).toMatchObject({
      pulls: [{ id: "PR_2", state: "closed" }],
      failed: [],
      resolved: ["PR_2"],
    });
  });

  it("reads check runs and status contexts", () => {
    const pull = pullOf(
      node({
        merged: true,
        state: "MERGED",
        autoMergeRequest: null,
        commits: {
          nodes: [
            {
              commit: {
                statusCheckRollup: {
                  contexts: {
                    nodes: [
                      { __typename: "CheckRun", name: "a", status: "QUEUED", conclusion: null },
                      {
                        __typename: "CheckRun",
                        name: "b",
                        status: "COMPLETED",
                        conclusion: "CANCELLED",
                        completedAt: "2026-11-27T00:00:00Z",
                      },
                      {
                        __typename: "CheckRun",
                        name: "c",
                        status: "COMPLETED",
                        conclusion: "SKIPPED",
                      },
                      {
                        __typename: "StatusContext",
                        context: "d",
                        state: "ERROR",
                        createdAt: "2026-11-27T00:00:00Z",
                      },
                      { __typename: "StatusContext", context: "e", state: "EXPECTED" },
                    ],
                  },
                },
              },
            },
          ],
        },
      }),
    );
    expect(pull).toMatchObject({ state: "merged", armed: false });
    expect(pull?.checks.map((check) => `${check.name}:${check.state}`)).toEqual([
      "a:pending",
      "b:failure",
      "c:success",
      "d:failure",
      "e:pending",
    ]);
  });

  it("puts the followed ids in the same request as the searches", () => {
    const document = buildRequest(searches, ["PR_1", "PR_2"]);
    expect(document).toContain("s0: search(");
    expect(document).toContain('followed: nodes(ids: ["PR_1","PR_2"])');
  });
});
