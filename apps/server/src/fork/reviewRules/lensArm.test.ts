// oxlint-disable effecttsgo/node-builtin-import -- tests use real files and processes of this machine.
// Fork: lens_arm's decision (lensArm.ts, review rules T5 part 1). Its round judging replays the gate's own shared
// `reads` vectors (review_judge.test.py runs them through head_check.review_rounds), so it cannot drift from the gate.
import * as NodeFS from "node:fs";
import { ProviderDriverKind } from "@t3tools/contracts/providerInstance";
import { effectiveReviewRules } from "@t3tools/contracts/settings";
import { assert, describe, it } from "@effect/vitest";

import {
  LENS_ARM_WHY_MAX,
  gateRounds,
  nitOnlyValues,
  planLensArm,
  type LensArmBase,
  type LensArmInput,
  type LensArmPlan,
  type LensArmPullRequest,
} from "./lensArm.ts";
import { lensKey } from "./lensComment.ts";
import {
  gateReads,
  gateReadsPass,
  isPersonsOverride,
  sameLogin,
  type LensStartPost,
} from "./lensStart.ts";
import type { ReviewBlock } from "./plan.ts";
import { byCodePoint } from "./pyText.ts";
import { vectorPosts, type VectorPost } from "./vectors.testkit.ts";

const V = JSON.parse(
  NodeFS.readFileSync(
    new URL("../../../../../fork-ci/actions/pr-queue/review.vectors.json", import.meta.url),
    "utf8",
  ),
);
const basic = (V.configs as Record<string, ReviewBlock>).basic!;
const PREFIX: string = V.override_prefix;
const ON = effectiveReviewRules({ preset: "recommended" });
const OFF = effectiveReviewRules({ preset: "off" });
const REPO = "owner/repo";
const [A, B, C] = ["a", "b", "c"].map((x) => x.repeat(40)) as [string, string, string];
const URL_OF = (id: number) => `https://github.com/${REPO}/pull/7#issuecomment-${id}`;
const CLEAN = "state: fine\nblocker: none\nmajor: none";
/** A report with a major: the read after it is a fix round (the cap counts fix rounds, not reads). */
const MAJOR = "state: fine\nblocker: none\nmajor: fixed in the next round";
/** The login T3 posts its override as. */
const POSTER = "agent-login";

let next = 1;
/** A lens comment at `sha`, posted after the ones before it, with its own comment URL. */
function post(lens: string, sha: string, rest = CLEAN, over: Partial<LensStartPost> = {}) {
  const id = next++;
  return {
    body: `lens: ${lens} · reviewer: x · read at: ${sha}\n${rest}`,
    edited: false,
    hidden: false,
    where: URL_OF(id),
    when: whenOf(id),
    ...over,
  } satisfies LensStartPost;
}
/** One second per post, in order (an ISO time, so its text sorts as the gate sorts it). */
const whenOf = (id: number) =>
  `2026-11-28T10:${String(Math.floor(id / 60)).padStart(2, "0")}:${String(id % 60).padStart(2, "0")}Z`;
/** A comment of any body, posted after the ones before it. */
function raw(body: string, over: Partial<LensStartPost> = {}): LensStartPost {
  const id = next++;
  return { body, edited: false, hidden: false, where: URL_OF(id), when: whenOf(id), ...over };
}
/** An override comment, posted after the ones before it (no author: no person's). */
const overrideNow = (sha: string, author?: string): LensStartPost =>
  raw(`${PREFIX} ${sha}: vouched`, { override: sha, ...(author === undefined ? {} : { author }) });
const idOf = (p: LensStartPost) => p.where.slice(p.where.indexOf("#"));
const quick = (sha: string, nit: string, rest = CLEAN, over: Partial<LensStartPost> = {}) =>
  post("quick-check", sha, `covered: the fix diff\nnit-only: ${nit}\n${rest}`, over);
const personOverride = (sha: string, author: string): LensStartPost => ({
  body: `${PREFIX} ${sha}: a person decided`,
  edited: false,
  hidden: false,
  where: URL_OF(next++),
  when: "2026-11-28T11:00:00Z",
  override: sha,
  author,
});

function pullOf(over: Partial<LensArmPullRequest> = {}): LensArmPullRequest {
  return {
    number: 7,
    state: "open",
    draft: false,
    head: A,
    base: "main",
    changes: [["M", "src/x.ts"]],
    posts: [],
    ...over,
  };
}

function base(over: Partial<LensArmBase> = {}): LensArmBase {
  return { review: basic, prompts: {}, requiredLenses: [], mergeMethod: "squash", ...over };
}

function arm(
  over: {
    posts?: LensStartPost[];
    why?: string;
    head?: string;
    pull?: Partial<LensArmPullRequest> | null;
    base?: Partial<LensArmBase> | null;
  } & Partial<Pick<LensArmInput, "rules" | "repo" | "overridePrefix" | "poster">> = {},
): LensArmPlan {
  const { posts = [], why, head, pull, base: b, ...rest } = over;
  return planLensArm({
    rules: ON,
    repo: REPO,
    overridePrefix: PREFIX,
    poster: POSTER,
    pr: {
      number: 7,
      ...(head === undefined ? {} : { head }),
      ...(why === undefined ? {} : { why }),
    },
    pull: pull === null ? undefined : pullOf({ posts, ...pull }),
    base: b === null ? undefined : base(b ?? {}),
    ...rest,
  });
}

const refusedWith = (plan: LensArmPlan, code: string, text?: RegExp) => {
  assert.strictEqual(plan.kind, "refused", JSON.stringify(plan));
  if (plan.kind !== "refused") return;
  assert.strictEqual(plan.code, code, plan.reason);
  if (text) assert.match(plan.reason, text);
};

describe("lens_arm judges rounds as the gate does (the shared `reads` vectors)", () => {
  it("every reads vector: the lenses that must post again, and whether the gate passes", () => {
    assert.isAtLeast(V.reads.length, 10);
    for (const v of V.reads) {
      const prefix: string = v.override_prefix ?? PREFIX;
      const posts = vectorPosts(v.posts as VectorPost[], prefix);
      const review: ReviewBlock = {
        ...basic,
        mode: "enforce",
        findings: true,
        override_authors: v.override_authors,
      };
      const sameChange = (read: string) => (v.same as string[]).includes(read);
      const rounds = gateRounds(review, posts, v.head, sameChange, undefined, prefix);
      const again = [
        ...new Set(
          rounds.problems.flatMap(
            (p) =>
              /^lens (.+?)(?:: its newest report (?:reads nothing|has no findings section)| reported a (?:blocker|major) at an older commit)/u.exec(
                p,
              )?.[1] ?? [],
          ),
        ),
      ].toSorted(byCodePoint);
      const reads = gateReads(posts, prefix);
      const passes =
        gateReadsPass(reads, (v.required as string[]).map(lensKey), v.head, sameChange) &&
        rounds.problems.length === 0;
      assert.deepStrictEqual(
        { again, passes },
        { again: v.expect.again, passes: v.expect.passes },
        v.name,
      );
    }
  });
});

describe("lens_arm arms only a head the gate passes", () => {
  it("every required lens read the head with no finding: armed, pinned to the head, no override", () => {
    const plan = arm({ posts: [post("code", A)] });
    assert.deepStrictEqual(plan, {
      kind: "arm",
      pr: 7,
      head: A,
      mergeMethod: "squash",
      override: null,
      round: 1,
      notes: [],
    });
  });

  it("a lens read an older head and no why is given: refused, and it says to call lens_start", () => {
    refusedWith(
      arm({ posts: [post("code", B)] }),
      "unread",
      /lens code does not read this head.*lens_start/u,
    );
  });

  it("a lens read an older head and a why is given: armed with T3's override for the head", () => {
    const plan = arm({ posts: [post("code", B)], why: "only test names changed since round 1" });
    assert.strictEqual(plan.kind, "arm");
    if (plan.kind !== "arm") return;
    assert.strictEqual(plan.override, `${PREFIX} ${A}: only test names changed since round 1`);
    assert.strictEqual(plan.head, A);
  });

  it("an open major at the head is refused, and T3's override does not clear it", () => {
    const posts = [
      post("code", A, "state: fine\nblocker: none\nmajor: the write is lost on retry"),
    ];
    refusedWith(arm({ posts }), "findings", /reported a major/u);
    refusedWith(
      arm({ posts, why: "it is fine" }),
      "findings",
      /even after the override.*reported a major/u,
    );
  });

  it("with no why, an unread or findings refusal carries how the head was judged; with a why it does not (#888)", () => {
    const posts = [
      post("code", A, "state: fine\nblocker: none\nmajor: the write is lost on retry"),
    ];
    const plan = arm({ posts });
    assert.deepStrictEqual(plan.kind === "refused" && plan.judged, {
      round: 1,
      cap: 4,
      overCap: false,
      unread: [],
      findings: [["code", "major", "major: the write is lost on retry"]],
      unjudged: [],
      uncounted: [],
    });
    const older = arm({ posts: [post("code", B)] });
    assert.deepStrictEqual(older.kind === "refused" && older.judged?.unread, ["code"]);
    assert.deepStrictEqual(older.kind === "refused" && older.judged?.uncounted, []);
    const edited = arm({ posts: [{ ...post("code", A), edited: true }] });
    assert.deepStrictEqual(edited.kind === "refused" && edited.judged?.unread, ["code"]);
    assert.match(
      edited.kind === "refused" ? (edited.judged?.uncounted.join() ?? "") : "",
      /^lens code's newest comment \S+ of this head is edited, so the gate does not count it/u,
    );
    const vouched = arm({ posts, why: "it is fine" });
    assert.isTrue(vouched.kind === "refused" && vouched.judged === undefined);
  });

  it("a person's override for the head (a login in override_authors) clears the finding: armed", () => {
    const posts = [
      post("code", A, "state: fine\nblocker: none\nmajor: x"),
      personOverride(A, "Owner"),
    ];
    const plan = arm({ posts, base: { review: { ...basic, override_authors: ["owner"] } } });
    assert.strictEqual(plan.kind, "arm", JSON.stringify(plan));
  });

  it("a blank override_authors entry never makes an override with no author a person's (review r1)", () => {
    const posts = [post("code", A, "state: fine\nblocker: none\nmajor: x")];
    for (const authors of [[""], [" "], ["owner", "Owner"], ["not a login"]]) {
      refusedWith(
        arm({ posts, why: "x", base: { review: { ...basic, override_authors: authors } } }),
        "config",
        /override_authors/u,
      );
    }
    const { author: _author, ...noAuthor } = personOverride(A, "x");
    const rounds = gateRounds({ ...basic, override_authors: [""] }, [...posts, noAuthor], A);
    assert.isAbove(rounds.problems.length, 0, "an override with no author cleared the major");
    // The same helper lens_start's postAgainKeys uses.
    assert.isFalse(isPersonsOverride({ ...basic, override_authors: ["", " "] }, noAuthor));
    assert.isFalse(
      isPersonsOverride({ ...basic, override_authors: [""] }, { ...noAuthor, author: " " }),
    );
    assert.isTrue(
      isPersonsOverride(
        { ...basic, override_authors: ["Owner"] },
        { ...noAuthor, author: "owner" },
      ),
    );
  });

  it("an edited, hidden or unread override, or one with no full sha, covers no read and clears nothing (review r1)", () => {
    for (const flags of [
      { edited: true },
      { hidden: true },
      { unread: true },
      { override: "abc" },
    ]) {
      const over: LensStartPost = { ...personOverride(A, "owner"), ...flags };
      const review = { ...basic, override_authors: ["owner"] };
      refusedWith(arm({ posts: [post("code", B), over], base: { review } }), "unread", undefined);
      const major = [post("code", A, "state: fine\nblocker: none\nmajor: x"), over];
      refusedWith(arm({ posts: major, base: { review } }), "findings", /reported a major/u);
    }
  });

  it("an override prefix the gate reads as a lens header makes T3's override a lens entry, so nothing arms", () => {
    const plan = arm({
      posts: [post("code", B)],
      why: "names only",
      overridePrefix: "lens: override",
    });
    refusedWith(plan, "findings", /even after the override/u);
  });

  it("an override prefix the gate's config refuses (blank around it, a line break) is refused", () => {
    for (const overridePrefix of [
      " override for head",
      "override for head ",
      "override\nfor head",
      "",
    ]) {
      refusedWith(arm({ overridePrefix }), "config", /override\.prefix/u);
    }
  });

  it("gateRounds reads the head lower-case, as the gate does (review r1)", () => {
    const review = { ...basic, override_authors: ["owner"] };
    const posts = [
      post("code", A, "state: fine\nblocker: none\nmajor: x"),
      personOverride(A, "owner"),
    ];
    assert.deepStrictEqual(gateRounds(review, posts, A.toUpperCase()).problems, []);
  });

  it("from round 3 the approach lens is required: an override cannot stand in for it", () => {
    const posts = [
      post("code", C, MAJOR),
      post("code r2", B, MAJOR),
      post("code r3", A),
      quick(A, "yes"),
    ];
    refusedWith(
      arm({ posts, why: `quick check ${URL_OF(next - 1)}` }),
      "findings",
      /lens approach has no read an override can cover/u,
    );
    const withApproach = [...posts, post("approach", A)];
    const plan = arm({ posts: withApproach, why: `quick check ${withApproach[3]!.where}` });
    assert.strictEqual(plan.kind, "arm", JSON.stringify(plan));
    if (plan.kind === "arm") assert.strictEqual(plan.round, 3);
  });

  it("two lenses reading two commits of the head's change: the refusal names both reads (review r1)", () => {
    const plan = arm({
      posts: [post("code", A), post("other", B)],
      pull: { sameChange: (s) => s === B },
    });
    refusedWith(plan, "unread", /read different commits.*code reads a{12}.*other reads b{12}/u);
  });

  it("under the fork's 2-round cap with no approach lens: round 2 arms, a clean third round arms too (owner 12-13)", () => {
    const review: ReviewBlock = { ...basic, rounds: { approach_at: null, max: 2 } };
    const two = arm({ posts: [post("code", B), post("code r2", A)], base: { review } });
    assert.strictEqual(two.kind, "arm", JSON.stringify(two));
    const three = arm({
      posts: [post("code", C), post("code r2", B), post("code r3", A)],
      base: { review },
    });
    assert.strictEqual(three.kind, "arm", JSON.stringify(three));
  });

  it("past the cap, an open major of the latest read still refuses; the cap alone never does", () => {
    const posts = [
      post("code", C),
      post("code r2", B),
      post("code r5", A, "state: fine\nblocker: none\nmajor: still racy"),
    ];
    refusedWith(arm({ posts }), "findings", /still racy/u);
    const clean = arm({
      posts: [post("code", C), post("code r2", B), post("code r5", A), post("approach", A)],
    });
    assert.strictEqual(clean.kind, "arm", JSON.stringify(clean));
  });

  it("only the same lens's clean read of the head clears its older major, not another lens's", () => {
    const review: ReviewBlock = { ...basic, rounds: { approach_at: null, max: 2 } };
    const stale = post("state", C, "state: fine\nblocker: none\nmajor: lost write");
    const q = quick(A, "yes");
    // the override arm would post vouches for state's read, never for its finding
    refusedWith(
      arm({ posts: [stale, post("code", A), q], why: `quick check ${q.where}`, base: { review } }),
      "findings",
      /lost write/u,
    );
    // Once an agent's override is posted, state is a lens still to read the head (lens_start starts it): the
    // round step waits for it, it asks no writer to fix what is fixed.
    const vouched = arm({ posts: [stale, post("code", A), overrideNow(A)], base: { review } });
    refusedWith(vouched, "findings", /lens state reported a major at an older commit/u);
    if (vouched.kind === "refused") assert.deepStrictEqual(vouched.judged?.unread, ["state"]);
    const reread = arm({
      posts: [stale, post("code", A), post("state r2", A)],
      base: { review },
    });
    assert.strictEqual(reread.kind, "arm", JSON.stringify(reread));
  });
});

describe("lens_arm reads a quick check the why cites (owner's rule, #888)", () => {
  it("a quick check that says `nit-only: no` is refused", () => {
    const q = quick(A, "no");
    const plan = arm({ posts: [post("code", B), q], why: `quick check ${q.where}` });
    refusedWith(plan, "quickCheck", /says `nit-only: no`/u);
  });

  it("a quick check of this head that says `nit-only: yes` with no finding: armed with the override", () => {
    const q = quick(A, "yes");
    const plan = arm({ posts: [post("code", B), q], why: `quick check ${q.where}` });
    assert.strictEqual(plan.kind, "arm", JSON.stringify(plan));
    if (plan.kind === "arm") assert.include(plan.override!, q.where);
  });

  it("a quick check of another head, with a major, edited, or replaced by a newer one, is refused", () => {
    const old = quick(B, "yes");
    refusedWith(
      arm({ posts: [post("code", C), old], why: old.where }),
      "quickCheck",
      /reads b{40}, not this head/u,
    );
    const major = quick(A, "yes", "state: fine\nblocker: none\nmajor: a test is weakened");
    refusedWith(
      arm({ posts: [post("code", B), major], why: major.where }),
      "quickCheck",
      /reports a major/u,
    );
    const edited = quick(A, "yes", CLEAN, { edited: true });
    refusedWith(
      arm({ posts: [post("code", B), edited], why: edited.where }),
      "quickCheck",
      /is edited/u,
    );
    const unread = quick(A, "yes", CLEAN, { unread: true });
    refusedWith(
      arm({ posts: [post("code", B), unread], why: unread.where }),
      "quickCheck",
      /edit and hidden flags were not read/u,
    );
    const first = quick(A, "yes");
    const later = quick(A, "no");
    refusedWith(
      arm({ posts: [post("code", B), first, later], why: first.where }),
      "quickCheck",
      /a newer quick-check comment replaced/u,
    );
  });

  it("a quick check with no findings section, or yes on one line and no on another, is refused", () => {
    const bare = quick(A, "yes", "state: fine");
    refusedWith(
      arm({ posts: [post("code", B), bare], why: bare.where }),
      "quickCheck",
      /no findings section/u,
    );
    const both = post("quick-check", A, `nit-only: yes\n- **nit-only:** no\n${CLEAN}`);
    refusedWith(
      arm({ posts: [post("code", B), both], why: both.where }),
      "quickCheck",
      /nit-only: no/u,
    );
  });

  it("a cited quick check with an override field that is no trusted override is still checked (review r2)", () => {
    const cited = quick(A, "yes", CLEAN, { override: "abc" });
    const plan = arm({ posts: [post("code", B), cited, quick(A, "yes")], why: cited.where });
    refusedWith(plan, "quickCheck", /a newer quick-check comment replaced/u);
  });

  it("a cited comment T3 cannot see among the counted posts is refused: it cannot be checked", () => {
    refusedWith(
      arm({ posts: [post("code", B)], why: `see ${URL_OF(999)}` }),
      "quickCheck",
      /#issuecomment-999, which is no counted comment/u,
    );
  });

  it("a quick check of this head saying `nit-only: no` is refused when the why does not cite it (review r1)", () => {
    const posts = [post("code", B), quick(A, "no")];
    refusedWith(arm({ posts, why: "typo fix after the code lens" }), "quickCheck", /nit-only: no/u);
    refusedWith(arm({ posts, why: "quick check says nit-only" }), "quickCheck", /nit-only: no/u);
  });

  it("any lens reading this head whose newest report says `nit-only: no` is refused, with or without a why", () => {
    const posts = [post("code", A, `nit-only: no\n${CLEAN}`)];
    refusedWith(arm({ posts }), "quickCheck", /nit-only: no/u);
    refusedWith(
      arm({ posts: [post("code", B), post("quick-check", A)], why: "x" }),
      "quickCheck",
      /no `nit-only:` line/u,
    );
  });

  it("an older head's `nit-only: no` is no read of this head: it does not block an override", () => {
    const plan = arm({ posts: [quick(B, "no"), post("code", B)], why: "names only" });
    assert.strictEqual(plan.kind, "arm", JSON.stringify(plan));
  });

  it("only a bare `yes` lets the head through: `yes|no`, `yes/no`, `yes, but` and `yes? no` are refused", () => {
    for (const nit of [
      "yes|no",
      "yes/no",
      "yes, but the parser change is not",
      "yes? no",
      "yes no",
    ]) {
      const q = quick(A, nit);
      refusedWith(
        arm({ posts: [post("code", B), q], why: q.where }),
        "quickCheck",
        /says `nit-only:/u,
      );
    }
    const q = quick(A, "Yes");
    assert.strictEqual(arm({ posts: [post("code", B), q], why: q.where }).kind, "arm");
  });

  it("an escaped, entity, zero-width or look-alike `nit-only: no` is read as the gate reads lines", () => {
    for (const line of [
      "nit-only\\: no",
      "nit-only&#58; no",
      "nit\u200b-only: no",
      "nit-оnly: no",
    ]) {
      assert.include(nitOnlyValues(line), "no", line);
      const q = post("quick-check", A, `nit-only: yes\n${line}\n${CLEAN}`);
      refusedWith(
        arm({ posts: [post("code", B), q], why: q.where }),
        "quickCheck",
        /nit-only: no/u,
      );
    }
  });

  it("a cited lens report that is no quick check is only cited", () => {
    const r = post("code", B);
    const plan = arm({ posts: [r], why: `round 1 ${idOf(r)}, test names only since` });
    assert.strictEqual(plan.kind, "arm", JSON.stringify(plan));
  });

  it("reads the `nit-only:` line as the gate reads lines: markdown gone, fenced and quoted lines skipped", () => {
    assert.deepStrictEqual(
      nitOnlyValues("**Nit-only:** Yes\n```\nnit-only: no\n```\n> nit-only: no"),
      ["yes"],
    );
    assert.deepStrictEqual(nitOnlyValues("lens: x\nnothing"), []);
  });
});

describe("lens_arm refuses what it cannot arm", () => {
  it("off, a bad call, no pull, closed, draft, moved, unread base, no lens required", () => {
    refusedWith(arm({ rules: OFF }), "off");
    refusedWith(arm({ repo: "nope" }), "call");
    refusedWith(arm({ head: "abc" }), "call");
    refusedWith(arm({ why: "  " }), "call", /empty/u);
    refusedWith(arm({ why: "two\nlines" }), "call", /one line/u);
    refusedWith(arm({ why: "x".repeat(LENS_ARM_WHY_MAX + 1) }), "call", /longer than/u);
    refusedWith(arm({ pull: null }), "noPull");
    refusedWith(arm({ pull: { number: 8 } }), "call", /#8, not #7/u);
    refusedWith(arm({ pull: { state: "merged" } }), "notOpen");
    refusedWith(arm({ pull: { draft: true } }), "draft");
    refusedWith(arm({ head: B }), "moved", /read the pull request again/u);
    refusedWith(arm({ base: null }), "base");
    refusedWith(arm({ base: { requiredLenses: null } }), "base");
    refusedWith(arm({ base: { mergeMethod: null } }), "base", /merge_method/u);
    refusedWith(
      arm({ base: { review: { ...basic, mode: "shadow" } } }),
      "config",
      /requires no lens/u,
    );
    refusedWith(arm({ base: { requiredLenses: ["???"] } }), "config");
  });
});

describe("a quick check of this head that is not a bare yes holds the head (review r2)", () => {
  const OWNER = { ...basic, override_authors: ["owner"] };
  it("a clean newer lens round of the head releases it, with no override", () => {
    const plan = arm({ posts: [post("code", B), quick(A, "no"), post("code", A)] });
    assert.strictEqual(plan.kind, "arm", JSON.stringify(plan));
  });

  it("a person's override of the head newer than the hold releases it", () => {
    const posts = [post("code", B), quick(A, "no"), overrideNow(A, "owner")];
    assert.strictEqual(arm({ posts, base: { review: OWNER } }).kind, "arm");
  });

  it("T3's own override never releases it, older or newer than the hold, posted or planned", () => {
    const older = [post("code", B), overrideNow(A, POSTER), quick(A, "no")];
    refusedWith(arm({ posts: older }), "quickCheck", /nit-only: no/u);
    const newer = [post("code", B), quick(A, "no"), overrideNow(A, POSTER)];
    refusedWith(
      arm({ posts: newer, base: { review: OWNER }, poster: "owner" }),
      "quickCheck",
      /nit-only: no/u,
    );
    refusedWith(
      arm({ posts: [post("code", B), quick(A, "no")], why: "typo" }),
      "quickCheck",
      /nit-only: no/u,
    );
  });

  it("a person's override older than the hold does not release it", () => {
    const posts = [post("code", B), overrideNow(A, "owner"), quick(A, "no")];
    refusedWith(arm({ posts, base: { review: OWNER } }), "quickCheck", /nit-only: no/u);
  });

  it("the hold is the quick check's own read: a report that says no is not its own clean round", () => {
    refusedWith(
      arm({ posts: [post("code", A, `nit-only: no\n${CLEAN}`)] }),
      "quickCheck",
      /nit-only: no/u,
    );
  });

  it("whatever shape the quick check has: title line, fence, quote, no lens marker, edited, hidden, short sha", () => {
    const body = (sha: string) =>
      `lens: quick-check · reviewer: x · read at: ${sha}\nnit-only: no\n${CLEAN}`;
    const shapes: LensStartPost[] = [
      raw(`Quick check of the fix\n\n${body(A)}`),
      raw(`\`\`\`text\n${body(A)}\n\`\`\``),
      raw(
        body(A)
          .split("\n")
          .map((l) => `> ${l}`)
          .join("\n"),
      ),
      raw(`Quick check of ${A}\nnit-only: no\nblocker: none\nmajor: none`),
      raw(body(A), { edited: true }),
      raw(body(A), { hidden: true }),
      raw(body(A.slice(0, 12))),
    ];
    for (const shape of shapes) {
      for (const review of [basic, { ...basic, findings: false }]) {
        const plan = arm({ posts: [post("code", B), shape], why: "typo fix", base: { review } });
        refusedWith(plan, "quickCheck", /nit-only: no/u);
      }
    }
  });

  it("a quick check named `quick check` or `quickcheck` with no `nit-only:` line holds too", () => {
    for (const name of ["quick check", "quickcheck", "Quick_Check"]) {
      const q = post(name, A);
      refusedWith(
        arm({ posts: [post("code", B), q], why: "typo" }),
        "quickCheck",
        /no `nit-only:` line/u,
      );
      refusedWith(
        arm({ posts: [post("code", B), q], why: q.where }),
        "quickCheck",
        /no `nit-only:` line/u,
      );
    }
  });

  it("per head: a later quick check of an older head does not hide this head's `no`", () => {
    const posts = [post("code", B), quick(A, "no"), quick(B, "yes")];
    refusedWith(arm({ posts, why: "typo" }), "quickCheck", /nit-only: no/u);
  });

  it("per head: a newer quick check of this head saying yes replaces its older no", () => {
    const plan = arm({ posts: [post("code", B), quick(A, "no"), quick(A, "yes")], why: "typo" });
    assert.strictEqual(plan.kind, "arm", JSON.stringify(plan));
  });
});

describe("T3's own override never covers a comment the gate cannot read (review r2)", () => {
  // The shared `reads` vectors show the gate: such a comment fails the head, and any newer override passes it.
  const report = `lens: code · reviewer: x · read at: ${A}\n${CLEAN}`;
  const shapes = () => [
    raw(`\`\`\`text\n${report}\n\`\`\``),
    raw(`Code read of the fix\n\n${report}`),
  ];

  it("an uncited why is refused: only T3's planned override would cover it", () => {
    for (const shape of shapes()) {
      refusedWith(
        arm({ posts: [post("code", B), shape], why: "typo fix" }),
        "posts",
        /only T3's own override/u,
      );
    }
  });

  it("T3's own posted override covering it is refused too (a second call)", () => {
    for (const shape of shapes()) {
      refusedWith(
        arm({ posts: [post("code", B), shape, overrideNow(A, POSTER)] }),
        "posts",
        /only T3's own override/u,
      );
    }
  });

  it("an override newer than it that is not T3's covers it, as the gate does", () => {
    for (const shape of shapes()) {
      assert.strictEqual(
        arm({ posts: [post("code", B), shape, overrideNow(A, "someone")] }).kind,
        "arm",
      );
    }
  });
});

describe("lens_arm refuses a review block the gate's parser refuses (review r2)", () => {
  it("override_authors as a string, findings missing, bad rounds, a normal rule with no lenses: all refused", () => {
    const major = [post("code", A, "state: fine\nblocker: none\nmajor: x")];
    const cases: Array<[string, ReviewBlock, LensStartPost[]]> = [
      ["override_authors", { ...basic, override_authors: "owner" as unknown as string[] }, major],
      ["findings", { ...basic, findings: undefined as unknown as boolean }, major],
      ["rounds", { ...basic, rounds: { ...basic.rounds, max: 2 } }, [post("code", A)]],
      [
        "approach_lens",
        { ...basic, rounds: { ...basic.rounds, approach_lens: "audit" } },
        [post("code", A)],
      ],
      [
        "no lenses",
        { ...basic, rules: basic.rules.map((r) => (r.name === "code" ? { ...r, lenses: [] } : r)) },
        [],
      ],
    ];
    for (const [what, review, posts] of cases) {
      refusedWith(arm({ posts, base: { review } }), "config", /the gate's parser refuses/u);
      assert.ok(what);
    }
  });
});

describe("lens_arm answers the state question", () => {
  it("runs again: the same input gives the same plan; stores nothing", () => {
    const q = quick(A, "yes");
    const make = () => arm({ posts: [post("code", B), q], why: `quick check ${q.where}` });
    next = 50;
    const first = make();
    next = 50;
    assert.deepStrictEqual(make(), first);
  });

  it("after its own override is posted, a second call arms with no new override (no second post)", () => {
    const posts = [post("code", B)];
    const plan = arm({ posts, why: "names only" });
    assert.strictEqual(plan.kind, "arm");
    if (plan.kind !== "arm") return;
    const posted: LensStartPost = {
      body: plan.override!,
      edited: false,
      hidden: false,
      where: URL_OF(next++),
      when: "2026-11-28T12:00:00Z",
      override: A,
      author: POSTER,
    };
    const again = arm({ posts: [...posts, posted], why: "names only" });
    assert.strictEqual(again.kind, "arm");
    if (again.kind === "arm") assert.strictEqual(again.override, null);
  });

  it("T3's own posted override is never a person's, even when its login is in override_authors (until #916)", () => {
    const review = { ...basic, override_authors: ["Owner"] };
    const major = post("code", A, "state: fine\nblocker: none\nmajor: x");
    const t3s = personOverride(A, "owner");
    refusedWith(
      arm({ posts: [major, t3s], poster: "OWNER", base: { review } }),
      "findings",
      /reported a major/u,
    );
    // The same override from a login T3 does not post as is a person's.
    assert.strictEqual(arm({ posts: [major, t3s], poster: POSTER, base: { review } }).kind, "arm");
    // Armed with an override posted as a listed login: the plan says the gate will count it as a person's.
    const plan = arm({
      posts: [post("code", B)],
      why: "names only",
      poster: "owner",
      base: { review },
    });
    assert.strictEqual(plan.kind, "arm");
    if (plan.kind === "arm") assert.match(plan.notes.join(" "), /counts it as a person's/u);
  });

  it("a padded author is compared as the gate compares logins: neither T3's nor a person's (review r2)", () => {
    const review = { ...basic, override_authors: ["owner"] };
    const posts = [
      post("code", A, "state: fine\nblocker: none\nmajor: x"),
      overrideNow(A, " owner"),
    ];
    refusedWith(arm({ posts, poster: "owner", base: { review } }), "findings", /reported a major/u);
    assert.isFalse(sameLogin(" owner", "owner"));
    assert.isTrue(sameLogin("Owner", "owner"));
    assert.isFalse(sameLogin("", ""));
    assert.isFalse(sameLogin(undefined, "owner"));
  });

  it("a poster that is no GitHub login is refused: T3 cannot tell its own override from a person's", () => {
    refusedWith(arm({ poster: null }), "base", /login T3 posts/u);
    refusedWith(arm({ poster: "not a login" }), "base", /login T3 posts/u);
  });

  it("a push after the override (a new head): refused until the new head is read or vouched for", () => {
    const posted: LensStartPost = {
      body: `${PREFIX} ${B}: names only`,
      edited: false,
      hidden: false,
      where: URL_OF(next++),
      when: "2026-11-28T12:00:00Z",
      override: B,
    };
    refusedWith(arm({ posts: [post("code", C), posted] }), "unread");
  });

  it("empty state: no lens comment at all is refused, never armed", () => {
    refusedWith(arm(), "unread", /lens code/u);
  });
});

describe("a second reviewer by weight holds the head until it reads it clean (#888, review r1)", () => {
  const OTHER = { driver: ProviderDriverKind.make("codex"), model: "gpt-5.5", effort: "high" };
  const rules = effectiveReviewRules({
    preset: "recommended",
    secondReviewers: { critical: OTHER },
  });
  const critical = { changes: [["M", "src/storage/x.sql"]] as Array<[string, string]> };
  const lenses = (sha: string) => [post("data-1", sha), post("data-2", sha)];
  const say = /second-review.*secondReviewers\.critical/u;

  it("not posted yet (running, crashed or its runner refused): refused, with or without a why", () => {
    const posts = lenses(A);
    refusedWith(arm({ rules, pull: critical, posts }), "unread", say);
    refusedWith(arm({ rules, pull: critical, posts, why: "only names changed" }), "unread", say);
    // Without a second reviewer for the weight, the same head arms.
    assert.strictEqual(arm({ pull: critical, posts }).kind, "arm");
  });

  it("a read of an older head: refused, and T3's override, posted or planned, does not stand in for it", () => {
    const posts = [...lenses(B), post("second-review", B)];
    refusedWith(arm({ rules, pull: critical, posts, why: "only names changed" }), "unread", say);
    refusedWith(
      arm({ rules, pull: critical, posts: [...posts, overrideNow(A, POSTER)] }),
      "unread",
      say,
    );
    refusedWith(
      arm({ rules, pull: critical, posts: [...posts, overrideNow(A, "someone")] }),
      "unread",
      say,
    );
  });

  it("an edited or hidden report of the head reads nothing: refused", () => {
    for (const over of [{ edited: true }, { hidden: true }]) {
      const posts = [...lenses(A), post("second-review", A, CLEAN, over)];
      refusedWith(arm({ rules, pull: critical, posts }), "unread", say);
    }
  });

  it("a blocker, a major, NOT SAFE or no findings section: refused, also in shadow", () => {
    const shadow = { review: { ...basic, mode: "shadow" as const } };
    for (const rest of [
      "state: fine\nblocker: none\nmajor: arming skips the check",
      "state: fine\nblocker: it merges unread\nmajor: none",
      "verdict: NOT SAFE\nstate: fine\nblocker: none\nmajor: none",
      "state: fine",
    ]) {
      const posts = [...lenses(A), post("second-review", A, rest)];
      refusedWith(arm({ rules, pull: critical, posts }), "findings");
      refusedWith(
        arm({ rules, pull: critical, posts, base: { ...shadow, requiredLenses: ["data-1"] } }),
        "findings",
        /second-review/u,
      );
    }
  });

  it("a clean report of the head arms; a normal change has no second reviewer", () => {
    const posts = [...lenses(A), post("second-review", A)];
    assert.strictEqual(arm({ rules, pull: critical, posts }).kind, "arm");
    assert.strictEqual(arm({ rules, posts: [post("code", A)] }).kind, "arm");
  });

  it("only a person's override of the head newer than its newest comment decides without it", () => {
    const people = { review: { ...basic, override_authors: ["owner"] } };
    const later = [...lenses(A), personOverride(A, "Owner")];
    assert.strictEqual(arm({ rules, pull: critical, posts: later, base: people }).kind, "arm");
    const older = [
      ...lenses(A),
      personOverride(A, "Owner"),
      post("second-review", A, "state: fine\nblocker: none\nmajor: x"),
    ];
    older[2] = { ...older[2]!, when: "2026-11-28T10:00:00Z" };
    refusedWith(arm({ rules, pull: critical, posts: older, base: people }), "findings");
    // An override of another head is no person's decision on this one.
    const other = [...lenses(A), personOverride(B, "Owner")];
    refusedWith(arm({ rules, pull: critical, posts: other, base: people }), "unread", say);
  });
});
