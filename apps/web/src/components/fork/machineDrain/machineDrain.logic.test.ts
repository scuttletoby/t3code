// The Drain row (issue 884): its text and button for each drain state, and what a press answered.
import type { MachineDrainStatus } from "@t3tools/contracts/rpc";
import { describe, expect, it } from "vite-plus/test";

import { machineDrainPressText, machineDrainRowView } from "./machineDrain.logic";

const SINCE = "2026-12-22T10:00:00Z";
const status = (over: Partial<MachineDrainStatus>): MachineDrainStatus => ({
  draining: true,
  drain: { by: "the owner, from the app", trigger: "owner", since: SINCE },
  drained: false,
  startingWork: 0,
  notPaused: [],
  ...over,
});

describe("machineDrainRowView", () => {
  it("offers Drain when open, Undrain while draining, and no button when not read", () => {
    const idle = status({ draining: false, drain: null });
    expect(machineDrainRowView(idle, 0)).toBeNull();
    expect(machineDrainRowView(idle, 1)).toEqual({
      text: "Not draining: new work may start here.",
      press: "drain",
    });
    const busy = machineDrainRowView(
      status({
        notPaused: [
          { threadId: "t1", title: "Build", why: "tool call running: vp test", since: null },
        ],
      }),
      0,
    );
    expect(busy?.press).toBe("undrain");
    expect(busy?.text).toContain("only Undrain ends it");
    expect(busy?.text).toContain("Not at a safe point yet: Build (tool call running: vp test).");
    const slept = machineDrainRowView(
      status({ drain: { by: "desktop", trigger: "sleep", since: SINCE }, drained: true }),
      0,
    );
    expect(slept?.text).toContain("by its sleep; its wake ends it");
    expect(slept?.text).toContain("the machine may go");
    expect(slept?.press).toBe("undrain");
    expect(machineDrainRowView(undefined, 1)?.press).toBeNull();
    expect(machineDrainRowView(null, 1)?.press).toBeNull();
    expect(machineDrainRowView("not_run", 1)?.press).toBeNull();
  });
});

describe("machineDrainPressText", () => {
  it("says when another press got there first or the machine refused", () => {
    const drain = { by: "x", trigger: "owner" as const, since: SINCE };
    expect(
      machineDrainPressText({
        act: "drain",
        answer: { state: "draining", alreadyDraining: true, drain },
      }),
    ).toBe("It was draining already; that drain stays.");
    expect(
      machineDrainPressText({
        act: "drain",
        answer: { state: "draining", alreadyDraining: false, drain },
      }),
    ).toBeNull();
    expect(
      machineDrainPressText({ act: "drain", answer: { state: "refused", reason: "no gate" } }),
    ).toBe("Not drained: no gate.");
    expect(machineDrainPressText({ act: "undrain", answer: { state: "none", drain: null } })).toBe(
      "It was not draining.",
    );
    expect(
      machineDrainPressText({ act: "undrain", answer: { state: "undrained", drain } }),
    ).toBeNull();
  });
});
