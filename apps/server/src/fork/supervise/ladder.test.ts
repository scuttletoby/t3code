/**
 * Fork (supervisor step 5): the reaction ladder. The state question: the same key twice is told
 * once, a told thread that is gone or had its turn sends the key one level up, a key the judge no
 * longer gives is handled, and only a tick that read every source can say so.
 */
import type { ForkSupervisorRow } from "@t3tools/contracts";
import { assert, describe, it } from "@effect/vitest";

import {
  afterSend,
  KEEP_SETTLED_MS,
  type LadderTick,
  type LedgerEntry,
  messageIds,
  stepLadder,
  type ThreadNow,
} from "./ladder.ts";

const row = (extra: Partial<ForkSupervisorRow> = {}): ForkSupervisorRow => ({
  kind: "report_undelivered",
  subject: "thread:c",
  notify: "p",
  evidence: "Run c-r1 completed with a stored final message; p holds no receipt of it.",
  key: "report_undelivered:thread:c:t@c-r1",
  ticks: 2,
  wouldSend: true,
  threads: ["c", "p"],
  projects: ["proj"],
  ...extra,
});

const live = (run: string | null, running = false): ThreadNow => ({
  kind: "live",
  run: run === null ? null : { id: run, running },
  stuck: false,
});

const tick = (extra: Partial<LadderTick> = {}): LadderTick => ({
  now: 1_000,
  rows: [row()],
  complete: true,
  thread: () => live("p-r1"),
  above: (id) => (id === "p" ? "top" : null),
  openSteps: new Set(),
  ...extra,
});

type Shape = ReadonlyArray<Pick<LedgerEntry, "level" | "state" | "told">>;
const shape = (entries: ReadonlyArray<LedgerEntry>): Shape =>
  entries.map(({ level, state, told }) => ({ level, state, told }));

/** Told at level 1 to p, whose newest run was p-r1 then. */
const sent = (): ReadonlyArray<LedgerEntry> =>
  stepLadder([], tick()).map((entry) =>
    afterSend(entry, { type: "delivered", seenRun: "p-r1" }, 1_000),
  );

describe("supervisor ladder", () => {
  it("tells a key once: to the thread to wake, after its two ticks, never again", () => {
    assert.deepStrictEqual(stepLadder([], tick({ rows: [row({ wouldSend: false })] })), []);
    assert.deepStrictEqual(shape(stepLadder([], tick())), [
      { level: 1, state: "sending", told: ["p"] },
    ]);
    // The same key on later ticks, a restart's too (the ledger is the file): nothing new to send.
    assert.deepStrictEqual(shape(stepLadder(sent(), tick())), [
      { level: 1, state: "sent", told: ["p"] },
    ]);
    // A send that recorded nothing is tried again with the same ids.
    const later = stepLadder([], tick()).map((entry) => afterSend(entry, { type: "later" }, 2));
    assert.deepStrictEqual(shape(stepLadder(later, tick())), shape(stepLadder([], tick())));
    assert.strictEqual(messageIds(row().key, 1).messageId, messageIds(row().key, 1).messageId);
    assert.notStrictEqual(messageIds(row().key, 1).messageId, messageIds(row().key, 2).messageId);
  });

  it("goes one level up when the told thread's turn ended, it is gone, stuck or refused it", () => {
    // Still in the run it had, or reading it now: it stays.
    assert.deepStrictEqual(shape(stepLadder(sent(), tick({ thread: () => live("p-r2", true) }))), [
      { level: 1, state: "sent", told: ["p"] },
    ]);
    const up: Shape = [{ level: 2, state: "sending", told: ["p", "top"] }];
    assert.deepStrictEqual(shape(stepLadder(sent(), tick({ thread: () => live("p-r2") }))), up);
    assert.deepStrictEqual(
      shape(stepLadder(sent(), tick({ thread: () => ({ kind: "gone" }) }))),
      up,
    );
    assert.deepStrictEqual(
      shape(stepLadder(sent(), tick({ thread: () => ({ kind: "live", run: null, stuck: true }) }))),
      up,
    );
    const refused = stepLadder([], tick()).map((entry) =>
      afterSend(entry, { type: "refused" }, 1_000),
    );
    assert.deepStrictEqual(shape(stepLadder(refused, tick())), up);
    // Not read on this tick: nothing is claimed.
    assert.deepStrictEqual(
      shape(stepLadder(sent(), tick({ thread: () => ({ kind: "unread" }) }))),
      [{ level: 1, state: "sent", told: ["p"] }],
    );
    // No thread above, or the one above was told already: the owner.
    assert.deepStrictEqual(
      shape(stepLadder(sent(), tick({ thread: () => live("p-r2"), above: () => null }))),
      [{ level: 3, state: "listing", told: ["p"] }],
    );
    assert.deepStrictEqual(
      shape(stepLadder(sent(), tick({ thread: () => live("p-r2"), above: () => "p" }))),
      [{ level: 3, state: "listing", told: ["p"] }],
    );
  });

  it("starts above the thread a row names when it has nobody to wake", () => {
    const orphan = row({
      kind: "wait_orphaned",
      subject: "wait:w1",
      key: "wait_orphaned:wait:w1:p@s1",
      threads: ["p"],
    });
    const { notify: _notify, ...noNotify } = orphan;
    assert.deepStrictEqual(shape(stepLadder([], tick({ rows: [noNotify] }))), [
      { level: 2, state: "sending", told: ["top"] },
    ]);
    assert.deepStrictEqual(shape(stepLadder([], tick({ rows: [{ ...noNotify, threads: [] }] }))), [
      { level: 3, state: "listing", told: [] },
    ]);
  });

  it("is handled once the judge no longer gives the key on a tick that read every source", () => {
    assert.deepStrictEqual(shape(stepLadder(sent(), tick({ rows: [], complete: false }))), [
      { level: 1, state: "sent", told: ["p"] },
    ]);
    const cleared = stepLadder(sent(), tick({ rows: [], now: 5_000 }));
    assert.deepStrictEqual(shape(cleared), [{ level: 1, state: "cleared", told: ["p"] }]);
    // The same key again (the condition came back in the same episode): not told again.
    assert.deepStrictEqual(shape(stepLadder(cleared, tick({ now: 6_000 }))), shape(cleared));
    assert.deepStrictEqual(stepLadder(cleared, tick({ now: 5_000 + KEEP_SETTLED_MS })), []);
    // A person marked the step done: settled, also while the key is still given.
    const listed: LedgerEntry = {
      ...stepLadder([], tick({ above: () => null, rows: [row({ threads: [] })] }))[0]!,
      level: 3,
      state: "listed",
      step: "step_1",
    };
    assert.deepStrictEqual(shape(stepLadder([listed], tick({ openSteps: null }))), shape([listed]));
    assert.deepStrictEqual(shape(stepLadder([listed], tick({ openSteps: new Set(["step_1"]) }))), [
      { level: 3, state: "listed", told: ["p"] },
    ]);
    assert.deepStrictEqual(shape(stepLadder([listed], tick())), [
      { level: 3, state: "done", told: ["p"] },
    ]);
  });
});
