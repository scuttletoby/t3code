// @effect-diagnostics nodeBuiltinImport:off
// Fork: one lens_arm call (lensArmRun.ts, review rules T5 part 2) over a fake GitHub: what it reads, posts and arms,
// and what a repeat, a lost answer, a moved head or an override the gate does not count do.
import * as NodeFS from "node:fs";
import { assert, describe, it } from "@effect/vitest";
import { effectiveReviewRules } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

import { LensArmRecordError, type PostedOverride } from "./lensArmOverrides.ts";
import {
  drivenByAnotherAgent,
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
