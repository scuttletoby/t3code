/**
 * Fork (issue 880): the armed PR sweep's judge. Pure: one pull request now and what the last sweep
 * remembered in; a verdict (wake: blocked, conflict, red, stalled, disarmed, closed; waiting; green;
 * drop) and what to remember out. The rules: docs/fork/README.md, `server.armedSweep`.
 */
import type { ArmedSweepSettings } from "@t3tools/contracts";

import { detectLoop } from "../budgets/loopDetector.ts";

/** The merge conveyor's label for a pull request it could not merge (fork-kit/labels). */
export const BLOCKED_LABEL = "fork:merge-blocked";

/** How long auto-merge must stay off before it is a reason (the queue's own off-and-on is shorter). */
export const DISARM_GRACE_MS = 15 * 60_000;

export type CheckState = "pending" | "success" | "failure";

export interface ArmedCheck {
  readonly name: string;
  readonly state: CheckState;
  /** When it ended (ms), for a failure; null while running or when GitHub gave none. */
  readonly completedAt: number | null;
}

/** One pull request as this sweep's list call showed it. */
export interface ArmedPull {
  readonly id: string;
  readonly repository: string;
  readonly number: number;
  readonly url: string;
  readonly title: string;
  readonly state: "open" | "closed" | "merged";
  readonly armed: boolean;
  readonly head: string;
  readonly mergeable: "mergeable" | "conflicting" | "unknown";
  readonly checks: ReadonlyArray<ArmedCheck>;
  readonly labels: ReadonlyArray<string>;
}

/** One head of a followed pull request whose checks all ended (issue 860's loop detector). */
export interface JudgedPush {
  readonly head: string;
  readonly result: "green" | "red";
  /** The checks that failed on it; empty when green. */
  readonly failures: ReadonlyArray<string>;
}

/** Judged heads kept per pull request, newest last: the loop detector looks at 3 or 4. */
export const PUSHES_KEPT = 10;

/** What the sweep remembers of a followed pull request between sweeps (the state file). */
export interface Tracked {
  readonly id: string;
  readonly repository: string;
  readonly number: number;
  readonly url: string;
  readonly title: string;
  readonly head: string;
  /** First sweep this head was seen not green; null while green. */
  readonly notGreenSince: number | null;
  /** First sweep auto-merge was seen off; null while on. */
  readonly offSince: number | null;
  /** When this head's newest failure ended, once every check had ended; null when none. */
  readonly failedAt: number | null;
  /** First sweep this head was seen running again after that failure (its re-run); null else. */
  readonly rerunSince: number | null;
  /** First sweep GitHub did not resolve this followed id (a deleted repository); null else. */
  readonly missingSince: number | null;
  /** Auto-merge was on at some sweep; false: followed only for the blocked label. */
  readonly armedSeen: boolean;
  /** Its heads whose checks all ended, in push order, newest last (at most `PUSHES_KEPT`). */
  readonly pushes: ReadonlyArray<JudgedPush>;
}

export type WakeReason = "blocked" | "conflict" | "red" | "stalled" | "disarmed" | "closed";

export type Verdict =
  | { readonly type: "green" }
  /** Not green, not (yet) a reason: listed, nothing sent. */
  | { readonly type: "waiting"; readonly detail: string }
  | { readonly type: "wake"; readonly reason: WakeReason; readonly detail: string }
  /** Not followed (any more): merged, or never armed. */
  | { readonly type: "drop" };

export interface Judged {
  readonly verdict: Verdict;
  /** What to remember for the next sweep; null forgets it. */
  readonly next: Tracked | null;
  /**
   * A last wake (closed, disarmed): `next` is kept only until this wake is sent, so a wake that
   * did not go (no slot, a send error, a stop, no thread, dry) is asked again next sweep.
   */
  readonly final?: true;
}

type JudgeSettings = Pick<
  ArmedSweepSettings,
  "stallMinutes" | "rerunGraceMinutes" | "aggregateChecks"
>;

const minutes = (ms: number) => `${Math.max(0, Math.floor(ms / 60_000))} min`;

const trackedOf = (pull: ArmedPull, previous: Tracked | undefined): Tracked => {
  const sameHead = previous?.head === pull.head;
  return {
    id: pull.id,
    repository: pull.repository,
    number: pull.number,
    url: pull.url,
    title: pull.title,
    head: pull.head,
    notGreenSince: sameHead ? previous.notGreenSince : null,
    offSince: previous?.offSince ?? null,
    failedAt: sameHead ? previous.failedAt : null,
    rerunSince: sameHead ? previous.rerunSince : null,
    missingSince: null,
    armedSeen: pull.armed || (previous?.armedSeen ?? false),
    pushes: previous?.pushes ?? [],
  };
};

/**
 * The head's newest result, as its newest push: a re-run's result replaces the head's earlier one,
 * and a head pushed again (back to an older commit) moves to the end.
 */
function recordPush(
  pushes: ReadonlyArray<JudgedPush>,
  push: JudgedPush,
): ReadonlyArray<JudgedPush> {
  return [...pushes.filter((entry) => entry.head !== push.head), push].slice(-PUSHES_KEPT);
}

/**
 * What the loop check counts as a red head's failures: its failed checks, less the aggregate ones
 * (a job that needs every other job fails with any of them, so on its own it would make any 3 red
 * pushes look like one failure). An aggregate is kept when it is all that failed, so a red gate
 * still counts.
 */
function loopFailures(
  failures: ReadonlyArray<string>,
  aggregates: ReadonlyArray<string>,
): ReadonlyArray<string> {
  const own = failures.filter((name) => !aggregates.includes(name));
  return own.length > 0 ? own : failures;
}

/**
 * Said with a red wake when the pull request goes round in circles (the same check red on 3
 * pushes in a row, or 3 pushes with no fewer failures): another fix round like the last ones is
 * unlikely to help, so the owning thread hears that, not only the failing checks. The history keeps
 * every failed check; the aggregates are left out here, so a changed setting applies to it too.
 */
function loopNote(
  pull: ArmedPull,
  pushes: ReadonlyArray<JudgedPush>,
  aggregates: ReadonlyArray<string>,
): string {
  const heads = pushes.map((push) => ({
    ...push,
    failures: loopFailures(push.failures, aggregates),
  }));
  const loop = detectLoop({ task: `${pull.repository}#${pull.number}`, heads });
  if (loop.kind === "continue") return "";
  return `; going round in circles: ${loop.why} Find the cause by hand or change the approach, not another fix round like the last ones`;
}

/** One check per name: a pending run wins, else the one that ended last (a re-run's attempt). */
export function latestChecks(checks: ReadonlyArray<ArmedCheck>): ReadonlyArray<ArmedCheck> {
  const byName = new Map<string, ArmedCheck>();
  for (const check of checks) {
    const seen = byName.get(check.name);
    if (
      seen === undefined ||
      (seen.state !== "pending" &&
        (check.state === "pending" || (check.completedAt ?? 0) >= (seen.completedAt ?? 0)))
    ) {
      byName.set(check.name, check);
    }
  }
  return [...byName.values()];
}

export function judgePull(input: {
  readonly pull: ArmedPull;
  readonly previous: Tracked | undefined;
  readonly nowMs: number;
  readonly settings: JudgeSettings;
}): Judged {
  const { pull, previous, nowMs, settings } = input;
  if (pull.state === "merged") return { verdict: { type: "drop" }, next: null };
  if (pull.state === "closed") {
    return previous === undefined
      ? { verdict: { type: "drop" }, next: null }
      : {
          verdict: { type: "wake", reason: "closed", detail: "closed without merging" },
          next: trackedOf(pull, previous),
          final: true,
        };
  }
  if (pull.labels.includes(BLOCKED_LABEL)) {
    const next = trackedOf(pull, previous);
    const failed = latestChecks(pull.checks).filter((check) => check.state === "failure");
    const why = [
      ...(pull.mergeable === "conflicting" ? ["conflict with its base"] : []),
      ...(failed.length > 0 ? [`failing: ${failed.map((check) => check.name).join(", ")}`] : []),
    ];
    return {
      verdict: {
        type: "wake",
        reason: "blocked",
        detail: `labelled ${BLOCKED_LABEL}${why.length > 0 ? `: ${why.join("; ")}` : ""}`,
      },
      // The disarm clock starts once the label is off: the blocked wake already says it all.
      next: { ...next, offSince: null, notGreenSince: next.notGreenSince ?? nowMs },
    };
  }
  if (!pull.armed) {
    // Never followed, or followed for the blocked label alone that is now off: nothing to say.
    if (previous === undefined || !previous.armedSeen) {
      return { verdict: { type: "drop" }, next: null };
    }
    const offSince = previous.offSince ?? nowMs;
    if (nowMs - offSince >= DISARM_GRACE_MS) {
      return {
        verdict: {
          type: "wake",
          reason: "disarmed",
          detail: `auto-merge turned off ${minutes(nowMs - offSince)} ago`,
        },
        next: { ...trackedOf(pull, previous), offSince },
        final: true,
      };
    }
    return {
      verdict: { type: "waiting", detail: `auto-merge off for ${minutes(nowMs - offSince)}` },
      next: { ...trackedOf(pull, previous), offSince },
    };
  }
  const base = { ...trackedOf(pull, previous), offSince: null };
  /** `stallFrom`: where the stall clock starts (a re-run's own start; else the since-when). */
  const notGreen = (
    detail: string,
    reason?: WakeReason,
    remember: Partial<Tracked> = {},
    stallFrom?: number,
  ): Judged => {
    const since = base.notGreenSince ?? nowMs;
    const next = { ...base, ...remember, notGreenSince: since };
    if (reason !== undefined) return { verdict: { type: "wake", reason, detail }, next };
    const stalledFor = nowMs - (stallFrom ?? since);
    if (stalledFor >= settings.stallMinutes * 60_000) {
      return {
        verdict: {
          type: "wake",
          reason: "stalled",
          detail: `${detail} for ${minutes(stalledFor)}`,
        },
        next,
      };
    }
    return { verdict: { type: "waiting", detail }, next };
  };
  if (pull.mergeable === "conflicting") return notGreen("conflict with its base", "conflict");
  const checks = latestChecks(pull.checks);
  if (checks.length === 0) return notGreen("no checks");
  if (checks.some((check) => check.state === "pending")) {
    const pending = checks.filter((check) => check.state === "pending").map((check) => check.name);
    // Running again after this head failed (its one re-run): the re-run gets its own stall
    // time, counted from the first sweep that saw it running, not from the head's since-when.
    const rerun =
      base.failedAt !== null ||
      pull.checks.some((check) => check.state === "failure" && pending.includes(check.name));
    if (rerun) {
      const rerunSince = base.rerunSince ?? nowMs;
      return notGreen(
        `checks pending: ${pending.join(", ")} (a re-run)`,
        undefined,
        { rerunSince },
        rerunSince,
      );
    }
    return notGreen(`checks pending: ${pending.join(", ")}`);
  }
  const failed = checks.filter((check) => check.state === "failure");
  if (failed.length === 0) {
    return {
      verdict: { type: "green" },
      next: {
        ...base,
        notGreenSince: null,
        failedAt: null,
        rerunSince: null,
        pushes: recordPush(base.pushes, { head: pull.head, result: "green", failures: [] }),
      },
    };
  }
  const names = `failing: ${failed.map((check) => check.name).join(", ")}`;
  // A failure without an end time counts from the sweep that first saw this head not green.
  const endedAt = Math.max(
    ...failed.map((check) => check.completedAt ?? base.notGreenSince ?? nowMs),
  );
  const pushes = recordPush(base.pushes, {
    head: pull.head,
    result: "red",
    failures: failed.map((check) => check.name),
  });
  // Every check ended: a re-run that was running has finished (red), so its clock ends here.
  const ended = { ...base, failedAt: endedAt, rerunSince: null, pushes };
  const graceLeft = endedAt + settings.rerunGraceMinutes * 60_000 - nowMs;
  if (graceLeft > 0) {
    return notGreenOnly(
      ended,
      nowMs,
      `${names}; waiting ${minutes(graceLeft)} more for its one re-run`,
    );
  }
  return notGreen(`${names}${loopNote(pull, pushes, settings.aggregateChecks)}`, "red", {
    failedAt: endedAt,
    rerunSince: null,
    pushes,
  });
}

/** Red inside its re-run grace: listed and its time counted, never stalled (the re-run decides). */
function notGreenOnly(base: Tracked, nowMs: number, detail: string): Judged {
  return {
    verdict: { type: "waiting", detail },
    next: { ...base, notGreenSince: base.notGreenSince ?? nowMs },
  };
}

/** The once-per key: one wake per pull request, head and reason. */
export const wakeKey = (
  pull: Pick<Tracked, "repository" | "number" | "head">,
  reason: WakeReason,
) => `${headKey(pull)}:${reason}`;

/** The cap's key: every reason of one head counts against `maxWakesPerHead`. */
export const headKey = (pull: Pick<Tracked, "repository" | "number" | "head">) =>
  `${pull.repository}#${pull.number}@${pull.head}`;
