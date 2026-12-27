/**
 * Fork: the supervisor judge, one table row per real stall case plus a wait cycle and an
 * orphaned wait, and the state question: the same snapshot gives the same keys, a new episode
 * after the condition clears gives a new key.
 */
import { assert, describe, it } from "@effect/vitest";

import {
  judgeSupervision,
  type CheckRun,
  type ProgressSample,
  type PullRequestRecord,
  type RunRecord,
  type SubjectState,
  type SupervisorSnapshot,
  type ThreadRecord,
} from "./judge.ts";

const thread = (id: string, extra: Partial<ThreadRecord> = {}): ThreadRecord => ({
  id,
  kind: "writer",
  status: "open",
  session: true,
  since: "s0",
  ...extra,
});
const run = (id: string, threadId: string, extra: Partial<RunRecord> = {}): RunRecord => ({
  id,
  thread: threadId,
  status: "running",
  finalMessage: false,
  ...extra,
});
const sample = (runId: string, tick: number, events: number, awake = true): ProgressSample => ({
  run: runId,
  tick,
  awake,
  providerEvents: events,
  cpuMs: events * 10,
  outputBytes: events * 100,
});
const check = (name: string, order: number, status: CheckRun["status"]): CheckRun => ({
  name,
  head: "h1",
  order,
  status,
});

function snapshot(parts: Partial<SupervisorSnapshot>): SupervisorSnapshot {
  return {
    threads: [],
    runs: [],
    tasks: [],
    waits: [],
    prWatches: [],
    pullRequests: [],
    targets: [],
    receipts: [],
    links: [],
    samples: [],
    silenceTicks: { writer: 3 },
    ...parts,
  };
}

/** A parent orchestrator that waits on its delegated tasks, one child thread per task. */
function delegation(children: ReadonlyArray<string>, extra: Partial<SupervisorSnapshot> = {}) {
  return snapshot({
    threads: [thread("parent", { kind: "orchestrator" }), ...children.map((id) => thread(id))],
    runs: [run("parent-r1", "parent", { status: "completed", finalMessage: true })],
    tasks: children.map((id) => ({ id: `task-${id}`, parent: "parent", child: id })),
    waits: children.map((id) => ({
      id: `wait-${id}`,
      waiter: "parent",
      target: { kind: "task" as const, id: `task-${id}` },
    })),
    ...extra,
  });
}

const sha = (c: string) => c.repeat(40);
const redHead = (c: string) => ({ head: sha(c), result: "red" as const, failures: ["CI / test"] });

/** A working writer whose PR has the given judged heads in the head ledger. */
const looping = (extra: Partial<PullRequestRecord>) =>
  delegation(["w1"], {
    runs: [
      run("parent-r1", "parent", { status: "completed", finalMessage: true }),
      run("w1-r1", "w1"),
    ],
    pullRequests: [
      {
        id: "o/r#7",
        owner: "w1",
        state: "open",
        head: sha("c"),
        blocked: "no",
        checks: [],
        pushes: [redHead("a"), redHead("b"), redHead("c")],
        ...extra,
      },
    ],
  });

interface Row {
  readonly name: string;
  readonly snapshot: SupervisorSnapshot;
  readonly states: Readonly<Record<string, SubjectState>>;
  readonly events: ReadonlyArray<{ kind: string; key: string; notify?: string }>;
}

const rows: ReadonlyArray<Row> = [
  {
    name: "machine lost with two writers stuck there: both dead from the link, not from a timer",
    snapshot: (() => {
      const base = delegation(["w1", "w2"]);
      return {
        ...base,
        threads: base.threads.map((entry) =>
          entry.id === "parent" ? entry : { ...entry, machine: "desk" },
        ),
        runs: [...base.runs, run("w1-r1", "w1"), run("w2-r1", "w2")],
        links: [{ machine: "desk", state: "unreachable", since: "l7" }],
      };
    })(),
    states: {
      parent: {
        kind: "waiting-on",
        on: [
          { kind: "task", id: "task-w1" },
          { kind: "task", id: "task-w2" },
        ],
      },
      w1: { kind: "dead", why: "machine desk is unreachable" },
      w2: { kind: "dead", why: "machine desk is unreachable" },
    },
    events: [
      { kind: "child_dead", key: "child_dead:thread:w1:task-w1/desk@l7", notify: "parent" },
      { kind: "child_dead", key: "child_dead:thread:w2:task-w2/desk@l7", notify: "parent" },
    ],
  },
  {
    name: "writer ended silent though its PR was complete, still watching it: ended without report",
    snapshot: delegation(["w1"], {
      prWatches: [{ id: "watch-7", watcher: "w1", pr: "pr-7" }],
      runs: [
        run("parent-r1", "parent", { status: "completed", finalMessage: true }),
        run("w1-r1", "w1", { status: "completed" }),
      ],
      pullRequests: [
        {
          id: "pr-7",
          owner: "w1",
          state: "open",
          head: "h1",
          blocked: "no",
          checks: [check("ci", 1, "success")],
        },
      ],
    }),
    states: {
      parent: { kind: "waiting-on", on: [{ kind: "task", id: "task-w1" }] },
      w1: { kind: "waiting-on", on: [{ kind: "pr", id: "pr-7" }] },
    },
    events: [
      {
        kind: "ended_no_report",
        key: "ended_no_report:thread:w1:task-w1@w1-r1:pr-7@h1",
        notify: "parent",
      },
    ],
  },
  ...(
    [
      [
        "a writer pushed and ended its turn before CI started a check on the new head: no event",
        [],
      ],
      [
        "that writer's CI went green on the new head, writer still silent: the alarm, keyed by the head",
        [
          {
            kind: "ended_no_report",
            key: "ended_no_report:thread:w1:task-w1@w1-r1:pr-7@h2",
            notify: "parent",
          },
        ],
      ],
    ] as const
  ).map(([name, events], index) => ({
    name,
    snapshot: delegation(["w1"], {
      prWatches: [{ id: "watch-7", watcher: "w1", pr: "pr-7" }],
      runs: [
        run("parent-r1", "parent", { status: "completed", finalMessage: true }),
        run("w1-r1", "w1", { status: "completed" }),
      ],
      pullRequests: [
        {
          id: "pr-7",
          owner: "w1",
          state: "open" as const,
          head: "h2",
          blocked: "no" as const,
          checks: [
            check("ci", 1, "success"),
            ...(index === 0 ? [] : [{ ...check("ci", 2, "success"), head: "h2" }]),
          ],
        },
      ],
    }),
    states: { w1: { kind: "waiting-on" as const, on: [{ kind: "pr" as const, id: "pr-7" }] } },
    events,
  })),
  {
    name: "a writer ended silent on a green PR waiting only for a review: ended without a report",
    snapshot: delegation(["w1"], {
      prWatches: [{ id: "watch-7", watcher: "w1", pr: "pr-7" }],
      runs: [
        run("parent-r1", "parent", { status: "completed", finalMessage: true }),
        run("w1-r1", "w1", { status: "completed" }),
      ],
      pullRequests: [
        {
          id: "pr-7",
          owner: "w1",
          state: "open",
          head: "h1",
          blocked: "other",
          checks: [check("ci", 1, "success")],
        },
      ],
    }),
    states: { w1: { kind: "waiting-on", on: [{ kind: "pr", id: "pr-7" }] } },
    events: [
      {
        kind: "ended_no_report",
        key: "ended_no_report:thread:w1:task-w1@w1-r1:pr-7@h1",
        notify: "parent",
      },
    ],
  },
  {
    name: "a writer's PR blocked on a cancelled check: one event to the writer's parent, not red",
    snapshot: delegation(["w1"], {
      prWatches: [{ id: "watch-7", watcher: "w1", pr: "pr-7" }],
      runs: [
        run("parent-r1", "parent", { status: "completed", finalMessage: true }),
        run("w1-r1", "w1", { status: "completed" }),
      ],
      pullRequests: [
        {
          id: "pr-7",
          owner: "w1",
          state: "open",
          head: "h1",
          blocked: "checks",
          checks: [check("ci", 1, "success"), check("ci", 2, "cancelled")],
        },
      ],
    }),
    states: { w1: { kind: "waiting-on", on: [{ kind: "pr", id: "pr-7" }] } },
    events: [
      {
        kind: "checks_cancelled",
        key: "checks_cancelled:pr:pr-7:pr-7@h1:cancelled:ci#2",
        notify: "parent",
      },
    ],
  },
  {
    name: "a finished child its parent still waits on: one report event, no target_gone on the wait",
    snapshot: delegation(["w1"], {
      runs: [
        run("parent-r1", "parent", { status: "completed", finalMessage: true }),
        run("w1-r1", "w1", { status: "completed", finalMessage: true }),
      ],
    }),
    states: {
      parent: { kind: "waiting-on", on: [{ kind: "task", id: "task-w1" }] },
      w1: { kind: "ended", status: "completed", report: true },
    },
    events: [
      {
        kind: "report_undelivered",
        key: "report_undelivered:thread:w1:task-w1@w1-r1",
        notify: "parent",
      },
    ],
  },
  {
    name: "a child that ended its turn waiting on CI is still waiting: its parent is told nothing",
    snapshot: delegation(["w1"], {
      prWatches: [{ id: "watch-7", watcher: "w1", pr: "pr-7" }],
      runs: [
        run("parent-r1", "parent", { status: "completed", finalMessage: true }),
        run("w1-r1", "w1", { status: "completed" }),
      ],
      pullRequests: [
        {
          id: "pr-7",
          owner: "w1",
          state: "open",
          head: "h1",
          blocked: "checks",
          checks: [check("ci", 1, "failure"), check("ci", 2, "pending")],
        },
      ],
    }),
    states: {
      parent: { kind: "waiting-on", on: [{ kind: "task", id: "task-w1" }] },
      w1: { kind: "waiting-on", on: [{ kind: "pr", id: "pr-7" }] },
    },
    events: [],
  },
  {
    name: "that child's CI went red: the child's own watch wakes it, its parent is told nothing",
    snapshot: delegation(["w1"], {
      prWatches: [{ id: "watch-7", watcher: "w1", pr: "pr-7" }],
      runs: [
        run("parent-r1", "parent", { status: "completed", finalMessage: true }),
        run("w1-r1", "w1", { status: "completed" }),
      ],
      pullRequests: [
        {
          id: "pr-7",
          owner: "w1",
          state: "open",
          head: "h1",
          blocked: "checks",
          checks: [check("ci", 1, "failure")],
        },
      ],
    }),
    states: { w1: { kind: "waiting-on", on: [{ kind: "pr", id: "pr-7" }] } },
    events: [
      {
        kind: "target_failed",
        key: "target_failed:watch:watch-7:pr-7@h1:red:ci#1",
        notify: "w1",
      },
    ],
  },
  {
    name: "an old failed run superseded by a green one on the same head, PR not blocked: still waiting",
    snapshot: snapshot({
      threads: [thread("queue", { kind: "orchestrator" })],
      runs: [run("queue-r1", "queue", { status: "completed", finalMessage: true })],
      prWatches: [{ id: "watch-1", watcher: "queue", pr: "pr-9" }],
      pullRequests: [
        {
          id: "pr-9",
          state: "open",
          head: "h1",
          blocked: "no",
          checks: [
            check("ci", 1, "failure"),
            check("ci", 2, "success"),
            check("lint", 3, "success"),
          ],
        },
      ],
    }),
    states: { queue: { kind: "waiting-on", on: [{ kind: "pr", id: "pr-9" }] } },
    events: [],
  },
  {
    name: "PR queue stalled on an old failed run of the same head (#1608): the watcher is told",
    snapshot: snapshot({
      threads: [thread("queue", { kind: "orchestrator" })],
      runs: [run("queue-r1", "queue", { status: "completed", finalMessage: true })],
      prWatches: [{ id: "watch-1", watcher: "queue", pr: "pr-9" }],
      pullRequests: [
        {
          id: "pr-9",
          state: "open",
          head: "h1",
          blocked: "checks",
          checks: [
            check("ci", 1, "failure"),
            check("ci", 2, "success"),
            { name: "ci", head: "h0", order: 0, status: "failure" },
          ],
        },
      ],
    }),
    states: { queue: { kind: "waiting-on", on: [{ kind: "pr", id: "pr-9" }] } },
    events: [
      {
        kind: "target_failed",
        key: "target_failed:watch:watch-1:pr-9@h1:stale-failed-run:ci#1",
        notify: "queue",
      },
    ],
  },
  ...(
    [
      [
        "a cancelled run then a pass, PR blocked: a cancelled run is no failure",
        "checks",
        "cancelled",
      ],
      ["an old failed run, PR blocked for a missing review: not a stale run", "other", "failure"],
    ] as const
  ).map(([name, blocked, first]) => ({
    name,
    snapshot: snapshot({
      threads: [thread("queue", { kind: "orchestrator" })],
      runs: [run("queue-r1", "queue", { status: "completed", finalMessage: true })],
      prWatches: [{ id: "watch-1", watcher: "queue", pr: "pr-9" }],
      pullRequests: [
        {
          id: "pr-9",
          state: "open" as const,
          head: "h1",
          blocked,
          checks: [check("ci", 1, first), check("ci", 2, "success")],
        },
      ],
    }),
    states: { queue: { kind: "waiting-on" as const, on: [{ kind: "pr" as const, id: "pr-9" }] } },
    events: [],
  })),
  {
    name: "merged with a cancelled check: merged, not merged red",
    snapshot: snapshot({
      threads: [thread("queue", { kind: "orchestrator" })],
      runs: [run("queue-r1", "queue", { status: "completed", finalMessage: true })],
      prWatches: [{ id: "watch-1", watcher: "queue", pr: "pr-9" }],
      pullRequests: [
        {
          id: "pr-9",
          state: "merged",
          head: "h1",
          blocked: "no",
          checks: [check("ci", 1, "success"), check("lint", 2, "cancelled")],
        },
      ],
    }),
    states: { queue: { kind: "waiting-on", on: [{ kind: "pr", id: "pr-9" }] } },
    events: [
      { kind: "target_gone", key: "target_gone:watch:watch-1:pr-9@h1:merged", notify: "queue" },
    ],
  },
  {
    name: "two fixers finished hours ago and never reported (#852): one event each, from records",
    snapshot: delegation(["f1", "f2"], {
      waits: [],
      runs: [
        run("parent-r1", "parent", { status: "completed", finalMessage: true }),
        run("f1-r1", "f1", { status: "completed" }),
        run("f2-r1", "f2", { status: "completed" }),
      ],
    }),
    states: {
      parent: { kind: "ended", status: "completed", report: true },
      f1: { kind: "ended", status: "completed", report: false },
      f2: { kind: "ended", status: "completed", report: false },
    },
    events: [
      { kind: "ended_no_report", key: "ended_no_report:thread:f1:task-f1@f1-r1", notify: "parent" },
      { kind: "ended_no_report", key: "ended_no_report:thread:f2:task-f2@f2-r1", notify: "parent" },
    ],
  },
  {
    name: "a remote child's NOT SAFE report never arrived: undelivered, re-deliverable from its final message",
    snapshot: (() => {
      const base = delegation(["lens"]);
      return {
        ...base,
        threads: base.threads.map((entry) =>
          entry.id === "lens" ? { ...entry, kind: "lens", machine: "vps" } : entry,
        ),
        runs: [...base.runs, run("lens-r1", "lens", { status: "completed", finalMessage: true })],
        waits: [],
        links: [{ machine: "vps", state: "reachable", since: "l1" }],
      };
    })(),
    states: {
      parent: { kind: "ended", status: "completed", report: true },
      lens: { kind: "ended", status: "completed", report: true },
    },
    events: [
      {
        kind: "report_undelivered",
        key: "report_undelivered:thread:lens:task-lens@lens-r1",
        notify: "parent",
      },
    ],
  },
  {
    name: "a delivered report is no event",
    snapshot: delegation(["f1"], {
      waits: [],
      runs: [
        run("parent-r1", "parent", { status: "completed", finalMessage: true }),
        run("f1-r1", "f1", { status: "completed", finalMessage: true }),
      ],
      receipts: [{ task: "task-f1", run: "f1-r1" }],
    }),
    states: { f1: { kind: "ended", status: "completed", report: true } },
    events: [],
  },
  {
    name: "a parent still waiting on a child that failed: target_failed on the wait",
    snapshot: delegation(["w1"], {
      runs: [
        run("parent-r1", "parent", { status: "completed", finalMessage: true }),
        run("w1-r1", "w1", { status: "failed" }),
      ],
      receipts: [{ task: "task-w1", run: "w1-r1" }],
    }),
    states: { w1: { kind: "ended", status: "failed", report: false } },
    events: [
      {
        kind: "target_failed",
        key: "target_failed:wait:wait-w1:task-w1@w1-r1",
        notify: "parent",
      },
    ],
  },
  {
    name: "a running child with no provider session is dead",
    snapshot: delegation(["w1"], {
      threads: [
        thread("parent", { kind: "orchestrator" }),
        thread("w1", { session: false, since: "s4" }),
      ],
      runs: [run("parent-r1", "parent", { status: "completed" }), run("w1-r1", "w1")],
    }),
    states: { w1: { kind: "dead", why: "no provider session" } },
    events: [
      { kind: "child_dead", key: "child_dead:thread:w1:task-w1/w1-r1@s4", notify: "parent" },
    ],
  },
  {
    name: "a long build is working: CPU and output move though the provider is quiet",
    snapshot: delegation(["w1"], {
      runs: [run("parent-r1", "parent", { status: "completed" }), run("w1-r1", "w1")],
      samples: [1, 2, 3, 4, 5].map((tick) => ({ ...sample("w1-r1", tick, 1), cpuMs: tick * 1000 })),
    }),
    states: { w1: { kind: "working" } },
    events: [],
  },
  {
    name: "flat over awake ticks is silent; ticks while the machine slept do not count",
    snapshot: delegation(["w1", "w2"], {
      runs: [
        run("parent-r1", "parent", { status: "completed" }),
        run("w1-r1", "w1"),
        run("w2-r1", "w2"),
      ],
      samples: [
        ...[1, 2, 3, 4].map((tick) => sample("w1-r1", tick, tick === 1 ? 1 : 2)),
        sample("w1-r1", 5, 2),
        sample("w2-r1", 1, 1),
        sample("w2-r1", 2, 1),
        sample("w2-r1", 3, 1, false),
        sample("w2-r1", 4, 1, false),
        sample("w2-r1", 5, 1),
      ],
    }),
    states: {
      w1: { kind: "silent", flatTicks: 3 },
      w2: { kind: "working" },
    },
    events: [
      { kind: "child_silent", key: "child_silent:thread:w1:task-w1/w1-r1@2", notify: "parent" },
    ],
  },
  {
    name: "a kind with no measured gap is never silent",
    snapshot: delegation(["w1"], {
      runs: [run("parent-r1", "parent", { status: "completed" }), run("w1-r1", "w1")],
      samples: [1, 2, 3, 4, 5, 6].map((tick) => sample("w1-r1", tick, 1)),
      silenceTicks: {},
    }),
    states: { w1: { kind: "working" } },
    events: [],
  },
  {
    name: "A waits on B waits on A, both ended their turns: one cycle event",
    snapshot: snapshot({
      threads: [thread("a"), thread("b")],
      runs: [run("a-r1", "a", { status: "completed" }), run("b-r1", "b", { status: "completed" })],
      waits: [
        { id: "wait-ab", waiter: "a", target: { kind: "thread", id: "b" } },
        { id: "wait-ba", waiter: "b", target: { kind: "thread", id: "a" } },
      ],
    }),
    states: {
      a: { kind: "waiting-on", on: [{ kind: "thread", id: "b" }] },
      b: { kind: "waiting-on", on: [{ kind: "thread", id: "a" }] },
    },
    events: [{ kind: "wait_cycle", key: "wait_cycle:cycle:a,b:wait-ab,wait-ba" }],
  },
  {
    name: "a running parent waits on its task, the child ended waiting on the parent: no cycle",
    snapshot: snapshot({
      threads: [thread("p"), thread("c")],
      runs: [run("p-r1", "p"), run("c-r1", "c", { status: "completed" })],
      tasks: [{ id: "task-c", parent: "p", child: "c" }],
      waits: [
        { id: "wait-pc", waiter: "p", target: { kind: "task", id: "task-c" } },
        { id: "wait-cp", waiter: "c", target: { kind: "thread", id: "p" } },
      ],
    }),
    states: { c: { kind: "waiting-on", on: [{ kind: "thread", id: "p" }] } },
    events: [],
  },
  {
    name: "A waits on B, B failed with its wait on A open: the target failed, no cycle",
    snapshot: snapshot({
      threads: [thread("a"), thread("b")],
      runs: [run("a-r1", "a"), run("b-r1", "b", { status: "failed" })],
      waits: [
        { id: "wait-ab", waiter: "a", target: { kind: "thread", id: "b" } },
        { id: "wait-ba", waiter: "b", target: { kind: "thread", id: "a" } },
      ],
    }),
    states: { b: { kind: "waiting-on", on: [{ kind: "thread", id: "a" }] } },
    events: [{ kind: "target_failed", key: "target_failed:wait:wait-ab:b@b-r1", notify: "a" }],
  },
  {
    name: "a child thread reused for a second task: only the newest task's parent is told",
    snapshot: snapshot({
      threads: [thread("p1"), thread("p2"), thread("c")],
      runs: [
        run("c-r1", "c", { status: "completed", finalMessage: true }),
        run("c-r2", "c", { status: "completed", finalMessage: true }),
      ],
      tasks: [
        { id: "task-a", parent: "p1", child: "c" },
        { id: "task-b", parent: "p2", child: "c" },
      ],
      receipts: [{ task: "task-a", run: "c-r1" }],
    }),
    states: { c: { kind: "ended", status: "completed", report: true } },
    events: [
      { kind: "report_undelivered", key: "report_undelivered:thread:c:task-b@c-r2", notify: "p2" },
    ],
  },
  {
    name: "a reused child's new task before its first run: the old run is not its report, no event",
    snapshot: snapshot({
      threads: [thread("p1"), thread("p2"), thread("c")],
      runs: [run("c-r1", "c", { status: "completed", finalMessage: true })],
      tasks: [
        { id: "task-a", parent: "p1", child: "c" },
        { id: "task-b", parent: "p2", child: "c" },
      ],
      waits: [{ id: "wait-b", waiter: "p2", target: { kind: "task", id: "task-b" } }],
      receipts: [{ task: "task-a", run: "c-r1" }],
    }),
    states: { c: { kind: "ended", status: "completed", report: true } },
    events: [],
  },
  {
    name: "a dead child under two tasks: the newest task's parent is told",
    snapshot: snapshot({
      threads: [thread("p1"), thread("p2"), thread("c", { session: false, since: "s3" })],
      runs: [run("c-r1", "c")],
      tasks: [
        { id: "task-a", parent: "p1", child: "c" },
        { id: "task-b", parent: "p2", child: "c" },
      ],
    }),
    states: { c: { kind: "dead", why: "no provider session" } },
    events: [{ kind: "child_dead", key: "child_dead:thread:c:task-b/c-r1@s3", notify: "p2" }],
  },
  {
    name: "a wait on a child launched but not yet running is no event",
    snapshot: delegation(["w1"], {
      runs: [run("parent-r1", "parent", { status: "completed" })],
    }),
    states: { parent: { kind: "waiting-on", on: [{ kind: "task", id: "task-w1" }] } },
    events: [],
  },
  {
    name: "a wait whose receiving thread is archived is orphaned",
    snapshot: snapshot({
      threads: [thread("gone", { status: "archived", since: "s9" }), thread("w1")],
      runs: [run("gone-r1", "gone", { status: "completed" }), run("w1-r1", "w1")],
      waits: [{ id: "wait-1", waiter: "gone", target: { kind: "thread", id: "w1" } }],
      prWatches: [{ id: "watch-2", watcher: "missing", pr: "pr-1" }],
      pullRequests: [{ id: "pr-1", state: "open", head: "h1", blocked: "no", checks: [] }],
    }),
    states: {
      gone: { kind: "waiting-on", on: [{ kind: "thread", id: "w1" }] },
      w1: { kind: "working" },
    },
    events: [
      { kind: "wait_orphaned", key: "wait_orphaned:wait:wait-1:gone@s9" },
      { kind: "wait_orphaned", key: "wait_orphaned:watch:watch-2:missing@missing" },
    ],
  },
  {
    name: "a PR head that conflicts gets no check: not CI pending, its watcher is told",
    snapshot: snapshot({
      threads: [thread("queue")],
      runs: [run("queue-r1", "queue", { status: "completed" })],
      prWatches: [{ id: "watch-1", watcher: "queue", pr: "pr-9" }],
      pullRequests: [
        {
          id: "pr-9",
          state: "open",
          head: "h2",
          blocked: "no",
          checks: [check("ci", 1, "success")],
          conflicting: true,
        },
      ],
    }),
    states: { queue: { kind: "waiting-on", on: [{ kind: "pr", id: "pr-9" }] } },
    events: [
      {
        kind: "target_failed",
        key: "target_failed:watch:watch-1:pr-9@h2:conflicting",
        notify: "queue",
      },
    ],
  },
  {
    name: "a PR head with no check after the grace time: not CI pending, its watcher is told",
    snapshot: snapshot({
      threads: [thread("queue")],
      runs: [run("queue-r1", "queue", { status: "completed" })],
      prWatches: [{ id: "watch-1", watcher: "queue", pr: "pr-9" }],
      pullRequests: [
        { id: "pr-9", state: "open", head: "h2", blocked: "no", checks: [], noChecks: "missing" },
      ],
    }),
    states: { queue: { kind: "waiting-on", on: [{ kind: "pr", id: "pr-9" }] } },
    events: [
      {
        kind: "target_failed",
        key: "target_failed:watch:watch-1:pr-9@h2:no-checks",
        notify: "queue",
      },
    ],
  },
  {
    name: "a reused child's older undelivered run goes to its own task, not the newest one",
    snapshot: snapshot({
      threads: [
        thread("p1", { kind: "orchestrator" }),
        thread("p2", { kind: "orchestrator" }),
        thread("c"),
      ],
      runs: [
        run("p1-r1", "p1", { status: "completed" }),
        run("p2-r1", "p2", { status: "completed" }),
        run("c-r1", "c", { status: "completed", finalMessage: true }),
      ],
      tasks: [
        { id: "task-a", parent: "p1", child: "c", firstRun: "c-r1" },
        { id: "task-b", parent: "p2", child: "c", firstRun: null },
      ],
    }),
    states: { c: { kind: "ended", status: "completed", report: true } },
    events: [
      {
        kind: "report_undelivered",
        key: "report_undelivered:thread:c:task-a@c-r1",
        notify: "p1",
      },
    ],
  },
  {
    name: "a parent still waits on a superseded task: told once per task, not per run of the child",
    snapshot: snapshot({
      threads: [
        thread("p1", { kind: "orchestrator" }),
        thread("p2", { kind: "orchestrator" }),
        thread("c"),
      ],
      runs: [
        run("p1-r1", "p1", { status: "completed" }),
        run("p2-r1", "p2", { status: "completed" }),
        run("c-r1", "c", { status: "completed", finalMessage: true }),
        run("c-r2", "c", { status: "completed", finalMessage: true }),
      ],
      tasks: [
        { id: "task-a", parent: "p1", child: "c" },
        { id: "task-b", parent: "p2", child: "c" },
      ],
      receipts: [
        { task: "task-a", run: "c-r1" },
        { task: "task-b", run: "c-r2" },
      ],
      waits: [{ id: "wait-a", waiter: "p1", target: { kind: "task", id: "task-a" } }],
    }),
    states: { p1: { kind: "waiting-on", on: [{ kind: "task", id: "task-a" }] } },
    events: [
      { kind: "target_gone", key: "target_gone:wait:wait-a:task-a@superseded", notify: "p1" },
    ],
  },
  {
    name: "a writer's PR red on CI / test on 3 pushes: one task_looping to the parent, once per head",
    snapshot: looping({}),
    states: { w1: { kind: "working" } },
    events: [{ kind: "task_looping", key: `task_looping:pr:o/r#7:${sha("c")}`, notify: "parent" }],
  },
  {
    name: "a green head after the 3 red ones: no task_looping",
    snapshot: looping({
      head: sha("d"),
      pushes: [
        redHead("a"),
        redHead("b"),
        redHead("c"),
        { head: sha("d"), result: "green", failures: [] },
      ],
    }),
    states: { w1: { kind: "working" } },
    events: [],
  },
  {
    name: "the parent let it go on after the stop head: no task_looping",
    snapshot: looping({ continuedAfter: sha("c") }),
    states: { w1: { kind: "working" } },
    events: [],
  },
];

const rowNamed = (start: string) => rows.find((row) => row.name.startsWith(start))!.snapshot;

describe("judgeSupervision", () => {
  it.each(rows)("$name", (row) => {
    const judged = judgeSupervision(row.snapshot);
    for (const [subject, state] of Object.entries(row.states)) {
      assert.deepStrictEqual(judged.states.get(subject), state, subject);
    }
    assert.deepStrictEqual(
      judged.events.map(({ kind, key, notify }) =>
        notify === undefined ? { kind, key } : { kind, key, notify },
      ),
      row.events,
    );
    for (const event of judged.events) assert.isTrue(event.evidence.length > 0, event.key);
  });

  it("names the PR a silent writer left in its evidence", () => {
    const [event] = judgeSupervision(rowNamed("writer ended silent")).events;
    assert.include(event!.evidence, "pr-7");
    assert.include(event!.evidence, "ended without a report");
  });

  it("says why a task loops and which PR comment lets it go on", () => {
    const [event] = judgeSupervision(rowNamed("a writer's PR red on CI / test")).events;
    assert.include(event!.evidence, "CI / test is red on 3 pushes in a row");
    assert.include(event!.evidence, `loop: go on after ${sha("c")}`);
  });

  it("gives the same keys for the same snapshot, a new key for a new episode", () => {
    const lost = rowNamed("machine lost");
    const keys = (input: SupervisorSnapshot) => judgeSupervision(input).events.map((e) => e.key);
    assert.deepStrictEqual(keys(lost), keys(structuredClone(lost)));

    const back = {
      ...lost,
      links: [{ machine: "desk", state: "reachable" as const, since: "l8" }],
    };
    assert.deepStrictEqual(keys(back), []);
    const lostAgain = {
      ...lost,
      links: [{ machine: "desk", state: "unreachable" as const, since: "l9" }],
    };
    assert.deepStrictEqual(keys(lostAgain), [
      "child_dead:thread:w1:task-w1/desk@l9",
      "child_dead:thread:w2:task-w2/desk@l9",
    ]);

    const silent = rowNamed("flat over awake ticks");
    const moved = { ...silent, samples: [...silent.samples, sample("w1-r1", 6, 3)] };
    assert.deepStrictEqual(keys(moved), []);
    const flatAgain = {
      ...moved,
      samples: [...moved.samples, ...[7, 8, 9].map((tick) => sample("w1-r1", tick, 3))],
    };
    assert.deepStrictEqual(keys(flatAgain), ["child_silent:thread:w1:task-w1/w1-r1@6"]);

    // A child's CI wait settles green with nothing pending: now its report is due, once.
    const onCi = rowNamed("a child that ended its turn waiting on CI");
    const green = {
      ...onCi,
      pullRequests: onCi.pullRequests.map((pr) => ({
        ...pr,
        blocked: "no" as const,
        checks: [check("ci", 2, "success")],
      })),
    };
    assert.deepStrictEqual(keys(green), ["ended_no_report:thread:w1:task-w1@w1-r1:pr-7@h1"]);
    assert.deepStrictEqual(keys(snapshot({})), []);

    // The reused child runs again for the newer task: the superseded task's wait keeps its key.
    const superseded = rowNamed("a parent still waits on a superseded task");
    const rerun = {
      ...superseded,
      runs: [...superseded.runs, run("c-r3", "c", { status: "completed", finalMessage: true })],
      receipts: [...superseded.receipts, { task: "task-b", run: "c-r3" }],
    };
    assert.deepStrictEqual(keys(rerun), keys(superseded));

    const red = snapshot({
      threads: [thread("queue")],
      runs: [run("queue-r1", "queue", { status: "completed" })],
      prWatches: [{ id: "watch-1", watcher: "queue", pr: "pr-9" }],
      pullRequests: [
        {
          id: "pr-9",
          state: "open",
          head: "h1",
          blocked: "checks",
          checks: [check("ci", 1, "failure")],
        },
      ],
    });
    const withChecks = (...checks: CheckRun[]) => ({
      ...red,
      pullRequests: red.pullRequests.map((pr) => ({ ...pr, checks })),
    });
    assert.deepStrictEqual(keys(red), ["target_failed:watch:watch-1:pr-9@h1:red:ci#1"]);
    assert.deepStrictEqual(
      keys(withChecks(check("ci", 1, "failure"), check("ci", 2, "pending"))),
      [],
    );
    assert.deepStrictEqual(keys(withChecks(check("ci", 1, "failure"), check("ci", 2, "failure"))), [
      "target_failed:watch:watch-1:pr-9@h1:red:ci#2",
    ]);

    // A watched PR held on purpose: hold label + only hold check red (cancelled checks ignored).
    const hold = { check: "hold-check", labels: ["do-not-touch", "hold"] };
    const heldPr = (
      extra: {
        readonly checks?: PullRequestRecord["checks"];
        readonly labels?: ReadonlyArray<string> | undefined;
        readonly hold?: PullRequestRecord["hold"] | undefined;
      } = {},
    ) => {
      const labels = "labels" in extra ? extra.labels : ["hold"];
      const prHold = "hold" in extra ? extra.hold : hold;
      return snapshot({
        threads: [thread("queue")],
        runs: [run("queue-r1", "queue", { status: "completed" })],
        prWatches: [{ id: "watch-1", watcher: "queue", pr: "pr-9" }],
        pullRequests: [
          {
            id: "pr-9",
            state: "open",
            head: "h1",
            blocked: "checks",
            checks: extra.checks ?? [
              check("hold-check", 1, "failure"),
              check("ci", 1, "cancelled"),
              check("lint", 1, "success"),
            ],
            ...(labels === undefined ? {} : { labels }),
            ...(prHold === undefined ? {} : { hold: prHold }),
          },
        ],
      });
    };
    assert.deepStrictEqual(keys(heldPr()), []);
    // A real red check beside the hold check is reported as today.
    assert.deepStrictEqual(
      keys(
        heldPr({
          checks: [
            check("hold-check", 1, "failure"),
            check("test", 1, "failure"),
            check("ci", 1, "cancelled"),
          ],
        }),
      ),
      ["target_failed:watch:watch-1:pr-9@h1:red:hold-check#1,test#1"],
    );
    // Label removed while the red check is still there: reported.
    assert.deepStrictEqual(keys(heldPr({ labels: [] })), [
      "target_failed:watch:watch-1:pr-9@h1:red:hold-check#1",
    ]);
    // No project setting: as today.
    assert.deepStrictEqual(keys(heldPr({ hold: undefined })), [
      "target_failed:watch:watch-1:pr-9@h1:red:hold-check#1",
    ]);
    // Labels unreadable (absent): reported.
    assert.deepStrictEqual(keys(heldPr({ labels: undefined })), [
      "target_failed:watch:watch-1:pr-9@h1:red:hold-check#1",
    ]);
    // A delegated child watching a held PR holds its wait: neither target_failed nor ended_no_report.
    const childHeld = delegation(["w1"], {
      waits: [],
      prWatches: [{ id: "watch-7", watcher: "w1", pr: "pr-7" }],
      runs: [
        run("parent-r1", "parent", { status: "completed", finalMessage: true }),
        run("w1-r1", "w1", { status: "completed" }),
      ],
      pullRequests: [
        {
          id: "pr-7",
          owner: "w1",
          state: "open",
          head: "h1",
          blocked: "no",
          checks: [check("hold-check", 1, "failure"), check("ci", 1, "cancelled")],
          labels: ["hold"],
          hold,
        },
      ],
    });
    assert.deepStrictEqual(keys(childHeld), []);
  });
});
