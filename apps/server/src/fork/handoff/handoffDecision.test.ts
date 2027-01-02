// Fork: one case per line of the handoff design's "when" rules and its state table: what happens
// when the decision runs again, stops half-way, or meets existing, old or empty state.
import { describe, expect, it } from "vite-plus/test";

import {
  HANDOFF_IDLE_LEAD_MS,
  HANDOFF_WRAP_UP_READ_BYTES,
  type HandoffBlocker,
  type HandoffFacts,
  handoffAtTurnEnd,
  handoffDecision,
  handoffFullLine,
  handoffHardLine,
  handoffSizeGuard,
  startsSessionBackgroundWork,
} from "./handoffDecision.ts";

const NOW = 1_000_000_000;
const MINUTE = 60_000;
const run = { id: "run-9", kind: "turn", state: "completed" } as const;
const IDS = { commandId: "server:handoff:thread-1:run-9", messageId: "handoff:thread-1:run-9" };

/** A quiet `handoff` thread whose last run just completed at 160K, with the cache 5 minutes warm. */
const facts = (over: Partial<HandoffFacts> = {}): HandoffFacts => ({
  trigger: "turn-end",
  runId: "run-9",
  threadId: "thread-1",
  mode: "handoff",
  source: "agent",
  sizeTokens: 150_000,
  idleTokens: 75_000,
  threadAvailable: true,
  lastRun: run,
  usedTokens: 160_000,
  cacheExpiresAtMs: NOW + 5 * MINUTE,
  nowMs: NOW,
  blockers: [],
  ...over,
});
/** At the idle size, below the backstop. */
const idle = (over: Partial<HandoffFacts> = {}) => facts({ usedTokens: 80_000, ...over });

describe("handoffDecision: when", () => {
  it("hands off at the size backstop when a turn ends quiet", () => {
    expect(handoffDecision(facts())).toEqual({ kind: "handoff", reason: "size", ...IDS });
    expect(handoffDecision(facts({ usedTokens: 150_000 }))).toMatchObject({ reason: "size" });
    // A fresh session is due once it grew the minimum past its own start (130K + 30K).
    expect(handoffDecision(facts({ startTokens: 130_000 }))).toMatchObject({ reason: "size" });
    // A non-finite start size counts as missing and falls back to the plain thresholds.
    expect(handoffDecision(facts({ usedTokens: 150_000, startTokens: Number.NaN }))).toMatchObject({
      reason: "size",
    });
    // A handoff run that did real work (grew at least 30K past its own start) can hand off again.
    expect(
      handoffDecision(
        facts({
          lastRun: { ...run, kind: "handoff" },
          startTokens: 54_000,
          usedTokens: 160_000,
        }),
      ),
    ).toEqual({ kind: "handoff", reason: "size", ...IDS });
    expect(
      handoffDecision(
        facts({
          lastRun: { ...run, kind: "handoff" },
          startTokens: 130_000,
          usedTokens: 160_000,
        }),
      ),
    ).toEqual({ kind: "handoff", reason: "size", ...IDS });
    // Before 30K growth past its own start, a handoff run still skips as last-run-handoff.
    expect(
      handoffDecision(
        facts({
          lastRun: { ...run, kind: "handoff" },
          startTokens: 130_000,
          usedTokens: 159_999,
        }),
      ),
    ).toEqual({ kind: "skip", reason: "last-run-handoff" });
    expect(
      handoffDecision(
        idle({
          lastRun: { ...run, kind: "handoff" },
          startTokens: 54_000,
          usedTokens: 84_000,
          accountDue: true,
        }),
      ),
    ).toEqual({ kind: "handoff", reason: "account", ...IDS });
    // A write turn still always skips in handoffDecision even when grown.
    expect(
      handoffDecision(
        facts({
          lastRun: { ...run, kind: "handoff-write" },
          startTokens: 54_000,
          usedTokens: 160_000,
        }),
      ),
    ).toEqual({ kind: "skip", reason: "last-run-handoff" });
    const timer = idle({ trigger: "idle-timer", cacheExpiresAtMs: NOW + 3 * MINUTE });
    expect(handoffDecision({ ...timer, startTokens: 50_000 })).toMatchObject({ reason: "idle" });
    expect(handoffDecision({ ...timer, startTokens: Number.NaN })).toMatchObject({
      reason: "idle",
    });
  });

  it.each<[string, HandoffBlocker]>([
    ["a queued or active run", { kind: "run-active" }],
    ["a pending approval or question", { kind: "request-pending" }],
    ["a fork or merge-back being applied", { kind: "fork-or-merge" }],
    ["an active goal", { kind: "goal-active" }],
  ])("waits at the backstop on %s, naming it for the chip", (_name, blocker) => {
    expect(handoffDecision(facts({ blockers: [blocker] }))).toEqual({
      kind: "wait",
      blockers: [blocker],
    });
    // The next turn end checks again; once quiet it hands off.
    expect(
      handoffDecision(facts({ runId: "run-10", lastRun: { ...run, id: "run-10" } })),
    ).toMatchObject({ kind: "handoff", commandId: "server:handoff:thread-1:run-10" });
  });

  it("is not blocked by running T3 children (they report into the new session)", () => {
    // The caller lists no blocker for a running delegated child.
    expect(handoffDecision(facts({ blockers: [] }))).toMatchObject({ kind: "handoff" });
  });

  it("sets the idle timer at the idle size, earlier for the agent than for a command", () => {
    const expiry = NOW + 10 * MINUTE;
    expect(handoffDecision(idle({ cacheExpiresAtMs: expiry }))).toEqual({
      kind: "sleep",
      untilMs: expiry - 4 * MINUTE,
    });
    expect(handoffDecision(idle({ cacheExpiresAtMs: expiry, source: "command" }))).toEqual({
      kind: "sleep",
      untilMs: expiry - 2 * MINUTE,
    });
    expect(HANDOFF_IDLE_LEAD_MS).toEqual({
      none: 4 * MINUTE,
      agent: 4 * MINUTE,
      command: 2 * MINUTE,
    });
  });

  it("counts exactly the idle size as idle (at 75,000 or more), one token less as too small", () => {
    const expiry = NOW + 10 * MINUTE;
    expect(handoffDecision(idle({ usedTokens: 75_000, cacheExpiresAtMs: expiry }))).toEqual({
      kind: "sleep",
      untilMs: expiry - 4 * MINUTE,
    });
    expect(handoffDecision(idle({ usedTokens: 74_999, cacheExpiresAtMs: expiry }))).toEqual({
      kind: "skip",
      reason: "too-small",
    });
  });

  it("lets only a turn end use the backstop: the idle timer waits for its window at any size", () => {
    const early = { cacheExpiresAtMs: NOW + 10 * MINUTE };
    expect(handoffDecision(facts({ trigger: "idle-timer", ...early }))).toEqual({
      kind: "sleep",
      untilMs: NOW + 6 * MINUTE,
    });
  });

  it("hands off when the idle timer fires inside the window, the thread quiet", () => {
    const timer = idle({ trigger: "idle-timer", cacheExpiresAtMs: NOW + 3 * MINUTE });
    expect(handoffDecision(timer)).toEqual({ kind: "handoff", reason: "idle", ...IDS });
    // A turn that ends already inside the window does not wait for a timer.
    expect(handoffDecision({ ...timer, trigger: "turn-end" })).toMatchObject({ reason: "idle" });
  });

  it("hands off when asked, at any size from 20K, also without a size reading", () => {
    const asked = (over: Partial<HandoffFacts>) =>
      handoffDecision(facts({ trigger: "asked", ...over }));
    expect(asked({ usedTokens: 20_000 })).toEqual({ kind: "handoff", reason: "asked", ...IDS });
    expect(asked({ usedTokens: undefined })).toMatchObject({ reason: "asked" });
    expect(asked({ usedTokens: 19_999 })).toEqual({ kind: "skip", reason: "too-small" });
    expect(asked({ usedTokens: 80_000, startTokens: 75_000 })).toMatchObject({ reason: "asked" });
    expect(asked({ blockers: [{ kind: "run-active" }] })).toMatchObject({ kind: "wait" });
    // A person may hand off after a failed run; T3 never does unasked.
    expect(asked({ lastRun: { ...run, state: "failed" } })).toMatchObject({ kind: "handoff" });
  });
});

// Issue 877: a role thread is seldom quiet, so a held size handoff grew until Claude compacted it.
describe("handoffDecision: what a size handoff goes past", () => {
  const background: HandoffBlocker = { kind: "background-work", detail: "command X" };
  const landing: HandoffBlocker = { kind: "child-result-waiting" };
  // Claude compacts at 167K; the 12K margin puts the hard line at 155K.
  const line = { compactAtTokens: 167_000, refuseMarginTokens: 12_000 };

  it("goes past a child result still landing, and names it", () => {
    expect(handoffDecision(facts({ ...line, blockers: [landing] }))).toEqual({
      kind: "handoff",
      reason: "size",
      ...IDS,
      passed: [landing],
    });
  });

  it("waits on the session's background work from the backstop only until its limit", () => {
    const at = (over: Partial<HandoffFacts>) =>
      handoffDecision(facts({ ...line, blockers: [background], ...over }));
    const untilMs = NOW + MINUTE;
    const over = { backgroundUntilMs: NOW };
    // Below the hard line too: an orchestrator always has background work, so a wait without end
    // left Claude's compaction to act first.
    for (const usedTokens of [150_000, 155_000]) {
      expect(at({ usedTokens, backgroundUntilMs: untilMs })).toEqual({
        kind: "wait",
        blockers: [background],
        untilMs,
      });
      expect(at({ usedTokens, ...over })).toEqual({
        kind: "handoff",
        reason: "size",
        ...IDS,
        passed: [background],
      });
    }
    // No limit known (no task to time): it waits for the work as before.
    expect(at({ usedTokens: 150_000 })).toEqual({ kind: "wait", blockers: [background] });
    // No compact point known, or a 0 margin (no hard line): the same.
    for (const none of [{ compactAtTokens: undefined }, { refuseMarginTokens: 0 }]) {
      expect(at({ ...none, backgroundUntilMs: untilMs })).toMatchObject({ kind: "wait", untilMs });
      expect(at({ ...none, ...over })).toMatchObject({ kind: "handoff", passed: [background] });
    }
  });

  it("still waits on a run, a request, a fork or merge and a goal, past the hard line too", () => {
    const run: HandoffBlocker = { kind: "run-active" };
    expect(
      handoffDecision(
        facts({
          ...line,
          usedTokens: 166_000,
          blockers: [run, landing, background],
          backgroundUntilMs: NOW,
        }),
      ),
    ).toEqual({ kind: "wait", blockers: [run] });
  });

  it("goes past nothing at the idle trigger or when a person asks", () => {
    const quietTimer = idle({ trigger: "idle-timer", cacheExpiresAtMs: NOW + 3 * MINUTE });
    expect(handoffDecision({ ...quietTimer, blockers: [landing] })).toEqual({
      kind: "skip",
      reason: "busy",
    });
    expect(handoffDecision(facts({ trigger: "asked", blockers: [landing] }))).toEqual({
      kind: "wait",
      blockers: [landing],
    });
  });
});

describe("handoffSizeGuard: a tool call in a turn past the size backstop", () => {
  const hardLine = handoffHardLine(167_000, 12_000);

  it("puts the hard line the margin under the compact point; none without both", () => {
    expect(hardLine).toBe(155_000);
    expect(handoffHardLine(undefined, 12_000)).toBeUndefined();
    expect(handoffHardLine(167_000, 0)).toBeUndefined();
    // Settings and policies from before the field hold no margin: the default applies.
    expect(handoffHardLine(167_000, undefined)).toBe(155_000);
    expect(handoffHardLine(Number.NaN, 12_000)).toBeUndefined();
  });

  it("notes every call below the hard line, saying where refusal starts", () => {
    expect(handoffSizeGuard({ usedTokens: 151_400, hardLine, tool: { name: "Bash" } })).toEqual({
      kind: "note",
      text: "Context 151K: finish this step, save your work state to your state file and end the turn with a normal short reply; T3 starts the handoff at the turn end and asks for the handoff notes itself. From 155K tool calls are refused except Write and Edit of your state file.",
    });
    // No hard line: the note only, never a refusal.
    expect(
      handoffSizeGuard({ usedTokens: 190_000, hardLine: undefined, tool: { name: "Bash" } }),
    ).toMatchObject({ kind: "note" });
  });

  it("past the hard line refuses all but writing the agent's own state", () => {
    const at = (name: string, readBytes?: number) =>
      handoffSizeGuard({ usedTokens: 155_000, hardLine, tool: { name, readBytes } }).kind;
    expect(at("Bash")).toBe("refuse");
    expect(at("mcp__t3-code__delegate_task")).toBe("refuse");
    expect(at("Write")).toBe("note");
    expect(at("Edit")).toBe("note");
    // A small read (Edit needs the file read first) runs; a big or unsized one does not.
    expect(at("Read", HANDOFF_WRAP_UP_READ_BYTES)).toBe("note");
    expect(at("Read", HANDOFF_WRAP_UP_READ_BYTES + 1)).toBe("refuse");
    expect(at("Read")).toBe("refuse");
  });

  it("refuses starting background work from the backstop: the handoff waits for it", () => {
    const starts = (name: string, input: unknown) => startsSessionBackgroundWork(name, input);
    expect(starts("Agent", { prompt: "x" })).toBe(true);
    expect(starts("Agent", { prompt: "x", run_in_background: false })).toBe(false);
    expect(starts("Monitor", {})).toBe(true);
    expect(starts("Agent", { run_in_background: false, isolation: "remote" })).toBe(true);
    // A running agent may wait for its lead's reply.
    expect(starts("SendMessage", { to: "a" })).toBe(false);
    expect(starts("Bash", { command: "x", run_in_background: true })).toBe(true);
    expect(starts("Bash", { command: "x" })).toBe(false);
    expect(starts("mcp__t3-code__delegate_task", {})).toBe(false);
    const guard = handoffSizeGuard({
      usedTokens: 151_400,
      hardLine,
      tool: { name: "Agent", startsBackground: true },
    });
    expect(guard.kind).toBe("refuse");
    expect(guard.text).toContain("delegate_task");
  });
});

describe("handoffDecision: before the account runs out (the account order)", () => {
  const due = (over: Partial<HandoffFacts> = {}) =>
    handoffDecision(idle({ accountDue: true, cacheExpiresAtMs: undefined, ...over }));

  it("hands off at a turn end below the backstop when the order moves the new session", () => {
    expect(due()).toEqual({ kind: "handoff", reason: "account", ...IDS });
    // Without it the same facts skip (no cache expiry known): the account fact alone decides.
    expect(due({ accountDue: false })).toEqual({ kind: "skip", reason: "cache-expiry-unknown" });
    expect(due({ accountDue: undefined })).toEqual({
      kind: "skip",
      reason: "cache-expiry-unknown",
    });
    // Over the backstop it is a size handoff, as before.
    expect(due({ usedTokens: 160_000 })).toMatchObject({ reason: "size" });
    // Before 30K growth past its start, an account move still runs (even above the raw backstop).
    expect(due({ startTokens: 75_000 })).toMatchObject({ reason: "account" });
    expect(due({ usedTokens: 160_000, startTokens: 140_000 })).toMatchObject({ reason: "account" });
  });

  it("waits on a busy thread, and keeps every never rule", () => {
    expect(due({ blockers: [{ kind: "run-active" }] })).toEqual({
      kind: "wait",
      blockers: [{ kind: "run-active" }],
    });
    expect(due({ usedTokens: 19_999 })).toEqual({ kind: "skip", reason: "too-small" });
    expect(due({ usedTokens: undefined })).toEqual({ kind: "skip", reason: "no-size" });
    // A run that failed for another reason is still not handed off unasked.
    expect(due({ lastRun: { ...run, state: "failed" } })).toEqual({
      kind: "skip",
      reason: "last-run-not-completed",
    });
    expect(due({ lastRun: { ...run, kind: "handoff" } })).toEqual({
      kind: "skip",
      reason: "last-run-handoff",
    });
    expect(due({ mode: "compact" })).toEqual({ kind: "skip", reason: "mode-not-handoff" });
  });

  it("only a turn end: the idle timer keeps its own window", () => {
    expect(due({ trigger: "idle-timer" })).toEqual({
      kind: "skip",
      reason: "cache-expiry-unknown",
    });
  });
});

describe("handoffAtTurnEnd: the turn end's decision for a turn still running (clean pause)", () => {
  // The facts as at the run's end (`recordsAtRunEnd`): completed, its own activity gone.
  const atEnd = (over: Partial<HandoffFacts> = {}) =>
    handoffAtTurnEnd(idle({ accountDue: true, cacheExpiresAtMs: undefined, ...over }));

  it("hands off as the turn end would once the run completes", () => {
    expect(atEnd()).toEqual({ kind: "handoff", reason: "account", ...IDS });
  });

  it("keeps every rule the turn end skips or waits on", () => {
    expect(atEnd({ usedTokens: 5_000 })).toEqual({ kind: "skip", reason: "too-small" });
    expect(atEnd({ usedTokens: undefined })).toEqual({ kind: "skip", reason: "no-size" });
    expect(atEnd({ accountDue: false })).toMatchObject({ kind: "skip" });
    expect(atEnd({ lastRun: { ...run, kind: "handoff" } })).toEqual({
      kind: "skip",
      reason: "last-run-handoff",
    });
    expect(atEnd({ blockers: [{ kind: "goal-active" }] })).toEqual({
      kind: "wait",
      blockers: [{ kind: "goal-active" }],
    });
    // A queued follow-up is the newer run: its own turn end decides.
    expect(atEnd({ lastRun: { ...run, id: "run-10" } })).toEqual({
      kind: "skip",
      reason: "newer-run",
    });
  });
});

describe("handoffDecision: a run that already failed at the usage limit", () => {
  const failed = { ...run, state: "failed" } as const;
  const stopped = (over: Partial<HandoffFacts> = {}) =>
    handoffDecision(idle({ lastRun: failed, lastRunLimitHit: true, accountDue: true, ...over }));

  it("its turn end hands off when the order has another account with room (reason limit)", () => {
    expect(stopped()).toEqual({ kind: "handoff", reason: "limit", ...IDS });
    // Over the backstop too: the failed run is the reason, not its size.
    expect(stopped({ usedTokens: 160_000 })).toMatchObject({ reason: "limit" });
    // Decided again for the same run (a second event, a restart): the same ids, sent once.
    expect(stopped()).toEqual(stopped());
  });

  it("no account with room, or another failure, or an interrupted run: never unasked", () => {
    expect(stopped({ accountDue: false })).toEqual({
      kind: "skip",
      reason: "last-run-not-completed",
    });
    expect(stopped({ accountDue: undefined })).toEqual({
      kind: "skip",
      reason: "last-run-not-completed",
    });
    expect(stopped({ lastRunLimitHit: false })).toEqual({
      kind: "skip",
      reason: "last-run-not-completed",
    });
    expect(stopped({ lastRun: { ...run, state: "interrupted" } })).toEqual({
      kind: "skip",
      reason: "last-run-not-completed",
    });
  });

  it("keeps the other never rules: a busy thread waits, a small or unsized one stays", () => {
    expect(stopped({ blockers: [{ kind: "request-pending" }] })).toEqual({
      kind: "wait",
      blockers: [{ kind: "request-pending" }],
    });
    expect(stopped({ usedTokens: 19_999 })).toEqual({ kind: "skip", reason: "too-small" });
    expect(stopped({ usedTokens: undefined })).toEqual({ kind: "skip", reason: "no-size" });
    expect(stopped({ lastRun: { ...failed, kind: "handoff" } })).toEqual({
      kind: "skip",
      reason: "last-run-handoff",
    });
    expect(stopped({ runId: "run-8" })).toEqual({ kind: "skip", reason: "newer-run" });
  });

  it("only a turn end: the idle timer never hands off a failed run", () => {
    expect(stopped({ trigger: "idle-timer" })).toEqual({
      kind: "skip",
      reason: "last-run-not-completed",
    });
    // A person's press still hands off as asked.
    expect(stopped({ trigger: "asked" })).toMatchObject({ kind: "handoff", reason: "asked" });
  });
});

describe("handoffDecision: never", () => {
  it.each<[string, Partial<HandoffFacts>, string]>([
    ["mode off", { mode: "off" }, "mode-not-handoff"],
    ["mode compact (a thread's opt-out)", { mode: "compact" }, "mode-not-handoff"],
    ["an archived or deleted thread", { threadAvailable: false }, "thread-unavailable"],
    ["a thread with no runs", { lastRun: undefined }, "no-runs"],
    ["a trigger for an older run", { runId: "run-8" }, "newer-run"],
    ["a run that was a handoff", { lastRun: { ...run, kind: "handoff" } }, "last-run-handoff"],
    ["the agent's write turn", { lastRun: { ...run, kind: "handoff-write" } }, "last-run-handoff"],
    ["a run that was a compaction", { lastRun: { ...run, kind: "compact" } }, "last-run-compact"],
    [
      "a failed run (also a usage limit)",
      { lastRun: { ...run, state: "failed" } },
      "last-run-not-completed",
    ],
    ["an interrupted run", { lastRun: { ...run, state: "interrupted" } }, "last-run-not-completed"],
    ["no size reading", { usedTokens: undefined }, "no-size"],
    ["under the idle size", { usedTokens: 74_999 }, "too-small"],
    // A fresh session that starts near a threshold is not due again until it grew past its start.
    [
      "a fresh session past the backstop, under its start plus the growth",
      { startTokens: 130_001 },
      "too-small",
    ],
    [
      "a fresh session past the idle size, under its start plus the growth",
      { usedTokens: 80_000, startTokens: 54_000 },
      "too-small",
    ],
    ["idle off (0) under the backstop", { usedTokens: 80_000, idleTokens: 0 }, "idle-off"],
    [
      "an unknown cache expiry",
      { usedTokens: 80_000, cacheExpiresAtMs: undefined },
      "cache-expiry-unknown",
    ],
    ["an expired cache", { usedTokens: 80_000, cacheExpiresAtMs: NOW }, "cache-expired"],
    // A reading that is not a number counts as missing, never as a size or a warm cache.
    ["a size that is not a number", { trigger: "idle-timer", usedTokens: Number.NaN }, "no-size"],
    [
      "a cache expiry that is not a number",
      { trigger: "idle-timer", usedTokens: 80_000, cacheExpiresAtMs: Number.NaN },
      "cache-expiry-unknown",
    ],
  ])("skips %s", (_name, over, reason) => {
    expect(handoffDecision(facts(over))).toEqual({ kind: "skip", reason });
  });

  it("drops the idle trigger when the thread is busy by then (no chip)", () => {
    const timer = idle({ trigger: "idle-timer", cacheExpiresAtMs: NOW + MINUTE });
    expect(handoffDecision({ ...timer, blockers: [{ kind: "request-pending" }] })).toEqual({
      kind: "skip",
      reason: "busy",
    });
    // A newer finished run replaced the timer: its own turn end decides.
    expect(handoffDecision({ ...timer, lastRun: { ...run, id: "run-10" } })).toEqual({
      kind: "skip",
      reason: "newer-run",
    });
  });
});

describe("handoffDecision: runs again", () => {
  it("gives the same answer for the same facts", () => {
    for (const input of [facts(), idle(), facts({ blockers: [{ kind: "goal-active" }] })]) {
      expect(handoffDecision(input)).toEqual(handoffDecision(input));
    }
  });

  it("gives every trigger of one run the same ids, so only one handoff can run", () => {
    const window = { usedTokens: 160_000, cacheExpiresAtMs: NOW + MINUTE };
    const ids = (["turn-end", "idle-timer", "asked"] as const).map((trigger) => {
      const decision = handoffDecision(facts({ trigger, ...window }));
      return decision.kind === "handoff" ? [decision.commandId, decision.messageId] : decision;
    });
    expect(ids).toEqual([Object.values(IDS), Object.values(IDS), Object.values(IDS)]);
  });
});

it("the full line: 20K under the compact point, none where a fresh session would not fit", () => {
  expect(handoffFullLine(367_000)).toBe(347_000);
  for (const unknown of [undefined, Number.NaN, 39_999]) {
    expect(handoffFullLine(unknown)).toBeUndefined();
  }
});
