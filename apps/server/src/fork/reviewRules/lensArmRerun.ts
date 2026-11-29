/**
 * Fork: once `lens_arm` armed a head (review rules T5 part 3), the head check's red runs on it are re-run: a run read
 * the posts before T3's override or the last lens, and a comment does not run a CI job again. Every workflow's red run,
 * not only the newest; waited for while one still reads; only while the armed head is still the pull request's.
 */
import * as Effect from "effect/Effect";

import type { LensReadError, PullRead } from "./lensStartRun.ts";

/** One run of the head check on a commit, from `GET repos/<repo>/commits/<sha>/check-runs`. */
export interface HeadCheckRun {
  readonly id: number;
  readonly status: string;
  readonly conclusion: string | null;
  /** The GitHub App that made it (`github-actions` for a job of a workflow); null: not said. */
  readonly app: string | null;
  readonly suite: number | null;
  /** The workflow run and job of an Actions run, from its `details_url`; null: none there. */
  readonly workflowRun: number | null;
  readonly job: number | null;
  readonly url: string | null;
  readonly startedAt: string | null;
}

/** Conclusions that leave the check not passed, which a re-run of the same head may turn green. */
const RED = new Set(["failure", "cancelled", "timed_out", "startup_failure"]);
/** A run that reads the posts right now: it may have read them before T3's override went up. */
const READING = "in_progress";

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const JOB_URL = /\/actions\/runs\/(\d+)\/job\/(\d+)(?:[/?#]|$)/u;

/**
 * The runs of `name` in one check-runs answer; null: not that answer's shape, or one page did not hold all of them
 * (GitHub lists at most 100 a page). Another check's runs are left out (the query names the check, but a check name
 * only matches by its exact text).
 */
export function parseHeadCheckRuns(
  answer: unknown,
  name: string,
): ReadonlyArray<HeadCheckRun> | null {
  if (!isRecord(answer) || !Array.isArray(answer.check_runs)) return null;
  const listed = answer.check_runs;
  if (typeof answer.total_count === "number" && answer.total_count > listed.length) return null;
  const runs: HeadCheckRun[] = [];
  for (const run of listed) {
    if (!isRecord(run) || typeof run.id !== "number" || typeof run.status !== "string") return null;
    if (run.name !== name) continue;
    const details = typeof run.details_url === "string" ? run.details_url : null;
    const job = details === null ? null : JOB_URL.exec(details);
    runs.push({
      id: run.id,
      status: run.status,
      conclusion: typeof run.conclusion === "string" ? run.conclusion : null,
      app: isRecord(run.app) && typeof run.app.slug === "string" ? run.app.slug : null,
      suite:
        isRecord(run.check_suite) && typeof run.check_suite.id === "number"
          ? run.check_suite.id
          : null,
      workflowRun: job === null ? null : Number(job[1]),
      job: job === null ? null : Number(job[2]),
      url: typeof run.html_url === "string" ? run.html_url : details,
      startedAt: typeof run.started_at === "string" ? run.started_at : null,
    });
  }
  return runs;
}

export interface HeadCheckReruns {
  /** Red Actions runs, the newest of each workflow run: T3 re-runs their jobs. */
  readonly rerun: ReadonlyArray<HeadCheckRun>;
  /** Runs reading the posts now: they may end red on a read from before the override. */
  readonly reading: ReadonlyArray<HeadCheckRun>;
  /** Red runs another App made (the gate App): T3 cannot re-run them; that App runs again on its own events. */
  readonly otherApp: ReadonlyArray<HeadCheckRun>;
}

/**
 * The newest run of each workflow run (or check suite, for a run that is not an Actions job) decides that one: an
 * older red run a re-run already replaced is never re-run again, and a run queued or in progress is never re-run
 * (a second one would only wait for it). A green, neutral or skipped one needs nothing.
 */
export function planHeadCheckReruns(runs: ReadonlyArray<HeadCheckRun>): HeadCheckReruns {
  const newest = new Map<string, HeadCheckRun>();
  for (const run of runs) {
    const key =
      run.workflowRun !== null ? `run:${run.workflowRun}` : `suite:${run.suite ?? `id${run.id}`}`;
    const seen = newest.get(key);
    if (seen === undefined || run.id > seen.id) newest.set(key, run);
  }
  const rerun: HeadCheckRun[] = [];
  const reading: HeadCheckRun[] = [];
  const otherApp: HeadCheckRun[] = [];
  for (const run of [...newest.values()].toSorted((a, b) => a.id - b.id)) {
    if (run.status === READING) reading.push(run);
    if (run.status !== "completed" || run.conclusion === null || !RED.has(run.conclusion)) {
      continue;
    }
    if (run.app === "github-actions" && run.job !== null) rerun.push(run);
    else otherApp.push(run);
  }
  return { rerun, reading, otherApp };
}

export type RerunAnswer =
  | { readonly type: "rerun" }
  | { readonly type: "refused"; readonly reason: string };

/** What the re-run step asks GitHub (LensArmWorld has it all). */
export interface HeadCheckWorld {
  readonly readPull: (number: number) => Effect.Effect<PullRead | null, LensReadError>;
  /** The runs of check `name` on commit `sha` (parseHeadCheckRuns). */
  readonly headCheckRuns: (
    sha: string,
    name: string,
  ) => Effect.Effect<ReadonlyArray<HeadCheckRun>, LensReadError>;
  /** `POST repos/<repo>/actions/jobs/<job>/rerun`: that job again, on the same commit. */
  readonly rerunJob: (job: number) => Effect.Effect<RerunAnswer, LensReadError>;
  /** One pause before the runs are read again, while one still reads the posts (10 s on the server). */
  readonly pause: Effect.Effect<void>;
}

/** Reads of the runs after the first, while one still reads the posts: about a minute on the server. */
export const READING_WAITS = 6;

export interface HeadChecksDone {
  /** The runs T3 re-ran now. */
  readonly rerun: ReadonlyArray<string>;
  /** What was left, and why (each a sentence). */
  readonly notes: ReadonlyArray<string>;
}

const short = (sha: string) => sha.slice(0, 7);
const urlOf = (run: HeadCheckRun) => run.url ?? `check run ${run.id}`;

/**
 * Re-runs every red run of the head check on `head` that T3 can re-run. Never fails: the head is armed already, so a
 * problem is a note that says what to do, and a later `lens_arm` call (it posts nothing twice) runs this again.
 */
export const rerunRedHeadChecks = Effect.fn("lensArm.rerunHeadChecks")(function* (
  world: HeadCheckWorld,
  args: { readonly pr: number; readonly head: string; readonly check: string },
) {
  const { pr, head, check } = args;
  return yield* Effect.gen(function* () {
    let plan = planHeadCheckReruns(yield* world.headCheckRuns(head, check));
    for (let wait = 0; plan.reading.length > 0 && wait < READING_WAITS; wait++) {
      yield* world.pause;
      plan = planHeadCheckReruns(yield* world.headCheckRuns(head, check));
    }
    const notes: string[] = [];
    for (const run of plan.reading) {
      notes.push(
        `the ${check} run at ${urlOf(run)} is still running; if it ends red, call lens_arm again: it re-runs it and ` +
          "posts nothing twice",
      );
    }
    for (const run of plan.otherApp) {
      notes.push(
        `${urlOf(run)} is red and was made by ${run.app ?? "an App"}, not by a GitHub Actions job, so T3 does ` +
          "not re-run it: that App judges the head again on a new comment, review or dispatch (the head-check " +
          'README, "Run again after a review")',
      );
    }
    const rerun: string[] = [];
    if (plan.rerun.length > 0) {
      // Never a run of a head that is no longer the pull request's: a push since gets its own runs.
      const pull = yield* world.readPull(pr);
      const now = pull?.head.toLowerCase() ?? null;
      if (now !== head.toLowerCase()) {
        notes.push(
          `the pull request's head is ${now === null ? "not readable" : short(now)} now, not ${short(head)}, ` +
            `so T3 re-ran no ${check} run of ${short(head)}`,
        );
        return { rerun, notes } satisfies HeadChecksDone;
      }
      for (const run of plan.rerun) {
        const answer = yield* world.rerunJob(run.job!);
        if (answer.type === "rerun") rerun.push(urlOf(run));
        else {
          notes.push(
            `GitHub did not re-run ${urlOf(run)} (${answer.reason}): re-run it (Actions, "Re-run jobs"), ` +
              "or call lens_arm again",
          );
        }
      }
    }
    return { rerun, notes } satisfies HeadChecksDone;
  }).pipe(
    Effect.catchTags({
      LensReadError: (error: LensReadError) =>
        Effect.succeed({
          rerun: [],
          notes: [
            `T3 could not read or re-run the ${check} runs of ${short(head)} (${error.message}): if one stays ` +
              "red, call lens_arm again, or re-run it",
          ],
        } satisfies HeadChecksDone),
    }),
  );
});

/** The sentence `lens_arm`'s armed answer adds; empty: nothing was red or left. */
export function headChecksSentence(done: HeadChecksDone, check: string): string {
  const rerun =
    done.rerun.length === 0
      ? ""
      : ` T3 re-ran ${done.rerun.length === 1 ? "a red run" : `${done.rerun.length} red runs`} of ${check} on ` +
        `this head (${done.rerun.join(", ")}): ${done.rerun.length === 1 ? "it reads" : "they read"} the posts again.`;
  const notes = done.notes.map((note) => ` ${note[0]!.toUpperCase()}${note.slice(1)}.`).join("");
  return `${rerun}${notes}`;
}
