/**
 * Fork (supervisor step 4): the dry run sends nothing; it says what step 5 would send. The state
 * question: a key would be sent only on its second tick in a row, the same tick twice counts once,
 * a restart starts every key again (later, never twice), a stale file says so.
 */
import { assert, describe, it } from "@effect/vitest";

import { makeDryLedger, parseDryRun, rowsFor, type TickContext } from "./dryRun.ts";
import type { SupervisorEvent } from "./judge.ts";

const report: SupervisorEvent = {
  kind: "report_undelivered",
  subject: "thread:c",
  notify: "p",
  evidence: "Run c-r1 completed with a stored final message; p holds no receipt of it.",
  key: "report_undelivered:thread:c:t@c-r1",
};
const orphan: SupervisorEvent = {
  kind: "wait_orphaned",
  subject: "wait:w1",
  evidence: "Nobody can receive wait:w1: thread gone is archived.",
  key: "wait_orphaned:wait:w1:gone@s9",
};
const context = (tick: number, extra: Partial<TickContext> = {}): TickContext => ({
  tick,
  tickedAt: tick * 60_000,
  running: new Set(),
  unreadThreads: new Set(),
  waiterOf: new Map([["wait:w1", "gone"]]),
  projectOf: new Map([
    ["c", "proj"],
    ["p", "proj"],
    ["gone", "other"],
  ]),
  unread: [],
  silence: [],
  ...extra,
});

describe("supervisor dry run", () => {
  it("would send a key on its second tick in a row, counted once per tick", () => {
    const ledger = makeDryLedger();
    const first = ledger.update([report], context(1));
    assert.deepStrictEqual(
      first.rows.map(({ ticks, wouldSend, threads, projects }) => ({
        ticks,
        wouldSend,
        threads,
        projects,
      })),
      [{ ticks: 1, wouldSend: false, threads: ["c", "p"], projects: ["proj"] }],
    );
    // The same tick again (a retried tick) gives the same rows.
    assert.deepStrictEqual(ledger.update([report], context(1)), first);
    const second = ledger.update([report], context(2));
    assert.deepStrictEqual(second.rows[0]!.ticks, 2);
    assert.isTrue(second.rows[0]!.wouldSend);
    // The condition cleared for a tick: the key starts again.
    ledger.update([], context(3));
    assert.strictEqual(ledger.update([report], context(4)).rows[0]!.ticks, 1);
    // Ticks 5 and 6 judged nothing (the setting was off, or they failed): not two in a row.
    assert.strictEqual(ledger.update([report], context(7)).rows[0]!.ticks, 1);
    // A restart is a new ledger: every key starts at one tick, so nothing is sent twice.
    assert.isFalse(makeDryLedger().update([report], context(8)).rows[0]!.wouldSend);
  });

  it("holds a report while the thread to wake is running: its turn's end reads its results", () => {
    const ledger = makeDryLedger();
    ledger.update([report], context(1));
    const row = ledger.update([report], context(2, { running: new Set(["p"]) })).rows[0]!;
    assert.isFalse(row.wouldSend);
    assert.include(row.held ?? "", "p is running");
    const unread = ledger.update([report], context(3, { unreadThreads: new Set(["p"]) })).rows[0]!;
    assert.isFalse(unread.wouldSend);
    assert.include(unread.held ?? "", "p could not be read");
  });

  it("shows a reader only its own rows, and marks an old file stale", () => {
    const run = makeDryLedger().update([report, orphan], context(1));
    assert.deepStrictEqual(
      rowsFor(run, { threadId: "gone" }).rows.map((row) => row.key),
      [orphan.key],
    );
    assert.deepStrictEqual(
      rowsFor(run, { projectId: "proj" }).rows.map((row) => row.key),
      [report.key],
    );
    const text = JSON.stringify(run);
    assert.isUndefined(parseDryRun(text, 60_000 + 60_000, 60_000)!.stale);
    assert.isTrue(parseDryRun(text, 60_000 * 10, 60_000)!.stale);
    assert.isUndefined(parseDryRun("{broken", 0, 60_000));
  });
});
