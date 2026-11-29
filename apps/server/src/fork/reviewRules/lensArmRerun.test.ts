// Fork: which head check runs lens_arm re-runs once armed (lensArmRerun.ts, review rules T5 part 3).
import { assert, describe, it } from "@effect/vitest";

import {
  parseHeadCheckRuns,
  parseWorkflowRun,
  planHeadCheckReruns,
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

describe("a workflow run of the head check's runs", () => {
  it("reads its workflow, status and latest jobs; another shape or a part page is none", () => {
    assert.deepStrictEqual(
      parseWorkflowRun(
        { id: 1, workflow_id: 100, status: "in_progress" },
        { total_count: 2, jobs: [{ id: 11 }, { id: 12 }] },
      ),
      { workflow: 100, status: "in_progress", jobs: [11, 12] },
    );
    assert.isNull(parseWorkflowRun({ message: "Not Found" }, { total_count: 0, jobs: [] }));
    assert.isNull(parseWorkflowRun({ workflow_id: 100, status: "completed" }, { jobs: "x" }));
    assert.isNull(
      parseWorkflowRun(
        { workflow_id: 100, status: "completed" },
        { total_count: 101, jobs: [{ id: 11 }] },
      ),
    );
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
});
