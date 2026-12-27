/**
 * Fork: where a handoff's new session runs by the account order. Paces come from
 * the real `paceInstance`, so "spent" and "unknown" are the pacer's own verdicts. The state cases:
 * no order (old and empty settings) changes nothing; a plan read again gives the same answer; an
 * account the order cannot read never takes the new session.
 */
import { assert, describe, it } from "@effect/vitest";
import { type ModelSelection } from "@t3tools/contracts/modelSelection";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProviderUsageWindow } from "@t3tools/contracts/providerUsageLimits";
import { type ServerProvider } from "@t3tools/contracts/server";
import * as DateTime from "effect/DateTime";

import { type AccountState, accountStateOf } from "../../usage/accountOrder.ts";
import { DEFAULT_PACING, paceInstance } from "../../usage/UsagePacer.ts";
import {
  type AccountMove,
  accountMoveOf,
  type HandoffAccountInput,
  handoffAccountPlan,
  limitFailureCounts,
} from "./handoffAccount.ts";

const CLAUDE = ProviderDriverKind.make("claudeAgent");
const MAIN = ProviderInstanceId.make("claude_main");
const SECOND = ProviderInstanceId.make("claude_second");
const THIRD = ProviderInstanceId.make("claude_third");
const MODEL = "claude-opus-5-5";
const NOW_MS = Date.parse("2026-11-29T12:00:00.000Z");
const MINUTE = 60_000;
const DAY = 24 * 60 * MINUTE;
const at = (offsetMs: number) => DateTime.formatIso(DateTime.makeUnsafe(NOW_MS + offsetMs));

const weekly = (usedPercent: number): ServerProviderUsageWindow => ({
  id: "seven_day",
  kind: "weekly",
  label: "Weekly",
  usedPercent,
  resetsAt: at(3.5 * DAY),
  windowDurationMins: 7 * 24 * 60,
});

const provider = (
  instanceId: ProviderInstanceId,
  used: number | "stale",
  extra?: { readonly email?: string; readonly models?: ReadonlyArray<string> },
): ServerProvider => {
  const checkedAt = at(used === "stale" ? -2 * 60 * MINUTE : -MINUTE);
  return {
    instanceId,
    driver: CLAUDE,
    enabled: true,
    installed: true,
    version: "1.0.0",
    status: "ready",
    auth: { status: "authenticated", email: extra?.email ?? `${instanceId}@example.com` },
    checkedAt,
    models: (extra?.models ?? [MODEL]).map((slug) => ({
      slug,
      name: slug,
      isCustom: false,
      capabilities: null,
      ...(slug === MODEL ? { aliases: ["opus"] } : {}),
    })),
    slashCommands: [],
    skills: [],
    usageLimits: { checkedAt, windows: [weekly(used === "stale" ? 10 : used)] },
  };
};

const stateOf =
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

const onMain: ModelSelection = { instanceId: MAIN, model: MODEL };

const plan = (providers: ReadonlyArray<ServerProvider>, over: Partial<HandoffAccountInput> = {}) =>
  handoffAccountPlan({
    order: [MAIN, SECOND, THIRD],
    threadInstanceId: MAIN,
    selection: onMain,
    providers,
    stateOf: stateOf(providers),
    blocked: new Set(),
    ...over,
  });

describe("handoffAccountPlan", () => {
  it("no order (the default, and every settings file from before it): the handoff is unchanged", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 10)];
    assert.isNull(plan(providers, { order: undefined }));
    assert.isNull(plan(providers, { order: [] }));
  });

  it("an account with room keeps the new session, and no handoff is due", () => {
    const providers = [provider(MAIN, 40), provider(SECOND, 10)];
    assert.deepStrictEqual(plan(providers), { selection: onMain, due: false });
  });

  it("a spent account moves the new session to the first one in the order with room, and it is due", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 10), provider(THIRD, 10)];
    const result = plan(providers);
    assert.deepStrictEqual(result?.selection, { instanceId: SECOND, model: MODEL });
    assert.deepStrictEqual(result?.moved, { from: MAIN, to: SECOND });
    assert.isTrue(result?.due);
    assert.strictEqual(
      result?.note,
      "claude_main is at its limit (Weekly 100% used), so the new session runs on claude_second, the first account in the order with room.",
    );
    // Read again with the same paces: the same answer (nothing is stored between reads).
    assert.deepStrictEqual(plan(providers), result);
  });

  it("passes over spent, unread, blocked and model-less accounts, naming each", () => {
    const providers = [
      provider(MAIN, 100),
      provider(SECOND, "stale"),
      provider(THIRD, 10),
      provider(ProviderInstanceId.make("claude_fourth"), 10, { models: ["claude-other"] }),
      provider(ProviderInstanceId.make("claude_fifth"), 10),
    ];
    const order = [
      MAIN,
      SECOND,
      THIRD,
      ProviderInstanceId.make("claude_fourth"),
      ProviderInstanceId.make("claude_fifth"),
    ];
    const result = plan(providers, { order, blocked: new Set([THIRD]) });
    assert.deepStrictEqual(result?.moved, {
      from: MAIN,
      to: ProviderInstanceId.make("claude_fifth"),
    });
    assert.include(result?.note, "claude_second has no current usage reading");
    assert.include(result?.note, "claude_third has room, but it cannot run here");
    assert.include(result?.note, "claude_fourth has room, but it does not list claude-opus-5-5");
  });

  it("a model given by its alias counts as listed", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 10)];
    const result = plan(providers, { selection: { instanceId: MAIN, model: "Opus" } });
    assert.deepStrictEqual(result?.selection, { instanceId: SECOND, model: "Opus" });
  });

  it("never the same login: another instance of the spent account shares its limits", () => {
    const providers = [
      provider(MAIN, 100),
      provider(SECOND, 10, { email: "claude_main@example.com" }),
    ];
    const result = plan(providers, { order: [MAIN, SECOND] });
    assert.deepStrictEqual(result?.selection, onMain);
    assert.isFalse(result?.due);
    assert.isUndefined(result?.moved);
  });

  it("no account with room: the new session stays, no handoff is due, and the note says why", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 100), provider(THIRD, "stale")];
    const result = plan(providers);
    assert.deepStrictEqual(result?.selection, onMain);
    assert.isFalse(result?.due);
    assert.strictEqual(
      result?.note,
      "claude_main is at its limit (Weekly 100% used) and no account in the order can take the new session (claude_second is at its limit (Weekly 100% used); claude_third has no current usage reading (stale)), so it stays on claude_main.",
    );
  });

  it("the thread's account unread (stale) moves nothing and is never due", () => {
    const providers = [provider(MAIN, "stale"), provider(SECOND, 10)];
    assert.deepStrictEqual(plan(providers), { selection: onMain, due: false });
  });

  it("a model setting on another account with room: due when the thread's own account is spent", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 10)];
    const onSecond: ModelSelection = { instanceId: SECOND, model: MODEL };
    const result = plan(providers, { selection: onSecond });
    assert.deepStrictEqual(result?.selection, onSecond);
    assert.isUndefined(result?.moved);
    assert.isTrue(result?.due);
    assert.include(result?.note, "the handoff's model setting, which has room");
    // The setting naming the thread's own spent account moves like the thread's model does.
    assert.deepStrictEqual(plan(providers, { selection: onMain })?.moved, {
      from: MAIN,
      to: SECOND,
    });
    // The setting's account blocked here: nothing is due.
    assert.isFalse(plan(providers, { selection: onSecond, blocked: new Set([SECOND]) })?.due);
  });

  it("the thread's last run failed at the limit: its account counts as spent, whatever its reading", () => {
    // Its reading shows room (40%) or is stale: the failure is the newer word.
    for (const reading of [40, "stale"] as const) {
      const providers = [provider(MAIN, reading), provider(SECOND, 10)];
      const result = plan(providers, { threadLimitHit: true });
      assert.deepStrictEqual(result?.selection, { instanceId: SECOND, model: MODEL });
      assert.deepStrictEqual(result?.moved, { from: MAIN, to: SECOND });
      assert.isTrue(result?.due);
      assert.strictEqual(
        result?.note,
        "claude_main is at its limit (its last run stopped at the usage limit), so the new session runs on claude_second, the first account in the order with room.",
      );
      // Without the failure the same readings move nothing.
      assert.isFalse(plan(providers)?.due);
    }
    // A reading that says spent keeps its windows in the note.
    assert.include(
      plan([provider(MAIN, 100), provider(SECOND, 10)], { threadLimitHit: true })?.note,
      "(Weekly 100% used)",
    );
  });

  it("the thread's last run failed at the limit and nobody has room: nothing is due", () => {
    const providers = [provider(MAIN, 40), provider(SECOND, 100), provider(THIRD, "stale")];
    const result = plan(providers, { threadLimitHit: true });
    assert.isFalse(result?.due);
    assert.isUndefined(result?.moved);
    assert.include(result?.note, "no account in the order can take the new session");
  });

  it("the thread's last run failed at the limit and a model setting names another account", () => {
    const providers = [provider(MAIN, 40), provider(SECOND, 10)];
    const onSecond: ModelSelection = { instanceId: SECOND, model: MODEL };
    const result = plan(providers, { selection: onSecond, threadLimitHit: true });
    assert.isTrue(result?.due);
    assert.include(result?.note, "its last run stopped at the usage limit");
    // A setting's account that is spent itself: the thread's own (failed) account is no candidate.
    const spentSetting = plan([provider(MAIN, 40), provider(SECOND, 100)], {
      selection: onSecond,
      threadLimitHit: true,
    });
    assert.isFalse(spentSetting?.due);
    assert.include(spentSetting?.note, "claude_main is at its limit (its last run stopped");
  });

  it("a setting's spent account moves while the thread's own has room: it moves, not due", () => {
    const providers = [provider(MAIN, 10), provider(SECOND, 100), provider(THIRD, 10)];
    const result = plan(providers, { selection: { instanceId: SECOND, model: MODEL } });
    assert.deepStrictEqual(result?.moved, { from: SECOND, to: MAIN });
    assert.isFalse(result?.due);
  });

  describe("the owner's rule for the thread (accountThreadRules)", () => {
    it("follow (also no rule) moves a spent thread as before", () => {
      const providers = [provider(MAIN, 100), provider(SECOND, 10)];
      assert.deepStrictEqual(plan(providers, { rule: "follow" }), plan(providers));
      assert.deepStrictEqual(plan(providers, { rule: "follow" })?.moved, {
        from: MAIN,
        to: SECOND,
      });
    });

    const RULES = ["pin", "pause"] as const;

    it.each(RULES)(
      "%s: a spent thread is not moved and not handed off early, and the note says why",
      (rule) => {
        const providers = [provider(MAIN, 100), provider(SECOND, 10), provider(THIRD, 10)];
        const result = plan(providers, { rule });
        assert.deepStrictEqual(result?.selection, onMain);
        assert.isUndefined(result?.moved);
        assert.isFalse(result?.due);
        assert.strictEqual(
          result?.note,
          rule === "pin"
            ? "claude_main is at its limit (Weekly 100% used), but the thread is pinned to its account (accountThreadRules), so the order moves nothing: the new session runs on claude_main."
            : "claude_main is at its limit (Weekly 100% used), but the thread's rule is pause (accountThreadRules), which never moves it, so the order moves nothing: the new session runs on claude_main.",
        );
        // Read again with the same paces: the same answer.
        assert.deepStrictEqual(plan(providers, { rule }), result);
      },
    );

    it.each(RULES)("%s: a model setting on another account with room is not due either", (rule) => {
      const providers = [provider(MAIN, 100), provider(SECOND, 10)];
      const onSecond: ModelSelection = { instanceId: SECOND, model: MODEL };
      const result = plan(providers, { selection: onSecond, rule });
      // The handoff's own setting still names the new session's account; the order adds nothing.
      assert.deepStrictEqual(result?.selection, onSecond);
      assert.isUndefined(result?.moved);
      assert.isFalse(result?.due);
    });

    it.each(RULES)("%s: a spent account the handoff's setting names is not moved off", (rule) => {
      const providers = [provider(MAIN, 10), provider(SECOND, 100), provider(THIRD, 10)];
      const onSecond: ModelSelection = { instanceId: SECOND, model: MODEL };
      const result = plan(providers, { selection: onSecond, rule });
      assert.deepStrictEqual(result?.selection, onSecond);
      assert.isUndefined(result?.moved);
      assert.include(result?.note, "claude_second is at its limit");
    });

    it.each(RULES)(
      "%s: nothing spent gives the plain plan, and no order still gives none",
      (rule) => {
        const providers = [provider(MAIN, 40), provider(SECOND, 10)];
        assert.deepStrictEqual(plan(providers, { rule }), { selection: onMain, due: false });
        assert.isNull(plan(providers, { rule, order: undefined }));
      },
    );
  });
});

describe("one account move per reset window", () => {
  // The thread moved from MAIN to SECOND an hour ago; MAIN's weekly window resets in 3.5 days.
  const earlier: AccountMove = {
    from: MAIN,
    to: SECOND,
    at: at(-60 * MINUTE),
    until: at(3.5 * DAY),
  };
  const onSecond: ModelSelection = { instanceId: SECOND, model: MODEL };
  const movedPlan = (
    providers: ReadonlyArray<ServerProvider>,
    over: Partial<HandoffAccountInput>,
  ) => plan(providers, { threadInstanceId: SECOND, selection: onSecond, ...over });
  const held = (move: AccountMove) => ({ lastMove: { move, nowMs: NOW_MS } });

  it("a thread that moved in this window stays on its account when that one is spent too", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 100), provider(THIRD, 10)];
    const result = movedPlan(providers, { ...held(earlier) });
    assert.deepStrictEqual(result?.selection, onSecond);
    assert.isUndefined(result?.moved);
    assert.isFalse(result?.due);
    assert.strictEqual(
      result?.note,
      `claude_second is at its limit (Weekly 100% used), but this thread moved from claude_main to claude_second at ${earlier.at} and moves once per reset window (again after ${earlier.until}), so it stays on claude_second.`,
    );
    // Without the record, the same paces move it on: the hold is what keeps it.
    assert.deepStrictEqual(movedPlan(providers, {})?.moved, { from: SECOND, to: THIRD });
  });

  it("after the window it left resets, the thread may move again", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 100), provider(THIRD, 10)];
    const result = movedPlan(providers, { ...held({ ...earlier, until: at(-MINUTE) }) });
    assert.deepStrictEqual(result?.moved, { from: SECOND, to: THIRD });
    assert.isTrue(result?.due);
  });

  it("a move with no reset time holds until the account it left reads open, at most a week", () => {
    const noClock: AccountMove = { ...earlier, until: null };
    const spentMain = [provider(MAIN, 100), provider(SECOND, 100), provider(THIRD, 10)];
    assert.isUndefined(movedPlan(spentMain, { ...held(noClock) })?.moved);
    // Unread (stale) is not open: still held.
    const staleMain = [provider(MAIN, "stale"), provider(SECOND, 100), provider(THIRD, 10)];
    assert.isUndefined(movedPlan(staleMain, { ...held(noClock) })?.moved);
    // A reset time that does not parse reads as none.
    assert.isUndefined(
      movedPlan(staleMain, { ...held({ ...earlier, until: "not a time" }) })?.moved,
    );
    // Open again: a new window, so it may move.
    const openMain = [provider(MAIN, 10), provider(SECOND, 100), provider(THIRD, 10)];
    assert.deepStrictEqual(movedPlan(openMain, { ...held(noClock) })?.moved, {
      from: SECOND,
      to: MAIN,
    });
    // A week after the move no window is still the one it left.
    const weekOld = { ...noClock, at: at(-7 * DAY - MINUTE) };
    assert.deepStrictEqual(movedPlan(spentMain, { ...held(weekOld) })?.moved, {
      from: SECOND,
      to: THIRD,
    });
  });

  it("a reset time further off than a week still holds at most a week from the move", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 100), provider(THIRD, 10)];
    const farOff: AccountMove = { ...earlier, until: at(60 * DAY) };
    assert.isUndefined(movedPlan(providers, { ...held(farOff) })?.moved);
    const weekOld = { ...farOff, at: at(-7 * DAY - MINUTE) };
    assert.deepStrictEqual(movedPlan(providers, { ...held(weekOld) })?.moved, {
      from: SECOND,
      to: THIRD,
    });
  });

  it("a move time that does not parse ends the hold, with or without a reset time", () => {
    const staleMain = [provider(MAIN, "stale"), provider(SECOND, 100), provider(THIRD, 10)];
    for (const until of [null, at(3.5 * DAY)]) {
      const garbled: AccountMove = { ...earlier, at: "garbage", until };
      assert.deepStrictEqual(movedPlan(staleMain, { ...held(garbled) })?.moved, {
        from: SECOND,
        to: THIRD,
      });
    }
  });

  it("the hold never keeps a new session off the thread's own account", () => {
    // The model setting names a spent account; the order brings it back to the thread's own.
    const providers = [provider(MAIN, 10), provider(SECOND, 100), provider(THIRD, 10)];
    const result = plan(providers, {
      selection: onSecond,
      ...held({ ...earlier, from: SECOND, to: MAIN }),
    });
    assert.deepStrictEqual(result?.moved, { from: SECOND, to: MAIN });
    assert.isFalse(result?.due);
  });

  it("a model setting on another account with room is not due while the thread is held", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 100), provider(THIRD, 10)];
    const onThird: ModelSelection = { instanceId: THIRD, model: MODEL };
    const input = { selection: onThird, ...held(earlier) };
    const result = movedPlan(providers, input);
    // Held: the plan keeps the thread's account, so a handoff sent anyway does not move it.
    assert.deepStrictEqual(result?.selection, onSecond);
    assert.isUndefined(result?.moved);
    assert.isFalse(result?.due);
    assert.include(result?.note, "moves once per reset window");
    assert.include(result?.note, "so it stays on claude_second");
    const full: HandoffAccountInput = {
      order: [MAIN, SECOND, THIRD],
      threadInstanceId: SECOND,
      providers,
      stateOf: stateOf(providers),
      blocked: new Set<ProviderInstanceId>(),
      ...input,
    };
    assert.isNull(accountMoveOf(full, result, NOW_MS));
  });

  it("a model setting on another spent account keeps the thread's account while held", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 100), provider(THIRD, 100)];
    const onThird: ModelSelection = { instanceId: THIRD, model: MODEL };
    const input = { selection: onThird, ...held(earlier) };
    const result = movedPlan(providers, input);
    // Held: a handoff sent anyway must not move the thread a second time in the window.
    assert.deepStrictEqual(result?.selection, onSecond);
    assert.isUndefined(result?.moved);
    assert.isFalse(result?.due);
    assert.strictEqual(
      result?.note,
      `claude_third is at its limit (Weekly 100% used), but this thread moved from claude_main to claude_second at ${earlier.at} and moves once per reset window (again after ${earlier.until}), so it stays on claude_second.`,
    );
    const full: HandoffAccountInput = {
      order: [MAIN, SECOND, THIRD],
      threadInstanceId: SECOND,
      providers,
      stateOf: stateOf(providers),
      blocked: new Set<ProviderInstanceId>(),
      ...input,
    };
    // No new record, so the week cap does not restart.
    assert.isNull(accountMoveOf(full, result, NOW_MS));
  });

  it("an empty order still changes nothing, held or not", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 100)];
    assert.isNull(movedPlan(providers, { order: [], ...held(earlier) }));
  });
});

describe("accountMoveOf", () => {
  it("records a move off the thread's spent account, until that account's window resets", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 10)];
    const input = {
      order: [MAIN, SECOND],
      threadInstanceId: MAIN,
      selection: onMain,
      providers,
      stateOf: stateOf(providers),
      blocked: new Set<ProviderInstanceId>(),
    };
    const result = handoffAccountPlan(input);
    assert.deepStrictEqual(accountMoveOf(input, result, NOW_MS), {
      from: MAIN,
      to: SECOND,
      at: at(0),
      until: at(3.5 * DAY),
    });
  });

  it("no record when the new session keeps the thread's account, or no order applies", () => {
    const providers = [provider(MAIN, 40), provider(SECOND, 10)];
    const input = {
      order: [MAIN, SECOND],
      threadInstanceId: MAIN,
      selection: onMain,
      providers,
      stateOf: stateOf(providers),
      blocked: new Set<ProviderInstanceId>(),
    };
    assert.isNull(accountMoveOf(input, handoffAccountPlan(input), NOW_MS));
    assert.isNull(
      accountMoveOf({ ...input, order: [] }, handoffAccountPlan({ ...input, order: [] }), NOW_MS),
    );
  });

  it("no record for a now that is not a time", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 10)];
    const input = {
      order: [MAIN, SECOND],
      threadInstanceId: MAIN,
      selection: onMain,
      providers,
      stateOf: stateOf(providers),
      blocked: new Set<ProviderInstanceId>(),
    };
    const result = handoffAccountPlan(input);
    for (const nowMs of [Number.NaN, Number.POSITIVE_INFINITY, 9e15]) {
      assert.isNull(accountMoveOf(input, result, nowMs));
    }
  });

  it("a move the setting's spent account caused holds until that account's window resets", () => {
    const providers = [provider(MAIN, 10), provider(SECOND, 10), provider(THIRD, 100)];
    const input = {
      order: [THIRD, SECOND],
      threadInstanceId: MAIN,
      selection: { instanceId: THIRD, model: MODEL },
      providers,
      stateOf: stateOf(providers),
      blocked: new Set<ProviderInstanceId>(),
    };
    const result = handoffAccountPlan(input);
    assert.deepStrictEqual(result?.moved, { from: THIRD, to: SECOND });
    assert.deepStrictEqual(accountMoveOf(input, result, NOW_MS), {
      from: MAIN,
      to: SECOND,
      at: at(0),
      until: at(3.5 * DAY),
    });
  });
});

describe("a run that failed at the usage limit", () => {
  it("counts its account spent only until the limit error's reset time", () => {
    assert.isTrue(limitFailureCounts(at(MINUTE), NOW_MS));
    assert.isFalse(limitFailureCounts(at(0), NOW_MS));
    assert.isFalse(limitFailureCounts(at(-MINUTE), NOW_MS));
    // No reset time, or one that does not parse: the failure counts (as before).
    for (const resetAt of [null, undefined, "not a time"]) {
      assert.isTrue(limitFailureCounts(resetAt, NOW_MS));
    }
  });

  const failedOn = (
    providers: ReadonlyArray<ServerProvider>,
    over: Partial<HandoffAccountInput> = {},
  ): HandoffAccountInput => ({
    order: [MAIN, SECOND],
    threadInstanceId: MAIN,
    selection: onMain,
    providers,
    stateOf: stateOf(providers),
    blocked: new Set<ProviderInstanceId>(),
    threadLimitHit: true,
    ...over,
  });

  it("the move it causes holds until the error's reset time, when the reading gives none", () => {
    // MAIN's reading still shows room: only the error says when it resets.
    const input = failedOn([provider(MAIN, 40), provider(SECOND, 10)], {
      threadLimitResetAt: at(3 * 60 * MINUTE),
    });
    assert.deepStrictEqual(accountMoveOf(input, handoffAccountPlan(input), NOW_MS), {
      from: MAIN,
      to: SECOND,
      at: at(0),
      until: at(3 * 60 * MINUTE),
    });
    // No reset time given: none kept, as before.
    const noReset = failedOn([provider(MAIN, 40), provider(SECOND, 10)]);
    assert.strictEqual(accountMoveOf(noReset, handoffAccountPlan(noReset), NOW_MS)?.until, null);
  });

  it("a reading that says spent and an error reset: the later of the two", () => {
    const providers = [provider(MAIN, 100), provider(SECOND, 10)];
    const sooner = failedOn(providers, { threadLimitResetAt: at(MINUTE) });
    assert.strictEqual(
      accountMoveOf(sooner, handoffAccountPlan(sooner), NOW_MS)?.until,
      at(3.5 * DAY),
    );
    const later = failedOn(providers, { threadLimitResetAt: at(5 * DAY) });
    assert.strictEqual(accountMoveOf(later, handoffAccountPlan(later), NOW_MS)?.until, at(5 * DAY));
  });

  it("a later failure on the account it moved to does not send it back within that window", () => {
    // MAIN failed and the thread moved to SECOND; MAIN's reading shows room (the reading the
    // failure overrode). Now SECOND fails at the limit too.
    const first = failedOn([provider(MAIN, 40), provider(SECOND, 10)], {
      threadLimitResetAt: at(3 * 60 * MINUTE),
    });
    const move = accountMoveOf(first, handoffAccountPlan(first), NOW_MS)!;
    const providers = [provider(MAIN, 40), provider(SECOND, 40)];
    const onSecond: ModelSelection = { instanceId: SECOND, model: MODEL };
    const later = (nowMs: number) =>
      handoffAccountPlan(
        failedOn(providers, {
          threadInstanceId: SECOND,
          selection: onSecond,
          lastMove: { move, nowMs },
        }),
      );
    const held = later(NOW_MS + 60 * MINUTE);
    assert.isUndefined(held?.moved);
    assert.isFalse(held?.due);
    assert.deepStrictEqual(held?.selection, onSecond);
    // Past MAIN's reset it has room again, and the thread may go back.
    const after = later(NOW_MS + 3 * 60 * MINUTE + MINUTE);
    assert.deepStrictEqual(after?.moved, { from: SECOND, to: MAIN });
    assert.isTrue(after?.due);
  });
});
