/**
 * Fork (issue 862, fix 2): each open pull request's next step from its state (pure; the gate's
 * ports judge lenses, rounds and findings). Anything unknown, cut short or unreadable is a skip or
 * a wait that says why, never the ready label. Rules: docs/fork/README.md, `/api/fork/pr-steps`.
 */
import { NO_HEADER, lensEntries, olderThan, type LensEntry } from "../reviewRules/lensComment.ts";
import { trustedOverride } from "../reviewRules/lensStart.ts";
import {
  ciChecksOf,
  lensPosts,
  type QueueConfig,
  type RawPost,
} from "../reviewRules/lensStartRun.ts";
import { readFindings, type FindingKind } from "../reviewRules/findings.ts";
import { ReviewPlanError, planReview, type ReviewWeight } from "../reviewRules/plan.ts";
import { judgeRounds, requiredLenses } from "../reviewRules/rounds.ts";
import {
  BLOCKED_LABEL,
  judgePull,
  latestChecks,
  type ArmedCheck,
  type ArmedPull,
} from "./armedJudge.ts";
import { DEFAULT_PULL_REQUEST_SKIP_LABELS } from "@t3tools/contracts/settings";
import * as Schema from "effect/Schema";

const isPlanError = Schema.is(ReviewPlanError);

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
  /** GitHub's isCrossRepository; null: not read. Only false is ours. */
  readonly crossRepository: boolean | null;
  /** Why the list read of this pull request is not whole (labels or checks cut at a page); null: whole. */
  readonly cut: string | null;
  /**
   * The head commit's committedDate (ms); null: not read. Set by whoever commits, so it only ever
   * takes the blocked label off (then CI and lenses judge the head), never keeps the ready one.
   */
  readonly headCommittedAt: number | null;
  /** When each label was last added (ms), from the timeline; a label not in it: unknown. */
  readonly labelledAt: ReadonlyMap<string, number>;
  /** Failed check runs at the head, any name (the required check is often only their sum). */
  readonly failedRuns: ReadonlyArray<FailedRun>;
  /**
   * Comments, reviews, then inline review comments, in the gate's order; text: why they were not
   * all read; null: not read (only a green or labelled head's are).
   */
  readonly posts: ReadonlyArray<RawPost> | string | null;
  /** `[status, path]` as planReview reads them; text: why they were not (all) read; null: not read. */
  readonly changes: ReadonlyArray<ReadonlyArray<string>> | string | null;
  /**
   * What the pull request itself changes at each read commit (lower-case full sha to a key), so a
   * head that only merges its base is no new round. A sha not in it: a change of its own.
   */
  readonly changeOf?: ReadonlyMap<string, string>;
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
  blocked: BLOCKED_LABEL,
  skip: [...DEFAULT_PULL_REQUEST_SKIP_LABELS],
};

/**
 * The reviewers (lens report `reviewer:` field, matched by tag) a weight needs. A critical change
 * needs a clean report of every lens from each of its reviewers on the head; a normal or light one
 * needs one report of each lens, from any reviewer. Every tag here is a known reviewer: an earlier
 * finding of one is asked again of that reviewer. Tags are compared in lower case (lowerTags).
 */
export interface StepReviewers {
  readonly critical: ReadonlyArray<string>;
  readonly normal: ReadonlyArray<string>;
  readonly light: ReadonlyArray<string>;
}

export const DEFAULT_REVIEWERS: StepReviewers = {
  critical: ["opus", "neon"],
  normal: ["opus"],
  light: ["opus"],
};

/** The reviewers with every tag in lower case: the one form reports are matched, asked and keyed by. */
export function lowerTags(reviewers: StepReviewers): StepReviewers {
  const lower = (tags: ReadonlyArray<string>) => tags.map((tag) => tag.toLowerCase());
  return {
    critical: lower(reviewers.critical),
    normal: lower(reviewers.normal),
    light: lower(reviewers.light),
  };
}

export interface Finding {
  readonly lens: string;
  readonly kind: FindingKind;
  readonly line: string;
  readonly url: string | null;
  /** The reviewer tag of the report, or null when it names no known one. */
  readonly reviewer: string | null;
}

/** One lens report to start: a lens and the reviewer (tag) it is asked of; null: any of the weight's. */
export interface LensPair {
  readonly lens: string;
  readonly reviewer: string | null;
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
      /** Each report this head still needs: a lens and who is asked. */
      readonly pairs: ReadonlyArray<LensPair>;
    }
  | { readonly type: "fix"; readonly failing: ReadonlyArray<FailedRun> }
  | {
      readonly type: "fixRound";
      readonly round: number;
      readonly last: boolean;
      readonly findings: ReadonlyArray<Finding>;
    }
  | { readonly type: "label"; readonly why: string }
  /** Take the ready label off: the head it is on has no clean round. */
  | { readonly type: "unlabel"; readonly why: string }
  /** Take the blocked label off: a newer head merges, so it goes on to CI and lenses. */
  | { readonly type: "unblock"; readonly why: string }
  | { readonly type: "rebase"; readonly why: string; readonly conflicting: boolean };

export interface StepRules {
  /** The repo's queue config at its default branch; null: none, or one the gate refuses. */
  readonly config: QueueConfig | null;
  /** Why `config` is null, for the skip. */
  readonly configProblem: string;
  /** The config file, repo-relative (planReview protects it). */
  readonly configPath: string;
  readonly labels: StepLabels;
  readonly rerunGraceMinutes: number;
  readonly reviewers?: StepReviewers;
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

type Listed = Omit<StepPull, "posts" | "changes" | "changeOf">;

/** The pull request carries the ready label (and not the blocked one): its lenses are read again. */
const labelledReady = (input: Listed, rules: StepRules) =>
  input.labels.includes(rules.labels.ready) && !input.labels.includes(rules.labels.blocked);

/**
 * Everything decided before the lenses: null when the lenses decide (a green head, or one with
 * the ready label). In order: closed, not ours, cut reads, draft, a skip label, both the ready and
 * the blocked label (blocked wins: the ready one comes off), the blocked label or a conflict, the
 * ready label, then CI.
 */
export function judgeState(input: Listed, rules: StepRules, nowMs: number): Step | null {
  const { pull, labels } = input;
  if (pull.state !== "open") return skip(pull.state);
  if (input.crossRepository !== false) {
    return skip(
      input.crossRepository === true
        ? "its head is in another repository: never ours to start"
        : "GitHub did not say whether its head is in this repository",
    );
  }
  if (input.cut !== null) return skip(`its state was not read whole (${input.cut})`);
  if (input.draft) return skip("draft");
  const skipped = rules.labels.skip.find((label) => labels.includes(label));
  if (skipped !== undefined) return skip(`labelled ${skipped}`);
  const blocked = labels.includes(rules.labels.blocked);
  if (blocked && labels.includes(rules.labels.ready)) {
    // The conveyor merges any green head with the ready label and ignores the blocked one.
    return {
      type: "unlabel",
      why: `labelled ${rules.labels.ready} and ${rules.labels.blocked}: blocked wins`,
    };
  }
  if (blocked) {
    const at = input.labelledAt.get(rules.labels.blocked);
    if (
      pull.mergeable === "mergeable" &&
      at !== undefined &&
      input.headCommittedAt !== null &&
      input.headCommittedAt > at
    ) {
      return { type: "unblock", why: `its head is newer than ${rules.labels.blocked} and merges` };
    }
    return {
      type: "rebase",
      why: `labelled ${rules.labels.blocked}`,
      conflicting: pull.mergeable === "conflicting",
    };
  }
  if (labelledReady(input, rules)) return null;
  if (pull.mergeable === "conflicting") {
    return { type: "rebase", why: "conflicts with its base", conflicting: true };
  }
  if (rules.config === null) return skip(`no queue config: ${rules.configProblem}`);
  // No check required but the gate's own: no CI to wait for, so the lenses decide (as lens_start).
  if (ciChecksOf(rules.config).length === 0) return null;
  const judged = judgePull({
    // CI alone: the labels were judged above.
    pull: { ...pull, armed: true, labels: [], checks: ciChecks(pull, ciChecksOf(rules.config)) },
    previous: undefined,
    pushes: [],
    nowMs,
    // No previous sweep: a head is never stalled here, only waiting, red or green.
    settings: {
      stallMinutes: Number.MAX_SAFE_INTEGER,
      rerunGraceMinutes: rules.rerunGraceMinutes,
      aggregateChecks: [], // only names checks in a wake's text, which a step does not use
    },
  });
  const { verdict } = judged;
  if (verdict.type === "green") return null;
  if (verdict.type === "wake" && verdict.reason === "red") {
    // The failed runs (any name: their pages), and every required check the judge called red that
    // is not among them (a status context, a stale run), so the fix writer is never given none.
    const red = latestChecks(ciChecks(pull, ciChecksOf(rules.config)))
      .filter((check) => check.state === "failure")
      .filter((check) => !input.failedRuns.some((run) => run.name === check.name))
      .map((check): FailedRun => ({ name: check.name, url: null }));
    return { type: "fix", failing: [...input.failedRuns, ...red] };
  }
  if (verdict.type === "waiting") return wait(verdict.detail);
  return wait(verdict.type === "wake" ? verdict.detail : verdict.type);
}

/** The step of one pull request. A head the rules cannot read is a skip that says why (a person looks). */
export function judgeStep(input: StepPull, rules: StepRules, nowMs: number): Step {
  const before = judgeState(input, rules, nowMs);
  if (before !== null) return before;
  const labelled = labelledReady(input, rules);
  const config = rules.config;
  const unread = (why: string) =>
    skip(labelled ? `labelled ${rules.labels.ready}, but ${why}: left as it is` : why);
  if (config === null) return unread(`no queue config: ${rules.configProblem}`);
  const review = config.review;
  if (review === null) return unread("the queue config has no review block");
  if (review.mode !== "enforce") {
    return unread(`the review gate is not enforced (mode ${review.mode ?? "unset"})`);
  }
  if (input.changes === null) return unread("its files were not read");
  if (typeof input.changes === "string") {
    return unread(`its lenses cannot be planned (${input.changes}): a person picks them`);
  }
  if (input.posts === null) return unread("its comments were not read");
  if (typeof input.posts === "string") {
    return unread(`its comments were not all read (${input.posts})`);
  }
  try {
    if (!labelled) return judgeLenses(input, rules, input.changes, input.posts, sameHead(input));
    return judgeLabelled(input, rules, input.changes, input.posts);
  } catch (error) {
    if (isPlanError(error)) {
      return unread(`the review rules refuse it: ${error.reason}`);
    }
    return unread(`its lens comments cannot be read: ${String(error).slice(0, 200)}`);
  }
}

const sameHead = (input: StepPull): ReadonlySet<string> => new Set([input.pull.head.toLowerCase()]);

/** The head, and every read commit with the same own change (the head merged with its base only). */
function sameChange(input: StepPull): ReadonlySet<string> {
  const head = input.pull.head.toLowerCase();
  const key = input.changeOf?.get(head);
  const out = new Set([head]);
  if (key === undefined) return out;
  for (const [sha, change] of input.changeOf ?? []) if (change === key) out.add(sha);
  return out;
}

/**
 * A pull request with the ready label: it keeps it while this head (or a commit with the same own
 * change: a merge of its base) has a clean round; else the label comes off. Past the round cap a
 * person decides: their label stays only while a valid override comment names this exact head
 * (full sha), so no later commit, whatever its date, keeps it.
 */
function judgeLabelled(
  input: StepPull,
  rules: StepRules,
  changes: ReadonlyArray<ReadonlyArray<string>>,
  raw: ReadonlyArray<RawPost>,
): Step {
  const ready = rules.labels.ready;
  const judged = judgeLenses(input, rules, changes, raw, sameChange(input));
  if (judged.type === "label" || (judged.type === "wait" && judged.why.startsWith("lens round"))) {
    return wait(`labelled ${ready}: the conveyor has it`);
  }
  const head = input.pull.head.toLowerCase();
  if (
    judged.type === "skip" &&
    judged.why.startsWith(OVER_CAP) &&
    lensPosts(raw, rules.config!).some((post) => trustedOverride(post) && post.override === head)
  ) {
    return skip(
      `labelled ${ready} past the round cap with an override for this head: a person's call`,
    );
  }
  const said =
    judged.type === "lens"
      ? `lens ${judged.pairs.map(pairText).join(", ")} has no report on this head`
      : judged.type === "fixRound"
        ? `this head has ${judged.findings.length} open blocker or major`
        : "why" in judged
          ? judged.why
          : judged.type;
  return { type: "unlabel", why: `labelled ${ready}, but ${said.slice(0, 300)}` };
}

const pairText = (pair: LensPair) =>
  pair.reviewer === null ? pair.lens : `${pair.lens} (${pair.reviewer})`;

const OVER_CAP = "past the round cap";

const REVIEWER_RE = /\breviewer\s*:\s*([^\n]*?)\s*(?:[·—,]|\bread[\s-]*at\b|$)/iu;

const wordsOf = (text: string) =>
  text
    .toLowerCase()
    .split(/[^\p{L}\p{N}]+/u)
    .filter(Boolean);

/**
 * The reviewer a lens report names: a known tag (lower case, one only), else `?` and its words (no tag). A tag
 * is matched whole, as its words in a row (`opus-2` is `opus` then `2`), and a longer tag's match
 * hides a shorter one inside it (`opus-2` is never also `opus`).
 */
function reviewerOf(body: string, tags: ReadonlyArray<string>): string {
  const first = body.split(/\r\n|\r|\n/u).find((line) => line.trim() !== "") ?? "";
  const words = wordsOf(REVIEWER_RE.exec(first)?.[1] ?? "");
  const matches: Array<{ readonly tag: string; readonly from: number; readonly to: number }> = [];
  for (const tag of tags) {
    const run = wordsOf(tag);
    if (run.length === 0) continue;
    for (let from = 0; from + run.length <= words.length; from += 1) {
      if (run.every((word, index) => words[from + index] === word)) {
        matches.push({ tag, from, to: from + run.length });
      }
    }
  }
  const whole = matches.filter(
    (match) =>
      !matches.some(
        (other) =>
          other.to - other.from > match.to - match.from &&
          other.from <= match.from &&
          other.to >= match.to,
      ),
  );
  const hits = [...new Set(whole.map((match) => match.tag))];
  return hits.length === 1 ? hits[0]! : `?${words.join(" ")}`;
}

interface Report extends LensEntry {
  readonly key: string;
  readonly reviewer: string;
}

function judgeLenses(
  input: StepPull,
  rules: StepRules,
  changes: ReadonlyArray<ReadonlyArray<string>>,
  raw: ReadonlyArray<RawPost>,
  accept: ReadonlySet<string>,
): Step {
  const config = rules.config!;
  const review = config.review!;
  const reviewers = lowerTags(rules.reviewers ?? DEFAULT_REVIEWERS);
  const known = [...new Set([...reviewers.critical, ...reviewers.normal, ...reviewers.light])];
  const head = input.pull.head.toLowerCase();
  const onHead = (sha: string | null) => sha !== null && accept.has(sha.toLowerCase());
  const plan = planReview(review, changes, rules.configPath);
  const posts = lensPosts(raw, config);
  const { history, entries, headers } = lensEntries(posts, config.overridePrefix);
  // A post the gate reads as a broken report (a prose first line, then a header): a person reads it.
  const broken = [...entries.keys()].find((key) => key.startsWith(NO_HEADER));
  if (broken !== undefined) return skip(`a report the gate cannot read: ${broken.slice(0, 240)}`);
  const changeOf = (sha: string) => input.changeOf?.get(sha) ?? sha;
  const counted = history.some(([, sha]) => onHead(sha));
  // The round this head is (or would be once its lenses report): what the gate will count.
  const rounds = judgeRounds(
    review,
    counted ? history : [...history, ["autostep", head]],
    {},
    false,
    changeOf,
    config.overridePrefix,
  );
  const max = review.rounds.max;
  if (rounds.overCap) {
    return skip(`${OVER_CAP} (round ${rounds.round} of ${max}): a person decides`);
  }
  const required = requiredLenses(review, plan, rounds);
  // Each (lens, reviewer)'s newest report on this head, and its newest on any other head: one
  // reviewer's report never stands for another's, and a report on another head (even a newer one,
  // a slow run of an older head) never clears or adds a finding for this head. A held report
  // (edited, hidden: its head unread) may be on this head, so it stands when newer than the one judged.
  const newestOn = new Map<string, Report>();
  const newestOff = new Map<string, Report>();
  const newestHeld = new Map<string, Report>();
  for (const header of headers) {
    const reviewer = reviewerOf(header.body, known);
    const id = `${header.key}\u0000${reviewer}`;
    const into = header.why !== null ? newestHeld : onHead(header.sha) ? newestOn : newestOff;
    const was = into.get(id);
    if (was === undefined || !olderThan(header.at, was.at)) into.set(id, { ...header, reviewer });
  }
  const ids = new Set([...newestOn.keys(), ...newestOff.keys(), ...newestHeld.keys()]);
  // A pair with a report on this head is judged by it; one without, by its newest elsewhere.
  const reports = [...ids].map((id) => {
    const judged = newestOn.get(id) ?? newestOff.get(id);
    const held = newestHeld.get(id);
    return held !== undefined && (judged === undefined || !olderThan(held.at, judged.at))
      ? held
      : judged!;
  });
  const onReports = reports.filter((report) => onHead(report.sha));
  const held = reports.find((report) => report.why !== null);
  if (held !== undefined) {
    return skip(
      `lens ${header(held)}'s newest report reads nothing (${held.why}): a person reads it`,
    );
  }
  const pairs: LensPair[] = [];
  const ask = (pair: LensPair) => {
    if (!pairs.some((had) => had.lens === pair.lens && had.reviewer === pair.reviewer)) {
      pairs.push(pair);
    }
  };
  for (const [key, name] of required) {
    if (plan.weight === "critical") {
      for (const tag of reviewers.critical) {
        if (!newestOn.has(`${key}\u0000${tag}`)) ask({ lens: name, reviewer: tag });
      }
    } else if (!onReports.some((report) => report.key === key)) {
      ask({ lens: name, reviewer: null });
    }
  }
  const findings: Finding[] = [];
  for (const report of reports) {
    const [said, section] = readFindings(report.body);
    const tag = report.reviewer.startsWith("?") ? null : report.reviewer;
    if (onHead(report.sha)) {
      if (said.length === 0 && !section) {
        return skip(
          `lens ${header(report)}'s report on this head has no findings section: a person reads it`,
        );
      }
      const url = postUrl(raw, report.body);
      for (const [kind, line] of said) {
        findings.push({ lens: report.name!, kind, line, url, reviewer: tag });
      }
    } else if (said.length > 0) {
      // An earlier blocker stands until the same reviewer reports this head of that lens.
      if (tag === null) {
        return skip(
          `lens ${header(report)} reported a ${said[0]![0]} on an earlier head, and its reviewer is ` +
            "no known one to ask again: a person reads it",
        );
      }
      ask({ lens: report.name!, reviewer: tag });
    }
  }
  const lens = (asked: ReadonlyArray<LensPair>): Step => {
    // A report asked of a named reviewer also stands for "any reviewer" of that lens.
    const kept = asked.filter(
      (pair) =>
        pair.reviewer !== null ||
        !asked.some((other) => other.lens === pair.lens && other.reviewer !== null),
    );
    return {
      type: "lens",
      round: rounds.round,
      last: rounds.round >= max,
      weight: plan.weight,
      lenses: [...new Set(kept.map((pair) => pair.lens))],
      pairs: kept,
    };
  };
  if (pairs.length > 0) return lens(pairs);
  if (findings.length > 0) {
    if (rounds.round >= max) {
      return skip(
        `round ${rounds.round} of ${max} has ${findings.length} open blocker or major: no more rounds; ` +
          "a person decides",
      );
    }
    return { type: "fixRound", round: rounds.round, last: false, findings };
  }
  const why = `lens round ${rounds.round} clean on this head`;
  return input.pull.mergeable === "mergeable"
    ? { type: "label", why }
    : wait(`${why}, but GitHub has not said it merges yet`);
}

const header = (report: Report) =>
  report.reviewer.startsWith("?")
    ? `${report.name} (reviewer ${report.reviewer.slice(1) || "unnamed"})`
    : `${report.name} (${report.reviewer})`;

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
