/**
 * Fork (issue 880): the armed PR sweep's judge, one row per rule. Each row asks: given this pull
 * request now and what the last sweep remembered, does it wake (and why), wait, or drop, and what
 * is remembered for the next sweep?
 */
import { describe, expect, it } from "@effect/vitest";

import {
  type ArmedCheck,
  type ArmedPull,
  BLOCKED_LABEL,
  DISARM_GRACE_MS,
  judgePull,
  latestChecks,
  type Tracked,
  wakeKey,
} from "./armedJudge.ts";
import { type JudgedPush, recordPush } from "../budgets/headLedger.ts";

const MIN = 60_000;
const NOW = 1_000 * MIN;
const settings = { stallMinutes: 30, rerunGraceMinutes: 12, aggregateChecks: ["fork-ci-result"] };

const pull = (overrides: Partial<ArmedPull> = {}): ArmedPull => ({
  id: "PR_1",
  repository: "acme/app",
  number: 7,
  url: "https://github.com/acme/app/pull/7",
  title: "Add thing",
  state: "open",
  armed: true,
  head: "a".repeat(40),
  mergeable: "mergeable",
  checks: [{ name: "test", state: "success", completedAt: NOW - 5 * MIN }],
  labels: [],
  ...overrides,
});

const tracked = (overrides: Partial<Tracked> = {}): Tracked => ({
  id: "PR_1",
  repository: "acme/app",
  number: 7,
  url: "https://github.com/acme/app/pull/7",
  title: "Add thing",
  head: "a".repeat(40),
  notGreenSince: null,
  offSince: null,
  failedAt: null,
  rerunSince: null,
  missingSince: null,
  armedSeen: true,
  ...overrides,
});

const failed = (name: string, endedMinutesAgo: number): ArmedCheck => ({
  name,
  state: "failure",
  completedAt: NOW - endedMinutesAgo * MIN,
});
const pending = (name: string): ArmedCheck => ({ name, state: "pending", completedAt: null });

/**
 * Sweeps one pull request head after head with no re-run grace; each head is judged twice (a red
 * head is judged again every sweep), so each is one push. Returns the verdict's detail or type.
 */
function sweeper() {
  const noGrace = { ...settings, rerunGraceMinutes: 0 };
  let previous: Tracked | undefined;
  // The head ledger, as the sweep keeps it.
  let pushes: ReadonlyArray<JudgedPush> = [];
  const judge = (head: string, checks: ArmedCheck[]) => {
    const judged = judgePull({
      pull: pull({ head, checks }),
      previous,
      pushes,
      nowMs: NOW,
      settings: noGrace,
    });
    if (judged.push !== undefined) pushes = recordPush(pushes, judged.push);
    previous = judged.next!;
    return judged;
  };
  const sweep = (head: string, checks: ArmedCheck[]) => {
    judge(head, checks);
    const { verdict } = judge(head, checks);
    return verdict.type === "wake" ? verdict.detail : verdict.type;
  };
  return { sweep, pushes: () => pushes };
}

interface Row {
  readonly name: string;
  readonly pull: ArmedPull;
  readonly previous?: Tracked;
  readonly verdict: string;
  readonly notGreenSince?: number | null;
  readonly forgotten?: true;
  /** A last wake: remembered only until it is sent. */
  readonly final?: true;
}

const rows: ReadonlyArray<Row> = [
  { name: "green armed pull request", pull: pull(), verdict: "green", notGreenSince: null },
  {
    name: "green again clears the since-when",
    pull: pull(),
    previous: tracked({ notGreenSince: NOW - 20 * MIN }),
    verdict: "green",
    notGreenSince: null,
  },
  {
    name: "conflict wakes at once",
    pull: pull({ mergeable: "conflicting" }),
    verdict: "wake:conflict",
    notGreenSince: NOW,
  },
  {
    name: "red inside the re-run grace waits",
    pull: pull({ checks: [failed("test", 5)] }),
    verdict: "waiting",
    notGreenSince: NOW,
  },
  {
    name: "red at the end of the grace wakes",
    pull: pull({ checks: [failed("test", 12)] }),
    verdict: "wake:red",
  },
  {
    name: "red with a check still running waits for the run to finish",
    pull: pull({ checks: [failed("lint", 40), pending("test")] }),
    previous: tracked({ notGreenSince: NOW - 10 * MIN }),
    verdict: "waiting",
    notGreenSince: NOW - 10 * MIN,
  },
  {
    name: "a re-run in progress (same name pending) is not red",
    pull: pull({ checks: [failed("test", 40), pending("test")] }),
    verdict: "waiting",
  },
  {
    name: "a re-run that passed replaces the failed attempt",
    pull: pull({
      checks: [failed("test", 40), { name: "test", state: "success", completedAt: NOW - MIN }],
    }),
    verdict: "green",
  },
  {
    name: "red with no end time counts from the first sweep that saw it",
    pull: pull({ checks: [{ name: "test", state: "failure", completedAt: null }] }),
    previous: tracked({ notGreenSince: NOW - 13 * MIN }),
    verdict: "wake:red",
  },
  {
    name: "red never counts as stalled inside its grace",
    pull: pull({ checks: [failed("test", 1)] }),
    previous: tracked({ notGreenSince: NOW - 60 * MIN }),
    verdict: "waiting",
  },
  {
    name: "pending under the stall time waits",
    pull: pull({ checks: [pending("test")] }),
    previous: tracked({ notGreenSince: NOW - 29 * MIN }),
    verdict: "waiting",
  },
  {
    name: "pending for the stall time wakes stalled",
    pull: pull({ checks: [pending("test")] }),
    previous: tracked({ notGreenSince: NOW - 30 * MIN }),
    verdict: "wake:stalled",
    notGreenSince: NOW - 30 * MIN,
  },
  {
    name: "no checks at all for the stall time wakes stalled",
    pull: pull({ checks: [] }),
    previous: tracked({ notGreenSince: NOW - 31 * MIN }),
    verdict: "wake:stalled",
  },
  {
    name: "a new head starts its since-when again",
    pull: pull({ head: "b".repeat(40), checks: [pending("test")] }),
    previous: tracked({ notGreenSince: NOW - 60 * MIN }),
    verdict: "waiting",
    notGreenSince: NOW,
  },
  {
    name: "auto-merge off, never followed: not ours",
    pull: pull({ armed: false }),
    verdict: "drop",
    forgotten: true,
  },
  {
    name: "auto-merge just turned off waits (the queue turns it off for a moment itself)",
    pull: pull({ armed: false }),
    previous: tracked(),
    verdict: "waiting",
  },
  {
    name: "auto-merge off for the grace wakes disarmed, followed only until that is sent",
    pull: pull({ armed: false }),
    previous: tracked({ offSince: NOW - DISARM_GRACE_MS }),
    verdict: "wake:disarmed",
    final: true,
  },
  {
    name: "armed again clears the off time",
    pull: pull(),
    previous: tracked({ offSince: NOW - 5 * MIN }),
    verdict: "green",
  },
  {
    name: "closed while followed wakes closed, followed only until that is sent",
    pull: pull({ state: "closed" }),
    previous: tracked(),
    verdict: "wake:closed",
    final: true,
  },
  {
    name: "closed, never followed: not ours",
    pull: pull({ state: "closed" }),
    verdict: "drop",
    forgotten: true,
  },
  {
    name: "followed for its blocked label only: the label gone and never armed, forgotten without a word",
    pull: pull({ armed: false }),
    previous: tracked({ armedSeen: false, offSince: null }),
    verdict: "drop",
    forgotten: true,
  },
  {
    name: "merged: forgotten without a word",
    pull: pull({ state: "merged" }),
    previous: tracked({ notGreenSince: NOW - 60 * MIN }),
    verdict: "drop",
    forgotten: true,
  },
];

describe("judgePull", () => {
  it.each(rows)("$name", (row) => {
    const judged = judgePull({
      pull: row.pull,
      previous: row.previous,
      pushes: [],
      nowMs: NOW,
      settings,
    });
    const verdict =
      judged.verdict.type === "wake" ? `wake:${judged.verdict.reason}` : judged.verdict.type;
    expect(verdict).toBe(row.verdict);
    if (row.forgotten === true) expect(judged.next).toBeNull();
    else expect(judged.next).not.toBeNull();
    expect(judged.final).toBe(row.final);
    if (row.notGreenSince !== undefined) {
      expect(judged.next?.notGreenSince).toBe(row.notGreenSince);
    }
  });

  it("a disarmed wait keeps the first off time across sweeps", () => {
    const first = judgePull({
      pull: pull({ armed: false }),
      previous: tracked(),
      pushes: [],
      nowMs: NOW,
      settings,
    });
    const second = judgePull({
      pull: pull({ armed: false }),
      previous: first.next!,
      pushes: [],
      nowMs: NOW + 5 * MIN,
      settings,
    });
    expect(second.next?.offSince).toBe(NOW);
  });

  it("the one re-run gets its own stall time: no stalled at 30 min on the head while it runs", () => {
    // A first run fails at +13, fork-ci re-runs it at +25; the head is 30 min old at +30.
    const at = (minutes: number) => NOW + minutes * MIN;
    const step = (previous: Tracked | undefined, minutes: number, checks: ArmedCheck[]) =>
      judgePull({ pull: pull({ checks }), previous, pushes: [], nowMs: at(minutes), settings });
    const first = step(undefined, 0, [pending("test")]);
    const failedRun = { name: "test", state: "failure" as const, completedAt: at(13) };
    const red = step(first.next!, 13, [failedRun]);
    expect(red.verdict.type).toBe("waiting");
    const rerun = step(red.next!, 25, [pending("test")]);
    expect(rerun.verdict.type).toBe("waiting");
    const at30 = step(rerun.next!, 30, [pending("test")]);
    expect(at30.verdict).toMatchObject({ type: "waiting" });
    expect(at30.next?.notGreenSince).toBe(at(0));
    // The re-run ends red: red after its grace, never stalled first.
    const rerunFailed = { name: "test", state: "failure" as const, completedAt: at(37) };
    expect(step(at30.next!, 37, [rerunFailed]).verdict.type).toBe("waiting");
    const after = step(step(at30.next!, 37, [rerunFailed]).next!, 49, [rerunFailed]);
    expect(after.verdict).toMatchObject({ type: "wake", reason: "red" });
    // A re-run that hangs still stalls, 30 min after it started.
    expect(step(at30.next!, 54, [pending("test")]).verdict.type).toBe("waiting");
    expect(step(at30.next!, 55, [pending("test")]).verdict).toMatchObject({
      type: "wake",
      reason: "stalled",
    });
  });

  it("names every failing check in the detail", () => {
    const judged = judgePull({
      pull: pull({ checks: [failed("lint", 20), failed("test", 15)] }),
      previous: undefined,
      pushes: [],
      nowMs: NOW,
      settings,
    });
    expect(judged.verdict).toMatchObject({
      type: "wake",
      reason: "red",
      detail: "failing: lint, test",
    });
  });

  it("the merge conveyor's blocked label wakes at once, armed or not, saying what blocks it", () => {
    const judged = judgePull({
      pull: pull({
        armed: false,
        mergeable: "conflicting",
        checks: [failed("test", 1)],
        labels: [BLOCKED_LABEL],
      }),
      previous: undefined,
      pushes: [],
      nowMs: NOW,
      settings,
    });
    expect(judged.verdict).toEqual({
      type: "wake",
      reason: "blocked",
      detail: `labelled ${BLOCKED_LABEL}: conflict with its base; failing: test`,
    });
    expect(judged.next).toMatchObject({ notGreenSince: NOW, armedSeen: false });
  });

  it("a check red on 3 pushes in a row goes round in circles; a green head starts again", () => {
    const { sweep, pushes } = sweeper();
    expect(sweep("a".repeat(40), [failed("test", 0)])).toBe("failing: test");
    expect(sweep("b".repeat(40), [failed("lint", 0), failed("test", 0)])).toBe(
      "failing: lint, test",
    );
    expect(sweep("c".repeat(40), [failed("test", 0)])).toBe(
      "failing: test; going round in circles: test is red on 3 pushes in a row (aaaaaaa, bbbbbbb, ccccccc). Find the cause by hand or change the approach, not another fix round like the last ones",
    );
    expect(pushes().map((push) => push.head[0])).toEqual(["a", "b", "c"]);
    // Its re-run passes: the head's green replaces its red, and the count starts again.
    expect(sweep("c".repeat(40), [{ name: "test", state: "success", completedAt: NOW }])).toBe(
      "green",
    );
    expect(sweep("d".repeat(40), [failed("test", 0)])).toBe("failing: test");
  });

  it("an aggregate check red with a different check on each push is no loop", () => {
    // This repository's real red heads: `fork-ci-result` needs every job, so it fails with each.
    const { sweep } = sweeper();
    sweep("a".repeat(40), [failed("fork-ci-result", 0), failed("Lint", 0)]);
    sweep("b".repeat(40), [failed("fork-ci-result", 0), failed("Test Web 1", 0)]);
    expect(sweep("c".repeat(40), [failed("fork-ci-result", 0), failed("Test Server 1", 0)])).toBe(
      "failing: fork-ci-result, Test Server 1",
    );
    // The same real check red under it on 3 pushes is one, named without the aggregate.
    const again = sweeper();
    const both = [failed("fork-ci-result", 0), failed("Test Server 1", 0)];
    for (const letter of "xy") again.sweep(letter.repeat(40), both);
    expect(again.sweep("z".repeat(40), both)).toContain(
      "going round in circles: Test Server 1 is red on 3 pushes in a row (xxxxxxx, yyyyyyy, zzzzzzz).",
    );
  });

  it("keeps the newest 10 judged heads", () => {
    const { sweep, pushes } = sweeper();
    const heads = [..."abcdefghijkl"].map((letter) => letter.repeat(40));
    for (const head of heads) sweep(head, [{ name: "test", state: "success", completedAt: NOW }]);
    expect(pushes().map((push) => push.head)).toEqual(heads.slice(-10));
  });

  it("a head pushed again moves to the end", () => {
    const { sweep, pushes } = sweeper();
    sweep("a".repeat(40), [failed("test", 0)]);
    sweep("b".repeat(40), [failed("lint", 0)]);
    sweep("a".repeat(40), [failed("test", 0)]);
    expect(pushes().map((push) => push.head[0])).toEqual(["b", "a"]);
  });

  it("a zero re-run grace wakes a red at once", () => {
    const judged = judgePull({
      pull: pull({ checks: [failed("test", 0)] }),
      previous: undefined,
      pushes: [],
      nowMs: NOW,
      settings: { ...settings, rerunGraceMinutes: 0 },
    });
    expect(judged.verdict).toMatchObject({ type: "wake", reason: "red" });
  });
});

describe("latestChecks and wakeKey", () => {
  it("keeps one check per name: pending first, else the latest end", () => {
    expect(
      latestChecks([
        failed("a", 10),
        { name: "a", state: "success", completedAt: NOW },
        pending("b"),
        failed("b", 1),
      ]),
    ).toEqual([{ name: "a", state: "success", completedAt: NOW }, pending("b")]);
  });

  it("keys a wake by pull request, head and reason", () => {
    expect(wakeKey(tracked(), "red")).toBe(`acme/app#7@${"a".repeat(40)}:red`);
  });
});
