/**
 * Fork (issue 862, fix 2): one steps sweep over a fake GitHub. It asks GitHub as little as it can
 * (one list page, details of the green heads only), refuses a partial answer whole, and reads the
 * queue config at the default branch.
 */
import { describe, expect, it } from "@effect/vitest";
import * as Effect from "effect/Effect";

import { DEFAULT_LABELS, DEFAULT_REVIEWERS } from "./prSteps.ts";
import { buildListRequest, parseDetailAnswer, parseListAnswer } from "./prStepsGitHub.ts";
import { StepsError, sweepSteps, type StepsWorld } from "./prStepsSweep.ts";
import { STEPS_CONTRACT, ownChangeKey, readStepsRequest } from "./prStepsRoute.ts";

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
    rules: [
      { name: "gate", weight: "critical", paths: [".github/**"], lenses: ["code", "state"] },
      { name: "code", weight: "normal", paths: ["**"], lenses: ["code"] },
    ],
    lenses: {
      code: { prompt: "lenses/code.md" },
      state: { prompt: "lenses/state.md" },
      approach: { prompt: "lenses/approach.md" },
    },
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
  isCrossRepository: false,
  baseRefName: "main",
  labels: { totalCount: 0, nodes: [] },
  commits: {
    nodes: [
      {
        commit: {
          committedDate: "2026-11-29T10:00:00Z",
          statusCheckRollup: { contexts: { pageInfo: { hasNextPage: false }, nodes: runs } },
        },
      },
    ],
  },
  ...extra,
});

const whole = { pageInfo: { hasPreviousPage: false, hasNextPage: false } };
/** One pull request's detail node, every page read whole unless `extra` says otherwise. */
const detail = (id: string, extra: object = {}) => ({
  id,
  headRefOid: HEAD,
  comments: { ...whole, nodes: [] },
  reviews: { ...whole, nodes: [] },
  reviewThreads: { ...whole, nodes: [] },
  files: { totalCount: 1, nodes: [{ path: "src/a.ts", changeType: "MODIFIED" }] },
  ...extra,
});

const lensComment = {
  createdAt: "2026-11-29T11:30:00Z",
  body: `lens: code · reviewer: opus · read at: ${HEAD}\nblocker: none\nmajor: none`,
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
  reviewers: DEFAULT_REVIEWERS,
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
          PR_1: detail("PR_1", { comments: { ...whole, nodes: [lensComment] } }),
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
        PR_1: detail("PR_1", { headRefOid: "b".repeat(40) }),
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
    const search = { repository: "acme/app", query: "is:pr repo:acme/app", after: null };
    expect(buildListRequest("acme/app", search, ".github/pr-queue.json")).toContain(
      '"HEAD:.github/pr-queue.json"',
    );
    expect(buildListRequest("acme/app", search, null)).not.toContain("HEAD:");
    expect(buildListRequest("acme/app", search, 'a" } x')).not.toContain("HEAD:");
  });

  it("keeps the search's next page", () => {
    const search = { repository: "acme/app", query: "q", after: null };
    const answer = parseListAnswer(search, {
      data: { s0: { pageInfo: { hasNextPage: true, endCursor: "c2" }, nodes: [] } },
    });
    expect(answer).toMatchObject({ more: { query: "q", after: "c2" }, config: null });
  });

  it("reads a later successful run of a check as not failed", () => {
    const answer = parseListAnswer(
      { repository: "acme/app", query: "q", after: null },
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
          detail("PR_1", {
            reviews: {
              ...whole,
              nodes: [{ ...lensComment, state: "PENDING", submittedAt: null }],
            },
            files: { totalCount: 1, nodes: [{ path: "b.ts", changeType: "RENAMED" }] },
          }),
          detail("PR_2", { files: { totalCount: 101, nodes: [] } }),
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
    expect(readStepsRequest({ repository: "acme/app", configPath: "ci/queue.json" })).toEqual({
      repository: "acme/app",
      configPath: "ci/queue.json",
      labels: DEFAULT_LABELS,
      rerunGraceMinutes: 12,
      reviewers: DEFAULT_REVIEWERS,
    });
  });

  it("refuses a bad repository, path, grace or labels", () => {
    expect(typeof readStepsRequest({ repository: "acme", configPath: "q.json" })).toBe("string");
    expect(typeof readStepsRequest({ repository: "acme/app" })).toBe("string");
    expect(typeof readStepsRequest({ repository: "acme/app", configPath: "../x" })).toBe("string");
    expect(
      typeof readStepsRequest({
        repository: "acme/app",
        configPath: "q.json",
        rerunGraceMinutes: -1,
      }),
    ).toBe("string");
    expect(
      typeof readStepsRequest({
        repository: "acme/app",
        configPath: "q.json",
        labels: { ready: "x" },
      }),
    ).toBe("string");
  });
});

// Fix round 1: reads that were cut short, or not made, were judged as whole.
const listOf = (nodes: ReadonlyArray<object>) =>
  parseListAnswer(
    { repository: "acme/app", query: "q", after: null },
    { data: { s0: { pageInfo: { hasNextPage: false }, nodes } } },
  );

describe("pull request steps: reads that are not whole", () => {
  it("marks a pull request whose labels or checks have another page as not read whole", () => {
    const labels = listOf([node(1, [], { labels: { totalCount: 101, nodes: [{ name: "x" }] } })]);
    expect("pulls" in labels && labels.pulls[0]!.cut).toContain("labels");
    const checks = listOf([
      node(1, [], {
        commits: {
          nodes: [
            {
              commit: {
                statusCheckRollup: { contexts: { pageInfo: { hasNextPage: true }, nodes: [] } },
              },
            },
          ],
        },
      }),
    ]);
    expect("pulls" in checks && checks.pulls[0]!.cut).toContain("checks");
    const plain = listOf([node(1, [])]);
    expect("pulls" in plain && plain.pulls[0]!.cut).toBeNull();
  });

  it("reads whether a head is in another repository, and a missing answer as not known", () => {
    const answer = listOf([
      node(1, [], { isCrossRepository: true }),
      node(2, [], { isCrossRepository: undefined }),
    ]);
    if (!("pulls" in answer)) throw new Error(answer.error);
    expect(answer.pulls.map((pull) => pull.crossRepository)).toEqual([true, null]);
  });

  it("never reads a finished check run without a passing conclusion as green", () => {
    const answer = listOf([
      node(1, [
        { ...run("a", "SUCCESS"), conclusion: null },
        run("b", "SOMETHING_NEW"),
        run("c", "NEUTRAL"),
      ]),
    ]);
    if (!("pulls" in answer)) throw new Error(answer.error);
    expect(answer.pulls[0]!.pull.checks.map((check) => [check.name, check.state])).toEqual([
      ["a", "pending"],
      ["b", "failure"],
      ["c", "success"],
    ]);
  });

  it("marks posts with an older page, or inline threads with more, as not all read", () => {
    const more = { pageInfo: { hasPreviousPage: true, hasNextPage: true }, nodes: [] };
    const details = parseDetailAnswer({
      data: {
        pulls: [
          detail("PR_1", { comments: more }),
          detail("PR_2", { reviews: more }),
          detail("PR_3", { reviewThreads: more }),
          detail("PR_4", { reviewThreads: { ...whole, nodes: [{ comments: more }] } }),
          detail("PR_5", { comments: { nodes: [] } }),
        ],
      },
    });
    if ("error" in details) throw new Error(details.error);
    for (const id of ["PR_1", "PR_2", "PR_3", "PR_4", "PR_5"]) {
      expect(typeof details.get(id)!.posts).toBe("string");
    }
  });

  it("reads inline review comments as posts, after the comments and reviews", () => {
    const inline = {
      ...lensComment,
      body: `lens: code · reviewer: neon · read at: ${HEAD}\nblocker: x`,
    };
    const details = parseDetailAnswer({
      data: {
        pulls: [
          detail("PR_1", {
            comments: { ...whole, nodes: [lensComment] },
            reviewThreads: { ...whole, nodes: [{ comments: { ...whole, nodes: [inline] } }] },
          }),
        ],
      },
    });
    if ("error" in details) throw new Error(details.error);
    const posts = details.get("PR_1")!.posts;
    expect(Array.isArray(posts) && posts.map((post) => post.body)).toEqual([
      lensComment.body,
      inline.body,
    ]);
  });

  it.effect("calls a list with a node it could not read cut, so no queued step is cancelled", () =>
    Effect.gen(function* () {
      const { world } = fakeGitHub([node(1, [run("ci-result", "FAILURE")]), { id: "PR_2" }], {});
      const answer = yield* sweepSteps(world, request, NOW);
      expect(answer.cut).toBe(true);
    }),
  );

  it.effect(
    "asks the own change of the head and each read commit, and counts a merge of main as no round",
    () =>
      Effect.gen(function* () {
        const R1 = "1".repeat(40);
        const old = {
          ...lensComment,
          body: `lens: code · reviewer: opus · read at: ${R1}\nblocker: lost`,
        };
        const { world } = fakeGitHub([node(1, [run("ci-result", "SUCCESS")])], {
          PR_1: detail("PR_1", { comments: { ...whole, nodes: [old] } }),
        });
        const asked: string[] = [];
        const withChanges: StepsWorld = {
          ...world,
          ownChange: (_repository, base, sha) =>
            Effect.sync(() => {
              asked.push(`${base}...${sha.slice(0, 1)}`);
              return "change:same";
            }),
        };
        const answer = yield* sweepSteps(withChanges, request, NOW);
        expect(asked.toSorted()).toEqual(["main...1", "main...a"]);
        expect(answer.steps[0]!.step).toMatchObject({ type: "lens", round: 1 });
      }),
  );
});

describe("pull request steps: the request's reviewers and labels", () => {
  it("names the answer's contract, which the slot filler checks before it acts on a row", () => {
    expect(STEPS_CONTRACT).toBe(2);
  });

  it("refuses a critical reviewer list of fewer than two, and bad tags", () => {
    const reviewers = (critical: unknown) =>
      readStepsRequest({
        repository: "acme/app",
        configPath: "q.json",
        reviewers: { critical, normal: ["opus"], light: ["opus"] },
      });
    expect(typeof reviewers(["opus"])).toBe("string");
    expect(typeof reviewers(["opus", "opus"])).toBe("string");
    expect(typeof reviewers(["opus", "../x"])).toBe("string");
    expect(reviewers(["opus", "neon"])).toMatchObject({
      reviewers: { critical: ["opus", "neon"] },
    });
  });

  it("never lets a request drop the do-not-touch label", () => {
    const got = readStepsRequest({
      repository: "acme/app",
      configPath: "q.json",
      labels: { ready: "r", blocked: "b", skip: ["hold"] },
    });
    expect(got).toMatchObject({ labels: { skip: ["do-not-touch", "hold"] } });
  });
});

describe("pull request steps: a pull request's own change", () => {
  const file = (patch: string) => ({ filename: "a.ts", status: "modified", patch });

  it("is the same when only hunk positions moved, and differs when a line did", () => {
    const one = ownChangeKey({ files: [file("@@ -1,2 +1,2 @@ f\n-a\n+b")] });
    expect(one).toMatch(/^change:/u);
    expect(ownChangeKey({ files: [file("@@ -9,2 +9,2 @@ g\n-a\n+b")] })).toBe(one);
    expect(ownChangeKey({ files: [file("@@ -1,2 +1,2 @@ f\n-a\n+c")] })).not.toBe(one);
  });

  it("is not known for a compare cut at GitHub's 300 files, or a file it cannot read", () => {
    expect(ownChangeKey({ files: Array.from({ length: 300 }, () => file("x")) })).toBeNull();
    expect(ownChangeKey({ files: [{ filename: "a.ts", status: "modified" }] })).toBeNull();
    expect(ownChangeKey({})).toBeNull();
  });
});
