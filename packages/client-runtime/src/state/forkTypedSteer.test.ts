import * as DateTime from "effect/DateTime";
import { expect, it } from "vite-plus/test";

import { steersWithoutStopping, steerWasRead } from "./forkTypedSteer.ts";

it.each([
  ["reads between steps", { supportsActiveSteering: true }, true],
  ["restarts its turn", { supportsActiveSteering: false }, false],
  ["stops its tools", { supportsActiveSteering: true, activeSteeringInterruptsTools: true }, false],
] as const)("offers instant delivery by whether the provider %s", (_, turns, expected) => {
  expect(steersWithoutStopping(turns as never)).toBe(expected);
});

it("calls a steer read only when the provider reported it", () => {
  const sent = DateTime.makeUnsafe("2026-12-27T10:00:00Z");
  const later = DateTime.makeUnsafe("2026-12-27T10:00:05Z");
  const item = { status: "completed", startedAt: sent, completedAt: later } as const;
  expect(steerWasRead(item)).toBe(true);
  expect(steerWasRead({ ...item, completedAt: sent })).toBe(false);
  expect(steerWasRead({ ...item, status: "pending", completedAt: null })).toBe(false);
});
