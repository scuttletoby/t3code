/**
 * Fork (issue 862, fix 2): each open pull request's next step, from its state, so the slot filler
 * starts it without a person: a lens round, a fix writer, a fix round, the ready label, a rebase.
 * Pure. Green and red are the armed sweep's own judge (judgePull); the lenses, rounds and findings
 * are the review gate's ports (reviewRules). The rules: docs/fork/README.md, `/api/fork/pr-steps`.
 */
import { lensEntries } from "../reviewRules/lensComment.ts";
import {
  ciChecksOf,
  lensPosts,
  type QueueConfig,
  type RawPost,
} from "../reviewRules/lensStartRun.ts";
import { readFindings, type FindingKind } from "../reviewRules/findings.ts";
import { ReviewPlanError, planReview, type ReviewWeight } from "../reviewRules/plan.ts";
import { judgeRounds, requiredLenses } from "../reviewRules/rounds.ts";
import { judgePull, latestChecks, type ArmedCheck, type ArmedPull } from "./armedJudge.ts";

/** A failed check run: its name and the page of its job (the filler reads the job's log from it). */
export interface FailedRun {
  readonly name: string;
  readonly url: string | null;
}

/** One open pull request as the steps read it: the armed sweep's pull and what the steps add. */
export interface StepPull {
  readonly pull: ArmedPull;
  readonly draft: boolean;
  readonly labels: ReadonlyArray<string>;
  /** Failed check runs at the head, any name (the required check is often only their sum). */
  readonly failedRuns: ReadonlyArray<FailedRun>;
  /** Comments then reviews, in the gate's order; null: not read (only a green head's are). */
  readonly posts: ReadonlyArray<RawPost> | null;
  /** `[status, path]` as planReview reads them; text: why they were not (all) read; null: not read. */
  readonly changes: ReadonlyArray<ReadonlyArray<string>> | string | null;
}

export interface StepLabels {
  /** The conveyor merges a pull request with it. */
  readonly ready: string;
  /** Someone (the conveyor) said it cannot merge as it is: a rebase. */
  readonly blocked: string;
  /** Never touched while it has one of these. */
  readonly skip: ReadonlyArray<string>;
}

export const DEFAULT_LABELS: StepLabels = {
  ready: "fork:merge-ready",
  blocked: "fork:merge-blocked",
  skip: ["do-not-touch"],
};

export interface Finding {
  readonly lens: string;
  readonly kind: FindingKind;
  readonly line: string;
  readonly url: string | null;
}

export type Step =
  /** Nothing to start, and nothing will be until a person acts (or it is not ours). */
  | { readonly type: "skip"; readonly why: string }
  /** Nothing to start yet: CI runs, a re-run's grace, GitHub has not said whether it merges. */
  | { readonly type: "wait"; readonly why: string }
  | {
      readonly type: "lens";
      readonly round: number;
      /** This round is the last the rules allow (rounds.max). */
      readonly last: boolean;
      readonly weight: ReviewWeight;
      /** The lens names to start, in the rules' order. */
      readonly lenses: ReadonlyArray<string>;
    }
  | { readonly type: "fix"; readonly failing: ReadonlyArray<FailedRun> }
  | {
      readonly type: "fixRound";
      readonly round: number;
      readonly last: boolean;
      readonly findings: ReadonlyArray<Finding>;
    }
  | { readonly type: "label"; readonly why: string }
  | { readonly type: "rebase"; readonly why: string };

export interface StepRules {
  /** The repo's queue config at its default branch; null: none, or one the gate refuses. */
  readonly config: QueueConfig | null;
  /** Why `config` is null, for the skip. */
  readonly configProblem: string;
  /** The config file, repo-relative (planReview protects it). */
  readonly configPath: string;
  readonly labels: StepLabels;
  readonly rerunGraceMinutes: number;
}

const skip = (why: string): Step => ({ type: "skip", why });
const wait = (why: string): Step => ({ type: "wait", why });

/** The required CI checks of this head: their newest runs, and a pending one for each not there yet. */
function ciChecks(pull: ArmedPull, names: ReadonlyArray<string>): ReadonlyArray<ArmedCheck> {
  const latest = latestChecks(pull.checks).filter((check) => names.includes(check.name));
  const seen = new Set(latest.map((check) => check.name));
  return [
    ...latest,
    ...names
      .filter((name) => !seen.has(name))
      .map((name): ArmedCheck => ({ name, state: "pending", completedAt: null })),
  ];
}

/**
 * Everything decided before the lenses: null when the head is green and the lenses decide.
 * In order: closed, draft, a skip label, the ready label, a conflict or the blocked label, then CI.
 */
export function judgeState(
  input: Omit<StepPull, "posts" | "changes">,
  rules: StepRules,
  nowMs: number,
): Step | null {
  const { pull, labels } = input;
  if (pull.state !== "open") return skip(pull.state);
  if (input.draft) return skip("draft");
  const skipped = rules.labels.skip.find((label) => labels.includes(label));
  if (skipped !== undefined) return skip(`labelled ${skipped}`);
  const blocked = labels.includes(rules.labels.blocked);
  if (labels.includes(rules.labels.ready) && !blocked) {
    return wait(`labelled ${rules.labels.ready}: the conveyor has it`);
  }
  if (blocked) return { type: "rebase", why: `labelled ${rules.labels.blocked}` };
  if (pull.mergeable === "conflicting") return { type: "rebase", why: "conflicts with its base" };
  if (rules.config === null) return skip(`no queue config: ${rules.configProblem}`);
  const judged = judgePull({
    pull: { ...pull, armed: true, checks: ciChecks(pull, ciChecksOf(rules.config)) },
    previous: undefined,
    nowMs,
    // No previous sweep: a head is never stalled here, only waiting, red or green.
    settings: { stallMinutes: Number.MAX_SAFE_INTEGER, rerunGraceMinutes: rules.rerunGraceMinutes },
  });
  const { verdict } = judged;
  if (verdict.type === "green") return null;
  if (verdict.type === "wake" && verdict.reason === "red") {
    return { type: "fix", failing: input.failedRuns };
  }
  if (verdict.type === "waiting") return wait(verdict.detail);
  return wait(verdict.type === "wake" ? verdict.detail : verdict.type);
}

/** The step of one pull request. A head the rules cannot read is a skip that says why (a person looks). */
export function judgeStep(input: StepPull, rules: StepRules, nowMs: number): Step {
  const before = judgeState(input, rules, nowMs);
  if (before !== null) return before;
  const config = rules.config!;
  const review = config.review;
  if (review === null) return skip("the queue config has no review block");
  if (input.changes === null) return skip("its files were not read");
  if (typeof input.changes === "string") {
    return skip(`its lenses cannot be planned (${input.changes}): a person picks them`);
  }
  if (input.posts === null) return skip("its comments were not read");
  try {
    return judgeLenses(input, rules, input.changes, input.posts);
  } catch (error) {
    if (error instanceof ReviewPlanError)
      return skip(`the review rules refuse it: ${error.reason}`);
    return skip(`its lens comments cannot be read: ${String(error).slice(0, 200)}`);
  }
}

function judgeLenses(
  input: StepPull,
  rules: StepRules,
  changes: ReadonlyArray<ReadonlyArray<string>>,
  raw: ReadonlyArray<RawPost>,
): Step {
  const config = rules.config!;
  const review = config.review!;
  const head = input.pull.head.toLowerCase();
  const plan = planReview(review, changes, rules.configPath);
  const posts = lensPosts(raw, config);
  const { history, entries } = lensEntries(posts, config.overridePrefix);
  const onHead = history.some(([, sha]) => sha?.toLowerCase() === head);
  // The round this head is (or would be once its lenses report): what the gate will count.
  const rounds = judgeRounds(
    review,
    onHead ? history : [...history, ["autostep", head]],
    {},
    false,
    undefined,
    config.overridePrefix,
  );
  const required = requiredLenses(review, plan, rounds);
  const max = review.rounds.max;
  const reported = [...required].filter(([key]) => entries.get(key)?.sha?.toLowerCase() === head);
  const missing = [...required].filter(([key]) => !reported.some(([done]) => done === key));
  const lens = (lenses: ReadonlyArray<string>): Step => ({
    type: "lens",
    round: rounds.round,
    last: rounds.round >= max,
    weight: plan.weight,
    lenses,
  });
  const ready = (why: string): Step =>
    input.pull.mergeable === "mergeable"
      ? { type: "label", why }
      : wait(`${why}, but GitHub has not said it merges yet`);

  if (missing.length > 0) {
    // Some lenses of this head reported: only the missing ones start (the round is the same).
    if (reported.length > 0) return lens(missing.map(([, name]) => name));
    // A head after the last round's fix: green is enough (no third round).
    if (rounds.round > max) return ready(`green after round ${max}'s fix`);
    return lens(missing.map(([, name]) => name));
  }

  const findings: Finding[] = [];
  for (const [key, name] of required) {
    const entry = entries.get(key)!;
    const [said, section] = readFindings(entry.body);
    if (said.length === 0 && !section) {
      return skip(`lens ${name}'s report on this head has no findings section: a person reads it`);
    }
    const url = postUrl(raw, entry.body);
    for (const [kind, line] of said) findings.push({ lens: name, kind, line, url });
  }
  if (findings.length > 0) {
    return { type: "fixRound", round: rounds.round, last: rounds.round >= max, findings };
  }
  return ready(`lens round ${rounds.round} clean on this head`);
}

/** The url of the post with this body (the newest such), for the fix writer to read. */
function postUrl(raw: ReadonlyArray<RawPost>, body: string): string | null {
  for (let index = raw.length - 1; index >= 0; index -= 1) {
    if (raw[index]!.body === body) return raw[index]!.url;
  }
  return null;
}

/** The once-per key of a step: one start per pull request, head, step and round. */
export function stepKey(number: number, head: string, step: Step): string | null {
  switch (step.type) {
    case "skip":
    case "wait":
      return null;
    case "lens":
    case "fixRound":
      return `${number}@${head}:${step.type}:r${step.round}`;
    default:
      return `${number}@${head}:${step.type}`;
  }
}
