// Fork (sidebar Memory section): the rows and total it draws, the right-click item, and that an old
// client settings file with the retired work panel switch still loads with the section off.
import { ClientSettingsSchema } from "@t3tools/contracts";
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vitest";

import { opensSidebarMenu, sidebarMemoryMenuItem, summarizeMemory } from "./sidebarMemory.logic";

const GB = 1024 ** 3;

describe("sidebar Memory section", () => {
  it("shows used memory per machine and sums only the machines that answered", () => {
    const summary = summarizeMemory([
      {
        id: "b",
        label: "laptop",
        state: { kind: "sample", totalBytes: 16 * GB, availableBytes: 4 * GB },
      },
      {
        id: "a",
        label: "desktop",
        state: { kind: "sample", totalBytes: 32 * GB, availableBytes: 30 * GB },
      },
      { id: "c", label: "mac", state: { kind: "offline" } },
      // A sample with available above total (a bad read) is clamped, never negative.
      {
        id: "d",
        label: "pi",
        state: { kind: "sample", totalBytes: 2 * GB, availableBytes: 3 * GB },
      },
      // A sample without a total says nothing.
      { id: "e", label: "old", state: { kind: "sample", totalBytes: 0, availableBytes: 0 } },
    ]);
    expect(summary.rows.map((row) => [row.label, row.usedBytes, row.status])).toEqual([
      ["desktop", 2 * GB, "sample"],
      ["laptop", 12 * GB, "sample"],
      ["mac", null, "offline"],
      ["old", null, "noAnswer"],
      ["pi", 0, "sample"],
    ]);
    expect(summary.total).toEqual({
      usedBytes: 14 * GB,
      totalBytes: 50 * GB,
      counted: 3,
      machines: 5,
    });
    // One machine: its row is the total. None answered: no total.
    expect(
      summarizeMemory([
        { id: "a", label: "solo", state: { kind: "sample", totalBytes: GB, availableBytes: 0 } },
      ]).total,
    ).toBeNull();
    expect(
      summarizeMemory([
        { id: "a", label: "x", state: { kind: "waiting" } },
        { id: "b", label: "y", state: { kind: "noAnswer" } },
      ]).total,
    ).toBeNull();
  });

  it("toggles from the sidebar's right-click menu, never over a row's own menu", () => {
    expect(sidebarMemoryMenuItem(false)).toMatchObject({ label: "Memory", checked: false });
    expect(sidebarMemoryMenuItem(true)).toMatchObject({ label: "Memory", checked: true });
    expect(opensSidebarMenu({ defaultPrevented: true, target: null })).toBe(false);
    expect(opensSidebarMenu({ defaultPrevented: false, target: null })).toBe(true);
  });

  it("loads an old client settings file that still has workPanelEnabled, with the section off", () => {
    const decoded = Schema.decodeUnknownSync(ClientSettingsSchema)({ workPanelEnabled: true });
    expect(decoded.sidebarMemoryEnabled).toBe(false);
    expect("workPanelEnabled" in decoded).toBe(false);
    expect(Schema.decodeUnknownSync(ClientSettingsSchema)({}).sidebarMemoryEnabled).toBe(false);
  });
});
