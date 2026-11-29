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
  ...overrides,
});

const report = (lens: string, sha: string, findings = "blocker: none\nmajor: none"): RawPost => ({
  body: `lens: ${lens} · reviewer: x · read at: ${sha}\n${findings}`,
  when: `2026-11-2${sha === HEAD ? 9 : sha === R2 ? 8 : 7}T10:00:00Z`,
  url: `https://example.test/c/${lens}-${sha.slice(0, 4)}`,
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

  it("leaves a ready pull request to the conveyor", () => {
    expect(step({ labels: ["fork:merge-ready"] }).type).toBe("wait");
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
    });
  });

  it("rebases a pull request the conveyor labelled blocked, also while it is labelled ready", () => {
    expect(step({ labels: ["fork:merge-ready", "fork:merge-blocked"] })).toEqual({
      type: "rebase",
      why: "labelled fork:merge-blocked",
    });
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
    expect(red(13)).toEqual({ type: "fix", failing: failedRuns });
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
    });
  });

  it("starts the critical lenses for a change the rules make critical", () => {
    expect(step({ changes: [["M", ".github/workflows/ci.yml"]] })).toMatchObject({
      type: "lens",
      weight: "critical",
      lenses: ["merge-path", "state", "code"],
    });
  });

  it("starts only the lenses of this head that have not reported yet", () => {
    const changes = [["M", ".github/workflows/ci.yml"]];
    expect(step({ changes, posts: [report("state", HEAD)] })).toMatchObject({
      type: "lens",
      round: 1,
      lenses: ["merge-path", "code"],
    });
  });

  it("starts round 2, the last, on a new head after round 1's fix", () => {
    expect(
      step({ posts: [report("code", R1, "blocker: x is lost on restart\nmajor: none")] }),
    ).toEqual({ type: "lens", round: 2, last: true, weight: "normal", lenses: ["code"] });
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

  it("starts the lens again when its report on this head was edited", () => {
    expect(step({ posts: [{ ...report("code", HEAD), edited: true }] })).toMatchObject({
      type: "lens",
      lenses: ["code"],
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
          line: "the state file is read half-written",
          url: "https://example.test/c/code-aaaa",
        },
      ],
    });
  });

  it("marks the fix round of round 2 as the last", () => {
    const posts = [report("code", R1), report("code", HEAD, "major: still lost\nblocker: none")];
    expect(step({ posts })).toMatchObject({ type: "fixRound", round: 2, last: true });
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

  it("labels a green head after round 2's fix without a third round", () => {
    const posts = [
      report("code", R1, "major: lost\nblocker: none"),
      report("code", R2, "major: still lost\nblocker: none"),
    ];
    expect(step({ posts })).toEqual({ type: "label", why: "green after round 2's fix" });
  });
});

describe("pull request steps: once per head", () => {
  it("keys a step by pull request, head, step and round; nothing for a skip or a wait", () => {
    expect(stepKey(7, HEAD, step())).toBe(`7@${HEAD}:lens:r1`);
    expect(stepKey(7, HEAD, { type: "rebase", why: "x" })).toBe(`7@${HEAD}:rebase`);
    expect(stepKey(7, HEAD, { type: "wait", why: "x" })).toBeNull();
  });
});
