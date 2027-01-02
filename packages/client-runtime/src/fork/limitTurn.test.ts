import * as DateTime from "effect/DateTime";
import { describe, expect, it } from "vite-plus/test";

import type { EnvironmentThreadShell } from "../state/models.ts";
import { limitTurnFromMs, limitTurnText } from "./limitTurn.ts";

const RESET_MS = Date.parse("2026-12-28T20:25:00.000Z");
const isoAt = (ms: number) => DateTime.formatIso(DateTime.makeUnsafe(ms));
const resetAt = isoAt(RESET_MS);

/** A thread that stopped on its account's limit an hour before the reset, armed to resume. */
const armed = {
  id: "thread-1",
  updatedAt: isoAt(RESET_MS - 3_600_000),
  snoozedUntil: null,
  modelSelection: { instanceId: "codex_2", model: "gpt-5" },
  latestRun: { runId: "run-1", completedAt: isoAt(RESET_MS - 3_600_000) },
  limitRecovery: { runId: "run-1", resetAt, autoResume: true },
  runtime: { status: "failed", lastErrorClass: "usage_limit", usageLimitResetAt: resetAt },
} as unknown as EnvironmentThreadShell;

describe("a thread that waits for its turn after a usage reset", () => {
  it("waits from its reset, or from the end of a later snooze", () => {
    expect(limitTurnFromMs(armed)).toBe(RESET_MS);
    const snoozedUntil = isoAt(RESET_MS + 60_000);
    expect(limitTurnFromMs({ ...armed, snoozedUntil })).toBe(RESET_MS + 60_000);
  });

  it("does not wait when it will not resume by itself", () => {
    const recovery = armed.limitRecovery!;
    expect(limitTurnFromMs(null)).toBeNull();
    expect(limitTurnFromMs({ ...armed, limitRecovery: null })).toBeNull();
    expect(
      limitTurnFromMs({ ...armed, limitRecovery: { ...recovery, autoResume: false } }),
    ).toBeNull();
    expect(limitTurnFromMs({ ...armed, settledOverride: "settled" })).toBeNull();
    // A newer run since: the recovery is for the old one.
    expect(
      limitTurnFromMs({ ...armed, latestRun: { ...armed.latestRun!, runId: "run-2" as never } }),
    ).toBeNull();
  });

  it("names the account as the person named it, else its id", () => {
    const named = [{ instanceId: armed.modelSelection.instanceId, displayName: "Codex 2" }];
    expect(limitTurnText(armed, named)).toBe("Waiting for its turn on Codex 2");
    expect(limitTurnText(armed, null)).toBe("Waiting for its turn on codex_2");
  });
});
