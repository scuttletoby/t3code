/**
 * Fork (usage pacing part 4): the gate. Paces come from the real `paceInstance`, so the gate is
 * tested against what the pacer says, not against a copy of its rules.
 */
import { assert, describe, it } from "@effect/vitest";
import { type ProviderOptionDescriptor } from "@t3tools/contracts/model";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProviderUsageWindow } from "@t3tools/contracts/providerUsageLimits";
import { type ServerProvider } from "@t3tools/contracts/server";
import {
  DEFAULT_SERVER_SETTINGS,
  ServerSettings,
  ServerSettingsPatch,
  type UsagePacingInstanceSettings,
} from "@t3tools/contracts/settings";
import { applyServerSettingsPatch } from "@t3tools/shared/serverSettings";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import {
  DEFAULT_PACING,
  type InstancePace,
  paceInstance,
  type PaceUnknownReason,
} from "./UsagePacer.ts";
import {
  decide,
  effortStep,
  type GateInput,
  type GateOutcome,
  standingOf,
  switchCandidates,
} from "./UsagePacingGate.ts";

const CLAUDE = ProviderDriverKind.make("claudeAgent");
const CODEX = ProviderDriverKind.make("codex");
const MAIN = ProviderInstanceId.make("claude_main");
const SECOND = ProviderInstanceId.make("claude_second");
const THIRD = ProviderInstanceId.make("claude_third");
const NOW_MS = Date.parse("2026-11-13T12:00:00.000Z");
const MINUTE = 60 * 1000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

const at = (offsetMs: number) => DateTime.formatIso(DateTime.makeUnsafe(NOW_MS + offsetMs));

/** Weekly window; by default half way through, so the even pace is 50%. */
const weekly = (usedPercent: number, resetInMs = 3.5 * DAY): ServerProviderUsageWindow => ({
  id: "seven_day",
  kind: "weekly",
  label: "Weekly",
  usedPercent,
  resetsAt: at(resetInMs),
  windowDurationMins: 7 * 24 * 60,
});

/** Five-hour window half way through: even pace is 50%. */
const session = (usedPercent: number, resetInMs = 2.5 * HOUR): ServerProviderUsageWindow => ({
  id: "five_hour",
  kind: "session",
  label: "Session",
  usedPercent,
  resetsAt: at(resetInMs),
  windowDurationMins: 5 * 60,
});

/** A window without a reset time. */
const open = (usedPercent: number): ServerProviderUsageWindow => ({
  id: "seven_day",
  kind: "weekly",
  label: "Weekly",
  usedPercent,
});

const provider = (
  instanceId: ProviderInstanceId,
  windows: ReadonlyArray<ServerProviderUsageWindow>,
  extra?: {
    readonly driver?: ProviderDriverKind;
    readonly email?: string;
    readonly checkedAtMs?: number;
    readonly unavailable?: "unsupported" | "probeFailed";
  },
): ServerProvider => ({
  instanceId,
  driver: extra?.driver ?? CLAUDE,
  enabled: true,
  installed: true,
  version: "1.0.0",
  status: "ready",
  auth: {
    status: "authenticated",
    ...(extra?.email === undefined ? {} : { email: extra.email }),
  },
  checkedAt: at(extra?.checkedAtMs ?? -MINUTE),
  models: [],
  slashCommands: [],
  skills: [],
  usageLimits: {
    checkedAt: at(extra?.checkedAtMs ?? -MINUTE),
    windows,
    ...(extra?.unavailable === undefined ? {} : { unavailable: { reason: extra.unavailable } }),
  },
});

const paceOfProvider = (
  live: ServerProvider | undefined,
  options?: {
    readonly instanceId?: ProviderInstanceId;
    readonly pacing?: Partial<UsagePacingInstanceSettings>;
    readonly nowMs?: number;
    readonly history?: "unreadable";
  },
): InstancePace =>
  paceInstance({
    instanceId: live?.instanceId ?? options?.instanceId ?? MAIN,
    provider: live,
    history: options?.history ?? [],
    pacing: { ...DEFAULT_PACING, ...options?.pacing },
    nowMs: options?.nowMs ?? NOW_MS,
    // Long, so one reading stays good while a test moves the clock to a window's reset.
    staleAfterMs: 30 * DAY,
  });

const pace = (
  windows: ReadonlyArray<ServerProviderUsageWindow>,
  pacing?: Partial<UsagePacingInstanceSettings>,
) => paceOfProvider(provider(MAIN, windows), pacing === undefined ? {} : { pacing });

/** Every reason the pacer can give. A reason added there fails to compile here until it is listed. */
const UNKNOWN_REASONS: Record<PaceUnknownReason, true> = {
  noInstance: true,
  noLimits: true,
  unreadable: true,
  noReading: true,
  emptyRead: true,
  historyUnreadable: true,
  missing: true,
  stale: true,
  aheadOfClock: true,
  resetPassed: true,
  noResetClock: true,
  ambiguous: true,
};
const REASONS = Object.keys(UNKNOWN_REASONS) as ReadonlyArray<PaceUnknownReason>;

const unknownPace = (reason: PaceUnknownReason, instanceId = MAIN): InstancePace => ({
  instanceId,
  verdict: "unknown",
  unknownReason: reason,
  reservePercent: 0,
  burnFirst: false,
  burnFirstWindows: [],
  noLimits: reason === "noLimits",
  checkedAt: null,
  windows: [],
});

describe("UsagePacingGate standingOf", () => {
  it("behind pace: room, by the points left to the target", () => {
    const result = pace([weekly(40)]);
    assert.strictEqual(result.verdict, "behind");
    assert.deepStrictEqual(standingOf(result, NOW_MS), { kind: "room", headroomPercent: 10 });
  });

  it("on pace: room, and the tightest window counts", () => {
    const result = pace([weekly(52), session(20)]);
    assert.strictEqual(result.verdict, "onPace");
    assert.deepStrictEqual(standingOf(result, NOW_MS), { kind: "room", headroomPercent: -2 });
  });

  it("a window without a reset time does not count as room", () => {
    const standing = standingOf(pace([session(20), open(99)]), NOW_MS);
    assert.deepStrictEqual(standing, { kind: "room", headroomPercent: 30 });
  });

  it("over the even pace only: ahead, not hard", () => {
    const result = pace([weekly(60), session(20)]);
    const standing = standingOf(result, NOW_MS);
    assert.strictEqual(standing.kind, "ahead");
    if (standing.kind !== "ahead") return;
    assert.isFalse(standing.hard);
    assert.deepStrictEqual(
      standing.windows.map((window) => window.id),
      ["seven_day"],
    );
  });

  it("in the owner's reserve, or full: ahead and hard", () => {
    for (const result of [
      pace([weekly(85)], { reservePercent: 20 }),
      pace([weekly(85)], { reservePercent: 20, burnFirst: true }),
      pace([weekly(100)]),
    ]) {
      const standing = standingOf(result, NOW_MS);
      assert.strictEqual(standing.kind, "ahead");
      if (standing.kind === "ahead") assert.isTrue(standing.hard);
    }
  });

  it("every unknown reason stays unknown with its reason; only noLimits is its own kind", () => {
    for (const reason of REASONS) {
      assert.deepStrictEqual(
        standingOf(unknownPace(reason), NOW_MS),
        reason === "noLimits" ? { kind: "noLimits" } : { kind: "unknown", reason },
      );
    }
  });

  it("unknown reasons as the pacer really gives them", () => {
    const cases: ReadonlyArray<readonly [PaceUnknownReason, InstancePace]> = [
      ["noInstance", paceOfProvider(undefined)],
      ["noLimits", pace([weekly(99)], { noLimits: true })],
      ["unreadable", paceOfProvider(provider(MAIN, [], { unavailable: "unsupported" }))],
      ["noReading", paceOfProvider(provider(MAIN, [], { unavailable: "probeFailed" }))],
      ["emptyRead", paceOfProvider(provider(MAIN, []))],
      [
        "historyUnreadable",
        paceOfProvider(provider(MAIN, [weekly(40)]), { history: "unreadable" }),
      ],
      ["noResetClock", pace([open(40)])],
      ["resetPassed", pace([weekly(40, -MINUTE)])],
      ["aheadOfClock", paceOfProvider(provider(MAIN, [weekly(40)], { checkedAtMs: HOUR }))],
      ["stale", paceOfProvider(provider(MAIN, [weekly(40)]), { nowMs: NOW_MS + 31 * DAY })],
      ["ambiguous", pace([weekly(40), weekly(41)])],
    ];
    for (const [reason, result] of cases) {
      assert.strictEqual(result.verdict, "unknown", reason);
      assert.strictEqual(result.unknownReason, reason);
      assert.deepStrictEqual(
        standingOf(result, NOW_MS),
        reason === "noLimits" ? { kind: "noLimits" } : { kind: "unknown", reason },
      );
    }
  });
});

describe("UsagePacingGate burn first on weekly windows only (#969)", () => {
  const weeklyOnly = {
    burnFirst: true,
    reservePercent: 2,
    burnFirstWindows: ["weekly", "monthly"],
  } as const;

  it("ahead on its 5-hour window: ahead, clear when the even pace catches up", () => {
    const standing = standingOf(pace([weekly(80), session(70)], weeklyOnly), NOW_MS);
    assert.strictEqual(standing.kind, "ahead");
    if (standing.kind !== "ahead") return;
    assert.isFalse(standing.hard);
    assert.deepStrictEqual(
      standing.windows.map((window) => window.id),
      ["five_hour"],
    );
    // 70% half way through five hours: the even pace plus its band reaches 70 in 45 minutes.
    assert.strictEqual(standing.notBeforeMs, NOW_MS + 45 * MINUTE + MINUTE);
  });

  it("behind on its weekly window: room up to 100 − reserve", () => {
    assert.deepStrictEqual(standingOf(pace([weekly(80), session(20)], weeklyOnly), NOW_MS), {
      kind: "room",
      headroomPercent: 18,
    });
    assert.deepStrictEqual(standingOf(pace([weekly(97), session(20)], weeklyOnly), NOW_MS), {
      kind: "room",
      headroomPercent: 1,
    });
    const reserved = standingOf(pace([weekly(98), session(20)], weeklyOnly), NOW_MS);
    assert.strictEqual(reserved.kind, "ahead");
    if (reserved.kind === "ahead") assert.isTrue(reserved.hard);
  });

  it("old settings (burn first, no list) burn the 5-hour window too, as before", () => {
    const standing = standingOf(
      pace([weekly(80), session(70)], { burnFirst: true, reservePercent: 2 }),
      NOW_MS,
    );
    assert.deepStrictEqual(standing, { kind: "room", headroomPercent: 18 });
  });
});

describe("UsagePacingGate earliest clear time", () => {
  const notBefore = (result: InstancePace) => {
    const standing = standingOf(result, NOW_MS);
    assert.strictEqual(standing.kind, "ahead");
    return standing.kind === "ahead" ? standing.notBeforeMs : null;
  };

  it("over the even pace: when the pace line plus its band reaches the usage", () => {
    // 60% used half way through a week: the even pace reaches 55% after 8.4 more hours.
    assert.strictEqual(notBefore(pace([weekly(60)])), NOW_MS + 504 * MINUTE + MINUTE);
  });

  it("in the reserve: when enough of the reserve is released", () => {
    // Reserve 20 is released over the last 12 hours: 10 points are free 6 hours before the reset.
    assert.strictEqual(
      notBefore(pace([weekly(90)], { reservePercent: 20 })),
      NOW_MS + 3.5 * DAY - 6 * HOUR + MINUTE,
    );
    assert.strictEqual(
      notBefore(pace([weekly(85)], { reservePercent: 20, burnFirst: true })),
      NOW_MS + 3.5 * DAY - 9 * HOUR + MINUTE,
    );
  });

  it("a full window clears at its reset", () => {
    assert.strictEqual(notBefore(pace([weekly(100)])), NOW_MS + 3.5 * DAY);
    assert.strictEqual(
      notBefore(pace([weekly(100)], { reservePercent: 20, burnFirst: true })),
      NOW_MS + 3.5 * DAY,
    );
  });

  it("two windows ahead: the later of the two", () => {
    assert.strictEqual(notBefore(pace([session(70)])), NOW_MS + 45 * MINUTE + MINUTE);
    assert.strictEqual(notBefore(pace([session(70), weekly(60)])), NOW_MS + 504 * MINUTE + MINUTE);
  });

  it("no reset time: not known", () => {
    const result = pace([open(100)], { burnFirst: true });
    assert.strictEqual(result.verdict, "ahead");
    assert.isNull(notBefore(result));
  });

  it("matches the pacer: still ahead two minutes before, not ahead at the time", () => {
    let checked = 0;
    // A list that leaves the weekly window out paces it evenly though burnFirst is on.
    const burnModes = [
      { burnFirst: false },
      { burnFirst: true },
      { burnFirst: true, burnFirstWindows: ["weekly"] },
      { burnFirst: true, burnFirstWindows: ["session", "monthly"] },
    ] as const;
    for (const burnMode of burnModes) {
      const burnFirst = JSON.stringify(burnMode);
      for (const reservePercent of [0, 10, 30]) {
        for (const resetInMs of [HOUR, 5 * HOUR, 13 * HOUR, 2 * DAY, 3.5 * DAY, 6 * DAY]) {
          for (let used = 3; used <= 100; used += 7) {
            const live = provider(MAIN, [weekly(used, resetInMs)]);
            const pacing = { reservePercent, ...burnMode };
            const now = paceOfProvider(live, { pacing });
            if (now.verdict !== "ahead") continue;
            const clearsAt = notBefore(now);
            const label = `used ${used}, reset in ${resetInMs / HOUR}h, reserve ${reservePercent}, burnFirst ${burnFirst}`;
            assert.isNotNull(clearsAt, label);
            assert.isAtMost(clearsAt!, NOW_MS + resetInMs, label);
            assert.isAbove(clearsAt!, NOW_MS, label);
            assert.notStrictEqual(
              paceOfProvider(live, { pacing, nowMs: clearsAt! }).verdict,
              "ahead",
              `${label}: at the time`,
            );
            if (clearsAt! - 2 * MINUTE > NOW_MS) {
              assert.strictEqual(
                paceOfProvider(live, { pacing, nowMs: clearsAt! - 2 * MINUTE }).verdict,
                "ahead",
                `${label}: two minutes before`,
              );
            }
            checked += 1;
          }
        }
      }
    }
    assert.isAbove(checked, 160);
  });
});

describe("UsagePacingGate switchCandidates", () => {
  const current = provider(MAIN, [weekly(60)], { email: "main@example.com" });
  const candidatesOf = (
    others: ReadonlyArray<ServerProvider>,
    paces?: ReadonlyArray<InstancePace>,
  ) =>
    switchCandidates({
      current,
      providers: [current, ...others],
      paces: paces ?? others.map((other) => paceOfProvider(other)),
      nowMs: NOW_MS,
    });

  it("most room first", () => {
    const some = provider(SECOND, [weekly(45)], { email: "second@example.com" });
    const most = provider(THIRD, [weekly(10)], { email: "third@example.com" });
    assert.deepStrictEqual(candidatesOf([some, most]), [
      { instanceId: THIRD, headroomPercent: 40 },
      { instanceId: SECOND, headroomPercent: 5 },
    ]);
  });

  it("with an order: only accounts in it, first to last, whatever their room (#881)", () => {
    const some = provider(SECOND, [weekly(45)], { email: "second@example.com" });
    const most = provider(THIRD, [weekly(10)], { email: "third@example.com" });
    const inOrder = (order: ReadonlyArray<ProviderInstanceId>) =>
      switchCandidates({
        current,
        providers: [current, some, most],
        paces: [some, most].map((other) => paceOfProvider(other)),
        nowMs: NOW_MS,
        order,
      }).map((candidate) => candidate.instanceId);
    assert.deepStrictEqual(inOrder([SECOND, THIRD]), [SECOND, THIRD]);
    assert.deepStrictEqual(inOrder([MAIN, SECOND]), [SECOND]);
    assert.deepStrictEqual(inOrder([]), []);
  });

  it("never the same account, another provider, or the instance itself", () => {
    const sameLogin = provider(SECOND, [weekly(10)], { email: "Main@Example.com" });
    const otherDriver = provider(THIRD, [weekly(10)], { driver: CODEX, email: "x@example.com" });
    assert.deepStrictEqual(candidatesOf([sameLogin, otherDriver, current]), []);
  });

  it("an account whose login is not known is its own account", () => {
    const noLogin = provider(SECOND, [weekly(10)]);
    assert.deepStrictEqual(candidatesOf([noLogin]), [{ instanceId: SECOND, headroomPercent: 40 }]);
  });

  it("never one that is ahead, unknown, marked noLimits, or without a pace", () => {
    const second = provider(SECOND, [weekly(10)], { email: "second@example.com" });
    assert.deepStrictEqual(candidatesOf([second], []), []);
    assert.deepStrictEqual(
      candidatesOf([second], [paceOfProvider(second, { pacing: { noLimits: true } })]),
      [],
    );
    for (const reason of REASONS) {
      assert.deepStrictEqual(candidatesOf([second], [unknownPace(reason, SECOND)]), [], reason);
    }
    const ahead = provider(SECOND, [weekly(70)], { email: "second@example.com" });
    assert.deepStrictEqual(candidatesOf([ahead]), []);
  });
});

const effort = (
  extra?: Partial<Extract<ProviderOptionDescriptor, { type: "select" }>>,
): ProviderOptionDescriptor => ({
  id: "effort",
  label: "Effort",
  type: "select",
  options: [
    { id: "low", label: "Low" },
    { id: "medium", label: "Medium" },
    { id: "high", label: "High", isDefault: true },
  ],
  ...extra,
});
const fastMode: ProviderOptionDescriptor = { id: "fastMode", label: "Fast", type: "boolean" };

describe("UsagePacingGate effortStep", () => {
  const stepOf = (input: Partial<Parameters<typeof effortStep>[0]>) =>
    effortStep({
      descriptors: [fastMode, effort()],
      options: undefined,
      lowerEffort: {},
      ...input,
    });

  it("nothing listed: no step (the default)", () => {
    assert.isUndefined(stepOf({ options: [{ id: "effort", value: "high" }] }));
  });

  it("the task's own level decides", () => {
    assert.deepStrictEqual(
      stepOf({ options: [{ id: "effort", value: "high" }], lowerEffort: { high: "medium" } }),
      { optionId: "effort", from: "high", to: "medium" },
    );
    assert.isUndefined(
      stepOf({ options: [{ id: "effort", value: "low" }], lowerEffort: { high: "medium" } }),
    );
  });

  it("no level given: the model's current one, else its default", () => {
    assert.deepStrictEqual(stepOf({ lowerEffort: { high: "low" } }), {
      optionId: "effort",
      from: "high",
      to: "low",
    });
    assert.deepStrictEqual(
      stepOf({
        descriptors: [effort({ currentValue: "medium" })],
        lowerEffort: { medium: "low", high: "low" },
      }),
      { optionId: "effort", from: "medium", to: "low" },
    );
    const noDefault = effort({ options: [{ id: "low", label: "Low" }] });
    assert.isUndefined(stepOf({ descriptors: [noDefault], lowerEffort: { high: "low" } }));
  });

  it("a level listed to itself is a step to itself", () => {
    assert.deepStrictEqual(stepOf({ lowerEffort: { high: "high" } }), {
      optionId: "effort",
      from: "high",
      to: "high",
    });
  });

  it("a level the model does not offer: no step", () => {
    assert.isUndefined(stepOf({ lowerEffort: { high: "minimal" } }));
  });

  it("finds the effort control by its role or its usual ids only", () => {
    const lowerEffort = { high: "low" };
    const thought = effort({ id: "thought_level", role: "reasoning" });
    assert.strictEqual(stepOf({ descriptors: [thought], lowerEffort })?.optionId, "thought_level");
    const reasoning = effort({ id: "reasoningEffort" });
    assert.strictEqual(
      stepOf({ descriptors: [reasoning], lowerEffort })?.optionId,
      "reasoningEffort",
    );
    assert.isUndefined(stepOf({ descriptors: [effort({ id: "verbosity" })], lowerEffort }));
    assert.isUndefined(stepOf({ descriptors: [fastMode], lowerEffort }));
    assert.isUndefined(stepOf({ descriptors: undefined, lowerEffort }));
  });

  it("a key such as constructor is not a listed level", () => {
    const odd = effort({ options: [{ id: "constructor", label: "Odd", isDefault: true }] });
    assert.isUndefined(stepOf({ descriptors: [odd], lowerEffort: {} }));
  });
});

interface Target {
  readonly on: ProviderInstanceId;
}

describe("UsagePacingGate decide", () => {
  const main = (windows: ReadonlyArray<ServerProviderUsageWindow>) =>
    provider(MAIN, windows, { email: "main@example.com" });
  const second = (windows: ReadonlyArray<ServerProviderUsageWindow>) =>
    provider(SECOND, windows, { email: "second@example.com" });
  const third = (windows: ReadonlyArray<ServerProviderUsageWindow>) =>
    provider(THIRD, windows, { email: "third@example.com" });

  const run = (
    providers: ReadonlyArray<ServerProvider>,
    extra?: Partial<GateInput<Target, never>> & {
      readonly paces?: Readonly<Record<string, InstancePace | undefined>>;
      readonly pacing?: Partial<UsagePacingInstanceSettings>;
      readonly cannotRunOn?: ReadonlyArray<ProviderInstanceId>;
      /** Refused only for lack of a folder scan, which `enforce` would run first. */
      readonly scanFirstOn?: ReadonlyArray<ProviderInstanceId>;
    },
  ) => {
    const calls = {
      paceOf: [] as Array<ProviderInstanceId>,
      targetOn: [] as Array<ProviderInstanceId>,
    };
    const { paces, pacing, cannotRunOn, scanFirstOn, ...input } = extra ?? {};
    return decide<Target, never>({
      mode: "enforce",
      lowerEffort: {},
      nowMs: NOW_MS,
      instanceId: MAIN,
      pinned: false,
      providers,
      descriptors: [effort()],
      options: undefined,
      paceOf: (instanceId) =>
        Effect.sync(() => {
          calls.paceOf.push(instanceId);
          if (paces !== undefined && Object.hasOwn(paces, instanceId)) return paces[instanceId];
          const live = providers.find((entry) => entry.instanceId === instanceId);
          return paceOfProvider(live, {
            instanceId,
            ...(instanceId === MAIN && pacing !== undefined ? { pacing } : {}),
          });
        }),
      targetOn: (instanceId) =>
        Effect.sync(() => {
          calls.targetOn.push(instanceId);
          if (scanFirstOn?.includes(instanceId) === true) {
            return { cannot: "it has no current scan of this folder", wouldScan: true };
          }
          return cannotRunOn?.includes(instanceId) === true
            ? { cannot: "it does not list this model" }
            : { target: { on: instanceId } };
        }),
      ...input,
    }).pipe(Effect.map((outcome) => ({ outcome, calls })));
  };

  const noteOf = (outcome: GateOutcome<Target>) =>
    outcome.action === "hold" ? outcome.message : (outcome.note ?? "");

  const MODES = ["advise", "enforce"] as const;

  it.effect("off: passes without reading a pace or a target", () =>
    Effect.gen(function* () {
      const { outcome, calls } = yield* run([main([weekly(100)]), second([weekly(10)])], {
        mode: "off",
      });
      assert.deepStrictEqual(outcome, { action: "pass" });
      assert.deepStrictEqual(calls, { paceOf: [], targetOn: [] });
    }),
  );

  it.effect.each(MODES)("%s: room passes without a note, and no other account is read", (mode) =>
    Effect.gen(function* () {
      for (const windows of [[weekly(40)], [weekly(52)]]) {
        const { outcome, calls } = yield* run([main(windows), second([weekly(10)])], { mode });
        assert.deepStrictEqual(outcome, { action: "pass" });
        assert.deepStrictEqual(calls, { paceOf: [MAIN], targetOn: [] });
      }
    }),
  );

  it.effect.each(MODES)(
    "%s: noLimits passes on purpose, without a note, whatever the usage",
    (mode) =>
      Effect.gen(function* () {
        const { outcome, calls } = yield* run([main([weekly(100)]), second([weekly(10)])], {
          mode,
          pacing: { noLimits: true },
        });
        assert.deepStrictEqual(outcome, { action: "pass" });
        assert.deepStrictEqual(calls, { paceOf: [MAIN], targetOn: [] });
      }),
  );

  it.effect.each(MODES)(
    "%s: every other unknown reason passes with a note that names it, never a stop",
    (mode) =>
      Effect.gen(function* () {
        for (const reason of REASONS.filter((entry) => entry !== "noLimits")) {
          const { outcome, calls } = yield* run([main([weekly(100)]), second([weekly(10)])], {
            mode,
            paces: { [MAIN]: unknownPace(reason) },
          });
          assert.strictEqual(outcome.action, "pass", reason);
          assert.include(noteOf(outcome), `is not known (${reason})`);
          assert.include(noteOf(outcome), "was not paced");
          assert.deepStrictEqual(calls, { paceOf: [MAIN], targetOn: [] });
        }
      }),
  );

  it.effect.each(MODES)("%s: a pace that cannot be read passes with a note", (mode) =>
    Effect.gen(function* () {
      const { outcome } = yield* run([main([weekly(100)])], {
        mode,
        paces: { [MAIN]: undefined },
      });
      assert.strictEqual(outcome.action, "pass");
      assert.include(noteOf(outcome), "could not be read");
    }),
  );

  it.effect.each(MODES)("%s: an instance that is not configured passes with a note", (mode) =>
    Effect.gen(function* () {
      const { outcome } = yield* run([second([weekly(10)])], { mode });
      assert.strictEqual(outcome.action, "pass");
      assert.include(noteOf(outcome), "is not known (noInstance)");
    }),
  );

  it.effect("enforce, ahead: runs on the account with the most room", () =>
    Effect.gen(function* () {
      const { outcome, calls } = yield* run([
        main([weekly(60)]),
        second([weekly(45)]),
        third([weekly(10)]),
      ]);
      assert.strictEqual(outcome.action, "switch");
      if (outcome.action !== "switch") return;
      assert.deepStrictEqual(outcome.target, { on: THIRD });
      assert.include(
        outcome.note,
        "claude_main is ahead of its usage pace (Weekly 60% used, target 50%)",
      );
      assert.include(outcome.note, "runs on claude_third");
      assert.deepStrictEqual(calls.targetOn, [THIRD]);
    }),
  );

  it.effect("enforce, ahead and hard: still moves to an account with room", () =>
    Effect.gen(function* () {
      const { outcome } = yield* run([main([weekly(100)]), second([weekly(45)])]);
      assert.strictEqual(outcome.action, "switch");
    }),
  );

  it.effect("enforce, ahead: an account the task cannot run on is passed over", () =>
    Effect.gen(function* () {
      const providers = [main([weekly(60)]), second([weekly(45)]), third([weekly(10)])];
      const next = yield* run(providers, { cannotRunOn: [THIRD] });
      assert.deepStrictEqual(next.outcome.action === "switch" ? next.outcome.target : undefined, {
        on: SECOND,
      });
      assert.deepStrictEqual(next.calls.targetOn, [THIRD, SECOND]);
      // The reply names each account with room and why it cannot run the task, not "no room".
      const none = yield* run(providers, { cannotRunOn: [THIRD, SECOND] });
      assert.strictEqual(none.outcome.action, "hold");
      assert.include(
        noteOf(none.outcome),
        "No other account of this provider can run it (claude_third has room, but it does not " +
          "list this model; claude_second has room, but it does not list this model).",
      );
      assert.notInclude(noteOf(none.outcome), "has room.");
      const lower = yield* run(providers, {
        cannotRunOn: [THIRD, SECOND],
        lowerEffort: { high: "medium" },
      });
      assert.strictEqual(lower.outcome.action, "lowerEffort");
      assert.include(noteOf(lower.outcome), "no other account of this provider can run it (");
    }),
  );

  it.effect(
    "enforce, ahead: never moves to an account that is ahead, unknown or another provider",
    () =>
      Effect.gen(function* () {
        const { outcome, calls } = yield* run([
          main([weekly(60)]),
          second([weekly(70)]),
          third([open(1)]),
          provider(ProviderInstanceId.make("codex"), [weekly(1)], { driver: CODEX }),
        ]);
        assert.strictEqual(outcome.action, "hold");
        assert.deepStrictEqual(calls.targetOn, []);
        assert.deepStrictEqual(calls.paceOf, [MAIN, SECOND, THIRD]);
      }),
  );

  it.effect(
    "enforce, ahead, instance named by the caller: held, naming the account with room",
    () =>
      Effect.gen(function* () {
        const { outcome } = yield* run([main([weekly(60)]), second([weekly(45)])], {
          pinned: true,
          lowerEffort: { high: "low" },
        });
        assert.strictEqual(outcome.action, "hold");
        assert.include(
          noteOf(outcome),
          "claude_second has room: pass it as target.providerInstanceId",
        );
      }),
  );

  it.effect.each(MODES)(
    "%s, ahead, with an account order: moves only to an account in it, first to last (#881)",
    (mode) =>
      Effect.gen(function* () {
        // claude_third has the most room but is not in the order; claude_second is.
        const providers = [main([weekly(60)]), second([weekly(45)]), third([weekly(10)])];
        const { outcome, calls } = yield* run(providers, { mode, order: [MAIN, SECOND] });
        if (mode === "enforce") {
          assert.deepStrictEqual(outcome.action === "switch" ? outcome.target : undefined, {
            on: SECOND,
          });
        } else {
          assert.strictEqual(outcome.action, "pass");
          assert.include(noteOf(outcome), "claude_second has room");
        }
        assert.notInclude(noteOf(outcome), "claude_third");
        // An account outside the order is not even read.
        assert.deepStrictEqual(calls.paceOf, [MAIN, SECOND]);
        assert.deepStrictEqual(calls.targetOn, [SECOND]);
        // The order wins over room: both have room, the first one in the order takes the task.
        const ordered = yield* run(providers, { mode, order: [SECOND, THIRD] });
        assert.deepStrictEqual(ordered.calls.targetOn, [SECOND]);
        const reversed = yield* run(providers, { mode, order: [THIRD, SECOND] });
        assert.deepStrictEqual(reversed.calls.targetOn, [THIRD]);
      }),
  );

  it.effect.each(MODES)(
    "%s, ahead, an order that names only another provider's accounts reads as no order (#881)",
    (mode) =>
      Effect.gen(function* () {
        // The order lists only Codex accounts; this Claude task moves as it would with no order.
        const codexA = ProviderInstanceId.make("codex_a");
        const codexB = ProviderInstanceId.make("codex_b");
        const providers = [
          main([weekly(60)]),
          second([weekly(45)]),
          third([weekly(10)]),
          provider(codexA, [weekly(1)], { driver: CODEX, email: "a@example.com" }),
          provider(codexB, [weekly(1)], { driver: CODEX, email: "b@example.com" }),
        ];
        const { outcome, calls } = yield* run(providers, { mode, order: [codexA, codexB] });
        if (mode === "enforce") {
          assert.deepStrictEqual(outcome.action === "switch" ? outcome.target : undefined, {
            on: THIRD,
          });
        } else {
          assert.strictEqual(outcome.action, "pass");
          assert.include(noteOf(outcome), "claude_third has room");
        }
        assert.deepStrictEqual(calls.paceOf, [MAIN, SECOND, THIRD]);
        assert.deepStrictEqual(calls.targetOn, [THIRD]);
        // No room on this provider: worded as with no order, not as the order's.
        const none = yield* run([main([weekly(60)]), ...providers.slice(3)], {
          mode,
          order: [codexA],
        });
        assert.include(noteOf(none.outcome), "o other account of this provider has room");
        // An unknown id is not another provider's account: it still keeps the task in the order.
        const unknown = yield* run(providers, {
          mode,
          order: [codexA, ProviderInstanceId.make("gone")],
        });
        assert.include(noteOf(unknown.outcome), "o other account in the account order has room");
      }),
  );

  it.effect(
    "enforce, ahead, an account order with no other account with room: never past it (#881)",
    () =>
      Effect.gen(function* () {
        const providers = [main([weekly(60)]), second([weekly(10)])];
        for (const order of [[], [MAIN], [ProviderInstanceId.make("gone")]]) {
          const { outcome, calls } = yield* run(providers, { order });
          assert.strictEqual(outcome.action, "hold", JSON.stringify(order));
          // [] and [MAIN] name only ids the server has: nothing follows "has room".
          assert.include(
            noteOf(outcome),
            order.length === 0 || order[0] === MAIN
              ? "No other account in the account order has room."
              : "No other account in the account order has room (",
            JSON.stringify(order),
          );
          assert.notInclude(noteOf(outcome), "claude_second");
          assert.deepStrictEqual(calls.targetOn, []);
          // With no way out in the order, the owner's lower effort applies, as with no room.
          const lower = yield* run(providers, { order, lowerEffort: { high: "medium" } });
          assert.strictEqual(lower.outcome.action, "lowerEffort");
          assert.include(noteOf(lower.outcome), "no other account in the account order has room");
        }
        // Accounts in the order that cannot run the task are named as the order's.
        const cannot = yield* run(providers, { order: [SECOND], cannotRunOn: [SECOND] });
        assert.include(
          noteOf(cannot.outcome),
          "No other account in the account order can run it (claude_second has room, but it does not list this model).",
        );
        // A caller that named its instance hears only of an account T3 would pick itself.
        const pinned = yield* run([...providers, third([weekly(10)])], {
          pinned: true,
          order: [THIRD],
        });
        assert.include(noteOf(pinned.outcome), "claude_third has room: pass it");
        assert.notInclude(noteOf(pinned.outcome), "claude_second");
        // It is told the list is the order's, so it knows other accounts may have room too.
        assert.include(
          noteOf(pinned.outcome),
          "Only accounts in the account order are named here; one outside it may still have room.",
        );
        const pinnedNone = yield* run(providers, { pinned: true, order: [] });
        assert.include(noteOf(pinnedNone.outcome), "Only accounts in the account order are named");
        // A caller that did not name its instance is not told: T3 picks only from the order.
        assert.notInclude(noteOf(cannot.outcome), "Only accounts in the account order");
      }),
  );

  it.effect.each(MODES)(
    "%s, ahead, an order with ids the server lacks: the reply names them (#1257)",
    (mode) =>
      Effect.gen(function* () {
        const gone = ProviderInstanceId.make("gone");
        const providers = [main([weekly(60)]), second([weekly(10)])];
        const named = "(the account order also names gone, which this server has no account for)";
        const held = yield* run(providers, { mode, order: [gone] });
        assert.include(
          noteOf(held.outcome),
          `No other account in the account order has room ${named}.`,
        );
        const lower = yield* run(providers, {
          mode,
          order: [gone],
          lowerEffort: { high: "medium" },
        });
        assert.include(
          noteOf(lower.outcome),
          `no other account in the account order has room ${named}`,
        );
        // Every id the server has: nothing extra is said.
        const known = yield* run(providers, { mode, order: [MAIN] });
        assert.notInclude(noteOf(known.outcome), "which this server has no account for");
      }),
  );

  it.effect.each(MODES)(
    "%s, ahead, a named instance at a lower effort hears the list is the order's (#1257)",
    (mode) =>
      Effect.gen(function* () {
        const providers = [main([weekly(60)]), second([weekly(10)])];
        const note =
          "Only accounts in the account order are named here; one outside it may still have room.";
        const lowered = yield* run(providers, {
          mode,
          pinned: true,
          order: [],
          lowerEffort: { high: "medium" },
        });
        if (mode === "enforce") assert.strictEqual(lowered.outcome.action, "lowerEffort");
        assert.include(noteOf(lowered.outcome), note);
        const asIs = yield* run(providers, {
          mode,
          pinned: true,
          order: [],
          lowerEffort: { high: "high" },
        });
        assert.include(noteOf(asIs.outcome), note);
        // Not named, or no order: not told.
        const free = yield* run(providers, { mode, order: [], lowerEffort: { high: "medium" } });
        assert.notInclude(noteOf(free.outcome), "Only accounts in the account order");
        const none = yield* run([main([weekly(60)])], {
          mode,
          pinned: true,
          lowerEffort: { high: "medium" },
        });
        assert.notInclude(noteOf(none.outcome), "Only accounts in the account order");
      }),
  );

  it.effect("enforce, over the even pace, no room elsewhere: the effort the owner listed", () =>
    Effect.gen(function* () {
      const { outcome } = yield* run([main([weekly(60)])], { lowerEffort: { high: "medium" } });
      assert.strictEqual(outcome.action, "lowerEffort");
      if (outcome.action !== "lowerEffort") return;
      assert.deepStrictEqual(outcome.step, { optionId: "effort", from: "high", to: "medium" });
      assert.include(outcome.note, "effort medium instead of high");
    }),
  );

  it.effect(
    "enforce, over the even pace: a level listed to itself runs as asked, with a note",
    () =>
      Effect.gen(function* () {
        const { outcome } = yield* run([main([weekly(60)])], {
          options: [{ id: "effort", value: "low" }],
          lowerEffort: { high: "medium", low: "low" },
        });
        assert.strictEqual(outcome.action, "pass");
        assert.include(noteOf(outcome), "lets effort low run");
      }),
  );

  it.effect("enforce, in the reserve or full: effort is never the way out", () =>
    Effect.gen(function* () {
      for (const [windows, pacing] of [
        [[weekly(100)], {}],
        [[weekly(85)], { reservePercent: 20 }],
      ] as const) {
        const { outcome } = yield* run([main(windows)], { lowerEffort: { high: "low" }, pacing });
        assert.strictEqual(outcome.action, "hold");
      }
    }),
  );

  it.effect("enforce, ahead, nothing else: held, with the earliest time it can clear", () =>
    Effect.gen(function* () {
      const { outcome } = yield* run([main([weekly(60)])]);
      assert.deepStrictEqual(outcome, {
        action: "hold",
        message:
          "Usage pacing held this task: claude_main is ahead of its usage pace (Weekly 60% used, target 50%). " +
          "No other account of this provider has room. " +
          `With nothing more spent it clears at ${at(505 * MINUTE)} at the earliest; ask again then.`,
        notBefore: at(505 * MINUTE),
      });
    }),
  );

  it.effect("enforce, ahead, no reset time: held without a time", () =>
    Effect.gen(function* () {
      const { outcome } = yield* run([main([open(100)])], { pacing: { burnFirst: true } });
      assert.strictEqual(outcome.action, "hold");
      if (outcome.action !== "hold") return;
      assert.isNull(outcome.notBefore);
      assert.include(outcome.message, "Its reset time is not known; ask again later.");
    }),
  );

  it.effect("advise: says what enforce would do and always passes", () =>
    Effect.gen(function* () {
      const cases: ReadonlyArray<readonly [ReturnType<typeof run>, string]> = [
        [
          run([main([weekly(60)]), second([weekly(45)])], { mode: "advise" }),
          "would run this task there",
        ],
        [
          run([main([weekly(60)]), second([weekly(45)])], { mode: "advise", pinned: true }),
          '"enforce" would hold this task',
        ],
        [
          run([main([weekly(60)])], { mode: "advise", lowerEffort: { high: "medium" } }),
          "would run this task at effort medium instead of high",
        ],
        [run([main([weekly(100)])], { mode: "advise" }), '"enforce" would hold this task'],
      ];
      for (const [decided, text] of cases) {
        const { outcome } = yield* decided;
        assert.strictEqual(outcome.action, "pass", text);
        assert.include(noteOf(outcome), text);
        assert.include(noteOf(outcome), "Usage pacing (advice only, the task runs as asked)");
      }
    }),
  );

  describe("exemptions (#1638)", () => {
    const LENS = { exempt: true, why: "lens reviewer of #12 at abc1234, usagePacingExempt.lenses" };
    /** The exemption as the gate asks for it, counting how often it is read. */
    const asked = (answer: { exempt: boolean; why: string } | undefined) => {
      const reads = { count: 0 };
      return {
        reads,
        exemption: Effect.sync(() => {
          reads.count += 1;
          return answer;
        }),
      };
    };

    it.effect("enforce, held otherwise: an exempt start runs as asked, saying exempt (why)", () =>
      Effect.gen(function* () {
        const { exemption } = asked(LENS);
        const { outcome } = yield* run([main([weekly(60)])], {
          exemption,
          lowerEffort: { high: "medium" },
        });
        assert.strictEqual(outcome.action, "pass");
        assert.include(noteOf(outcome), `exempt (${LENS.why}), so this task runs as asked`);
        assert.include(noteOf(outcome), "its usage still counted in the pace");
      }),
    );

    it.effect("advise reports what enforce would exempt", () =>
      Effect.gen(function* () {
        const { exemption } = asked(LENS);
        const { outcome } = yield* run([main([weekly(60)])], { mode: "advise", exemption });
        assert.strictEqual(outcome.action, "pass");
        assert.include(noteOf(outcome), "Usage pacing (advice only, the task runs as asked)");
        assert.include(noteOf(outcome), `exempt (${LENS.why}), so "enforce" would run it as asked`);
      }),
    );

    it.effect.each(MODES)("%s: not exempt is held as before, and says why", (mode) =>
      Effect.gen(function* () {
        const { exemption } = asked({ exempt: false, why: "#8 carries none of the labels" });
        const { outcome } = yield* run([main([weekly(60)])], { mode, exemption });
        assert.strictEqual(outcome.action, mode === "enforce" ? "hold" : "pass");
        assert.include(noteOf(outcome), "Not exempt: #8 carries none of the labels.");
      }),
    );

    it.effect("an exemption does not reach into the owner's reserve", () =>
      Effect.gen(function* () {
        const { exemption } = asked(LENS);
        const { outcome } = yield* run([main([weekly(85)])], {
          exemption,
          pacing: { reservePercent: 20 },
        });
        assert.strictEqual(outcome.action, "hold");
        assert.include(noteOf(outcome), "but an exemption does not reach into the reserve");
      }),
    );

    it.effect("read only when the task would be held: not with room or a move", () =>
      Effect.gen(function* () {
        const roomy = asked(LENS);
        yield* run([main([weekly(40)])], { exemption: roomy.exemption });
        const moved = asked(LENS);
        const { outcome } = yield* run([main([weekly(60)]), second([weekly(10)])], {
          exemption: moved.exemption,
        });
        assert.strictEqual(outcome.action, "switch");
        assert.deepStrictEqual([roomy.reads.count, moved.reads.count], [0, 0]);
      }),
    );

    it.effect("no exemption to say: today's hold, word for word", () =>
      Effect.gen(function* () {
        const before = yield* run([main([weekly(60)])]);
        const { outcome } = yield* run([main([weekly(60)])], {
          exemption: asked(undefined).exemption,
        });
        assert.deepStrictEqual(outcome, before.outcome);
      }),
    );
  });
});

describe("UsagePacingGate decide, advice before a folder scan (#616)", () => {
  const main = (windows: ReadonlyArray<ServerProviderUsageWindow>) =>
    provider(MAIN, windows, { email: "main@example.com" });
  const second = (windows: ReadonlyArray<ServerProviderUsageWindow>) =>
    provider(SECOND, windows, { email: "second@example.com" });
  const third = (windows: ReadonlyArray<ServerProviderUsageWindow>) =>
    provider(THIRD, windows, { email: "third@example.com" });
  const advise = (
    providers: ReadonlyArray<ServerProvider>,
    {
      scanFirstOn,
      ...extra
    }: Partial<GateInput<Target, never>> & {
      readonly scanFirstOn?: ReadonlyArray<ProviderInstanceId>;
    },
  ) =>
    decide<Target, never>({
      mode: "advise",
      lowerEffort: {},
      nowMs: NOW_MS,
      instanceId: MAIN,
      pinned: false,
      providers,
      descriptors: [effort()],
      options: undefined,
      paceOf: (instanceId) =>
        Effect.sync(() =>
          paceOfProvider(
            providers.find((entry) => entry.instanceId === instanceId),
            { instanceId },
          ),
        ),
      targetOn: (instanceId) =>
        Effect.succeed(
          scanFirstOn?.includes(instanceId) === true
            ? { cannot: "it has no current scan of this folder", wouldScan: true }
            : { target: { on: instanceId } },
        ),
      ...extra,
    });
  const noteOf = (outcome: GateOutcome<Target>) =>
    outcome.action === "hold" ? outcome.message : (outcome.note ?? "");

  it.effect("says that enforce would scan first, and what it would do either way", () =>
    Effect.gen(function* () {
      const ahead = main([weekly(60)]);
      const cases: ReadonlyArray<readonly [Effect.Effect<GateOutcome<Target>>, string]> = [
        // Would hold: the scan may switch it.
        [
          advise([ahead, second([weekly(10)])], { scanFirstOn: [SECOND] }),
          '"enforce" would first scan this folder for claude_second: if it lists the model and the task can run there, it would run this task on claude_second; if not, it would hold this task.',
        ],
        // Would lower the effort: the scan may switch it.
        [
          advise([ahead, second([weekly(10)])], {
            scanFirstOn: [SECOND],
            lowerEffort: { high: "medium" },
          }),
          "if not, it would run this task at effort medium instead of high (usagePacingLowerEffort setting).",
        ],
        // The owner lets this effort run: the scan may still switch it.
        [
          advise([ahead, second([weekly(10)])], {
            scanFirstOn: [SECOND],
            lowerEffort: { high: "high" },
          }),
          'lets effort high run. "enforce" would first scan this folder for claude_second: if it lists the model and the task can run there, it would run this task on claude_second; if not, it would run it as asked.',
        ],
        // Another account can run it: the one with more room is scanned first.
        [
          advise([ahead, second([weekly(10)]), third([weekly(30)])], { scanFirstOn: [SECOND] }),
          'claude_third has room; "enforce" would first scan this folder for claude_second: if it lists the model and the task can run there, it would run this task on claude_second; if not, it would run this task on claude_third.',
        ],
        // Two to scan.
        [
          advise([ahead, second([weekly(10)]), third([weekly(30)])], {
            scanFirstOn: [SECOND, THIRD],
          }),
          "for claude_second, claude_third: if one lists the model and the task can run there, it would run this task on the first of them where it can; if not, it would hold this task.",
        ],
        // A named instance: a scan only picks the reason for the hold.
        [
          advise([ahead, second([weekly(10)])], { scanFirstOn: [SECOND], pinned: true }),
          '"enforce" would first scan this folder for claude_second, then hold this task either way.',
        ],
        // A named instance with a lower effort allowed: the scan picks hold or effort.
        [
          advise([ahead, second([weekly(10)])], {
            scanFirstOn: [SECOND],
            pinned: true,
            lowerEffort: { high: "medium" },
          }),
          "if it lists the model and the task can run there, it would hold this task; if not, it would run this task at effort medium",
        ],
      ];
      for (const [decided, text] of cases) {
        const outcome = yield* decided;
        assert.strictEqual(outcome.action, "pass", text);
        assert.include(noteOf(outcome), text);
      }
      // Without a scan to run, the advice is as before.
      const plain = yield* advise([ahead, second([weekly(10)])], {});
      assert.include(noteOf(plain), 'claude_second has room; "enforce" would run this task there.');
      assert.notInclude(noteOf(plain), "scan");
    }),
  );

  it.effect("enforce ignores the mark: it scanned already", () =>
    Effect.gen(function* () {
      const ahead = main([weekly(60)]);
      const outcome = yield* advise([ahead, second([weekly(10)])], {
        mode: "enforce",
        scanFirstOn: [SECOND],
      });
      assert.strictEqual(outcome.action, "hold");
      assert.notInclude(noteOf(outcome), "would first scan");
      // The note both modes share: the owner lets this effort run.
      const runs = yield* advise([ahead, second([weekly(10)])], {
        mode: "enforce",
        scanFirstOn: [SECOND],
        lowerEffort: { high: "high" },
      });
      assert.strictEqual(runs.action, "pass");
      assert.include(noteOf(runs), "The usagePacingLowerEffort setting lets effort high run.");
      assert.notInclude(noteOf(runs), "would first scan");
      assert.notInclude(noteOf(runs), '"enforce"');
      // A lower effort.
      const lowered = yield* advise([ahead, second([weekly(10)])], {
        mode: "enforce",
        scanFirstOn: [SECOND],
        lowerEffort: { high: "medium" },
      });
      assert.strictEqual(lowered.action, "lowerEffort");
      assert.notInclude(noteOf(lowered), "would first scan");
    }),
  );
});

describe("UsagePacingGate settings", () => {
  const decode = Schema.decodeUnknownSync(ServerSettings);
  const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);

  it("defaults to advise and no lower-effort map when absent from the file", () => {
    const settings = decode({});
    assert.strictEqual(settings.usagePacingGate, "advise");
    assert.deepStrictEqual(settings.usagePacingLowerEffort, {});
    assert.strictEqual(DEFAULT_SERVER_SETTINGS.usagePacingGate, "advise");
  });

  it("a mode that is not one of the three is refused, not read as on", () => {
    assert.throws(() => decode({ usagePacingGate: "on" }));
    assert.throws(() => decodePatch({ usagePacingGate: "strict" }));
  });

  it("a patch of the mode keeps the effort list; a patch of the list replaces it whole", () => {
    const stored = applyServerSettingsPatch(
      DEFAULT_SERVER_SETTINGS,
      decodePatch({
        usagePacingGate: "enforce",
        usagePacingLowerEffort: { xhigh: "high", high: "medium" },
      }),
    );
    assert.strictEqual(stored.usagePacingGate, "enforce");
    const advised = applyServerSettingsPatch(stored, decodePatch({ usagePacingGate: "advise" }));
    assert.deepStrictEqual(advised.usagePacingLowerEffort, { xhigh: "high", high: "medium" });
    const relisted = applyServerSettingsPatch(
      advised,
      decodePatch({ usagePacingLowerEffort: { high: "low" } }),
    );
    assert.deepStrictEqual(relisted.usagePacingLowerEffort, { high: "low" });
    assert.strictEqual(relisted.usagePacingGate, "advise");
    const cleared = applyServerSettingsPatch(relisted, decodePatch({ usagePacingLowerEffort: {} }));
    assert.deepStrictEqual(cleared.usagePacingLowerEffort, {});
  });
});
