// @effect-diagnostics nodeBuiltinImport:off
// Fork: one lens_arm call (lensArmRun.ts, review rules T5 part 2) over a fake GitHub: what it reads, posts and arms,
// and what a repeat, a lost answer, a moved head or an override the gate does not count do.
import * as NodeFS from "node:fs";
import { assert, describe, it } from "@effect/vitest";
import { effectiveReviewRules } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

import { runLensArm, type AutoMergeAnswer, type LensArmWorld } from "./lensArmRun.ts";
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
  lensChild: boolean;
  posted: string[];
  merged: Array<{ pr: number; head: string; method: string }>;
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
    lensChild: false,
    posted: [],
    merged: [],
    ...over,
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
    callerIsLensChild: Effect.sync(() => f.lensChild),
    poster: Effect.succeed(POSTER),
    postComment: (_pr, body) =>
      Effect.sync(() => {
        f.posted.push(body);
        const post = comment(body, { login: POSTER, association: f.association });
        if (!f.postLags) f.posts.push(post);
        if (f.headAfterPost !== null) f.head = f.headAfterPost;
        return post.url;
      }),
    autoMerge: (args) =>
      Effect.sync(() => {
        f.merged.push(args);
        return f.merge;
      }),
  };
  return { fake: f, world };
}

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

  it.effect("an override GitHub took but does not list yet: failed, and the repeat finds it", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({ posts: [lens("code", B)], postLags: true });
      const first = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(first.state, "failed", first.next);
      assert.deepStrictEqual(f.merged, []);
      // GitHub lists it now.
      f.postLags = false;
      f.posts.push(
        comment(f.posted[0]!, { login: POSTER, association: "OWNER", url: "https://x/#1" }),
      );
      const again = yield* runLensArm(world, { pr: 7, why: "typo fix" });
      assert.strictEqual(again.state, "armed", again.next);
      assert.strictEqual(f.posted.length, 1);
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

  it.effect("a lens child never arms", () =>
    Effect.gen(function* () {
      const { fake: f, world } = fake({ posts: [lens("code", A)], lensChild: true });
      const result = yield* runLensArm(world, { pr: 7 });
      assert.strictEqual(result.state, "refused");
      assert.strictEqual(result.code, "call");
      assert.deepStrictEqual(f.merged, []);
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
