/**
 * Fork (issue 880): the armed sweep's place in the agent-slot gate's line. It asks for a slot once
 * per sweep, so its place must outlast the gap between two sweeps.
 */
import { describe, expect, it } from "@effect/vitest";
import * as Duration from "effect/Duration";

import { armedSendPlace } from "./ArmedSweepLayer.ts";

describe("armedSendPlace", () => {
  it("stays in line and keeps a slot over the gap to the next sweep (300 s)", () => {
    const place = armedSendPlace("cmd-1", 300);
    expect(place.key).toBe("armed-sweep:cmd-1");
    const staleMs = Duration.toMillis(Duration.fromInputUnsafe(place.staleAfter!));
    const holdMs = Duration.toMillis(Duration.fromInputUnsafe(place.holdFor!));
    // Longer than one sweep's gap, so a sweep that comes a little late still finds both.
    expect(holdMs).toBeGreaterThan(300_000);
    expect(staleMs).toBeGreaterThan(holdMs);
  });
});
