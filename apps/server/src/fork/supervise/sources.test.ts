/**
 * Fork (supervisor step 4): the judge's snapshot from the server's records, judged. One test per
 * fact a source gives: a task's creation point and receipt, a PR head that gets no check, a task on
 * a linked machine and its link, a run's session. The state question: empty records give nothing,
 * unread links judge no machine.
 */
import { assert, describe, it } from "@effect/vitest";

import { judgeSupervision } from "./judge.ts";
import {
  buildSnapshot,
  currentPullRequest,
  loopGoOnAfter,
  reportRuns,
  type SourceInput,
  type SourcePullRequest,
  type SourceRun,
  type SourceTask,
  withCurrent,
} from "./sources.ts";

const input = (parts: Partial<SourceInput>): SourceInput => ({
  threads: [],
  runs: [],
  tasks: [],
  waits: [],
  pullRequests: [],
  links: [],
  liveSessions: new Set(),
  samples: [],
  silenceTicks: {},
  ...parts,
});
const thread = (id: string, extra: { archived?: boolean; stopped?: boolean } = {}) => ({
  id,
  projectId: "proj",
  archived: false,
  stopped: false,
  ...extra,
});
const run = (id: string, threadId: string, extra: Partial<SourceRun> = {}): SourceRun => ({
  id,
  thread: threadId,
  status: "completed",
  task: null,
  finalMessage: true,
  ...extra,
});
const task = (id: string, extra: Partial<SourceTask> = {}): SourceTask => ({
  id,
  parent: "p",
  child: "c",
  status: "completed",
  delivery: "delivered",
  result: false,
  prompt: "Act as the writer sub-agent for this task. Fix it.",
  ...extra,
});
const keys = (parts: Partial<SourceInput>) =>
  judgeSupervision(buildSnapshot(input(parts)).snapshot).events.map((event) => event.key);

describe("supervisor sources", () => {
  it("gives nothing for empty records", () => {
    assert.deepStrictEqual(keys({}), []);
  });

  it("finds a task's creation point and receipt in its child's runs, so a reused child's old run stays its own", () => {
    const parts = {
      threads: [thread("p"), thread("q"), thread("c")],
      runs: [
        run("p-r1", "p"),
        run("q-r1", "q"),
        // Task a's run ended with a report that was never delivered, then task b took the child.
        run("c-r1", "c", { task: "a" }),
        run("c-r2", "c", { task: "b", status: "running" }),
      ],
      tasks: [
        task("a", { delivery: "pending" }),
        task("b", { parent: "q", status: "running", delivery: null }),
      ],
      liveSessions: new Set(["c"]),
    };
    const { snapshot } = buildSnapshot(input(parts));
    assert.deepStrictEqual(
      snapshot.tasks.map(({ id, firstRun }) => ({ id, firstRun })),
      [
        { id: "a", firstRun: "c-r1" },
        { id: "b", firstRun: "c-r2" },
      ],
    );
    assert.deepStrictEqual(keys(parts), ["report_undelivered:thread:c:a@c-r1"]);
    // Delivered: the receipt covers task a's run, and no event is left.
    assert.deepStrictEqual(keys({ ...parts, tasks: [task("a"), parts.tasks[1]!] }), []);
    // A new task whose run has not started yet takes no older run as its report.
    const waiting = {
      ...parts,
      runs: parts.runs.slice(0, 3),
      tasks: [task("a"), task("b", { parent: "q", status: "pending", delivery: null })],
    };
    assert.strictEqual(buildSnapshot(input(waiting)).snapshot.tasks[1]!.firstRun, null);
    assert.deepStrictEqual(keys(waiting), []);
    // Only the runs a report can be due on have their final message read.
    assert.deepStrictEqual(reportRuns(parts.tasks, parts.runs), [{ thread: "c", run: "c-r1" }]);
  });

  it("ends a task's runs at a run of another task that was not read", () => {
    // Task t2 settled before the window, so only its run's own tag says that c-r2 is not task t's.
    const parts = {
      threads: [thread("p"), thread("c")],
      runs: [run("p-r1", "p"), run("c-r1", "c", { task: "t" }), run("c-r2", "c", { task: "t2" })],
      tasks: [task("t", { delivery: "pending" })],
    };
    assert.deepStrictEqual(keys(parts), ["report_undelivered:thread:c:t@c-r1"]);
    assert.deepStrictEqual(reportRuns(parts.tasks, parts.runs), [{ thread: "c", run: "c-r1" }]);
    // Task t's own runs are no longer among those read: the other task's run is still not its report.
    assert.deepStrictEqual(keys({ ...parts, runs: [parts.runs[0]!, parts.runs[2]!] }), []);
  });

  it("claims nothing from waits or threads that could not be read", () => {
    const parts = {
      threads: [thread("p"), thread("c")],
      runs: [run("p-r1", "p"), run("c-r1", "c", { task: "t" })],
      tasks: [task("t", { delivery: "pending" })],
    };
    assert.deepStrictEqual(keys(parts), ["report_undelivered:thread:c:t@c-r1"]);
    // The child may have ended its turn on an open wait or a watch.
    assert.deepStrictEqual(keys({ ...parts, waits: null }), []);
    assert.deepStrictEqual(keys({ ...parts, pullRequests: null }), []);
    // A failed run is no turn that ended on a wait.
    const failed = [parts.runs[0]!, run("c-r1", "c", { task: "t", status: "failed" })];
    assert.deepStrictEqual(keys({ ...parts, runs: failed, waits: null }), [
      "report_undelivered:thread:c:t@c-r1",
    ]);
    const orphan = { waits: [{ id: "x", threadId: "gone", kind: "check" as const }] };
    assert.deepStrictEqual(keys(orphan), ["wait_orphaned:wait:x:gone@missing"]);
    assert.deepStrictEqual(keys({ ...orphan, unreadThreads: new Set(["gone"]) }), []);
  });

  it("reads a PR head with a conflict, or no check after the watch's grace time, as not pending", () => {
    const watched = (
      watch: Partial<NonNullable<SourcePullRequest["watch"]>>,
    ): SourcePullRequest => ({
      thread: "w",
      host: "github.com",
      pr: "o/r#7",
      source: "created",
      state: "open",
      syncedAt: "2026-12-05T00:00:00.000Z",
      watch: {
        headSha: "h2",
        failedChecks: [],
        passedChecks: [],
        passed: false,
        conflicting: false,
        checksPending: true,
        ...watch,
      },
    });
    const parts = (pr: SourcePullRequest) => ({
      threads: [thread("w")],
      runs: [run("w-r1", "w")],
      pullRequests: [pr],
    });
    // A freshly pushed head waits on CI.
    assert.deepStrictEqual(keys(parts(watched({}))), []);
    assert.deepStrictEqual(keys(parts(watched({ conflicting: true, checksPending: false }))), [
      "target_failed:watch:w:o/r#7:o/r#7@h2:conflicting",
    ]);
    assert.deepStrictEqual(keys(parts(watched({ checksPending: false }))), [
      "target_failed:watch:w:o/r#7:o/r#7@h2:no-checks",
    ]);
    // A check that awaits an approval is a check, and on another host no check can mean no CI: no
    // event, and no CI to wait for either, so the watcher's own report is due.
    const child = {
      threads: [thread("p"), thread("w")],
      runs: [run("w-r1", "w", { task: "t" })],
      tasks: [task("t", { child: "w", delivery: "pending" })],
    };
    for (const pr of [
      watched({ checksPending: false, awaitingApproval: ["ci"] }),
      { ...watched({ checksPending: false }), host: "git.example.org" },
    ]) {
      assert.deepStrictEqual(keys(parts(pr)), []);
      assert.deepStrictEqual(keys({ ...child, pullRequests: [pr] }), [
        "report_undelivered:thread:w:t@w-r1:o/r#7@h2",
      ]);
    }
    // A wait on a PR no watch knows is the wait service's own: open, no event.
    assert.deepStrictEqual(
      keys({
        threads: [thread("w")],
        runs: [run("w-r1", "w")],
        waits: [{ id: "x", threadId: "w", kind: "pr", pr: "o/r#9" }],
      }),
      [],
    );
  });

  it("owes no report for a run cancelled before it started", () => {
    // Task b's message was queued behind task a's running turn, then taken out of the queue.
    const parts = {
      threads: [thread("p"), thread("c")],
      runs: [
        run("c-r1", "c", { task: "a", status: "running" }),
        run("c-r2", "c", { task: "b", status: "cancelled", started: false, finalMessage: false }),
      ],
      tasks: [
        task("a", { status: "running", delivery: null }),
        task("b", { status: "cancelled", delivery: null }),
      ],
      liveSessions: new Set(["c"]),
    };
    assert.deepStrictEqual(keys(parts), []);
    assert.deepStrictEqual(reportRuns(parts.tasks, parts.runs), []);
  });

  it("has no report due while the child still awaits its own background work", () => {
    const parts = {
      threads: [thread("p"), thread("c")],
      runs: [run("c-r1", "c", { task: "t" })],
      tasks: [task("t", { status: "running", delivery: "pending" })],
    };
    assert.deepStrictEqual(keys(parts), ["report_undelivered:thread:c:t@c-r1"]);
    assert.deepStrictEqual(keys({ ...parts, backgroundWaits: new Set(["c"]) }), []);
  });

  it("takes the parent's read of the result after the run ended as its receipt", () => {
    const parts = {
      threads: [thread("p"), thread("c")],
      runs: [run("c-r1", "c", { task: "t", endedAt: 1_000 })],
      tasks: [task("t", { delivery: "pending" })],
    };
    const owed = ["report_undelivered:thread:c:t@c-r1"];
    // A read before the run ended, or by another thread, is no receipt of it.
    assert.deepStrictEqual(
      keys({ ...parts, reads: [{ reader: "p", thread: "c", at: 999 }] }),
      owed,
    );
    assert.deepStrictEqual(
      keys({ ...parts, reads: [{ reader: "q", thread: "c", at: 1_000 }] }),
      owed,
    );
    assert.deepStrictEqual(
      keys({ ...parts, reads: [{ reader: "p", thread: "c", at: 1_000 }] }),
      [],
    );
    assert.deepStrictEqual(keys({ ...parts, reads: [{ reader: "p", task: "t", at: 2_000 }] }), []);
    // A child in a linked environment: its run ended when its task did.
    const linked = {
      threads: [thread("p")],
      tasks: [
        task("t", {
          child: null,
          remote: { environmentId: "mac", threadId: "c", runId: "c-r1" },
          delivery: "pending",
          result: true,
          endedAt: 1_000,
        }),
      ],
    };
    assert.deepStrictEqual(
      keys({ ...linked, reads: [{ reader: "p", thread: "c", at: 999 }] }),
      owed,
    );
    assert.deepStrictEqual(
      keys({ ...linked, reads: [{ reader: "p", thread: "c", at: 1_000 }] }),
      [],
    );
  });

  it("judges an alarmed PR by the head the forge shows now, not the stored watch", () => {
    const stale: SourcePullRequest = {
      thread: "w",
      host: "github.com",
      pr: "o/r#7",
      source: "created",
      state: "open",
      syncedAt: "2026-12-05T00:00:00.000Z",
      watch: {
        headSha: "h1",
        failedChecks: ["CI / test"],
        passedChecks: [],
        passed: false,
        conflicting: false,
        checksPending: false,
      },
    };
    const parts = { threads: [thread("w")], runs: [run("w-r1", "w")] };
    assert.deepStrictEqual(keys({ ...parts, pullRequests: [stale] }), [
      "target_failed:watch:w:o/r#7:o/r#7@h1:red:CI / test#1",
    ]);
    const now = (checks: ReadonlyArray<{ name: string; status: string }>) =>
      new Map([
        [
          "o/r#7",
          currentPullRequest({ state: "open", headSha: "h2", mergeability: "mergeable", checks }),
        ],
      ]);
    // The fix was pushed: its checks run, or none started yet. Nothing is wrong.
    for (const checks of [[{ name: "CI / test", status: "pending" }], []]) {
      assert.deepStrictEqual(
        keys({ ...parts, pullRequests: withCurrent([stale], now(checks)) }),
        [],
      );
    }
    // Red on the new head too: an alarm about that head.
    const red = withCurrent([stale], now([{ name: "CI / test", status: "failure" }]));
    assert.deepStrictEqual(keys({ ...parts, pullRequests: red }), [
      "target_failed:watch:w:o/r#7:o/r#7@h2:red:CI / test#1",
    ]);
  });

  it("judges a task on a linked machine by its link, and no machine while the links are unread", () => {
    const remote = task("t", {
      child: null,
      remote: { environmentId: "desk", threadId: "there", runId: "r-there" },
      status: "running",
      delivery: null,
    });
    const parts = {
      threads: [thread("p")],
      runs: [run("p-r1", "p")],
      tasks: [remote],
      links: [
        {
          machine: "desk",
          status: "unreachable" as const,
          lastReachedAt: "2026-12-05T01:00:00.000Z",
        },
      ],
    };
    assert.deepStrictEqual(keys(parts), [
      "child_dead:thread:there:t/desk@2026-12-05T01:00:00.000Z",
    ]);
    assert.deepStrictEqual(keys({ ...parts, links: null }), []);
    // It ended there with its report, delivered here: nothing.
    assert.deepStrictEqual(
      keys({
        ...parts,
        tasks: [{ ...remote, status: "completed", delivery: "delivered", result: true }],
      }),
      [],
    );
    assert.strictEqual(buildSnapshot(input(parts)).projectOf.get("there"), "proj");
  });

  it("counts only a working run's session: an idle thread is woken by a new one, a queued run waits for one", () => {
    const parts = {
      threads: [thread("c"), thread("idle"), thread("q")],
      runs: [
        run("c-r1", "c", { status: "running" }),
        run("i-r1", "idle"),
        run("q-r1", "q", { status: "queued" }),
      ],
      waits: [{ id: "w", threadId: "idle", kind: "check" as const }],
    };
    const { snapshot } = buildSnapshot(input(parts));
    assert.deepStrictEqual(
      snapshot.threads.map(({ id, session }) => ({ id, session })),
      [
        { id: "c", session: false },
        { id: "idle", session: true },
        { id: "q", session: true },
      ],
    );
    assert.deepStrictEqual(keys(parts), ["child_dead:thread:c:c-r1@c-r1:open"]);
    assert.deepStrictEqual(keys({ ...parts, liveSessions: new Set(["c"]) }), []);
  });

  it("takes the go-on head from the PR author's newest comment only", () => {
    const [a, b, c] = ["a".repeat(40), "b".repeat(40), "c".repeat(40)];
    const comment = (login: string, body: string, createdAt: string) => ({
      author: { login },
      body,
      createdAt,
    });
    const comments = [
      comment("writer", `Loop: go on after ${b}`, "2026-12-22T02:00:00Z"),
      comment("writer", `Fixed by hand.\nloop: go on after ${a}`, "2026-12-22T01:00:00Z"),
      // Anyone may comment on a public PR: a stranger's line lets nothing go on.
      comment("stranger", `loop: go on after ${c}`, "2026-12-22T03:00:00Z"),
      comment("writer", `loop: go on after ${c.slice(0, 7)}`, "2026-12-22T04:00:00Z"),
    ];
    assert.strictEqual(loopGoOnAfter({ author: { login: "Writer" }, comments }), b);
    assert.isUndefined(loopGoOnAfter({ author: null, comments }));
    assert.isUndefined(loopGoOnAfter({ author: { login: "writer" }, comments: [] }));
  });

  it("suppresses target_failed only when confirmed labels and the project hold rule match", () => {
    const watched: SourcePullRequest = {
      thread: "w",
      host: "github.com",
      pr: "o/r#7",
      source: "created",
      state: "open",
      syncedAt: "2026-12-05T00:00:00.000Z",
      watch: {
        headSha: "h1",
        failedChecks: ["hold-check", "ci"],
        passedChecks: [],
        passed: false,
        conflicting: false,
        checksPending: false,
      },
    };
    const hold = { check: "hold-check", labels: ["do-not-touch", "hold"] };
    const pullRequestHolds = new Map([["proj", hold]]);
    const base = { threads: [thread("w")], runs: [run("w-r1", "w")], pullRequestHolds };
    const confirmed = (
      labels: ReadonlyArray<{ readonly name: string }> | undefined,
      checks: ReadonlyArray<{ readonly name: string; readonly status: string }>,
    ) =>
      withCurrent(
        [watched],
        new Map([
          [
            "o/r#7",
            currentPullRequest({
              state: "open",
              headSha: "h1",
              mergeability: "mergeable",
              ...(labels === undefined ? {} : { labels }),
              checks,
            }),
          ],
        ]),
      );

    // Hold label + only hold check red (cancelled check ignored): silent.
    assert.deepStrictEqual(
      keys({
        ...base,
        pullRequests: confirmed(
          [{ name: "hold" }],
          [
            { name: "hold-check", status: "failure" },
            { name: "ci", status: "cancelled" },
          ],
        ),
      }),
      [],
    );
    // Labels omitted / unreadable: reported as today.
    assert.deepStrictEqual(
      keys({
        ...base,
        pullRequests: confirmed(undefined, [{ name: "hold-check", status: "failure" }]),
      }),
      ["target_failed:watch:w:o/r#7:o/r#7@h1:red:hold-check#1"],
    );
    // No hold setting for the project: reported as today.
    assert.deepStrictEqual(
      keys({
        threads: [thread("w")],
        runs: [run("w-r1", "w")],
        pullRequests: confirmed([{ name: "hold" }], [{ name: "hold-check", status: "failure" }]),
      }),
      ["target_failed:watch:w:o/r#7:o/r#7@h1:red:hold-check#1"],
    );
  });
});
