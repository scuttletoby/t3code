// oxlint-disable effecttsgo/node-builtin-import -- tests use real files and processes of this machine.
// Fork: the review round step (roundStep.ts, review rounds run by code, #888 part 1), on the gate's shared config.
import * as NodeFS from "node:fs";
import { ProviderDriverKind } from "@t3tools/contracts/providerInstance";
import { effectiveReviewRules } from "@t3tools/contracts/settings";
import { assert, describe, it } from "@effect/vitest";

import type { LensArmBase, LensArmPullRequest } from "./lensArm.ts";
import type { LensStartPost } from "./lensStart.ts";
import type { ReviewBlock } from "./plan.ts";
import type { HeadCheckRun } from "./lensArmRerun.ts";
import {
  planRoundStep,
  roundCiOf,
  type RoundCi,
  type RoundStep,
  type RoundStepInput,
} from "./roundStep.ts";

const V = JSON.parse(
  NodeFS.readFileSync(
    new URL("../../../../../fork-ci/actions/pr-queue/review.vectors.json", import.meta.url),
    "utf8",
  ),
);
const basic = (V.configs as Record<string, ReviewBlock>).basic!;
/** The fork's own gate: 2 rounds, no approach lens. */
const TWO: ReviewBlock = { ...basic, rounds: { approach_at: null, max: 2 } };
const PREFIX: string = V.override_prefix;
const ON = effectiveReviewRules({ preset: "recommended" });
const REPO = "owner/repo";
const [A, B, C] = ["a", "b", "c"].map((x) => x.repeat(40)) as [string, string, string];
const CLEAN = "state: fine\nblocker: none\nmajor: none";
const MAJOR = (what: string) => `state: fine\nblocker: none\nmajor: ${what}`;
const CRITICAL = [["M", "src/storage/x.sql"]] as Array<[string, string]>;

let next = 1;
function raw(body: string): LensStartPost {
  const id = next++;
  return {
    body,
    edited: false,
    hidden: false,
    where: `https://github.com/${REPO}/pull/7#issuecomment-${id}`,
    when: `2026-11-29T10:${String(Math.floor(id / 60)).padStart(2, "0")}:${String(id % 60).padStart(2, "0")}Z`,
  };
}
const post = (lens: string, sha: string, rest = CLEAN) =>
  raw(`lens: ${lens} · reviewer: x · read at: ${sha}\n${rest}`);

function step(
  over: {
    posts?: LensStartPost[];
    ci?: RoundCi | null;
    /** The commit the CI result is of (default: the head A). */
    ciSha?: string;
    review?: ReviewBlock;
    pull?: Partial<LensArmPullRequest>;
    base?: Partial<LensArmBase>;
  } & Partial<Pick<RoundStepInput, "rules">> = {},
): RoundStep {
  const { posts = [], ci = "green", ciSha = A, review = TWO, pull, base, rules = ON } = over;
  return planRoundStep({
    rules,
    repo: REPO,
    overridePrefix: PREFIX,
    poster: "agent-login",
    pr: { number: 7 },
    pull: {
      number: 7,
      state: "open",
      draft: false,
      head: A,
      base: "main",
      changes: [["M", "src/x.ts"]],
      posts,
      ...pull,
    },
    base: { review, prompts: {}, requiredLenses: [], mergeMethod: "squash", ...base },
    ci: ci === null ? null : { sha: ciSha, result: ci },
  });
}

const kindOf = (s: RoundStep, kind: RoundStep["kind"]) =>
  assert.strictEqual(s.kind, kind, JSON.stringify(s));

describe("the review round step: what comes after the lenses of a head", () => {
  it("every lens read the head and found a major before the last round: one fix message for the writer", () => {
    const s = step({ posts: [post("code", A, MAJOR("the write is lost on retry"))] });
    kindOf(s, "fix");
    if (s.kind !== "fix") return;
    assert.deepStrictEqual(
      { round: s.round, cap: s.cap, key: s.key, findings: s.findings },
      {
        round: 1,
        cap: 2,
        key: `review-round-fix:7:${A}`,
        findings: [["code", "major", "major: the write is lost on retry"]],
      },
    );
    assert.match(s.message, /^Review round 1 of 2 on #7 \(head a{12}\)/u);
    assert.include(s.message, "\n- lens code: major: the write is lost on retry\n");
    assert.notInclude(s.message, "major: major:");
    assert.include(s.message, "Fix them all in one push");
  });

  it("a lens of the round has not reported yet: wait, even when another lens already found a major", () => {
    const s = step({
      pull: { changes: CRITICAL },
      posts: [post("data-1", A, MAJOR("rows are dropped"))],
    });
    assert.deepStrictEqual(s, { kind: "wait", pr: 7, head: A, round: 1, lenses: ["data-2"] });
  });

  it("every lens of the round reported: their findings come in one message, not one per lens", () => {
    const s = step({
      pull: { changes: CRITICAL },
      posts: [
        post("data-1", A, MAJOR("rows are dropped")),
        post("data-2", A, "state: fine\nblocker: the migration never runs\nmajor: none"),
      ],
    });
    kindOf(s, "fix");
    if (s.kind !== "fix") return;
    assert.deepStrictEqual(
      s.findings.map(([lens, kind]) => [lens, kind]),
      [
        ["data-1", "major"],
        ["data-2", "blocker"],
      ],
    );
    assert.match(s.message, /found 2 blockers or majors/u);
    assert.strictEqual(s.message.split("\n- lens ").length, 3);
  });

  it("the writer pushed a fix: the old head's major waits for the lenses to read the new head", () => {
    const s = step({ posts: [post("code", B, MAJOR("x"))] });
    assert.deepStrictEqual(s, { kind: "wait", pr: 7, head: A, round: 1, lenses: ["code"] });
  });

  it("the last round still has a major: the owner is told once per head, the writer gets nothing", () => {
    const s = step({
      posts: [post("code", B, MAJOR("x")), post("code r2", A, MAJOR("still lost"))],
    });
    kindOf(s, "owner");
    if (s.kind !== "owner") return;
    assert.match(s.key, new RegExp(`^review-round-owner:7:${A}:last:`, "u"));
    assert.match(
      s.reason,
      /round 2 of 2 is not safe, and no round is left: lens code: major: still lost$/u,
    );
  });

  it("past the cap a held head wakes the owner (no round starts by itself), even while a lens has not read it", () => {
    const s = step({
      posts: [post("code", C, MAJOR("x")), post("code r2", B, MAJOR("y")), post("code r3", B)],
    });
    kindOf(s, "owner");
    if (s.kind === "owner") assert.match(s.key, /:cap$/u);
  });

  it("a clean head arms only on green CI; pending, red or unread CI waits for it", () => {
    const posts = [post("code", B, MAJOR("x")), post("code r2", A)];
    assert.deepStrictEqual(step({ posts }), { kind: "arm", pr: 7, head: A, round: 2, ci: "green" });
    for (const ci of ["pending", "red", null] as const) {
      assert.deepStrictEqual(step({ posts, ci }), { kind: "ci", pr: 7, head: A, round: 2, ci });
    }
  });

  it("no head check in the config: CI is unknown, so arm (the orchestrator is told), never wait forever", () => {
    const posts = [post("code", B, MAJOR("x")), post("code r2", A)];
    assert.deepStrictEqual(step({ posts, ci: "unknown" }), {
      kind: "arm",
      pr: 7,
      head: A,
      round: 2,
      ci: "unknown",
    });
    // A major on the head is still a fix, whatever CI says.
    kindOf(step({ posts: [post("code", A, MAJOR("x"))], ci: "unknown" }), "fix");
  });

  it("a CI result of another commit is not this head's: wait for CI, never arm", () => {
    const posts = [post("code", B, MAJOR("x")), post("code r2", A)];
    assert.deepStrictEqual(step({ posts, ciSha: B }), {
      kind: "ci",
      pr: 7,
      head: A,
      round: 2,
      ci: null,
    });
    assert.deepStrictEqual(step({ posts, ciSha: A.toUpperCase() }), {
      kind: "arm",
      pr: 7,
      head: A,
      round: 2,
      ci: "green",
    });
  });

  it("each owner reason of one head has its own key; the same reason again keeps it", () => {
    const first = [post("code", B, MAJOR("x")), post("code r2", A, "state: fine\nlooks good")];
    const unjudged = step({ posts: first });
    const again = step({ posts: first });
    const last = step({ posts: [...first, post("code r2", A, MAJOR("still lost"))] });
    const other = step({ posts: [...first, post("code r2", A, MAJOR("the lock leaks"))] });
    for (const s of [unjudged, again, last, other]) kindOf(s, "owner");
    if (
      unjudged.kind !== "owner" ||
      again.kind !== "owner" ||
      last.kind !== "owner" ||
      other.kind !== "owner"
    )
      return;
    assert.match(unjudged.key, new RegExp(`^review-round-owner:7:${A}:unjudged:[0-9a-f]{8}$`, "u"));
    assert.strictEqual(again.key, unjudged.key);
    assert.notStrictEqual(last.key, unjudged.key);
    assert.notStrictEqual(other.key, last.key);
  });

  describe("a report of this head the gate does not count: the owner, never a wait", () => {
    it("edited, hidden or with its flags unread", () => {
      for (const flag of [{ edited: true }, { hidden: true }, { unread: true }]) {
        const s = step({ posts: [{ ...post("code", A, MAJOR("x")), ...flag }] });
        kindOf(s, "owner");
        if (s.kind !== "owner") continue;
        assert.match(
          s.reason,
          /lens code's newest comment .* of this head .*the gate does not count it/u,
        );
        assert.match(s.key, new RegExp(`^review-round-owner:7:${A}:uncounted:`, "u"));
      }
    });

    it("a short sha of this head, or no sha at all", () => {
      kindOf(step({ posts: [post("code", A.slice(0, 12))] }), "owner");
      kindOf(step({ posts: [raw(`lens: code · reviewer: x\n${CLEAN}`)] }), "owner");
    });

    it("an edited report of an older head still waits for this head's report", () => {
      const s = step({ posts: [{ ...post("code", B, MAJOR("x")), edited: true }] });
      assert.deepStrictEqual(s, { kind: "wait", pr: 7, head: A, round: 1, lenses: ["code"] });
    });

    it("the second reviewer's edited or hidden report of this head", () => {
      const rules = effectiveReviewRules({
        preset: "recommended",
        secondReviewers: {
          critical: { driver: ProviderDriverKind.make("codex"), model: "gpt-5.5", effort: "high" },
        },
      });
      for (const flag of [{ edited: true }, { hidden: true }]) {
        const s = step({
          rules,
          pull: { changes: CRITICAL },
          posts: [post("data-1", A), post("data-2", A), { ...post("second-review", A), ...flag }],
        });
        kindOf(s, "owner");
        if (s.kind === "owner") assert.match(s.reason, /lens second-review's newest comment/u);
      }
    });
  });

  it("a report with no findings section cannot be judged: the owner, not a fix message", () => {
    const s = step({ posts: [post("code", A, "state: fine\nlooks good")] });
    kindOf(s, "owner");
    if (s.kind === "owner") assert.match(s.reason, /no findings section/u);
  });

  it("a comment the gate cannot read as a report: the owner", () => {
    kindOf(
      step({ posts: [raw(`Review\nlens: code · reviewer: x · read at: ${A}\n${CLEAN}`)] }),
      "owner",
    );
  });

  it("the call or what was read cannot be used: refused with lens_arm's code", () => {
    const off = step({ rules: effectiveReviewRules({ preset: "off" }) });
    assert.deepStrictEqual(off.kind === "refused" && off.code, "off");
    const closed = step({ pull: { state: "closed" }, posts: [post("code", A, MAJOR("x"))] });
    assert.deepStrictEqual(closed.kind === "refused" && closed.code, "notOpen");
    const unread = step({ base: { requiredLenses: null } });
    assert.deepStrictEqual(unread.kind === "refused" && unread.code, "base");
  });

  describe("a second reviewer by weight is one more lens of the round", () => {
    const rules = effectiveReviewRules({
      preset: "recommended",
      secondReviewers: {
        critical: { driver: ProviderDriverKind.make("codex"), model: "gpt-5.5", effort: "high" },
      },
    });
    const pull = { changes: CRITICAL };

    it("not posted yet: wait for it, with the gate's lenses already clean", () => {
      const s = step({ rules, pull, posts: [post("data-1", A), post("data-2", A)] });
      assert.deepStrictEqual(s, {
        kind: "wait",
        pr: 7,
        head: A,
        round: 1,
        lenses: ["second-review"],
      });
    });

    it("its major and a gate lens's major come in the same message", () => {
      const s = step({
        rules,
        pull,
        posts: [
          post("data-1", A, MAJOR("rows are dropped")),
          post("data-2", A),
          post("second-review", A, MAJOR("the lock is never released")),
        ],
      });
      kindOf(s, "fix");
      if (s.kind !== "fix") return;
      assert.deepStrictEqual(
        s.findings.map(([lens]) => lens),
        ["data-1", "second-review"],
      );
    });

    it("clean with the gate's lenses: arm", () => {
      const s = step({
        rules,
        pull,
        posts: [post("data-1", A), post("data-2", A), post("second-review", A)],
      });
      assert.deepStrictEqual(s, { kind: "arm", pr: 7, head: A, round: 1, ci: "green" });
    });
  });
});

describe("the head's CI result from its head check runs (roundCiOf)", () => {
  const run = (
    id: number,
    status: string,
    conclusion: string | null,
    app: string | null = "github-actions",
  ): HeadCheckRun => ({
    id,
    status,
    conclusion,
    app,
    suite: null,
    workflowRun: null,
    job: null,
    url: null,
    startedAt: null,
  });

  it("no run yet, or one still running, is pending", () => {
    assert.strictEqual(roundCiOf([]), "pending");
    assert.strictEqual(roundCiOf([run(1, "in_progress", null)]), "pending");
    assert.strictEqual(
      roundCiOf([run(1, "queued", null), run(2, "completed", "success", "other")]),
      "pending",
    );
  });

  it("passing conclusions are green; any other finished one is red", () => {
    assert.strictEqual(roundCiOf([run(1, "completed", "success")]), "green");
    assert.strictEqual(roundCiOf([run(1, "completed", "neutral")]), "green");
    assert.strictEqual(roundCiOf([run(1, "completed", "skipped")]), "green");
    assert.strictEqual(roundCiOf([run(1, "completed", "failure")]), "red");
    assert.strictEqual(roundCiOf([run(1, "completed", "cancelled")]), "red");
    assert.strictEqual(roundCiOf([run(1, "completed", null)]), "red");
  });

  it("only each app's newest run counts: a green re-run replaces the red run before it", () => {
    assert.strictEqual(
      roundCiOf([run(5, "completed", "success"), run(3, "completed", "failure")]),
      "green",
    );
    assert.strictEqual(
      roundCiOf([run(3, "completed", "success"), run(5, "completed", "failure")]),
      "red",
    );
    // Another app's run of the same name counts on its own.
    assert.strictEqual(
      roundCiOf([run(5, "completed", "success"), run(2, "completed", "failure", "other-app")]),
      "red",
    );
  });
});
