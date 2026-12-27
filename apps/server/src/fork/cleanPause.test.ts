/**
 * Fork: the clean pause, with states from the real pacer and plans from `handoffAccountPlan`.
 * State cases: a replayed ask writes nothing; a held turn holds its later calls, even after its rule
 * becomes `pin`; a stale reading never holds; a hold of an earlier turn does not hold a new one;
 * the thread's state and plan come from one snapshot, for the thread's own account.
 */
import { assert, describe, it } from "@effect/vitest";
import { ThreadId, TurnId } from "@t3tools/contracts/baseSchemas";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProviderUsageWindow } from "@t3tools/contracts/providerUsageLimits";
import { type ServerProvider } from "@t3tools/contracts/server";
import * as DateTime from "effect/DateTime";

import { type AccountState, accountStateOf } from "../usage/accountOrder.ts";
import { DEFAULT_PACING, paceInstance } from "../usage/UsagePacer.ts";
import {
  type CleanPauseHold,
  type CleanPauseInput,
  cleanPauseDecision,
  cleanPauseResumeDue,
  cleanPauseResumeMessage,
} from "./cleanPause.ts";

const CLAUDE = ProviderDriverKind.make("claudeAgent");
const MAIN = ProviderInstanceId.make("claude_main");
const SECOND = ProviderInstanceId.make("claude_second");
const MODEL = "claude-opus-5-5";
const THREAD = ThreadId.make("thread-1");
const TURN = TurnId.make("turn-1");
const NOW_MS = Date.parse("2026-11-29T12:00:00.000Z");
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
const at = (offsetMs: number) => DateTime.formatIso(DateTime.makeUnsafe(NOW_MS + offsetMs));
const NOW = at(0);
const WEEKLY_RESET = at(3.5 * DAY);
const SESSION_RESET = at(2 * HOUR);

const weekly = (usedPercent: number): ServerProviderUsageWindow => ({
  id: "seven_day",
  kind: "weekly",
  label: "Weekly",
  usedPercent,
  resetsAt: WEEKLY_RESET,
  windowDurationMins: 7 * 24 * 60,
});

const session = (usedPercent: number, resetsAt: string | null): ServerProviderUsageWindow => ({
  id: "five_hour",
  kind: "session",
  label: "5-hour",
  usedPercent,
  ...(resetsAt === null ? {} : { resetsAt }),
  windowDurationMins: 5 * 60,
});

const provider = (
  instanceId: ProviderInstanceId,
  windows: ReadonlyArray<ServerProviderUsageWindow> | "stale",
): ServerProvider => {
  const checkedAt = at(windows === "stale" ? -2 * HOUR : -MINUTE);
  return {
    instanceId,
    driver: CLAUDE,
    enabled: true,
    installed: true,
    version: "1.0.0",
    status: "ready",
    auth: { status: "authenticated", email: `${instanceId}@example.com` },
    checkedAt,
    models: [{ slug: MODEL, name: MODEL, isCustom: false, capabilities: null }],
    slashCommands: [],
    skills: [],
    usageLimits: { checkedAt, windows: windows === "stale" ? [weekly(100)] : [...windows] },
  };
};

const stateIn =
  (providers: ReadonlyArray<ServerProvider>) =>
  (id: ProviderInstanceId): AccountState => {
    const live = providers.find((one) => one.instanceId === id);
    if (live === undefined) return accountStateOf(undefined);
    return accountStateOf(
      paceInstance({
        instanceId: id,
        provider: live,
        history: [],
        pacing: DEFAULT_PACING,
        nowMs: NOW_MS,
        staleAfterMs: 30 * MINUTE,
      }),
    );
  };

const BASH = { id: "call-1", name: "Bash" };
const EDIT = { id: "call-2", name: "Edit" };
const READ = { id: "call-3", name: "Read" };

/** One ask, with the thread on MAIN (unless `instanceId` says) and the order [MAIN, SECOND]. */
const ask = (
  providers: ReadonlyArray<ServerProvider>,
  over: Partial<CleanPauseInput> & { readonly order?: ReadonlyArray<ProviderInstanceId> } = {},
) => {
  const { order = [MAIN, SECOND], ...rest } = over;
  const instanceId = rest.instanceId ?? MAIN;
  return cleanPauseDecision({
    threadId: THREAD,
    turnId: TURN,
    instanceId,
    rule: undefined,
    accounts: {
      order,
      selection: { instanceId, model: MODEL },
      providers,
      stateOf: stateIn(providers),
      blocked: new Set(),
    },
    tool: BASH,
    hold: undefined,
    now: NOW,
    ...rest,
  });
};

const SPENT_WITH_ROOM = [provider(MAIN, [weekly(100)]), provider(SECOND, [weekly(10)])];

const holdOf = (decision: ReturnType<typeof cleanPauseDecision>): CleanPauseHold => {
  assert.strictEqual(decision.kind, "hold");
  if (decision.kind !== "hold") throw new Error("not held");
  return decision.hold;
};

describe("cleanPauseDecision", () => {
  it("an account with room runs the call, whatever the rule", () => {
    const providers = [provider(MAIN, [weekly(40)]), provider(SECOND, [weekly(10)])];
    for (const rule of [undefined, "follow", "pin", "pause"] as const) {
      assert.deepStrictEqual(ask(providers, { rule }), { kind: "run" });
    }
  });

  it("a stale or missing reading never holds a call, even with the rule pause", () => {
    const stale = [provider(MAIN, "stale"), provider(SECOND, [weekly(10)])];
    assert.strictEqual(stateIn(stale)(MAIN).kind, "unknown");
    for (const rule of [undefined, "pause"] as const) {
      assert.deepStrictEqual(ask(stale, { rule }), { kind: "run" });
      assert.deepStrictEqual(ask([provider(SECOND, [weekly(10)])], { rule }), { kind: "run" });
    }
  });

  it("a pinned thread is never held, even on a spent account with room elsewhere", () => {
    assert.deepStrictEqual(ask(SPENT_WITH_ROOM, { rule: "pin" }), { kind: "run" });
  });

  it("a following thread with nowhere to go runs on: no order, or no account with room", () => {
    assert.deepStrictEqual(ask(SPENT_WITH_ROOM, { order: [] }), { kind: "run" });
    const allSpent = [provider(MAIN, [weekly(100)]), provider(SECOND, [weekly(100)])];
    assert.deepStrictEqual(ask(allSpent), { kind: "run" });
  });

  it("a following thread on a spent account with room elsewhere is held before the call, to move", () => {
    const decision = ask(SPENT_WITH_ROOM);
    assert.deepStrictEqual(decision, {
      kind: "hold",
      write: true,
      hold: {
        id: "clean-pause:thread-1:turn-1",
        threadId: THREAD,
        turnId: TURN,
        instanceId: MAIN,
        tool: BASH,
        alsoHeld: [],
        heldAt: NOW,
        next: "move",
        to: SECOND,
        until: null,
        reason:
          "claude_main is at its limit (Weekly 100% used), so the thread moves to claude_second, which has room",
      },
      refusal:
        "T3 held this tool call before it started (clean pause): claude_main is at its limit (Weekly 100% used), so the thread moves to claude_second, which has room. It did not run. The thread moves to claude_second and goes on there; run the call again there if it is still needed.",
    });
    // No rule set and `follow` are the same rule; asked again, the same answer.
    assert.deepStrictEqual(ask(SPENT_WITH_ROOM, { rule: "follow" }), decision);
  });

  it("every later call of a held turn is held with the first, and a replayed ask writes nothing", () => {
    const first = holdOf(ask(SPENT_WITH_ROOM));
    const second = ask(SPENT_WITH_ROOM, { tool: EDIT, hold: first });
    const held = holdOf(second);
    assert.isTrue(second.kind === "hold" && second.write);
    assert.deepStrictEqual(held, { ...first, alsoHeld: [EDIT] });
    // The same calls asked again (a replay): the same hold, nothing to write.
    for (const tool of [BASH, EDIT]) {
      const replay = ask(SPENT_WITH_ROOM, { tool, hold: held });
      assert.isTrue(replay.kind === "hold" && !replay.write);
      assert.deepStrictEqual(holdOf(replay), held);
    }
    // Held even after the account reads open again: the turn is already being stopped.
    const open = [provider(MAIN, [weekly(10)]), provider(SECOND, [weekly(10)])];
    assert.deepStrictEqual(holdOf(ask(open, { tool: READ, hold: held })).alsoHeld, [EDIT, READ]);
  });

  it("a held turn stays held after its rule becomes pin; the pin applies from the next turn", () => {
    const held = holdOf(ask(SPENT_WITH_ROOM));
    const pinned = ask(SPENT_WITH_ROOM, { rule: "pin", tool: EDIT, hold: held });
    assert.isTrue(pinned.kind === "hold" && pinned.write);
    assert.deepStrictEqual(holdOf(pinned), { ...held, alsoHeld: [EDIT] });
    const nextTurn = TurnId.make("turn-2");
    assert.deepStrictEqual(ask(SPENT_WITH_ROOM, { rule: "pin", turnId: nextTurn, hold: held }), {
      kind: "run",
    });
  });

  it("the state and the plan are read from one snapshot, for the thread's own account", () => {
    // SECOND is spent and MAIN has room: a thread on MAIN runs, though a plan for SECOND is due.
    const secondSpent = [provider(MAIN, [weekly(10)]), provider(SECOND, [weekly(100)])];
    assert.deepStrictEqual(ask(secondSpent), { kind: "run" });
    // A thread on SECOND is held, to move to MAIN, which the same snapshot reads open.
    const hold = holdOf(ask(secondSpent, { instanceId: SECOND }));
    assert.strictEqual(hold.instanceId, SECOND);
    assert.strictEqual(hold.to, MAIN);
    assert.strictEqual(
      hold.reason,
      "claude_second is at its limit (Weekly 100% used), so the thread moves to claude_main, which has room",
    );
  });

  it("a hold of an earlier turn does not hold a new turn", () => {
    const earlier = holdOf(ask(SPENT_WITH_ROOM));
    const open = [provider(MAIN, [weekly(10)]), provider(SECOND, [weekly(10)])];
    const nextTurn = TurnId.make("turn-2");
    assert.deepStrictEqual(ask(open, { turnId: nextTurn, hold: earlier }), { kind: "run" });
    // Still spent: the new turn gets its own hold.
    const again = holdOf(ask(SPENT_WITH_ROOM, { turnId: nextTurn, hold: earlier, tool: EDIT }));
    assert.strictEqual(again.id, "clean-pause:thread-1:turn-2");
    assert.deepStrictEqual(again.tool, EDIT);
    assert.deepStrictEqual(again.alsoHeld, []);
  });

  it("a paused thread on a spent account is held until its own account resets, with no order needed", () => {
    for (const order of [[MAIN, SECOND], []]) {
      const decision = ask(SPENT_WITH_ROOM, { rule: "pause", order });
      const hold = holdOf(decision);
      assert.strictEqual(hold.next, "wait");
      assert.isNull(hold.to);
      assert.strictEqual(hold.until, WEEKLY_RESET);
      assert.strictEqual(
        decision.kind === "hold" ? decision.refusal : "",
        `T3 held this tool call before it started (clean pause): claude_main is at its limit (Weekly 100% used) and the thread's rule is pause (accountThreadRules). It did not run. The thread waits until claude_main has room (it resets at ${WEEKLY_RESET}); run the call again then if it is still needed.`,
      );
    }
  });

  it("a pause waits for the latest reset of the spent windows; one with no reset leaves it open-ended", () => {
    const both = [provider(MAIN, [weekly(100), session(100, SESSION_RESET)])];
    assert.strictEqual(holdOf(ask(both, { rule: "pause" })).until, WEEKLY_RESET);
    const noReset = [provider(MAIN, [weekly(100), session(100, null)])];
    const state = stateIn(noReset)(MAIN);
    assert.deepStrictEqual(state.kind === "spent" ? state.windows.length : 0, 2);
    assert.isNull(holdOf(ask(noReset, { rule: "pause" })).until);
  });
});

describe("cleanPauseResumeDue", () => {
  const OPEN: AccountState = { kind: "open" };
  const UNKNOWN: AccountState = { kind: "unknown", reason: "notRead" };
  const pause = holdOf(ask(SPENT_WITH_ROOM, { rule: "pause" }));

  it("a move resumes with the handoff", () => {
    assert.isTrue(cleanPauseResumeDue(holdOf(ask(SPENT_WITH_ROOM)), UNKNOWN, NOW_MS));
  });

  it("a wait resumes when the account reads open, never while it reads spent", () => {
    assert.isTrue(cleanPauseResumeDue(pause, OPEN, NOW_MS));
    const spent = stateIn(SPENT_WITH_ROOM)(MAIN);
    assert.isFalse(cleanPauseResumeDue(pause, spent, NOW_MS + 7 * DAY));
  });

  it("with no current reading a wait resumes only once the reset it waited for has passed", () => {
    const until = Date.parse(WEEKLY_RESET);
    assert.isFalse(cleanPauseResumeDue(pause, UNKNOWN, until - 1));
    assert.isTrue(cleanPauseResumeDue(pause, UNKNOWN, until));
    assert.isFalse(cleanPauseResumeDue({ ...pause, until: null }, UNKNOWN, NOW_MS + 30 * DAY));
  });
});

describe("cleanPauseResumeMessage", () => {
  const OPEN: AccountState = { kind: "open" };
  const UNKNOWN: AccountState = { kind: "unknown", reason: "notRead" };
  const MOVE_WHY =
    "Paused before tool Bash; it did not run. Why: claude_main is at its limit (Weekly 100% used), so the thread moves to claude_second, which has room.";
  const PAUSE_WHY =
    "Why: claude_main is at its limit (Weekly 100% used) and the thread's rule is pause (accountThreadRules).";
  const CHECK = "Check where the work stands and run the call again if it is still needed.";

  it("a moved thread is told which call did not run, why, and where it runs now", () => {
    const hold = holdOf(ask(SPENT_WITH_ROOM));
    assert.strictEqual(
      cleanPauseResumeMessage(hold, { runsOn: SECOND, state: OPEN }),
      `${MOVE_WHY} The thread now runs on claude_second. ${CHECK}`,
    );
  });

  it("a move that did not happen says so, and what T3 reads of the account it stayed on", () => {
    const hold = holdOf(ask(SPENT_WITH_ROOM));
    const stayed =
      "The move to claude_second did not happen, so the thread runs on claude_main again";
    assert.strictEqual(
      cleanPauseResumeMessage(hold, { runsOn: MAIN, state: OPEN }),
      `${MOVE_WHY} ${stayed} now that it has room. ${CHECK}`,
    );
    assert.strictEqual(
      cleanPauseResumeMessage(hold, { runsOn: MAIN, state: UNKNOWN }),
      `${MOVE_WHY} ${stayed}; T3 has no current reading of its usage. ${CHECK}`,
    );
    assert.strictEqual(
      cleanPauseResumeMessage(hold, { runsOn: MAIN, state: stateIn(SPENT_WITH_ROOM)(MAIN) }),
      `${MOVE_WHY} ${stayed}, though it still reads at its limit (Weekly 100% used). ${CHECK}`,
    );
  });

  it("a waited thread names the later calls held with the first", () => {
    const hold = { ...holdOf(ask(SPENT_WITH_ROOM, { rule: "pause" })), alsoHeld: [EDIT, READ] };
    assert.strictEqual(
      cleanPauseResumeMessage(hold, { runsOn: MAIN, state: OPEN }),
      `Paused before tool Bash; it did not run. Nor did the 2 calls after it in that turn (Edit, Read). ${PAUSE_WHY} The thread waited, and runs on claude_main again now that it has room. ${CHECK}`,
    );
    assert.include(
      cleanPauseResumeMessage({ ...hold, alsoHeld: [EDIT] }, { runsOn: MAIN, state: OPEN }),
      "Nor did the call after it in that turn (Edit).",
    );
  });

  it("a wait resumed on no current reading names the reset it waited past, not room", () => {
    const hold = holdOf(ask(SPENT_WITH_ROOM, { rule: "pause" }));
    assert.strictEqual(
      cleanPauseResumeMessage(hold, { runsOn: MAIN, state: UNKNOWN }),
      `Paused before tool Bash; it did not run. ${PAUSE_WHY} The thread waited past claude_main's reset at ${WEEKLY_RESET}, and runs on claude_main again; T3 has no current reading of its usage. ${CHECK}`,
    );
    assert.strictEqual(
      cleanPauseResumeMessage({ ...hold, until: null }, { runsOn: MAIN, state: UNKNOWN }),
      `Paused before tool Bash; it did not run. ${PAUSE_WHY} The thread waited, and runs on claude_main again; T3 has no current reading of its usage. ${CHECK}`,
    );
  });
});
