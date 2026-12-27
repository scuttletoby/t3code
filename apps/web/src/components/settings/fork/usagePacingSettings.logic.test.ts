import { type ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { ServerSettings } from "@t3tools/contracts/settings";
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import {
  formatExemptLabels,
  parseExemptLabels,
  accountOrderAddable,
  accountOrderRows,
  accountOrderSummary,
  moveInAccountOrder,
  burnFirstWindowsAfterToggle,
  formatLowerEffort,
  knownEffortLevels,
  parseLowerEffort,
  usagePacingAccountRows,
  usagePacingAccountSummary,
} from "./usagePacingSettings.logic";

const id = (value: string) => value as ProviderInstanceId;
const fromFile = Schema.decodeUnknownSync(ServerSettings);
const KNOWN = knownEffortLevels([]);

describe("usagePacingAccountRows", () => {
  it("lists every account by its name with the defaults when the file names none", () => {
    const rows = usagePacingAccountRows(
      [
        { instanceId: id("codex"), displayName: "Codex" },
        { instanceId: id("codex_work"), displayName: "Codex (work)" },
        { instanceId: id("codex"), displayName: "Codex again" },
      ],
      fromFile({}).usagePacing,
    );
    expect(rows.map((row) => [row.label, row.settings.reservePercent, row.stored])).toEqual([
      ["Codex", 0, false],
      ["Codex (work)", 0, false],
    ]);
  });

  it("reads each account's own entry, and keeps one for an account that was removed", () => {
    const rows = usagePacingAccountRows(
      [{ instanceId: id("claudeAgent") }],
      fromFile({
        usagePacing: {
          claudeAgent: { reservePercent: 20 },
          gone_account: { burnFirst: true },
        },
      }).usagePacing,
    );
    expect(rows).toEqual([
      {
        instanceId: "claudeAgent",
        label: "claudeAgent",
        settings: { reservePercent: 20, burnFirst: false, noLimits: false },
        stored: true,
        known: true,
      },
      {
        instanceId: "gone_account",
        label: "gone_account",
        settings: { reservePercent: 0, burnFirst: true, noLimits: false },
        stored: true,
        known: false,
      },
    ]);
  });

  it("says what each account's entry does", () => {
    const summary = (file: object) =>
      usagePacingAccountSummary(Object.values(fromFile(file).usagePacing)[0]!);
    expect(summary({ usagePacing: { a: {} } })).toBe("No reserve");
    expect(summary({ usagePacing: { a: { reservePercent: 15, burnFirst: true } } })).toBe(
      "15% kept free, spent first",
    );
    expect(summary({ usagePacing: { a: { reservePercent: 15, noLimits: true } } })).toBe(
      "No usage limits",
    );
    // The window list decides what "spent first" covers.
    const listed = (burnFirstWindows: unknown) =>
      summary({ usagePacing: { a: { burnFirst: true, burnFirstWindows } } });
    expect(listed(["session", "weekly", "monthly", "other"])).toBe("No reserve, spent first");
    expect(listed(["monthly", "weekly"])).toBe("No reserve, weekly and monthly spent first");
    expect(listed(["weekly"])).toBe("No reserve, weekly spent first");
    expect(listed([])).toBe("No reserve, no window spent first");
    // An unreadable list reads as empty: nothing burns first, and the summary says so.
    expect(listed("weekly")).toBe("No reserve, no window spent first");
    // Without burnFirst the list does nothing.
    expect(summary({ usagePacing: { a: { burnFirstWindows: ["weekly"] } } })).toBe("No reserve");
  });

  it("toggles one window kind in the burn-first list, in the usual order (#975)", () => {
    const entry = (file: object) => Object.values(fromFile(file).usagePacing)[0]!;
    // No list yet: every kind burns first, so unticking one lists the other three.
    expect(
      burnFirstWindowsAfterToggle(
        entry({ usagePacing: { a: { burnFirst: true } } }),
        "session",
        false,
      ),
    ).toEqual(["weekly", "monthly", "other"]);
    const weekly = entry({ usagePacing: { a: { burnFirst: true, burnFirstWindows: ["weekly"] } } });
    expect(burnFirstWindowsAfterToggle(weekly, "monthly", true)).toEqual(["weekly", "monthly"]);
    expect(burnFirstWindowsAfterToggle(weekly, "session", true)).toEqual(["session", "weekly"]);
    expect(burnFirstWindowsAfterToggle(weekly, "weekly", false)).toEqual([]);
    // Ticking one already listed changes nothing (a double click saves the same list).
    expect(burnFirstWindowsAfterToggle(weekly, "weekly", true)).toEqual(["weekly"]);
  });
});

describe("lower effort field", () => {
  it("shows the stored map and reads it back unchanged", () => {
    const stored = fromFile({
      usagePacingLowerEffort: { medium: "low", high: "medium" },
    }).usagePacingLowerEffort;
    const text = formatLowerEffort(stored);
    expect(text).toBe("high=medium, medium=low");
    expect(parseLowerEffort(text, KNOWN)).toEqual({ value: stored });
    expect(formatLowerEffort(fromFile({}).usagePacingLowerEffort)).toBe("");
  });

  it("reads pairs split by commas or lines, and empty as no lowering", () => {
    expect(parseLowerEffort(" high = medium,\nxhigh=high ,", KNOWN)).toEqual({
      value: { high: "medium", xhigh: "high" },
    });
    expect(parseLowerEffort("  ", KNOWN)).toEqual({ value: {} });
  });

  it("refuses text that is not a list of pairs", () => {
    expect(parseLowerEffort("high", KNOWN)).toEqual({
      error: '"high" is not a pair like high=medium.',
    });
    expect(parseLowerEffort("high=medium=low", KNOWN)).toHaveProperty("error");
    expect(parseLowerEffort("high=low, high=medium", KNOWN)).toEqual({
      error: "high is listed twice.",
    });
  });

  it("refuses a level no model offers, and knows each provider model's own levels", () => {
    expect(parseLowerEffort("hgih=medium", KNOWN)).toHaveProperty("error");
    expect(parseLowerEffort("high=meduim", KNOWN)).toHaveProperty("error");
    const known = knownEffortLevels([
      {
        models: [
          {
            capabilities: {
              optionDescriptors: [
                {
                  id: "thought_level",
                  label: "Thought level",
                  type: "select",
                  role: "reasoning",
                  options: [{ id: "deep", label: "Deep" }],
                },
                {
                  id: "mode",
                  label: "Mode",
                  type: "select",
                  options: [{ id: "plan", label: "Plan" }],
                },
              ],
            },
          },
          { capabilities: null },
        ],
      },
    ]);
    expect(parseLowerEffort("deep=high", known)).toEqual({ value: { deep: "high" } });
    expect(parseLowerEffort("plan=high", known)).toHaveProperty("error");
  });
});

describe("account order", () => {
  const id = (value: string) => value as ProviderInstanceId;
  const providers = [
    { instanceId: id("claude_a"), displayName: "Claude A" },
    { instanceId: id("claude_b") },
    { instanceId: id("claude_c"), displayName: "Claude C" },
  ];

  it("lists the order by display name and marks an account the server no longer has", () => {
    const rows = accountOrderRows(providers, [id("claude_b"), id("gone"), id("claude_a")]);
    expect(rows).toEqual([
      { instanceId: "claude_b", label: "claude_b", known: true },
      { instanceId: "gone", label: "gone", known: false },
      { instanceId: "claude_a", label: "Claude A", known: true },
    ]);
    expect(accountOrderSummary(rows)).toBe("First claude_b, then gone, then Claude A");
    expect(accountOrderSummary([])).toBe("Off");
  });

  it("offers only accounts not in the order yet, once each", () => {
    expect(accountOrderAddable([...providers, providers[2]!], [id("claude_a")])).toEqual([
      { instanceId: "claude_b", label: "claude_b" },
      { instanceId: "claude_c", label: "Claude C" },
    ]);
  });

  it("moves one entry up or down, and leaves the ends as they are", () => {
    const order = [id("claude_a"), id("claude_b"), id("claude_c")];
    expect(moveInAccountOrder(order, 1, -1)).toEqual(["claude_b", "claude_a", "claude_c"]);
    expect(moveInAccountOrder(order, 1, 1)).toEqual(["claude_a", "claude_c", "claude_b"]);
    expect(moveInAccountOrder(order, 0, -1)).toBe(order);
    expect(moveInAccountOrder(order, 2, 1)).toBe(order);
  });
});

const decodeServerSettings = Schema.decodeUnknownSync(ServerSettings);

describe("exempt issue labels field", () => {
  it("splits on commas, trims, and drops empty and repeated labels", () => {
    expect(parseExemptLabels(" speed-first, ,CI,ci , speed-first")).toEqual(["speed-first", "CI"]);
    expect(parseExemptLabels("")).toEqual([]);
    expect(formatExemptLabels(["speed-first", "ci"])).toBe("speed-first, ci");
  });

  it("old settings without the key read as off", () => {
    const settings = decodeServerSettings({});
    expect(settings.usagePacingExempt).toEqual({ lenses: false, issueLabels: [] });
    const partial = decodeServerSettings({ usagePacingExempt: { lenses: true } });
    expect(partial.usagePacingExempt).toEqual({ lenses: true, issueLabels: [] });
  });
});
