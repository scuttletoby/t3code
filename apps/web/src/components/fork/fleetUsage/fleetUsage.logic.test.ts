// Fork (fleet usage, fork issues 1146 & 1553): merging linked-machine usage into the original
// Usage tab presentations and adapting readings for the work panel.
import {
  EnvironmentId,
  ProviderDriverKind,
  ProviderInstanceId,
  type ForkFleetUsageAnswer,
  type ServerProvider,
} from "@t3tools/contracts";
import { collectLimitAccounts, type LimitPresentations } from "@t3tools/shared/usageLimits";
import { collectLimitNotices } from "@t3tools/shared/usageLimitsCopy";
import { sha256 } from "@noble/hashes/sha2";
import { bytesToHex } from "@noble/hashes/utils";
import { describe, expect, it } from "vite-plus/test";

import {
  asLimitAccounts,
  mergeFleetPresentations,
  type ReceivedFleetUsage,
} from "./fleetUsage.logic";

const NOW = Date.parse("2026-11-27T12:00:00Z");
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;

const hashShared = (identity: string) =>
  bytesToHex(sha256(new TextEncoder().encode(`t3-fleet-usage\n${identity}`))).slice(0, 32);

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
      notes: new Map(),
    });
    expect(mergeFleetPresentations(base, received({ linked: false }), NOW)).toEqual({
      presentations: base,
      notes: new Map(),
    });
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

    const { presentations, notes } = mergeFleetPresentations(directPresentations(), fleet, NOW);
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
    expect(notes.get(mergedClaude!.key)).toBe("on Laptop, 3 min ago");

    const mergedCodex = accounts.find((a) => a.driver === "codex");
    expect(mergedCodex).toMatchObject({
      displayName: "Codex",
      environments: [{ environmentId: laptopId, label: "Laptop" }],
      limits: { windows: claude.windows },
    });
    expect(notes.get(mergedCodex!.key)).toBe("on Laptop, 4 min ago");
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
    expect(deskOnly.notes.get(deskAccounts[0]!.key)).toBe("on Desk, 10 min ago");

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
});

describe("asLimitAccounts", () => {
  it("hands the work panel the same accounts, an unknown one with its reason", () => {
    const accounts = asLimitAccounts(received(), NOW);
    expect(accounts[0]).toMatchObject({ key: "a1", displayName: "Claude · Max" });
    expect(accounts[0]?.limits.windows).toHaveLength(1);
    expect(accounts[1]?.limits).toEqual({
      windows: [],
      unavailable: { message: "Laptop did not answer: It did not answer within 10 seconds." },
    });
    expect(asLimitAccounts(null, NOW)).toEqual([]);
  });

  // The work panel reads the same kept answer: does it stop counting old numbers too?
  it("hands the work panel a kept answer past the stale limit as unknown", () => {
    const [claude] = asLimitAccounts(received(), NOW + 3 * HOUR);
    expect(claude?.limits).toEqual({
      windows: [],
      unavailable: { message: "Last read 3 h ago on Desk, too old to show." },
    });
  });
});
