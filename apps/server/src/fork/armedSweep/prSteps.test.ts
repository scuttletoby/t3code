/**
 * Fork (issue 862, fix 2): the pull request steps, one row per rule. Each row asks: given this
 * pull request's state now, what does the slot filler start (once per head), if anything?
 */
import { describe, expect, it } from "@effect/vitest";

import { parseQueueConfig, type QueueConfig, type RawPost } from "../reviewRules/lensStartRun.ts";
import type { ArmedPull } from "./armedJudge.ts";
import { DEFAULT_LABELS, judgeStep, stepKey, type StepPull, type StepRules } from "./prSteps.ts";

const MIN = 60_000;
const NOW = 1_000 * MIN;
const HEAD = "a".repeat(40);
const R1 = "1".repeat(40);
const R2 = "2".repeat(40);

const CONFIG = {
  required_checks: ["ci-result", "head_check"],
  merge_method: "squash",
  bot_logins: ["robot"],
  lens_author_associations: ["OWNER"],
  override: { prefix: "override for head", author_association: "OWNER" },
  ready_command: "x",
  push_command: "git push",
  lens_format_doc: "doc",
  head_check: "head_check",
  review: {
    version: 1,
    mode: "enforce",
    rules: [
      { name: "gate", weight: "critical", paths: [".github/**"], lenses: ["merge-path", "state"] },
      { name: "code", weight: "normal", paths: ["**"], lenses: ["code"] },
    ],
    lenses: {
      code: { prompt: "lenses/code.md" },
      state: { prompt: "lenses/state.md" },
      "merge-path": { prompt: "lenses/merge-path.md" },
      approach: { prompt: "lenses/approach.md" },
    },
    min_lenses: { critical: 2, normal: 1, light: 0 },
    rounds: { approach_at: null, max: 2, approach_lens: "approach" },
    findings: true,
    override_authors: [],
    state_line: false,
  },
};

const config = (): QueueConfig => {
  const parsed = parseQueueConfig(JSON.stringify(CONFIG));
  if (typeof parsed === "string") throw new Error(parsed);
  return parsed;
};

const rules = (overrides: Partial<StepRules> = {}): StepRules => ({
  config: config(),
  configProblem: "",
  configPath: ".github/pr-queue.json",
  labels: DEFAULT_LABELS,
  rerunGraceMinutes: 12,
  ...overrides,
});

const pull = (overrides: Partial<ArmedPull> = {}): ArmedPull => ({
  id: "PR_1",
  repository: "acme/app",
  number: 7,
  url: "https://github.com/acme/app/pull/7",
  title: "Add thing",
  state: "open",
  armed: false,
  head: HEAD,
  mergeable: "mergeable",
  checks: [{ name: "ci-result", state: "success", completedAt: NOW - 5 * MIN }],
  labels: [],
  ...overrides,
});

const report = (
  lens: string,
  sha: string,
  findings = "blocker: none\nmajor: none",
  reviewer = "opus",
  minute = 0,
): RawPost => ({
  body: `lens: ${lens} · reviewer: ${reviewer} · read at: ${sha}\n${findings}`,
  when: `2026-11-2${sha === HEAD ? 9 : sha === R2 ? 8 : 7}T10:${String(minute).padStart(2, "0")}:00Z`,
  url: `https://example.test/c/${lens}-${sha.slice(0, 4)}-${reviewer}`,
  login: "owner",
  bot: false,
  association: "OWNER",
  edited: false,
  hidden: false,
});

const input = (overrides: Partial<StepPull> = {}): StepPull => ({
  pull: pull(),
  draft: false,
  labels: [],
  crossRepository: false,
  cut: null,
  headCommittedAt: null,
  labelledAt: new Map(),
  failedRuns: [],
  posts: [],
  changes: [["M", "apps/server/src/thing.ts"]],
  ...overrides,
});

const step = (overrides: Partial<StepPull> = {}, given: Partial<StepRules> = {}) =>
  judgeStep(input(overrides), rules(given), NOW);

describe("pull request steps: who is skipped", () => {
  it("skips a closed or merged pull request", () => {
    expect(step({ pull: pull({ state: "merged" }) })).toEqual({ type: "skip", why: "merged" });
    expect(step({ pull: pull({ state: "closed" }) }).type).toBe("skip");
  });

  it("skips a draft and a pull request with a do-not-touch label", () => {
    expect(step({ draft: true })).toEqual({ type: "skip", why: "draft" });
    expect(step({ labels: ["do-not-touch"] })).toEqual({
      type: "skip",
      why: "labelled do-not-touch",
    });
  });

  it("leaves a ready pull request whose head has a clean round to the conveyor", () => {
    expect(step({ labels: ["fork:merge-ready"], posts: [report("code", HEAD)] }).type).toBe("wait");
  });

  it("skips every green head when the queue config cannot be read", () => {
    expect(step({}, { config: null, configProblem: "not there" })).toEqual({
      type: "skip",
      why: "no queue config: not there",
    });
  });
});

describe("pull request steps: rebase", () => {
  it("rebases a conflicting pull request, whatever its checks", () => {
    expect(step({ pull: pull({ mergeable: "conflicting", checks: [] }) })).toEqual({
      type: "rebase",
      why: "conflicts with its base",
      conflicting: true,
    });
  });

  it("rebases a pull request the conveyor labelled blocked", () => {
    expect(step({ labels: ["fork:merge-blocked"] })).toEqual({
      type: "rebase",
      why: "labelled fork:merge-blocked",
      conflicting: false,
    });
  });

  it("takes the ready label off a pull request labelled both ready and blocked: blocked wins", () => {
    const both = ["fork:merge-ready", "fork:merge-blocked"];
    const unlabel = {
      type: "unlabel",
      why: "labelled fork:merge-ready and fork:merge-blocked: blocked wins",
    };
    // Also with a clean round on this head, and with a newer head that merges (never unblock first).
    expect(step({ labels: both, posts: [report("code", HEAD)] })).toEqual(unlabel);
    const labelledAt = new Map([["fork:merge-blocked", T("2026-11-29T12:00:00Z")]]);
    expect(step({ labels: both, labelledAt, headCommittedAt: T("2026-11-29T13:00:00Z") })).toEqual(
      unlabel,
    );
  });
});

describe("pull request steps: CI", () => {
  it("waits while a required check runs or has not started", () => {
    expect(step({ pull: pull({ checks: [] }) })).toMatchObject({ type: "wait" });
    expect(
      step({
        pull: pull({ checks: [{ name: "ci-result", state: "pending", completedAt: null }] }),
      }),
    ).toMatchObject({ type: "wait" });
  });

  it("ignores checks the config does not require, and the gate's own head check", () => {
    const checks = [
      { name: "ci-result", state: "success" as const, completedAt: NOW - 5 * MIN },
      { name: "head_check", state: "failure" as const, completedAt: NOW - 30 * MIN },
      { name: "optional", state: "failure" as const, completedAt: NOW - 30 * MIN },
    ];
    expect(step({ pull: pull({ checks }) }).type).toBe("lens");
  });

  it("waits out the re-run grace of a red head, then starts a fix writer with the failed runs", () => {
    const failedRuns = [
      { name: "test (2)", url: "https://github.com/acme/app/actions/runs/1/job/9" },
    ];
    const red = (endedMinutesAgo: number) =>
      step({
        failedRuns,
        pull: pull({
          checks: [
            { name: "ci-result", state: "failure", completedAt: NOW - endedMinutesAgo * MIN },
          ],
        }),
      });
    expect(red(3)).toMatchObject({ type: "wait" });
    expect(red(13)).toEqual({
      type: "fix",
      failing: [...failedRuns, { name: "ci-result", url: null }],
    });
  });

  it("lets the lenses decide when the config requires no check but its head check", () => {
    const only = parseQueueConfig(JSON.stringify({ ...CONFIG, required_checks: ["head_check"] }));
    if (typeof only === "string") throw new Error(only);
    expect(step({ pull: pull({ checks: [] }) }, { config: only }).type).toBe("lens");
  });

  it("never waits for a check only the ready label's run posts (label_run_checks)", () => {
    const labelRun = parseQueueConfig(
      JSON.stringify({
        ...CONFIG,
        required_checks: ["ci-result", "full-result", "head_check"],
        label_run_checks: ["full-result"],
      }),
    );
    if (typeof labelRun === "string") throw new Error(labelRun);
    // A cheap head never gets full-result, and the label that starts the full run follows the lenses.
    expect(step({}, { config: labelRun }).type).toBe("lens");
    // Red stays red: the missing full-result is no pending check that hides it behind a wait.
    const checks = [{ name: "ci-result", state: "failure" as const, completedAt: NOW - 30 * MIN }];
    expect(step({ pull: pull({ checks }) }, { config: labelRun }).type).toBe("fix");
    expect(parseQueueConfig(JSON.stringify({ ...CONFIG, label_run_checks: "full-result" }))).toBe(
      "`label_run_checks` is not a list of check names",
    );
  });

  it("gives a cheap-tier head lenses under a queue config shaped like the fork's own", () => {
    // Inline copy of the fork queue's check shape (a test never reads the repo's real config).
    const own = parseQueueConfig(
      JSON.stringify({
        ...CONFIG,
        required_checks: [
          "fork-ci-result",
          "fork-full-result",
          "No database schema changes",
          "Outside pull request",
          "Issues named",
          "head_check",
        ],
        label_run_checks: ["fork-full-result"],
        head_check: "head_check",
      }),
    );
    if (typeof own === "string") throw new Error(own);
    // The head has these; fork-full-result (a label_run_check) is not posted yet, and the lenses do not wait for it.
    const checks = own.requiredChecks
      .filter((name) => name !== own.headCheck && name !== "fork-full-result")
      .map((name) => ({ name, state: "success" as const, completedAt: NOW - 5 * MIN }));
    expect(own.requiredChecks).toContain("fork-full-result");
    expect(step({ pull: pull({ checks }) }, { config: own }).type).toBe("lens");
  });

  it("names every required check the judge calls red, even one with no failed run listed", () => {
    const checks = [{ name: "ci-result", state: "failure" as const, completedAt: NOW - 30 * MIN }];
    expect(step({ failedRuns: [], pull: pull({ checks }) })).toEqual({
      type: "fix",
      failing: [{ name: "ci-result", url: null }],
    });
  });
});

describe("pull request steps: lenses", () => {
  it("starts round 1 of the normal lenses on a green head with no lens report", () => {
    expect(step()).toEqual({
      type: "lens",
      round: 1,
      last: false,
      weight: "normal",
      lenses: ["code"],
      pairs: [{ lens: "code", reviewer: null }],
    });
  });

  it("starts the critical lenses for a change the rules make critical", () => {
    expect(step({ changes: [["M", ".github/workflows/ci.yml"]] })).toMatchObject({
      type: "lens",
      weight: "critical",
      lenses: ["merge-path", "state"],
    });
  });

  it("starts only the lenses of this head that have not reported yet", () => {
    const changes = [["M", ".github/workflows/ci.yml"]];
    // Opus read state on this head: state still needs its second reviewer (critical).
    expect(step({ changes, posts: [report("state", HEAD)] })).toMatchObject({
      type: "lens",
      round: 1,
      lenses: ["merge-path", "state"],
      pairs: [
        { lens: "merge-path", reviewer: "opus" },
        { lens: "merge-path", reviewer: "neon" },
        { lens: "state", reviewer: "neon" },
      ],
    });
  });

  it("starts round 2, the last, on a new head after round 1's fix", () => {
    expect(
      step({ posts: [report("code", R1, "blocker: x is lost on restart\nmajor: none")] }),
    ).toEqual({
      type: "lens",
      round: 2,
      last: true,
      weight: "normal",
      lenses: ["code"],
      pairs: [{ lens: "code", reviewer: "opus" }],
    });
  });

  it("skips a pull request whose files cannot be planned, and one the rules refuse", () => {
    expect(step({ changes: "more than 100 files" }).type).toBe("skip");
    expect(step({ changes: [["X", "a"]] })).toMatchObject({ type: "skip" });
  });

  it("does not count a bot's or an outsider's report", () => {
    const bot = { ...report("code", HEAD), login: "robot" };
    const outsider = { ...report("code", HEAD), association: "NONE" };
    expect(step({ posts: [bot, outsider] })).toMatchObject({ type: "lens", round: 1 });
  });

  it("skips a head whose newest report of a lens was edited or hidden: a person reads it", () => {
    expect(step({ posts: [{ ...report("code", HEAD), edited: true }] })).toMatchObject({
      type: "skip",
    });
    expect(step({ posts: [{ ...report("code", HEAD), hidden: true }] })).toMatchObject({
      type: "skip",
    });
  });
});

describe("pull request steps: findings", () => {
  it("starts a fix round for a blocker or major on this head", () => {
    const posts = [
      report("code", HEAD, "blocker: none\nmajor: the state file is read half-written"),
    ];
    expect(step({ posts })).toEqual({
      type: "fixRound",
      round: 1,
      last: false,
      findings: [
        {
          lens: "code",
          kind: "major",
          line: "major: the state file is read half-written",
          url: "https://example.test/c/code-aaaa-opus",
          reviewer: "opus",
        },
      ],
    });
  });

  it("starts no fix round past the last round: round 2's findings are a person's call", () => {
    const posts = [report("code", R1), report("code", HEAD, "major: still lost\nblocker: none")];
    expect(step({ posts })).toMatchObject({ type: "skip" });
  });

  it("skips a report without a findings section: a person reads it", () => {
    expect(step({ posts: [report("code", HEAD, "looks fine")] })).toMatchObject({ type: "skip" });
  });
});

describe("pull request steps: the ready label", () => {
  it("labels a green, mergeable head whose lenses report no blocker or major", () => {
    expect(
      step({ posts: [report("code", HEAD, "blocker: none\nmajor: none\nminor: a typo")] }),
    ).toEqual({ type: "label", why: "lens round 1 clean on this head" });
  });

  it("waits while GitHub has not said whether a clean head merges", () => {
    expect(
      step({ pull: pull({ mergeable: "unknown" }), posts: [report("code", HEAD)] }),
    ).toMatchObject({ type: "wait" });
  });
});

describe("pull request steps: once per head", () => {
  it("keys a step by pull request, head, step and round; nothing for a skip or a wait", () => {
    expect(stepKey(7, HEAD, step())).toBe(`7@${HEAD}:lens:r1`);
    expect(stepKey(7, HEAD, { type: "rebase", why: "x", conflicting: true })).toBe(
      `7@${HEAD}:rebase`,
    );
    expect(stepKey(7, HEAD, { type: "wait", why: "x" })).toBeNull();
  });
});

// Fix round 1 (the security and merge-path lenses of round 1): each of these labelled, started or
// ignored something it must not on the first head.
const CRITICAL = [["M", ".github/workflows/ci.yml"]];
const T = (iso: string) => Date.parse(iso);

describe("pull request steps: never label an unreviewed head", () => {
  it("asks a person past the round cap instead of labelling a head no lens read", () => {
    const posts = [
      report("code", R1, "major: lost\nblocker: none"),
      report("code", R2, "major: still lost\nblocker: none"),
    ];
    const got = step({ posts });
    expect(got.type).toBe("skip");
    expect(got).toMatchObject({ why: expect.stringContaining("past the round cap") });
  });

  it("does not count a head that only merged its base as a round", () => {
    // R1's own change is HEAD's (HEAD merged main only): still round 1, so lens round 1 again.
    const changeOf = new Map([
      [R1, "change:one"],
      [HEAD, "change:one"],
    ]);
    expect(
      step({ posts: [report("code", R1, "blocker: lost\nmajor: none")], changeOf }),
    ).toMatchObject({ type: "lens", round: 1, last: false });
    // Round 2 read R2; HEAD is R2 merged with main: round 2 again, not a third (a person's) round.
    const twice = new Map([
      [R1, "change:one"],
      [R2, "change:two"],
      [HEAD, "change:two"],
    ]);
    expect(
      step({
        posts: [report("code", R1, "blocker: lost\nmajor: none"), report("code", R2)],
        changeOf: twice,
      }),
    ).toMatchObject({ type: "lens", round: 2 });
  });

  it("never starts anything for a pull request from another repository, or one not known", () => {
    expect(step({ crossRepository: true, posts: [report("code", HEAD)] })).toMatchObject({
      type: "skip",
    });
    expect(step({ crossRepository: null, posts: [report("code", HEAD)] })).toMatchObject({
      type: "skip",
    });
    expect(step({ crossRepository: true, pull: pull({ mergeable: "conflicting" }) })).toMatchObject(
      { type: "skip" },
    );
  });

  it("skips a pull request whose labels, checks or comments were not read whole", () => {
    expect(
      step({ cut: "its labels were not all read", posts: [report("code", HEAD)] }),
    ).toMatchObject({ type: "skip" });
    expect(step({ posts: "more than 100 comments" })).toMatchObject({ type: "skip" });
  });

  it("skips when the review gate is not enforced (shadow mode)", () => {
    const shadow = config();
    const given = { config: { ...shadow, review: { ...shadow.review!, mode: "shadow" as const } } };
    expect(step({ posts: [report("code", HEAD)] }, given)).toMatchObject({ type: "skip" });
  });
});

describe("pull request steps: every reviewer of a critical change", () => {
  const both = (findings: Record<string, string> = {}) =>
    ["merge-path", "state"].flatMap((lens, i) => [
      report(
        lens,
        HEAD,
        findings[`${lens}/neon`] ?? "blocker: none\nmajor: none",
        "Gemini 4 Neon",
        i,
      ),
      report(lens, HEAD, findings[`${lens}/opus`] ?? "blocker: none\nmajor: none", "opus", 10 + i),
    ]);

  it("labels a critical head only once each of its reviewers reported each lens clean", () => {
    expect(step({ changes: CRITICAL, posts: both() })).toMatchObject({ type: "label" });
  });

  it("matches a reviewer tag with a dash whole, never as the shorter tag inside it", () => {
    const tags = { critical: ["opus", "opus-2"], normal: ["opus"], light: ["opus"] };
    const posts = ["merge-path", "state"].flatMap((lens, i) => [
      report(lens, HEAD, undefined, "Claude Opus 5.5 (high)", i),
      report(lens, HEAD, undefined, "opus-2", 10 + i),
    ]);
    expect(step({ changes: CRITICAL, posts }, { reviewers: tags })).toMatchObject({
      type: "label",
    });
  });

  describe("with reviewer tags in capitals", () => {
    const tags = { critical: ["Opus", "Neon"], normal: ["Opus"], light: ["Opus"] };
    const clean = ["merge-path", "state"].flatMap((lens, i) => [
      report(lens, HEAD, undefined, "Opus", i),
      report(lens, HEAD, undefined, "Neon", 10 + i),
    ]);

    it("labels a clean critical head", () => {
      expect(step({ changes: CRITICAL, posts: clean }, { reviewers: tags })).toMatchObject({
        type: "label",
      });
    });

    it("leaves a clean critical head with the ready label to the conveyor", () => {
      expect(
        step(
          { changes: CRITICAL, posts: clean, labels: ["fork:merge-ready"] },
          { reviewers: tags },
        ),
      ).toMatchObject({ type: "wait", why: expect.stringContaining("conveyor") });
    });
  });

  it("asks the missing reviewer of a critical head instead of labelling on one reviewer", () => {
    const opusOnly = ["merge-path", "state"].map((lens) => report(lens, HEAD));
    expect(step({ changes: CRITICAL, posts: opusOnly })).toMatchObject({
      type: "lens",
      lenses: ["merge-path", "state"],
      pairs: [
        { lens: "merge-path", reviewer: "neon" },
        { lens: "state", reviewer: "neon" },
      ],
    });
  });

  it("never lets a newer clean report of one reviewer clear another's blocker", () => {
    // Neon's blocker on merge-path is older than Opus's clean merge-path report of the same head.
    const got = step({
      changes: CRITICAL,
      posts: both({ "merge-path/neon": "blocker: lost\nmajor: none" }),
    });
    expect(got).toMatchObject({
      type: "fixRound",
      findings: [{ lens: "merge-path", kind: "blocker", line: "blocker: lost", reviewer: "neon" }],
    });
    // A normal change too: reviewer A's blocker, then reviewer B's clean report of this head.
    expect(
      step({
        posts: [
          report("code", HEAD, "blocker: lost\nmajor: none", "neon", 1),
          report("code", HEAD, "blocker: none\nmajor: none", "opus", 2),
        ],
      }),
    ).toMatchObject({ type: "fixRound" });
  });

  it("asks the same reviewer again for an earlier blocker, never clears it by another's report", () => {
    const posts = [
      report("code", R1, "blocker: lost\nmajor: none", "neon"),
      report("code", HEAD, "blocker: none\nmajor: none", "opus"),
    ];
    expect(step({ posts })).toMatchObject({
      type: "lens",
      round: 2,
      pairs: [{ lens: "code", reviewer: "neon" }],
    });
  });

  it("never lets a report on an older head clear a reviewer's blocker on this head", () => {
    // A slow run of an older head posts after the same reviewer's blocker on this head.
    const posts = [
      {
        ...report("code", HEAD, "blocker: none\nmajor: none", "opus"),
        when: "2026-11-29T10:00:00Z",
      },
      {
        ...report("code", HEAD, "blocker: drops data on retry\nmajor: none", "neon"),
        when: "2026-11-29T10:01:00Z",
      },
      { ...report("code", R1, "blocker: none\nmajor: none", "neon"), when: "2026-11-29T10:05:00Z" },
    ];
    const got = step({ posts });
    expect(got.type).not.toBe("label");
    // Round 2 of 2 (R1, HEAD) with neon's blocker: a person decides.
    expect(got).toEqual({
      type: "skip",
      why: "round 2 of 2 has 1 open blocker or major: no more rounds; a person decides",
    });
    // Nor a labelled head's blocker: the ready label comes off.
    expect(step({ labels: ["fork:merge-ready"], posts })).toMatchObject({ type: "unlabel" });
    // Nor does a newer older-head blocker add a finding to a clean report on this head.
    expect(
      step({
        posts: [
          { ...report("code", HEAD), when: "2026-11-29T10:00:00Z" },
          { ...report("code", R1, "blocker: lost\nmajor: none"), when: "2026-11-29T10:05:00Z" },
        ],
      }),
    ).toMatchObject({ type: "label" });
  });

  it("skips when a held report is newer than the reviewer's report on this head", () => {
    // Its head is not read, so it may be a newer report of this head.
    const posts = [
      { ...report("code", HEAD), when: "2026-11-29T10:00:00Z" },
      {
        ...report("code", HEAD, "blocker: lost\nmajor: none"),
        when: "2026-11-29T10:05:00Z",
        edited: true,
      },
    ];
    expect(step({ posts })).toMatchObject({ type: "skip" });
    expect(
      step({ posts: [posts[1]!, { ...posts[0]!, when: "2026-11-29T10:09:00Z" }] }),
    ).toMatchObject({
      type: "label",
    });
  });

  it("asks a person for an earlier blocker by a reviewer it cannot ask", () => {
    const posts = [
      report("code", R1, "blocker: lost\nmajor: none", "someone"),
      report("code", HEAD, "blocker: none\nmajor: none", "opus"),
    ];
    expect(step({ posts })).toMatchObject({ type: "skip" });
  });
});

describe("pull request steps: every report counts", () => {
  it("skips a report the gate reads as broken (a prose first line, then a header)", () => {
    const broken: RawPost = {
      ...report("code", HEAD, "blocker: lost"),
      body: `Here is my review.\nlens: code · reviewer: opus · read at: ${HEAD}\nblocker: lost`,
    };
    expect(step({ posts: [report("code", HEAD), broken] })).toMatchObject({ type: "skip" });
  });

  it("counts a blocker of a lens the rules do not require", () => {
    const posts = [report("code", HEAD), report("security", HEAD, "blocker: leaks\nmajor: none")];
    expect(step({ posts })).toMatchObject({
      type: "fixRound",
      findings: [{ lens: "security", kind: "blocker", line: "blocker: leaks" }],
    });
  });
});

describe("pull request steps: the labels on a moved head", () => {
  const ready = ["fork:merge-ready"];

  it("takes the ready label off a head whose own change no lens read", () => {
    const changeOf = new Map([
      [R1, "change:one"],
      [HEAD, "change:two"],
    ]);
    expect(step({ labels: ready, posts: [report("code", R1)], changeOf })).toMatchObject({
      type: "unlabel",
    });
    // No own-change read at all: the head is a change of its own, the label comes off too.
    expect(step({ labels: ready, posts: [report("code", R1)] })).toMatchObject({
      type: "unlabel",
    });
  });

  it("keeps the ready label on a head that only merged its base", () => {
    const changeOf = new Map([
      [R1, "change:one"],
      [HEAD, "change:one"],
    ]);
    expect(step({ labels: ready, posts: [report("code", R1)], changeOf })).toMatchObject({
      type: "wait",
    });
  });

  it("takes the ready label off when a blocker lands on the labelled head", () => {
    const posts = [
      report("code", HEAD, "blocker: none\nmajor: none", "opus", 1),
      report("code", HEAD, "blocker: lost\nmajor: none", "neon", 2),
    ];
    expect(step({ labels: ready, posts })).toMatchObject({ type: "unlabel" });
  });

  it("keeps a person's label past the cap only with an override for this exact head", () => {
    const posts = [
      report("code", R1, "major: lost\nblocker: none"),
      report("code", R2, "major: still lost\nblocker: none"),
    ];
    const override = (sha: string, more: Partial<RawPost> = {}): RawPost => ({
      ...report("code", HEAD),
      body: `override for head ${sha}: merged by hand`,
      ...more,
    });
    // A head older than the label by its (committer-set) date keeps nothing.
    const labelledAt = new Map([["fork:merge-ready", T("2026-11-29T12:00:00Z")]]);
    expect(
      step({ labels: ready, posts, labelledAt, headCommittedAt: T("2026-11-29T11:00:00Z") }),
    ).toMatchObject({ type: "unlabel" });
    expect(step({ labels: ready, posts: [...posts, override(HEAD)] })).toMatchObject({
      type: "skip",
    });
    // An override of another head (the one the person labelled), an edited or an outsider's one: off.
    for (const other of [
      override(R2),
      override(HEAD, { edited: true }),
      override(HEAD, { association: "CONTRIBUTOR" }),
    ]) {
      expect(step({ labels: ready, posts: [...posts, other] })).toMatchObject({ type: "unlabel" });
    }
  });

  it("takes the blocked label off once a newer head merges, so a blocked PR does not loop", () => {
    const labels = ["fork:merge-blocked"];
    const labelledAt = new Map([["fork:merge-blocked", T("2026-11-29T12:00:00Z")]]);
    expect(step({ labels, labelledAt, headCommittedAt: T("2026-11-29T13:00:00Z") })).toMatchObject({
      type: "unblock",
    });
    // The same head as when it was blocked, or a conflict: a rebase.
    expect(step({ labels, labelledAt, headCommittedAt: T("2026-11-29T11:00:00Z") })).toMatchObject({
      type: "rebase",
    });
    expect(
      step({
        labels,
        labelledAt,
        headCommittedAt: T("2026-11-29T13:00:00Z"),
        pull: pull({ mergeable: "conflicting" }),
      }),
    ).toMatchObject({ type: "rebase", conflicting: true });
  });
});
