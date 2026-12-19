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
    // A failed ask keeps the last good sample, marked stale.
    const [stale] = summarizeMemory([
      {
        id: "a",
        label: "desktop",
        state: { kind: "sample", totalBytes: 8 * GB, availableBytes: 2 * GB, stale: true },
      },
    ]).rows;
    expect(stale).toMatchObject({ usedBytes: 6 * GB, status: "sample", stale: true });
  });

  it("toggles from the sidebar's own right-click menu, never over a row's, a link's, selected text or a portaled menu", () => {
    expect(sidebarMemoryMenuItem(false)).toMatchObject({ label: "Memory", checked: false });
    expect(sidebarMemoryMenuItem(true)).toMatchObject({ label: "Memory", checked: true });
    // A stand-in for the DOM: the sidebar root holds `row` and `link`; `portaled` (an open menu or
    // dialog) is rendered elsewhere, and React still passes its right-click up to the sidebar.
    const node = (match: string | null) => ({
      closest: (selector: string) => (match !== null && selector.includes(match) ? {} : null),
    });
    const row = node(null);
    const link = node("a[href]");
    const field = node("[contenteditable]");
    const portaled = node(null);
    const sidebar = { contains: (target: unknown) => [row, link, field].includes(target as never) };
    const click = (target: unknown, defaultPrevented = false) => ({
      defaultPrevented,
      target,
      currentTarget: sidebar,
    });
    expect(opensSidebarMenu(click(row), false)).toBe(true);
    expect(opensSidebarMenu(click(row, true), false)).toBe(false);
    expect(opensSidebarMenu(click(row), true)).toBe(false);
    expect(opensSidebarMenu(click(portaled), false)).toBe(false);
    expect(opensSidebarMenu(click(null), false)).toBe(false);
    expect(opensSidebarMenu(click(link), false)).toBe(false);
    expect(opensSidebarMenu(click(field), false)).toBe(false);
  });

  it("loads an old client settings file that still has workPanelEnabled, with the section off", () => {
    const decoded = Schema.decodeUnknownSync(ClientSettingsSchema)({ workPanelEnabled: true });
    expect(decoded.sidebarMemoryEnabled).toBe(false);
    expect("workPanelEnabled" in decoded).toBe(false);
    expect(Schema.decodeUnknownSync(ClientSettingsSchema)({}).sidebarMemoryEnabled).toBe(false);
  });
});
