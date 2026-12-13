/**
 * Fork: `lens_arm` as pure logic (review rules T5, part 1): arm a head only if the gate would pass it after T3's own
 * override, which is never a person's. Any report of this head whose `nit-only:` line is not a bare `yes` refuses,
 * cited or not; a cited quick check must be the newest, of this head, with no blocker or major.
 */
import {
  type EffectiveReviewRules,
  REVIEW_SECOND_LENS,
  reviewSecondRunner,
} from "@t3tools/contracts";
import * as Schema from "effect/Schema";

import { fold, readFindings, type FindingKind } from "./findings.ts";
import {
  EDITED,
  HIDDEN,
  NO_HEADER,
  fenceStep,
  lensEntries,
  lensHeader,
  lensKey,
  namesALens,
  normLine,
  olderThan,
  type PostAt,
} from "./lensComment.ts";
import {
  FALLBACK_REVIEW,
  gateReads,
  gateReadsPass,
  isOverride,
  isPersonsOverride,
  sameLogin,
  trustedOverride,
  type LensStartBase,
  type LensStartPost,
  type LensStartPullRequest,
} from "./lensStart.ts";
import { ReviewPlanError, planReview, type ReviewBlock, type ReviewPlan } from "./plan.ts";
import { reviewBlockProblems } from "./reviewConfig.ts";
import { PyTextError, splitlines, strip } from "./pyText.ts";
import {
  CLEARED,
  LOOSE,
  NOT_JUDGED,
  REPORT,
  UNREAD,
  judgeRounds,
  requiredLenses,
  unjudgedProblems,
  type EntryHow,
  type Rounds,
} from "./rounds.ts";

const isPlanError = Schema.is(ReviewPlanError);
const isPyTextError = Schema.is(PyTextError);

const SHA = /^[0-9a-f]{40}$/u;
/** A GitHub login, as review_config.LOGIN_RE reads one. */
const LOGIN = /^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$/u;
const REPO = /^[A-Za-z0-9][A-Za-z0-9-]*\/[A-Za-z0-9._-]+$/u;
/** The longest `why` an override may carry. */
export const LENS_ARM_WHY_MAX = 500;
/** The lens key of a quick check (fork-kit/review COMMENTS.md). */
const QUICK_CHECK = "quickcheck";
/** A comment a `why` cites: the anchor of a GitHub comment, review or inline comment URL. */
const CITED_RE = /#(issuecomment-\d+|pullrequestreview-\d+|discussion_r\d+)\b/giu;
/** A `nit-only:` line, also spelled `nit only` or `nit_only`, read folded (review_judge.fold). */
const NIT_ONLY_RE = /^nit[\s_-]*only\s*:\s*(.*)$/iu;
/** Newer than any GitHub date, so T3's planned override is the newest post, as it is once posted. */
const PLANNED_WHEN = "9999-12-31T23:59:59Z";

export type LensArmCode =
  /** Review rules are off for the project. */
  | "off"
  /** The call itself is not valid (repo, number, head, why). */
  | "call"
  /** GitHub has no such pull request. */
  | "noPull"
  /** Closed or merged. */
  | "notOpen"
  /** A draft: GitHub does not merge one. */
  | "draft"
  /** The head is not the one the caller named. */
  | "moved"
  /** What the gate reads at the base was not read (config, required-lenses input, merge method). */
  | "base"
  /** The config or the required-lenses input cannot be used as the gate uses it. */
  | "config"
  /** A lens comment cannot be read as the gate reads it. */
  | "posts"
  /** A required lens does not read the head, and no `why` was given for an override. */
  | "unread"
  /** A round, a finding or the approach lens is still open, or a required lens is missing even after an override. */
  | "findings"
  /** The `why` cites a quick check that does not let the head through. */
  | "quickCheck";

export type MergeMethod = "merge" | "squash" | "rebase";

export interface LensArmBase extends LensStartBase {
  /** The queue config's `merge_method`: how auto-merge is turned on; null: not read. */
  readonly mergeMethod: MergeMethod | null;
}

export interface LensArmPullRequest extends LensStartPullRequest {
  readonly draft: boolean;
}

export interface LensArmInput {
  readonly rules: EffectiveReviewRules;
  /** owner/name. */
  readonly repo: string;
  /** The config's `override.prefix`: T3's override is `<prefix> <head>: <why>`. */
  readonly overridePrefix: string;
  /**
   * The GitHub login T3 posts its override as; null: not known. An override by this login is never a person's here,
   * even when `review.override_authors` lists it (T3 may post as the owner's own login), so T3's own override
   * never clears a finding, the cap or the approach lens. A person's override from that same login is not told apart.
   */
  readonly poster: string | null;
  /** The call: the pull request, the head the caller expects, and why an override may vouch for it. */
  readonly pr: { readonly number: number; readonly head?: string; readonly why?: string };
  /** What the caller read of it; undefined: GitHub does not know it. */
  readonly pull: LensArmPullRequest | undefined;
  /** What the gate reads at the pull request's base branch; undefined: not read. */
  readonly base: LensArmBase | undefined;
}

export type LensArmPlan =
  | {
      readonly kind: "arm";
      readonly pr: number;
      /** The head auto-merge is pinned to. */
      readonly head: string;
      readonly mergeMethod: MergeMethod;
      /** The override comment to post before arming; null: the lenses read this head, so none is posted. */
      readonly override: string | null;
      readonly round: number;
      readonly notes: ReadonlyArray<string>;
    }
  | {
      readonly kind: "refused";
      readonly pr: number;
      readonly code: LensArmCode;
      readonly reason: string;
      /** How the head was judged, on an `unread` or `findings` refusal of a call with no `why` (the round step reads it). */
      readonly judged?: LensArmJudged;
    };

/** What lens_arm judged of a head it did not arm, with no `why` given: what the round step reads. */
export interface LensArmJudged {
  readonly round: number;
  /** The config's `rounds.max`. */
  readonly cap: number;
  /** The round is past the cap and no person decided: no more rounds start by themselves (planning only). */
  readonly overCap: boolean;
  /** Each lens that does not read this head yet: required, any other that posted, and this machine's second reviewer. */
  readonly unread: ReadonlyArray<string>;
  /** [lens key, kind, line] of every open blocker or major, the second reviewer's included. */
  readonly findings: ReadonlyArray<readonly [string, FindingKind, string]>;
  /** Why a report cannot be judged (it reads nothing, has no findings section) or the reads split one change. */
  readonly unjudged: ReadonlyArray<string>;
  /**
   * Why a lens in `unread` posted a report of this head (or of no commit) that the gate does not count: edited,
   * hidden, its flags unread, or no full sha. Waiting does not settle it: that lens must post again.
   */
  readonly uncounted: ReadonlyArray<string>;
}

/**
 * Why a lens's newest entry is a report of `head` the gate does not count, or null: it is counted, or it names
 * another commit (a lens that has not read this head yet). An entry that names no commit at all is taken as this head's.
 */
function uncountedWhy(
  name: string,
  entry: {
    readonly at: PostAt;
    readonly sha: string | null;
    readonly why: string | null;
    readonly body: string;
  },
  posts: ReadonlyArray<LensStartPost>,
  head: string,
  sameChange: (read: string) => boolean,
): string | null {
  if (entry.why === null && entry.sha !== null && SHA.test(entry.sha)) return null;
  const read = lensHeader(entry.body)?.[1] ?? null;
  const here =
    read === null ||
    (SHA.test(read)
      ? read === head || sameChange(read)
      : read.length >= 7 && head.startsWith(read));
  if (!here) return null;
  const how =
    entry.why === EDITED
      ? "is edited"
      : entry.why === HIDDEN
        ? "is hidden"
        : entry.why !== null
          ? "has edit and hidden flags that were not read"
          : "names no full sha";
  return (
    `lens ${name}'s newest comment ${posts[entry.at[1]]!.where} of this head ${how}, so the gate does not count ` +
    "it: that lens posts a new report"
  );
}

/**
 * head_check.review_rounds on the posts: each lens's newest entry judged as the gate judges it (a person's override
 * for this head newer than it clears it, and so does a later clean report reading the head when it read another
 * change), then review_judge.judge_rounds.
 */
export function gateRounds(
  review: ReviewBlock,
  posts: ReadonlyArray<LensStartPost>,
  head: string,
  sameChange: (read: string) => boolean = () => false,
  changeOf?: (sha: string) => string,
  overridePrefix?: string,
): Rounds {
  const headSha = head.toLowerCase();
  let newest: PostAt | null = null;
  let person: PostAt | null = null;
  for (const [i, post] of posts.entries()) {
    if (!trustedOverride(post)) continue;
    const sha = post.override!;
    const at: PostAt = [post.when, i];
    if (newest === null || !olderThan(at, newest)) newest = at;
    if (
      isPersonsOverride(review, post) &&
      (sha === headSha || sameChange(sha)) &&
      (person === null || !olderThan(at, person))
    ) {
      person = at;
    }
  }
  const { entries, roundHistory } = lensEntries(posts, overridePrefix, isOverride);
  const reports: Record<string, readonly [EntryHow, string]> = {};
  const newer = (at: PostAt) => newest !== null && olderThan(at, newest);
  for (const [key, { at, sha, body }] of entries) {
    let how: EntryHow;
    if (person !== null && olderThan(at, person)) how = CLEARED;
    else if (key.startsWith(NO_HEADER)) how = newer(at) ? LOOSE : NOT_JUDGED;
    else if (sha !== null && SHA.test(sha)) how = REPORT;
    else how = newer(at) ? UNREAD : NOT_JUDGED;
    reports[key] = [how, body];
  }
  // A clean report reading the head clears every older report of another change (owner 12-13: the latest reads decide).
  const readsHead = (sha: string | null) =>
    sha !== null && (sha.toLowerCase() === headSha || sameChange(sha.toLowerCase()));
  const clean = (body: string) => {
    const [said, section] = readFindings(body);
    return section && said.length === 0;
  };
  let latest: PostAt | null = null;
  for (const [key, { at, sha, body }] of entries) {
    if (reports[key]![0] !== REPORT || !clean(body) || !readsHead(sha)) continue;
    if (latest === null || olderThan(latest, at)) latest = at;
  }
  for (const [key, { at, sha }] of entries) {
    if (
      latest !== null &&
      olderThan(at, latest) &&
      reports[key]![0] === REPORT &&
      !readsHead(sha)
    ) {
      reports[key] = [CLEARED, reports[key]![1]];
    }
  }
  const by: PostAt | null = person;
  const decided = by !== null && [...entries.values()].every(({ at }) => olderThan(at, by));
  return judgeRounds(review, roundHistory, reports, decided, changeOf, overridePrefix);
}

/**
 * The values of a comment's `nit-only:` lines outside fences, indented blocks and quotes, lower-case, each line read
 * as review_judge.has_state_line reads one (folded: escapes, entities, format characters and look-alikes gone) and
 * also with the narrow markdown reading, so a `nit-only\\: no` GitHub shows as `nit-only: no` is read too.
 */
export function nitOnlyValues(body: string): string[] {
  const out: string[] = [];
  let fence: string | null = null;
  for (const raw of splitlines(body)) {
    let fenced: boolean;
    [fence, fenced] = fenceStep(fence, raw);
    if (fenced || /^(?: {4}|\t| {0,3}>)/u.test(raw)) continue;
    const line = new Set<string>();
    for (const narrow of [false, true]) {
      const m = NIT_ONLY_RE.exec(normLine(fold(raw), narrow));
      if (m) line.add(m[1]!.trim().toLowerCase());
    }
    out.push(...line);
  }
  return out;
}

/** A lens name that reads as a quick check (`quick-check`, `quick check`, `quickcheck`, `Quick_Check r2`). */
const isQuickCheckName = (name: string): boolean =>
  lensKey(name).replace(/[\s_-]+/gu, "") === QUICK_CHECK;

/** A `lens:` line anywhere in a body, read folded: its name is the text before the first field. */
const LENS_LINE_RE = /^lens\s*:\s*(.*?)(?:\s+[·|]\s+|\s+(?:reviewer|read\s+at)\s*:|$)/iu;
/** A sha or its short form, as text (a run of 7 to 40 hex digits). */
const HEX_RE = /(?<![0-9a-f])[0-9a-f]{7,40}(?![0-9a-f])/gu;

/** One comment that holds the head: where it is, and what its `nit-only:` line says (null: it has none). */
interface QuickCheckHold {
  readonly index: number;
  readonly at: PostAt;
  readonly where: string;
  readonly said: string | null;
}

/**
 * The comments that hold `head`: per lens and per head, the newest comment of this head with a `nit-only:` value that
 * is not a bare yes, or a quick check with no such line. Read in any shape the gate may not read as a report (a title
 * line above the header, a fence, a quote, no lens marker, edited, hidden, a short sha): every line, folded. A comment
 * that names no sha at all is taken as one of this head; one that names only other commits is not.
 */
function quickCheckHolds(
  posts: ReadonlyArray<LensStartPost>,
  head: string,
  sameChange: (read: string) => boolean = () => false,
): QuickCheckHold[] {
  const newest = new Map<string, { index: number; at: PostAt; said: string | null }>();
  posts.forEach((post, index) => {
    if (trustedOverride(post) || post.overrideOnly === true) return;
    const lines = splitlines(post.body).flatMap((raw) =>
      [false, true].map((narrow) => normLine(fold(raw), narrow)),
    );
    const values = [
      ...new Set(lines.flatMap((line) => NIT_ONLY_RE.exec(line)?.[1]?.trim().toLowerCase() ?? [])),
    ];
    const name = lines.map((line) => LENS_LINE_RE.exec(line)?.[1]?.trim()).find((n) => n) ?? null;
    const quick = name !== null && isQuickCheckName(name);
    if (values.length === 0 && !quick) return;
    const tokens = [...fold(post.body).toLowerCase().matchAll(HEX_RE)].map((m) => m[0]);
    const here = tokens.some((t) =>
      t.length === 40 ? t === head || sameChange(t) : head.startsWith(t),
    );
    if (!here && tokens.length > 0) return;
    const group = name === null ? `post ${index}` : `lens ${lensKey(name)}`;
    const at: PostAt = [post.when, index];
    const was = newest.get(group);
    if (was !== undefined && olderThan(at, was.at)) return;
    const said = values.length === 0 ? null : (values.find((value) => !isYes(value)) ?? "yes");
    newest.set(group, { index, at, said });
  });
  return [...newest.values()]
    .filter((hold) => hold.said !== "yes")
    .map((hold) => ({ ...hold, where: posts[hold.index]!.where }));
}

/** A `nit-only:` value that lets the head through: a bare `yes`, nothing after it (not `yes|no`, `yes, but`). */
const isYes = (value: string) => value === "yes";

/** Why a cited quick check does not let `head` through, or null when it does. */
function quickCheckProblem(
  post: LensStartPost,
  index: number,
  head: string,
  newestAt: PostAt | undefined,
): string | null {
  const where = post.where;
  if (post.hidden || post.edited || post.unread) {
    const why = post.unread
      ? "its edit and hidden flags were not read"
      : post.hidden
        ? "is hidden"
        : "is edited";
    return `the quick check ${where} ${why}, so the gate does not count it: a new quick check posts a new comment`;
  }
  const header = lensHeader(post.body);
  if (header === null) return `the quick check ${where} has no lens header, so it reads no head`;
  if (header[1] !== head) {
    return `the quick check ${where} reads ${header[1] ?? "no full sha"}, not this head ${head}: a quick check of this head is needed`;
  }
  if (newestAt === undefined || newestAt[1] !== index) {
    return `a newer ${header[0]} comment replaced the quick check ${where}: cite that one`;
  }
  const said = nitOnlyValues(post.body);
  if (said.length === 0) return `the quick check ${where} has no \`nit-only:\` line`;
  const no = said.find((value) => !isYes(value));
  if (no !== undefined) {
    return `the quick check ${where} says \`nit-only: ${no}\`, so the fix is not nit-only: it goes to the next lens round, not to an override`;
  }
  const [found, section] = readFindings(post.body);
  if (found.length > 0) {
    const [kind, line] = found[0]!;
    return `the quick check ${where} reports a ${kind} (${line}): the head is armed only when the quick check has no blocker and no major`;
  }
  if (!section) {
    return `the quick check ${where} has no findings section: it writes \`blocker: none\` and \`major: none\``;
  }
  return null;
}

/** What the gate would say of the head with these posts: the lenses it still misses, and open rounds or findings. */
function judge(
  block: ReviewBlock,
  plan: ReviewPlan,
  named: ReadonlyMap<string, string>,
  posts: ReadonlyArray<LensStartPost>,
  pull: LensArmPullRequest,
  head: string,
  overridePrefix: string,
): {
  readonly rounds: Rounds;
  readonly unread: ReadonlyArray<string>;
  readonly split: string | null;
  readonly uncounted: ReadonlyArray<string>;
  readonly passes: boolean;
} {
  const sameChange = pull.sameChange ?? (() => false);
  const rounds = gateRounds(block, posts, head, sameChange, pull.changeOf, overridePrefix);
  // The plan's lenses and the approach lens when the rounds require one (none under approach_at null), then the input's.
  const required = requiredLenses(block, plan, rounds);
  for (const name of named.values()) {
    if (!required.has(lensKey(name))) required.set(lensKey(name), name);
  }
  const reads = gateReads(posts, overridePrefix);
  const passes = gateReadsPass(reads, required.keys(), head, sameChange);
  // The gate needs every lens comment, required or not, to name this head.
  const off = (key: string) => {
    const sha = reads.get(key)?.sha;
    return sha !== head && !(sha && sameChange(sha));
  };
  const missed: ReadonlyArray<readonly [string, string]> = passes
    ? []
    : [
        ...[...required].filter(([key]) => off(key)),
        ...[...reads]
          .filter(([key]) => !required.has(key) && off(key))
          .map(([key, read]) => [key, read.name ?? key] as const),
      ];
  const unread = missed.map(([, name]) => name);
  const { entries } = lensEntries(posts, overridePrefix, isOverride);
  const uncounted = missed.flatMap(([key, name]) => {
    const entry = entries.get(key);
    return (entry && uncountedWhy(name, entry, posts, head, sameChange)) ?? [];
  });
  // Each lens reads this head's change, but not one commit: the gate needs one.
  const split =
    passes || unread.length > 0
      ? null
      : `the lens comments read different commits of this head's change (` +
        [...reads]
          .map(([key, read]) => `${read.name ?? key} reads ${read.sha?.slice(0, 12)}`)
          .join(", ") +
        "), and the gate needs every lens comment to name one head";
  return { rounds, unread, split, uncounted, passes: passes && rounds.problems.length === 0 };
}

/** A judged head as the round step reads it. */
function judgedOf(block: ReviewBlock, now: ReturnType<typeof judge>): LensArmJudged {
  return {
    round: now.rounds.round,
    cap: block.rounds.max,
    overCap: now.rounds.overCap,
    unread: now.unread,
    findings: now.rounds.findings,
    unjudged: [...unjudgedProblems(now.rounds), ...(now.split === null ? [] : [now.split])],
    uncounted: now.uncounted,
  };
}

/**
 * Why the second reviewer's newest comment does not let `head` through, or null when it does: it must be a report the
 * gate reads (not edited, not hidden), of this head or its change, with a findings section and no blocker or major.
 */
function secondReviewProblem(
  entry: { readonly at: PostAt; readonly sha: string | null; readonly body: string } | undefined,
  pull: LensArmPullRequest,
  head: string,
  weight: ReviewPlan["weight"],
): readonly [LensArmCode, string] | null {
  const lens =
    `lens ${REVIEW_SECOND_LENS} (this machine's second reviewer for a ${weight} change, review rules: ` +
    `secondReviewers.${weight})`;
  const fix = "call lens_start and wait for its report; no override stands in for it";
  if (entry === undefined)
    return ["unread", `${lens} has posted no report of this head ${head}: ${fix}`];
  const where = pull.posts[entry.at[1]]!.where;
  if (entry.sha === null || !SHA.test(entry.sha)) {
    return [
      "unread",
      `${lens}'s newest comment ${where} reads no head (edited, hidden or no full sha): ${fix}`,
    ];
  }
  if (entry.sha !== head && !(pull.sameChange ?? (() => false))(entry.sha)) {
    return ["unread", `${lens} reads ${entry.sha}, not this head ${head}: ${fix}`];
  }
  const [found, section] = readFindings(entry.body);
  if (found.length > 0) {
    const [kind, line] = found[0]!;
    return ["findings", `${lens} reports a ${kind} at this head (${line}) ${where}`];
  }
  if (!section) {
    return [
      "findings",
      `${lens}'s report ${where} has no findings section: it writes \`blocker: none\` and \`major: none\``,
    ];
  }
  return null;
}

export function planLensArm(input: LensArmInput): LensArmPlan {
  const pr = input.pr.number;
  const refuse = (code: LensArmCode, reason: string, judged?: LensArmJudged): LensArmPlan => ({
    kind: "refused",
    pr,
    code,
    reason,
    ...(judged === undefined ? {} : { judged }),
  });
  if (input.rules.preset === "off") {
    return refuse(
      "off",
      "review rules are off for this project (Settings: review rules); lens_arm arms nothing",
    );
  }
  if (!REPO.test(input.repo))
    return refuse("call", `${JSON.stringify(input.repo)} is not owner/name`);
  if (!Number.isSafeInteger(pr) || pr < 1) {
    return refuse("call", `${JSON.stringify(pr)} is not a pull request number`);
  }
  const expected = input.pr.head?.toLowerCase();
  if (expected !== undefined && !SHA.test(expected)) {
    return refuse("call", `${JSON.stringify(input.pr.head)} is not a full sha`);
  }
  const why = input.pr.why?.trim();
  if (why !== undefined) {
    if (why === "")
      return refuse("call", "`why` is empty: say what was read and why no lens reads this head");
    if (/[\p{Cc}\u2028\u2029]/u.test(why)) return refuse("call", "`why` is one line of text");
    if (Array.from(why).length > LENS_ARM_WHY_MAX) {
      return refuse("call", `\`why\` is longer than ${LENS_ARM_WHY_MAX} characters`);
    }
  }
  const prefix = input.overridePrefix;
  // config._text: the gate's config parser refuses a prefix that is empty, has blanks around it or a line break.
  if (prefix === "" || strip(prefix) !== prefix || prefix.includes("\n")) {
    return refuse(
      "config",
      `the config's \`override.prefix\` ${JSON.stringify(prefix)} is not one line of text without blanks ` +
        "around it, so the gate refuses the config",
    );
  }
  const poster = input.poster;
  if (poster === null || !LOGIN.test(poster)) {
    return refuse(
      "base",
      `the login T3 posts its override as (${JSON.stringify(poster)}) is not known, so T3 cannot tell its own ` +
        "override from a person's: nothing is armed",
    );
  }
  const read = input.pull;
  if (read === undefined) return refuse("noPull", `${input.repo} has no pull request #${pr}`);
  if (read.number !== pr) {
    return refuse(
      "call",
      `the pull request read is #${read.number}, not #${pr}: read #${pr} again`,
    );
  }
  // T3's own overrides lose their author: none is a person's (see `poster`).
  /** T3's own posts, author dropped. */
  const t3s = new Set<LensStartPost>();
  const pull: LensArmPullRequest = {
    ...read,
    posts: read.posts.map((post) => {
      if (!sameLogin(post.author, poster)) return post;
      const { author: _author, ...rest } = post;
      t3s.add(rest);
      return rest;
    }),
  };
  const head = pull.head.toLowerCase();
  if (pull.state !== "open")
    return refuse("notOpen", `it is ${pull.state}: only an open one is armed`);
  if (pull.draft) return refuse("draft", "it is a draft: mark it ready, then arm it");
  if (!SHA.test(head))
    return refuse("call", `its head ${JSON.stringify(pull.head)} is not a full sha`);
  if (expected !== undefined && expected !== head) {
    return refuse("moved", `its head is ${head}, not ${expected}: read the pull request again`);
  }
  const base = input.base;
  if (base === undefined) {
    return refuse("base", `its base branch ${pull.base} was not read: nothing is armed unread`);
  }
  if (base.requiredLenses === null) {
    return refuse(
      "base",
      `the gate's required-lenses input at ${pull.base} was not read: nothing is armed unread`,
    );
  }
  if (base.mergeMethod === null) {
    return refuse("base", `the config's \`merge_method\` at ${pull.base} was not read`);
  }
  const named = new Map<string, string>();
  const review = base.review;
  let plan: ReviewPlan;
  try {
    for (const raw of base.requiredLenses) {
      const name = raw.trim();
      if (name === "") continue;
      if (!namesALens(name)) {
        return refuse(
          "config",
          `the gate's required-lenses input names no lens (${JSON.stringify(name)}), so the gate fails every head`,
        );
      }
      if (!named.has(lensKey(name))) named.set(lensKey(name), name);
    }
    if (review !== null && review.mode !== "shadow" && review.mode !== "enforce") {
      return refuse(
        "config",
        `the \`review\` block at ${pull.base} has mode ${JSON.stringify(review.mode ?? null)}, not shadow or enforce`,
      );
    }
    // The gate fails every head under a block its parser refuses: refused here exactly as there.
    const blockProblems = review === null ? [] : reviewBlockProblems(review);
    if (blockProblems.length > 0) {
      return refuse(
        "config",
        `the \`review\` block at ${pull.base} is one the gate's parser refuses, so the gate fails every head: ` +
          blockProblems.join("; "),
      );
    }
    if (named.size === 0 && review?.mode !== "enforce") {
      return refuse(
        "config",
        "the gate requires no lens here (no required-lenses input and no `review` block in mode enforce), so " +
          "lens_arm has no review to check: a person names the lenses in the caller workflow or the config",
      );
    }
    plan =
      review === null
        ? { weight: "normal", lenses: [], hits: [], protected: [] }
        : planReview(review, pull.changes, input.rules.configPath);
  } catch (error) {
    if (isPlanError(error)) return refuse("config", `no plan: ${error.reason}`);
    if (isPyTextError(error)) {
      return refuse(
        "config",
        `the config or the required-lenses input cannot be read as the gate reads it: ${error.message}`,
      );
    }
    throw error;
  }
  const block = review ?? FALLBACK_REVIEW;
  try {
    // Every comment the why cites must be one T3 sees; a quick check among them must let the head through.
    const { entries } = lensEntries(pull.posts, input.overridePrefix, isOverride);
    for (const [, anchor] of (why ?? "").matchAll(CITED_RE)) {
      const tail = `#${anchor!.toLowerCase()}`;
      const index = pull.posts.findIndex((post) => post.where.toLowerCase().endsWith(tail));
      if (index < 0) {
        return refuse(
          "quickCheck",
          `\`why\` cites ${tail}, which is no counted comment of #${pr}, so T3 cannot check it`,
        );
      }
      const post = pull.posts[index]!;
      const header = lensHeader(post.body);
      const quick =
        (header !== null && isQuickCheckName(header[0])) || nitOnlyValues(post.body).length > 0;
      if (!quick || trustedOverride(post)) continue;
      const key = header === null ? null : lensKey(header[0]);
      const problem = quickCheckProblem(
        post,
        index,
        head,
        key === null ? undefined : entries.get(key)?.at,
      );
      if (problem !== null) return refuse("quickCheck", problem);
    }
    // A quick check of this head that is not a bare yes holds it, whatever its shape (quickCheckHolds). Only a
    // person's override newer than the hold, or a clean read of the head that stands without the hold and without
    // any override, releases it: never T3's own override, posted or planned.
    const sameChange = pull.sameChange ?? (() => false);
    const people = (post: LensStartPost) =>
      trustedOverride(post) &&
      isPersonsOverride(block, post) &&
      (post.override === head || sameChange(post.override!));
    const holds = quickCheckHolds(pull.posts, head, sameChange).filter(
      (hold) => !pull.posts.some((post, i) => people(post) && olderThan(hold.at, [post.when, i])),
    );
    if (holds.length > 0) {
      // A person's override newer than a hold released it above; an older one, like any other override, does not.
      const bare = pull.posts.filter((post) => !trustedOverride(post));
      const held = new Set(holds.map((hold) => pull.posts[hold.index]));
      const stands =
        judge(block, plan, named, bare, pull, head, input.overridePrefix).passes &&
        judge(
          block,
          plan,
          named,
          bare.filter((post) => !held.has(post)),
          pull,
          head,
          input.overridePrefix,
        ).passes;
      if (!stands) {
        const [hold] = holds;
        return refuse(
          "quickCheck",
          hold!.said === null
            ? `the quick check ${hold!.where} of this head has no \`nit-only:\` line`
            : `the newest report ${hold!.where} of this head says \`nit-only: ${hold!.said}\`, so the fix is not ` +
                "nit-only: the head needs a clean lens round of its own or a person's override, not an override",
        );
      }
    }
    // A comment the gate cannot read as a report (NO_HEADER: a title line above the header, a fence, a quote...)
    // fails the head until an override newer than it covers it, and then its findings are read loosely. T3's own
    // override, posted or planned, is never what covers one: an override that is not T3's must, or that lens posts a
    // report the gate reads.
    for (const [key, { at }] of entries) {
      if (!key.startsWith(NO_HEADER)) continue;
      const covered = pull.posts.some(
        (post, i) => trustedOverride(post) && !t3s.has(post) && olderThan(at, [post.when, i]),
      );
      if (covered) continue;
      return refuse(
        "posts",
        `the comment ${pull.posts[at[1]]!.where} holds a lens report the gate cannot read as one (${key}); only ` +
          "T3's own override would cover it: that lens posts its report with the lens header as the first line, " +
          "or a person writes an override",
      );
    }
    // This machine's second reviewer for the change's weight (`secondReviewers`): the gate does not require it, T3
    // does. Running, crashed, refused (no runner) or not yet asked, it holds the head: only its own clean report of this
    // head lets it through, never T3's override, posted or planned. A person's override of this head newer than its
    // newest comment (or with none) decides without it, as a person's override decides for the gate.
    const second = reviewSecondRunner(input.rules, plan.weight);
    if (second !== null) {
      const entry = entries.get(lensKey(REVIEW_SECOND_LENS));
      const decided = pull.posts.some(
        (post, i) => people(post) && (entry === undefined || olderThan(entry.at, [post.when, i])),
      );
      const problem = decided ? null : secondReviewProblem(entry, pull, head, plan.weight);
      if (problem !== null) {
        if (why !== undefined) return refuse(problem[0], problem[1]);
        // The round step needs the whole head: the gate's lenses are judged too, the second reviewer added to them.
        let judged: LensArmJudged | undefined;
        try {
          const all = judgedOf(
            block,
            judge(block, plan, named, pull.posts, pull, head, input.overridePrefix),
          );
          // The gate judges every lens comment, so a posted second reviewer may be counted there already.
          const key = lensKey(REVIEW_SECOND_LENS);
          const found = problem[0] === "findings" ? readFindings(entry!.body)[0] : [];
          const uncounted =
            entry &&
            uncountedWhy(
              REVIEW_SECOND_LENS,
              entry,
              pull.posts,
              head,
              pull.sameChange ?? (() => false),
            );
          const counted =
            uncounted === null || uncounted === undefined || all.uncounted.includes(uncounted)
              ? all
              : { ...all, uncounted: [...all.uncounted, uncounted] };
          judged =
            problem[0] === "unread"
              ? counted.unread.some((name) => lensKey(name) === key)
                ? counted
                : { ...counted, unread: [...counted.unread, REVIEW_SECOND_LENS] }
              : found.length === 0
                ? { ...all, unjudged: [...all.unjudged, problem[1]] }
                : all.findings.some(([lens]) => lens === key)
                  ? all
                  : {
                      ...all,
                      findings: [
                        ...all.findings,
                        ...found.map(([kind, line]) => [key, kind, line] as const),
                      ],
                    };
        } catch (error) {
          // The gate's own reading fails: the main judge below says so; this refusal carries no judged head.
          if (!isPyTextError(error) && !isPlanError(error)) throw error;
        }
        return refuse(problem[0], problem[1], judged);
      }
    }
    const now = judge(block, plan, named, pull.posts, pull, head, input.overridePrefix);
    const arm = (override: string | null, rounds: Rounds, notes: string[]): LensArmPlan => ({
      kind: "arm",
      pr,
      head,
      mergeMethod: base.mergeMethod!,
      override,
      round: rounds.round,
      notes,
    });
    if (now.passes) {
      return arm(
        null,
        now.rounds,
        why === undefined ? [] : ["every required lens reads this head, so no override is posted"],
      );
    }
    if (why === undefined) {
      const judged = judgedOf(block, now);
      if (now.rounds.problems.length > 0) {
        return refuse("findings", now.rounds.problems.join("; "), judged);
      }
      if (now.split !== null) return refuse("unread", `${now.split}: call lens_start`, judged);
      return refuse(
        "unread",
        `lens ${now.unread.join(", ")} does not read this head ${head}: call lens_start, or give \`why\` ` +
          "for an override when the fix is nit-only",
        judged,
      );
    }
    const override = `${input.overridePrefix} ${head}: ${why}`;
    const planned: LensStartPost = {
      body: override,
      edited: false,
      hidden: false,
      where: "(the override lens_arm would post)",
      when: PLANNED_WHEN,
      override: head,
    };
    const after = judge(
      block,
      plan,
      named,
      [...pull.posts, planned],
      pull,
      head,
      input.overridePrefix,
    );
    if (after.passes) {
      const listed = (block.override_authors ?? []).some((login) => sameLogin(login, poster));
      return arm(
        override,
        after.rounds,
        listed
          ? [
              `T3 posts this override as ${poster}, which review.override_authors lists, so the gate counts it as ` +
                "a person's; lens_arm checked the head as if it were not",
            ]
          : [],
      );
    }
    const left = [...after.rounds.problems];
    if (after.split !== null) left.unshift(after.split);
    if (after.unread.length > 0) {
      left.unshift(
        `lens ${after.unread.join(", ")} has no read an override can cover (an override adds no lens; the approach ` +
          "lens posts its own report)",
      );
    }
    return refuse("findings", `even after the override: ${left.join("; ")}`);
  } catch (error) {
    if (isPlanError(error)) return refuse("config", `no plan: ${error.reason}`);
    if (!isPyTextError(error)) throw error;
    return refuse(
      "posts",
      `its lens comments cannot be read as the gate reads them: ${error.message}; nothing is armed`,
    );
  }
}
