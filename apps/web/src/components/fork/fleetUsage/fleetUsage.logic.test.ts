// Fork (fleet usage, fork issues 1146 & 1553): merging linked-machine usage into the original
// Usage tab presentations.
import { EnvironmentId } from "@t3tools/contracts/baseSchemas";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { type ServerProvider } from "@t3tools/contracts/server";
import { type ForkFleetUsageAnswer } from "@t3tools/contracts/settings";
import { UsageLimitSourceId } from "@t3tools/contracts/usageLimitSourceId";
import {
  collectLimitAccounts,
  collectLimitPools,
  paceRemainingPercent,
  type LimitPresentations,
} from "@t3tools/shared/usageLimits";
import { collectLimitNotices } from "@t3tools/shared/usageLimitsCopy";
import { sha256 } from "@noble/hashes/sha2";
import { bytesToHex } from "@noble/hashes/utils";
import { describe, expect, it } from "vite-plus/test";

import {
  combinedResetCountdowns,
  combinePoolAccounts,
  withoutCoveredNotices,
} from "./combinedUsage.logic";
import {
  mergeFleetPresentations,
  receiveFleetUsage,
  type ReceivedFleetUsage,
} from "./fleetUsage.logic";

const NOW = Date.parse("2026-11-27T12:00:00Z");
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;

const hashShared = (identity: string) =>
  bytesToHex(sha256(new TextEncoder().encode(`t3-fleet-usage\n${identity}`))).slice(0, 32);

const hashLocal = (localId: string) =>
  bytesToHex(sha256(new TextEncoder().encode(`t3-fleet-usage-local\n${localId}`))).slice(0, 32);

const makeProvider = (over: Partial<ServerProvider> = {}): ServerProvider => ({
  instanceId: ProviderInstanceId.make("claude"),
  driver: ProviderDriverKind.make("claudeAgent"),
  displayName: "Direct Claude",
  accentColor: "#cc785c",
  enabled: true,
  installed: true,
  version: "1.0.0",
  status: "ready",
  auth: {
    status: "authenticated",
    email: "person@example.com",
    label: "Max",
  },
  checkedAt: new Date(NOW - 10 * MINUTE).toISOString(),
  models: [],
  slashCommands: [],
  skills: [],
  usageLimits: {
    checkedAt: new Date(NOW - 10 * MINUTE).toISOString(),
    windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 70 }],
    resetCredits: { availableCount: 1, nextCreditId: "credit-1" },
  },
  ...over,
});

const answer = (over: Partial<ForkFleetUsageAnswer> = {}): ForkFleetUsageAnswer => ({
  answeredAt: NOW,
  linked: true,
  machines: [
    { environmentId: EnvironmentId.make("here"), label: "Desk", here: true, state: "answered" },
    {
      environmentId: EnvironmentId.make("b"),
      label: "Laptop",
      here: false,
      state: "unknown",
      reason: "It did not answer within 10 seconds.",
    },
  ],
  accounts: [
    {
      key: "a1",
      driver: "claudeAgent",
      name: "Claude",
      plan: "Max",
      machines: [
        { environmentId: EnvironmentId.make("here"), label: "Desk" },
        { environmentId: EnvironmentId.make("b"), label: "Laptop" },
      ],
      state: "known",
      readFrom: { environmentId: EnvironmentId.make("here"), label: "Desk" },
      ageMs: 3 * MINUTE,
      windows: [
        {
          id: "session",
          kind: "session",
          label: "Session",
          usedPercent: 38,
          resetsAt: new Date(NOW + 90 * MINUTE).toISOString(),
        },
      ],
    },
    {
      key: "a2",
      driver: "codex",
      name: "Codex",
      machines: [{ environmentId: EnvironmentId.make("b"), label: "Laptop" }],
      state: "unknown",
      reason: "Laptop did not answer: It did not answer within 10 seconds.",
      windows: [],
    },
  ],
  ...over,
});

/** The answer as this client received it, at `NOW` unless said. */
const received = (
  over: Partial<ForkFleetUsageAnswer> = {},
  receivedAt = NOW,
): ReceivedFleetUsage => ({
  answer: answer(over),
  receivedAt,
});

describe("mergeFleetPresentations", () => {
  const identity = "claudeAgent:person@example.com";
  const deskId = EnvironmentId.make("here");
  const laptopId = EnvironmentId.make("b");

  const directPresentations = (
    providers: readonly ServerProvider[] = [makeProvider()],
  ): LimitPresentations =>
    new Map([
      [
        deskId,
        {
          entry: { target: { label: "Desk" } },
          serverConfig: { providers },
        },
      ],
    ]);

  it("is a no-op with no answer or no linked machines", () => {
    const base = directPresentations();
    expect(mergeFleetPresentations(base, null, NOW)).toEqual({
      presentations: base,
    });
    expect(mergeFleetPresentations(base, received({ linked: false }), NOW)).toEqual({
      presentations: base,
    });
  });

  it("keeps the cost from a direct connection while the fleet answer is missing", () => {
    const direct = makeProvider();
    const known = makeProvider({
      usageLimits: {
        ...direct.usageLimits!,
        checkedAt: new Date(NOW - 11 * MINUTE).toISOString(),
        windows: [{ ...direct.usageLimits!.windows[0]!, usedPercent: 60, weeklyCostPercent: 16 }],
      },
    });
    const both = new Map(directPresentations());
    both.set(laptopId, {
      entry: { target: { label: "Peer" } },
      serverConfig: { providers: [known] },
    });
    const merged = mergeFleetPresentations(both, null, NOW);
    expect(collectLimitAccounts(merged.presentations)[0]?.limits.windows[0]).toMatchObject({
      usedPercent: 70,
      weeklyCostPercent: 16,
    });
  });

  it("keeps a learned cost when a mixed-version fleet sends the same account without it", () => {
    const round = (plan: string, cost?: number) =>
      answer({
        answeredAt: cost ? NOW : NOW + MINUTE,
        accounts: [97.27, 98.11].map((usedPercent, i) => ({
          ...answer().accounts[0]!,
          key: `account-${i}`,
          driver: "antigravity",
          plan,
          windows: [
            {
              id: "gemini-5h",
              label: "Session",
              kind: "session",
              usedPercent: 0,
              weeklyCostPercent: cost,
            },
            { id: "gemini-weekly", label: "Weekly", kind: "weekly", usedPercent },
          ],
        })),
      });
    const known = receiveFleetUsage(null, round("Pro", 27), NOW);
    const remaining = (plan: string) => {
      const next = receiveFleetUsage(known, round(plan), NOW + MINUTE);
      const { presentations } = mergeFleetPresentations(new Map(), next, NOW + MINUTE);
      const [pool] = collectLimitPools(collectLimitAccounts(presentations), NOW + MINUTE);
      return pool?.windows.find((window) => window.kind === "session")?.remainingPercent;
    };
    expect(remaining("Pro")).toBe(9);
    expect(remaining("Free")).toBe(100);
  });

  it("keeps the same cost as direct and linked reads trade places, only within a plan", () => {
    const direct = makeProvider();
    const session = direct.usageLimits!.windows[0]!;
    const cost = (ageMs: number, plan: string, weeklyCostPercent?: number) => {
      const data = received({
        accounts: [
          {
            ...answer().accounts[0]!,
            key: hashShared(identity),
            plan,
            ageMs,
            windows: [{ ...session, weeklyCostPercent }],
          },
        ],
      });
      const { presentations } = mergeFleetPresentations(
        directPresentations([
          {
            ...direct,
            usageLimits: {
              ...direct.usageLimits!,
              windows: [{ ...session, weeklyCostPercent: 16 }],
            },
          },
        ]),
        data,
        NOW,
      );
      return collectLimitAccounts(presentations)[0]?.limits.windows[0]?.weeklyCostPercent;
    };
    expect(cost(0, "Max", 18)).toBe(cost(15 * MINUTE, "Max", 18));
    expect(cost(0, "Pro")).toBeUndefined();
  });

  it("dedupes shared accounts using the freshest reading, preserves direct details, and adds fleet-only accounts", () => {
    const data = received();
    const [claude, codex] = data.answer.accounts;
    if (!claude || !codex) throw new Error("Missing test accounts");
    const laptop = { environmentId: laptopId, label: "Laptop" };
    const shared = {
      ...claude,
      key: hashShared(identity),
      readFrom: laptop,
    };
    const remoteOnly = {
      ...codex,
      state: "known" as const,
      readFrom: laptop,
      ageMs: 4 * MINUTE,
      windows: claude.windows,
    };
    const fleet = received({ accounts: [shared, remoteOnly] });

    const { presentations } = mergeFleetPresentations(directPresentations(), fleet, NOW);
    const accounts = collectLimitAccounts(presentations);
    expect(accounts).toHaveLength(2);

    const mergedClaude = accounts.find((a) => a.driver === "claudeAgent");
    expect(mergedClaude).toMatchObject({
      key: `${deskId}:claude`,
      displayName: "Direct Claude",
      email: "person@example.com",
      accentColor: "#cc785c",
      environments: [
        { environmentId: deskId, label: "Desk" },
        { environmentId: laptopId, label: "Laptop" },
      ],
      redeem: { environmentId: deskId, input: { instanceId: "claude" } },
      limits: {
        windows: claude.windows,
        resetCredits: { availableCount: 1, nextCreditId: "credit-1" },
      },
    });

    const mergedCodex = accounts.find((a) => a.driver === "codex");
    expect(mergedCodex).toMatchObject({
      displayName: "Codex",
      environments: [{ environmentId: laptopId, label: "Laptop" }],
      limits: { windows: claude.windows },
    });
  });

  it("respects environment selection, hidden drivers, and drops stale fleet readings past 30 min", () => {
    const data = received();
    const [claude, codex] = data.answer.accounts;
    if (!claude || !codex) throw new Error("Missing test accounts");
    const laptop = { environmentId: laptopId, label: "Laptop" };
    const shared = { ...claude, key: hashShared(identity), readFrom: laptop };
    const remoteOnly = {
      ...codex,
      state: "known" as const,
      readFrom: laptop,
      ageMs: 4 * MINUTE,
      windows: claude.windows,
    };
    const fleet = received({ accounts: [shared, remoteOnly] });

    // Environment filter restricted to Desk ignores Laptop's fresher reading and Laptop-only Codex.
    const deskOnly = mergeFleetPresentations(directPresentations(), fleet, NOW, {
      selectedEnvironmentIds: new Set([deskId]),
      hiddenDrivers: new Set(),
    });
    const deskAccounts = collectLimitAccounts(deskOnly.presentations);
    expect(deskAccounts).toHaveLength(1);
    expect(deskAccounts[0]?.limits.windows[0]?.usedPercent).toBe(70);

    // Hidden codex excludes remote-only Codex.
    const hiddenCodex = mergeFleetPresentations(directPresentations(), fleet, NOW, {
      selectedEnvironmentIds: null,
      hiddenDrivers: new Set([ProviderDriverKind.make("codex")]),
    });
    expect(collectLimitAccounts(hiddenCodex.presentations).map((a) => a.driver)).toEqual([
      "claudeAgent",
    ]);

    // Past 30 min: kept fleet answer goes stale -> direct Claude falls back to direct reading,
    // and remote-only Codex leaves the bars and surfaces as a notice with no numbers.
    const stale = mergeFleetPresentations(directPresentations(), fleet, NOW + HOUR);
    const staleAccounts = collectLimitAccounts(stale.presentations);
    expect(staleAccounts).toHaveLength(1);
    expect(staleAccounts[0]?.limits.windows[0]?.usedPercent).toBe(70);
    const notices = collectLimitNotices(stale.presentations);
    expect(notices.some((line) => line.includes("too old to show"))).toBe(true);
  });

  it("refuses unproven matches after a login switch or across incompatible workspaces", () => {
    const laptop = { environmentId: laptopId, label: "Laptop" };
    const desk = { environmentId: deskId, label: "Desk" };
    const baseAccount = answer().accounts[0]!;

    const cases = [
      {
        label: "login switch on same host",
        direct: [
          makeProvider({
            auth: { status: "authenticated", email: "new@example.com", label: "Max" },
          }),
        ],
        fleetKey: hashShared("claudeAgent:old@example.com"),
        machines: [desk, laptop],
        readFrom: laptop,
        expectTotalAccounts: 2,
      },
      {
        label: "different workspace on same email",
        direct: [
          makeProvider({
            auth: {
              status: "authenticated",
              email: "person@example.com",
              workspaceId: "ws-new",
              label: "Max",
            },
          }),
        ],
        fleetKey: hashShared("claudeAgent:person@example.com:ws-old"),
        machines: [desk, laptop],
        readFrom: laptop,
        expectTotalAccounts: 2,
      },
      {
        label: "anonymous slot without email or fingerprint",
        direct: [
          makeProvider({
            auth: { status: "authenticated", label: "Max" },
          }),
        ],
        fleetKey: `${deskId}:${hashLocal("claude")}`,
        machines: [desk],
        readFrom: desk,
        expectTotalAccounts: 1,
      },
      {
        label: "ambiguous workspace without workspaceId",
        direct: [
          makeProvider({
            instanceId: ProviderInstanceId.make("claude-ws1"),
            auth: {
              status: "authenticated",
              email: "person@example.com",
              workspaceId: "ws-1",
              label: "Max",
            },
          }),
          makeProvider({
            instanceId: ProviderInstanceId.make("claude-ws2"),
            auth: {
              status: "authenticated",
              email: "person@example.com",
              workspaceId: "ws-2",
              label: "Max",
            },
          }),
          makeProvider({
            instanceId: ProviderInstanceId.make("claude"),
            auth: { status: "authenticated", email: "person@example.com", label: "Max" },
          }),
        ],
        fleetKey: `${deskId}:${hashShared("claudeAgent:person@example.com")}`,
        machines: [desk],
        readFrom: desk,
        expectTotalAccounts: 3,
      },
    ];

    for (const row of cases) {
      const fleet = received({
        accounts: [
          {
            ...baseAccount,
            key: row.fleetKey,
            machines: row.machines,
            readFrom: row.readFrom,
            ageMs: MINUTE,
            windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 12 }],
          },
        ],
      });
      const { presentations } = mergeFleetPresentations(
        directPresentations(row.direct),
        fleet,
        NOW,
      );
      const accounts = collectLimitAccounts(presentations);
      expect(accounts, row.label).toHaveLength(row.expectTotalAccounts);
      const directAccount = accounts.find((a) => a.key === `${deskId}:claude`);
      expect(directAccount?.limits.windows[0]?.usedPercent, row.label).toBe(70);
    }

    // Compatible workspace match via shared base hash: workspace-less direct joins single-workspace fleet.
    const workspaceFleet = received({
      accounts: [
        {
          ...baseAccount,
          key: hashShared("claudeAgent:person@example.com:ws-1"),
          base: hashShared("claudeAgent:person@example.com"),
          machines: [desk, laptop],
          readFrom: laptop,
          ageMs: MINUTE,
          windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 18 }],
        },
      ],
    });
    const matched = collectLimitAccounts(
      mergeFleetPresentations(directPresentations(), workspaceFleet, NOW).presentations,
    );
    expect(matched).toHaveLength(1);
    expect(matched[0]?.limits.windows[0]?.usedPercent).toBe(18);
  });

  it("compares ages in a common clock frame and treats unknown ages as unknown", () => {
    const baseAccount = answer().accounts[0]!;
    const laptop = { environmentId: laptopId, label: "Laptop" };

    // Server clock 8 min ahead: direct reading is 5 min old (checkedAt = NOW + 3 min),
    // fleet reading is 2 min old -> fleet wins; when fleet is 7 min old -> direct wins at "5 min ago".
    const skewedNow = NOW + 8 * MINUTE;
    const skewedDirect = directPresentations([
      makeProvider({
        checkedAt: new Date(skewedNow - 5 * MINUTE).toISOString(),
        usageLimits: {
          checkedAt: new Date(skewedNow - 5 * MINUTE).toISOString(),
          windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 70 }],
        },
      }),
    ]);

    const fresherFleet = received({
      answeredAt: skewedNow,
      accounts: [
        {
          ...baseAccount,
          key: hashShared(identity),
          readFrom: laptop,
          ageMs: 2 * MINUTE,
          windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 20 }],
        },
      ],
    });
    const skewedFleetWins = mergeFleetPresentations(skewedDirect, fresherFleet, NOW);
    const skewedFleetAccount = collectLimitAccounts(skewedFleetWins.presentations)[0]!;
    expect(skewedFleetAccount.limits.windows[0]?.usedPercent).toBe(20);

    const olderFleet = received({
      answeredAt: skewedNow,
      accounts: [
        {
          ...baseAccount,
          key: hashShared(identity),
          readFrom: laptop,
          ageMs: 7 * MINUTE,
          windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 20 }],
        },
      ],
    });
    const skewedDirectWins = mergeFleetPresentations(skewedDirect, olderFleet, NOW);
    const skewedDirectAccount = collectLimitAccounts(skewedDirectWins.presentations)[0]!;
    expect(skewedDirectAccount.limits.windows[0]?.usedPercent).toBe(70);

    // Unparseable direct timestamp loses to a valid fresh fleet age.
    const badDirect = directPresentations([
      makeProvider({
        checkedAt: "not-a-timestamp",
        usageLimits: {
          checkedAt: "not-a-timestamp",
          windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 70 }],
        },
      }),
    ]);
    const validFleet = received({
      accounts: [
        {
          ...baseAccount,
          key: hashShared(identity),
          readFrom: laptop,
          ageMs: 2 * MINUTE,
          windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 25 }],
        },
      ],
    });
    expect(
      collectLimitAccounts(mergeFleetPresentations(badDirect, validFleet, NOW).presentations)[0]
        ?.limits.windows[0]?.usedPercent,
    ).toBe(25);

    // Missing fleet age does not act as 0 and cannot beat a valid direct reading.
    const { ageMs: _missing, ...withoutAge } = baseAccount;
    const unknownAgeFleet = received({
      accounts: [
        {
          ...withoutAge,
          key: hashShared(identity),
          readFrom: laptop,
          windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 15 }],
        },
      ],
    });
    expect(
      collectLimitAccounts(
        mergeFleetPresentations(directPresentations(), unknownAgeFleet, NOW).presentations,
      )[0]?.limits.windows[0]?.usedPercent,
    ).toBe(70);

    // Rereading a server's cached round (same answeredAt) preserves the original arrival time.
    const firstRead = receiveFleetUsage(null, answer(), NOW);
    const reread = receiveFleetUsage(firstRead, answer(), NOW + 4 * MINUTE);
    expect(reread.receivedAt).toBe(NOW);

    // Two direct hosts with clock skew: older host (3 min old) has an 8-minute clock lead, newer
    // host (1 min old) has no skew, and fleet is 5 min old. Bar windows and note must both reflect
    // the newer direct host while preserving original direct timestamps for credit/redemption.
    const secondId = EnvironmentId.make("second");
    const olderSkewedHost = makeProvider({
      instanceId: ProviderInstanceId.make("claude-older"),
      checkedAt: new Date(NOW + 8 * MINUTE - 3 * MINUTE).toISOString(),
      usageLimits: {
        checkedAt: new Date(NOW + 8 * MINUTE - 3 * MINUTE).toISOString(),
        windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 80 }],
        resetCredits: { availableCount: 1, nextCreditId: "credit-older" },
      },
    });
    const newerHost = makeProvider({
      instanceId: ProviderInstanceId.make("claude-newer"),
      checkedAt: new Date(NOW - MINUTE).toISOString(),
      usageLimits: {
        checkedAt: new Date(NOW - MINUTE).toISOString(),
        windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 22 }],
        resetCredits: { availableCount: 0 },
      },
    });
    const twoSkewedDirects: LimitPresentations = new Map([
      [
        deskId,
        { entry: { target: { label: "Desk" } }, serverConfig: { providers: [olderSkewedHost] } },
      ],
      [
        secondId,
        { entry: { target: { label: "Second" } }, serverConfig: { providers: [newerHost] } },
      ],
    ]);
    const fiveMinFleet = received({
      answeredAt: NOW + 8 * MINUTE,
      accounts: [
        {
          ...baseAccount,
          key: hashShared(identity),
          machines: [
            { environmentId: deskId, label: "Desk" },
            { environmentId: secondId, label: "Second" },
            laptop,
          ],
          readFrom: laptop,
          ageMs: 5 * MINUTE,
          windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 50 }],
        },
      ],
    });
    const skewedDirectMerge = mergeFleetPresentations(twoSkewedDirects, fiveMinFleet, NOW, {
      selectedEnvironmentIds: null,
      hiddenDrivers: new Set(),
      serverNow: (envId, clientNow) => (envId === deskId ? clientNow + 8 * MINUTE : clientNow),
    });
    const [skewedDirectWinner] = collectLimitAccounts(skewedDirectMerge.presentations);
    expect(skewedDirectWinner?.limits.windows[0]?.usedPercent).toBe(22);
    expect(skewedDirectWinner?.limits.resetCredits).toEqual({
      availableCount: 1,
      nextCreditId: "credit-older",
    });
    expect(skewedDirectWinner?.redeem).toEqual({
      environmentId: deskId,
      input: { instanceId: "claude-older" },
    });
  });

  it("keeps original direct timestamps for reset-credit and redemption selection when fleet windows win", () => {
    const secondId = EnvironmentId.make("second");
    const olderDirect = makeProvider({
      instanceId: ProviderInstanceId.make("claude-old"),
      checkedAt: new Date(NOW - 15 * MINUTE).toISOString(),
      usageLimits: {
        checkedAt: new Date(NOW - 15 * MINUTE).toISOString(),
        windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 80 }],
        resetCredits: { availableCount: 1, nextCreditId: "stale-credit" },
      },
    });
    const newerDirect = makeProvider({
      instanceId: ProviderInstanceId.make("claude-new"),
      checkedAt: new Date(NOW - 5 * MINUTE).toISOString(),
      usageLimits: {
        checkedAt: new Date(NOW - 5 * MINUTE).toISOString(),
        windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 70 }],
        resetCredits: { availableCount: 0 },
      },
    });
    const twoDirects: LimitPresentations = new Map([
      [
        deskId,
        { entry: { target: { label: "Desk" } }, serverConfig: { providers: [olderDirect] } },
      ],
      [
        secondId,
        { entry: { target: { label: "Second" } }, serverConfig: { providers: [newerDirect] } },
      ],
    ]);
    const laptop = { environmentId: laptopId, label: "Laptop" };
    const fleet = received({
      accounts: [
        {
          ...answer().accounts[0]!,
          key: hashShared(identity),
          machines: [
            { environmentId: deskId, label: "Desk" },
            { environmentId: secondId, label: "Second" },
            laptop,
          ],
          readFrom: laptop,
          ageMs: MINUTE,
          windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 30 }],
        },
      ],
    });

    const { presentations } = mergeFleetPresentations(twoDirects, fleet, NOW);
    const [merged] = collectLimitAccounts(presentations);
    expect(merged?.limits.windows[0]?.usedPercent).toBe(30);
    expect(merged?.limits.resetCredits).toEqual({ availableCount: 0 });
    expect(merged?.redeem).toEqual({
      environmentId: secondId,
      input: { instanceId: "claude-new" },
    });
  });

  it("surfaces account-less unknown machines as notices", () => {
    const oldBoxId = EnvironmentId.make("old-box");
    const laptop = { environmentId: laptopId, label: "Laptop" };
    const desk = { environmentId: deskId, label: "Desk" };
    const fleet = received({
      machines: [
        { environmentId: deskId, label: "Desk", here: true, state: "answered" },
        { environmentId: laptopId, label: "Laptop", here: false, state: "answered" },
        {
          environmentId: oldBoxId,
          label: "Old box",
          here: false,
          state: "unknown",
          reason:
            "This machine's version does not report its usage, so its accounts are unknown here.",
        },
      ],
      accounts: [
        {
          key: "remote-codex",
          driver: "codex",
          name: "Codex",
          machines: [desk, laptop],
          state: "known",
          readFrom: laptop,
          ageMs: 4 * MINUTE,
          windows: [{ id: "weekly", kind: "weekly", label: "Weekly", usedPercent: 40 }],
        },
      ],
    });

    // Old box is also directly connected with an empty hub source: its version reason must still
    // surface instead of being hidden behind the empty hub notice.
    const directWithEmptyHubOnOldBox: LimitPresentations = new Map([
      ...directPresentations(),
      [
        oldBoxId,
        {
          entry: { target: { label: "Old box" } },
          serverConfig: {
            providers: [],
            usageLimitSources: [
              {
                id: UsageLimitSourceId.make("empty-hub"),
                kind: "cliproxy",
                label: "Local Hub",
                checkedAt: new Date(NOW).toISOString(),
                accounts: [],
              },
            ],
          },
        },
      ],
    ]);
    const { presentations } = mergeFleetPresentations(directWithEmptyHubOnOldBox, fleet, NOW);
    const codex = collectLimitAccounts(presentations).find((a) => a.driver === "codex");
    expect(codex).toBeDefined();

    const notices = collectLimitNotices(presentations);
    expect(
      notices.some(
        (line) =>
          line.includes("Old box") &&
          line.includes("This machine's version does not report its usage"),
      ),
    ).toBe(true);
  });
});

// Fork issue 2099: one bar per window for a provider's accounts, and quiet covered instances.
describe("combinePoolAccounts", () => {
  const weekly = (usedPercent: number, resetsInMs: number) => ({
    id: "seven_day",
    kind: "weekly" as const,
    label: "Weekly",
    usedPercent,
    resetsAt: new Date(NOW + resetsInMs).toISOString(),
    windowDurationMins: 7 * 24 * 60,
  });
  const claude = (id: string, email: string, window: ReturnType<typeof weekly>) =>
    makeProvider({
      instanceId: ProviderInstanceId.make(id),
      displayName: id,
      auth: { status: "authenticated", email },
      usageLimits: { checkedAt: new Date(NOW - MINUTE).toISOString(), windows: [window] },
    });

  it("shows the summed share left and the next reset that gives capacity back as one bar", () => {
    const presentations: LimitPresentations = new Map([
      [
        EnvironmentId.make("here"),
        {
          entry: { target: { label: "Desk" } },
          serverConfig: {
            providers: [
              claude("spent", "a@example.com", weekly(100, 3 * HOUR)),
              claude("half", "b@example.com", weekly(40, 5 * HOUR)),
              // Resets first, but an unused account gives nothing back.
              claude("unused", "c@example.com", weekly(0, HOUR)),
              makeProvider({
                instanceId: ProviderInstanceId.make("codex"),
                driver: ProviderDriverKind.make("codex"),
                auth: { status: "authenticated", email: "d@example.com" },
              }),
            ],
          },
        },
      ],
    ]);
    const pools = collectLimitPools(collectLimitAccounts(presentations), NOW);
    const combined = combinePoolAccounts(pools, NOW);
    const before = pools.find((pool) => pool.driver === "claudeAgent")!.windows[0]!;
    const claudePool = combined.find((pool) => pool.driver === "claudeAgent")!;
    const [window] = claudePool.windows;

    expect(claudePool.accounts).toHaveLength(3);
    expect(window?.columns).toHaveLength(1);
    expect(window?.remainingPercent).toBe(53);
    const [member] = window!.members;
    expect(member?.account.displayName).toBe("unused + spent + half");
    expect(member?.window).toMatchObject({
      usedPercent: 47,
      resetsAt: new Date(NOW + 3 * HOUR).toISOString(),
    });
    expect(window?.resets).toEqual([{ member, at: NOW + 3 * HOUR, restoresPercent: 33 }]);
    expect(member?.refillPercent).toBe(33);
    expect(paceRemainingPercent(member!.window, NOW)).toBe(before.paceRemainingPercent);
    // A provider with one account keeps upstream's own bar.
    expect(combined.find((pool) => pool.driver === "codex")).toBe(
      pools.find((pool) => pool.driver === "codex"),
    );
  });
});

// Fork issue 2315: a combined bar names each account's reset when the resets differ.
describe("combinedResetCountdowns", () => {
  const weekly = (resetsInMs: number) => ({
    id: "seven_day",
    kind: "weekly" as const,
    label: "Weekly",
    usedPercent: 50,
    resetsAt: new Date(NOW + resetsInMs).toISOString(),
    windowDurationMins: 7 * 24 * 60,
  });
  const combined = (resets: ReadonlyArray<number>) => {
    const presentations: LimitPresentations = new Map([
      [
        EnvironmentId.make("here"),
        {
          entry: { target: { label: "Desk" } },
          serverConfig: {
            providers: resets.map((resetsInMs, index) =>
              makeProvider({
                instanceId: ProviderInstanceId.make(`claude-${index}`),
                displayName: `claude-${index}`,
                auth: { status: "authenticated", email: `${index}@example.com` },
                usageLimits: {
                  checkedAt: new Date(NOW - MINUTE).toISOString(),
                  windows: [weekly(resetsInMs)],
                },
              }),
            ),
          },
        },
      ],
    ]);
    const [pool] = combinePoolAccounts(
      collectLimitPools(collectLimitAccounts(presentations), NOW),
      NOW,
    );
    return combinedResetCountdowns(pool!, NOW, (window) =>
      window.resetsAt ? `in ${(Date.parse(window.resetsAt) - NOW) / HOUR}h` : null,
    );
  };

  it("lists each account's countdown when they differ, and none beside the bar's own when equal", () => {
    expect(combined([5 * HOUR, 2 * HOUR])).toEqual([
      {
        id: "seven_day",
        label: "Weekly",
        countdowns: [
          { key: expect.any(String), name: "claude-1", text: "in 2h" },
          { key: expect.any(String), name: "claude-0", text: "in 5h" },
        ],
      },
    ]);
    expect(combined([3 * HOUR, 3 * HOUR])).toEqual([]);
  });
});

describe("withoutCoveredNotices", () => {
  it("warns about an unread instance only when no machine reads its account", () => {
    const antigravity = ProviderDriverKind.make("antigravity");
    const noSignIn = "T3 could not find this instance's Antigravity sign-in.";
    const unread = (over: Partial<ServerProvider>) =>
      makeProvider({
        auth: { status: "authenticated" },
        usageLimits: {
          checkedAt: new Date(NOW).toISOString(),
          windows: [],
          unavailable: { reason: "probeFailed", message: noSignIn },
        },
        ...over,
      });
    const presentations: LimitPresentations = new Map([
      [
        EnvironmentId.make("here"),
        {
          entry: { target: { label: "Desk" } },
          serverConfig: {
            providers: [
              makeProvider({
                instanceId: ProviderInstanceId.make("antigravity"),
                driver: antigravity,
                displayName: "Antigravity",
                auth: { status: "authenticated" },
                usageLimits: {
                  checkedAt: new Date(NOW).toISOString(),
                  credentialFingerprint: "fp-1",
                  windows: [{ id: "weekly", kind: "weekly", label: "Weekly", usedPercent: 10 }],
                },
              }),
              makeProvider({ displayName: "Claude" }),
            ],
          },
        },
      ],
      [
        EnvironmentId.make("mac"),
        {
          entry: { target: { label: "Mac" } },
          serverConfig: {
            providers: [
              // No sign-in here, read on Desk: quiet.
              unread({
                instanceId: ProviderInstanceId.make("antigravity"),
                driver: antigravity,
                displayName: "Antigravity",
              }),
              // No machine reads this one.
              unread({
                instanceId: ProviderInstanceId.make("antigravity_am"),
                driver: antigravity,
                displayName: "Antigravity_AM",
              }),
              // Same name as Desk's Claude, but another login: its own notice.
              unread({
                displayName: "Claude",
                auth: { status: "authenticated", email: "other@example.com" },
              }),
            ],
          },
        },
      ],
    ]);
    expect(collectLimitNotices(presentations)).toHaveLength(3);
    expect(collectLimitNotices(withoutCoveredNotices(presentations))).toEqual([
      `Mac · Antigravity_AM: ${noSignIn}`,
      `Mac · Claude: ${noSignIn}`,
    ]);
  });
});
