/**
 * Fork: review rounds run by code, part 1, as pure logic. For one pull request head, from lens_arm's own judging:
 * wait for a lens, one fix message for the writer, arm on green CI, wait for CI, or the owner (the last round is not
 * safe, or a report cannot be judged). Sending, waking and calling lens_arm are part 2.
 */
import { planLensArm, type LensArmCode, type LensArmInput, type LensArmJudged } from "./lensArm.ts";
import type { FindingKind } from "./findings.ts";

/** The head's CI result as the queue reads it (`fork-ci-result`). */
export type RoundCi = "green" | "red" | "pending";

export interface RoundStepInput extends Omit<LensArmInput, "pr"> {
  /** The pull request, and the head the caller expects (lens_arm's call, never with a `why`). */
  readonly pr: { readonly number: number; readonly head?: string };
  /** The head's CI result; null: not read. */
  readonly ci: RoundCi | null;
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
  | { readonly kind: "arm"; readonly pr: number; readonly head: string; readonly round: number }
  | {
      readonly kind: "ci";
      readonly pr: number;
      readonly head: string;
      readonly round: number;
      readonly ci: RoundCi | null;
    }
  | {
      readonly kind: "owner";
      readonly pr: number;
      readonly head: string | null;
      /** Once per head. */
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
    ...findings.map(([lens, kind, line]) => `- lens ${lens}, ${kind}: ${line}`),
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
    return input.ci === "green"
      ? { kind: "arm", pr, head: plan.head, round: plan.round }
      : { kind: "ci", pr, head: plan.head, round: plan.round, ci: input.ci };
  }
  if (CALLER_CODES.has(plan.code)) {
    return { kind: "refused", pr, code: plan.code, reason: plan.reason };
  }
  const head = input.pull?.head.toLowerCase() ?? null;
  const owner = (reason: string): RoundStep => ({
    kind: "owner",
    pr,
    head,
    key: `review-round-owner:${pr}:${head}`,
    reason,
  });
  const judged = plan.judged;
  // A refusal lens_arm did not judge (a comment the gate cannot read, a quick check that holds the head): a person.
  if (judged === undefined || head === null) return owner(plan.reason);
  if (judged.overCap) return owner(plan.reason);
  if (judged.unread.length > 0) {
    return { kind: "wait", pr, head, round: judged.round, lenses: judged.unread };
  }
  if (judged.unjudged.length > 0) return owner(judged.unjudged.join("; "));
  if (judged.findings.length === 0) return owner(plan.reason);
  if (judged.round >= judged.cap) {
    return owner(
      `review round ${judged.round} of ${judged.cap} is not safe, and no round is left: ` +
        judged.findings.map(([lens, kind, line]) => `lens ${lens}, ${kind}: ${line}`).join("; "),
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
