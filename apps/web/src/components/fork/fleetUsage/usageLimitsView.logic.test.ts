// Fork (usage limits redesign, fork issue 2748): pure logic unit tests for 4-color pace,
// rolling 24h reset popover & midnight crossover, 300-min Session -> 5-hour naming, scoping,
// auto-hide on weekly 0%, redundant prefix stripping, hidden windows, plan overrides & shorthands.
import {
  EnvironmentId,
  ProviderDriverKind,
  ProviderInstanceId,
  type ServerProvider,
  type ServerProviderUsageWindow,
  type UsagePlanLabels,
} from "@t3tools/contracts";
import {
  collectLimitAccounts,
  collectLimitPools,
  type LimitPresentations,
} from "@t3tools/shared/usageLimits";
import { describe, expect, it } from "vite-plus/test";

import {
  deriveProviderInstanceEntries,
  resolveProviderInstanceInitials,
  sortProviderInstanceEntries,
} from "../../../providerInstances";
import {
  accountPickerInitials,
  buildAccountInstanceIdsMap,
  buildResetPopoverModel,
  computePaceInfo,
  prepareProviderPool,
  resolveAccountPlan,
  resolveAccountShorthands,
  shouldAutoHideShortWindow,
  stripRedundantWindowPrefixes,
} from "./usageLimitsView.logic";

const ENV_ID = EnvironmentId.make("env-1");
// Friday 2026-12-25 23:00:00 UTC — tests midnight crossover cleanly.
const FRI_2300_UTC = Date.parse("2026-12-25T23:00:00Z");
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;

function makeProvider(input: {
  readonly id: string;
  readonly driver: "claudeAgent" | "codex" | "antigravity";
  readonly displayName: string;
  readonly email?: string;
  readonly plan?: string;
  readonly windows: readonly ServerProviderUsageWindow[];
}): ServerProvider {
  return {
    instanceId: ProviderInstanceId.make(input.id),
    driver: ProviderDriverKind.make(input.driver),
    displayName: input.displayName,
    enabled: true,
    installed: true,
    version: "1.0.0",
    status: "ready",
    auth: {
      status: "authenticated",
      ...(input.email ? { email: input.email } : {}),
      ...(input.plan ? { label: input.plan } : {}),
    },
    checkedAt: new Date(FRI_2300_UTC).toISOString(),
    models: [],
    slashCommands: [],
    skills: [],
    usageLimits: {
      checkedAt: new Date(FRI_2300_UTC).toISOString(),
      windows: [...input.windows],
    },
  };
}

function presentationsOf(providers: readonly ServerProvider[]): LimitPresentations {
  return new Map([
    [
      ENV_ID,
      {
        entry: { target: { label: "Primary" } },
        serverConfig: { providers: [...providers] },
      },
    ],
  ]);
}

describe("computePaceInfo", () => {
  it("returns null when windowRemainingPercent is null", () => {
    expect(computePaceInfo(80, null)).toBeNull();
  });

  it("classifies the 4-color pace ramp at exact boundaries", () => {
    // ok: remaining > 0 && diff >= 5
    expect(computePaceInfo(87, 60)).toMatchObject({
      level: "ok",
      diff: 27,
      statusLabel: "Under pace",
      diffLabel: "Headroom",
      formattedDiff: "+27%",
    });
    expect(computePaceInfo(55, 50)).toMatchObject({ level: "ok", diff: 5, formattedDiff: "+5%" });

    // even: remaining > 0 && -5 < diff < 5
    expect(computePaceInfo(54, 50)).toMatchObject({
      level: "even",
      diff: 4,
      statusLabel: "On pace",
      diffLabel: "Headroom",
      formattedDiff: "+4%",
    });
    expect(computePaceInfo(50, 50)).toMatchObject({
      level: "even",
      diff: 0,
      diffLabel: "Headroom",
      formattedDiff: "0%",
    });
    expect(computePaceInfo(46, 50)).toMatchObject({
      level: "even",
      diff: -4,
      diffLabel: "Shortfall",
      formattedDiff: "−4%",
    });

    // warn: remaining > 0 && -20 <= diff <= -5
    expect(computePaceInfo(45, 50)).toMatchObject({
      level: "warn",
      diff: -5,
      statusLabel: "Burning fast",
      diffLabel: "Shortfall",
      formattedDiff: "−5%",
    });
    expect(computePaceInfo(30, 50)).toMatchObject({
      level: "warn",
      diff: -20,
      formattedDiff: "−20%",
    });

    // hot: remaining === 0 || diff < -20
    expect(computePaceInfo(29, 50)).toMatchObject({
      level: "hot",
      diff: -21,
      statusLabel: "Far ahead of pace",
      formattedDiff: "−21%",
    });
    expect(computePaceInfo(0, 5)).toMatchObject({
      level: "hot",
      diff: -5,
      statusLabel: "Depleted",
      formattedDiff: "−5%",
    });
    expect(computePaceInfo(0, 0)).toMatchObject({
      level: "hot",
      diff: 0,
      statusLabel: "Depleted",
      diffLabel: "Headroom",
      formattedDiff: "0%",
    });
  });
});

describe("buildResetPopoverModel (rolling 24h boundary & midnight crossover)", () => {
  it("keeps next-24h resets across midnight above the divider and splits 24h-72h / >=72h below", () => {
    const providers = [
      makeProvider({
        id: "work-1",
        driver: "codex",
        displayName: "Work 1",
        email: "w1@example.com",
        plan: "ChatGPT Pro 200 Subscription",
        windows: [
          {
            id: "secondary",
            kind: "weekly",
            label: "Weekly",
            usedPercent: 40,
            resetsAt: new Date(FRI_2300_UTC + 40 * MINUTE).toISOString(), // Fri 23:40 (0.67h)
          },
        ],
      }),
      makeProvider({
        id: "work-2",
        driver: "codex",
        displayName: "Work 2",
        email: "w2@example.com",
        plan: "ChatGPT Pro 200 Subscription",
        windows: [
          {
            id: "secondary",
            kind: "weekly",
            label: "Weekly",
            usedPercent: 52,
            resetsAt: new Date(FRI_2300_UTC + 110 * MINUTE).toISOString(), // Sat 00:50 (1.83h, crosses midnight!)
          },
        ],
      }),
      makeProvider({
        id: "ci-1",
        driver: "codex",
        displayName: "CI 1",
        email: "c1@example.com",
        plan: "ChatGPT Plus Subscription",
        windows: [
          {
            id: "secondary",
            kind: "weekly",
            label: "Weekly",
            usedPercent: 35,
            resetsAt: new Date(FRI_2300_UTC + 11 * HOUR + 40 * MINUTE).toISOString(), // Sat 10:40 (11.67h)
          },
        ],
      }),
      makeProvider({
        id: "ci-2",
        driver: "codex",
        displayName: "CI 2",
        email: "c2@example.com",
        plan: "ChatGPT Plus Subscription",
        windows: [
          {
            id: "secondary",
            kind: "weekly",
            label: "Weekly",
            usedPercent: 60,
            resetsAt: new Date(FRI_2300_UTC + 24 * HOUR).toISOString(), // Exactly 24.0h -> mid & day-break
          },
        ],
      }),
      makeProvider({
        id: "spare-1",
        driver: "codex",
        displayName: "Spare 1",
        email: "s1@example.com",
        plan: "ChatGPT Plus Subscription",
        windows: [
          {
            id: "secondary",
            kind: "weekly",
            label: "Weekly",
            usedPercent: 100,
            resetsAt: new Date(FRI_2300_UTC + 72 * HOUR).toISOString(), // Exactly 72.0h -> far
          },
        ],
      }),
    ];

    const [pool] = collectLimitPools(
      collectLimitAccounts(presentationsOf(providers)),
      FRI_2300_UTC,
    );
    const shorthands = resolveAccountShorthands(pool!.accounts);
    const plans = new Map(pool!.accounts.map((a) => [a.key, resolveAccountPlan(a, {})]));

    const model24 = buildResetPopoverModel(
      pool!.windows[0]!.members,
      shorthands,
      plans,
      FRI_2300_UTC,
      "24-hour",
      false,
      "UTC",
    );

    expect(model24.is12Hour).toBe(false);
    expect(model24.hasAnyPlan).toBe(true);
    expect(model24.extraResetCount).toBe(4);
    expect(
      model24.rows.map((r) => ({
        name: r.accountName,
        plan: r.plan,
        tier: r.tier,
        day: r.dayLabel,
        clock: r.clockLabel,
        beforeBreak: r.isBeforeBreak,
        dayBreak: r.isDayBreak,
      })),
    ).toEqual([
      {
        name: "Work 1",
        plan: "Pro 200",
        tier: "soon",
        day: "Today",
        clock: "23:40",
        beforeBreak: false,
        dayBreak: false,
      },
      {
        name: "Work 2",
        plan: "Pro 200",
        tier: "soon",
        day: "Sat",
        clock: "00:50",
        beforeBreak: false,
        dayBreak: false,
      },
      {
        name: "CI 1",
        plan: "Plus",
        tier: "soon",
        day: "Sat",
        clock: "10:40",
        beforeBreak: true,
        dayBreak: false,
      },
      {
        name: "CI 2",
        plan: "Plus",
        tier: "mid",
        day: "Sat",
        clock: "23:00",
        beforeBreak: false,
        dayBreak: true,
      },
      {
        name: "Spare 1",
        plan: "Plus",
        tier: "far",
        day: "Mon",
        clock: "23:00",
        beforeBreak: false,
        dayBreak: false,
      },
    ]);

    const model12 = buildResetPopoverModel(
      pool!.windows[0]!.members,
      shorthands,
      plans,
      FRI_2300_UTC,
      "12-hour",
      false,
      "UTC",
    );
    expect(model12.is12Hour).toBe(true);
    expect(model12.rows[0]!.clockLabel).toBe("11:40 PM");
    expect(model12.rows[1]!.clockLabel).toBe("12:50 AM");
  });

  it("omits extraResetCount (+N) when all accounts reset at the same timestamp", () => {
    const sharedReset = new Date(FRI_2300_UTC + 3 * HOUR).toISOString();
    const providers = [
      makeProvider({
        id: "ag-1",
        driver: "antigravity",
        displayName: "Antigravity 1",
        email: "a1@example.com",
        windows: [
          {
            id: "gemini-5h",
            kind: "session",
            label: "Gemini · 5-hour",
            usedPercent: 6,
            resetsAt: sharedReset,
            windowDurationMins: 300,
          },
        ],
      }),
      makeProvider({
        id: "ag-2",
        driver: "antigravity",
        displayName: "Antigravity 2",
        email: "a2@example.com",
        windows: [
          {
            id: "gemini-5h",
            kind: "session",
            label: "Gemini · 5-hour",
            usedPercent: 20,
            resetsAt: sharedReset,
            windowDurationMins: 300,
          },
        ],
      }),
    ];
    const [pool] = collectLimitPools(
      collectLimitAccounts(presentationsOf(providers)),
      FRI_2300_UTC,
    );
    const prepared = prepareProviderPool({
      pool: pool!,
      now: FRI_2300_UTC,
      timestampFormat: "24-hour",
      showUsed: false,
      hiddenUsageWindows: [],
      usagePlanLabels: {},
      timeZone: "UTC",
    });
    expect(prepared.windows[0]!.resetModel.extraResetCount).toBe(0);
    expect(prepared.windows[0]!.resetModel.hasAnyPlan).toBe(false);
  });
});

describe("window naming, scoping, auto-hide, prefix stripping, hidden windows, and plan overrides", () => {
  it("displays 300-minute Session windows as 5-hour while keeping non-300-minute Session windows", () => {
    const providers = [
      makeProvider({
        id: "claude-1",
        driver: "claudeAgent",
        displayName: "Account 1",
        windows: [
          {
            id: "five_hour",
            kind: "session",
            label: "Session",
            usedPercent: 20,
            windowDurationMins: 300,
          },
          {
            id: "short_session",
            kind: "session",
            label: "Session",
            usedPercent: 10,
            windowDurationMins: 120,
          },
        ],
      }),
    ];
    const [pool] = collectLimitPools(
      collectLimitAccounts(presentationsOf(providers)),
      FRI_2300_UTC,
    );
    const prepared = prepareProviderPool({
      pool: pool!,
      now: FRI_2300_UTC,
      timestampFormat: "24-hour",
      showUsed: false,
      hiddenUsageWindows: [],
      usagePlanLabels: {},
    });
    expect(prepared.windows.map((w) => w.displayLabel)).toEqual(["5-hour", "Session"]);
  });

  it.each([40, 100])("omits weekly-only Codex at %i%% used", (weeklyUsed) => {
    const providers = [
      makeProvider({
        id: "codex-1",
        driver: "codex",
        displayName: "Codex 1",
        email: "c1@example.com",
        plan: "ChatGPT Pro 100 Subscription",
        windows: [
          {
            id: "secondary",
            kind: "weekly",
            label: "Weekly",
            usedPercent: weeklyUsed,
            windowDurationMins: 10080,
          },
        ],
      }),
      makeProvider({
        id: "codex-2",
        driver: "codex",
        displayName: "Codex 2",
        email: "c2@example.com",
        plan: "ChatGPT Plus Subscription",
        windows: [
          {
            id: "primary",
            kind: "session",
            label: "Session",
            usedPercent: 28,
            windowDurationMins: 300,
          },
          {
            id: "secondary",
            kind: "weekly",
            label: "Weekly",
            usedPercent: 10,
            windowDurationMins: 10080,
          },
        ],
      }),
    ];
    const [pool] = collectLimitPools(
      collectLimitAccounts(presentationsOf(providers)),
      FRI_2300_UTC,
    );
    const prepared = prepareProviderPool({
      pool: pool!,
      now: FRI_2300_UTC,
      timestampFormat: "24-hour",
      showUsed: false,
      hiddenUsageWindows: [],
      usagePlanLabels: {},
    });
    expect(prepared.isMultiAccount).toBe(true);
    const fiveHour = prepared.windows.find((w) => w.displayLabel === "5-hour")!;
    expect(fiveHour.slices.map((s) => `${s.shorthand}:${s.remainingPercent}%`)).toEqual(["C2:72%"]);
  });

  it("auto-hides shorter (<24h) window only when every member is capped at 0% by parent Weekly = 0%", () => {
    const weeklyEmptyProviders = [
      makeProvider({
        id: "codex-1",
        driver: "codex",
        displayName: "Codex 1",
        email: "c1@example.com",
        windows: [
          {
            id: "primary",
            kind: "session",
            label: "Session",
            usedPercent: 20,
            windowDurationMins: 300,
          },
          {
            id: "secondary",
            kind: "weekly",
            label: "Weekly",
            usedPercent: 100,
            windowDurationMins: 10080,
          },
        ],
      }),
    ];
    const [emptyPool] = collectLimitPools(
      collectLimitAccounts(presentationsOf(weeklyEmptyProviders)),
      FRI_2300_UTC,
    );
    const preparedEmpty = prepareProviderPool({
      pool: emptyPool!,
      now: FRI_2300_UTC,
      timestampFormat: "24-hour",
      showUsed: false,
      hiddenUsageWindows: [],
      usagePlanLabels: {},
    });
    expect(shouldAutoHideShortWindow(emptyPool!.windows[0]!)).toBe(true);
    expect(preparedEmpty.windows.map((w) => w.displayLabel)).toEqual(["Weekly"]);

    // Do NOT hide when 5-hour burst hit 0% while Weekly still has > 0% left!
    const burstOnlyProviders = [
      makeProvider({
        id: "codex-1",
        driver: "codex",
        displayName: "Codex 1",
        email: "c1@example.com",
        windows: [
          {
            id: "primary",
            kind: "session",
            label: "Session",
            usedPercent: 100,
            windowDurationMins: 300,
          },
          {
            id: "secondary",
            kind: "weekly",
            label: "Weekly",
            usedPercent: 60,
            windowDurationMins: 10080,
          },
        ],
      }),
    ];
    const [burstPool] = collectLimitPools(
      collectLimitAccounts(presentationsOf(burstOnlyProviders)),
      FRI_2300_UTC,
    );
    const preparedBurst = prepareProviderPool({
      pool: burstPool!,
      now: FRI_2300_UTC,
      timestampFormat: "24-hour",
      showUsed: false,
      hiddenUsageWindows: [],
      usagePlanLabels: {},
    });
    expect(shouldAutoHideShortWindow(burstPool!.windows[0]!)).toBe(false);
    expect(preparedBurst.windows.map((w) => w.displayLabel)).toEqual(["5-hour", "Weekly"]);
  });

  it("strips redundant shared '<Prefix> · ' only when all visible windows share one prefix", () => {
    expect(
      stripRedundantWindowPrefixes([
        { displayLabel: "Gemini · 5-hour" },
        { displayLabel: "Gemini · Weekly" },
      ]).map((w) => w.displayLabel),
    ).toEqual(["5-hour", "Weekly"]);

    expect(
      stripRedundantWindowPrefixes([
        { displayLabel: "Gemini · 5-hour" },
        { displayLabel: "Gemini · Weekly" },
        { displayLabel: "Claude & GPT (shared) · 5-hour" },
      ]).map((w) => w.displayLabel),
    ).toEqual(["Gemini · 5-hour", "Gemini · Weekly", "Claude & GPT (shared) · 5-hour"]);
  });

  it("hides windows by prefix or label and strips the remaining redundant prefix", () => {
    const providers = [
      makeProvider({
        id: "ag-1",
        driver: "antigravity",
        displayName: "Antigravity 1",
        email: "a1@example.com",
        plan: "Google account",
        windows: [
          {
            id: "gemini-5h",
            kind: "session",
            label: "Gemini · 5-hour",
            usedPercent: 10,
            windowDurationMins: 300,
          },
          {
            id: "gemini-weekly",
            kind: "weekly",
            label: "Gemini · Weekly",
            usedPercent: 40,
            windowDurationMins: 10080,
          },
          {
            id: "3p-5h",
            kind: "session",
            label: "Claude & GPT (shared) · 5-hour",
            usedPercent: 5,
            windowDurationMins: 300,
          },
        ],
      }),
    ];
    const pres = presentationsOf(providers);
    const [pool] = collectLimitPools(collectLimitAccounts(pres), FRI_2300_UTC);

    // Without hiding, both prefixes stay visible.
    const allVisible = prepareProviderPool({
      pool: pool!,
      now: FRI_2300_UTC,
      timestampFormat: "24-hour",
      showUsed: false,
      hiddenUsageWindows: [],
      usagePlanLabels: {},
      instanceIdsByKey: buildAccountInstanceIdsMap(pres),
    });
    expect(allVisible.windows.map((w) => w.displayLabel)).toEqual([
      "Gemini · 5-hour",
      "Gemini · Weekly",
      "Claude & GPT (shared) · 5-hour",
    ]);
    // Generic "Google account" auth label is omitted as no plan.
    expect(allVisible.windows[0]!.resetModel.hasAnyPlan).toBe(false);

    // Hiding "Claude & GPT (shared)" leaves only Gemini windows -> prefix stripped to 5-hour & Weekly!
    const overrides = { [ProviderInstanceId.make("ag-1")]: "Pro" } satisfies UsagePlanLabels;
    const filtered = prepareProviderPool({
      pool: pool!,
      now: FRI_2300_UTC,
      timestampFormat: "24-hour",
      showUsed: false,
      hiddenUsageWindows: ["Claude & GPT (shared)"],
      usagePlanLabels: overrides,
      instanceIdsByKey: buildAccountInstanceIdsMap(pres),
    });
    expect(filtered.windows.map((w) => w.displayLabel)).toEqual(["5-hour", "Weekly"]);
    expect(filtered.hiddenCount).toBe(1);
    expect(filtered.windows[0]!.resetModel.hasAnyPlan).toBe(true);
    expect(filtered.windows[0]!.resetModel.rows[0]!.plan).toBe("Pro");
  });

  it("resolves unique shorthands including multi-digit numbered names and collisions", () => {
    const providers = [
      makeProvider({
        id: "p1",
        driver: "claudeAgent",
        displayName: "Plan 1",
        email: "p1@example.com",
        windows: [{ id: "seven_day", kind: "weekly", label: "Weekly", usedPercent: 10 }],
      }),
      makeProvider({
        id: "p19",
        driver: "claudeAgent",
        displayName: "Plan 19",
        email: "p19@example.com",
        windows: [{ id: "seven_day", kind: "weekly", label: "Weekly", usedPercent: 20 }],
      }),
      makeProvider({
        id: "dup1",
        driver: "claudeAgent",
        displayName: "Shared",
        email: "d1@example.com",
        windows: [{ id: "seven_day", kind: "weekly", label: "Weekly", usedPercent: 30 }],
      }),
      makeProvider({
        id: "dup2",
        driver: "claudeAgent",
        displayName: "Shared",
        email: "d2@example.com",
        windows: [{ id: "seven_day", kind: "weekly", label: "Weekly", usedPercent: 40 }],
      }),
    ];
    const [pool] = collectLimitPools(
      collectLimitAccounts(presentationsOf(providers)),
      FRI_2300_UTC,
    );
    const shorthands = resolveAccountShorthands(pool!.accounts);
    const values = [...shorthands.values()];
    expect(new Set(values).size).toBe(4);
    expect(values).toContain("P1");
    expect(values).toContain("P19");
  });

  it("names a picker instance by the picker's initials, by machine, and numbers the rest by key", () => {
    const weekly = (usedPercent: number): ServerProviderUsageWindow[] => [
      { id: "seven_day", kind: "weekly", label: "Weekly", usedPercent },
    ];
    const here = [
      makeProvider({
        id: "claudeAgent",
        driver: "claudeAgent",
        displayName: "Claude",
        email: "a@example.com",
        windows: weekly(88),
      }),
      makeProvider({
        id: "claudeAgent_2",
        driver: "claudeAgent",
        displayName: "Claude",
        email: "b@example.com",
        windows: weekly(0),
      }),
    ];
    // The same instance id on another machine, and a linked machine's reading the fleet merge made up.
    const there = [
      makeProvider({
        id: "claudeAgent_2",
        driver: "claudeAgent",
        displayName: "Work",
        email: "c@example.com",
        windows: weekly(40),
      }),
      makeProvider({
        id: "fork-fleet-peer-1",
        driver: "claudeAgent",
        displayName: "Rig",
        email: "d@example.com",
        windows: weekly(10),
      }),
    ];
    const thereId = EnvironmentId.make("env-2");
    const presentations: LimitPresentations = new Map([
      ...presentationsOf(here),
      [thereId, { entry: { target: { label: "Rig" } }, serverConfig: { providers: there } }],
    ]);
    const picker = (providers: readonly ServerProvider[], id: string) => {
      const entries = sortProviderInstanceEntries(
        deriveProviderInstanceEntries(
          providers.filter((p) => !p.instanceId.startsWith("fork-fleet-")),
        ),
      );
      return resolveProviderInstanceInitials(
        entries.find((e) => e.instanceId === id)!,
        entries,
      );
    };
    const [pool] = collectLimitPools(collectLimitAccounts(presentations), FRI_2300_UTC);
    const lookup = accountPickerInitials(presentations);
    const byEmail = (shorthands: ReadonlyMap<string, string>) =>
      Object.fromEntries(pool!.accounts.map((a) => [a.email, shorthands.get(a.key)]));

    const shorthands = byEmail(resolveAccountShorthands(pool!.accounts, lookup));
    expect(shorthands).toMatchObject({
      "a@example.com": picker(here, "claudeAgent"),
      "b@example.com": picker(here, "claudeAgent_2"),
      "c@example.com": picker(there, "claudeAgent_2"),
    });
    expect(shorthands["d@example.com"]).not.toBe(undefined);
    expect(new Set(Object.values(shorthands)).size).toBe(4);
    // Another order (the pool sorts by usage and reset time): every account keeps its badge.
    expect(byEmail(resolveAccountShorthands(pool!.accounts.toReversed(), lookup))).toEqual(
      shorthands,
    );
    expect(byEmail(resolveAccountShorthands(pool!.accounts.toReversed()))).toEqual(
      byEmail(resolveAccountShorthands(pool!.accounts)),
    );
  });
});

describe("weekly cap on the 5-hour window (fork issue 2781)", () => {
  const plan = (input: {
    readonly id: string;
    readonly weeklyUsed: number;
    readonly fiveHourUsed?: number;
    readonly cost?: number;
    readonly weeklyResetHours?: number;
  }) =>
    makeProvider({
      id: input.id,
      driver: "antigravity",
      displayName: input.id,
      email: `${input.id}@example.com`,
      windows: [
        {
          id: "gemini-5h",
          kind: "session",
          label: "Session",
          usedPercent: input.fiveHourUsed ?? 0,
          resetsAt: new Date(FRI_2300_UTC + 5 * HOUR).toISOString(),
          windowDurationMins: 300,
          ...(input.cost === undefined ? {} : { weeklyCostPercent: input.cost }),
        },
        {
          id: "gemini-weekly",
          kind: "weekly",
          label: "Weekly",
          usedPercent: input.weeklyUsed,
          resetsAt: new Date(FRI_2300_UTC + (input.weeklyResetHours ?? 90) * HOUR).toISOString(),
          windowDurationMins: 7 * 24 * 60,
        },
        // Another bucket's empty week never limits the Gemini window.
        { id: "3p-weekly", kind: "weekly", label: "Claude and GPT Weekly", usedPercent: 100 },
      ],
    });
  const fiveHour = (
    providers: readonly ServerProvider[],
    { showUsed = false, now = FRI_2300_UTC } = {},
  ) => {
    const [pool] = collectLimitPools(collectLimitAccounts(presentationsOf(providers)), now);
    if (!pool) return undefined;
    const window = prepareProviderPool({
      pool,
      now,
      timestampFormat: "24-hour",
      showUsed,
      hiddenUsageWindows: [],
      usagePlanLabels: {},
      timeZone: "UTC",
    }).windows.find((entry) => entry.poolWindow.id === "gemini-5h");
    return (
      window && {
        headline: window.headlineDisplayedPercent,
        blocked: window.blockedPercent,
        shares: window.slices.map((slice) => slice.displayedPercent),
        widths: window.slices.map((slice) => slice.widthPercent),
        paceLeft: window.pace?.remainingPercent,
        restores: window.poolWindow.resets.map((reset) => reset.restoresPercent),
      }
    );
  };

  it("counts a missing Antigravity session until the spent week resets, even on a partial refresh", () => {
    const first = plan({ id: "a1", weeklyUsed: 99.67, fiveHourUsed: 59, cost: 25 });
    const second = plan({ id: "a2", weeklyUsed: 100 });
    const missing = {
      ...second,
      usageLimits: {
        ...second.usageLimits!,
        windows: [
          ...second.usageLimits!.windows.filter((w) => w.id !== "gemini-5h"),
          {
            id: "3p-5h",
            kind: "session",
            label: "Claude and GPT session",
            usedPercent: 80,
          } as const,
        ],
      },
    };
    expect(fiveHour([first, missing])).toMatchObject({
      headline: 0,
      shares: [0, 0],
      widths: [0, 0],
      blocked: 71,
      paceLeft: 0,
      restores: [50, 50],
    });
    expect(fiveHour([missing])).toMatchObject({ headline: 0, blocked: 100, shares: [0] });
    expect(
      fiveHour([{ ...missing, usageLimits: { ...missing.usageLimits, windows: [] } }]),
    ).toBeUndefined();
    const [pool] = collectLimitPools(
      collectLimitAccounts(presentationsOf([missing])),
      FRI_2300_UTC,
    );
    expect(pool?.windows.find((w) => w.id === "gemini-5h")?.resets[0]?.at).toBe(
      FRI_2300_UTC + 90 * HOUR,
    );
    expect(fiveHour([missing], { now: FRI_2300_UTC + 90 * HOUR })).toBeUndefined();
    expect(fiveHour([first, plan({ id: "a2", weeklyUsed: 0, fiveHourUsed: 10 })])).toMatchObject({
      headline: 45,
      shares: [0, 90],
    });
  });

  it("keeps account widths in the same order when the reported reset times cross", () => {
    const first = plan({ id: "a1", weeklyUsed: 97, cost: 25 });
    const second = plan({ id: "a2", weeklyUsed: 87, cost: 25 });
    const shifted = (seconds: number) => ({
      ...first,
      usageLimits: {
        ...first.usageLimits!,
        windows: first.usageLimits!.windows.map((window) =>
          window.kind === "session"
            ? {
                ...window,
                resetsAt: new Date(FRI_2300_UTC + 5 * HOUR + seconds * 1000).toISOString(),
              }
            : window,
        ),
      },
    });
    expect(fiveHour([shifted(1), second])?.widths).toEqual(fiveHour([shifted(-1), second])?.widths);
  });

  it("shows only what the week still allows, in the bar, the headline and the pace", () => {
    const two = [
      plan({ id: "a1", weeklyUsed: 97, cost: 25 }),
      plan({ id: "a2", weeklyUsed: 87, cost: 25 }),
    ];
    expect(fiveHour(two)).toEqual({
      headline: 32,
      blocked: 68,
      shares: [12, 52],
      widths: [6, 26],
      paceLeft: 32,
      // A new 5-hour window gives nothing back while the week is what limits it.
      restores: [0, 0],
    });
    // Nothing was used, so the used view says 0%, not the blocked share.
    expect(fiveHour(two, { showUsed: true })).toMatchObject({
      headline: 0,
      blocked: 68,
      shares: [0, 0],
    });
    // Partly used: usable 60 + 52, used 40 + 20, blocked 0 + 28, together the whole pool.
    expect(
      fiveHour([
        plan({ id: "a1", weeklyUsed: 10, fiveHourUsed: 40, cost: 25 }),
        plan({ id: "a2", weeklyUsed: 87, fiveHourUsed: 20, cost: 25 }),
      ]),
    ).toMatchObject({ headline: 56, blocked: 14, shares: [60, 52] });
  });

  it("keeps the provider's own number without a learned cost, and once the week has reset", () => {
    const uncapped = { headline: 100, blocked: 0, shares: [100] };
    // An older linked server sends no cost.
    expect(fiveHour([plan({ id: "a1", weeklyUsed: 97 })])).toMatchObject(uncapped);
    const resetsSoon = [plan({ id: "a1", weeklyUsed: 97, cost: 25, weeklyResetHours: 2 })];
    expect(fiveHour(resetsSoon)).toMatchObject({ headline: 12, blocked: 88, restores: [88] });
    expect(fiveHour(resetsSoon, { now: FRI_2300_UTC + 2 * HOUR })).toMatchObject(uncapped);
  });

  it.each([99.67, 100])("caps a week at %f%% used even without a learned cost", (weeklyUsed) => {
    expect(
      fiveHour([plan({ id: "a1", weeklyUsed }), plan({ id: "a2", weeklyUsed: 0, cost: 25 })]),
    ).toMatchObject({ headline: 50, blocked: 50, shares: [0, 100] });
  });
});
