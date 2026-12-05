// Fork: which head check runs lens_arm re-runs once armed (lensArmRerun.ts, review rules T5 part 3).
import { assert, describe, it } from "@effect/vitest";

import {
  parseHeadCheckRuns,
  parseLatestJobs,
  parseWorkflowRuns,
  planHeadCheckReruns,
  workflowRunsToRead,
  type HeadCheckRun,
  type WorkflowRunRead,
} from "./lensArmRerun.ts";

const actions = (
  id: number,
  workflowRun: number,
  status: string,
  conclusion: string | null,
): Record<string, unknown> => ({
  id,
  name: "head_check",
  status,
  conclusion,
  app: { slug: "github-actions" },
  check_suite: { id: workflowRun * 10 },
  details_url: `https://github.com/owner/repo/actions/runs/${workflowRun}/job/${id}`,
  html_url: `https://github.com/owner/repo/actions/runs/${workflowRun}/job/${id}`,
  started_at: "2026-11-29T10:00:00Z",
});

const runsOf = (...listed: Array<Record<string, unknown>>): ReadonlyArray<HeadCheckRun> => {
  const runs = parseHeadCheckRuns({ total_count: listed.length, check_runs: listed }, "head_check");
  assert.isNotNull(runs);
  return runs!;
};

describe("the head check's runs on a head", () => {
  it("reads each run of the check, with its workflow run and job from the Actions link", () => {
    const runs = runsOf(actions(11, 1, "completed", "failure"), {
      ...actions(12, 1, "completed", "success"),
      name: "test",
    });
    assert.deepStrictEqual(runs, [
      {
        id: 11,
        status: "completed",
        conclusion: "failure",
        app: "github-actions",
        suite: 10,
        workflowRun: 1,
        job: 11,
        url: "https://github.com/owner/repo/actions/runs/1/job/11",
        startedAt: "2026-11-29T10:00:00Z",
      },
    ]);
  });

  it("is not read from another shape, or from a page that does not hold every run", () => {
    assert.isNull(parseHeadCheckRuns({ message: "Not Found" }, "head_check"));
    assert.isNull(parseHeadCheckRuns({ check_runs: [{ id: "x" }] }, "head_check"));
    assert.isNull(
      parseHeadCheckRuns(
        { total_count: 101, check_runs: [actions(11, 1, "completed", "failure")] },
        "head_check",
      ),
    );
  });
});

/** Workflow runs by id: each a run of `workflow`, `completed` unless said, with its latest attempt's jobs. */
const workflowRuns = (
  ...reads: Array<[id: number, workflow: number, jobs: number[], status?: string]>
): ReadonlyMap<number, WorkflowRunRead> =>
  new Map(
    reads.map(([id, workflow, jobs, status = "completed"]) => [id, { workflow, status, jobs }]),
  );

describe("the workflow runs on a head", () => {
  it("reads each one's id, workflow, status and attempt from one list; another shape or a part page is none", () => {
    assert.deepStrictEqual(
      parseWorkflowRuns({
        total_count: 2,
        workflow_runs: [
          { id: 1, workflow_id: 100, status: "completed", run_attempt: 2 },
          { id: 2, workflow_id: 100, status: "pending" },
        ],
      }),
      [
        { id: 1, workflow: 100, status: "completed", attempt: 2 },
        { id: 2, workflow: 100, status: "pending", attempt: null },
      ],
    );
    assert.deepStrictEqual(parseWorkflowRuns({ total_count: 0, workflow_runs: [] }), []);
    assert.isNull(parseWorkflowRuns({ message: "Not Found" }));
    assert.isNull(parseWorkflowRuns({ workflow_runs: [{ id: 1, status: "completed" }] }));
    assert.isNull(
      parseWorkflowRuns({
        total_count: 101,
        workflow_runs: [{ id: 1, workflow_id: 100, status: "completed" }],
      }),
    );
  });

  it("reads a workflow run's latest jobs; another shape or a part page is none", () => {
    assert.deepStrictEqual(parseLatestJobs({ total_count: 2, jobs: [{ id: 11 }, { id: 12 }] }), {
      jobs: [11, 12],
      attempt: null,
    });
    // A partial re-run keeps the jobs it did not touch, from their older attempt: the newest attempt is the run's.
    assert.deepStrictEqual(
      parseLatestJobs({
        total_count: 2,
        jobs: [
          { id: 11, run_attempt: 1 },
          { id: 13, run_attempt: 2 },
        ],
      }),
      { jobs: [11, 13], attempt: 2 },
    );
    assert.isNull(parseLatestJobs({ jobs: "x" }));
    assert.isNull(parseLatestJobs({ total_count: 101, jobs: [{ id: 11 }] }));
  });
});

describe("which runs are re-run", () => {
  it("two red runs from two workflows: both, not only the newest", () => {
    const plan = planHeadCheckReruns(
      runsOf(actions(11, 1, "completed", "failure"), actions(21, 2, "completed", "failure")),
    );
    assert.deepStrictEqual(
      plan.rerun.map((run) => run.job),
      [11, 21],
    );
  });

  it("each red conclusion counts; a green, neutral or skipped run needs nothing", () => {
    const plan = planHeadCheckReruns(
      runsOf(
        actions(11, 1, "completed", "cancelled"),
        actions(21, 2, "completed", "timed_out"),
        actions(31, 3, "completed", "success"),
        actions(41, 4, "completed", "neutral"),
        actions(51, 5, "completed", "skipped"),
        actions(61, 6, "completed", "startup_failure"),
      ),
    );
    assert.deepStrictEqual(
      plan.rerun.map((run) => run.job),
      [11, 21, 61],
    );
  });

  it("an older red attempt of a workflow run whose newer attempt passed, or is queued, is left", () => {
    const plan = planHeadCheckReruns(
      runsOf(
        actions(11, 1, "completed", "failure"),
        actions(12, 1, "completed", "success"),
        actions(21, 2, "completed", "failure"),
        actions(22, 2, "queued", null),
      ),
    );
    assert.deepStrictEqual(plan.rerun, []);
    assert.deepStrictEqual(plan.reading, []);
  });

  it("a run in progress is reading the posts: never re-run while it runs", () => {
    const plan = planHeadCheckReruns(runsOf(actions(11, 1, "in_progress", null)));
    assert.deepStrictEqual(plan.rerun, []);
    assert.deepStrictEqual(
      plan.reading.map((run) => run.id),
      [11],
    );
  });

  it("a red run another App made (the gate App) is not an Actions job T3 can re-run", () => {
    const plan = planHeadCheckReruns(
      runsOf({
        id: 31,
        name: "head_check",
        status: "completed",
        conclusion: "failure",
        app: { slug: "review-gate" },
        check_suite: { id: 7 },
        details_url: "https://example.test/gate",
      }),
    );
    assert.deepStrictEqual(plan.rerun, []);
    assert.deepStrictEqual(
      plan.otherApp.map((run) => [run.id, run.app]),
      [[31, "review-gate"]],
    );
  });

  it("one workflow, run 1 cancelled, run 2 passed: nothing re-run (run 1 judges an old base)", () => {
    const plan = planHeadCheckReruns(
      runsOf(actions(11, 1, "completed", "cancelled"), actions(21, 2, "completed", "success")),
      workflowRuns([1, 100, [11]], [2, 100, [21]]),
    );
    assert.deepStrictEqual(plan.rerun, []);
    assert.deepStrictEqual(plan.blocked, []);
  });

  it("one workflow, both runs red: only the newest run is re-run; two workflows: one each", () => {
    const plan = planHeadCheckReruns(
      runsOf(
        actions(11, 1, "completed", "failure"),
        actions(21, 2, "completed", "failure"),
        actions(31, 3, "completed", "failure"),
      ),
      workflowRuns([1, 100, [11]], [2, 100, [21]], [3, 200, [31]]),
    );
    assert.deepStrictEqual(
      plan.rerun.map((run) => run.job),
      [21, 31],
    );
  });

  it("an older attempt's red job, with a newer attempt that passed: left; known by the latest jobs", () => {
    const plan = planHeadCheckReruns(
      runsOf(actions(11, 1, "completed", "failure"), actions(12, 1, "completed", "success")),
      workflowRuns([1, 100, [12]]),
    );
    assert.deepStrictEqual(plan.rerun, []);
  });

  it("two jobs of one workflow run that report the check: each counts by its job id", () => {
    const plan = planHeadCheckReruns(
      runsOf(actions(11, 1, "completed", "failure"), actions(12, 1, "completed", "failure")),
      workflowRuns([1, 100, [11, 12]]),
    );
    assert.deepStrictEqual(
      plan.rerun.map((run) => run.job),
      [11, 12],
    );
  });

  it("a red job whose workflow run still runs other jobs: not re-run yet (GitHub refuses)", () => {
    const plan = planHeadCheckReruns(
      runsOf(actions(11, 1, "completed", "failure")),
      workflowRuns([1, 100, [11, 19], "in_progress"]),
    );
    assert.deepStrictEqual(plan.rerun, []);
    assert.deepStrictEqual(
      plan.blocked.map((run) => run.job),
      [11],
    );
  });

  it("a newer run of a red run's workflow with no run of the check yet: the older one is left, named", () => {
    const plan = planHeadCheckReruns(
      runsOf(actions(11, 1, "completed", "failure")),
      workflowRuns([1, 100, [11]], [2, 100, [], "pending"]),
    );
    assert.deepStrictEqual(plan.rerun, []);
    assert.deepStrictEqual(
      plan.unseen.map(({ workflowRun, status, older }) => [workflowRun, status, older.id]),
      [[2, "pending", 11]],
    );
  });

  it("a newer run that ended with no run of the check: it never judges the head, the older red one is re-run", () => {
    // Cancelled while queued, or a startup failure; one whose check runs T3 has not read (late) still counts.
    const runs = runsOf(actions(11, 1, "completed", "failure"));
    const ended = workflowRuns([1, 100, [11]], [2, 100, []]);
    const plan = planHeadCheckReruns(runs, ended);
    assert.deepStrictEqual(
      plan.rerun.map((run) => run.job),
      [11],
    );
    assert.deepStrictEqual(plan.unseen, []);
    assert.deepStrictEqual(workflowRunsToRead(runs, ended), [1]);
    const late = new Map([...ended, [2, { ...ended.get(2)!, late: true }]]);
    assert.deepStrictEqual(planHeadCheckReruns(runs, late).rerun, []);
  });

  it("latest jobs read, but none is a check run T3 read: the run is left, not its old red job", () => {
    // The check runs were read before a new attempt (a re-run by hand, another call) started and ended: its job 12
    // may have passed, and job 11 is an older attempt's.
    const plan = planHeadCheckReruns(
      runsOf(actions(11, 1, "completed", "failure")),
      // Listed as attempt 1; attempt 2 started before its latest jobs were read: the note names the jobs' attempt.
      new Map([
        [1, { workflow: 100, status: "completed", attempt: 1, jobs: [12], jobsAttempt: 2 }],
      ]),
    );
    assert.deepStrictEqual(plan.rerun, []);
    assert.deepStrictEqual(
      plan.stale.map(({ workflowRun, attempt, older }) => [workflowRun, attempt, older.id]),
      [[1, 2, 11]],
    );
    // Latest jobs not read: the newest check run in it still decides.
    assert.deepStrictEqual(
      planHeadCheckReruns(runsOf(actions(11, 1, "completed", "failure"))).rerun.map(
        (run) => run.job,
      ),
      [11],
    );
  });

  it("a newer run of a workflow with nothing red in it, or of another workflow: no note", () => {
    const plan = planHeadCheckReruns(
      runsOf(actions(11, 1, "completed", "success"), actions(21, 2, "completed", "failure")),
      workflowRuns([1, 100, [11]], [2, 200, [21]], [3, 100, [], "queued"], [4, 300, []]),
    );
    assert.deepStrictEqual(plan.unseen, []);
    assert.deepStrictEqual(
      plan.rerun.map((run) => run.job),
      [21],
    );
  });

  it("latest jobs are read only for each workflow's newest run, completed, with a red run", () => {
    const runs = runsOf(
      actions(11, 1, "completed", "failure"),
      actions(21, 2, "completed", "failure"),
      actions(31, 3, "completed", "success"),
      actions(41, 4, "completed", "failure"),
      actions(51, 5, "completed", "failure"),
    );
    assert.deepStrictEqual(
      workflowRunsToRead(
        runs,
        // 1 and 2 are one workflow; 3 passed; 4 still runs; 5 is newer than a run of 600 not yet reporting.
        workflowRuns(
          [1, 100, []],
          [2, 100, []],
          [3, 300, []],
          [4, 400, [], "in_progress"],
          [5, 600, []],
          [6, 600, [], "queued"],
        ),
      ),
      [2],
    );
    assert.deepStrictEqual(workflowRunsToRead(runsOf(), new Map()), []);
  });
});
