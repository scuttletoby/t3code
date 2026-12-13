/**
 * Fork: once `lens_arm` armed a head (review rules T5 part 3), the head check's red runs on it are re-run: a run read
 * the posts before T3's override or the last lens, and a comment does not run a CI job again. Each workflow's newest
 * run decides that workflow (an older run of it would judge an old base and config again); waited for while one still
 * reads, within a time bound; only while the armed head is still the pull request's.
 */
import * as Clock from "effect/Clock";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";

import type { LensReadError } from "./lensStartRun.ts";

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

/** An Actions check run's `details_url`: its workflow run and job. */
export const JOB_URL = /\/actions\/runs\/(\d+)\/job\/(\d+)(?:[/?#]|$)/u;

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

/** A workflow run on the head, from `GET repos/<repo>/actions/runs?head_sha=<head>`. */
export interface ListedWorkflowRun {
  readonly id: number;
  /** The workflow it is a run of: the newest run of each workflow decides that workflow. */
  readonly workflow: number;
  /** GitHub re-runs no job of a workflow run that is not `completed` (other jobs still run). */
  readonly status: string;
  /** Its attempt (`run_attempt`): a new one means a re-run since; null: not said. */
  readonly attempt: number | null;
}

/**
 * Every workflow run on a head, one list (each run's own read would cost a call per run, superseded green ones
 * included); null: not that shape, or one page did not hold them all.
 */
export function parseWorkflowRuns(answer: unknown): ReadonlyArray<ListedWorkflowRun> | null {
  if (!isRecord(answer) || !Array.isArray(answer.workflow_runs)) return null;
  const listed = answer.workflow_runs;
  if (typeof answer.total_count === "number" && answer.total_count > listed.length) return null;
  const runs: ListedWorkflowRun[] = [];
  for (const run of listed) {
    if (
      !isRecord(run) ||
      typeof run.id !== "number" ||
      typeof run.workflow_id !== "number" ||
      typeof run.status !== "string"
    ) {
      return null;
    }
    runs.push({
      id: run.id,
      workflow: run.workflow_id,
      status: run.status,
      attempt: typeof run.run_attempt === "number" ? run.run_attempt : null,
    });
  }
  return runs;
}

/** A workflow run's latest jobs (`jobs?filter=latest`). */
export interface LatestJobs {
  /** Their job ids. */
  readonly jobs: ReadonlyArray<number>;
  /** The newest `run_attempt` among them: the run's latest attempt when they were read; null: none said. */
  readonly attempt: number | null;
}

/** The latest jobs of a workflow run (`jobs?filter=latest`); null: not that shape, or a part page. */
export function parseLatestJobs(answer: unknown): LatestJobs | null {
  if (!isRecord(answer) || !Array.isArray(answer.jobs)) return null;
  if (typeof answer.total_count === "number" && answer.total_count > answer.jobs.length)
    return null;
  const jobs: number[] = [];
  let attempt: number | null = null;
  for (const job of answer.jobs) {
    if (!isRecord(job) || typeof job.id !== "number") return null;
    jobs.push(job.id);
    if (typeof job.run_attempt === "number") attempt = Math.max(attempt ?? 0, job.run_attempt);
  }
  return { jobs, attempt };
}

/** What T3 knows of one workflow run on the head. */
export interface WorkflowRunRead {
  readonly workflow: number;
  readonly status: string;
  /** Its attempt when listed (`run_attempt`); absent or null: not said. */
  readonly attempt?: number | null;
  /**
   * Listed only after the check runs were read (a list read again before a POST): T3 has not seen its check runs,
   * so it counts as a newer run of its workflow even once it is `completed`.
   */
  readonly late?: boolean;
  /**
   * The job ids of its latest attempt: an older attempt's job was re-run already. Absent: not read (T3 reads them
   * only for the newest run of a workflow that has a red run of the check).
   */
  readonly jobs?: ReadonlyArray<number>;
  /**
   * The attempt those jobs belong to (LatestJobs.attempt), which may be newer than `attempt`: a re-run can start
   * between the list and the jobs read. Absent or null: not said.
   */
  readonly jobsAttempt?: number | null;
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
  /**
   * A workflow whose newest run has no run of the check yet (queued, or waiting in a concurrency group) while an
   * older run of it is red: that newer run judges the head, and the older one (`older`, its newest red run) is left.
   * Never a `completed` one: it ended with no run of the check (cancelled while queued, a startup failure), so it
   * never judges the head, and the older red run is re-run.
   */
  readonly unseen: ReadonlyArray<{
    readonly workflowRun: number;
    readonly status: string;
    readonly older: HeadCheckRun;
  }>;
  /**
   * A workflow run whose latest jobs T3 read but whose runs of the check T3 read are none of them: the check runs were
   * read before a new attempt (a re-run by hand, another call) that started and ended since. That attempt's jobs
   * judge the head (one may have passed), so its older red run (`older`, its newest) is left.
   */
  readonly stale: ReadonlyArray<{
    readonly workflowRun: number;
    /** The attempt of the latest jobs read (not of the list: a re-run may have started between the two). */
    readonly attempt: number | null;
    readonly older: HeadCheckRun;
  }>;
}

const isJob = (run: HeadCheckRun): run is HeadCheckRun & { workflowRun: number; job: number } =>
  run.app === "github-actions" && run.workflowRun !== null && run.job !== null;

const isRed = (run: HeadCheckRun) =>
  run.status === "completed" && run.conclusion !== null && RED.has(run.conclusion);

const newestRun = (runs: ReadonlyArray<HeadCheckRun>) =>
  runs.reduce((a, b) => (b.id > a.id ? b : a));

/** A workflow run's workflow, to group by; a run T3 has no read of is its own. */
const workflowKey = (workflowRuns: ReadonlyMap<number, WorkflowRunRead>, id: number) => {
  const read = workflowRuns.get(id);
  return read === undefined ? `run:${id}` : `workflow:${read.workflow}`;
};

/** A workflow run with no run of the check that may still judge the head: not ended, or its check runs unread. */
const mayJudge = (read: WorkflowRunRead) => read.status !== "completed" || read.late === true;

/**
 * The newest workflow run of each workflow that has a run of the check on the head, by workflow: a newer run of one
 * of those workflows with no run of the check yet counts too while it is not `completed` (it may still make one), or
 * when T3 has not read its check runs (`late`). A completed one with none ended without judging the head.
 */
function newestWorkflowRuns(
  runs: ReadonlyArray<HeadCheckRun>,
  workflowRuns: ReadonlyMap<number, WorkflowRunRead>,
): Map<string, number> {
  const newest = new Map<string, number>();
  for (const run of runs.filter(isJob)) {
    const key = workflowKey(workflowRuns, run.workflowRun);
    newest.set(key, Math.max(newest.get(key) ?? 0, run.workflowRun));
  }
  for (const [id, read] of workflowRuns) {
    const key = `workflow:${read.workflow}`;
    const seen = newest.get(key);
    if (seen !== undefined && id > seen && mayJudge(read)) newest.set(key, id);
  }
  return newest;
}

/** The workflow runs whose latest jobs T3 reads: the newest of a workflow, completed, with a red run of the check. */
export function workflowRunsToRead(
  runs: ReadonlyArray<HeadCheckRun>,
  workflowRuns: ReadonlyMap<number, WorkflowRunRead>,
): ReadonlyArray<number> {
  return [...newestWorkflowRuns(runs, workflowRuns).values()]
    .filter(
      (id) =>
        (workflowRuns.get(id)?.status ?? "completed") === "completed" &&
        runs.some((run) => isJob(run) && run.workflowRun === id && isRed(run)),
    )
    .toSorted((a, b) => a - b);
}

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
  const unseen: Array<HeadCheckReruns["unseen"][number]> = [];
  const stale: Array<HeadCheckReruns["stale"][number]> = [];
  const jobs = runs.filter(isJob);
  // Actions jobs: the newest workflow run of each workflow.
  for (const [key, workflowRun] of newestWorkflowRuns(runs, workflowRuns)) {
    const inRun = jobs.filter((run) => run.workflowRun === workflowRun);
    if (inRun.length === 0) {
      const red = jobs.filter(
        (run) => workflowKey(workflowRuns, run.workflowRun) === key && isRed(run),
      );
      if (red.length > 0) {
        unseen.push({
          workflowRun,
          status: workflowRuns.get(workflowRun)?.status ?? "unknown",
          older: newestRun(red),
        });
      }
      continue;
    }
    const read = workflowRuns.get(workflowRun);
    if (read?.jobs === undefined) {
      // Latest jobs not read (nothing red in it, or not ended): the newest run of the check in it.
      deciding.push(newestRun(inRun));
      continue;
    }
    const latest = new Set(read.jobs);
    const current = inRun.filter((run) => latest.has(run.job));
    if (current.length > 0) deciding.push(...current);
    // This trusts GitHub's latest-jobs list to keep the jobs a partial re-run did not touch (say "re-run this job"
    // on another job), under their old job ids. Were they left out, a red run of an earlier attempt would be stale
    // on every call and never re-run.
    else stale.push({ workflowRun, attempt: read.jobsAttempt ?? null, older: newestRun(inRun) });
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
  return { rerun, reading, blocked, otherApp, unseen, stale };
}

export type RerunAnswer =
  | { readonly type: "rerun" }
  | { readonly type: "refused"; readonly reason: string };

/** What the re-run step asks GitHub (LensArmWorld has it all); each a single gh call with a short timeout. */
export interface HeadCheckWorld {
  /** The runs of check `name` on commit `sha` (parseHeadCheckRuns). */
  readonly headCheckRuns: (
    sha: string,
    name: string,
  ) => Effect.Effect<ReadonlyArray<HeadCheckRun>, LensReadError>;
  /** Every workflow run on commit `sha` (parseWorkflowRuns). */
  readonly workflowRunsOn: (
    sha: string,
  ) => Effect.Effect<ReadonlyArray<ListedWorkflowRun>, LensReadError>;
  /** A workflow run's latest jobs (parseLatestJobs). */
  readonly latestJobs: (id: number) => Effect.Effect<LatestJobs, LensReadError>;
  /** The pull request's head sha now; null: GitHub gave none. */
  readonly pullHead: (number: number) => Effect.Effect<string | null, LensReadError>;
  /** `POST repos/<repo>/actions/jobs/<job>/rerun`: that job again, on the same commit. */
  readonly rerunJob: (job: number) => Effect.Effect<RerunAnswer, LensReadError>;
  /** One pause of READING_PAUSE before the runs are read again, while one still reads the posts. */
  readonly pause: Effect.Effect<void>;
}

/** Between two reads of the runs while one still reads the posts. */
export const READING_PAUSE = Duration.seconds(10);
/**
 * How long a `lens_arm` call may take before its re-run step starts nothing new, from the call's start: under the
 * MCP tool timeout of a client (about 60 s for some), with room for one gh call of the step (15 s timeout,
 * lensStartServer.ts). An arm that itself takes longer leaves the step nothing to start.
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
const RERUN_BY_HAND = 're-run it (Actions, "Re-run jobs"), or call lens_arm again';

const byId = (listed: ReadonlyArray<ListedWorkflowRun>) =>
  new Map<number, WorkflowRunRead>(
    listed.map(({ id, workflow, status, attempt }) => [id, { workflow, status, attempt }]),
  );

/**
 * Re-runs every red run of the head check on `head` that T3 can re-run. Never fails: the head is armed already, so a
 * problem is a note that says what to do, the runs re-run before it stay in the answer, and a later `lens_arm` call
 * (it posts nothing twice) runs this again. Starts no pause or gh call past `deadline` (epoch ms), the first one
 * included.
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
  const done = (): HeadChecksDone => ({ rerun, notes });
  const timeLeft = Effect.map(Clock.currentTimeMillis, (now) => deadline - now);
  const outOfTime = Effect.fnUntraced(function* (what: string) {
    if ((yield* timeLeft) > 0) return false;
    notes.push(
      `T3 stopped before ${what}, so this call answers within a client's tool timeout: call lens_arm again, ` +
        'or re-run it (Actions, "Re-run jobs"): a new call re-runs what is red then and posts nothing twice',
    );
    return true;
  });
  return yield* Effect.gen(function* () {
    if (yield* outOfTime(`reading the ${check} runs`)) return done();
    let runs = yield* world.headCheckRuns(head, check);
    let wait = planHeadCheckReruns(runs);
    while (wait.reading.length > 0 && (yield* timeLeft) > Duration.toMillis(READING_PAUSE)) {
      yield* world.pause;
      runs = yield* world.headCheckRuns(head, check);
      wait = planHeadCheckReruns(runs);
    }
    // Which workflow each run is in, and each workflow's newest run: one list of the head's workflow runs, read only
    // when an Actions run is red; then the latest jobs of each workflow's newest red run only.
    let workflowRuns = new Map<number, WorkflowRunRead>();
    const unread = new Set<number>();
    if (runs.some((run) => isJob(run) && isRed(run))) {
      if (yield* outOfTime(`reading the workflow runs on ${short(head)}`)) return done();
      workflowRuns = byId(yield* world.workflowRunsOn(head));
      for (const id of new Set(
        runs.filter((run) => isJob(run) && isRed(run)).map((run) => run.workflowRun!),
      )) {
        if (workflowRuns.has(id)) continue;
        unread.add(id);
        notes.push(
          `workflow run ${id} is not in GitHub's list of the workflow runs on ${short(head)}, so T3 re-ran no ` +
            `${check} run of it: ${RERUN_BY_HAND}`,
        );
      }
      for (const id of workflowRunsToRead(runs, workflowRuns)) {
        if (unread.has(id)) continue;
        if (yield* outOfTime(`reading the latest jobs of workflow run ${id}`)) return done();
        // One workflow run that cannot be read (a gh timeout, or more than 100 jobs) leaves only its own runs.
        const jobs = yield* world.latestJobs(id).pipe(
          Effect.catchTags({
            LensReadError: (error: LensReadError) => {
              unread.add(id);
              notes.push(
                `T3 could not read the latest jobs of workflow run ${id} (${error.message}), so it re-ran no ` +
                  `${check} run of it: ${RERUN_BY_HAND}`,
              );
              return Effect.succeed(null);
            },
          }),
        );
        if (jobs !== null) {
          workflowRuns.set(id, {
            ...workflowRuns.get(id)!,
            jobs: jobs.jobs,
            jobsAttempt: jobs.attempt,
          });
        }
      }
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
    for (const { workflowRun, status, older } of plan.unseen) {
      notes.push(
        `the ${check} run at ${urlOf(older)} is red, but workflow run ${workflowRun} (${status}) of the same ` +
          `workflow has no ${check} run yet, so T3 left the older one: the newer run judges the head; if it ends ` +
          "red, call lens_arm again",
      );
    }
    for (const { workflowRun, attempt, older } of plan.stale) {
      notes.push(
        `the latest jobs of workflow run ${workflowRun}${attempt === null ? "" : ` (attempt ${attempt})`} hold ` +
          `none of the ${check} runs T3 read, so T3 left ${urlOf(older)}: that run ran again after T3 read its ` +
          `${check} runs; call lens_arm again: it re-runs what is red then and posts nothing twice`,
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
    const planned = plan.rerun.filter((run) => !unread.has(run.workflowRun!));
    if (planned.length === 0) return done();
    // Never a run of a head that is no longer the pull request's: a push since gets its own runs.
    if (yield* outOfTime(`re-running the red ${check} runs`)) return done();
    const now = (yield* world.pullHead(pr))?.toLowerCase() ?? null;
    if (now !== head.toLowerCase()) {
      notes.push(
        `the pull request's head is ${now === null ? "not readable" : short(now)} now, not ${short(head)}, ` +
          `so T3 re-ran no ${check} run of ${short(head)}`,
      );
      return done();
    }
    // Right before each POST: a run of the same workflow that started since the first list (a retarget's run, say),
    // or that waits in a concurrency group with no job yet, judges the head; a re-run of the older one would judge
    // an old base and config, and with cancel-in-progress would cancel the newer one. A new attempt of the run
    // itself (a re-run by hand, another lens_arm call) has jobs T3 did not read: its red job may be re-run already.
    const leftBecause = (run: HeadCheckRun, listed: ReadonlyArray<ListedWorkflowRun>) => {
      const first = workflowRuns.get(run.workflowRun!)!;
      const again = new Map<number, WorkflowRunRead>();
      for (const one of listed) {
        const before = workflowRuns.get(one.id);
        const read: WorkflowRunRead = {
          workflow: one.workflow,
          status: one.status,
          attempt: one.attempt,
        };
        if (before === undefined) again.set(one.id, { ...read, late: true });
        else if (before.jobs !== undefined && (before.attempt ?? null) === one.attempt) {
          again.set(one.id, { ...read, jobs: before.jobs });
        } else again.set(one.id, read);
      }
      const now = again.get(run.workflowRun!);
      const newer = [...again]
        .filter(
          ([id, read]) =>
            read.workflow === first.workflow && id > run.workflowRun! && mayJudge(read),
        )
        .map(([id]) => id);
      if (newer.length > 0) {
        const id = Math.max(...newer);
        const read = again.get(id)!;
        const left = `so T3 left the older red run at ${urlOf(run)}`;
        const onceItEnds =
          "the newer run judges the head; call lens_arm again once it ends: it re-runs what is red then and posts " +
          "nothing twice";
        // Not late: the first list had it ended with no run of the check, and it runs again now (a re-run by hand).
        if (read.late !== true) {
          return (
            `workflow run ${id} of the same workflow had ended with no ${check} run, but runs again now, ` +
            `${left}: ${onceItEnds}`
          );
        }
        if (read.status === "completed") {
          return (
            `workflow run ${id} of the same workflow started and ended on this head while T3 planned, before T3 ` +
            `read its ${check} runs, ${left}: call lens_arm again now: it reads them, re-runs what is red then ` +
            "and posts nothing twice"
          );
        }
        return `workflow run ${id} of the same workflow started on this head while T3 planned, ${left}: ${onceItEnds}`;
      }
      if (now === undefined) {
        return (
          `workflow run ${run.workflowRun} is no longer in GitHub's list of the workflow runs on ${short(head)}, ` +
          `so T3 left ${urlOf(run)}: ${RERUN_BY_HAND}`
        );
      }
      if (now.status !== "completed") {
        return (
          `the ${check} run at ${urlOf(run)} is red, but its workflow run ${run.workflowRun} runs again now: ` +
          afterRunEnds(run.workflowRun)
        );
      }
      if ((first.attempt ?? null) !== now.attempt) {
        return (
          `workflow run ${run.workflowRun} ran again (attempt ${now.attempt ?? "?"}) while T3 planned, so T3 ` +
          `left ${urlOf(run)}: call lens_arm again: it re-runs what is red then and posts nothing twice`
        );
      }
      if (!planHeadCheckReruns(runs, again).rerun.some((one) => one.id === run.id)) {
        return (
          `GitHub's workflow runs on ${short(head)} changed while T3 planned, so T3 left ${urlOf(run)}: ` +
          RERUN_BY_HAND
        );
      }
      return null;
    };
    for (const run of planned) {
      if (yield* outOfTime(`re-running ${urlOf(run)}`)) break;
      const left = leftBecause(run, yield* world.workflowRunsOn(head));
      if (left !== null) {
        notes.push(left);
        continue;
      }
      if (yield* outOfTime(`re-running ${urlOf(run)}`)) break;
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
        notes.push(`GitHub did not re-run ${urlOf(run)} (${answer.reason}): ${RERUN_BY_HAND}`);
      }
    }
    return done();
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
