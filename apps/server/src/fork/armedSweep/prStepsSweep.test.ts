/**
 * Fork (issue 862, fix 2): one steps sweep over a fake GitHub. It asks GitHub as little as it can
 * (one list page, details of the green heads only), refuses a partial answer whole, and reads the
 * queue config at the default branch.
 */
import { describe, expect, it } from "@effect/vitest";
import * as Effect from "effect/Effect";

import { DEFAULT_LABELS } from "./prSteps.ts";
import { buildListRequest, parseDetailAnswer, parseListAnswer } from "./prStepsGitHub.ts";
import { StepsError, sweepSteps, type StepsWorld } from "./prStepsSweep.ts";
import { readStepsRequest } from "./prStepsRoute.ts";

const HEAD = "a".repeat(40);
const NOW = Date.parse("2026-11-29T12:00:00Z");

const CONFIG = JSON.stringify({
  required_checks: ["ci-result", "head_check"],
  bot_logins: [],
  lens_author_associations: ["OWNER"],
  override: { prefix: "override for head", author_association: "OWNER" },
  head_check: "head_check",
  review: {
    version: 1,
    mode: "enforce",
    rules: [{ name: "code", weight: "normal", paths: ["**"], lenses: ["code"] }],
    lenses: { code: { prompt: "lenses/code.md" }, approach: { prompt: "lenses/approach.md" } },
    min_lenses: { critical: 2, normal: 1, light: 0 },
    rounds: { approach_at: null, max: 2, approach_lens: "approach" },
    findings: true,
    override_authors: [],
    state_line: false,
  },
});

const run = (name: string, conclusion: string | null, detailsUrl = `https://x.test/${name}`) => ({
  __typename: "CheckRun",
  name,
  status: conclusion === null ? "IN_PROGRESS" : "COMPLETED",
  conclusion,
  completedAt: conclusion === null ? null : "2026-11-29T11:00:00Z",
  detailsUrl,
});

const node = (number: number, runs: ReadonlyArray<object>, extra: object = {}) => ({
  id: `PR_${number}`,
  number,
  url: `https://github.com/acme/app/pull/${number}`,
  title: `Pull ${number}`,
  state: "OPEN",
  merged: false,
  headRefOid: HEAD,
  mergeable: "MERGEABLE",
  repository: { nameWithOwner: "acme/app" },
  autoMergeRequest: null,
  isDraft: false,
  labels: { nodes: [] },
  commits: { nodes: [{ commit: { statusCheckRollup: { contexts: { nodes: runs } } } }] },
  ...extra,
});

const lensComment = {
  createdAt: "2026-11-29T11:30:00Z",
  body: `lens: code · reviewer: x · read at: ${HEAD}\nblocker: none\nmajor: none`,
  url: "https://github.com/acme/app/pull/1#c1",
  authorAssociation: "OWNER",
  includesCreatedEdit: false,
  isMinimized: false,
  author: { login: "owner", __typename: "User" },
};

/** A GitHub that answers list documents with `pulls` and detail documents from `details`. */
function fakeGitHub(pulls: ReadonlyArray<object>, details: Record<string, object>) {
  const documents: string[] = [];
  const world: StepsWorld = {
    graphql: (document) =>
      Effect.sync(() => {
        documents.push(document);
        if (document.includes("search(")) {
          return {
            data: {
              s0: { pageInfo: { hasNextPage: false, endCursor: null }, nodes: pulls },
              config: { object: { text: CONFIG } },
            },
          };
        }
        const ids = [...document.matchAll(/"(PR_\d+)"/gu)].map((m) => m[1]!);
        return { data: { pulls: ids.map((id) => details[id]) } };
      }),
  };
  return { world, documents };
}

const request = {
  repository: "acme/app",
  configPath: ".github/pr-queue.json",
  labels: DEFAULT_LABELS,
  rerunGraceMinutes: 12,
};

describe("pull request steps sweep", () => {
  it.effect("reads details of green heads only, and judges each open pull request", () =>
    Effect.gen(function* () {
      const { world, documents } = fakeGitHub(
        [
          node(1, [run("ci-result", "SUCCESS")]),
          node(2, [run("ci-result", null)]),
          node(3, [run("ci-result", "FAILURE"), run("test", "FAILURE")]),
          node(4, [run("ci-result", "SUCCESS")], { isDraft: true }),
        ],
        {
          PR_1: {
            id: "PR_1",
            headRefOid: HEAD,
            comments: { nodes: [lensComment] },
            reviews: { nodes: [] },
            files: { totalCount: 1, nodes: [{ path: "src/a.ts", changeType: "MODIFIED" }] },
          },
        },
      );
      const answer = yield* sweepSteps(world, request, NOW);
      expect(documents).toHaveLength(2);
      expect(documents[1]).toContain('"PR_1"');
      expect(documents[1]).not.toContain('"PR_2"');
      expect(answer.steps.map((row) => [row.number, row.step.type])).toEqual([
        [1, "label"],
        [2, "wait"],
        [3, "fix"],
        [4, "skip"],
      ]);
      expect(answer.steps[2]!.step).toEqual({
        type: "fix",
        failing: [
          { name: "ci-result", url: "https://x.test/ci-result" },
          { name: "test", url: "https://x.test/test" },
        ],
      });
    }),
  );

  it.effect("waits for a pull request whose head moved between its two reads", () =>
    Effect.gen(function* () {
      const { world } = fakeGitHub([node(1, [run("ci-result", "SUCCESS")])], {
        PR_1: {
          id: "PR_1",
          headRefOid: "b".repeat(40),
          comments: { nodes: [] },
          reviews: { nodes: [] },
          files: { totalCount: 0, nodes: [] },
        },
      });
      const answer = yield* sweepSteps(world, request, NOW);
      expect(answer.steps[0]!.step).toMatchObject({ type: "wait" });
    }),
  );

  it.effect("refuses the sweep whole on a GraphQL error: a partial list is never judged", () =>
    Effect.gen(function* () {
      const world: StepsWorld = {
        graphql: () =>
          Effect.succeed({ data: { s0: null }, errors: [{ message: "rate limited" }] }),
      };
      const error = yield* sweepSteps(world, request, NOW).pipe(Effect.flip);
      expect(error).toBeInstanceOf(StepsError);
      expect(error.message).toContain("rate limited");
    }),
  );
});

describe("pull request steps: GitHub reads", () => {
  it("asks for the queue config on the first page only, and never sends a bad path", () => {
    const search = { query: "is:pr repo:acme/app", after: null };
    expect(buildListRequest("acme/app", search, ".github/pr-queue.json")).toContain(
      '"HEAD:.github/pr-queue.json"',
    );
    expect(buildListRequest("acme/app", search, null)).not.toContain("HEAD:");
    expect(buildListRequest("acme/app", search, 'a" } x')).not.toContain("HEAD:");
  });

  it("keeps the search's next page", () => {
    const search = { query: "q", after: null };
    const answer = parseListAnswer(search, {
      data: { s0: { pageInfo: { hasNextPage: true, endCursor: "c2" }, nodes: [] } },
    });
    expect(answer).toMatchObject({ more: { query: "q", after: "c2" }, config: null });
  });

  it("reads a later successful run of a check as not failed", () => {
    const answer = parseListAnswer(
      { query: "q", after: null },
      {
        data: {
          s0: {
            pageInfo: { hasNextPage: false },
            nodes: [node(1, [run("test", "FAILURE"), run("test", "SUCCESS")])],
          },
        },
      },
    );
    expect("pulls" in answer && answer.pulls[0]!.failedRuns).toEqual([]);
  });

  it("does not plan a pull request with a rename, too many files, or a pending review", () => {
    const details = parseDetailAnswer({
      data: {
        pulls: [
          {
            id: "PR_1",
            headRefOid: HEAD,
            comments: { nodes: [] },
            reviews: { nodes: [{ ...lensComment, state: "PENDING", submittedAt: null }] },
            files: { totalCount: 1, nodes: [{ path: "b.ts", changeType: "RENAMED" }] },
          },
          {
            id: "PR_2",
            headRefOid: HEAD,
            comments: { nodes: [] },
            reviews: { nodes: [] },
            files: { totalCount: 101, nodes: [] },
          },
        ],
      },
    });
    if ("error" in details) throw new Error(details.error);
    expect(details.get("PR_1")).toEqual({
      head: HEAD,
      posts: [],
      changes: "a renamed file (b.ts)",
    });
    expect(details.get("PR_2")!.changes).toBe("more than 100 files");
  });
});

describe("pull request steps: the request", () => {
  it("takes a repository and fills in the defaults", () => {
    expect(readStepsRequest({ repository: "acme/app" })).toEqual({
      repository: "acme/app",
      configPath: ".github/fork-pr-queue.json",
      labels: DEFAULT_LABELS,
      rerunGraceMinutes: 12,
    });
  });

  it("refuses a bad repository, path, grace or labels", () => {
    expect(typeof readStepsRequest({ repository: "acme" })).toBe("string");
    expect(typeof readStepsRequest({ repository: "acme/app", configPath: "../x" })).toBe("string");
    expect(typeof readStepsRequest({ repository: "acme/app", rerunGraceMinutes: -1 })).toBe(
      "string",
    );
    expect(typeof readStepsRequest({ repository: "acme/app", labels: { ready: "x" } })).toBe(
      "string",
    );
  });
});
