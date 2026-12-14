/**
 * Port of review_judge.judge_rounds (fork-ci/actions/pr-queue), held to the shared vectors. The problem texts match
 * the gate's word for word, so T3 and the check summary say the same thing.
 */
import { hasMarker, lensKey } from "./lensComment.ts";
import { fold, readFindings, type FindingKind } from "./findings.ts";
import { ReviewPlanError, type ReviewBlock, type ReviewPlan } from "./plan.ts";
import { byCodePoint, digitValue, repr, split, stripChars } from "./pyText.ts";

const ROUND_RE = /^r(\p{Nd}{1,9})$/u;
const MARKER_RE = /^(?:r\p{Nd}+|lens|re-?check)$/u;
const DECIMAL = /^\p{Nd}$/u;

/** How each lens's newest entry is read (the gate's head_check.review_rounds says which one it is). */
export const REPORT = "report";
export const LOOSE = "loose";
export const UNREAD = "unread";
/** A report of an older commit an override that is no person's covers: its findings hold until that lens reads. */
export const STALE = "stale";
export const CLEARED = "cleared";
export const NOT_JUDGED = "skip";
export type EntryHow =
  | typeof REPORT
  | typeof LOOSE
  | typeof UNREAD
  | typeof STALE
  | typeof CLEARED
  | typeof NOT_JUDGED;

/** The highest round marker (`r3`, `-r3`, `_r3`, also `**r3**` or `r３`) in a lens name, or 0. */
export function roundMarker(name: string): number {
  const raw = split(fold(name).toLowerCase()).map((w) => stripChars(w, "*_`"));
  let lo = 0;
  while (lo < raw.length && !raw[lo]) lo++;
  const words = raw.slice(lo);
  let most = 0;
  for (const word of words.slice(1)) {
    const m = ROUND_RE.exec(word);
    if (m) most = Math.max(most, Number(Array.from(m[1]!, digitValue).join("")));
  }
  let hi = words.length;
  while (hi > 0) {
    const chars = Array.from(words[hi - 1]!);
    let end = chars.length;
    while (end > 0) {
      const ch = chars[end - 1]!;
      if (ch === "*" || ch === "_" || ch === "`") {
        end--;
        continue;
      }
      let j = end;
      while (j > 0 && DECIMAL.test(chars[j - 1]!)) j--;
      if (
        j < end &&
        j >= 2 &&
        chars[j - 1] === "r" &&
        (chars[j - 2] === "-" || chars[j - 2] === "_") &&
        (hi >= 2 || j > 2)
      ) {
        if (end - j <= 9) {
          most = Math.max(most, Number(chars.slice(j, end).map(digitValue).join("")));
        }
        end = j - 2;
        continue;
      }
      break;
    }
    const w = end === chars.length ? words[hi - 1]! : chars.slice(0, end).join("");
    if (!w) {
      hi--;
      continue;
    }
    if (hi >= 2 && MARKER_RE.test(w)) {
      const m = ROUND_RE.exec(w);
      if (m) most = Math.max(most, Number(Array.from(m[1]!, digitValue).join("")));
      hi--;
      continue;
    }
    break;
  }
  return most;
}

/**
 * One read of the history: [lens name, sha or null], or with its body as a third item (null: not read, an edited,
 * hidden or unread post). Without a body its findings are unknown.
 */
export type HistoryRead =
  | readonly [string, string | null]
  | readonly [string, string | null, string | null];

/**
 * review_judge.opens_round: the read makes the read after it a fix round. A blocker or major, or findings that cannot
 * be read (no body, no findings section): unknown counts more rounds, never fewer.
 */
function opensRound(read: HistoryRead): boolean {
  const body = read.length > 2 ? read[2] : null;
  if (body === null || body === undefined) return true;
  const [said, section] = readFindings(body);
  return said.length > 0 || !section;
}

/**
 * review_judge.fix_rounds: [fix rounds, reads], walked chronologically. Round markers set a floor at their position;
 * no-sha reports count no read, but their markers set a floor and open/unknown findings open a fix round for the next
 * change. changeOf(sha): the pull request's own change at that commit; without it each different sha is one change.
 */
function fixRounds(
  history: ReadonlyArray<HistoryRead>,
  changeOf: (sha: string) => string = (sha) => sha,
): readonly [number, number] {
  const opens = new Map<string, boolean>();
  const marked = new Map<string, number>();
  const beforeOpen = new Map<string, boolean>();
  const beforeMarker = new Map<string, number>();
  let pendingOpen = false;
  let pendingMarker = 0;
  for (const read of history) {
    const m = roundMarker(read[0]);
    const sha = read[1];
    if (sha) {
      const change = changeOf(sha.toLowerCase());
      if (!opens.has(change)) {
        opens.set(change, false);
        marked.set(change, 0);
        beforeOpen.set(change, pendingOpen);
        beforeMarker.set(change, pendingMarker);
        pendingOpen = false;
        pendingMarker = 0;
      }
      opens.set(change, (opens.get(change) ?? false) || opensRound(read));
      if (m > (marked.get(change) ?? 0)) marked.set(change, m);
    } else {
      if (m > pendingMarker) pendingMarker = m;
      if (opensRound(read)) pendingOpen = true;
    }
  }
  let r = 0;
  let prevOpens = false;
  let i = 0;
  for (const [change, doesOpen] of opens) {
    const bm = beforeMarker.get(change) ?? 0;
    const bo = beforeOpen.get(change) ?? false;
    if (i === 0) {
      r = Math.max(1, bm) + (bo ? 1 : 0);
    } else {
      if (prevOpens) r += 1;
      if (bm > r) r = bm + (bo ? 1 : 0);
      else if (bo && !prevOpens) r += 1;
    }
    const cm = marked.get(change) ?? 0;
    if (cm > r) r = cm;
    prevOpens = doesOpen;
    i += 1;
  }
  if (pendingMarker > r) r = pendingMarker;
  return [r, opens.size];
}

export interface Rounds {
  /** The fix rounds (fixRounds). */
  readonly round: number;
  /** How many different changes the lens headers read; more than `round`: some reads are no fix round. */
  readonly reads: number;
  /** The approach lens is required (round >= rounds.approach_at, not null, and no person decided). */
  readonly approach: boolean;
  /** round > rounds.max and no person decided: planning only, it holds nothing (owner 12-13). */
  readonly overCap: boolean;
  /** [lens key, kind, line] of every blocker or major no later round or person cleared. */
  readonly findings: ReadonlyArray<[string, FindingKind, string]>;
  /** Why the head fails, plain text; empty: findings and rounds pass. */
  readonly problems: ReadonlyArray<string>;
}

/** How a person lets a head through, as the reasons say it (also lensStart's refusal past the cap). */
export function personWay(review: ReviewBlock, prefix = "override for head"): string {
  const who = review.override_authors ?? [];
  if (who.length === 0) {
    // never tells an agent to write an override: it would decide nothing
    return (
      "the owner decides it, not an override (review.override_authors lists no one: issue #78, agents post as the " +
      "owner's login, so an override from it proves no person; the list stays empty until agents post under their " +
      "own GitHub App identity, issue #916)"
    );
  }
  return `an override comment \`${prefix} <head sha>: <why>\` for this head by ${who.join(" or ")}, newer than every lens comment`;
}

/**
 * The rounds of a pull request's lens comments. reports: each lens key's newest entry [how, body]; decided: a person's
 * override for this head is newer than every lens comment.
 */
export function judgeRounds(
  review: ReviewBlock,
  history: ReadonlyArray<HistoryRead>,
  reports: Readonly<Record<string, readonly [EntryHow, string]>>,
  decided = false,
  changeOf?: (sha: string) => string,
  prefix = "override for head",
): Rounds {
  const [n, reads] = fixRounds(history, changeOf);
  const cap = review.rounds.max;
  const overCap = n > cap && !decided; // planning only: it holds nothing (owner 12-13)
  const way = personWay(review, prefix);
  const problems: string[] = [];
  const found: Array<[string, FindingKind, string]> = [];
  if (review.findings) {
    for (const key of Object.keys(reports).sort(byCodePoint)) {
      const [how, body] = reports[key]!;
      if (how === CLEARED || how === NOT_JUDGED) continue;
      if (how === UNREAD) {
        problems.push(
          `lens ${key}: its newest report reads nothing and only an override that is no person's covers it, so its ` +
            `findings cannot be read (issue #99): that lens posts a new report, or ${way}`,
        );
        continue;
      }
      // a loose comment without the lens marker reads as reportProblem read it to hold the head (held): its title
      // line and its `not safe to merge` prose are findings too, so an agent's override clears none of them
      const [said, section] = readFindings(body, how === LOOSE && !hasMarker(body));
      for (const [kind, line] of said) found.push([key, kind, line]);
      if ((how === REPORT || how === STALE) && said.length === 0 && !section) {
        problems.push(
          `lens ${key}: its newest report has no findings section, so it cannot be judged (issue #99): write ` +
            "`blocker: none` and `major: none`, or the findings, as lines of the report body (findings in inline " +
            "review comments are not read)",
        );
      }
    }
    for (const [key, kind, line] of found) {
      if (reports[key]![0] === STALE) {
        // lens_start starts that lens again: its report reads an older commit
        problems.push(
          `lens ${key} reported a ${kind} at an older commit that no later round cleared (issue #99): ${repr(line)}; ` +
            "an override that is no person's stands in for its read, never for its finding: " +
            `lens ${key} posts a new report on this head with no blocker or major (\`major: none\`); or ${way}`,
        );
        continue;
      }
      const again = `fix it, and lens ${key} posts a new report on the fixed head with no blocker or major (\`major: none\`); or ${way}`;
      problems.push(
        `lens ${key} reported a ${kind} that no later round cleared (issue #99): ${repr(line)}; ${again}`,
      );
    }
  }
  return {
    round: n,
    reads,
    approach: review.rounds.approach_at !== null && n >= review.rounds.approach_at && !decided,
    overCap,
    findings: found,
    problems,
  };
}

/**
 * The problems of `rounds` that are not an open finding: a lens report the gate cannot judge (it reads nothing, or has
 * no findings section). judgeRounds lists the findings last.
 */
export function unjudgedProblems(rounds: Rounds): ReadonlyArray<string> {
  return rounds.problems.slice(0, rounds.problems.length - rounds.findings.length);
}

/**
 * The approach lens of a round that requires it. A block whose approach_at is a number but that names no lens (one
 * the type does not allow, from an older reader or a cast) throws ReviewPlanError: never read as no approach lens.
 */
function approachLensOf(review: ReviewBlock): string {
  const { approach_at: at, approach_lens: name } = review.rounds;
  if (typeof name !== "string") {
    throw new ReviewPlanError({
      reason: `rounds.approach_at is ${at}, but the config names no approach lens (rounds.approach_lens)`,
    });
  }
  return name;
}

/** One line for the check summary. */
export function roundsText(review: ReviewBlock, rounds: Rounds): string {
  let said = `round ${rounds.round} of ${review.rounds.max}`;
  if (rounds.reads > rounds.round) {
    said += ` (${rounds.reads} reads: a read after a round with no blocker or major is no round)`;
  }
  if (rounds.approach) {
    said += `, approach lens ${approachLensOf(review)} required from round ${review.rounds.approach_at}`;
  }
  if (!review.findings) said += "; findings are not judged (findings: false)";
  return (
    said +
    (rounds.problems.length ? `; ${rounds.problems.join("; ")}` : "; no blocker or major open")
  );
}

/** The lenses an enforced head needs, by lens key: the plan's, and the approach lens when the rounds require it. */
export function requiredLenses(
  review: ReviewBlock,
  plan: ReviewPlan,
  rounds: Rounds,
): Map<string, string> {
  const required = new Map<string, string>();
  const add = (name: string) => required.has(lensKey(name)) || required.set(lensKey(name), name);
  plan.lenses.forEach(add);
  if (rounds.approach) add(approachLensOf(review));
  return required;
}
