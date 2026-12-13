// Fork (notice digest, shadow): which notices wait for a digest, how one digest groups, closes and
// rides along, and that its counts survive a role pass, a restart and repeated events.
import { assert, it } from "@effect/vitest";
import * as Schema from "effect/Schema";

import { LOST_MESSAGE } from "../remoteTaskMachineLost.ts";

import {
  classify,
  compare,
  DIGEST_WINDOW_MS,
  type DigestInput,
  DigestState,
  type DigestState as State,
  emptyState,
  step,
  type ThreadPlace,
} from "./noticeDigest.ts";

const T0 = Date.UTC(2026, 11, 13, 9);
const MIN = 60_000;

const orch: ThreadPlace = { threadId: "orch-a", projectId: "p", holdsRole: true };
const orchB: ThreadPlace = { threadId: "orch-b", projectId: "p", holdsRole: true };
const formerOrch: ThreadPlace = { ...orch, holdsRole: false };

type Message = Extract<DigestInput, { type: "notice" }>["message"];

const watch = (id: string, number: number, headSha: string | null, extra = {}): Message =>
  ({
    id,
    notification: {
      source: {
        kind: "monitor",
        pullRequest: { host: "github.com", repository: "o/r", number, headSha, ...extra },
      },
      outcome: "updated",
      summary: "checks",
    },
  }) as unknown as Message;

const recovery = (id: string): Message =>
  ({
    id,
    notification: { source: { kind: "system" }, outcome: "updated", summary: "restarted" },
  }) as unknown as Message;

const completion = (id: string, taskIds: Array<string>): Message =>
  ({
    id,
    delegatedCompletion: { parentRunId: "r0", generation: 1, taskIds },
  }) as unknown as Message;

const notice = (at: number, message: Message, place = orch): DigestInput => ({
  type: "notice",
  at,
  place,
  message,
});

const run = (
  at: number,
  runId: string,
  userMessageId: string,
  place = orch,
  options: { started?: boolean; continuation?: boolean } = {},
): DigestInput => ({
  type: "run",
  at,
  place,
  runId,
  userMessageId,
  started: options.started ?? true,
  continuation: options.continuation ?? false,
});

const child = (at: number, taskId: string, ended: boolean): DigestInput => ({
  type: "child",
  at,
  parentThreadId: orch.threadId,
  taskId,
  ended,
});

const feed = (inputs: ReadonlyArray<DigestInput>, from: State = emptyState(T0)) =>
  inputs.reduce(step, from);

it("sorts notices: answers, failures, ends and own work now; watch, child and recovery wait", () => {
  const sort = (message: Parameters<typeof classify>[0], siblings = 0) =>
    classify(message, "t", siblings)?.reason ?? null;
  const note = (kind: string, outcome = "updated", source = {}) =>
    ({ notification: { source: { kind, ...source }, outcome, summary: "s" } }) as Message;
  assert.deepStrictEqual(
    {
      person: sort({} as Message),
      question: sort(note("delegated_task", "updated", { taskIds: ["x"] })),
      machineLost: sort({
        ...note("delegated_task", "updated", { taskIds: ["x"] }),
        id: `${LOST_MESSAGE}x:1`,
      } as Message),
      failed: sort(note("monitor", "failed")),
      cancelled: sort(note("subagent", "cancelled")),
      unknown: sort(note("system", "unknown")),
      watchEnded: sort(watch("w", 1, "h", { watchEnded: true })),
      lastChild: sort(completion("c", ["x"])),
      backgroundCommand: sort(note("command", "completed")),
      watch: sort(watch("w", 1, "h")),
      childWithSiblings: sort(completion("c", ["x"]), 1),
      recovery: sort(recovery("s")),
    },
    {
      person: null,
      question: "input",
      machineLost: "blocker",
      failed: "blocker",
      cancelled: "blocker",
      unknown: "blocker",
      watchEnded: "dependant",
      lastChild: "dependant",
      backgroundCommand: "own-work",
      watch: "watch",
      childWithSiblings: "child",
      recovery: "recovery",
    },
  );
});

it("groups a digest by task and revision: the same one collapses, a newer one supersedes", () => {
  const state = feed([
    notice(T0, watch("w1", 7, "aaa")),
    notice(T0 + MIN, watch("w2", 7, "aaa")),
    notice(T0 + 2 * MIN, watch("w3", 8, "ccc")),
    notice(T0 + 3 * MIN, watch("w4", 7, "bbb")),
  ]);
  const open = state.receivers["orchestrator:p"]!;
  assert.deepStrictEqual(
    open.entries.map((entry) => [entry.messageId, entry.group.task, entry.group.revision]),
    [
      ["w3", "pr:github.com/o/r#8", "ccc"],
      ["w4", "pr:github.com/o/r#7", "bbb"],
    ],
  );
  assert.strictEqual(open.openedAt, T0, "the digest keeps the age of its first notice");
  assert.deepStrictEqual([state.totals.collapsed, state.totals.superseded], [1, 1]);
  assert.strictEqual(state.seen.w1!.dropped, "collapsed");
});

it("a digest open for the window closes as one wake at its deadline, not at the next event", () => {
  const state = feed([
    notice(T0, watch("w1", 7, "a")),
    run(T0 + 1, "run-w1", "w1"), // T3 today wakes the thread for it
    notice(T0 + 4 * MIN, recovery("s1")),
    run(T0 + 4 * MIN + 1, "run-s1", "s1"),
    { type: "tick", at: T0 + 25 * MIN },
  ]);
  assert.deepStrictEqual(state.receivers, {});
  assert.strictEqual(state.seen.w1!.ackedAt, T0 + DIGEST_WINDOW_MS);
  assert.deepStrictEqual(
    [state.totals.flushes, state.totals.maxAddedDelayMs, state.totals.addedDelayMs],
    [1, DIGEST_WINDOW_MS, DIGEST_WINDOW_MS + 6 * MIN],
  );
  assert.deepStrictEqual(compare(state), {
    today: 2,
    digest: 1,
    saved: 1,
    pendingReceivers: 0,
    oldestPendingAt: null,
  });
});

it("a digest rides along with a wake that comes anyway, never with a routine notice's own run", () => {
  const held = feed([
    notice(T0, watch("w1", 7, "a")),
    run(T0 + 1, "run-w1", "w1"),
    run(T0 + 2, "run-w1", "w1"), // the same run again
  ]);
  assert.strictEqual(held.receivers["orchestrator:p"]!.entries.length, 1);
  const person = feed([run(T0 + 3 * MIN, "run-person", "message-from-person")], held);
  assert.deepStrictEqual(person.receivers, {});
  assert.deepStrictEqual([person.totals.rodeAlong, person.totals.flushes], [1, 0]);
  assert.strictEqual(person.seen.w1!.ackedAt, T0 + 3 * MIN);
  const failure = feed(
    [
      notice(T0 + MIN, {
        id: "f1",
        notification: { source: { kind: "monitor" }, outcome: "failed", summary: "red" },
      } as unknown as Message),
    ],
    held,
  );
  assert.deepStrictEqual(failure.receivers, {}, "an immediate notice carries the digest");
  assert.strictEqual(compare(failure).digest, 0, "no run for the failure yet");
});

it("a child's end waits while its siblings run; the last one advances its dependants at once", () => {
  const state = feed([
    child(T0, "t1", false),
    child(T0, "t2", false),
    child(T0 + MIN, "t1", true),
    notice(T0 + MIN, completion("c1", ["t1"])),
    child(T0 + 2 * MIN, "t2", true),
    notice(T0 + 2 * MIN, completion("c2", ["t2"])),
  ]);
  assert.deepStrictEqual(
    [state.seen.c1!.lane, state.seen.c1!.reason, state.seen.c2!.lane, state.seen.c2!.reason],
    ["routine", "child", "immediate", "dependant"],
  );
  assert.strictEqual(state.seen.c1!.ackedAt, T0 + 2 * MIN, "the first end rides with the last");
  assert.deepStrictEqual(state.openChildren, {});
});

it("pending notices and their age follow the orchestrator role to its new thread", () => {
  const before = feed([notice(T0, watch("w1", 7, "a")), notice(T0 + 2 * MIN, recovery("s1"))]);
  // The role passed to orch-b: the old thread's runs no longer read the role's notices.
  const afterOld = feed([run(T0 + 3 * MIN, "run-old", "m-old", formerOrch)], before);
  assert.strictEqual(compare(afterOld).oldestPendingAt, T0);
  assert.strictEqual(afterOld.totals.rodeAlong, 0);
  const afterNew = feed([run(T0 + 4 * MIN, "run-new", "m-new", orchB)], afterOld);
  assert.deepStrictEqual(afterNew.receivers, {});
  assert.deepStrictEqual(
    [afterNew.seen.w1!.ackedAt, afterNew.seen.s1!.ackedAt],
    [T0 + 4 * MIN, T0 + 4 * MIN],
  );
});

it("a recovery notice whose run resumes the thread's own turn counts as immediate", () => {
  const state = feed([
    notice(T0, recovery("s1")),
    run(T0 + 1, "run-s1", "s1", orch, { continuation: true }),
  ]);
  assert.deepStrictEqual(state.receivers, {});
  assert.deepStrictEqual(
    [state.seen.s1!.lane, state.seen.s1!.reason, state.totals.actualWakes],
    ["immediate", "own-work", { immediate: 1, routine: 0 }],
  );
  assert.deepStrictEqual(state.totals.byReason, { recovery: 0, "own-work": 1 });
});

it("notices and runs seen long ago leave the state, so its file stays small", () => {
  const state = feed([
    notice(T0, watch("w1", 7, "a")),
    run(T0 + 1, "run-w1", "w1"),
    { type: "tick", at: T0 + 3 * 24 * 60 * MIN },
  ]);
  assert.deepStrictEqual([Object.keys(state.seen), Object.keys(state.runs)], [["w1"], []]);
  const later = feed([{ type: "tick", at: T0 + 8 * 24 * 60 * MIN }], state);
  assert.deepStrictEqual(later.seen, {});
  assert.strictEqual(later.totals.notices.routine, 1, "the counts stay");
});

it("a restart between any two events and every event seen twice give the same counts", () => {
  const script: ReadonlyArray<DigestInput> = [
    child(T0, "t1", false),
    child(T0, "t2", false),
    notice(T0 + MIN, watch("w1", 7, "a")),
    run(T0 + MIN + 1, "run-w1", "w1", orch, { started: false }),
    run(T0 + MIN + 2, "run-w1", "w1"),
    child(T0 + 2 * MIN, "t1", true),
    notice(T0 + 2 * MIN, completion("c1", ["t1"])),
    run(T0 + 2 * MIN + 1, "run-c1", "c1"),
    notice(T0 + 3 * MIN, watch("w2", 7, "b")),
    run(T0 + 5 * MIN, "run-person", "m-person"),
    notice(T0 + 6 * MIN, recovery("s1")),
    run(T0 + 6 * MIN + 1, "run-s1", "s1"),
    { type: "tick", at: T0 + 20 * MIN },
    child(T0 + 21 * MIN, "t2", true),
    notice(T0 + 21 * MIN, completion("c2", ["t2"])),
    run(T0 + 21 * MIN + 1, "run-c2", "c2"),
  ];
  const straight = feed(script);
  const codec = Schema.fromJsonString(DigestState);
  const reload = (state: State) => Schema.decodeSync(codec)(Schema.encodeSync(codec)(state));
  const interrupted = script.reduce(
    (state, input) => reload(step(step(state, input), input)),
    emptyState(T0),
  );
  assert.deepStrictEqual(
    { ...interrupted, totals: { ...interrupted.totals, repeats: 0 } },
    { ...straight, totals: { ...straight.totals, repeats: 0 } },
  );
  assert.strictEqual(interrupted.totals.repeats, 5, "each notice seen again counts once");
  assert.deepStrictEqual(compare(straight), {
    today: 4,
    digest: 2,
    saved: 2,
    pendingReceivers: 0,
    oldestPendingAt: null,
  });
});
