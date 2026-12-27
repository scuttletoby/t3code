import { describe, expect, it } from "@effect/vitest";
import { RunId, ThreadId } from "@t3tools/contracts/baseSchemas";

import {
  isKeepWarmMessage,
  KEEP_WARM_LEAD_MS,
  keepWarmIds,
  keepWarmStep,
} from "./cacheKeepWarm.ts";

const END = 10 * 3_600_000;
const due = {
  maxPings: 8,
  pingsInARow: 0,
  delegatedChild: true,
  openWaits: true,
  compactsBeforeExpiry: false,
  window: { endMs: END },
  nowMs: END - KEEP_WARM_LEAD_MS,
};

describe("cache keep-warm", () => {
  it("sends one turn just before a waiting child's cache expires, sleeps until then, and stops in time", () => {
    expect(keepWarmStep(due)).toEqual({ type: "send" });
    expect(keepWarmStep({ ...due, nowMs: END - 3_600_000 })).toEqual({
      type: "sleep",
      untilMs: END - KEEP_WARM_LEAD_MS,
    });
    // Woken too late to resume while warm (a long sleep, a busy machine): no turn.
    expect(keepWarmStep({ ...due, nowMs: END - 30_000 }).type).toBe("skip");
  });

  it("never sends without an open wait, a delegated child, a warm window, or past the cap", () => {
    for (const change of [
      { maxPings: 0 },
      { openWaits: false },
      { delegatedChild: false },
      { window: null },
      { compactsBeforeExpiry: true },
      { pingsInARow: 8 },
    ]) {
      expect(keepWarmStep({ ...due, ...change }).type, JSON.stringify(change)).toBe("skip");
    }
    expect(keepWarmStep({ ...due, pingsInARow: 7 })).toEqual({ type: "send" });
  });

  it("names one turn per completed run, and knows its own turns by message id", () => {
    const ids = keepWarmIds(ThreadId.make("t1"), RunId.make("r1"));
    expect(ids).toEqual(keepWarmIds(ThreadId.make("t1"), RunId.make("r1")));
    expect(isKeepWarmMessage(ids.messageId)).toBe(true);
    expect(isKeepWarmMessage("message:wait:w_1")).toBe(false);
  });
});
