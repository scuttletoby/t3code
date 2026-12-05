// Fork: a parent hears once per account and reset window that its tasks stop on a limit.
import { NodeId, ProviderInstanceId, ThreadId } from "@t3tools/contracts";
import { assert, describe, it } from "@effect/vitest";
import * as DateTime from "effect/DateTime";

import {
  type LimitReportPlan,
  type LimitReportRecord,
  type LimitStop,
  limitReportText,
  openLimitReports,
  planLimitReport,
  SAME_RESET_SLACK_MS,
  UNKNOWN_RESET_QUIET_MS,
} from "./limitReport.ts";

const parent = ThreadId.make("thread:orchestrator");
const otherParent = ThreadId.make("thread:other-orchestrator");
const main = ProviderInstanceId.make("claude_main");
const second = ProviderInstanceId.make("claude_second");
const stoppedAt = "2026-11-29T10:00:00.000Z";
const resetAt = "2026-11-29T15:00:00.000Z";
const nowMs = Date.parse("2026-11-29T10:00:05.000Z");

const stop = (overrides: {
  readonly id?: string;
  readonly threadId?: ThreadId;
  readonly title?: string | null;
  readonly instanceId?: ProviderInstanceId;
  readonly accountKey?: string;
  readonly failure?: LimitStop["failure"];
  readonly stoppedAt?: string;
}): LimitStop => ({
  task: {
    id: NodeId.make(overrides.id ?? "node:task-a"),
    threadId: overrides.threadId ?? parent,
    title: overrides.title === undefined ? "Review PR" : overrides.title,
    providerInstanceId: overrides.instanceId ?? main,
  },
  accountKey: overrides.accountKey ?? "claudeAgent:account:one",
  failure: overrides.failure === undefined ? { class: "usage_limit", resetAt } : overrides.failure,
  stoppedAt: overrides.stoppedAt ?? stoppedAt,
});

const reported = (plan: LimitReportPlan): LimitReportRecord => {
  assert.equal(plan.kind, "report");
  return (plan as Extract<LimitReportPlan, { kind: "report" }>).record;
};

describe("planLimitReport", () => {
  it("delivers any stop that is not a usage limit as today", () => {
    for (const failure of [
      null,
      { class: "provider_error", resetAt },
      { class: "x", resetAt: null },
    ])
      assert.deepEqual(planLimitReport({ stop: stop({ failure }), records: [], nowMs }), {
        kind: "deliver",
      });
  });

  it("reports the first limit stop on an account, with the account, the reset and the task", () => {
    const plan = planLimitReport({ stop: stop({}), records: [], nowMs });
    const record = reported(plan);
    assert.deepInclude(record, {
      parentThreadId: parent,
      accountKey: "claudeAgent:account:one",
      instanceId: main,
      quietUntil: resetAt,
      resetKnown: true,
      reportedAt: stoppedAt,
      reportedTaskId: NodeId.make("node:task-a"),
      quietTaskIds: [],
    });
    assert.equal(
      (plan as Extract<LimitReportPlan, { kind: "report" }>).text,
      `Account claude_main is out of usage until ${resetAt}: task "Review PR" (node:task-a) stopped there. ` +
        "Other tasks of this thread that stop on this account before then are not reported again; " +
        "task_status lists them.",
    );
  });

  it("keeps a second task that stops on the same account before the reset quiet", () => {
    const record = reported(planLimitReport({ stop: stop({}), records: [], nowMs }));
    const plan = planLimitReport({
      stop: stop({ id: "node:task-b", stoppedAt: "2026-11-29T11:00:00.000Z" }),
      records: [record],
      nowMs: Date.parse("2026-11-29T11:00:01.000Z"),
    });
    assert.deepEqual(plan, {
      kind: "quiet",
      record: { ...record, quietTaskIds: [NodeId.make("node:task-b")] },
      changed: true,
    });
  });

  it("keeps the same task's next limit stop in the window quiet (a resend, not every turn)", () => {
    const record = reported(planLimitReport({ stop: stop({}), records: [], nowMs }));
    const again = stop({ stoppedAt: "2026-11-29T10:30:00.000Z" });
    const plan = planLimitReport({ stop: again, records: [record], nowMs: nowMs + 1_800_000 });
    assert.deepEqual(plan, { kind: "quiet", record, changed: false });
  });

  it("a replayed stop gives the same record, so a store writes it once", () => {
    const first = reported(planLimitReport({ stop: stop({}), records: [], nowMs }));
    const replayBeforeStore = reported(
      planLimitReport({ stop: stop({}), records: [], nowMs: nowMs + 60_000 }),
    );
    assert.equal(replayBeforeStore.id, first.id);
    const b = planLimitReport({ stop: stop({ id: "node:task-b" }), records: [first], nowMs });
    assert.equal(b.kind, "quiet");
    const withB = (b as Extract<LimitReportPlan, { kind: "quiet" }>).record;
    assert.deepEqual(
      planLimitReport({ stop: stop({ id: "node:task-b" }), records: [withB], nowMs }),
      { kind: "quiet", record: withB, changed: false },
    );
  });

  it("treats a reset a few seconds off the told one as the same window", () => {
    const record = reported(planLimitReport({ stop: stop({}), records: [], nowMs }));
    const near = DateTime.formatIso(DateTime.makeUnsafe(Date.parse(resetAt) + SAME_RESET_SLACK_MS));
    const plan = planLimitReport({
      stop: stop({ id: "node:task-b", failure: { class: "usage_limit", resetAt: near } }),
      records: [record],
      nowMs,
    });
    assert.equal(plan.kind, "quiet");
    const earlier = planLimitReport({
      stop: stop({
        id: "node:task-c",
        failure: { class: "usage_limit", resetAt: "2026-11-29T12:00:00.000Z" },
      }),
      records: [record],
      nowMs,
    });
    assert.equal(earlier.kind, "quiet");
  });

  it("reports again when a stop gives a later reset than the parent was told", () => {
    const record = reported(planLimitReport({ stop: stop({}), records: [], nowMs }));
    const weekly = "2026-12-02T09:00:00.000Z";
    const plan = planLimitReport({
      stop: stop({ id: "node:task-b", failure: { class: "usage_limit", resetAt: weekly } }),
      records: [record],
      nowMs,
    });
    const next = reported(plan);
    assert.equal(next.quietUntil, weekly);
    assert.equal(next.reportedTaskId, NodeId.make("node:task-b"));
    assert.notEqual(next.id, record.id);
    // With both records kept, the later window is the one that answers.
    assert.equal(
      planLimitReport({ stop: stop({ id: "node:task-c" }), records: [record, next], nowMs }).kind,
      "quiet",
    );
    const quiet = planLimitReport({
      stop: stop({ id: "node:task-c" }),
      records: [record, next],
      nowMs,
    });
    assert.equal((quiet as Extract<LimitReportPlan, { kind: "quiet" }>).record.id, next.id);
  });

  it("reports again once the told window has ended", () => {
    const record = reported(planLimitReport({ stop: stop({}), records: [], nowMs }));
    const after = "2026-11-29T15:30:00.000Z";
    const plan = planLimitReport({
      stop: stop({
        stoppedAt: after,
        failure: { class: "usage_limit", resetAt: "2026-11-29T20:00:00.000Z" },
      }),
      records: [record],
      nowMs: Date.parse(after),
    });
    assert.equal(reported(plan).quietUntil, "2026-11-29T20:00:00.000Z");
  });

  it("reports each account on its own, and two instances of one login as one account", () => {
    const record = reported(planLimitReport({ stop: stop({}), records: [], nowMs }));
    const otherAccount = planLimitReport({
      stop: stop({ id: "node:task-b", instanceId: second, accountKey: "claudeAgent:account:two" }),
      records: [record],
      nowMs,
    });
    assert.equal(reported(otherAccount).instanceId, second);
    const sameLogin = planLimitReport({
      stop: stop({ id: "node:task-c", instanceId: second }),
      records: [record],
      nowMs,
    });
    assert.equal(sameLogin.kind, "quiet");
  });

  it("reports to each parent on its own", () => {
    const record = reported(planLimitReport({ stop: stop({}), records: [], nowMs }));
    const plan = planLimitReport({
      stop: stop({ id: "node:task-b", threadId: otherParent }),
      records: [record],
      nowMs,
    });
    assert.equal(reported(plan).parentThreadId, otherParent);
  });

  it("holds an hour when the stop gives no usable reset, and a known reset after it is news", () => {
    for (const bad of [null, "not a time", "2026-11-29T09:00:00.000Z"]) {
      const record = reported(
        planLimitReport({
          stop: stop({ failure: { class: "usage_limit", resetAt: bad } }),
          records: [],
          nowMs,
        }),
      );
      assert.equal(record.resetKnown, false);
      assert.equal(
        record.quietUntil,
        DateTime.formatIso(DateTime.makeUnsafe(Date.parse(stoppedAt) + UNKNOWN_RESET_QUIET_MS)),
      );
    }
    const unknown = reported(
      planLimitReport({
        stop: stop({ failure: { class: "usage_limit", resetAt: null } }),
        records: [],
        nowMs,
      }),
    );
    assert.equal(
      limitReportText(unknown, stop({}).task),
      `Account claude_main is out of usage with no reset time given: task "Review PR" (node:task-a) stopped there. ` +
        "Other tasks of this thread that stop on this account in the next 60 minutes are not reported again; " +
        "task_status lists them.",
    );
    assert.equal(
      planLimitReport({
        stop: stop({ id: "node:task-b", failure: { class: "usage_limit", resetAt: null } }),
        records: [unknown],
        nowMs,
      }).kind,
      "quiet",
    );
    assert.equal(
      reported(planLimitReport({ stop: stop({ id: "node:task-b" }), records: [unknown], nowMs }))
        .resetKnown,
      true,
    );
  });

  it("compares against the known reset once one is told over a no-reset hold", () => {
    // One parent and account; the caller stores each plan's record by id.
    const store = new Map<string, LimitReportRecord>();
    const apply = (next: LimitStop) => {
      const plan = planLimitReport({ stop: next, records: [...store.values()], nowMs });
      if (plan.kind === "report") for (const ended of plan.ended) store.set(ended.id, ended);
      if (plan.kind !== "deliver") store.set(plan.record.id, plan.record);
      return plan.kind === "quiet" ? `quiet:${plan.changed}` : plan.kind;
    };
    const known = "2026-11-29T10:30:00.000Z";
    const a = stop({ id: "node:a", failure: { class: "usage_limit", resetAt: null } });
    const b = stop({
      id: "node:b",
      failure: { class: "usage_limit", resetAt: known },
      stoppedAt: "2026-11-29T10:01:00.000Z",
    });
    const c = stop({
      id: "node:c",
      failure: { class: "usage_limit", resetAt: known },
      stoppedAt: "2026-11-29T10:02:00.000Z",
    });
    assert.deepEqual(
      [apply(a), apply(b), apply(c), apply(b), apply(a)],
      ["report", "report", "quiet:true", "quiet:false", "quiet:false"],
    );
  });

  it("ends an older no-reset hold at a known reset told after it", () => {
    // One parent and account; the caller stores each plan's records by id; now is the stop time.
    const store = new Map<string, LimitReportRecord>();
    const apply = (next: LimitStop) => {
      const plan = planLimitReport({
        stop: next,
        records: [...store.values()],
        nowMs: Date.parse(next.stoppedAt),
      });
      if (plan.kind === "report") for (const ended of plan.ended) store.set(ended.id, ended);
      if (plan.kind !== "deliver") store.set(plan.record.id, plan.record);
      return plan.kind;
    };
    const a = stop({ id: "node:a", failure: { class: "usage_limit", resetAt: null } });
    const b = stop({
      id: "node:b",
      failure: { class: "usage_limit", resetAt: "2026-11-29T10:30:00.000Z" },
      stoppedAt: "2026-11-29T10:01:00.000Z",
    });
    const d = stop({
      id: "node:d",
      failure: { class: "usage_limit", resetAt: null },
      stoppedAt: "2026-11-29T10:40:00.000Z",
    });
    assert.deepEqual([apply(a), apply(b), apply(d)], ["report", "report", "report"]);
  });

  it("uses a valid reset time when the stop time does not parse", () => {
    const record = reported(
      planLimitReport({ stop: stop({ stoppedAt: "not a time" }), records: [], nowMs }),
    );
    assert.equal(record.resetKnown, true);
    assert.equal(record.quietUntil, resetAt);
  });

  it("names a task with no title by its id", () => {
    const plan = planLimitReport({ stop: stop({ title: null }), records: [], nowMs });
    assert.include(
      (plan as Extract<LimitReportPlan, { kind: "report" }>).text,
      "task node:task-a stopped",
    );
  });
});

describe("openLimitReports", () => {
  it("drops records whose window has ended and keeps the rest", () => {
    const record = reported(planLimitReport({ stop: stop({}), records: [], nowMs }));
    assert.deepEqual(openLimitReports([record], Date.parse(resetAt) - 1), [record]);
    assert.deepEqual(openLimitReports([record], Date.parse(resetAt)), []);
    assert.deepEqual(openLimitReports([{ ...record, quietUntil: "garbage" }], nowMs), []);
  });
});
