// @effect-diagnostics nodeBuiltinImport:off
// Fork: one lens_arm call (lensArmRun.ts, review rules T5 part 2) over a fake GitHub: what it reads, posts and arms,
// and what a repeat, a lost answer, a moved head or an override the gate does not count do.
import * as NodeFS from "node:fs";
import { assert, describe, it } from "@effect/vitest";
import { effectiveReviewRules } from "@t3tools/contracts";
import * as Clock from "effect/Clock";
import * as Effect from "effect/Effect";
import { TestClock } from "effect/testing";

import { LensArmRecordError, type PostedOverride } from "./lensArmOverrides.ts";
import {
  READING_PAUSE,
  type HeadCheckRun,
  type RerunAnswer,
  type WorkflowRunRead,
} from "./lensArmRerun.ts";
import {
  drivenByAnotherAgent,
  readRoundStep,
  requiredCheckNames,
  runLensArm,
  type AutoMergeAnswer,
  type LensArmWorld,
} from "./lensArmRun.ts";
import { LensReadError, type PullRead, type RawPost } from "./lensStartRun.ts";
import type { ReviewBlock } from "./plan.ts";

const V = JSON.parse(
  NodeFS.readFileSync(
    new URL("../../../../../fork-ci/actions/pr-queue/review.vectors.json", import.meta.url),
    "utf8",
  ),
);
const basic = (V.configs as Record<string, ReviewBlock>).basic!;
const PREFIX = "override for head";
const [A, B] = ["a", "b"].map((x) => x.repeat(40)) as [string, string];
const CLEAN = "state: fine\nblocker: none\nmajor: none";
const POSTER = "agent-login";
const RULES = effectiveReviewRules({ preset: "recommended" });
const CONFIG_PATH = RULES.preset === "off" ? "" : RULES.configPath;
const configOf = (over: Record<string, unknown> = {}, review: unknown = basic) =>
  JSON.stringify({
    required_checks: ["test", "head_check"],
    head_check: "head_check",
    bot_logins: [],
    lens_author_associations: ["OWNER"],
    override: { prefix: PREFIX, author_association: "OWNER" },
    merge_method: "squash",
    review,
    ...over,
  });

interface Fake {
  head: string;
  draft: boolean | undefined;
  posts: RawPost[];
  config: string | null;
  /** The association GitHub gives T3's own posts. */
  association: string;
  /** A post GitHub took but does not list yet. */
  postLags: boolean;
  /** The head after the next post (a push lands meanwhile). */
  headAfterPost: string | null;
  merge: AutoMergeAnswer;
  readFails: boolean;
  /** Another agent drives the calling thread. */
  delegated: boolean;
  /** The check names GitHub requires on the base, by rules that bind T3's login. */
  required: string[];
  /** Required check names T3's login may bypass (classic protection for non-admins, a ruleset's bypass list). */
  bypassable: string[];
  /** Every read after T3's post fails (the read back). */
  readFailsAfterPost: boolean;
  /** A lens report that goes up right after T3's override (a lens posts between the two reads). */
  racePost: RawPost | null;
  /** GitHub refuses to hide a comment. */
  hideFails: boolean;
  /** The record of T3's posted overrides cannot be read. */
  storeFails: boolean;
  stored: PostedOverride[];
  /** The ids of comments GitHub holds (a deleted one is gone). */
  live: Set<number>;
  hidden: string[];
  posted: string[];
  merged: Array<{ pr: number; head: string; method: string }>;
  /** The head check's runs on each head. */
  runs: Map<string, HeadCheckRun[]>;
  runsReadFails: boolean;
  /** The fork-ci-result runs on the head, each with its `tooling tests` notice (null: it posted none). */
  ciRuns: Array<{ run: HeadCheckRun; scope: string | null }>;
  notesReadFail: boolean;
  /** The head after the runs are read (a push lands before the re-run). */
  headAfterRunsRead: string | null;
  /**
   * Each workflow run of the head check's runs; one not set is first read as its own workflow, completed, with every
   * job of the check in it as its latest attempt. A re-run queues the job again in a new attempt.
   */
  workflowRuns: Map<number, WorkflowRunRead>;
  /** What GitHub says to a job re-run (a job not here: rerunAnswer). */
  rerunAnswer: RerunAnswer;
  rerunAnswers: Map<number, RerunAnswer | "timeout">;
  /** Seconds the arm itself takes (its gh calls), on the test clock. */
  armSeconds: number;
  /** Whether the arm's lock is held now, and what ran while it was. */
  locked: boolean;
  inLock: string[];
  /** The jobs T3 asked GitHub to re-run. */
  reruns: number[];
  /** Each pause while a run still reads: what happens to the runs meanwhile. */
  onPause: () => void;
  pauses: number;
  /** Seconds each gh read of the re-run step takes, on the test clock. */
  readSeconds: number;
  /** The re-run step's gh reads, in order. */
  reads: string[];
  /** Workflow runs whose latest jobs cannot be read (a gh timeout, or more than 100 jobs). */
  jobsReadFails: Set<number>;
  /**
   * A workflow run GitHub lists once the step has read the first latest jobs: a newer one (with no job yet, or one
   * that already ended), or a new attempt of a run listed before.
   */
  startsMidPlan: [number, WorkflowRunRead] | null;
  /** What happens on GitHub right after T3's re-run of a job (a newer run of another workflow starts, say). */
  onRerun: (job: number) => void;
}

let clock = 0;
const whenNext = () => {
  clock += 1;
  return `2026-11-28T10:${String(Math.floor(clock / 60)).padStart(2, "0")}:${String(clock % 60).padStart(2, "0")}Z`;
};
const comment = (body: string, over: Partial<RawPost> = {}): RawPost => ({
  body,
  when: whenNext(),
  url: `https://github.com/owner/repo/pull/7#issuecomment-${clock}`,
  login: "owner",
  bot: false,
  association: "OWNER",
  edited: false,
  hidden: false,
  nodeId: `IC_${clock}`,
  ...over,
});
const lens = (name: string, sha: string, rest = CLEAN) =>
  comment(`lens: ${name} · reviewer: x · read at: ${sha}\n${rest}`);

function fake(over: Partial<Fake> = {}): { fake: Fake; world: LensArmWorld } {
  const f: Fake = {
    head: A,
    draft: false,
    posts: [],
    config: configOf(),
    association: "OWNER",
    postLags: false,
    headAfterPost: null,
    merge: { type: "on" },
    readFails: false,
    delegated: false,
    required: ["test", "head_check"],
    bypassable: [],
    readFailsAfterPost: false,
    racePost: null,
    hideFails: false,
    storeFails: false,
    stored: [],
    live: new Set(),
    hidden: [],
    posted: [],
    merged: [],
    runs: new Map(),
    runsReadFails: false,
    ciRuns: [],
    notesReadFail: false,
    headAfterRunsRead: null,
    workflowRuns: new Map(),
    rerunAnswer: { type: "rerun" },
    rerunAnswers: new Map(),
    armSeconds: 0,
    locked: false,
    inLock: [],
    reruns: [],
    onPause: () => {},
    pauses: 0,
    readSeconds: 0,
    reads: [],
    jobsReadFails: new Set(),
    startsMidPlan: null,
    onRerun: () => {},
    ...over,
  };
  const read = (what: string) =>
    Effect.gen(function* () {
      f.reads.push(what);
      yield* TestClock.adjust(`${f.readSeconds} seconds`);
    });
  const workflowRunOf = (id: number) => {
    const known = f.workflowRuns.get(id) ?? {
      workflow: id,
      status: "completed",
      jobs: [...f.runs.values()]
        .flat()
        .filter((run) => run.workflowRun === id && run.job !== null)
        .map((run) => run.job!),
    };
    f.workflowRuns.set(id, known);
    return known;
  };
  const startMidPlan = () => {
    if (f.startsMidPlan !== null) f.workflowRuns.set(...f.startsMidPlan);
    f.startsMidPlan = null;
  };
  const world: LensArmWorld = {
    rules: RULES,
    repo: "owner/repo",
    readPull: (number) =>
      f.readFails
        ? Effect.fail(new LensReadError({ message: "gh timed out" }))
        : Effect.succeed({
            number,
            state: "open",
            head: f.head,
            base: "main",
            headBranch: "feat/x",
            ...(f.draft === undefined ? {} : { draft: f.draft }),
            posts: [...f.posts],
          } satisfies PullRead),
    readFile: (ref, path) =>
      Effect.succeed(ref === "main" && path === CONFIG_PATH ? f.config : null),
    readChanges: () => Effect.succeed([["M", "src/x.ts"]]),
    callerDelegated: Effect.sync(() => f.delegated),
    poster: Effect.succeed(POSTER),
    requiredChecks: () => Effect.sync(() => ({ binding: f.required, bypassable: f.bypassable })),
    postComment: (_pr, body) =>
      Effect.sync(() => {
        f.posted.push(body);
        const post = comment(body, { login: POSTER, association: f.association });
        if (!f.postLags) f.posts.push(post);
        f.live.add(clock);
        if (f.racePost !== null) f.posts.push(f.racePost);
        if (f.headAfterPost !== null) f.head = f.headAfterPost;
        if (f.readFailsAfterPost) f.readFails = true;
        return { id: clock, nodeId: `IC_${clock}`, url: post.url };
      }),
    readComment: (id) => Effect.sync(() => (f.live.has(id) ? { nodeId: `IC_${id}` } : null)),
    hideComment: (nodeId) =>
      f.hideFails
        ? Effect.fail(new LensReadError({ message: "Resource not accessible" }))
        : Effect.sync(() => {
            f.hidden.push(nodeId);
            const url = `#issuecomment-${nodeId.slice(3)}`;
            for (const [i, post] of f.posts.entries()) {
              if (post.url?.endsWith(url)) f.posts[i] = { ...post, hidden: true };
            }
          }),
    postedOverrides: {
      find: (key) =>
        f.storeFails
          ? Effect.fail(
              new LensArmRecordError({
                message: "/state/lens-arm-overrides.json cannot be read: a person moves it aside",
              }),
            )
          : Effect.sync(
              () =>
                f.stored.findLast(
                  (o) => o.repo === key.repo && o.pr === key.pr && o.head === key.head,
                ) ?? null,
            ),
      add: (posted) => Effect.sync(() => void f.stored.push(posted)),
    },
    autoMerge: (args) =>
      Effect.gen(function* () {
        yield* TestClock.adjust(`${f.armSeconds} seconds`);
        if (f.locked) f.inLock.push("autoMerge");
        f.merged.push(args);
        return f.merge;
      }),
    exclusive: (effect) =>
      Effect.acquireUseRelease(
        Effect.sync(() => void (f.locked = true)),
        () => effect,
        () => Effect.sync(() => void (f.locked = false)),
      ),
    headCheckRuns: (sha, name) =>
      Effect.gen(function* () {
        yield* read("checkRuns");
        if (f.runsReadFails) return yield* new LensReadError({ message: "gh timed out" });
        if (name === "fork-ci-result") return f.ciRuns.map(({ run }) => run);
        assert.strictEqual(name, "head_check");
        const runs = [...(f.runs.get(sha) ?? [])];
        if (f.headAfterRunsRead !== null) f.head = f.headAfterRunsRead;
        return runs;
      }),
    checkRunNotes: (id) =>
      f.notesReadFail
        ? Effect.fail(new LensReadError({ message: "gh timed out" }))
        : Effect.sync(() => [
            { title: "tested main", message: A },
            ...f.ciRuns.flatMap(({ run, scope }) =>
              run.id === id && scope !== null ? [{ title: "tooling tests", message: scope }] : [],
            ),
          ]),
    workflowRunsOn: (sha) =>
      Effect.gen(function* () {
        yield* read("workflowRuns");
        if (f.locked) f.inLock.push("workflowRunsOn");
        for (const one of f.runs.get(sha) ?? []) {
          if (one.workflowRun !== null) workflowRunOf(one.workflowRun);
        }
        return [...f.workflowRuns].map(([id, { workflow, status, attempt }]) => ({
          id,
          workflow,
          status,
          attempt: attempt ?? 1,
        }));
      }),
    latestJobs: (id) =>
      Effect.gen(function* () {
        yield* read(`jobs:${id}`);
        if (f.jobsReadFails.has(id)) return yield* new LensReadError({ message: "gh timed out" });
        const listed = workflowRunOf(id);
        const jobs = listed.jobs ?? [];
        startMidPlan();
        // The attempt of the jobs read: `jobsAttempt` when a re-run started after the list (else the listed one).
        return { jobs, attempt: listed.jobsAttempt ?? listed.attempt ?? 1 };
      }),
    pullHead: () =>
      Effect.gen(function* () {
        yield* read("pullHead");
        if (f.readFails) return yield* new LensReadError({ message: "gh timed out" });
        return f.head;
      }),
    rerunJob: (job) =>
      Effect.gen(function* () {
        if (f.locked) f.inLock.push("rerunJob");
        f.reruns.push(job);
        const answer = f.rerunAnswers.get(job) ?? f.rerunAnswer;
        if (answer === "timeout") return yield* new LensReadError({ message: "gh timed out" });
        if (answer.type === "rerun") {
          // GitHub queues the job again in a new attempt of the same workflow run: a newer run of the check.
          for (const runs of f.runs.values()) {
            const old = runs.find((run) => run.job === job);
            if (old !== undefined) {
              runs.push({
                ...old,
                id: old.id + 1000,
                job: job + 1000,
                status: "queued",
                conclusion: null,
              });
              const read = f.workflowRuns.get(old.workflowRun!);
              if (read !== undefined) {
                f.workflowRuns.set(old.workflowRun!, {
                  ...read,
                  status: "queued",
                  attempt: (read.attempt ?? 1) + 1,
                  jobs: (read.jobs ?? []).map((id) => (id === job ? job + 1000 : id)),
                });
              }
            }
          }
        }
        f.onRerun(job);
        return answer;
      }),
    pause: Effect.gen(function* () {
      if (f.locked) f.inLock.push("pause");
      yield* TestClock.adjust(READING_PAUSE);
      f.pauses += 1;
      f.onPause();
    }),
  };
  return { fake: f, world };
}

describe("the round step from lens_arm's reads (review rounds part 2)", () => {
  const runOf = (id: number, conclusion: string): HeadCheckRun => ({
    id,
    status: "completed",
    conclusion,
    app: "github-actions",
    suite: null,
    workflowRun: null,
    job: null,
    url: null,
    startedAt: null,
  });

  it.effect("a clean head with no head check named: CI unknown, the step is arm, no run read", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", A)],
        config: configOf({ head_check: "" }),
      });
      const step = yield* readRoundStep(world, 7);
      assert.deepStrictEqual(step, { kind: "arm", pr: 7, head: A, round: 1, ci: "unknown" });
      assert.notInclude(f.reads, "checkRuns");
    }),
  );

  it.effect("a clean head: the head check's newest run judges it, red or green", () =>
    Effect.gen(function* () {
      const red = fake({ posts: [lens("code", A)] });
      red.fake.runs.set(A, [runOf(5, "failure"), runOf(3, "success")]);
      assert.deepStrictEqual(yield* readRoundStep(red.world, 7), {
        kind: "ci",
        pr: 7,
        head: A,
        round: 1,
        ci: "red",
      });
      const green = fake({ posts: [lens("code", A)] });
      green.fake.runs.set(A, [runOf(3, "failure"), runOf(5, "success")]);
      assert.deepStrictEqual(yield* readRoundStep(green.world, 7), {
        kind: "arm",
        pr: 7,
        head: A,
        round: 1,
        ci: "green",
      });
    }),
  );
});

describe("lens_arm's run (review rules T5 part 2)", () => {
  it.effect("a head every lens read cleanly: armed once, pinned to it, nothing posted", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({ posts: [lens("code", A)] });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.state, "armed", result.next);
      assert.strictEqual(result.head, A);
      assert.strictEqual(result.override, null);
      assert.deepStrictEqual(f.posted, []);
      assert.deepStrictEqual(f.merged, [{ pr: 7, head: A, method: "squash" }]);
    }),
  );

  it.effect("the merge method is the config's", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", A)],
        config: configOf({ merge_method: "rebase" }),
      });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.mergeMethod, "rebase");
      assert.deepStrictEqual(f.merged, [{ pr: 7, head: A, method: "rebase" }]);
    }),
  );

  it.effect(
    "a nit-only fix with a why: T3's override posted once, read back, planned again, armed",
    () =>
      Effect.gen(function* () {
        const { fake: f, world } = fake({ posts: [lens("code", B)] });
        const result = yield* runLensArm(world, { pr: 7, why: "typo fix after the code lens" });
        assert.strictEqual(result.state, "armed", result.next);
        assert.deepStrictEqual(f.posted, [`${PREFIX} ${A}: typo fix after the code lens`]);
        assert.strictEqual(result.override?.postedNow, true);
        assert.deepStrictEqual(f.merged, [{ pr: 7, head: A, method: "squash" }]);
      }),
  );

  it.effect("a repeat after GitHub refused the merge posts no second override", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", B)],
        merge: { type: "refused", reason: "auto-merge is not allowed for this repository" },
      });
      const first = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(first.state, "failed");
      assert.include(first.next, "auto-merge is not allowed");
      f.merge = { type: "on" };
      const again = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(again.state, "armed", again.next);
      assert.strictEqual(again.override, null);
      assert.strictEqual(f.posted.length, 1);
      assert.strictEqual(f.merged.length, 2);
    }),
  );

  it.effect(
    "an override GitHub took but does not list yet: T3 hides it, refused, never posted twice or armed",
    () =>
      Effect.gen(function* () {
        // A lens report posted with plain gh may land in that window, older than T3's override.
        const { fake: f, world } = fake({ posts: [lens("code", B)], postLags: true });
        f.racePost = comment("lens: code\nno header the gate can read");
        const first = yield* runLensArm(world, { pr: 7, why: "typo fix" });
        assert.strictEqual(first.state, "refused", first.next);
        assert.strictEqual(first.code, "unconfirmed");
        assert.include(first.next, "T3 hid the override");
        assert.strictEqual(f.hidden.length, 1);
        assert.deepStrictEqual(f.merged, []);
        // A repeat while GitHub still does not list it: the broken report holds the head, never posted twice.
        f.racePost = null;
        const early = yield* runLensArm(world, { pr: 7, why: "typo fix" });
        assert.strictEqual(early.state, "refused", early.next);
        assert.strictEqual(early.code, "findings");
        // Without that report, asked by its id: there, not listed, hidden again; refused, not "call again".
        f.posts = f.posts.filter((post) => !post.body.startsWith("lens: code\nno header"));
        const lagging = yield* runLensArm(world, { pr: 7, why: "typo fix" });
        assert.strictEqual(lagging.state, "refused", lagging.next);
        assert.strictEqual(lagging.code, "notCounted");
        assert.strictEqual(f.posted.length, 1);
        // GitHub lists it now, hidden: not counted, nothing armed.
        f.postLags = false;
        f.posts.push(
          comment(f.posted[0]!, {
            login: POSTER,
            association: "OWNER",
            hidden: true,
            url: `https://github.com/owner/repo/pull/7#issuecomment-${f.stored[0]!.commentId}`,
          }),
        );
        const again = yield* runLensArm(world, { pr: 7, why: "typo fix" });
        assert.strictEqual(again.state, "refused", again.next);
        assert.strictEqual(again.code, "notCounted");
        assert.strictEqual(f.posted.length, 1);
        assert.deepStrictEqual(f.merged, []);
      }),
  );

  it.effect("the read back fails after T3 posted: T3 hides it, refused, nothing armed", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({ posts: [lens("code", B)], readFailsAfterPost: true });
      const first = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(first.state, "refused", first.next);
      assert.strictEqual(first.code, "unconfirmed");
      assert.include(first.next, "gh timed out");
      assert.strictEqual(f.hidden.length, 1);
      assert.isTrue(f.posts.find((post) => post.body.startsWith(PREFIX))?.hidden);
      f.readFails = false;
      const again = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(again.code, "notCounted", again.next);
      assert.strictEqual(f.posted.length, 1);
      assert.deepStrictEqual(f.merged, []);
    }),
  );

  it.effect(
    "the read back fails and the hide fails: failed, never success, the next call hides it",
    () =>
      Effect.gen(function* () {
        const { fake: f, world } = fake({
          posts: [lens("code", B)],
          readFailsAfterPost: true,
          hideFails: true,
        });
        const first = yield* runLensArm(world, { pr: 7, why: "typo fix" });
        assert.strictEqual(first.state, "failed", first.next);
        assert.include(first.next, "hide it on GitHub");
        // A lens report older than the override, posted with plain gh, holds the head; the next call's plan refuses
        // it, and the hide is tried again.
        f.readFails = false;
        f.hideFails = false;
        f.posts.splice(
          1,
          0,
          lens("code", A, "state: fine\nblocker: none\nmajor: the retry loses a write"),
        );
        const again = yield* runLensArm(world, { pr: 7, why: "typo fix" });
        assert.strictEqual(again.state, "refused", again.next);
        assert.strictEqual(again.code, "findings");
        assert.include(again.next, "T3 hid the override");
        assert.isTrue(f.posts.find((post) => post.body.startsWith(PREFIX))?.hidden);
        assert.strictEqual(f.posted.length, 1);
        assert.deepStrictEqual(f.merged, []);
      }),
  );

  it.effect(
    "after a restart, a plan that refuses the head hides T3's own override, with or without a why",
    () =>
      Effect.gen(function* () {
        for (const why of [undefined, "typo fix"]) {
          // A major older than T3's override (a plain gh post in the window), then T3's override; the server
          // restarted before the second plan.
          const own = comment(`${PREFIX} ${A}: typo fix`, { login: POSTER });
          const id = Number(own.nodeId!.slice(3));
          const { fake: f, world } = fake({
            posts: [
              lens("code", B),
              lens("code", A, "state: fine\nblocker: none\nmajor: the retry loses a write"),
              own,
            ],
            stored: [
              {
                repo: "owner/repo",
                pr: 7,
                head: A,
                commentId: id,
                url: own.url,
                postedAt: own.when,
              },
            ],
            live: new Set([id]),
          });
          const result = yield* runLensArm(world, { pr: 7, ...(why === undefined ? {} : { why }) });
          assert.strictEqual(result.state, "refused", result.next);
          assert.strictEqual(result.code, "findings");
          assert.deepStrictEqual(f.hidden, [own.nodeId]);
          assert.include(result.next, "T3 hid the override");
          // Once hidden, a repeat hides nothing again.
          const again = yield* runLensArm(world, { pr: 7 });
          assert.strictEqual(again.code, "findings", again.next);
          assert.deepStrictEqual(f.hidden, [own.nodeId]);
          assert.deepStrictEqual([f.posted, f.merged], [[], []]);
        }
      }),
  );

  it.effect(
    "a refusal whose hide fails is failed, saying so; the next call tries the hide again",
    () =>
      Effect.gen(function* () {
        const own = comment(`${PREFIX} ${A}: typo fix`, { login: POSTER });
        const { fake: f, world } = fake({
          posts: [
            lens("code", B),
            lens("code", A, "state: fine\nblocker: none\nmajor: the retry loses a write"),
            own,
          ],
          hideFails: true,
        });
        const first = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(first.state, "failed", first.next);
        assert.strictEqual(first.code, "findings");
        assert.include(first.next, "hide it on GitHub");
        f.hideFails = false;
        const again = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(again.state, "refused", again.next);
        assert.deepStrictEqual(f.hidden, [own.nodeId]);
        assert.deepStrictEqual(f.merged, []);
      }),
  );

  it.effect(
    "a person edited T3's override so its first words changed: refused, never 'call again'",
    () =>
      Effect.gen(function* () {
        const own = comment("a person rewrote this override", { login: POSTER, edited: true });
        const id = Number(own.nodeId!.slice(3));
        const { fake: f, world } = fake({
          posts: [lens("code", B), own],
          stored: [
            { repo: "owner/repo", pr: 7, head: A, commentId: id, url: own.url, postedAt: own.when },
          ],
          live: new Set([id]),
        });
        for (let i = 0; i < 2; i++) {
          const result = yield* runLensArm(world, { pr: 7, why: "typo fix" });
          assert.strictEqual(result.state, "refused", result.next);
          assert.strictEqual(result.code, "notCounted");
          assert.notInclude(result.next, "lens_arm again");
        }
        assert.deepStrictEqual([f.posted, f.merged], [[], []]);
      }),
  );

  it.effect(
    "an override the gate does not count (another association): refused, never posted twice",
    () =>
      Effect.gen(function* () {
        const { fake: f, world } = fake({ posts: [lens("code", B)], association: "CONTRIBUTOR" });
        const first = yield* runLensArm(world, { pr: 7, why: "typo fix" });
        assert.strictEqual(first.state, "refused");
        assert.strictEqual(first.code, "notCounted");
        const again = yield* runLensArm(world, { pr: 7, why: "another why" });
        assert.strictEqual(again.code, "notCounted");
        assert.strictEqual(f.posted.length, 1);
        assert.deepStrictEqual(f.merged, []);
      }),
  );

  it.effect("a push between the override and the read back: refused, nothing armed", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({ posts: [lens("code", B)], headAfterPost: B });
      const result = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(result.state, "refused");
      assert.strictEqual(result.code, "moved");
      assert.deepStrictEqual(f.merged, []);
    }),
  );

  it.effect("an open major: refused, nothing posted or armed, also with a why", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", A, "state: fine\nblocker: none\nmajor: the retry loses a write")],
      });
      const result = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(result.state, "refused");
      assert.strictEqual(result.code, "findings");
      assert.deepStrictEqual(f.posted, []);
      assert.deepStrictEqual(f.merged, []);
    }),
  );

  it.effect("no lens read and no why: refused, call lens_start", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({ posts: [lens("code", B)] });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.code, "unread");
      assert.include(result.next, "lens_start");
      assert.deepStrictEqual([f.posted, f.merged], [[], []]);
    }),
  );

  it.effect("a thread another agent drives never arms or posts", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({ posts: [lens("code", B)], delegated: true });
      const result = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(result.state, "refused");
      assert.strictEqual(result.code, "call");
      assert.deepStrictEqual([f.posted, f.merged], [[], []]);
    }),
  );

  it.effect("a deleted override is taken back: never posted again, nothing armed", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({ posts: [lens("code", B)], association: "CONTRIBUTOR" });
      const first = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(first.code, "notCounted", first.next);
      // A person deletes it: GitHub neither lists it nor finds it by its id.
      f.posts = f.posts.filter((post) => !post.body.startsWith(PREFIX));
      f.live.clear();
      f.association = "OWNER";
      const again = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(again.state, "refused", again.next);
      assert.strictEqual(again.code, "withdrawn");
      assert.strictEqual(f.posted.length, 1);
      assert.deepStrictEqual(f.merged, []);
    }),
  );

  it.effect(
    "a lens posts a major between the plans: refused, and T3 hides the override it posted",
    () =>
      Effect.gen(function* () {
        const { fake: f, world } = fake({ posts: [lens("code", B)] });
        f.racePost = lens("code", A, "state: fine\nblocker: none\nmajor: the retry loses a write");
        const result = yield* runLensArm(world, { pr: 7, why: "typo fix" });
        assert.strictEqual(result.state, "refused", result.next);
        assert.strictEqual(result.code, "findings");
        assert.include(result.next, "T3 hid the override");
        assert.strictEqual(f.hidden.length, 1);
        assert.isTrue(f.posts.find((post) => post.body.startsWith(PREFIX))?.hidden);
        assert.deepStrictEqual(f.merged, []);
        // A repeat finds the hidden one and posts none again.
        f.racePost = null;
        const again = yield* runLensArm(world, { pr: 7, why: "typo fix" });
        assert.strictEqual(again.state, "refused");
        assert.strictEqual(f.posted.length, 1);
      }),
  );

  it.effect("an override T3 cannot hide again: failed, saying to hide it, nothing armed", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({ posts: [lens("code", B)], hideFails: true });
      f.racePost = lens("code", A, "state: fine\nblocker: none\nmajor: the retry loses a write");
      const result = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(result.state, "failed", result.next);
      assert.include(result.next, "hide it on GitHub");
      assert.deepStrictEqual(f.merged, []);
    }),
  );

  it.effect(
    "T3's login in review.override_authors or bot_logins: no override posted, nothing armed",
    () =>
      Effect.gen(function* () {
        for (const config of [
          configOf({}, { ...basic, override_authors: [POSTER.toUpperCase()] }),
          configOf({ bot_logins: [POSTER] }),
        ]) {
          const { fake: f, world } = fake({ posts: [lens("code", B)], config });
          const result = yield* runLensArm(world, { pr: 7, why: "typo fix" });
          assert.strictEqual(result.state, "refused", result.next);
          assert.strictEqual(result.code, "poster");
          assert.deepStrictEqual([f.posted, f.merged], [[], []]);
        }
      }),
  );

  it.effect("GitHub does not require the head check on the base: nothing posted or armed", () =>
    Effect.gen(function* () {
      for (const why of [undefined, "typo fix"]) {
        const posts = [lens("code", why === undefined ? A : B)];
        const { fake: f, world } = fake({ posts, required: ["test"] });
        const result = yield* runLensArm(world, { pr: 7, ...(why === undefined ? {} : { why }) });
        assert.strictEqual(result.code, "gate", result.next);
        assert.include(result.next, "keeps auto-merge on after a later push");
        assert.deepStrictEqual([f.posted, f.merged], [[], []]);
      }
    }),
  );

  describe("the config requires fork-ci-result", () => {
    const config = configOf({ required_checks: ["fork-ci-result", "head_check"] });
    const ciRun = (id: number, scope: string | null, over: Partial<HeadCheckRun> = {}) => ({
      scope,
      run: {
        id,
        status: "completed",
        conclusion: "success",
        app: "github-actions",
        suite: null,
        workflowRun: null,
        job: null,
        url: null,
        startedAt: null,
        ...over,
      },
    });

    it.effect("only a full run's green check arms; a refusal posts nothing", () =>
      Effect.gen(function* () {
        const red = { conclusion: "failure" };
        const going = { status: "in_progress", conclusion: null };
        const START = `-f ref=${A} -f head=true`;
        const rows: Array<[string, Fake["ciRuns"], ReadonlyArray<string> | null]> = [
          ["a partial run", [ciRun(1, "chosen")], ["ran only some tooling tests", START]],
          ["a green from before the notice", [ciRun(1, null)], ["no `tooling tests`", START]],
          ["no run yet", [], ["has no fork-ci-result run", START]],
          ["a full run after a partial one", [ciRun(1, "chosen"), ciRun(2, "all")], null],
          [
            "a partial run that ended after the full one",
            [ciRun(1, "all"), ciRun(2, "chosen")],
            null,
          ],
          ["a red run after the full one", [ciRun(1, "all"), ciRun(2, null, red)], ["is failure"]],
          [
            "still going, listed first",
            [ciRun(2, null, going), ciRun(1, "all")],
            ["is in_progress"],
          ],
          ["another App's green", [ciRun(1, "all", { app: "other" })], ["not by GitHub Actions"]],
        ];
        for (const [name, ciRuns, says] of rows) {
          const { fake: f, world } = fake({ config, ciRuns, posts: [lens("code", B)] });
          const result = yield* runLensArm(world, { pr: 7, why: "typo fix" });
          if (says === null) {
            assert.strictEqual(result.state, "armed", `${name}: ${result.next}`);
            assert.lengthOf(f.merged, 1, name);
            continue;
          }
          assert.deepStrictEqual([result.state, result.code], ["refused", "fullRun"], name);
          for (const text of says) assert.include(result.next, text, name);
          assert.deepStrictEqual([f.posted, f.merged], [[], []], name);
        }
      }),
    );

    it.effect("its runs or notices cannot be read: nothing posted or armed", () =>
      Effect.gen(function* () {
        for (const broken of [{ runsReadFails: true }, { notesReadFail: true }]) {
          const { fake: f, world } = fake({
            config,
            ciRuns: [ciRun(1, "all")],
            posts: [lens("code", B)],
            ...broken,
          });
          const result = yield* runLensArm(world, { pr: 7, why: "typo fix" });
          assert.strictEqual(result.state, "failed", result.next);
          assert.deepStrictEqual([f.posted, f.merged], [[], []]);
        }
      }),
    );

    it.effect("a partial run keeps T3's earlier override, so a later call can arm from it", () =>
      Effect.gen(function* () {
        const { fake: f, world } = fake({
          config,
          ciRuns: [ciRun(1, "all")],
          posts: [lens("code", B)],
          merge: { type: "refused", reason: "try later" },
        });
        yield* runLensArm(world, { pr: 7, why: "typo fix" });
        assert.lengthOf(f.posted, 1);
        f.merge = { type: "on" };
        f.ciRuns = [ciRun(2, "chosen")];
        const partial = yield* runLensArm(world, { pr: 7, why: "typo fix" });
        assert.deepStrictEqual([partial.code, f.hidden], ["fullRun", []], partial.next);
        f.ciRuns.push(ciRun(3, "all"));
        const full = yield* runLensArm(world, { pr: 7, why: "typo fix" });
        assert.strictEqual(full.state, "armed", full.next);
        assert.lengthOf(f.posted, 1);
      }),
    );
  });

  it.effect("the record of T3's overrides cannot be read: refused, saying what a person does", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({ posts: [lens("code", B)], storeFails: true });
      const result = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(result.state, "refused", result.next);
      assert.strictEqual(result.code, "record");
      assert.include(result.next, "moves it aside");
      assert.notInclude(result.next, "Call lens_arm again");
      assert.deepStrictEqual([f.posted, f.merged], [[], []]);
    }),
  );

  it.effect(
    "head_check required only by a rule T3's login may bypass: nothing posted or armed",
    () =>
      Effect.gen(function* () {
        const { fake: f, world } = fake({
          posts: [lens("code", B)],
          required: ["test"],
          bypassable: ["head_check"],
        });
        const result = yield* runLensArm(world, { pr: 7, why: "typo fix" });
        assert.strictEqual(result.state, "refused", result.next);
        assert.strictEqual(result.code, "gate");
        assert.include(result.next, "may bypass");
        assert.deepStrictEqual([f.posted, f.merged], [[], []]);
      }),
  );

  it.effect("the armed answer says a later push stays armed and the head check holds it", () =>
    Effect.gen(function* () {
      const { world } = fake({ posts: [lens("code", A)] });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.state, "armed", result.next);
      assert.notInclude(result.next, "turns it off");
      assert.include(
        result.next,
        "A later push leaves auto-merge on; the required head_check holds",
      );
    }),
  );

  it.effect("a draft, or one whose draft flag was not read, is not armed", () =>
    Effect.gen(function* () {
      for (const draft of [true, undefined]) {
        const { fake: f, world } = fake({ posts: [lens("code", A)], draft });
        const result = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(result.code, "draft", String(draft));
        assert.deepStrictEqual(f.merged, []);
      }
    }),
  );

  it.effect("shadow mode (the gate caller's required lenses not read): refused", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", A)],
        config: configOf({}, { ...basic, mode: "shadow" }),
      });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.code, "base");
      assert.deepStrictEqual(f.merged, []);
    }),
  );

  it.effect("no config, or a merge_method the queue does not take: refused", () =>
    Effect.gen(function* () {
      for (const config of [null, configOf({ merge_method: "fast-forward" })]) {
        const { fake: f, world } = fake({ posts: [lens("code", A)], config });
        const result = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(result.code, "base", result.next);
        assert.deepStrictEqual(f.merged, []);
      }
    }),
  );

  it.effect("a read that fails: failed, nothing posted or armed", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({ posts: [lens("code", A)], readFails: true });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.state, "failed");
      assert.deepStrictEqual([f.posted, f.merged], [[], []]);
    }),
  );

  it.effect("review rules off: refused before anything is read", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({ posts: [lens("code", A)], readFails: true });
      const result = yield* runLensArm(
        { ...world, rules: effectiveReviewRules({ preset: "off" }) },
        { pr: 7 },
      );
      assert.strictEqual(result.code, "off");
      assert.deepStrictEqual(f.merged, []);
    }),
  );
});

/** A run of the head check made by a job of workflow run `workflowRun`. */
const run = (
  id: number,
  workflowRun: number,
  status: string,
  conclusion: string | null,
  app = "github-actions",
): HeadCheckRun => ({
  id,
  status,
  conclusion,
  app,
  suite: workflowRun * 10,
  workflowRun: app === "github-actions" ? workflowRun : null,
  job: app === "github-actions" ? id : null,
  url: `https://github.com/owner/repo/actions/runs/${workflowRun}/job/${id}`,
  startedAt: "2026-11-28T10:00:00Z",
});

describe("lens_arm re-runs the head check's red runs once armed (review rules T5 part 3)", () => {
  it.effect("after the override: two red runs on the head, one per workflow, are both re-run", () =>
    Effect.gen(function* () {
      // Each read the posts before T3's override: "not the change read".
      const { fake: f, world } = fake({
        posts: [lens("code", B)],
        runs: new Map([
          [A, [run(11, 1, "completed", "failure"), run(21, 2, "completed", "failure")]],
        ]),
      });
      const result = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(result.state, "armed", result.next);
      assert.deepStrictEqual(f.reruns, [11, 21]);
      assert.deepStrictEqual(result.headChecks?.rerun, [
        "https://github.com/owner/repo/actions/runs/1/job/11",
        "https://github.com/owner/repo/actions/runs/2/job/21",
      ]);
      assert.include(result.next, "T3 re-ran 2 red runs of head_check on this head");
      assert.strictEqual(f.posted.length, 1);
    }),
  );

  it.effect("a head every lens read: a red run from before the last lens is re-run too", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", A)],
        runs: new Map([[A, [run(11, 1, "completed", "failure")]]]),
      });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.state, "armed", result.next);
      assert.deepStrictEqual(f.reruns, [11]);
      assert.include(result.next, "T3 re-ran a red run of head_check on this head");
    }),
  );

  it.effect(
    "a run that started before the override is waited for, then re-run when it ends red",
    () =>
      Effect.gen(function* () {
        const reading = run(11, 1, "in_progress", null);
        const { fake: f, world } = fake({
          posts: [lens("code", B)],
          runs: new Map([[A, [reading]]]),
        });
        f.onPause = () => {
          if (f.pauses === 2)
            f.runs.set(A, [{ ...reading, status: "completed", conclusion: "failure" }]);
        };
        const result = yield* runLensArm(world, { pr: 7, why: "typo fix" });
        assert.strictEqual(result.state, "armed", result.next);
        assert.strictEqual(f.pauses, 2);
        assert.deepStrictEqual(f.reruns, [11]);
      }),
  );

  it.effect("a run still reading after the waits: not re-run, the answer says to call again", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", A)],
        runs: new Map([[A, [run(11, 1, "in_progress", null)]]]),
      });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.state, "armed", result.next);
      // The waits end within the call's time bound (35 s from its start, 10 s each): under the tool's timeout.
      assert.strictEqual(f.pauses, 3);
      assert.isAtMost(yield* Clock.currentTimeMillis, 35_000);
      assert.deepStrictEqual(f.reruns, []);
      assert.include(
        result.next,
        "The head_check run at https://github.com/owner/repo/actions/runs/1/job/11 is still running",
      );
      assert.include(result.next, "call lens_arm again");
    }),
  );

  it.effect("asked twice: the second call re-runs nothing the first one queued again", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", B)],
        runs: new Map([
          [A, [run(11, 1, "completed", "failure"), run(21, 2, "completed", "failure")]],
        ]),
      });
      const first = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(first.state, "armed", first.next);
      const again = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(again.state, "armed", again.next);
      assert.deepStrictEqual(f.reruns, [11, 21]);
      assert.deepStrictEqual(again.headChecks?.rerun, []);
      assert.strictEqual(f.posted.length, 1);
    }),
  );

  it.effect("a push lands before the re-run: no run of the old head is re-run", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", A)],
        runs: new Map([[A, [run(11, 1, "completed", "failure")]]]),
        headAfterRunsRead: B,
      });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.state, "armed", result.next);
      assert.deepStrictEqual(f.reruns, []);
      assert.include(result.next, `head is ${B.slice(0, 7)} now, not ${A.slice(0, 7)}`);
    }),
  );

  it.effect("a red run of another head is never re-run; a green head needs nothing", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", A)],
        runs: new Map([
          [B, [run(11, 1, "completed", "failure")]],
          [A, [run(21, 2, "completed", "success")]],
        ]),
      });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.state, "armed", result.next);
      assert.deepStrictEqual(f.reruns, []);
      assert.deepStrictEqual(result.headChecks, { rerun: [], notes: [] });
    }),
  );

  it.effect("a gate App's red run is left with a note: that App judges the head again", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", A)],
        runs: new Map([[A, [run(31, 3, "completed", "failure", "review-gate")]]]),
      });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.state, "armed", result.next);
      assert.deepStrictEqual(f.reruns, []);
      assert.include(result.next, "made by review-gate, not by GitHub Actions, so T3 does not");
    }),
  );

  it.effect("an Actions run with no job link: a note that says so, not a contradiction", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", A)],
        runs: new Map([
          [A, [{ ...run(31, 3, "completed", "failure"), workflowRun: null, job: null }]],
        ]),
      });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.state, "armed", result.next);
      assert.deepStrictEqual(f.reruns, []);
      assert.include(result.next, "is red and has no Actions job link, so T3 cannot re-run it");
      assert.notInclude(result.next, "made by github-actions");
    }),
  );

  it.effect("one workflow: run 1 cancelled, run 2 passed on the head: nothing re-run", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", A)],
        runs: new Map([
          [A, [run(11, 1, "completed", "cancelled"), run(21, 2, "completed", "success")]],
        ]),
        workflowRuns: new Map([
          [1, { workflow: 100, status: "completed", jobs: [11] }],
          [2, { workflow: 100, status: "completed", jobs: [21] }],
        ]),
      });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.state, "armed", result.next);
      assert.deepStrictEqual(f.reruns, []);
      assert.deepStrictEqual(result.headChecks, { rerun: [], notes: [] });
    }),
  );

  it.effect(
    "a red job whose workflow run still runs, or that GitHub refuses as running: call again after it ends",
    () =>
      Effect.gen(function* () {
        const running = fake({
          posts: [lens("code", A)],
          runs: new Map([[A, [run(11, 1, "completed", "failure")]]]),
          workflowRuns: new Map([[1, { workflow: 100, status: "in_progress", jobs: [11, 12] }]]),
        });
        const first = yield* runLensArm(running.world, { pr: 7 });
        assert.strictEqual(first.state, "armed", first.next);
        assert.deepStrictEqual(running.fake.reruns, []);
        assert.include(first.next, "call lens_arm again after workflow run 1 ends");
        const refused = fake({
          posts: [lens("code", A)],
          runs: new Map([[A, [run(11, 1, "completed", "failure")]]]),
          rerunAnswer: { type: "refused", reason: "HTTP 403: This workflow is already running" },
        });
        const second = yield* runLensArm(refused.world, { pr: 7 });
        assert.deepStrictEqual(refused.fake.reruns, [11]);
        assert.include(second.next, "call lens_arm again after workflow run 1 ends");
      }),
  );

  it.effect(
    "a re-run that times out half-way keeps the runs re-run before it and the other notes",
    () =>
      Effect.gen(function* () {
        const { fake: f, world } = fake({
          posts: [lens("code", A)],
          runs: new Map([
            [
              A,
              [
                run(11, 1, "completed", "failure"),
                run(21, 2, "completed", "failure"),
                run(31, 3, "completed", "failure", "review-gate"),
              ],
            ],
          ]),
          rerunAnswers: new Map([[21, "timeout"]]),
        });
        const result = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(result.state, "armed", result.next);
        assert.deepStrictEqual(f.reruns, [11, 21]);
        assert.deepStrictEqual(result.headChecks?.rerun, [
          "https://github.com/owner/repo/actions/runs/1/job/11",
        ]);
        assert.include(result.next, "made by review-gate");
        assert.include(
          result.next,
          "GitHub did not re-run https://github.com/owner/repo/actions/runs/2/job/21 (gh timed out)",
        );
      }),
  );

  it.effect("the arm holds the lock; the re-run step's waits and re-runs do not", () =>
    Effect.gen(function* () {
      const reading = run(11, 1, "in_progress", null);
      const { fake: f, world } = fake({
        posts: [lens("code", A)],
        runs: new Map([[A, [reading]]]),
      });
      f.onPause = () => f.runs.set(A, [{ ...reading, status: "completed", conclusion: "failure" }]);
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.state, "armed", result.next);
      assert.deepStrictEqual(f.reruns, [11]);
      assert.deepStrictEqual(f.inLock, ["autoMerge"]);
    }),
  );

  it.effect("an arm that took most of the tool's time: no wait or re-run starts, call again", () =>
    Effect.gen(function* () {
      const slow = fake({
        posts: [lens("code", A)],
        runs: new Map([[A, [run(11, 1, "in_progress", null)]]]),
        armSeconds: 30,
      });
      const first = yield* runLensArm(slow.world, { pr: 7 });
      assert.strictEqual(first.state, "armed", first.next);
      assert.strictEqual(slow.fake.pauses, 0);
      assert.include(first.next, "is still running; if it ends red, call lens_arm again");
      const slower = fake({
        posts: [lens("code", A)],
        runs: new Map([[A, [run(21, 2, "completed", "failure")]]]),
        armSeconds: 40,
      });
      const second = yield* runLensArm(slower.world, { pr: 7 });
      assert.strictEqual(second.state, "armed", second.next);
      assert.deepStrictEqual(slower.fake.reruns, []);
      // Not even the first read of the runs starts past the budget.
      assert.deepStrictEqual(slower.fake.reads, []);
      assert.include(
        second.next,
        "so this call answers within a client's tool timeout: call lens_arm again",
      );
    }),
  );

  it.effect(
    "a newer run of the workflow starts mid-plan, with no job yet: the older red run is not re-run",
    () =>
      Effect.gen(function* () {
        // It starts after the check runs and the head's workflow runs were read, before the POST (a retarget's
        // `edited` run, say): with cancel-in-progress a re-run of the old one would cancel it.
        const { fake: f, world } = fake({
          posts: [lens("code", A)],
          runs: new Map([[A, [run(11, 1, "completed", "failure")]]]),
          workflowRuns: new Map([[1, { workflow: 100, status: "completed", jobs: [11] }]]),
          startsMidPlan: [2, { workflow: 100, status: "queued", jobs: [] }],
        });
        const result = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(result.state, "armed", result.next);
        assert.deepStrictEqual(f.reruns, []);
        assert.include(result.next, "Workflow run 2 of the same workflow started on this head");
        // Read again right before the POST.
        assert.strictEqual(f.reads.at(-1), "workflowRuns");
      }),
  );

  it.effect(
    "a newer run waits in a concurrency group, with no job yet: the older red run is not re-run",
    () =>
      Effect.gen(function* () {
        const { fake: f, world } = fake({
          posts: [lens("code", A)],
          runs: new Map([[A, [run(11, 1, "completed", "failure")]]]),
          workflowRuns: new Map([
            [1, { workflow: 100, status: "completed", jobs: [11] }],
            [2, { workflow: 100, status: "pending", jobs: [] }],
          ]),
        });
        const result = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(result.state, "armed", result.next);
        assert.deepStrictEqual(f.reruns, []);
        assert.include(
          result.next,
          "but workflow run 2 (pending) of the same workflow has no head_check",
        );
      }),
  );

  it.effect(
    "a newer run that ended with no head_check run (cancelled while queued): the older red run is re-run",
    () =>
      Effect.gen(function* () {
        // Cancelled while it waited in a concurrency group, or a startup failure: it never judges the head.
        const { fake: f, world } = fake({
          posts: [lens("code", A)],
          runs: new Map([[A, [run(11, 1, "completed", "failure")]]]),
          workflowRuns: new Map([
            [1, { workflow: 100, status: "completed", jobs: [11] }],
            [2, { workflow: 100, status: "completed", jobs: [] }],
          ]),
        });
        const result = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(result.state, "armed", result.next);
        assert.deepStrictEqual(f.reruns, [11]);
        assert.deepStrictEqual(result.headChecks?.notes, []);
        // One that starts and ends between the two list reads: its check runs were never read, so it still counts.
        const late = fake({
          posts: [lens("code", A)],
          runs: new Map([[A, [run(11, 1, "completed", "failure")]]]),
          workflowRuns: new Map([[1, { workflow: 100, status: "completed", jobs: [11] }]]),
          startsMidPlan: [2, { workflow: 100, status: "completed", jobs: [] }],
        });
        const second = yield* runLensArm(late.world, { pr: 7 });
        assert.deepStrictEqual(late.fake.reruns, []);
        assert.include(
          second.next,
          "Workflow run 2 of the same workflow started and ended on this head while T3 planned",
        );
        assert.include(second.next, "call lens_arm again now");
        assert.notInclude(second.next, "once it ends");
        // The next call reads it: it made no head_check run, so the older red run is re-run then.
        const third = yield* runLensArm(late.world, { pr: 7 });
        assert.strictEqual(third.state, "armed", third.next);
        assert.deepStrictEqual(late.fake.reruns, [11]);
      }),
  );

  it.effect(
    "a newer run that had ended with no head_check run is re-run by hand mid-plan: the older red run is left",
    () =>
      Effect.gen(function* () {
        const { fake: f, world } = fake({
          posts: [lens("code", A)],
          runs: new Map([[A, [run(11, 1, "completed", "failure")]]]),
          workflowRuns: new Map([
            [1, { workflow: 100, status: "completed", jobs: [11] }],
            [2, { workflow: 100, status: "completed", jobs: [] }],
          ]),
          startsMidPlan: [2, { workflow: 100, status: "queued", jobs: [], attempt: 2 }],
        });
        const result = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(result.state, "armed", result.next);
        assert.deepStrictEqual(f.reruns, []);
        assert.include(
          result.next,
          "Workflow run 2 of the same workflow had ended with no head_check run, but runs again now",
        );
        assert.notInclude(result.next, "started on this head");
        assert.include(result.next, "call lens_arm again once it ends");
      }),
  );

  it.effect(
    "the check runs were read before a new attempt that already shows in the first list: nothing is re-run",
    () =>
      Effect.gen(function* () {
        // Attempt 2 started and ended after the check-runs read: its job 12 is not among the runs T3 read.
        const { fake: f, world } = fake({
          posts: [lens("code", A)],
          runs: new Map([[A, [run(11, 1, "completed", "failure")]]]),
          workflowRuns: new Map([
            [1, { workflow: 100, status: "completed", jobs: [12], attempt: 2 }],
          ]),
        });
        const result = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(result.state, "armed", result.next);
        assert.deepStrictEqual(f.reruns, []);
        assert.include(
          result.next,
          "The latest jobs of workflow run 1 (attempt 2) hold none of the head_check runs T3 read",
        );
        assert.include(result.next, "call lens_arm again");
      }),
  );

  it.effect(
    "a new attempt starts between the list and the latest jobs read: the note names the jobs' attempt",
    () =>
      Effect.gen(function* () {
        // The list says attempt 1; attempt 2 started before the jobs read, so its job 12 is what T3 read.
        const { fake: f, world } = fake({
          posts: [lens("code", A)],
          runs: new Map([[A, [run(11, 1, "completed", "failure")]]]),
          workflowRuns: new Map([
            [1, { workflow: 100, status: "completed", jobs: [12], attempt: 1, jobsAttempt: 2 }],
          ]),
        });
        const result = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(result.state, "armed", result.next);
        assert.deepStrictEqual(f.reruns, []);
        assert.include(
          result.next,
          "The latest jobs of workflow run 1 (attempt 2) hold none of the head_check runs T3 read",
        );
        assert.notInclude(result.next, "(attempt 1)");
      }),
  );

  it.effect(
    "a new attempt of the run starts and ends between the two list reads: its red job is not re-run twice",
    () =>
      Effect.gen(function* () {
        // A re-run by hand, or another lens_arm call: the jobs read on the first list name the old attempt.
        const { fake: f, world } = fake({
          posts: [lens("code", A)],
          runs: new Map([[A, [run(11, 1, "completed", "failure")]]]),
          workflowRuns: new Map([[1, { workflow: 100, status: "completed", jobs: [11] }]]),
          startsMidPlan: [1, { workflow: 100, status: "completed", jobs: [12], attempt: 2 }],
        });
        const result = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(result.state, "armed", result.next);
        assert.deepStrictEqual(f.reruns, []);
        assert.include(result.next, "Workflow run 1 ran again (attempt 2) while T3 planned");
      }),
  );

  it.effect(
    "the run list is read again before each POST: a newer run that starts during the first is caught",
    () =>
      Effect.gen(function* () {
        const { fake: f, world } = fake({
          posts: [lens("code", A)],
          runs: new Map([
            [A, [run(11, 1, "completed", "failure"), run(21, 2, "completed", "failure")]],
          ]),
          workflowRuns: new Map([
            [1, { workflow: 100, status: "completed", jobs: [11] }],
            [2, { workflow: 200, status: "completed", jobs: [21] }],
          ]),
        });
        f.onRerun = (job) => {
          if (job === 11) f.workflowRuns.set(3, { workflow: 200, status: "queued", jobs: [] });
        };
        const result = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(result.state, "armed", result.next);
        assert.deepStrictEqual(f.reruns, [11]);
        assert.include(result.next, "Workflow run 3 of the same workflow started on this head");
        assert.deepStrictEqual(f.reads.slice(-3), ["pullHead", "workflowRuns", "workflowRuns"]);
      }),
  );

  it.effect(
    "a head with 20 runs of one workflow: one list read, and its newest red run is re-run in time",
    () =>
      Effect.gen(function* () {
        const runs = Array.from({ length: 20 }, (_, i) =>
          run(10 * (i + 1) + 1, i + 1, "completed", i === 19 ? "failure" : "success"),
        );
        const { fake: f, world } = fake({
          posts: [lens("code", A)],
          runs: new Map([[A, runs]]),
          workflowRuns: new Map(
            runs.map((one) => [
              one.workflowRun!,
              { workflow: 100, status: "completed", jobs: [one.job!] },
            ]),
          ),
          armSeconds: 10,
          readSeconds: 2,
        });
        const result = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(result.state, "armed", result.next);
        assert.deepStrictEqual(f.reruns, [201]);
        assert.deepStrictEqual(f.reads, [
          "checkRuns",
          "workflowRuns",
          "jobs:20",
          "pullHead",
          "workflowRuns",
        ]);
        assert.deepStrictEqual(result.headChecks?.notes, []);
      }),
  );

  it.effect("no run red, or no run at all: only the check runs are read, and no note", () =>
    Effect.gen(function* () {
      const green = fake({
        posts: [lens("code", A)],
        runs: new Map([
          [
            A,
            Array.from({ length: 20 }, (_, i) =>
              run(10 * (i + 1) + 1, i + 1, "completed", "success"),
            ),
          ],
        ]),
        armSeconds: 10,
        readSeconds: 2,
      });
      const first = yield* runLensArm(green.world, { pr: 7 });
      assert.strictEqual(first.state, "armed", first.next);
      assert.deepStrictEqual(green.fake.reads, ["checkRuns"]);
      assert.deepStrictEqual(first.headChecks, { rerun: [], notes: [] });
      const empty = fake({ posts: [lens("code", A)] });
      const second = yield* runLensArm(empty.world, { pr: 7 });
      assert.strictEqual(second.state, "armed", second.next);
      assert.deepStrictEqual(empty.fake.reads, ["checkRuns"]);
      assert.deepStrictEqual(second.headChecks, { rerun: [], notes: [] });
    }),
  );

  it.effect(
    "one workflow run's latest jobs cannot be read: the other workflows' red runs are still re-run",
    () =>
      Effect.gen(function* () {
        const { fake: f, world } = fake({
          posts: [lens("code", A)],
          runs: new Map([
            [
              A,
              [
                run(11, 1, "completed", "failure"),
                run(21, 2, "completed", "failure"),
                run(31, 3, "completed", "failure"),
              ],
            ],
          ]),
          jobsReadFails: new Set([2]),
        });
        const result = yield* runLensArm(world, { pr: 7 });
        assert.strictEqual(result.state, "armed", result.next);
        assert.deepStrictEqual(f.reruns, [11, 31]);
        assert.include(
          result.next,
          "T3 could not read the latest jobs of workflow run 2 (gh timed out), so it re-ran no head_check " +
            "run of it",
        );
      }),
  );

  it.effect("stopped half-way by the budget: nothing re-run, and the next call re-runs both", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", B)],
        runs: new Map([
          [A, [run(11, 1, "completed", "failure"), run(21, 2, "completed", "failure")]],
        ]),
        armSeconds: 10,
        readSeconds: 8,
      });
      const first = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(first.state, "armed", first.next);
      assert.deepStrictEqual(f.reruns, []);
      assert.include(first.next, 'call lens_arm again, or re-run it (Actions, "Re-run jobs")');
      // Each read starts before the call is 35 s old.
      assert.isAtMost(f.reads.length, 4);
      f.armSeconds = 0;
      f.readSeconds = 1;
      const again = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(again.state, "armed", again.next);
      assert.deepStrictEqual(f.reruns, [11, 21]);
      assert.strictEqual(f.posted.length, 1);
    }),
  );

  it.effect(
    "GitHub refuses a re-run, or the runs cannot be read: still armed, the answer says what to do",
    () =>
      Effect.gen(function* () {
        const refused = fake({
          posts: [lens("code", A)],
          runs: new Map([[A, [run(11, 1, "completed", "failure")]]]),
          rerunAnswer: { type: "refused", reason: "HTTP 403: This workflow is already running" },
        });
        const first = yield* runLensArm(refused.world, { pr: 7 });
        assert.strictEqual(first.state, "armed", first.next);
        assert.include(first.next, "GitHub did not re-run");
        assert.include(first.next, "already running");
        const unread = fake({ posts: [lens("code", A)], runsReadFails: true });
        const second = yield* runLensArm(unread.world, { pr: 7 });
        assert.strictEqual(second.state, "armed", second.next);
        assert.include(second.next, "could not read or re-run the head_check runs");
      }),
  );

  it.effect("not armed: no run is read or re-run", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({
        posts: [lens("code", A)],
        runs: new Map([[A, [run(11, 1, "completed", "failure")]]]),
        merge: { type: "refused", reason: "auto-merge is not allowed for this repository" },
      });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.state, "failed");
      assert.strictEqual(result.headChecks, null);
      assert.deepStrictEqual(f.reruns, []);
    }),
  );
});

describe("who may arm, and what GitHub requires", () => {
  const lineage = (over: Record<string, unknown> = {}) =>
    ({ parentThreadId: null, relationshipToParent: null, rootThreadId: "t", ...over }) as never;
  it("a thread another agent drives, read from its own record", () => {
    // The orchestrator itself, and a thread a person forked: theirs to arm.
    assert.isFalse(drivenByAnotherAgent({ lineage: lineage() }));
    assert.isFalse(drivenByAnotherAgent({ lineage: lineage(), delegatedFrom: null as never }));
    assert.isFalse(
      drivenByAnotherAgent({
        lineage: lineage({ parentThreadId: "p", relationshipToParent: "fork" }),
      }),
    );
    // A delegate_task lens or writer, a lens's own sub-agent, a lens_start child whose id was never stored or no
    // longer is: each a sub-agent in its own lineage, whatever any list holds.
    assert.isTrue(
      drivenByAnotherAgent({
        lineage: lineage({ parentThreadId: "p", relationshipToParent: "subagent" }),
      }),
    );
    // A task a linked environment delegated here, and a workflow run's agent step.
    assert.isTrue(
      drivenByAnotherAgent({
        lineage: lineage(),
        delegatedFrom: { environmentId: "e", threadId: "t", title: "x" } as never,
      }),
    );
    assert.isTrue(drivenByAnotherAgent({ lineage: lineage({ workflowStep: true }) }));
  });

  it("required checks: the rulesets' and classic protection's, none from another shape", () => {
    const rules = [
      { type: "pull_request", parameters: {}, ruleset_id: 1 },
      {
        type: "required_status_checks",
        ruleset_id: 1,
        parameters: { required_status_checks: [{ context: "ci" }, { context: "head_check" }] },
      },
    ];
    const never = new Map([[1, { id: 1, current_user_can_bypass: "never" }]]);
    assert.deepStrictEqual(requiredCheckNames(rules, {}, never), {
      binding: ["ci", "head_check"],
      bypassable: [],
    });
    assert.deepStrictEqual(
      requiredCheckNames(
        [],
        {
          protection: {
            required_status_checks: {
              enforcement_level: "everyone",
              contexts: ["legacy"],
              checks: [{ context: "x" }],
            },
          },
        },
        new Map(),
      ),
      { binding: ["legacy", "x"], bypassable: [] },
    );
    assert.deepStrictEqual(
      requiredCheckNames(
        [],
        { protection: { required_status_checks: { enforcement_level: "off", contexts: ["off"] } } },
        new Map(),
      ),
      { binding: [], bypassable: [] },
    );
    assert.deepStrictEqual(requiredCheckNames({ message: "Not Found" }, null, new Map()), {
      binding: [],
      bypassable: [],
    });
  });

  it("required checks T3's login may bypass do not bind it: admins exempt, a bypass list, unread", () => {
    // Classic protection that exempts admins (T3 posts and arms as the owner), or says nothing of it.
    for (const enforcement_level of ["non_admins", undefined]) {
      assert.deepStrictEqual(
        requiredCheckNames(
          [],
          {
            protection: { required_status_checks: { enforcement_level, contexts: ["head_check"] } },
          },
          new Map(),
        ),
        { binding: [], bypassable: ["head_check"] },
        String(enforcement_level),
      );
    }
    // A ruleset whose bypass list lets T3's login through, whose answer says nothing of it, or not read.
    const rules = [
      {
        type: "required_status_checks",
        ruleset_id: 2,
        parameters: { required_status_checks: [{ context: "head_check" }] },
      },
    ];
    for (const ruleset of [
      { current_user_can_bypass: "always" },
      { current_user_can_bypass: "pull_requests_only" },
      { current_user_can_bypass: "exempt" },
      {},
      undefined,
    ]) {
      assert.deepStrictEqual(
        requiredCheckNames(rules, {}, new Map(ruleset === undefined ? [] : [[2, ruleset]])),
        { binding: [], bypassable: ["head_check"] },
        JSON.stringify(ruleset),
      );
    }
    // Bound by one rule and bypassable by another: it binds.
    assert.deepStrictEqual(
      requiredCheckNames(
        [...rules, { ...rules[0]!, ruleset_id: 3 }],
        {},
        new Map([[3, { current_user_can_bypass: "never" }]]),
      ),
      { binding: ["head_check"], bypassable: [] },
    );
  });
});
