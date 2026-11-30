/**
 * Fork: review rounds run by code, part 1, as pure logic. For one pull request head, from lens_arm's own judging:
 * wait for a lens, one fix message for the writer, arm on green CI, wait for CI, or the owner (the last round is not
 * safe, or a report cannot be judged). Sending, waking and calling lens_arm are part 2.
 */
import { planLensArm, type LensArmCode, type LensArmInput, type LensArmJudged } from "./lensArm.ts";
import type { FindingKind } from "./findings.ts";
import type { HeadCheckRun } from "./lensArmRerun.ts";

/**
 * The head's CI result as the queue reads it (`fork-ci-result`). Unknown: the config names no head check, so T3
 * cannot tell (lens_arm still reads the required checks when it is called).
 */
export type RoundCi = "green" | "red" | "pending" | "unknown";

/** A CI result and the commit it is of: only a result of the head the step judges counts. */
export interface RoundCiResult {
  readonly sha: string;
  readonly result: RoundCi;
}

/** A finished run's conclusions GitHub counts as passing for a required check. */
const PASSING = new Set(["success", "neutral", "skipped"]);

/**
 * The head's CI result from the runs of the config's head check on it: as GitHub judges a required check, only the
 * newest run of each app counts (a re-run replaces the red run before it). Green: every app's newest run passed; red:
 * one finished and did not; pending: one has not finished, or there is no run yet.
 */
export function roundCiOf(runs: ReadonlyArray<HeadCheckRun>): RoundCi {
  const newest = new Map<string, HeadCheckRun>();
  for (const run of runs) {
    const app = run.app ?? "";
    const seen = newest.get(app);
    if (seen === undefined || run.id > seen.id) newest.set(app, run);
  }
  if (newest.size === 0) return "pending";
  const last = [...newest.values()];
  if (last.some((run) => run.status !== "completed")) return "pending";
  return last.every((run) => PASSING.has(run.conclusion ?? "")) ? "green" : "red";
}

export interface RoundStepInput extends Omit<LensArmInput, "pr"> {
  /** The pull request, and the head the caller expects (lens_arm's call, never with a `why`). */
  readonly pr: { readonly number: number; readonly head?: string };
  /** The CI result the caller read, with its commit; null: not read. A result of another commit is not read. */
  readonly ci: RoundCiResult | null;
}

export type RoundFinding = readonly [lens: string, kind: FindingKind, line: string];

export type RoundStep =
  | {
      readonly kind: "wait";
      readonly pr: number;
      readonly head: string;
      readonly round: number;
      /** The lenses that do not read this head yet. */
      readonly lenses: ReadonlyArray<string>;
    }
  | {
      readonly kind: "fix";
      readonly pr: number;
      readonly head: string;
      readonly round: number;
      readonly cap: number;
      /** Once per head: a repeat of the step for the same head sends nothing more. */
      readonly key: string;
      /** The one message the writer thread gets. */
      readonly message: string;
      readonly findings: ReadonlyArray<RoundFinding>;
    }
  | {
      readonly kind: "arm";
      readonly pr: number;
      readonly head: string;
      readonly round: number;
      /** Green, or unknown: no head check in the config, so the orchestrator arms and lens_arm reads the checks. */
      readonly ci: "green" | "unknown";
    }
  | {
      readonly kind: "ci";
      readonly pr: number;
      readonly head: string;
      readonly round: number;
      /** This head's CI result; null: not read, or the result read is of another commit. Red: the orchestrator hears. */
      readonly ci: Exclude<RoundCi, "green" | "unknown"> | null;
    }
  | {
      readonly kind: "owner";
      readonly pr: number;
      readonly head: string | null;
      /**
       * Once per head and reason (`review-round-owner:<pr>:<head>:<class>:<hash of the reason>`, past the cap with no
       * hash): a second, different reason on one head wakes the owner again, the same reason does not.
       */
      readonly key: string;
      readonly reason: string;
    }
  | {
      readonly kind: "refused";
      readonly pr: number;
      readonly code: LensArmCode;
      readonly reason: string;
    };

/** lens_arm refusals about the call or what was read: the step cannot judge the head, and the caller is told. */
const CALLER_CODES: ReadonlySet<LensArmCode> = new Set([
  "off",
  "call",
  "noPull",
  "notOpen",
  "draft",
  "moved",
  "base",
  "config",
]);

const short = (sha: string) => sha.slice(0, 12);

/** Why the owner is woken: past the cap, a report the gate does not count, one it cannot judge, the last round, or a refusal. */
type OwnerClass = "cap" | "uncounted" | "unjudged" | "last" | "refused";

/** FNV-1a of `text`, 8 hex digits: a short, stable name for one owner reason (or finding set) in its key. */
export function reasonHash(text: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(16).padStart(8, "0");
}

/** One finding as a line: its own text when it already starts with its kind (`major: x`), else the kind first. */
const findingText = ([lens, kind, line]: RoundFinding): string =>
  new RegExp(`^[\\W_]*${kind}\\b`, "iu").test(line)
    ? `lens ${lens}: ${line}`
    : `lens ${lens}, ${kind}: ${line}`;

/** The writer's one message for a round's open findings. */
function fixMessage(
  pr: number,
  head: string,
  judged: Pick<LensArmJudged, "round" | "cap">,
  findings: ReadonlyArray<RoundFinding>,
): string {
  return [
    `Review round ${judged.round} of ${judged.cap} on #${pr} (head ${short(head)}): every lens read this head and ` +
      `found ${findings.length === 1 ? "one blocker or major" : `${findings.length} blockers or majors`}.`,
    ...findings.map((finding) => `- ${findingText(finding)}`),
    "Fix them all in one push, then stop: the lenses read the new head. A finding you think is wrong: say why in a " +
      "pull request comment instead of changing the code.",
  ].join("\n");
}

export function planRoundStep(input: RoundStepInput): RoundStep {
  const pr = input.pr.number;
  // Never with a `why`: the step judges the head as it stands, it never plans an override.
  const call = {
    number: pr,
    ...(input.pr.head === undefined ? {} : { head: input.pr.head }),
  };
  const plan = planLensArm({ ...input, pr: call });
  if (plan.kind === "arm") {
    // Only a CI result of this head counts: a result of another commit is not read.
    const ci =
      input.ci !== null && input.ci.sha.toLowerCase() === plan.head ? input.ci.result : null;
    return ci === "green" || ci === "unknown"
      ? { kind: "arm", pr, head: plan.head, round: plan.round, ci }
      : { kind: "ci", pr, head: plan.head, round: plan.round, ci };
  }
  if (CALLER_CODES.has(plan.code)) {
    return { kind: "refused", pr, code: plan.code, reason: plan.reason };
  }
  const head = input.pull?.head.toLowerCase() ?? null;
  const owner = (why: OwnerClass, reason: string): RoundStep => ({
    kind: "owner",
    pr,
    head,
    key: `review-round-owner:${pr}:${head}:${why}${why === "cap" ? "" : `:${reasonHash(reason)}`}`,
    reason,
  });
  const judged = plan.judged;
  // A refusal lens_arm did not judge (a comment the gate cannot read, a quick check that holds the head): a person.
  if (judged === undefined || head === null) return owner("refused", plan.reason);
  if (judged.overCap) return owner("cap", plan.reason);
  // A report of this head the gate does not count (edited, hidden, no full sha): waiting never settles it.
  if (judged.uncounted.length > 0) return owner("uncounted", judged.uncounted.join("; "));
  if (judged.unread.length > 0) {
    return { kind: "wait", pr, head, round: judged.round, lenses: judged.unread };
  }
  if (judged.unjudged.length > 0) return owner("unjudged", judged.unjudged.join("; "));
  if (judged.findings.length === 0) return owner("unjudged", plan.reason);
  if (judged.round >= judged.cap) {
    return owner(
      "last",
      `review round ${judged.round} of ${judged.cap} is not safe, and no round is left: ` +
        judged.findings.map(findingText).join("; "),
    );
  }
  return {
    kind: "fix",
    pr,
    head,
    round: judged.round,
    cap: judged.cap,
    key: `review-round-fix:${pr}:${head}`,
    message: fixMessage(pr, head, judged, judged.findings),
    findings: judged.findings,
  };
}
