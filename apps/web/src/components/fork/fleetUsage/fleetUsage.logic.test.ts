// Fork (fleet usage, fork issue 1146): the Usage tab's fleet list from the server's answer.
import type { ForkFleetUsageAnswer } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import { asLimitAccounts, fleetUsageView, type ReceivedFleetUsage } from "./fleetUsage.logic";

const NOW = Date.parse("2026-11-27T12:00:00Z");
const MINUTE = 60_000;

const answer = (over: Partial<ForkFleetUsageAnswer> = {}): ForkFleetUsageAnswer => ({
  answeredAt: NOW,
  linked: true,
  machines: [
    { environmentId: "here" as never, label: "Desk", here: true, state: "answered" },
    {
      environmentId: "b" as never,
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
        { environmentId: "here" as never, label: "Desk" },
        { environmentId: "b" as never, label: "Laptop" },
      ],
      state: "known",
      readFrom: { environmentId: "here" as never, label: "Desk" },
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
      machines: [{ environmentId: "b" as never, label: "Laptop" }],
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

const HOUR = 60 * MINUTE;

describe("fleetUsageView", () => {
  it("shows nothing with no linked machine or no answer, as the tab always was", () => {
    expect(fleetUsageView(null, NOW)).toBeNull();
    expect(fleetUsageView(received({ linked: false }), NOW)).toBeNull();
  });

  it("gives a known account's room left, reset, machines and where it was read", () => {
    const view = fleetUsageView(received(), NOW);
    expect(view?.accounts[0]).toEqual({
      key: "a1",
      title: "Claude · Max",
      machinesText: "Used on Desk, Laptop",
      known: true,
      detail: "Read 3 min ago on Desk",
      windows: [{ id: "session", label: "Session", left: 62, resetText: "resets in 90 min" }],
    });
  });

  it("gives an unknown account its reason and no number", () => {
    const view = fleetUsageView(received(), NOW);
    expect(view?.accounts[1]).toMatchObject({
      known: false,
      detail: "Unknown: Laptop did not answer: It did not answer within 10 seconds.",
      windows: [],
    });
  });

  // The answer kept while the server no longer answers: does it age, and go unknown past 30 min?
  it("ages a kept answer by the time since it arrived", () => {
    const view = fleetUsageView(received(), NOW + 10 * MINUTE);
    expect(view?.accounts[0]).toMatchObject({ known: true, detail: "Read 13 min ago on Desk" });
  });

  it("shows a kept answer unknown past the stale limit, never its old numbers", () => {
    const view = fleetUsageView(received(), NOW + 3 * HOUR);
    expect(view?.accounts[0]).toMatchObject({
      known: false,
      detail: "Unknown: Last read 3 h ago on Desk, too old to show.",
      windows: [],
    });
  });

  // A kept answer's machine lines and unknown reasons were true when it arrived: do they say so?
  it("marks a kept answer's machines not refreshed and dates its unknown reasons", () => {
    const view = fleetUsageView(received(), NOW + 5 * MINUTE);
    expect(view?.machines[0]).toEqual({
      environmentId: "here",
      known: false,
      text: "Desk (this server): not refreshed for 5 min.",
    });
    expect(view?.accounts[1]?.detail).toBe(
      "Unknown: Laptop did not answer: It did not answer within 10 seconds. (as of 5 min ago)",
    );
    expect(fleetUsageView(received(), NOW + MINUTE)?.machines[0]?.known).toBe(true);
  });

  it("says why a machine is unknown", () => {
    const view = fleetUsageView(received(), NOW);
    expect(view?.machines).toEqual([
      { environmentId: "here", known: true, text: "Desk (this server): answered" },
      {
        environmentId: "b",
        known: false,
        text: "Laptop: unknown. It did not answer within 10 seconds.",
      },
    ]);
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
