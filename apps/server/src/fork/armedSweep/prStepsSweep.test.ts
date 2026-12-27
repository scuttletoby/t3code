/**
 * Fork (issue 862, fix 2): one steps sweep over a fake GitHub. It asks GitHub as little as it can
 * (one list page, details of the green heads only), refuses a partial answer whole, and reads the
 * queue config at the default branch. The route leaves a blocked head to its live writer.
 */
import { describe, expect, it } from "@effect/vitest";
import * as NodeHttpServer from "@effect/platform-node/NodeHttpServer";
import { AuthOrchestrationReadScope } from "@t3tools/contracts/auth";
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import * as Clock from "effect/Clock";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as HttpClient from "effect/http/HttpClient";
import * as HttpClientRequest from "effect/http/HttpClientRequest";
import * as HttpRouter from "effect/http/HttpRouter";

import type * as EnvironmentAuth from "../../auth/EnvironmentAuth.ts";

import { publishArmedReport } from "./armedRows.ts";
import { DEFAULT_LABELS, DEFAULT_REVIEWERS } from "./prSteps.ts";
import { buildListRequest, parseDetailAnswer, parseListAnswer } from "./prStepsGitHub.ts";
import { StepsError, sweepSteps, type StepsWorld } from "./prStepsSweep.ts";
import {
  STEPS_CONTRACT,
  makeHandler,
  ownChangeKey,
  readCompare,
  readStepsRequest,
} from "./prStepsRoute.ts";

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

  it("reads a check's newest run by its end time, whatever order GitHub lists them in", () => {
    const at = (r: object, completedAt: string) => ({ ...r, completedAt });
    const answer = parseListAnswer(
      { repository: "acme/app", query: "q", after: null },
      {
        data: {
          s0: {
            pageInfo: { hasNextPage: false },
            nodes: [
              node(1, [
                at(run("test", "FAILURE"), "2026-11-29T11:30:00Z"),
                at(run("test", "SUCCESS"), "2026-11-29T11:00:00Z"),
              ]),
            ],
          },
        },
      },
    );
    expect("pulls" in answer && answer.pulls[0]!.failedRuns).toEqual([
      { name: "test", url: "https://x.test/test" },
    ]);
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

  it("reads every reviewer tag in lower case", () => {
    expect(
      readStepsRequest({
        repository: "acme/app",
        configPath: "q.json",
        reviewers: { critical: ["Opus", "NEON"], normal: ["Opus"], light: ["Opus-2"] },
      }),
    ).toMatchObject({
      reviewers: { critical: ["opus", "neon"], normal: ["opus"], light: ["opus-2"] },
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

describe("pull request steps: a labelled head that only merged main", () => {
  const R1 = "1".repeat(40);
  const ready = { labels: { totalCount: 1, nodes: [{ name: DEFAULT_LABELS.ready }] } };
  const clean = {
    ...lensComment,
    body: `lens: code · reviewer: opus · read at: ${R1}\nblocker: none\nmajor: none`,
  };
  const outsider = (index: number) => ({
    ...lensComment,
    createdAt: `2026-11-29T11:4${index}:00Z`,
    body: `lens: code · reviewer: opus · read at: ${String(index + 3).repeat(40)}\nblocker: none`,
    url: `https://github.com/acme/app/pull/1#x${index}`,
    authorAssociation: "NONE",
    author: { login: `someone${index}`, __typename: "User" },
  });
  /** The head and R1 have the same own change (a merge of main); `head` answers the head's compare. */
  const same = Effect.succeed("change:same");
  const sweep = (
    posts: ReadonlyArray<object>,
    head: Effect.Effect<string | null, StepsError>,
    {
      read = same,
      labels = ready,
      reviews = [],
    }: {
      readonly read?: Effect.Effect<string | null, StepsError>;
      readonly labels?: object;
      readonly reviews?: ReadonlyArray<object>;
    } = {},
  ) =>
    Effect.gen(function* () {
      const { world } = fakeGitHub([node(1, [run("ci-result", "SUCCESS")], labels)], {
        PR_1: detail("PR_1", {
          comments: { ...whole, nodes: posts },
          reviews: { ...whole, nodes: reviews },
        }),
      });
      const asked: string[] = [];
      const answer = yield* sweepSteps(
        {
          ...world,
          ownChange: (_repository, _base, sha) => {
            asked.push(sha);
            return sha === HEAD ? head : sha === R1 ? read : Effect.succeed(null);
          },
        },
        request,
        NOW,
      );
      return { step: answer.steps[0]!.step, asked };
    });

  it.effect("keeps the label while the report's commit has the same own change", () =>
    Effect.gen(function* () {
      const { step } = yield* sweep([clean], Effect.succeed("change:same"));
      expect(step).toMatchObject({ type: "wait", why: expect.stringContaining("conveyor") });
    }),
  );

  it.effect("waits, never unlabels, when GitHub does not answer a compare", () =>
    Effect.gen(function* () {
      const { step } = yield* sweep(
        [clean],
        Effect.fail(new StepsError({ message: "gh api compare exited 1: HTTP 403" })),
      );
      expect(step).toMatchObject({ type: "wait", why: expect.stringContaining("asked again") });
    }),
  );

  it.effect("never lets an outsider's comments push the real report's commit out", () =>
    Effect.gen(function* () {
      const posts = [clean, ...Array.from({ length: 7 }, (_, index) => outsider(index))];
      const { step, asked } = yield* sweep(posts, Effect.succeed("change:same"));
      expect(step).toMatchObject({ type: "wait", why: expect.stringContaining("conveyor") });
      expect(asked.toSorted()).toEqual([R1, HEAD]);
    }),
  );

  const refused = (status: 404 | 422) =>
    Effect.fail(new StepsError({ message: `HTTP ${status}`, refused: status }));

  it.effect("waits, never unlabels, when GitHub refuses a compare that may pass later", () =>
    Effect.gen(function* () {
      const wait = { type: "wait", why: expect.stringContaining("asked again") };
      expect((yield* sweep([clean], refused(404))).step).toMatchObject(wait);
      expect((yield* sweep([clean], refused(422))).step).toMatchObject(wait);
      expect((yield* sweep([clean], same, { read: refused(422) })).step).toMatchObject(wait);
    }),
  );

  it.effect(
    "judges without a commit that is gone, and an unlabelled head without its compare",
    () =>
      Effect.gen(function* () {
        const gone = yield* sweep([clean], same, { read: refused(404) });
        expect(gone.step).toMatchObject({ type: "unlabel" });
        for (const status of [404, 422] as const) {
          const { step } = yield* sweep([clean], refused(status), { labels: {} });
          expect(step).toMatchObject({ type: "lens" });
        }
      }),
  );

  it.effect("asks the newest reports' commits first, a comment's before an older review's", () =>
    Effect.gen(function* () {
      const reviews = Array.from({ length: 7 }, (_, index) => ({
        ...outsider(index),
        state: "COMMENTED",
        submittedAt: `2026-11-28T11:4${index}:00Z`,
        authorAssociation: clean.authorAssociation,
        author: clean.author,
      }));
      const { asked } = yield* sweep([clean], same, { reviews });
      expect(asked).toHaveLength(8);
      expect(asked).toContain(R1);
    }),
  );

  it("keeps only an answered compare; a 404 or 422 is a refusal, anything else no answer", () => {
    const out = (code: number, stderr: string, stdout = "") => ({
      timedOut: false,
      code,
      stdout,
      stderr,
    });
    const refusedOf = (read: ReturnType<typeof readCompare>) =>
      "key" in read ? "answered" : (read.refused ?? "no answer");
    expect(readCompare(out(1, "gh: No common ancestor between a and b. (HTTP 404)"))).toEqual({
      key: null,
    });
    expect(refusedOf(readCompare(out(1, "gh: Not Found (HTTP 404)")))).toBe(404);
    expect(refusedOf(readCompare(out(1, "gh: this diff is taking too long (HTTP 422)")))).toBe(422);
    for (const stderr of ["gh: API rate limit exceeded (HTTP 403)", "gh: (HTTP 502)", "dns"]) {
      expect(refusedOf(readCompare(out(1, stderr)))).toBe("no answer");
    }
    expect(refusedOf(readCompare({ ...out(0, ""), timedOut: true }))).toBe("no answer");
    expect(refusedOf(readCompare(out(0, "", "not json")))).toBe("no answer");
    expect(readCompare(out(0, "", JSON.stringify({ files: [] })))).toMatchObject({
      key: expect.stringMatching(/^change:/u),
    });
  });
});

describe("pull request steps: the route", () => {
  /** `authorization: Bearer <scopes, comma separated>`; no header is no session. */
  const auth = {
    authenticateHttpRequest: (request: {
      readonly headers: Record<string, string | undefined>;
    }) => {
      const header = request.headers["authorization"];
      return header === undefined
        ? Effect.fail("no session")
        : Effect.succeed({ scopes: header.replace("Bearer ", "").split(",") });
    },
  } as unknown as Pick<EnvironmentAuth.EnvironmentAuth["Service"], "authenticateHttpRequest">;

  it.effect(
    "asks a read session, refuses other repositories, and asks GitHub once in two minutes",
    () =>
      Effect.gen(function* () {
        const { world, documents } = fakeGitHub([node(1, [run("ci-result", null)])], {});
        let failing = false;
        const handler = yield* makeHandler(
          auth,
          {
            graphql: (document) =>
              failing ? Effect.fail(new StepsError({ message: "down" })) : world.graphql(document),
          },
          Effect.succeed(["Acme/App"]),
        );
        const services = yield* Layer.build(
          HttpRouter.serve(HttpRouter.add("POST", "/api/fork/pr-steps", handler), {
            disableListenLog: true,
            disableLogger: true,
          }).pipe(Layer.provideMerge(NodeHttpServer.layerTest)),
        );
        const client = Context.get(services, HttpClient.HttpClient);
        const post = (body: object, headers: Record<string, string>) =>
          client.execute(
            HttpClientRequest.post("/api/fork/pr-steps").pipe(
              HttpClientRequest.setHeaders(headers),
              HttpClientRequest.bodyJsonUnsafe(body),
            ),
          );
        const read = { authorization: `Bearer ${AuthOrchestrationReadScope}` };
        const body = { repository: "acme/app", configPath: ".github/pr-queue.json" };
        expect((yield* post(body, { ...read, origin: "https://x.test" })).status).toBe(404);
        expect((yield* post(body, {})).status).toBe(401);
        expect((yield* post(body, { authorization: "Bearer other" })).status).toBe(403);
        expect((yield* post({ ...body, repository: "other/private" }, read)).status).toBe(403);
        expect(documents).toHaveLength(0);
        const first = yield* post(body, read);
        expect(first.status).toBe(200);
        expect(yield* first.json).toMatchObject({ state: "ok", contract: STEPS_CONTRACT });
        failing = true;
        expect((yield* post(body, read)).status).toBe(200);
        expect(documents).toHaveLength(1);
        expect((yield* post({ ...body, rerunGraceMinutes: 5 }, read)).status).toBe(502);
        // A label holding the old key's separator never names another request's answer.
        const labels = (skip: ReadonlyArray<string>) => ({
          ...body,
          labels: { ready: "r", blocked: "b", skip },
        });
        failing = false;
        expect((yield* post(labels(["x", "y"]), read)).status).toBe(200);
        failing = true;
        expect((yield* post(labels(["x", "y"]), read)).status).toBe(200);
        expect((yield* post(labels(["x\u0000y"]), read)).status).toBe(502);
      }).pipe(Effect.scoped),
  );

  it.effect("a rebase waits while the blocked head's writer thread answers it", () =>
    Effect.gen(function* () {
      const blocked = { labels: { totalCount: 1, nodes: [{ name: DEFAULT_LABELS.blocked }] } };
      const { world } = fakeGitHub([node(7, [run("ci-result", "FAILURE")], blocked)], {});
      const handler = yield* makeHandler(
        auth,
        world,
        Effect.succeed(["acme/app"]),
        Effect.succeed(true),
      );
      const services = yield* Layer.build(
        HttpRouter.serve(HttpRouter.add("POST", "/api/fork/pr-steps", handler), {
          disableListenLog: true,
          disableLogger: true,
        }).pipe(Layer.provideMerge(NodeHttpServer.layerTest)),
      );
      const now = yield* Clock.currentTimeMillis;
      publishArmedReport({
        mode: "on",
        sweptAt: now,
        pullRequests: [
          {
            pullRequest: "acme/app#7",
            url: "https://github.com/acme/app/pull/7",
            title: "Pull 7",
            head: HEAD.slice(0, 7),
            state: "blocked",
            detail: "labelled fork:merge-blocked",
            notGreenSince: null,
            threadId: ThreadId.make("thread-writer"),
            projectId: null,
            wake: "sent",
            writer: true,
            wokenAt: now,
          },
        ],
      });
      const answer = yield* Context.get(services, HttpClient.HttpClient).execute(
        HttpClientRequest.post("/api/fork/pr-steps").pipe(
          HttpClientRequest.setHeaders({ authorization: `Bearer ${AuthOrchestrationReadScope}` }),
          HttpClientRequest.bodyJsonUnsafe({ repository: "acme/app", configPath: "c.json" }),
        ),
      );
      publishArmedReport(null);
      const [row] = ((yield* answer.json) as { steps: ReadonlyArray<object> }).steps;
      expect(row).toMatchObject({
        step: { type: "wait", why: expect.stringContaining("thread-writer") },
        answer: { by: "writer", threadId: "thread-writer" },
      });
      expect(row).not.toHaveProperty("block");
    }).pipe(Effect.scoped),
  );

  it.effect("merges project-configured skip labels into the pull request steps", () =>
    Effect.gen(function* () {
      const held = { labels: { totalCount: 1, nodes: [{ name: "hold" }] } };
      const { world } = fakeGitHub([node(9, [run("ci-result", "FAILURE")], held)], {});
      const handler = yield* makeHandler(
        auth,
        world,
        Effect.succeed(["acme/app"]),
        Effect.succeed(false),
        Effect.succeed(new Map([["acme/app", ["hold"]]])),
      );
      const services = yield* Layer.build(
        HttpRouter.serve(HttpRouter.add("POST", "/api/fork/pr-steps", handler), {
          disableListenLog: true,
          disableLogger: true,
        }).pipe(Layer.provideMerge(NodeHttpServer.layerTest)),
      );
      const answer = yield* Context.get(services, HttpClient.HttpClient).execute(
        HttpClientRequest.post("/api/fork/pr-steps").pipe(
          HttpClientRequest.setHeaders({ authorization: `Bearer ${AuthOrchestrationReadScope}` }),
          HttpClientRequest.bodyJsonUnsafe({ repository: "acme/app", configPath: "c.json" }),
        ),
      );
      const [row] = ((yield* answer.json) as { steps: ReadonlyArray<object> }).steps;
      expect(row).toMatchObject({ step: { type: "skip", why: "labelled hold" } });
    }).pipe(Effect.scoped),
  );
});
