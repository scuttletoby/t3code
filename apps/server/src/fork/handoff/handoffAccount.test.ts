/**
 * Fork: where a handoff's new session runs by the account order. Paces come from
 * the real `paceInstance`, so "spent" and "unknown" are the pacer's own verdicts. The state cases:
 * no order (old and empty settings) changes nothing; a plan read again gives the same answer; an
 * account the order cannot read never takes the new session.
 */
import { assert, describe, it } from "@effect/vitest";
import {
  type ModelSelection,
  ProviderDriverKind,
  ProviderInstanceId,
  type ServerProvider,
  type ServerProviderUsageWindow,
} from "@t3tools/contracts";
import * as DateTime from "effect/DateTime";

import { type AccountState, accountStateOf } from "../../usage/accountOrder.ts";
import { DEFAULT_PACING, paceInstance } from "../../usage/UsagePacer.ts";
import { type HandoffAccountInput, handoffAccountPlan } from "./handoffAccount.ts";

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
