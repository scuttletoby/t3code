// Fork (fleet usage, fork issues 1146 & 1553): the original UsageLimitsPooled bars with linked
// machines folded in (one deduped list, quiet reading notes, no separate fleet card).
import {
  EnvironmentId,
  ProviderDriverKind,
  ProviderInstanceId,
  type ForkFleetUsageAnswer,
  type ServerProvider,
} from "@t3tools/contracts";
import { sha256 } from "@noble/hashes/sha2";
import { bytesToHex } from "@noble/hashes/utils";
import { Atom } from "effect/reactivity";
import { describe, expect, it, vi } from "vite-plus/test";

import "~/index.css";
import { act, fakeTimers, render } from "../../../../test/render";

const NOW = Date.parse("2026-11-27T12:00:00Z");
const MINUTE = 60_000;

const state = vi.hoisted(() => ({ answer: null as ForkFleetUsageAnswer | null }));
const emptyPresentationsAtom = vi.hoisted(() => ({ atom: null as unknown }));

vi.mock(import("./fleetUsageAtom"), () => ({
  useForkFleetUsage: (() =>
    state.answer === null ? null : { answer: state.answer, receivedAt: NOW }) as never,
}));

vi.mock(import("../../../state/presentation"), () => ({
  environmentPresentations: {
    get presentationsWithProvidersAtom() {
      return (emptyPresentationsAtom.atom ??= Atom.make(new Map()));
    },
  } as never,
}));

import { UsageLimitsPooled } from "../../usage/UsageLimitsPooled";

const hashShared = (identity: string) =>
  bytesToHex(sha256(new TextEncoder().encode(`t3-fleet-usage\n${identity}`))).slice(0, 32);

const deskId = EnvironmentId.make("here");
const laptopId = EnvironmentId.make("b");
const buildId = EnvironmentId.make("c");

const directClaude: ServerProvider = {
  instanceId: ProviderInstanceId.make("claude"),
  driver: ProviderDriverKind.make("claudeAgent"),
  displayName: "Claude",
  enabled: true,
  installed: true,
  version: "1.0.0",
  status: "ready",
  auth: { status: "authenticated", email: "person@example.com", label: "Max" },
  checkedAt: new Date(NOW - 10 * MINUTE).toISOString(),
  models: [],
  slashCommands: [],
  skills: [],
  usageLimits: {
    checkedAt: new Date(NOW - 10 * MINUTE).toISOString(),
    windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 70 }],
  },
};

const directPresentations = new Map([
  [
    deskId,
    {
      entry: { target: { label: "Desk" } },
      serverConfig: { providers: [directClaude] },
    },
  ],
]);

const fleet: ForkFleetUsageAnswer = {
  answeredAt: NOW,
  linked: true,
  machines: [
    { environmentId: deskId, label: "Desk", here: true, state: "answered" },
    { environmentId: laptopId, label: "Laptop", here: false, state: "answered" },
    {
      environmentId: buildId,
      label: "Build box",
      here: false,
      state: "unknown",
      reason: "The linked environment stopped answering.",
    },
  ],
  accounts: [
    {
      key: hashShared("claudeAgent:person@example.com"),
      driver: "claudeAgent",
      name: "Claude",
      plan: "Max",
      machines: [
        { environmentId: deskId, label: "Desk" },
        { environmentId: laptopId, label: "Laptop" },
      ],
      state: "known",
      readFrom: { environmentId: laptopId, label: "Laptop" },
      ageMs: 2 * MINUTE,
      windows: [{ id: "session", kind: "session", label: "Session", usedPercent: 25 }],
    },
    {
      key: "remote-codex",
      driver: "codex",
      name: "Codex",
      plan: "Plus",
      machines: [{ environmentId: laptopId, label: "Laptop" }],
      state: "known",
      readFrom: { environmentId: laptopId, label: "Laptop" },
      ageMs: 4 * MINUTE,
      windows: [{ id: "weekly", kind: "weekly", label: "Weekly", usedPercent: 40 }],
    },
    {
      key: "stale-cursor",
      driver: "cursor",
      name: "Cursor",
      machines: [{ environmentId: buildId, label: "Build box" }],
      state: "unknown",
      reason: "Build box did not answer: The linked environment stopped answering.",
      windows: [],
    },
  ],
};

const atNow = (): Disposable => {
  const timers = fakeTimers();
  vi.setSystemTime(NOW);
  return timers;
};

describe("UsageLimitsPooled with linked machines", () => {
  it("leaves the original list untouched and shows no reading notes when unlinked", async () => {
    using _timers = atNow();
    state.answer = { ...fleet, linked: false };
    await using screen = await render(
      <UsageLimitsPooled presentations={directPresentations} now={NOW} />,
    );
    await expect.element(screen.getByText("30%").first()).toBeVisible();
    expect(document.querySelector("[data-testid=fork-fleet-usage]")).toBeNull();
    expect(document.querySelector("[data-testid=fork-fleet-usage-notes]")).toBeNull();
  });

  it("folds shared and remote-only accounts into the original bars with quiet notes and no separate card", async () => {
    using _timers = atNow();
    state.answer = fleet;
    await using screen = await render(
      <UsageLimitsPooled presentations={directPresentations} now={NOW} />,
    );

    // No separate fleet card.
    expect(document.querySelector("[data-testid=fork-fleet-usage]")).toBeNull();
    expect(screen.getByText("Across linked machines").query()).toBeNull();

    // Shared Claude account shows once with Laptop's fresher 75% left (not Desk's stale 30%).
    await expect.element(screen.getByText("75%").first()).toBeVisible();
    expect(screen.getByText("30%").query()).toBeNull();

    // Remote-only Codex account shows in the original bars with 60% left.
    await expect.element(screen.getByText("60%").first()).toBeVisible();

    // Quiet reading notes identify where and when each account was read.
    const notes = [...document.querySelectorAll("[data-testid=fork-fleet-usage-note]")].map(
      (el) => el.textContent,
    );
    expect(notes).toContain("Read on Laptop, 2 min ago");
    expect(notes).toContain("Read on Laptop, 4 min ago");

    // Unreachable machine's Cursor account shows as a notice with no bar.
    await expect
      .element(
        screen.getByText(/Build box did not answer: The linked environment stopped answering\./),
      )
      .toBeVisible();
  });

  it("stops showing stale remote numbers once a kept fleet answer ages past 30 minutes", async () => {
    using _timers = atNow();
    state.answer = fleet;
    await using screen = await render(
      <UsageLimitsPooled presentations={directPresentations} now={NOW} />,
    );
    await expect.element(screen.getByText("60%").first()).toBeVisible();

    vi.setSystemTime(NOW + 31 * MINUTE);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(MINUTE);
    });

    // Remote-only Codex drops out of the bars and surfaces its stale reason instead.
    expect(screen.getByText("60%").query()).toBeNull();
    await expect
      .element(screen.getByText(/Last read 36 min ago on Laptop, too old to show\./))
      .toBeVisible();
  });
});
