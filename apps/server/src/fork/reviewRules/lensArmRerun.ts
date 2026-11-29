/**
 * Fork: once `lens_arm` armed a head (review rules T5 part 3), the head check's red runs on it are re-run: a run read
 * the posts before T3's override or the last lens, and a comment does not run a CI job again. Each workflow's newest
 * run decides that workflow (an older run of it would judge an old base and config again); waited for while one still
 * reads, within a time bound; only while the armed head is still the pull request's.
 */
import * as Clock from "effect/Clock";
import * as Duration from "effect/Duration";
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

/** A workflow run of the head check's runs, from `GET repos/<repo>/actions/runs/<id>` and its latest jobs. */
export interface WorkflowRunRead {
  /** The workflow it is a run of: the newest run of each workflow decides that workflow. */
  readonly workflow: number;
  /** GitHub re-runs no job of a workflow run that is not `completed` (other jobs still run). */
  readonly status: string;
  /** The job ids of its latest attempt (`jobs?filter=latest`): an older attempt's job was re-run already. */
  readonly jobs: ReadonlyArray<number>;
}

/** One workflow run's read; null: not that shape, or its latest jobs did not fit on one page. */
export function parseWorkflowRun(run: unknown, jobs: unknown): WorkflowRunRead | null {
  if (!isRecord(run) || typeof run.workflow_id !== "number" || typeof run.status !== "string") {
    return null;
  }
  if (!isRecord(jobs) || !Array.isArray(jobs.jobs)) return null;
  if (typeof jobs.total_count === "number" && jobs.total_count > jobs.jobs.length) return null;
  const ids: number[] = [];
  for (const job of jobs.jobs) {
    if (!isRecord(job) || typeof job.id !== "number") return null;
    ids.push(job.id);
  }
  return { workflow: run.workflow_id, status: run.status, jobs: ids };
}

export interface HeadCheckReruns {
  /** Red Actions runs, in the newest run of their workflow and its latest attempt: T3 re-runs their jobs. */
  readonly rerun: ReadonlyArray<HeadCheckRun>;
  /** Runs reading the posts now: they may end red on a read from before the override. */
  readonly reading: ReadonlyArray<HeadCheckRun>;
  /** Red Actions runs whose workflow run still runs other jobs: GitHub refuses their re-run until it ends. */
  readonly blocked: ReadonlyArray<HeadCheckRun>;
  /**
   * Red runs T3 cannot re-run: another App made them (the gate App, which runs again on its own events), or an
   * Actions run with no job link.
   */
  readonly otherApp: ReadonlyArray<HeadCheckRun>;
}

const isJob = (run: HeadCheckRun): run is HeadCheckRun & { workflowRun: number; job: number } =>
  run.app === "github-actions" && run.workflowRun !== null && run.job !== null;

const isRed = (run: HeadCheckRun) =>
  run.status === "completed" && run.conclusion !== null && RED.has(run.conclusion);

/**
 * Which runs decide the check: an Actions job's, in the newest workflow run of its workflow and that run's latest
 * attempt, each by its own job id (else the newest in it); any other, the newest of its check suite. A run queued or
 * in progress is never re-run; a green, neutral or skipped one needs nothing.
 */
export function planHeadCheckReruns(
  runs: ReadonlyArray<HeadCheckRun>,
  workflowRuns: ReadonlyMap<number, WorkflowRunRead> = new Map(),
): HeadCheckReruns {
  const deciding: HeadCheckRun[] = [];
  // Actions jobs: the newest workflow run of each workflow.
  const newestOf = new Map<string, number>();
  for (const run of runs.filter(isJob)) {
    const read = workflowRuns.get(run.workflowRun);
    const key = read === undefined ? `run:${run.workflowRun}` : `workflow:${read.workflow}`;
    newestOf.set(key, Math.max(newestOf.get(key) ?? 0, run.workflowRun));
  }
  for (const workflowRun of newestOf.values()) {
    const inRun = runs.filter(isJob).filter((run) => run.workflowRun === workflowRun);
    const latest = new Set(workflowRuns.get(workflowRun)?.jobs ?? []);
    const current = inRun.filter((run) => latest.has(run.job));
    deciding.push(
      ...(current.length > 0 ? current : [inRun.reduce((a, b) => (b.id > a.id ? b : a))]),
    );
  }
  // Any other run: the newest of its check suite.
  const newestInSuite = new Map<string, HeadCheckRun>();
  for (const run of runs.filter((one) => !isJob(one))) {
    const key = `suite:${run.suite ?? `id${run.id}`}`;
    const seen = newestInSuite.get(key);
    if (seen === undefined || run.id > seen.id) newestInSuite.set(key, run);
  }
  deciding.push(...newestInSuite.values());

  const rerun: HeadCheckRun[] = [];
  const reading: HeadCheckRun[] = [];
  const blocked: HeadCheckRun[] = [];
  const otherApp: HeadCheckRun[] = [];
  for (const run of deciding.toSorted((a, b) => a.id - b.id)) {
    if (run.status === READING) reading.push(run);
    if (!isRed(run)) continue;
    if (!isJob(run)) otherApp.push(run);
    else if ((workflowRuns.get(run.workflowRun)?.status ?? "completed") !== "completed") {
      blocked.push(run);
    } else rerun.push(run);
  }
  return { rerun, reading, blocked, otherApp };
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
  /** A workflow run's workflow, status and latest jobs (parseWorkflowRun). */
  readonly workflowRun: (id: number) => Effect.Effect<WorkflowRunRead, LensReadError>;
  /** `POST repos/<repo>/actions/jobs/<job>/rerun`: that job again, on the same commit. */
  readonly rerunJob: (job: number) => Effect.Effect<RerunAnswer, LensReadError>;
  /** One pause of READING_PAUSE before the runs are read again, while one still reads the posts. */
  readonly pause: Effect.Effect<void>;
}

/** Between two reads of the runs while one still reads the posts. */
export const READING_PAUSE = Duration.seconds(10);
/**
 * How long a `lens_arm` call may take before its re-run step starts nothing new, from the call's start: under the
 * MCP tool timeout of a client (about 60 s for some), with room for one gh call of the step (lensStartServer.ts).
 */
export const ARM_CALL_BUDGET = Duration.seconds(35);

export interface HeadChecksDone {
  /** The runs T3 re-ran now. */
  readonly rerun: ReadonlyArray<string>;
  /** What was left, and why (each a sentence). */
  readonly notes: ReadonlyArray<string>;
}

const short = (sha: string) => sha.slice(0, 7);
const urlOf = (run: HeadCheckRun) => run.url ?? `check run ${run.id}`;
/** GitHub's refusal of a job re-run while its workflow run still runs. */
const STILL_RUNNING = /already running|is running|in progress/iu;
const afterRunEnds = (workflowRun: number | null) =>
  `call lens_arm again after workflow run ${workflowRun ?? "?"} ends: it re-runs what is red then and posts ` +
  "nothing twice";

/**
 * Re-runs every red run of the head check on `head` that T3 can re-run. Never fails: the head is armed already, so a
 * problem is a note that says what to do, the runs re-run before it stay in the answer, and a later `lens_arm` call
 * (it posts nothing twice) runs this again. Starts no pause or gh call past `deadline` (epoch ms).
 */
export const rerunRedHeadChecks = Effect.fn("lensArm.rerunHeadChecks")(function* (
  world: HeadCheckWorld,
  args: {
    readonly pr: number;
    readonly head: string;
    readonly check: string;
    readonly deadline: number;
  },
) {
  const { pr, head, check, deadline } = args;
  const rerun: string[] = [];
  const notes: string[] = [];
  const timeLeft = Effect.map(Clock.currentTimeMillis, (now) => deadline - now);
  const outOfTime = (what: string) =>
    notes.push(
      `T3 stopped before ${what}, so this call answers within a client's tool timeout: call lens_arm again, ` +
        "it re-runs what is red then and posts nothing twice",
    );
  return yield* Effect.gen(function* () {
    let runs = yield* world.headCheckRuns(head, check);
    let wait = planHeadCheckReruns(runs);
    while (wait.reading.length > 0 && (yield* timeLeft) > Duration.toMillis(READING_PAUSE)) {
      yield* world.pause;
      runs = yield* world.headCheckRuns(head, check);
      wait = planHeadCheckReruns(runs);
    }
    const workflowRuns = new Map<number, WorkflowRunRead>();
    for (const id of new Set(runs.filter(isJob).map((run) => run.workflowRun))) {
      if ((yield* timeLeft) <= 0) {
        outOfTime(`reading which workflow each red ${check} run is in`);
        return { rerun, notes } satisfies HeadChecksDone;
      }
      workflowRuns.set(id, yield* world.workflowRun(id));
    }
    const plan = planHeadCheckReruns(runs, workflowRuns);
    for (const run of plan.reading) {
      notes.push(
        `the ${check} run at ${urlOf(run)} is still running; if it ends red, call lens_arm again: it re-runs it and ` +
          "posts nothing twice",
      );
    }
    for (const run of plan.blocked) {
      notes.push(
        `the ${check} run at ${urlOf(run)} is red, but GitHub re-runs no job while its workflow run ` +
          `${run.workflowRun} still runs other jobs: ${afterRunEnds(run.workflowRun)}`,
      );
    }
    for (const run of plan.otherApp) {
      notes.push(
        run.app === "github-actions"
          ? `${urlOf(run)} is red and has no Actions job link, so T3 cannot re-run it: re-run its workflow ` +
              '(Actions, "Re-run jobs")'
          : `${urlOf(run)} is red and was made by ${run.app ?? "an App"}, not by GitHub Actions, so T3 does ` +
              "not re-run it: that App judges the head again on a new comment, review or dispatch (the head-check " +
              'README, "Run again after a review")',
      );
    }
    if (plan.rerun.length === 0) return { rerun, notes } satisfies HeadChecksDone;
    if ((yield* timeLeft) <= 0) {
      outOfTime(`re-running the red ${check} runs`);
      return { rerun, notes } satisfies HeadChecksDone;
    }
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
      if ((yield* timeLeft) <= 0) {
        outOfTime(`re-running ${urlOf(run)}`);
        break;
      }
      const answer = yield* world.rerunJob(run.job!).pipe(
        Effect.catchTags({
          LensReadError: (error: LensReadError) =>
            Effect.succeed({ type: "refused", reason: error.message } satisfies RerunAnswer),
        }),
      );
      if (answer.type === "rerun") rerun.push(urlOf(run));
      else if (STILL_RUNNING.test(answer.reason)) {
        notes.push(
          `GitHub did not re-run ${urlOf(run)} yet (${answer.reason}): ${afterRunEnds(run.workflowRun)}`,
        );
      } else {
        notes.push(
          `GitHub did not re-run ${urlOf(run)} (${answer.reason}): re-run it (Actions, "Re-run jobs"), ` +
            "or call lens_arm again",
        );
      }
    }
    return { rerun, notes } satisfies HeadChecksDone;
  }).pipe(
    Effect.catchTags({
      LensReadError: (error: LensReadError) =>
        Effect.succeed({
          rerun,
          notes: [
            ...notes,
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
